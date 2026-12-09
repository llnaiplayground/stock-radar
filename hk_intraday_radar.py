# -*- coding: utf-8 -*-
"""
hk_intraday_radar.py - 港股即日異動掃描器 ＋ Gemini 自動偵測可用模型分析版
輸出：hk_intraday_ai.txt ＋ 符合「黃金機會」時發送 Telegram 通知 ＋ 盤中候選快照紀錄 CSV
目標對齊（已納入 2026-12-07 7,128 組網格回測基準）：
- 只做 Tier A（10% 投機倉上限）與 Tier B（5% 半注），全面過濾高乖離/低量比 Tier C 追高訊號
- 嚴守 VWAP 乖離上限 3.5%（升勢初段健康區）
- 止蝕放寬至 6.5%~7.0% 防盤中洗盤（嚴守單筆硬上限 -8.0%），主止賺目標 +10.35% 毛利（扣費約 10% 淨利）
- 跌穿 VWAP 結構或止蝕即走、15:45 HKT 前全數平倉不過夜
- 交易時段門禁：09:30-15:15 HKT（剔除 12:00-13:00 午休）為盤中模式；其餘時段自動切換為「次日觀察」模式
"""
import argparse
import csv
import hashlib
import json
import os
import re
import time
from datetime import datetime, time as dt_time
from zoneinfo import ZoneInfo
import requests

# ==========================================
# 頂部設定常數 (User Configurable Constants)
# ==========================================
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_TXT_PATH = os.path.join(PROJECT_DIR, "hk_intraday_ai.txt")
SNAPSHOT_CSV_PATH = os.path.join(PROJECT_DIR, "backtest", "results", "hk_intraday_snapshots.csv")
RECORD_SNAPSHOT_CSV = os.environ.get("RECORD_SNAPSHOT_CSV", "true").strip().lower() in ("1", "true", "yes", "on")


def _load_local_secret(key: str) -> str:
    """優先讀取環境變數，否則嘗試讀取本機倉庫外之 %LOCALAPPDATA%/stock-radar/secrets.json"""
    val = os.environ.get(key, "").strip()
    if val:
        return val
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if not local_app:
        return ""
    secret_path = os.path.join(local_app, "stock-radar", "secrets.json")
    if not os.path.exists(secret_path):
        return ""
    try:
        with open(secret_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return str(data.get(key, "")).strip()
    except Exception:
        return ""


GEMINI_API_KEY = _load_local_secret("GEMINI_API_KEY")

# Telegram 通知設定
TELEGRAM_ENABLED = os.environ.get("TELEGRAM_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
TELEGRAM_BOT_TOKEN = _load_local_secret("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = _load_local_secret("TELEGRAM_CHAT_ID")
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

# 掃描條件參數（對齊 2026-12-07 網格回測結論：砍掉 Tier C，鎖定 VWAP <= 3.5% 初段甜區）
MIN_PRICE = 0.50
MAX_PRICE = 15.00
MIN_CHG_PCT = 3.0
MAX_CHG_PCT = 18.0
MIN_RVOL = 2.5
MIN_TURNOVER_HKD = 15_000_000
EARLY_SWEET_SPOT_VWAP_DIFF_PCT = 3.5  # 升勢初段乖離甜區上限（0% ~ 3.5%）
MAX_VWAP_DIFF_PCT = 3.5               # 回測驗證分水嶺：超過 3.5% 勝率與 PF 斷崖下跌，直接過濾 Tier C
TIER_A_MIN_RVOL = 3.0                 # Tier A 主攻上限 10% 投機倉門檻（RVOL >= 3.0 且乖離 <= 3.5%）
TIER_B_MIN_RVOL = 2.0                 # Tier B 半注 5% 投機倉門檻（RVOL >= 2.0 且乖離 <= 3.5%）
DEFAULT_STOP_LOSS_PCT = 7.0           # 回測驗證防洗盤止蝕基準（7.0% 勝率翻倍，且低於 -8.0% 硬上限）
HARD_MAX_STOP_LOSS_PCT = 8.0          # 港股單筆硬止蝕上限
TARGET_GROSS_TP_PCT = 10.35           # 扣費後約 10% 淨利之參考毛利目標
MAX_RESULTS = 8

RETRY_COUNT = 3
RETRY_DELAY_SECONDS = 2
RATE_LIMIT_SLEEP_SECONDS = 1.5

ALERT_HASH_PATTERN = re.compile(r"^\[LAST_GOLDEN_ALERT_HASH:\s*([0-9a-f]{16})\s*\]$", re.MULTILINE)


WINDOW_MODE_LABELS = {
    "A": "僅早市（09:30-11:30 HKT）",
    "B": "早市＋午市頭段（09:30-11:30 / 13:00-13:45 HKT）",
    "C": "全日盤中（09:30-12:00 / 13:00-15:15 HKT）",
}
DEFAULT_INTRADAY_WINDOW_MODE = "B"


def normalize_window_mode(window_mode: str = DEFAULT_INTRADAY_WINDOW_MODE) -> str:
    mode = str(window_mode or DEFAULT_INTRADAY_WINDOW_MODE).strip().upper()
    if mode in ("A", "MORNING", "11:30"):
        return "A"
    if mode in ("B", "13:45", "EARLY_AFTERNOON"):
        return "B"
    if mode in ("C", "15:15", "FULL"):
        return "C"
    return DEFAULT_INTRADAY_WINDOW_MODE


def is_intraday_market_session(now_dt: datetime, window_mode: str = DEFAULT_INTRADAY_WINDOW_MODE) -> bool:
    """判斷是否處於港股有效盤中推播窗口（預設方案 B：09:30-11:30 及 13:00-13:45 HKT）"""
    if now_dt.weekday() >= 5:
        return False
    mode = normalize_window_mode(window_mode)
    t = now_dt.time()
    if mode == "A":
        return dt_time(9, 30) <= t <= dt_time(11, 30)
    if mode == "B":
        return (dt_time(9, 30) <= t <= dt_time(11, 30)) or (dt_time(13, 0) <= t <= dt_time(13, 45))
    return (dt_time(9, 30) <= t < dt_time(12, 0)) or (dt_time(13, 0) <= t <= dt_time(15, 15))


def classify_signal_tier(rvol_val: float, vwap_diff: float) -> tuple[str, str]:
    """根據回測驗證規則判定訊號分級（僅保留 Tier A 與 Tier B，排除 Tier C）"""
    if rvol_val >= TIER_A_MIN_RVOL and 0.0 <= vwap_diff <= EARLY_SWEET_SPOT_VWAP_DIFF_PCT:
        return "Tier A", "Tier A｜主攻上限10%投機倉"
    if rvol_val >= TIER_B_MIN_RVOL and 0.0 <= vwap_diff <= MAX_VWAP_DIFF_PCT:
        return "Tier B", "Tier B｜半注5%投機倉"
    return "Tier C", "Tier C｜觀察不開倉"


def fetch_hk_movers() -> tuple[list, list[dict], int, int]:
    """從 TradingView 抓取符合條件的港股異動標的（回傳文字清單與相容 intraday_csv 之結構化快照）"""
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
            "open",
            "high",
            "low",
            "volume",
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
    snapshots = []

    for idx, item in enumerate(rows, start=1):
        cols = item.get("d", [])
        if len(cols) < 7:
            skipped += 1
            continue
        code, name, close, chg, rvol, turnover, vwap = cols[:7]
        open_raw = cols[7] if len(cols) > 7 else None
        high_raw = cols[8] if len(cols) > 8 else None
        low_raw = cols[9] if len(cols) > 9 else None
        vol_raw = cols[10] if len(cols) > 10 else None

        ticker_str = f"{str(code).zfill(4)}.HK"
        print(f"[{idx}/{total_detected}] 檢查 {ticker_str} ({name})...")

        if close is None or vwap is None or vwap <= 0 or close < vwap:
            skipped += 1
            continue

        vwap_diff = round((close - vwap) / vwap * 100, 2)
        if MAX_VWAP_DIFF_PCT is not None and vwap_diff > MAX_VWAP_DIFF_PCT:
            print(f"    -> 跳過 {ticker_str}：VWAP 乖離 +{vwap_diff}% 超過初段上限 +{MAX_VWAP_DIFF_PCT}%（過濾 Tier C）")
            skipped += 1
            continue

        chg_val = float(chg) if chg is not None else 0.0
        rvol_val = float(rvol) if rvol is not None else 0.0
        close_val = float(close)
        vwap_val = float(vwap)

        tier_code, tier_hint = classify_signal_tier(rvol_val, vwap_diff)
        if tier_code == "Tier C":
            print(f"    -> 跳過 {ticker_str}：屬於 Tier C 低確定性訊號（RVOL={rvol_val:.2f}x, 乖離=+{vwap_diff}%）")
            skipped += 1
            continue

        if len(candidates) >= MAX_RESULTS:
            skipped += 1
            continue

        open_val = float(open_raw) if open_raw is not None else close_val
        high_val = float(high_raw) if high_raw is not None else close_val
        low_val = float(low_raw) if low_raw is not None else close_val
        vol_val = float(vol_raw) if vol_raw is not None else 0.0
        denom = 1.0 + chg_val / 100.0
        prev_close_val = round(close_val / denom, 4) if denom > 0 else close_val

        turnover_m = round((turnover or 0) / 1_000_000, 1)
        stage_tag = "初段乖離健康"
        chg_str = f"{chg_val:+.2f}%"
        ref_sl_px = round(close_val * (1.0 - DEFAULT_STOP_LOSS_PCT / 100.0), 3)
        ref_tp_px = round(close_val * (1.0 + TARGET_GROSS_TP_PCT / 100.0), 3)

        candidates.append(
            f"{ticker_str} ({name})｜現價: {close_val} ({chg_str})｜量比: {rvol_val:.2f}x｜成交額: {turnover_m}M HKD｜"
            f"VWAP: {vwap_val:.3f} (乖離: {vwap_diff:+.2f}%｜{stage_tag}｜{tier_hint})｜"
            f"基準參考: 止蝕 -{DEFAULT_STOP_LOSS_PCT:.1f}% (${ref_sl_px}) / 止賺 +{TARGET_GROSS_TP_PCT:.2f}% (${ref_tp_px})"
        )
        snapshots.append({
            "Ticker": ticker_str,
            "Open": round(open_val, 4),
            "High": round(high_val, 4),
            "Low": round(low_val, 4),
            "Close": round(close_val, 4),
            "Volume": round(vol_val, 0),
            "Prev_Close": prev_close_val,
            "RVOL": round(rvol_val, 2),
            "VWAP": round(vwap_val, 4),
            "Name": str(name or ""),
            "Chg_Pct": round(chg_val, 2),
            "Turnover_HKD": round(float(turnover or 0), 0),
            "VWAP_Diff_Pct": vwap_diff,
            "Signal_Tier": tier_code,
        })

    return candidates, snapshots, total_detected, skipped


def append_intraday_snapshots(snapshots: list[dict], now_hk: str) -> None:
    """將盤中候選股快照寫入 CSV（欄位直接對齊 backtest/hk_intraday_grid_backtest.py --mode intraday_csv）"""
    if not RECORD_SNAPSHOT_CSV or not snapshots:
        return
    try:
        os.makedirs(os.path.dirname(SNAPSHOT_CSV_PATH), exist_ok=True)
        file_exists = os.path.exists(SNAPSHOT_CSV_PATH)
        dt_clean = now_hk.replace(" HKT", "").strip()
        fieldnames = [
            "Ticker",
            "Datetime",
            "Open",
            "High",
            "Low",
            "Close",
            "Volume",
            "Prev_Close",
            "RVOL",
            "VWAP",
            "Name",
            "Chg_Pct",
            "Turnover_HKD",
            "VWAP_Diff_Pct",
            "Signal_Tier",
        ]
        with open(SNAPSHOT_CSV_PATH, "a", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            if not file_exists:
                writer.writeheader()
            for row in snapshots:
                writer.writerow({"Datetime": dt_clean, **row})
        print(f"[OK] 已記錄 {len(snapshots)} 筆盤中快照至 {SNAPSHOT_CSV_PATH}")
    except Exception as e:
        print(f"[WARN] 記錄盤中快照 CSV 失敗：{e}")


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


def build_prompt(candidates: list, now_hk: str, use_search: bool, is_intraday: bool) -> str:
    stock_list_text = "\n".join(candidates)
    search_instruction = (
        "請利用 Google Search 核查上述股票最新港交所公告與財經新聞，並檢視 60 日均線位置（剛突破 60 日線或企穩 60 日線之上為佳）及量價形態。"
        if use_search
        else "（目前為純量價技術分析模式，請根據股份性質、量比、成交額及 VWAP 乖離度分析，並提醒在富途公告欄及盤口核實消息與 60 日線位置。）"
    )
    session_rule = (
        "- 目前處於港股盤中有效交易時段：可評估即時條件觸發點位，並嚴格執行 **15:45 HKT 前全數平倉不過夜**。"
        if is_intraday
        else (
            "- **目前非港股盤中交易時段（已收市／午休／非交易日）**：此名單為盤面快照或收市後異動總結，**禁止發出當日 15:45 平倉指令**，"
            "請將結論定位為「次一交易日觀察名單」，並在點位說明中明確提醒**切勿直接以今日快照價市價追入**，須待下一個交易日開盤重算 VWAP 並核對「外盤 > 內盤」後再行評估。"
        )
    )
    exit_line = (
        "並提醒 15:45 HKT 前平倉不過夜。"
        if is_intraday
        else "並提醒僅作次一交易日觀察參考，切勿直接以今日快照價市價追入，待次日開盤重算 VWAP 確認。"
    )

    return f"""
你是一位港股即日波段（Day Trade）實戰交易分析師。現在是 {now_hk}，以下是已通過初段健康乖離濾網（VWAP 乖離 <= {MAX_VWAP_DIFF_PCT}%、排除 Tier C 低量高乖離追高股）的港股異動候選名單：

{stock_list_text}

{search_instruction}
交易目標與回測驗證紀律對齊：
{session_rule}
- 目標：在升勢初段捕捉具潛力股，評估是否具備爭取約 10% 淨利（毛利約 {TARGET_GROSS_TP_PCT}%）的向上空間，同時控制回吐風險。
- 定位提醒：突破或企穩 60 日線、量比配合、以及「外盤 > 內盤」屬確認／過濾項，非單一進場訊號；若即時乖離已拉闊超過 {EARLY_SWEET_SPOT_VWAP_DIFF_PCT}%，切忌盲目追高。
- 分級倉位與止蝕紀律：
  * 總投機倉上限 10%：僅 **Tier A（量比 >= {TIER_A_MIN_RVOL}x 且 VWAP 乖離 <= {EARLY_SWEET_SPOT_VWAP_DIFF_PCT}%）** 可配滿 10% 分注；**Tier B（量比 {TIER_B_MIN_RVOL}x ~ 2.99x 且 VWAP 乖離 <= {MAX_VWAP_DIFF_PCT}%）** 限半注（5%）介入。
  * 防洗盤止蝕基準：港股動量股日內波幅大，過窄止蝕（3%–5%）極易被正常震盪洗出，止蝕位應設於 **買入價減 6.5% 至 {DEFAULT_STOP_LOSS_PCT:.1f}%**（並嚴守單筆硬上限 -{HARD_MAX_STOP_LOSS_PCT:.1f}%），或關鍵時段跌穿 VWAP 結構即走。

請用繁體中文（香港財經習慣）輸出，**嚴禁任何客套開場白或自我介紹**，直接按以下格式輸出：
1. **先剔除所有 ETF、槓桿反向產品、權證**。若剔除後完全沒有個股，直接寫「目前無合資格個股，建議觀望」並結束。
2. 針對保留的個股（最多 3 隻），無論評為「黃金機會」或「次選觀察」，**都必須給出具體條件觸發點位**，逐一按以下 6 點列出：
   - **機會評級與初段動能**：[黃金機會 / 次選觀察] ＋ 一句話點出量價形態、VWAP 乖離（須在 {MAX_VWAP_DIFF_PCT}% 以內）及 60 日線位置（剛突破 60 日線或企穩 60 日線之上為加分項）。
   - **分級倉位與盤口核對清單**：標註所屬級別（Tier A 主攻上限 10% 倉 / Tier B 半注 5% 倉），並明確列出買入前必核對 3 項：(1) 企穩 VWAP 之上、(2) 量能延續性、(3) 富途盤口「外盤 > 內盤」主動買盤佔優。
   - **風險評估**：[低 / 中 / 高] ＋ 點出最大潛在風險（如細價股波動、配股抽水、60 日線／前高阻力回吐或乖離擴大反轉）。
   - **條件買入價**：給出具體價格（例如「突破日內高點 $X.XX 且企穩 VWAP 之上、乖離不超 {MAX_VWAP_DIFF_PCT}%、外盤 > 內盤才跟進」或「回踩 VWAP 附近 $X.XX 不破吸納」）。
   - **止蝕價**：明確價格（設於買入價減 6.5% 至 {DEFAULT_STOP_LOSS_PCT:.1f}% 區間以防正常洗盤，嚴守單筆上限 -{HARD_MAX_STOP_LOSS_PCT:.1f}%；若有效跌穿 VWAP 結構亦須果斷離場）。
   - **止賺價**：第一目標價（+5.0% 可考慮減半鎖利）與主目標價（+{TARGET_GROSS_TP_PCT}% 毛利，扣費後約 10% 淨利參考），{exit_line}
3. 最後用一行字列出「已剔除產品及原因」。
"""


def analyze_with_gemini(candidates: list, now_hk: str, is_intraday: bool) -> str:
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
                "contents": [{"parts": [{"text": build_prompt(candidates, now_hk, use_search, is_intraday)}]}],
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


def _post_telegram_message(msg_text: str) -> bool:
    """共用 Telegram 發送 helper（含重試與 Token 遮罩）"""
    if not TELEGRAM_ENABLED:
        print("[INFO] TELEGRAM_ENABLED 已停用，略過 Telegram 通知。")
        return False
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        print("[WARN] Telegram 環境變數尚未設定完整（需 TELEGRAM_BOT_TOKEN、TELEGRAM_CHAT_ID）。")
        return False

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
                print(f"[OK] 已發送 Telegram 通知至 chat_id={TELEGRAM_CHAT_ID}")
                return True
            safe_err = resp.text.replace(TELEGRAM_BOT_TOKEN, "***")[:200]
            print(f"[WARN] 第 {attempt} 次發送 Telegram 失敗 (HTTP {resp.status_code})：{safe_err}")
        except Exception as e:
            safe_msg = str(e).replace(TELEGRAM_BOT_TOKEN, "***")
            print(f"[WARN] 第 {attempt} 次發送 Telegram 異常：{safe_msg}")
        if attempt < RETRY_COUNT:
            time.sleep(RETRY_DELAY_SECONDS)
    return False


DEFAULT_EQUITY_HKD = float(os.environ.get("EQUITY_HKD", "400000") or 400000)
MIN_FEE_EFFICIENT_HKD = 15_000.0
KNOWN_HK_LOT_SIZES: dict[str, int] = {
    "0005.HK": 400, "0011.HK": 100, "0027.HK": 1000, "0175.HK": 1000,
    "0241.HK": 2000, "0268.HK": 1000, "0285.HK": 500, "0300.HK": 100,
    "0388.HK": 100, "0669.HK": 500, "0700.HK": 100, "0968.HK": 2000,
    "0981.HK": 500, "0992.HK": 2000, "1024.HK": 100, "1211.HK": 500,
    "1810.HK": 200, "2015.HK": 100, "2269.HK": 500, "2382.HK": 100,
    "2800.HK": 500, "3690.HK": 100, "3888.HK": 1000, "6078.HK": 200,
    "6181.HK": 100, "6869.HK": 500, "9618.HK": 50, "9660.HK": 600,
    "9868.HK": 100, "9888.HK": 50, "9988.HK": 100, "9999.HK": 100,
}


def _build_intraday_sizing_hint(ticker: str, price: float, tier_code: str, equity_hkd: float) -> str:
    """依總資產與 Tier A(10%)/Tier B(5%) 計算建議注碼與參考股數，避免買太少股蝕手續費"""
    if price <= 0 or equity_hkd <= 0:
        return "建議注碼：請按整手湊近 HK$20,000（免蝕手續費）"
    alloc = 0.10 if tier_code == "Tier A" else 0.05
    target_hkd = equity_hkd * alloc
    lot = KNOWN_HK_LOT_SIZES.get(ticker)
    if lot:
        lots = max(1, int(target_hkd // (price * lot)))
        shares = lots * lot
        actual_hkd = shares * price
        fee_warn = " ⚠️金額偏細易蝕手續費" if actual_hkd < MIN_FEE_EFFICIENT_HKD else ""
        return f"建議買入：{lots} 手（共 {shares:,} 股，約 HK${actual_hkd:,.0f}）{fee_warn}"
    approx_shares = int(target_hkd // price)
    return (
        f"建議注碼：約 HK${target_hkd:,.0f}（約 {approx_shares:,} 股，於富途按整手湊近；"
        f"單筆宜 ≥ HK${MIN_FEE_EFFICIENT_HKD:,.0f} 免蝕手續費）"
    )


def _minutes_to_force_exit(now_dt: datetime | None = None) -> int:
    ref = now_dt or datetime.now(ZoneInfo("Asia/Hong_Kong"))
    cutoff = ref.replace(hour=15, minute=45, second=0, microsecond=0)
    return int((cutoff - ref).total_seconds() // 60)


def send_fast_breakout_telegram_alert(
    new_snapshots: list[dict],
    now_hk: str,
    equity_hkd: float = DEFAULT_EQUITY_HKD,
    now_dt: datetime | None = None,
) -> bool:
    """本機快速輪詢專用：頂部標明即日 15:45 平倉要求，並計算建議注碼／股數避免蝕手續費"""
    if not new_snapshots:
        return False
    mins_left = _minutes_to_force_exit(now_dt)
    time_banner = f"⏰ 距 15:45 平倉僅餘 {mins_left} 分鐘" if mins_left > 0 else "⏰ 已臨近或超過 15:45 平倉時間"
    late_warn = "\n⚠️ 尾市餘時不足90分鐘，注意未必夠行+10.35%，切忌勉強追入！" if 0 < mins_left <= 90 else ""

    lines = [
        "【⚠️ 即日短炒｜必須今日 15:45 HKT 前平倉不過夜】",
        f"⚡ 港股盤中即時突破快訊｜{now_hk}",
        f"{time_banner}{late_warn}",
        "────────────────────",
    ]
    for row in new_snapshots[:5]:
        px = float(row.get("Close") or 0.0)
        sl_px = round(px * (1.0 - DEFAULT_STOP_LOSS_PCT / 100.0), 3)
        tp_px = round(px * (1.0 + TARGET_GROSS_TP_PCT / 100.0), 3)
        sizing_line = _build_intraday_sizing_hint(
            str(row.get("Ticker") or ""),
            px,
            str(row.get("Signal_Tier") or "Tier B"),
            equity_hkd,
        )
        lines.append(
            f"• {row.get('Ticker')} ({row.get('Name')}) | 現價:{px} ({row.get('Chg_Pct'):+.2f}%) | "
            f"{row.get('Signal_Tier')} | RVOL:{row.get('RVOL')}x | VWAP乖離:{row.get('VWAP_Diff_Pct'):+.2f}%\n"
            f"  {sizing_line}\n"
            f"  止蝕-{DEFAULT_STOP_LOSS_PCT:.1f}%({sl_px}) / 目標+{TARGET_GROSS_TP_PCT:.2f}%({tp_px})"
        )
    lines.append("────────────────────")
    lines.append("下單前核對：限價單｜外盤>內盤｜企穩VWAP｜15:45前必須平倉")
    return _post_telegram_message("\n".join(lines))


def send_telegram_alert_if_golden(
    ai_summary: str,
    candidates: list,
    now_hk: str,
    is_intraday: bool,
) -> tuple[bool, str]:
    """僅於有效盤中時段且 Gemini 分析包含「黃金機會」時發送 Telegram 通知，並回傳已記錄的 hash"""
    recorded_hash = _read_persisted_alert_hash()
    if not is_intraday:
        print("[INFO] 目前非港股有效盤中推播窗口（方案 B：09:30-11:30 / 13:00-13:45 HKT），略過盤中「黃金機會」Telegram 推播。")
        return False, recorded_hash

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
        f"【⚠️ 即日短炒｜必須今日 15:45 HKT 前平倉不過夜】\n"
        f"👑 【港股盤中黃金機會警示】\n"
        f"時間：{now_hk}\n"
        f"候選數：{len(candidates)} 隻（已過濾 Tier C，VWAP乖離<={MAX_VWAP_DIFF_PCT}%）\n"
        f"────────────────────\n"
        f"{trimmed_summary}\n"
        f"────────────────────\n"
        f"鐵律：Tier A 10%/Tier B 5%｜核對外盤>內盤｜止蝕6.5%~7%（上限-8%）｜止賺+10.35%｜15:45 前平倉"
    )

    if _post_telegram_message(msg_text):
        _record_sent_in_run(digest_hash)
        return True, digest_hash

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


def run_once(
    use_gemini: bool = True,
    equity_hkd: float = DEFAULT_EQUITY_HKD,
    window_mode: str = DEFAULT_INTRADAY_WINDOW_MODE,
) -> dict:
    """執行單次港股盤中掃描"""
    now_dt = datetime.now(ZoneInfo("Asia/Hong_Kong"))
    now_hk = now_dt.strftime("%Y-%m-%d %H:%M HKT")
    mode = normalize_window_mode(window_mode)
    is_intraday = is_intraday_market_session(now_dt, window_mode=mode)

    mode_banner = (
        "=== 港股即日投機 AI 戰情室（盤中模式） ==="
        if is_intraday
        else "=== 港股量價異動觀察清單（非盤中／次日觀察模式，切勿直接市價追入） ==="
    )
    discipline_line = (
        f"鐵律：僅做 Tier A(10%) / Tier B(5%)｜VWAP 乖離 <= {MAX_VWAP_DIFF_PCT}%｜止蝕 6.5%~{DEFAULT_STOP_LOSS_PCT:.1f}%（上限 -{HARD_MAX_STOP_LOSS_PCT:.1f}%）｜目標 +{TARGET_GROSS_TP_PCT}% 毛利（~10% 淨利）｜15:45 前平倉不過夜"
        if is_intraday
        else f"觀察紀律：僅作次日觀察｜切勿以今日快照價市價追入，次日開盤重算 VWAP 及核對外盤>內盤｜僅做 Tier A(10%) / Tier B(5%)｜止蝕 6.5%~{DEFAULT_STOP_LOSS_PCT:.1f}%（上限 -{HARD_MAX_STOP_LOSS_PCT:.1f}%）｜目標 +{TARGET_GROSS_TP_PCT}% 毛利"
    )

    header = [
        f"{mode_banner} ({now_hk})",
        discipline_line,
        "=" * 60,
    ]

    total = 0
    skipped = 0
    failed = 0
    candidates = []
    snapshots = []
    persisted_hash = _read_persisted_alert_hash()

    try:
        candidates, snapshots, total, skipped = fetch_hk_movers()
        if snapshots:
            append_intraday_snapshots(snapshots, now_hk)
    except Exception as e:
        failed = 1
        header.append(f"[ERROR] 掃描行情失敗：{e}")

    if not candidates:
        report_lines = header + [
            f"目前暫無同時符合「量比 >= {MIN_RVOL}x ＋ 成交 >= 1,500萬 ＋ 企穩 VWAP 且乖離 <= {MAX_VWAP_DIFF_PCT}%（Tier A/B）」的港股異動標的。"
        ]
    else:
        if use_gemini and GEMINI_API_KEY:
            ai_summary = analyze_with_gemini(candidates, now_hk, is_intraday)
            _, persisted_hash = send_telegram_alert_if_golden(ai_summary, candidates, now_hk, is_intraday)
            report_lines = (
                header
                + ["【一、Gemini 精選與買賣點位建議】", ai_summary, "\n" + "-" * 60, "【二、原始異動掃描池（僅 Tier A / Tier B）】"]
                + candidates
            )
        else:
            if is_intraday:
                send_fast_breakout_telegram_alert(snapshots, now_hk, equity_hkd=equity_hkd, now_dt=now_dt)
            report_lines = header + ["【原始異動掃描池（僅 Tier A / Tier B）】"] + candidates

    if persisted_hash:
        report_lines.append(f"\n[LAST_GOLDEN_ALERT_HASH: {persisted_hash}]")

    if write_output_safe(report_lines):
        print(f"[OK] 已更新 {OUTPUT_TXT_PATH}")
    else:
        failed += 1

    print("\n================ JOB SUMMARY ================")
    print(f"Session Mode   : {'INTRADAY' if is_intraday else 'NEXT_DAY_WATCH'}")
    print(f"Total Detected : {total}")
    print(f"Succeeded      : {len(candidates)}")
    print(f"Skipped        : {skipped}")
    print(f"Failed         : {failed}")
    print("=============================================")
    return {"is_intraday": is_intraday, "snapshots": snapshots, "candidates": candidates, "now_hk": now_hk}


def run_local_loop(
    interval_seconds: int = 120,
    use_gemini: bool = False,
    max_cycles: int = 0,
    equity_hkd: float = DEFAULT_EQUITY_HKD,
    window_mode: str = DEFAULT_INTRADAY_WINDOW_MODE,
) -> None:
    """本機盤中極速輪詢（Windows 鎖屏時維持運作，僅在有效推播窗口內於新 Tier A/B 標的出現時通知 Telegram）"""
    mode = normalize_window_mode(window_mode)
    window_desc = WINDOW_MODE_LABELS[mode]
    alerted_today: set[tuple[str, str]] = set()
    cycle = 0
    print(f"[LOOP] 啟動港股盤中本機輪詢（每 {interval_seconds} 秒檢查一次｜窗口方案 {mode}：{window_desc}｜總資產 HK${equity_hkd:,.0f}；Ctrl+C 停止）")
    while max_cycles <= 0 or cycle < max_cycles:
        cycle += 1
        now_dt = datetime.now(ZoneInfo("Asia/Hong_Kong"))
        now_hk = now_dt.strftime("%Y-%m-%d %H:%M HKT")
        trade_day = now_dt.strftime("%Y-%m-%d")

        if not is_intraday_market_session(now_dt, window_mode=mode):
            print(f"[{now_hk}] 非有效推播窗口（方案 {mode}：{window_desc}），待命休眠 {interval_seconds}s...")
        else:
            try:
                candidates, snapshots, _, _ = fetch_hk_movers()
                new_snaps = [s for s in snapshots if (trade_day, s["Ticker"]) not in alerted_today]
                if new_snaps:
                    print(f"[{now_hk}] 發現 {len(new_snaps)} 隻新 Tier A/B 突破股：{[s['Ticker'] for s in new_snaps]}")
                    append_intraday_snapshots(new_snaps, now_hk)
                    if use_gemini and GEMINI_API_KEY:
                        ai_summary = analyze_with_gemini(candidates, now_hk, True)
                        send_telegram_alert_if_golden(ai_summary, candidates, now_hk, True)
                    else:
                        send_fast_breakout_telegram_alert(new_snaps, now_hk, equity_hkd=equity_hkd, now_dt=now_dt)
                    for s in new_snaps:
                        alerted_today.add((trade_day, s["Ticker"]))
                else:
                    print(f"[{now_hk}] 盤中掃描完成：無新增 Tier A/B 突破（累計今日已提示 {len([k for k in alerted_today if k[0] == trade_day])} 隻）")
            except Exception as e:
                print(f"[{now_hk}] [WARN] 輪詢掃描異常：{e}")

        if max_cycles > 0 and cycle >= max_cycles:
            break
        time.sleep(max(15, interval_seconds))


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description="港股盤中異動掃描器")
    parser.add_argument("--loop", action="store_true", help="啟動本機盤中持續輪詢模式（預設僅跑一次）")
    parser.add_argument("--interval", type=int, default=120, help="輪詢間隔秒數（預設 120 秒）")
    parser.add_argument("--equity", type=float, default=DEFAULT_EQUITY_HKD, help="總資產 HKD，用於估算 Tier A/B 注碼與股數")
    parser.add_argument("--window", default=DEFAULT_INTRADAY_WINDOW_MODE, help="盤中推播窗口：A(僅早市09:30-11:30) / B(早市+13:00-13:45，預設) / C(至15:15)")
    parser.add_argument("--with-gemini", action="store_true", help="輪詢模式亦呼叫 Gemini 分析（預設純極速 Telegram 快訊）")
    args = parser.parse_args(argv)

    if args.loop:
        run_local_loop(
            interval_seconds=args.interval,
            use_gemini=args.with_gemini,
            equity_hkd=args.equity,
            window_mode=args.window,
        )
    else:
        run_once(use_gemini=True, equity_hkd=args.equity, window_mode=args.window)


if __name__ == "__main__":
    main()
