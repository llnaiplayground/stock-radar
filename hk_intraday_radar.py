# -*- coding: utf-8 -*-
"""
hk_intraday_radar.py - 港股即日異動掃描器 ＋ Gemini 自動偵測可用模型分析版
輸出：hk_intraday_ai.txt ＋ 符合「黃金機會」時發送 Telegram 通知
"""
import hashlib
import os
import re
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

# Telegram 通知設定
TELEGRAM_ENABLED = os.environ.get("TELEGRAM_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
GITHUB_ENV_PATH = os.environ.get("GITHUB_ENV", "").strip()

# 排除不適合純文字分析的專用模型關鍵字
EXCLUDED_MODEL_KEYWORDS = (
    "tts",
    "image",
    "audio",
    "embedding",
    "aqa",
    "robotics",
    "computer",
    "transcribe",
    "nano-banana",
)

# 掃描條件參數
MIN_PRICE = 0.50
MAX_PRICE = 15.00
MIN_CHG_PCT = 3.0
MAX_CHG_PCT = 18.0
MIN_RVOL = 2.5
MIN_TURNOVER_HKD = 15_000_000
MAX_VWAP_DIFF_PCT = 6.0  # 設為 None 可停用現價高於 VWAP 百分比上限
MAX_RESULTS = 8

RETRY_COUNT = 3
RETRY_DELAY_SECONDS = 2
RATE_LIMIT_SLEEP_SECONDS = 1.5

ALERT_HASH_PATTERN = re.compile(r"^\[LAST_GOLDEN_ALERT_HASH:\s*([0-9a-f]{16})\s*\]$", re.MULTILINE)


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

        if close is None or vwap is None or vwap <= 0 or close < vwap:
            skipped += 1
            continue

        vwap_diff = round((close - vwap) / vwap * 100, 2)
        if MAX_VWAP_DIFF_PCT is not None and vwap_diff > MAX_VWAP_DIFF_PCT:
            print(f"    -> 跳過 {ticker_str}：VWAP 乖離 +{vwap_diff}% 超過上限 +{MAX_VWAP_DIFF_PCT}%")
            skipped += 1
            continue

        if len(candidates) >= MAX_RESULTS:
            skipped += 1
            continue

        turnover_m = round((turnover or 0) / 1_000_000, 1)
        chg_val = chg if chg is not None else 0.0
        chg_str = f"{chg_val:+.2f}%"
        candidates.append(
            f"{ticker_str} ({name})｜現價: {close} ({chg_str})｜量比: {rvol:.2f}x｜成交額: {turnover_m}M HKD｜VWAP: {vwap:.3f} (VWAP乖離: {vwap_diff:+.2f}%)"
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
            return ["gemini-3.1-flash-lite", "gemini-flash-lite-latest", "gemini-3.8-flash"]

        models = resp.json().get("models", [])
        flash_lite_models = []
        other_flash_models = []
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

            if "flash" in lower_name and "lite" in lower_name:
                flash_lite_models.append(raw_name)
            elif "flash" in lower_name:
                other_flash_models.append(raw_name)
            else:
                other_gemini_models.append(raw_name)

        flash_lite_models.sort(key=lambda x: ("3.1" not in x and "latest" not in x, x))
        other_flash_models.sort()
        combined = flash_lite_models + other_flash_models + other_gemini_models
        print(f"[INFO] 偵測到可用模型：{combined}")
        return combined if combined else ["gemini-3.1-flash-lite"]
    except Exception as e:
        safe_msg = str(e).replace(GEMINI_API_KEY, "***")
        print(f"[WARN] 查詢模型清單異常 ({safe_msg})")
        return ["gemini-3.1-flash-lite"]


def build_prompt(candidates: list, now_hk: str, use_search: bool) -> str:
    stock_list_text = "\n".join(candidates)
    search_instruction = (
        "請利用 Google Search 核查上述股票今日或昨晚的最新港交所公告與財經新聞，結合量價數據分析。"
        if use_search
        else "（目前為純量價技術分析模式，請根據股份性質、量比、成交額及 VWAP 乖離度分析，並提醒在富途公告欄核實消息。）"
    )

    return f"""
你是一位港股即日波段（Day Trade）實戰交易分析師。現在是 {now_hk}，以下是掃描出的港股異動候選名單：

{stock_list_text}

{search_instruction}
請用繁體中文（香港財經習慣）輸出，**嚴禁任何客套開場白或自我介紹**，直接按以下格式輸出：
1. **先剔除所有 ETF、槓桿反向產品、權證**。若剔除後完全沒有個股，直接寫「今日無合資格個股，建議空倉觀望」並結束。
2. 針對保留的個股（最多 3 隻），無論評為「黃金機會」或「次選觀察」，**都必須給出具體條件觸發點位**，逐一按以下 5 點列出：
   - **機會評級與動能解讀**：[黃金機會 / 次選觀察] ＋ 一句話點出量價形態。評級紀律：僅在成交充足、量比配合、且 VWAP 乖離處於相對健康區間（一般 0%~3.5% 未急升脫離成本區）並具清晰突破／承接結構時才評為「黃金機會」；若當日升幅已大、VWAP 乖離偏高或屬細價高波幅未確認企穩，應評為「次選觀察」防追高回吐。
   - **風險評估**：[低 / 中 / 高] ＋ 點出最大潛在風險（如細價股波動、配股抽水風險或高位回吐）。
   - **條件買入價**：給出具體價格（例如「突破日內高點 $X.XX 且企穩 VWAP 之上才跟進」或「回踩 $X.XX 不破吸納」）。
   - **止蝕價**：明確價格（設於 VWAP 下方或買入價減 3% 至 4%，兩者取較緊者）。
   - **止賺價**：第一目標價（+4%~5%）與第二目標價（+7%~8%），並提醒 15:45 前平倉不過夜。
3. 最後用一行字列出「已剔除產品及原因」。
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
                    if resp.status_code == 429:
                        time.sleep(RATE_LIMIT_SLEEP_SECONDS)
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


def _read_persisted_alert_hash() -> str:
    env_hash = os.environ.get("LAST_GOLDEN_ALERT_HASH", "").strip()
    if env_hash:
        return env_hash
    if not os.path.exists(OUTPUT_TXT_PATH):
        return ""
    try:
        with open(OUTPUT_TXT_PATH, "r", encoding="utf-8") as f:
            content = f.read()
        match = ALERT_HASH_PATTERN.search(content)
        return match.group(1).strip() if match else ""
    except Exception as e:
        print(f"[WARN] 讀取既有 {OUTPUT_TXT_PATH} 去重標記失敗：{e}")
        return ""


def _already_sent_in_run(digest_hash: str) -> bool:
    last_hash = _read_persisted_alert_hash()
    return bool(last_hash and last_hash == digest_hash)


def _record_sent_in_run(digest_hash: str) -> None:
    clean_hash = re.sub(r"[^0-9a-f]", "", digest_hash.lower())[:16]
    if not clean_hash:
        return
    os.environ["LAST_GOLDEN_ALERT_HASH"] = clean_hash
    if GITHUB_ENV_PATH:
        try:
            with open(GITHUB_ENV_PATH, "a", encoding="utf-8") as f:
                f.write(f"LAST_GOLDEN_ALERT_HASH={clean_hash}\n")
        except Exception as e:
            print(f"[WARN] 寫入 GITHUB_ENV 失敗：{e}")


def send_telegram_alert_if_golden(ai_summary: str, candidates: list, now_hk: str) -> tuple[bool, str]:
    """若 Gemini 分析結果包含「黃金機會」，透過 Telegram Bot 發送通知，並回傳已記錄的 hash"""
    recorded_hash = _read_persisted_alert_hash()
    if not ai_summary or ai_summary.startswith("【"):
        return False, recorded_hash

    if "黃金機會" not in ai_summary:
        print("[INFO] 本次分析未出現「黃金機會」，略過 Telegram 通知。")
        return False, recorded_hash

    if not TELEGRAM_ENABLED:
        print("[INFO] TELEGRAM_ENABLED 已停用，略過 Telegram 通知。")
        return False, recorded_hash

    digest_hash = hashlib.sha256(ai_summary.encode("utf-8")).hexdigest()[:16]
    if _already_sent_in_run(digest_hash):
        print("[INFO] 相同「黃金機會」分析內容於先前或本次執行已通知，略過重複發送。")
        return False, digest_hash

    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        print("[WARN] 偵測到「黃金機會」，但 Telegram 環境變數尚未設定完整（需 TELEGRAM_BOT_TOKEN、TELEGRAM_CHAT_ID）。")
        return False, recorded_hash

    trimmed_summary = ai_summary.strip()
    if len(trimmed_summary) > 3200:
        trimmed_summary = trimmed_summary[:3200].rstrip() + "\n...（詳見 hk_intraday_ai.txt）"

    msg_text = (
        f"👑 【港股盤中黃金機會警示】\n"
        f"時間：{now_hk}\n"
        f"候選數：{len(candidates)} 隻\n"
        f"────────────────────\n"
        f"{trimmed_summary}\n"
        f"────────────────────\n"
        f"鐵律：10% 投機倉分注｜跌穿 VWAP/止蝕即走｜15:45 前平倉"
    )

    api_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    for attempt in range(1, RETRY_COUNT + 1):
        try:
            resp = requests.post(
                api_url,
                json={
                    "chat_id": TELEGRAM_CHAT_ID,
                    "text": msg_text,
                    "disable_web_page_preview": True,
                },
                timeout=20,
            )
            if resp.status_code == 200 and resp.json().get("ok"):
                _record_sent_in_run(digest_hash)
                print(f"[OK] 已發送 Telegram 黃金機會通知至 chat_id={TELEGRAM_CHAT_ID}")
                return True, digest_hash
            safe_err = resp.text.replace(TELEGRAM_BOT_TOKEN, "***")[:200]
            print(f"[WARN] 第 {attempt} 次發送 Telegram 失敗 (HTTP {resp.status_code})：{safe_err}")
        except Exception as e:
            safe_msg = str(e).replace(TELEGRAM_BOT_TOKEN, "***")
            print(f"[WARN] 第 {attempt} 次發送 Telegram 異常：{safe_msg}")
        if attempt < RETRY_COUNT:
            time.sleep(RETRY_DELAY_SECONDS)

    return False, recorded_hash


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
    persisted_hash = _read_persisted_alert_hash()

    try:
        candidates, total, skipped = fetch_hk_movers()
    except Exception as e:
        failed = 1
        header.append(f"[ERROR] 掃描行情失敗：{e}")

    if not candidates:
        report_lines = header + ["目前暫無同時符合「高量比 >= 2.5x ＋ 成交 >= 1,500萬 ＋ 企穩 VWAP 之上」的港股異動標的。"]
    else:
        ai_summary = analyze_with_gemini(candidates, now_hk)
        _, persisted_hash = send_telegram_alert_if_golden(ai_summary, candidates, now_hk)
        report_lines = (
            header
            + ["【一、Gemini 精選與買賣點位建議】", ai_summary, "\n" + "-" * 60, "【二、原始異動掃描池】"]
            + candidates
        )

    if persisted_hash:
        report_lines.append(f"\n[LAST_GOLDEN_ALERT_HASH: {persisted_hash}]")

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
