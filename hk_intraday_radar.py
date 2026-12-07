# -*- coding: utf-8 -*-
"""
hk_intraday_radar.py - 港股即日異動掃描器 ＋ Gemini 自動偵測可用模型分析版
輸出：hk_intraday_ai.txt
"""
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo
import requests

# ==========================================
# 頂部設定常數 (User Configurable Constants)
# ==========================================
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_TXT_PATH = os.path.join(PROJECT_DIR, "hk_intraday_ai.txt")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

# 排除不適合純文字分析的專用模型關鍵字
EXCLUDED_MODEL_KEYWORDS = ("tts", "image", "audio", "embedding", "aqa", "robotics", "computer")

MIN_PRICE = 0.50
MAX_PRICE = 15.00
MIN_CHG_PCT = 3.0
MAX_CHG_PCT = 18.0
MIN_RVOL = 2.5
MIN_TURNOVER_HKD = 15_000_000
MAX_RESULTS = 8

RETRY_COUNT = 3
RETRY_DELAY_SECONDS = 2


def fetch_hk_movers() -> tuple[list, int, int]:
    """從 TradingView 抓取符合條件的港股異動標的"""
    url = "https://scanner.tradingview.com/hongkong/scan"
    payload = {
        "filter": [
            {"left": "close", "operation": "in_range", "right": [MIN_PRICE, MAX_PRICE]},
            {"left": "change", "operation": "in_range", "right": [MIN_CHG_PCT, MAX_CHG_PCT]},
            {"left": "relative_volume_10d_calc", "operation": "egreater", "right": MIN_RVOL},
            {"left": "Value.Traded", "operation": "egreater", "right": MIN_TURNOVER_HKD},
        ],
        "options": {"lang": "zh"},
        "markets": ["hongkong"],
        "symbols": {"query": {"types": []}, "tickers": []},
        "columns": [
            "name",
            "description",
            "close",
            "change",
            "relative_volume_10d_calc",
            "Value.Traded",
            "VWAP",
        ],
        "sort": {"sortBy": "relative_volume_10d_calc", "sortOrder": "desc"},
        "range": [0, MAX_RESULTS * 2],
    }

    resp = requests.post(
        url,
        json=payload,
        headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
        timeout=15,
    )
    resp.raise_for_status()
    rows = resp.json().get("data", [])

    total_detected = len(rows)
    skipped = 0
    candidates = []

    for idx, item in enumerate(rows, start=1):
        cols = item.get("d", [])
        if len(cols) < 7:
            skipped += 1
            continue
        code, name, close, chg, rvol, turnover, vwap = cols[:7]
        ticker_str = f"{str(code).zfill(4)}.HK"
        print(f"[{idx}/{total_detected}] 檢查 {ticker_str} ({name})...")

        if close is None or vwap is None or close < vwap:
            skipped += 1
            continue

        if len(candidates) >= MAX_RESULTS:
            skipped += 1
            continue

        turnover_m = round((turnover or 0) / 1_000_000, 1)
        vwap_diff = round((close - vwap) / vwap * 100, 2)
        candidates.append(
            f"{ticker_str} ({name})｜現價: {close} (+{chg:.2f}%)｜量比: {rvol:.2f}x｜成交額: {turnover_m}M HKD｜VWAP: {vwap:.3f} (+{vwap_diff}%)"
        )

    return candidates, total_detected, skipped


def discover_available_models() -> list[str]:
    """自動向 Google API 查詢目前 Key 可用的文字生成模型清單"""
    url = "https://generativelanguage.googleapis.com/v1beta/models"
    headers = {"x-goog-api-key": GEMINI_API_KEY}
    try:
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code != 200:
            print(f"[WARN] 無法取得模型清單 (HTTP {resp.status_code})，改用預設清單。")
            return ["gemini-3.8-flash", "gemini-3.5-flash", "gemini-2.5-flash-lite"]

        models = resp.json().get("models", [])
        flash_models = []
        other_gemini_models = []

        for m in models:
            methods = m.get("supportedGenerationMethods", [])
            if "generateContent" not in methods:
                continue
            raw_name = m.get("name", "").replace("models/", "")
            lower_name = raw_name.lower()
            if "gemini" not in lower_name:
                continue
            if any(bad in lower_name for bad in EXCLUDED_MODEL_KEYWORDS):
                continue

            if "flash" in lower_name:
                flash_models.append(raw_name)
            else:
                other_gemini_models.append(raw_name)

        # 優先排列 Flash 系列（Lite 版免費額度通常最寬鬆），其次其他 Gemini 模型
        flash_models.sort(key=lambda x: ("lite" not in x.lower(), x))
        combined = flash_models + other_gemini_models
        print(f"[INFO] 偵測到可用模型：{combined}")
        return combined if combined else ["gemini-3.8-flash"]
    except Exception as e:
        safe_msg = str(e).replace(GEMINI_API_KEY, "***")
        print(f"[WARN] 查詢模型清單異常 ({safe_msg})")
        return ["gemini-3.8-flash"]


def build_prompt(candidates: list, now_hk: str, use_search: bool) -> str:
    stock_list_text = "\n".join(candidates)
    search_instruction = (
        "請立即利用 Google Search 核查上述股票今日或昨晚的最新港交所公告與財經新聞，結合量價數據為我精簡整理。"
        if use_search
        else "（註：目前為純量價技術分析模式，請根據股份名稱性質、量比、成交額及 VWAP 乖離度為我精簡整理，並提醒我落單前在富途公告欄核實消息。）"
    )

    return f"""
你是一位專精香港股市微結構與即日波段（Day Trade）的實戰交易分析師。
現在是 {now_hk}，以下是我剛從市場掃描出來的「高量比、成交活躍、且企穩日內均價線（VWAP）之上」的港股異動候選名單：

{stock_list_text}

{search_instruction}
請用繁體中文（香港口語／財經習慣）輸出，嚴格遵守以下要求：
1. 先從名單中選出最多 3 隻最值得關注的個股（**必須直接剔除所有 ETF、槓桿及反向產品、權證，以及明顯無基本面支持的細價陷阱**）。如果剩餘沒有適合的個股，請直接寫「今日無黃金機會，建議空倉觀望」並說明原因。
2. 針對選出的個股，逐一按以下 5 點清晰列出（拒絕長篇大論）：
   - **機會評級與動能解讀**：[黃金機會 / 次選觀察] ＋ 一句話說明抽升催化劑或量價形態優勢。
   - **風險評估**：[低 / 中 / 高] ＋ 點出最大潛在風險（例如：距 VWAP 乖離過大防回吐、細價股波動劇烈、潛在配股風險等）。
   - **建議買入價**：給出具體參考價格區間（原則上貼近 VWAP 或回踩不破日內支持位才吸納，切忌高追）。
   - **止蝕價**：給出明確價格（設於 VWAP 下方或買入價減 3% 至 4%，兩者取較緊者）。
   - **止賺價**：給出第一目標價與第二目標價（對應 +4% 至 +8% 短線波段阻力位，並提醒 15:45 前必須平倉不過夜）。
3. 最後用兩行字總結「被剔除名單的避雷原因」。
"""


def analyze_with_gemini(candidates: list, now_hk: str) -> str:
    """自動遍歷帳號可用模型，確保成功產出分析報告"""
    if not GEMINI_API_KEY:
        return "【提示】未設定 GEMINI_API_KEY，僅顯示原始掃描數據。"

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY,
    }

    available_models = discover_available_models()
    error_logs = []

    # 先嘗試帶聯網搜尋，若全部遇配額限制，再自動改用純量價分析模式
    for use_search in (True, False):
        mode_label = "聯網新聞+量價分析" if use_search else "純量價技術分析"
        for model_name in available_models:
            print(f"[INFO] 嘗試呼叫 {model_name} ({mode_label})...")
            api_url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            body = {
                "contents": [{"parts": [{"text": build_prompt(candidates, now_hk, use_search)}]}],
                "generationConfig": {"temperature": 0.2},
            }
            if use_search:
                body["tools"] = [{"google_search": {}}]

            try:
                resp = requests.post(api_url, headers=headers, json=body, timeout=45)
                if resp.status_code != 200:
                    err_brief = f"{model_name}(search={use_search}): HTTP {resp.status_code}"
                    print(f"[WARN] {err_brief}")
                    error_logs.append(err_brief)
                    continue

                data = resp.json()
                parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                analysis_text = "".join(p.get("text", "") for p in parts).strip()
                if analysis_text:
                    return f"（分析引擎：{model_name}｜模式：{mode_label}）\n\n{analysis_text}"
            except Exception as e:
                safe_msg = str(e).replace(GEMINI_API_KEY, "***")
                error_logs.append(f"{model_name}: {safe_msg}")

    summary_errors = " ; ".join(error_logs[:5])
    return (
        f"【Gemini API 免費額度受限】所有可用模型均返回配額不足（{summary_errors}）。\n"
        f"建議：前往 https://aistudio.google.com/ 檢查 API Key 專案狀態，或直接將下方【二、原始異動掃描池】貼給 AI 解讀。"
    )


def write_output_safe(lines: list) -> bool:
    """安全寫入文字檔（附帶重試機制）"""
    content = "\n".join(lines) + "\n"
    for attempt in range(1, RETRY_COUNT + 1):
        try:
            with open(OUTPUT_TXT_PATH, "w", encoding="utf-8") as f:
                f.write(content)
            return True
        except Exception as e:
            print(f"[WARN] 第 {attempt} 次寫入失敗 ({e})，{RETRY_DELAY_SECONDS} 秒後重試...")
            time.sleep(RETRY_DELAY_SECONDS)
    return False


def main():
    now_hk = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")
    header = [
        f"=== 港股即日投機 AI 戰情室 ({now_hk}) ===",
        "鐵律：只用 10% 投機倉分注操作｜跌穿 VWAP 或止蝕位即走｜15:45 前全數平倉不過夜",
        "=" * 60,
    ]

    total = 0
    skipped = 0
    failed = 0
    candidates = []

    try:
        candidates, total, skipped = fetch_hk_movers()
    except Exception as e:
        failed = 1
        header.append(f"[ERROR] 掃描行情失敗：{e}")

    if not candidates:
        report_lines = header + ["目前暫無同時符合「高量比 >= 2.5x ＋ 成交 >= 1,500萬 ＋ 企穩 VWAP 之上」的港股異動標的。"]
    else:
        ai_summary = analyze_with_gemini(candidates, now_hk)
        report_lines = (
            header
            + ["【一、Gemini 精選與買賣點位建議】", ai_summary, "\n" + "-" * 60, "【二、原始異動掃描池】"]
            + candidates
        )

    if write_output_safe(report_lines):
        print(f"[OK] 已更新 {OUTPUT_TXT_PATH}")
    else:
        failed += 1

    print("\n================ JOB SUMMARY ================")
    print(f"Total Detected : {total}")
    print(f"Succeeded      : {len(candidates)}")
    print(f"Skipped        : {skipped}")
    print(f"Failed         : {failed}")
    print("=============================================")


if __name__ == "__main__":
    main()
