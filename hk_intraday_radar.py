# -*- coding: utf-8 -*-
"""
hk_intraday_radar.py - 港股即日異動掃描器 ＋ Gemini 3.8 Flash 聯網分析版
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
GEMINI_MODELS = ["gemini-3.8-flash"]  # 依 API 提示使用最新穩定版模型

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


def analyze_with_gemini(candidates: list, now_hk: str) -> str:
    """呼叫 Gemini 3.8 Flash 並開啟 Google Search 核查消息與點位"""
    if not GEMINI_API_KEY:
        return "【提示】未設定 GEMINI_API_KEY，僅顯示原始掃描數據。"

    stock_list_text = "\n".join(candidates)
    prompt = f"""
你是一位專精香港股市微結構與即日波段（Day Trade）的實戰交易分析師。
現在是 {now_hk}，以下是我剛從市場掃描出來的「高量比、成交活躍、且企穩日內均價線（VWAP）之上」的港股異動候選名單：

{stock_list_text}

請你立即利用 Google Search 核查上述股票今日或昨晚的最新港交所公告與財經新聞，並用繁體中文（香港口語／財經習慣）為我精簡整理，嚴格遵守以下要求：
1. 先從名單中選出最多 3 隻最值得關注的標的（直接剔除無實質消息支持、純老千炒作、槓桿反向 ETF 產品，或近期有配股／供股／合股抽水風險的股份）。如果全部都屬不適合個股即日投機的標的，請直接寫「今日無黃金機會，建議空倉觀望」並說明原因。
2. 針對選出的標的，逐一按以下 5 點清晰列出（拒絕長篇大論）：
   - **機會評級與催化劑**：[黃金機會 / 次選觀察] ＋ 一句話講明今日抽升的實質消息（如盈喜、中標、行業政策等）。
   - **風險評估**：[低 / 中 / 高] ＋ 點出最大潛在風險（例如：升幅已大防高開低走、歷史有配股前科、成交集中度高等）。
   - **建議買入價**：給出具體參考價格區間（原則上貼近 VWAP 或回踩不破日內支持位才吸納，切忌盲目高追）。
   - **止蝕價**：給出明確價格（設於 VWAP 下方或買入價減 3% 至 4%，兩者取較緊者）。
   - **止賺價**：給出第一目標價與第二目標價（對應 +4% 至 +8% 短線波段阻力位，並提醒 15:45 前必須平倉不過夜）。
3. 最後用兩行字總結「被剔除名單的避雷原因」。
"""

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY,
    }
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.2},
    }

    last_error = ""
    for model_name in GEMINI_MODELS:
        api_url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        try:
            resp = requests.post(api_url, headers=headers, json=body, timeout=45)
            if resp.status_code != 200:
                last_error = f"HTTP {resp.status_code} ({model_name}): {resp.text[:250]}"
                continue
            data = resp.json()
            parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
            analysis_text = "".join(p.get("text", "") for p in parts).strip()
            if analysis_text:
                return analysis_text
        except Exception as e:
            safe_msg = str(e).replace(GEMINI_API_KEY, "***")
            last_error = f"{model_name} 連線異常: {safe_msg}"

    return f"【Gemini 分析暫時無法取得】{last_error}"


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
