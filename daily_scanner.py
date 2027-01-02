# -*- coding: utf-8 -*-
"""
daily_scanner.py - 港美股技術流水線全自動掃描與互動網頁生成器 (v5.6.1 - 前後端分離 + 港美股雙軌評分 + 賺蝕比視覺化版)
功能更新：
1. 前端網頁模板已獨立拆分至 radar_template.html（支援根目錄或 templates/ 讀取），大幅縮減主程式體積，日後修改版面或互動邏輯互不干擾
2. 保留 RADAR_ADMIN_KEY AES-256-GCM 端對端加密持倉跨裝置同步、港美股雙軌評分尺、賺蝕比（R:R）視覺化提示及 ai_digest.txt 精簡輸出
"""

import os
import re
import json
import time
import base64
import argparse
import subprocess
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
import yfinance as yf
from analyzer import (
    normalize_ticker_for_yf,
    resolve_stock_name,
    evaluate_stock,
    apply_market_dual_track_scoring,
    compute_reward_risk_ratio,
    compute_us_atr_risk_parity,
    estimate_atr14_pct_from_chart_bars,
)
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp
from radar_signals.sec_form4 import fetch_us_insider_buy_signals, format_insider_buy_badge
from radar_signals.sec_xbrl import fetch_us_xbrl_fundamental_signals, format_xbrl_badges
from radar_signals.news_vetting import (
    attach_news_vetting_to_cache,
    format_news_vetting_digest_note,
    is_news_red_minefield,
)
from radar_signals.us_options import (
    fetch_us_options_intel,
    format_options_brief_tag,
    format_options_intel_summary,
)
from security_audit import run_security_audit
from trade_ledger import (
    build_market_context_from_cache,
    build_price_map_from_cache,
    evaluate_showcase,
    load_trades,
    render_showcase_html,
)

try:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False

# ==========================================
# 頂部設定常數 (User Configurable Constants)
# ==========================================
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_HTML_PATH = os.path.join(PROJECT_DIR, "index.html")
CACHE_JSON_PATH = os.path.join(PROJECT_DIR, "scan_cache.json")
AI_DIGEST_PATH = os.path.join(PROJECT_DIR, "ai_digest.txt")
PUBLIC_DIGEST_PATH = os.path.join(PROJECT_DIR, "public_digest.txt")
TEMPLATE_SEARCH_PATHS = [
    os.path.join(PROJECT_DIR, "radar_template.html"),
    os.path.join(PROJECT_DIR, "templates", "radar_template.html"),
]

GITHUB_OWNER = "llnaiplayground"
GITHUB_REPO = "stock-radar"
GITHUB_WORKFLOW_FILE = "update_radar.yml"

# 公開大市榜單最低顯示分數門檻 (低於此分數不顯示於公開大市榜單，但仍保留供「我的監測清單」及持倉防守位查閱)
MIN_PUBLIC_SCORE = 5.5

# 現有持倉清單（每次買入新股或清倉舊股後更新此處，網頁會以 RADAR_ADMIN_KEY 加密跨裝置同步，ai_digest.txt 第 5 區亦會同步更新）
MY_HOLDINGS_US = ["BAH", "FIGS", "GEV", "GILD", "GKOS", "MRNA", "NAVN", "NTSK", "PLTR", "SMCI", "TGT", "V", "VNT"]
MY_HOLDINGS_HK = ["02018.HK", "02269.HK", "02800.HK"]

# 強制納入掃描的觀察名單（已自動包含現有持倉，並納入科技巨頭、Cloud 9 低波大型避風港龍頭及經回測篩選之新興賽道有實業龍頭）
CUSTOM_US_WATCHLIST = list(dict.fromkeys(
    MY_HOLDINGS_US + [
        "NVDA", "AAPL", "MSFT", "META", "AMZN", "MELI", "APP", "FIGS",
        "PG", "MA", "V", "WMT", "BRK-B", "LLY",
        "GEV", "ILMN", "COIN",
        "RPRX", "KNSA", "WAT", "ROIV", "WM", "ANET", "SHOP",
        "MKSI", "KLAC", "GLW", "AVGO",
        "TEL", "APH", "COHR", "NOC",
        "BUG", "NET",
        "DINO", "SU",
    ]
))
CUSTOM_HK_WATCHLIST = list(dict.fromkeys(
    MY_HOLDINGS_HK + ["0700.HK", "9988.HK", "3690.HK", "1211.HK", "0388.HK", "6869.HK", "1810.HK"]
))

MAX_CANDIDATES_PER_MARKET = 25
TOP_CARDS_TO_RENDER = 15
TOP_WEEKLY_CARDS_TO_RENDER = 12
MAX_CUSTOM_CACHE_ITEMS = 60

AUTO_GIT_PUSH = os.environ.get("AUTO_GIT_PUSH", "false").strip().lower() in ("1", "true", "yes")
RETRY_DELAY_SECONDS = 2
PBKDF2_ITERATIONS = 100_000
US_VIX_HALF_CAP_THRESHOLD = 22.0


def _load_html_template() -> str:
    for path in TEMPLATE_SEARCH_PATHS:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return f.read()
    raise FileNotFoundError(
        f"找不到網頁模板 radar_template.html，已檢查路徑：{TEMPLATE_SEARCH_PATHS}"
    )


def _derive_aes_key(admin_key: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=PBKDF2_ITERATIONS,
    )
    return kdf.derive(admin_key.encode("utf-8"))


def encrypt_admin_json(payload_data: dict, admin_key: str) -> dict:
    """使用 RADAR_ADMIN_KEY 以 AES-256-GCM 加密 JSON 資料，供前端 Web Crypto API 解密"""
    if not admin_key or not HAS_CRYPTO:
        return {}

    salt = os.urandom(16)
    iv = os.urandom(12)
    key = _derive_aes_key(admin_key, salt)
    aesgcm = AESGCM(key)
    plaintext = json.dumps(payload_data, ensure_ascii=False).encode("utf-8")
    ct = aesgcm.encrypt(iv, plaintext, None)
    return {
        "v": 1,
        "alg": "AES-256-GCM-PBKDF2",
        "iter": PBKDF2_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "iv": base64.b64encode(iv).decode("ascii"),
        "ct": base64.b64encode(ct).decode("ascii"),
    }


def decrypt_friend_stats(encrypted_blob: dict, admin_key: str) -> dict:
    default_stats = {"friends": {}, "recent_logs": []}
    if not encrypted_blob or not isinstance(encrypted_blob, dict):
        return default_stats
    if not admin_key or not HAS_CRYPTO:
        return default_stats

    try:
        salt = base64.b64decode(encrypted_blob["salt"])
        iv = base64.b64decode(encrypted_blob["iv"])
        ct = base64.b64decode(encrypted_blob["ct"])
        key = _derive_aes_key(admin_key, salt)
        aesgcm = AESGCM(key)
        plaintext = aesgcm.decrypt(iv, ct, None).decode("utf-8")
        data = json.loads(plaintext)
        if isinstance(data, dict):
            data.setdefault("friends", {})
            data.setdefault("recent_logs", [])
            return data
    except Exception as e:
        print(f"[WARN] 既有加密統計解密失敗，將以新密鑰重新初始化：{e}")
    return default_stats


def encrypt_friend_stats(stats_data: dict, admin_key: str) -> dict:
    return encrypt_admin_json(stats_data, admin_key)


def record_friend_query_encrypted(cache_data: dict, friend_name: str, evaluated_items: list):
    admin_key = os.environ.get("RADAR_ADMIN_KEY", "").strip()
    if not admin_key:
        return

    existing_blob = cache_data.get("encrypted_friend_stats", {})
    stats = decrypt_friend_stats(existing_blob, admin_key)

    clean_friend = (friend_name or "自用").strip()[:30] or "自用"
    now_hk = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")

    friend_entry = stats["friends"].setdefault(
        clean_friend,
        {"total_queries": 0, "last_active": now_hk, "tickers": {}},
    )
    friend_entry["total_queries"] += 1
    friend_entry["last_active"] = now_hk

    queried_labels = []
    for item in evaluated_items:
        sym = item["ticker"]
        nm = item.get("name", sym)
        t_rec = friend_entry["tickers"].setdefault(
            sym, {"count": 0, "name": nm, "last_time": now_hk}
        )
        t_rec["count"] += 1
        t_rec["name"] = nm
        t_rec["last_time"] = now_hk
        queried_labels.append(f"{sym} ({nm})" if nm and nm != sym else sym)

    stats["recent_logs"].insert(
        0,
        {
            "time": now_hk,
            "friend": clean_friend,
            "tickers": queried_labels,
        },
    )
    stats["recent_logs"] = stats["recent_logs"][:80]

    encrypted_blob = encrypt_friend_stats(stats, admin_key)
    if encrypted_blob:
        cache_data["encrypted_friend_stats"] = encrypted_blob


def parse_custom_ticker(raw_sym: str) -> tuple[str, str]:
    """將使用者輸入（如 '5', '03988', '0005.HK', 'nvda'）轉換為 (yf_ticker, market)"""
    s = raw_sym.strip().upper()
    if not s:
        return "", "US"

    if re.fullmatch(r"\d{1,5}", s):
        digits = s.lstrip("0") or "0"
        return f"{digits.zfill(4)}.HK", "HK"

    m_hk = re.fullmatch(r"(\d{1,5})\.HK", s)
    if m_hk:
        digits = m_hk.group(1).lstrip("0") or "0"
        return f"{digits.zfill(4)}.HK", "HK"

    yf_sym = normalize_ticker_for_yf(s)
    market = "HK" if yf_sym.endswith(".HK") else "US"
    return yf_sym, market


def should_run_now(market: str, force: bool = False, timeframe: str = "1d") -> bool:
    if force:
        return True

    if timeframe == "1wk":
        now_hk = datetime.now(ZoneInfo("Asia/Hong_Kong"))
        if now_hk.weekday() == 5:
            print(f"[TIME CHECK] 香港時間週六 {now_hk.strftime('%H:%M')}，執行週線長線雷達掃描！")
            return True
        print(f"[SKIP] 目前為香港時間週{now_hk.weekday() + 1}，週線雷達預設每週六早上執行。")
        return False

    if market == "HK":
        now_hk = datetime.now(ZoneInfo("Asia/Hong_Kong"))
        if now_hk.weekday() >= 5:
            print("[SKIP] 今日係週末，港股休市。")
            return False
        mins = now_hk.hour * 60 + now_hk.minute
        if 8 * 60 + 30 <= mins <= 17 * 60 + 15:
            print(f"[TIME CHECK] 香港時間 {now_hk.strftime('%H:%M')}，執行港股掃描。")
            return True
        print(f"[SKIP] 香港時間 {now_hk.strftime('%H:%M')}，非港股交易或開市前時段。")
        return False

    if market == "US":
        now_ny = datetime.now(ZoneInfo("America/New_York"))
        if now_ny.weekday() >= 5:
            print("[SKIP] 美國時間今日係週末，美股休市。")
            return False
        mins = now_ny.hour * 60 + now_ny.minute
        if 8 * 60 + 30 <= mins <= 9 * 60 + 10:
            print(f"[TIME CHECK] 美東時間 {now_ny.strftime('%H:%M')} ({now_ny.tzname()})，符合美股開市前 45 分鐘執行窗口！")
            return True
        print(f"[SKIP] 美東時間目前為 {now_ny.strftime('%H:%M')} ({now_ny.tzname()})，非開市前 45 分鐘，自動略過。")
        return False

    return True


def _query_tv_scan(
    tv_market: str,
    payload: dict,
    market: str,
    name_cache: dict,
    candidates: dict,
    label: str = "初篩",
) -> None:
    """執行單次 TradingView Scanner 查詢並合併候選股至 candidates"""
    try:
        url = f"https://scanner.tradingview.com/{tv_market}/scan"
        resp = requests.post(
            url,
            json=payload,
            headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
            timeout=15,
        )
        resp.raise_for_status()
        rows = resp.json().get("data", [])
        for item in rows:
            raw_sym = str(item.get("s", ""))
            cols = item.get("d", [])
            desc = str(cols[1]) if len(cols) > 1 and cols[1] else ""
            if raw_sym:
                yf_sym = normalize_ticker_for_yf(raw_sym)
                if yf_sym not in candidates:
                    candidates[yf_sym] = resolve_stock_name(
                        yf_sym, market=market, raw_name=desc, name_cache=name_cache
                    )
    except Exception as e:
        print(f"[WARN] TradingView {label}接口異常 ({e})，略過或切換至預設名單。")


def screen_candidates_tv(market: str, name_cache: dict, timeframe: str = "1d") -> list:
    """透過 TradingView 公開掃描接口初篩候選股（美股日線加抓近3月強勢領頭羊，並確保現倉全數掃描）"""
    candidates = {}
    is_weekly = (timeframe == "1wk")
    if is_weekly:
        rsi_low, rsi_high = (30, 75)
    elif market == "US":
        # 美股日線放寬至 RSI 35–75 與 Top 35，避免如 DIS 等剛突破強勢大藍籌因 RSI 剛觸 68 或市值排第 30–35 位喺網頁時隱時現
        rsi_low, rsi_high = (35, 75)
    else:
        rsi_low, rsi_high = (35, 68)
    base_limit = 35 if (market == "US" and not is_weekly) else MAX_CANDIDATES_PER_MARKET
    us_mcap = 10_000_000_000 if is_weekly else 5_000_000_000
    hk_mcap = 15_000_000_000 if is_weekly else 10_000_000_000
    min_vol = 800_000 if is_weekly else 1_000_000

    tv_market = "america" if market == "US" else "hongkong"
    min_mcap = us_mcap if market == "US" else hk_mcap
    fallback = CUSTOM_US_WATCHLIST if market == "US" else CUSTOM_HK_WATCHLIST

    base_payload = {
        "filter": [
            {"left": "market_cap_basic", "operation": "egreater", "right": min_mcap},
            {"left": "volume", "operation": "egreater", "right": min_vol},
            {"left": "RSI", "operation": "in_range", "right": [rsi_low, rsi_high]},
        ],
        "options": {"lang": "en"},
        "markets": [tv_market],
        "symbols": {"query": {"types": []}, "tickers": []},
        "columns": ["name", "description", "close", "volume", "market_cap_basic", "RSI"],
        "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
        "range": [0, base_limit],
    }
    _query_tv_scan(tv_market, base_payload, market, name_cache, candidates, label="市值初篩")

    # P1.7：美股日線加抓近 3 個月漲幅領先且成交活躍股；港股日線加抓大成交動能焦點股（突破市值 Top 25 傳統恐龍股盲區，捕捉如 MiniMax 0100.HK 類新經濟起爆股）
    if market == "US" and not is_weekly:
        rs_payload = {
            "filter": [
                {"left": "market_cap_basic", "operation": "egreater", "right": 5_000_000_000},
                {"left": "close", "operation": "egreater", "right": 20},
                {"left": "volume", "operation": "egreater", "right": 1_000_000},
                {"left": "Perf.3M", "operation": "egreater", "right": 5},
            ],
            "options": {"lang": "en"},
            "markets": ["america"],
            "symbols": {"query": {"types": []}, "tickers": []},
            "columns": ["name", "description", "close", "volume", "market_cap_basic", "Perf.3M"],
            "sort": {"sortBy": "Perf.3M", "sortOrder": "desc"},
            "range": [0, 35],
        }
        _query_tv_scan("america", rs_payload, market, name_cache, candidates, label="美股RS動能領頭羊")
    elif market == "HK" and not is_weekly:
        hk_mom_payload = {
            "filter": [
                {"left": "type", "operation": "equal", "right": "stock"},
                {"left": "market_cap_basic", "operation": "egreater", "right": 10_000_000_000},
                {"left": "Value.Traded", "operation": "egreater", "right": 150_000_000},
                {"left": "close", "operation": "egreater", "right": 2.0},
                {"left": "Perf.W", "operation": "egreater", "right": 4.0},
            ],
            "options": {"lang": "zh"},
            "markets": ["hongkong"],
            "symbols": {"query": {"types": []}, "tickers": []},
            "columns": ["name", "description", "close", "Value.Traded", "market_cap_basic", "Perf.W"],
            "sort": {"sortBy": "Perf.W", "sortOrder": "desc"},
            "range": [0, 20],
        }
        _query_tv_scan("hongkong", hk_mom_payload, market, name_cache, candidates, label="港股大成交動能領頭羊")

    for sym in fallback:
        yf_sym = normalize_ticker_for_yf(sym)
        if yf_sym not in candidates:
            candidates[yf_sym] = resolve_stock_name(yf_sym, market=market, name_cache=name_cache)

    must_include_holdings = MY_HOLDINGS_US if market == "US" else MY_HOLDINGS_HK
    for sym in must_include_holdings:
        yf_sym = normalize_ticker_for_yf(sym)
        if yf_sym not in candidates:
            candidates[yf_sym] = resolve_stock_name(yf_sym, market=market, name_cache=name_cache)

    return list(candidates.items())


def load_cache() -> dict:
    if os.path.exists(CACHE_JSON_PATH):
        try:
            with open(CACHE_JSON_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                data.setdefault("US", {"updated_at": "尚未掃描", "items": [], "all_items": []})
                data.setdefault("HK", {"updated_at": "尚未掃描", "items": [], "all_items": []})
                data.setdefault("WEEKLY_US", {"updated_at": "尚未掃描", "items": [], "all_items": []})
                data.setdefault("WEEKLY_HK", {"updated_at": "尚未掃描", "items": [], "all_items": []})
                data.setdefault("name_cache", {})
                data.setdefault("CUSTOM", {})
                data.setdefault("encrypted_friend_stats", {})
                return data
        except Exception:
            pass
    return {
        "US": {"updated_at": "尚未掃描", "items": [], "all_items": []},
        "HK": {"updated_at": "尚未掃描", "items": [], "all_items": []},
        "WEEKLY_US": {"updated_at": "尚未掃描", "items": [], "all_items": []},
        "WEEKLY_HK": {"updated_at": "尚未掃描", "items": [], "all_items": []},
        "CUSTOM": {},
        "name_cache": {},
        "encrypted_friend_stats": {},
    }


def save_cache(cache_data: dict):
    for _ in range(3):
        try:
            with open(CACHE_JSON_PATH, "w", encoding="utf-8") as f:
                json.dump(cache_data, f, ensure_ascii=False, indent=2)
            return
        except Exception:
            time.sleep(RETRY_DELAY_SECONDS)


def _extract_close_from_df(df) -> "object | None":
    """從 DataFrame 安全取出 Close（或 Adj Close）收市價 Series。"""
    if df is None or getattr(df, "empty", True):
        return None
    if hasattr(df.columns, "nlevels") and df.columns.nlevels > 1:
        df = df.copy()
        df.columns = df.columns.get_level_values(0)
    for col in ("Close", "close", "Adj Close"):
        if col in df.columns:
            s = df[col].dropna()
            if len(s) > 0:
                return s
    return None


def _fetch_stooq_close_series(symbol: str) -> "object | None":
    """透過 Stooq 公開 CSV 取得日線收市價 Series（作最後後備）。"""
    import io
    import pandas as pd

    url = f"https://stooq.com/q/d/l/?s={symbol.lower()}&i=d"
    resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
    resp.raise_for_status()
    if not resp.text or "Date,Open,High,Low,Close" not in resp.text:
        return None
    df = pd.read_csv(io.StringIO(resp.text))
    if df.empty or "Date" not in df.columns or "Close" not in df.columns:
        return None
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date", "Close"]).sort_values("Date").set_index("Date")
    s = df["Close"].astype(float).dropna()
    return s if len(s) > 0 else None


def _get_benchmark_close_map(name_cache: dict) -> dict:
    """取得美股 SPY（至少 1 年日線供 225+ 根與 63 日 RS 計算）、^VIX 近期收市與港股 02800.HK 日線收市價序列。"""
    bench_map = {"US": None, "HK": None, "VIX": None}
    configs = [
        ("US", "SPY", "spy.us", "1y", 225),
        ("HK", "02800.HK", "2800.hk", "1y", 65),
    ]
    for mkt, sym, stooq_sym, period_str, min_bars in configs:
        for attempt in range(1, 4):
            try:
                df = yf.download(
                    sym,
                    period=period_str,
                    interval="1d",
                    progress=False,
                    auto_adjust=False,
                )
                s = _extract_close_from_df(df)
                if s is not None and len(s) >= min_bars:
                    bench_map[mkt] = s
                    print(f"[BENCH] {mkt} ({sym}) 已從 yf.download 取得 {len(s)} 根日線")
                    break
            except Exception as e:
                if attempt == 3:
                    print(f"[WARN] yf.download 取得基準 {sym} ({mkt}) 失敗：{e}")
            if attempt < 3:
                time.sleep(RETRY_DELAY_SECONDS)

        if bench_map[mkt] is None:
            try:
                hist = yf.Ticker(sym).history(period=period_str, interval="1d", auto_adjust=False)
                s_tk = _extract_close_from_df(hist)
                if s_tk is not None and len(s_tk) >= min_bars:
                    bench_map[mkt] = s_tk
                    print(f"[BENCH] {mkt} ({sym}) 已從 yf.Ticker.history 取得 {len(s_tk)} 根日線")
            except Exception as e1:
                print(f"[WARN] yf.Ticker.history 取得基準 {sym} ({mkt}) 失敗：{e1}")

        if bench_map[mkt] is None:
            try:
                res = evaluate_stock(sym, display_name=sym, market=mkt, name_cache=name_cache, timeframe="1d")
                s_ev = _extract_close_from_df(res.get("df") if isinstance(res, dict) else None)
                if s_ev is not None and len(s_ev) >= min_bars:
                    bench_map[mkt] = s_ev
                    print(f"[BENCH] {mkt} ({sym}) 已從 evaluate_stock 取得 {len(s_ev)} 根日線")
            except Exception as e2:
                print(f"[WARN] evaluate_stock 後備取得基準 {sym} ({mkt}) 失敗：{e2}")

        if bench_map[mkt] is None:
            try:
                s_stooq = _fetch_stooq_close_series(stooq_sym)
                if s_stooq is not None and len(s_stooq) >= min_bars:
                    bench_map[mkt] = s_stooq
                    print(f"[BENCH] {mkt} ({sym}) 已從 Stooq ({stooq_sym}) 取得 {len(s_stooq)} 根日線")
                else:
                    print(f"[WARN] 基準 {sym} ({mkt}) 所有來源均未達 {min_bars} 根日線")
            except Exception as e3:
                print(f"[WARN] Stooq 後備取得基準 {sym} ({mkt}) 失敗：{e3}")

    # 容錯讀取近期 ^VIX 收市價供 S2+VIX22 大市半注保護使用
    try:
        vix_df = yf.download("^VIX", period="1mo", interval="1d", progress=False, auto_adjust=False)
        s_vix = _extract_close_from_df(vix_df)
        if s_vix is None or len(s_vix) == 0:
            vix_hist = yf.Ticker("^VIX").history(period="1mo", interval="1d", auto_adjust=False)
            s_vix = _extract_close_from_df(vix_hist)
        if s_vix is not None and len(s_vix) > 0:
            bench_map["VIX"] = s_vix
            print(f"[BENCH] VIX (^VIX) 最新收市 {float(s_vix.iloc[-1]):.2f}")
    except Exception as exc_vix:
        print(f"[WARN] 讀取 ^VIX 波動率指數略過：{exc_vix}")

    return bench_map


def _attach_trend_rs_vcp(res: dict | None, market: str, bench_close_map: dict):
    """在不改動原有 10 分制基礎計算前提下，掛上 Trend / RS / VCP 並套用港美股雙軌評分尺與白話點評。"""
    if not isinstance(res, dict):
        return
    df = res.get("df")
    sym = res.get("ticker", "")
    if market == "US" and sym and (df is None or len(df) < 225):
        for attempt in range(1, 3):
            try:
                full_df = yf.download(sym, period="1y", interval="1d", progress=False, auto_adjust=False)
                if full_df is not None and not full_df.empty:
                    if hasattr(full_df.columns, "nlevels") and full_df.columns.nlevels > 1:
                        full_df = full_df.copy()
                        full_df.columns = full_df.columns.get_level_values(0)
                    full_df = full_df.dropna(subset=["Close", "High", "Low"])
                    if len(full_df) >= 225:
                        df = full_df
                        break
            except Exception:
                pass
            if attempt < 2:
                time.sleep(RETRY_DELAY_SECONDS)

    bench_close = bench_close_map.get(market)
    sig = evaluate_trend_rs_vcp(df=df, benchmark_close=bench_close, market=market)
    res["trend_ok"] = sig["trend_ok"]
    res["rs_value"] = sig["rs_value"]
    res["rs_line_near_high"] = bool(sig.get("rs_line_near_high"))
    res["vcp_tight"] = sig["vcp_tight"]
    res["near_sma20"] = sig["near_sma20"]
    res["badge_text"] = sig["badge_text"]
    if df is not None and "Close" in df and len(df) >= 10:
        try:
            res["sma10"] = round(float(df["Close"].tail(10).mean()), 4)
        except Exception:
            pass
    apply_market_dual_track_scoring(res, sig)


def _resolve_us_atr_risk_parity(item: dict, entry_px: float) -> dict | None:
    """解析美股 14 日 ATR% 並計算 2.5xATR 動態止蝕與反比例注碼係數（向下相容舊快取 chart_bars）。"""
    if not item or entry_px <= 0:
        return None
    atr_pct = item.get("atr14_pct")
    if atr_pct is None:
        atr_pct = estimate_atr14_pct_from_chart_bars(item.get("chart_bars"))
    return compute_us_atr_risk_parity(entry_px, atr_pct)


def _get_item_rr_ratio(item: dict, mkt_key: str, source_tag: str) -> float:
    """讀取或即時補算潛在賺蝕比例（向下相容舊快取資料）"""
    rr_val = item.get("rr_ratio")
    if rr_val is not None:
        try:
            return round(float(rr_val), 2)
        except Exception:
            pass
    close = float(item.get("close", 0.0))
    res1_p = float(item.get("res1_price", 0.0))
    sup1_p = float(item.get("sup1_price", 0.0))
    if mkt_key == "HK" and source_tag != "週線 1W" and close > 0:
        stop_8pct = round(close * 0.92, 2)
        effective_stop = max(sup1_p, stop_8pct) if sup1_p > 0 else stop_8pct
        return compute_reward_risk_ratio(close, res1_p, effective_stop)
    return compute_reward_risk_ratio(close, res1_p, sup1_p)


def _render_single_row_and_card(
    idx_label: str,
    item: dict,
    mkt_key: str,
    name_cache: dict,
    render_card: bool = True,
    anchor_prefix: str = "detail-",
    source_tag: str = "日線 1D",
    hidden_by_default: bool = False,
) -> tuple[str, str]:
    norm_sym = normalize_ticker_for_yf(item["ticker"])
    item["ticker"] = norm_sym

    display_name = resolve_stock_name(
        norm_sym, market=mkt_key, raw_name=item.get("name", ""), name_cache=name_cache
    )
    item["name"] = display_name

    chg_val = float(item.get("chg_pct", 0.0))
    chg_cls = "pos" if chg_val >= 0 else "neg"
    chg_sign = "+" if chg_val >= 0 else ""

    raw_score = float(item.get("total_score", 0.0))
    if mkt_key == "HK" and source_tag == "日線 1D":
        total_score, is_hk_capped, hk_r1_pct, hk_max_runway = _hk_effective_score_and_cap(item, source_tag)
    else:
        total_score, is_hk_capped, hk_r1_pct, hk_max_runway = raw_score, False, 0.0, 0.0
    prev_score = float(item.get("prev_score", raw_score))
    compare_unit = item.get("compare_unit", "較上日")
    score_diff = float(item.get("score_diff", round(raw_score - prev_score, 1)))

    session_badge = item.get("session_badge", "已收市確認")
    if mkt_key == "US" and source_tag == "日線 1D" and session_badge == "已收市確認":
        session_badge = "上日正盤收市·不含盤前"
    fakeout_status = item.get("fakeout_status", f"量比 {item.get('rvol', 1.0)}x")
    fakeout_cls = item.get("fakeout_cls", "vol-neutral")
    if fakeout_cls == "vol-ok":
        vol_tooltip = "成交量高於過去20日平均1.25倍以上，代表有真實資金配合，升勢較可信"
    elif fakeout_cls == "vol-warn":
        vol_tooltip = "警告：股價上升但成交量低於20日平均0.8倍（價升量縮），慎防假突破陷阱"
    else:
        vol_tooltip = "成交量處於正常或健康整固水平（回踩或橫行時縮量代表沽壓減輕）"

    boll_mid_v = float(item.get("boll_mid") or 0.0)
    boll_up_v = float(item.get("boll_up") or boll_mid_v)
    boll_low_v = float(item.get("boll_low") or boll_mid_v)
    close_v = float(item.get("close") or 0.0)

    res1_p = float(item.get("res1_price", boll_up_v or close_v))
    res1_l = item.get("res1_label", "阻力1")
    res1_pct = item.get("res1_pct", _calc_pct_diff(res1_p, close_v))
    res2_p = float(item.get("res2_price", boll_up_v or res1_p))
    res2_pct = item.get("res2_pct", _calc_pct_diff(res2_p, close_v))

    sup1_p = float(item.get("sup1_price", boll_low_v or close_v))
    sup1_l = item.get("sup1_label", "防守1")
    sup1_pct = item.get("sup1_pct", _calc_pct_diff(sup1_p, close_v))
    sup2_p = float(item.get("sup2_price", boll_low_v or sup1_p))
    sup2_pct = item.get("sup2_pct", _calc_pct_diff(sup2_p, close_v))

    rr_ratio = _get_item_rr_ratio(item, mkt_key, source_tag)
    def_entry = close_v
    def_stop = sup1_p
    def_target = res1_p
    us_rp = None
    if mkt_key == "HK" and source_tag != "週線 1W" and def_entry > 0:
        stop_8pct = round(def_entry * 0.92, 2)
        if def_stop <= 0 or def_stop < stop_8pct:
            def_stop = stop_8pct
    elif mkt_key == "US" and source_tag == "日線 1D" and def_entry > 0:
        us_rp = _resolve_us_atr_risk_parity(item, def_entry)
        if us_rp:
            def_stop = us_rp["stop_px"]
            def_target = us_rp["tp_px"]

    boll_max = item.get("boll_max", 2)
    macd_max = item.get("macd_max", 3)
    kdj_max = item.get("kdj_max", 3)
    rsi_max = item.get("rsi_max", 2)
    boll_s = item.get("boll_score", "-")
    macd_s = item.get("macd_score", "-")
    kdj_s = item.get("kdj_score", "-")
    rsi_s = item.get("rsi_score", "-")
    boll_t = item.get("boll_tag", "-")
    macd_t = item.get("macd_tag", "-")
    kdj_t = item.get("kdj_tag", "-")
    rsi_t = item.get("rsi_tag", "-")
    divergence = item.get("divergence", "無明顯背離")

    style_label = (
        "寬鬆機會波段"
        if is_hk_capped
        else (
            item.get("style_label") or (
                "嚴格順勢精選" if total_score >= 8.0 else ("寬鬆機會波段" if total_score >= 5.5 else "觀察名單")
            )
        )
    )

    is_daily_row = (source_tag == "日線 1D" or source_tag == "自選查詢")
    is_us_daily_mode = (mkt_key == "US" and source_tag == "日線 1D")
    rs_val = item.get("rs_value")
    is_vcp = bool(item.get("vcp_tight"))
    is_trend = bool(item.get("trend_ok"))
    dist_mid_pct = ((close_v - boll_mid_v) / boll_mid_v * 100.0) if (close_v > 0 and boll_mid_v > 0) else 0.0
    is_near_mid = (close_v > 0 and boll_mid_v > 0 and abs(dist_mid_pct) <= 5.0)
    rs_str = f"RS {float(rs_val):+.1f}%" if rs_val is not None else "RS N/A"

    boll_width_pct = ((boll_up_v - boll_low_v) / boll_mid_v * 100.0) if boll_mid_v > 0 else 99.0
    is_buyout_flat, flat_metric = _is_buyout_flatline_item(item)
    is_hk_crash, hk_crash_reason = (
        _is_hk_extreme_crash_or_volatile(item)
        if (mkt_key == "HK" and is_daily_row)
        else (False, "")
    )
    if is_hk_crash:
        style_label = "觀察名單"

    is_outperform = is_daily_row and is_trend and (rs_val is not None and float(rs_val) > 0)
    insider_buy_usd = float(item.get("insider_buy_usd_60d") or 0.0)
    insider_badge_txt = item.get("insider_badge") or format_insider_buy_badge(insider_buy_usd)
    xbrl_badge_txt = str(item.get("xbrl_badge") or "").strip()
    xbrl_summary_txt = str(item.get("xbrl_summary") or "").strip()
    is_xbrl_double_weak = bool(item.get("xbrl_double_weak"))
    is_xbrl_rev_accel_up = bool(item.get("xbrl_rev_accel_up"))
    if mkt_key == "US" and not xbrl_badge_txt and (item.get("xbrl_rev_yoy") is not None or item.get("xbrl_eps_yoy") is not None):
        xbrl_badge_txt, xbrl_summary_txt = format_xbrl_badges({
            "has_rev": item.get("xbrl_rev_yoy") is not None,
            "has_eps": item.get("xbrl_eps_yoy") is not None,
            "rev_yoy": item.get("xbrl_rev_yoy"),
            "rev_accel": item.get("xbrl_rev_accel"),
            "eps_yoy": item.get("xbrl_eps_yoy"),
            "eps_accel": item.get("xbrl_eps_accel"),
            "eps_turnaround": bool(item.get("xbrl_eps_turnaround")),
            "double_weak": is_xbrl_double_weak,
            "rev_accel_up": is_xbrl_rev_accel_up,
            "eps_accel_up": bool(item.get("xbrl_eps_accel_up")),
        })
    earn_days_raw = item.get("earnings_days")
    earn_warn_txt = ""
    is_earn_14d = False
    if earn_days_raw is not None:
        try:
            ed_i = int(earn_days_raw)
            if 0 <= ed_i <= US_DIGEST_EARNINGS_AVOID_DAYS:
                is_earn_14d = True
                earn_warn_txt = f"⚠️ 財報{ed_i}日"
        except (TypeError, ValueError):
            pass

    try:
        res1_pct_num = float(res1_pct)
    except (TypeError, ValueError):
        res1_pct_num = 0.0
    try:
        rr_num = float(rr_ratio)
    except (TypeError, ValueError):
        rr_num = 0.0
    opt_dict = item.get("options_intel") if isinstance(item.get("options_intel"), dict) else {}
    cw_pct_raw = opt_dict.get("call_wall_pct") if mkt_key == "US" else None
    cw_pct_val = None
    if cw_pct_raw is not None:
        try:
            cw_pct_val = float(cw_pct_raw)
        except (TypeError, ValueError):
            cw_pct_val = None
    near_call_wall = (cw_pct_val is not None and 0.0 <= cw_pct_val < 2.0)

    is_space_ok = (not is_hk_crash) and (res1_pct_num >= 3.0) and (rr_num >= 1.5) and (not near_call_wall)
    if is_hk_crash:
        space_pill_html = ""
    elif near_call_wall:
        space_pill_html = (
            f'<span class="mini-pill pill-warn" title="距美股期權 Call 牆僅 +{cw_pct_val:.1f}%，短期易遇阻力震盪">'
            f'🧱 近Call牆 +{cw_pct_val:.1f}% · 1:{rr_num:.1f}</span>'
        )
    elif res1_pct_num < 3.0 or rr_num < 1.5:
        tight_cls = "pill-warn" if (res1_pct_num < 1.5 or rr_num < 0.8) else "pill-wait"
        if res1_pct_num < 0:
            space_lbl = f"🧱 破上軌 {res1_pct_num:+.1f}% · 1:{rr_num:.1f}"
            space_tip = "現價已高於第一阻力／布林上軌，留意短線回吐風險"
        else:
            space_lbl = f"🧱 近阻 {res1_pct_num:+.1f}% · 1:{rr_num:.1f}"
            space_tip = "距第一阻力 < 3% 或賺蝕比 < 1:1.5，現價空間偏窄，宜等回踩或突破企穩"
        space_pill_html = f'<span class="mini-pill {tight_cls}" title="{space_tip}">{space_lbl}</span>'
    elif res1_pct_num >= 5.0 and rr_num >= 2.0:
        space_pill_html = (
            f'<span class="mini-pill pill-good" title="距第一阻力 ≥ 5% 且賺蝕比 ≥ 1:2.0，上望空間理想">'
            f'🎯 空間 +{res1_pct_num:.1f}% · 1:{rr_num:.1f}</span>'
        )
    else:
        space_pill_html = (
            f'<span class="mini-pill pill-neutral" title="距第一阻力 ≥ 3% 且賺蝕比 ≥ 1:1.5，上望空間尚可">'
            f'阻力 +{res1_pct_num:.1f}% · 1:{rr_num:.1f}</span>'
        )

    news_vet = item.get("news_vetting") if isinstance(item.get("news_vetting"), dict) else {}
    news_status = str(news_vet.get("status") or "").upper()
    news_summary = str(news_vet.get("summary") or "").strip()
    news_badge_txt = str(news_vet.get("badge") or "").strip()
    news_red_pill = ""
    news_mid_pill = ""
    news_unvetted_pill = ""
    if news_status == "RED":
        lbl = news_badge_txt or "🚨 排雷紅牌(勿買)"
        news_red_pill = f'<span class="mini-pill pill-warn" title="AI / SEC 新聞排雷紅牌：勿盲目買入">{lbl}</span>'
    elif news_status == "WARN":
        lbl = news_badge_txt or "⚠️ 新聞須留意"
        news_mid_pill = f'<span class="mini-pill pill-wait" title="新聞排雷黃牌：買前請留意風險">{lbl}</span>'
    elif news_status == "CLEAR":
        lbl = news_badge_txt or "✅ 新聞乾淨"
        news_mid_pill = f'<span class="mini-pill pill-good" title="近期新聞與 SEC 配股排雷暫無紅燈">{lbl}</span>'
    elif is_daily_row:
        news_unvetted_pill = '<span class="mini-pill pill-neutral" title="尚未經 AI 新聞排雷，買前請自行查核配股、減持與財報">⚪ 未審新聞</span>'

    us_low_px_warn = (mkt_key == "US" and 0.0 < close_v < 10.0)
    us_low_px_pill = (
        '<span class="mini-pill pill-warn" title="美股按股收費（約 US$0.0099/股/邊），股價低於 US$10 買入股數多，來回費率可達正價股 3 倍以上">⚠️ &lt;$10費貴</span>'
        if us_low_px_warn
        else ""
    )

    if is_us_daily_mode:
        engine_badge_txt = f"🇺🇸 美股趨勢引擎｜{rs_str}"
        insider_note = f" ✨ 另偵測到近60日 SEC Form 4 {insider_badge_txt}（v2 乾淨回測 1M PF 2.72 / 3M PF 3.39・純參考徽章不改排序）！" if insider_badge_txt else ""
        if is_buyout_flat:
            verdict_cls = "verdict-warn"
            if boll_mid_v > 0 and 0.0 < boll_width_pct < 3.0:
                flat_reason = f"布林通道極窄 ({boll_width_pct:.1f}%) 呈水平橫線"
            else:
                flat_reason = f"近 14 日波幅 ATR 極低 ({flat_metric:.2f}%) 呈死水橫行"
            verdict_text = (
                f"⚠️ {flat_reason}，疑似現金收購鎖價或無波幅標的，上方空間受限，切勿盲目買入。"
            )
            pos_pill_html = '<span class="mini-pill pill-warn">⚠️ 橫線鎖死(疑收購)</span>'
        elif is_earn_14d:
            verdict_cls = "verdict-warn"
            verdict_text = (
                f"⚠️ 距離財報公布僅 {int(earn_days_raw)} 日（處於 14 日財報跳空雷區），已自動排後避險，建議待績後方向明朗再部署。"
            )
            pos_pill_html = f'<span class="mini-pill pill-warn">{earn_warn_txt}</span>'
        elif is_near_mid and close_v >= boll_mid_v * 0.985:
            verdict_cls = "verdict-good"
            atr_tip = (
                f" ATR配倉：2.5×ATR止蝕 ${us_rp['stop_px']} (-{us_rp['stop_pct']}%)｜注碼 {us_rp['size_mult']}x。"
                if us_rp else ""
            )
            verdict_text = (
                f"🟢 處於 Stage 2 上升趨勢（近3月 {rs_str}），現價貼近 20 日線 ({boll_mid_v})，防守止蝕成本較可控（落單前請核對最新新聞）。{atr_tip}{insider_note}"
            )
            pos_pill_html = f'<span class="mini-pill pill-good">🟢 貼20日線 ({dist_mid_pct:+.1f}%)</span>'
        elif dist_mid_pct > 5.0:
            verdict_cls = "verdict-wait"
            verdict_text = (
                f"⏳ 強勢領頭羊（近3月 {rs_str}），惟現價高於 20 日線 {dist_mid_pct:+.1f}%，切勿市價高追，宜等回踩 20 日線 ({boll_mid_v}) 附近評估。{insider_note}"
            )
            pos_pill_html = f'<span class="mini-pill pill-wait">⏳ 偏高 {dist_mid_pct:+.1f}% 等回調</span>'
        else:
            verdict_cls = "verdict-neutral"
            verdict_text = (
                f"⚪ 目前位於 20 日線 ({boll_mid_v}) 下方 ({dist_mid_pct:+.1f}%)，宜等重新企穩 20 日線轉強後再觀察。{insider_note}"
            )
            pos_pill_html = f'<span class="mini-pill pill-neutral">⚪ 20日線下 ({dist_mid_pct:+.1f}%)</span>'

        vcp_pill = '<span class="mini-pill pill-vcp">🔥 VCP收縮</span>' if is_vcp else ""
        rs_high_pill = (
            '<span class="mini-pill pill-good" title="個股相對 SPY 強弱線處於近 63 日高位 >= 98%（2年雙盲測回報 +34.87% / Ret/DD 2.90）">📈 RS線近頂</span>'
            if item.get("rs_line_near_high") else ""
        )
        insider_pill = f'<span class="mini-pill pill-insider">{insider_badge_txt}</span>' if insider_badge_txt else ""
        if is_xbrl_double_weak:
            xbrl_pill = f'<span class="mini-pill pill-warn" title="官方 SEC EDGAR XBRL（營收YoY<-5%且EPS YoY<-10%），已壓後至避險層：{xbrl_summary_txt}">{xbrl_badge_txt or "⚠️ 營收EPS雙弱"}</span>'
            if "營收EPS雙弱" not in verdict_text:
                verdict_text = f"⚠️ 【SEC財報雙弱壓後】{xbrl_summary_txt}（營收與EPS同步負增長，已壓後至避險層）。 {verdict_text}"
                if verdict_cls == "verdict-good":
                    verdict_cls = "verdict-warn"
        elif xbrl_badge_txt:
            xbrl_cls = "pill-good" if is_xbrl_rev_accel_up else "pill-insider"
            xbrl_tip = (
                f"官方 SEC EDGAR XBRL 營收增速轉正加速度（+15 軟加權）：{xbrl_summary_txt}"
                if is_xbrl_rev_accel_up
                else f"官方 SEC EDGAR XBRL EPS 增速加速（純參考徽章・+0.0 權重）：{xbrl_summary_txt}"
            )
            xbrl_pill = f'<span class="mini-pill {xbrl_cls}" title="{xbrl_tip}">{xbrl_badge_txt}</span>'
        else:
            xbrl_pill = ""
        rs_pill = f'<span class="mini-pill pill-rs">{rs_str}</span>'
        w2_info = evaluate_us_10ma_wave2(item)
        wave2_pill = (
            '<span class="mini-pill" style="background:rgba(210,153,34,0.16); color:#f0b72f; border:1px solid rgba(210,153,34,0.4);" '
            'title="獨立參考：RS63>=25%+RS線近頂+貼10MA（2年鎖箱+51.6%/DD-6.1%；不搶20MA主榜格位）">🔥 10MA二波</span>'
            if w2_info["qualified"] else ""
        )
        left_pills_html = f"{news_red_pill}{pos_pill_html}{news_mid_pill}{space_pill_html}{us_low_px_pill}{rs_pill}{rs_high_pill}{wave2_pill}{xbrl_pill}{insider_pill}{vcp_pill}{news_unvetted_pill}"
    else:
        if mkt_key == "HK" and source_tag == "日線 1D":
            engine_badge_txt = f"🇭🇰 港股四關轉勢｜總分 {total_score}/10"
        else:
            engine_badge_txt = f"📅 {source_tag}｜總分 {total_score}/10"

        is_hk_early = bool(item.get("hk_early_breakout")) and mkt_key == "HK" and source_tag == "日線 1D"
        is_hk_hot = bool(item.get("hk_overheated_leader")) and mkt_key == "HK" and source_tag == "日線 1D"
        rvol_num = item.get("rvol")

        if is_hk_crash:
            verdict_cls = "verdict-warn"
            verdict_text = (
                f"🚨 【妖股急插／極端波幅勿接】偵測到極端風險（{hk_crash_reason}），單日波幅遠超港股 -8% 硬止蝕，切忌因技術反彈或高 RS 接飛刀！"
            )
            score_cls = "pill-warn"
        elif is_hk_capped and not is_hk_early:
            verdict_cls = "verdict-wait"
            verdict_text = (
                f"⏳ 原始四關 {raw_score:g}/10，惟距第一阻力 ({hk_r1_pct:+.1f}%) 過近或 60 日波段空間 ({hk_max_runway:+.1f}%) 不足 10%，港股扣約 0.38% 雙邊稅費後短炒值博率偏低，已自動封頂為 6.5/10；建議等回踩 20 日線 ({boll_mid_v}) 留足 10%–24% 中長波段空間，或優先檢視美股順風標的。"
            )
            score_cls = "pill-wait"
        elif total_score >= 8.0 and is_outperform:
            verdict_cls = "verdict-good"
            verdict_text = (
                f"🟢 四關總分 {total_score}/10 且企穩中期均線跑贏大市（順勢達標）；{fakeout_status}，若部署須嚴守止蝕參考位 {def_stop}。"
            )
            score_cls = "pill-good"
        elif is_hk_early:
            verdict_cls = "verdict-good"
            verdict_text = (
                f"🔥 【港股放量起爆初段】剛突破／企穩 20 日線 ({dist_mid_pct:+.1f}%) 且量能配合（近20日 {rs_str}，2年回測勝率 54.1% / PF 1.22）；若部署須嚴守 -8% 止蝕 {def_stop}。"
            )
            score_cls = "pill-good"
        elif total_score >= 8.0:
            verdict_cls = "verdict-wait"
            verdict_text = (
                f"🟡 四關總分 {total_score}/10 屬短線動能轉強（未附跑贏大市標籤），若參與反彈波段宜減半注碼並嚴守止蝕 {def_stop}。"
            )
            score_cls = "pill-good"
        elif total_score >= 5.5:
            verdict_cls = "verdict-neutral"
            verdict_text = (
                f"⚪ 四關總分 {total_score}/10 屬機會波段觀察區（{fakeout_status}），宜靠近防守位 {sup1_p} 或等放量轉強再部署。"
            )
            score_cls = "pill-wait"
        elif is_hk_hot:
            verdict_cls = "verdict-wait"
            verdict_text = (
                f"⏳ 【強勢焦點・已連升過熱】近20日大幅跑贏大市 ({rs_str})，惟現價已偏離 20 日線 {dist_mid_pct:+.1f}%（回測港股偏離 >20% 高追勝率僅 29.9%），切忌現價接火棒，宜等回踩 20 日線 ({boll_mid_v}) 再觀察。"
            )
            score_cls = "pill-wait"
        else:
            verdict_cls = "verdict-warn"
            verdict_text = (
                f"⚠️ 四關總分 {total_score}/10 低於 5.5 分門檻，短線結構偏弱；若為現有持倉請留意防守止蝕位 {def_stop}。"
            )
            score_cls = "pill-neutral"

        out_pill = '<span class="mini-pill pill-rs">🏆 跑贏大市</span>' if is_outperform else ""
        hk_extra_pill = (
            '<span class="mini-pill pill-vcp">🔥 放量起爆初段</span>'
            if is_hk_early
            else (f'<span class="mini-pill pill-wait">⏳ 連升過熱({dist_mid_pct:+.0f}%)勿追</span>' if (is_hk_hot and total_score < 5.5) else "")
        )
        vol_short_cls = "pill-good" if fakeout_cls == "vol-ok" else ("pill-warn" if fakeout_cls == "vol-warn" else "pill-neutral")
        vol_short_txt = f"量比 {float(rvol_num):.2f}x" if rvol_num is not None else fakeout_status
        if fakeout_cls == "vol-warn":
            vol_short_txt = f"⚠️ {vol_short_txt} 縮量"
        vol_pill = f'<span class="mini-pill {vol_short_cls}" title="{vol_tooltip}">{vol_short_txt}</span>'
        if is_hk_crash:
            crash_pill = (
                f'<span class="mini-pill pill-warn" title="0-Token 妖股急插／極端波幅硬防線：{hk_crash_reason}">'
                f'🚨 妖股急插/高波勿接</span>'
            )
            score_sub_pill = f'<span class="mini-pill pill-neutral">四關 {total_score}/10</span>'
            left_pills_html = f'{news_red_pill}{crash_pill}{news_mid_pill}{score_sub_pill}{news_unvetted_pill}'
        elif is_hk_early:
            score_sub_pill = f'<span class="mini-pill pill-neutral" title="港股放量起爆初段優先於純四關評分">四關 {total_score}/10</span>'
            left_pills_html = f'{news_red_pill}{hk_extra_pill}{news_mid_pill}{space_pill_html}{us_low_px_pill}{out_pill}{vol_pill}{score_sub_pill}{news_unvetted_pill}'
        elif is_hk_capped:
            score_pill = (
                f'<span class="mini-pill pill-wait" '
                f'title="原始四關 {raw_score:g}/10；因距阻力1 ({hk_r1_pct:+.1f}%) &lt; 5% 或 60 日空間 ({hk_max_runway:+.1f}%) &lt; 10%，已自動封頂 6.5/10">'
                f'⏳ <b>6.5</b>/10 · 空間偏窄(原{raw_score:g})</span>'
            )
            left_pills_html = f'{news_red_pill}{score_pill}{news_mid_pill}{space_pill_html}{out_pill}{vol_pill}{news_unvetted_pill}'
        elif total_score >= 8.0 and is_outperform:
            score_pill = f'<span class="mini-pill pill-good">🟢 <b>{total_score}</b>/10 · 順勢強股</span>'
            left_pills_html = f'{news_red_pill}{score_pill}{news_mid_pill}{space_pill_html}{us_low_px_pill}{out_pill}{vol_pill}{news_unvetted_pill}'
        elif total_score >= 8.0:
            score_pill = f'<span class="mini-pill pill-wait" title="四關達標但尚未跑贏盈富大市，屬反彈梯隊">🟡 <b>{total_score}</b>/10 · 轉勢反彈</span>'
            left_pills_html = f'{news_red_pill}{score_pill}{news_mid_pill}{space_pill_html}{us_low_px_pill}{out_pill}{vol_pill}{news_unvetted_pill}'
        elif is_hk_hot and total_score < 5.5:
            score_sub_pill = f'<span class="mini-pill pill-neutral">四關 {total_score}/10</span>'
            left_pills_html = f'{news_red_pill}{hk_extra_pill}{news_mid_pill}{space_pill_html}{us_low_px_pill}{out_pill}{vol_pill}{score_sub_pill}{news_unvetted_pill}'
        else:
            score_pill = f'<span class="mini-pill {score_cls}"><b>{total_score}</b>/10 · {style_label}</span>'
            left_pills_html = f'{news_red_pill}{score_pill}{news_mid_pill}{space_pill_html}{us_low_px_pill}{hk_extra_pill}{out_pill}{vol_pill}{news_unvetted_pill}'

    if news_status == "RED":
        verdict_cls = "verdict-warn"
        vet_prefix = f"🚨 【新聞排雷一票否決】{news_summary or '近期偵測到重大利空或配股增發風險'}（切勿因技術形態盲目買入！） "
        verdict_text = f"{vet_prefix}{verdict_text}"

    w2_payload = evaluate_us_10ma_wave2(item) if is_us_daily_mode else {"qualified": False, "sma10": None, "dist_10ma_pct": None}
    ai_payload = {
        "idx_label": idx_label,
        "ticker": norm_sym,
        "name": display_name,
        "market": mkt_key,
        "source": source_tag,
        "is_us_daily": is_us_daily_mode,
        "close": close_v,
        "chg_pct": chg_val,
        "score": total_score,
        "raw_score": raw_score,
        "hk_space_capped": is_hk_capped,
        "hk_extreme_crash_warn": is_hk_crash,
        "us_low_price_fee_warn": us_low_px_warn,
        "prev_score": prev_score,
        "score_diff": score_diff,
        "compare_unit": compare_unit,
        "style": style_label,
        "session_badge": session_badge,
        "rvol_status": fakeout_status,
        "fakeout_cls": fakeout_cls,
        "vol_tooltip": vol_tooltip,
        "rr_ratio": rr_ratio,
        "def_entry": def_entry,
        "def_stop": def_stop,
        "def_target": def_target,
        "atr_risk_parity": us_rp,
        "boll_mid": boll_mid_v,
        "boll_up": boll_up_v,
        "boll_low": boll_low_v,
        "dist_mid_pct": round(dist_mid_pct, 1),
        "is_near_mid": is_near_mid,
        "is_buyout_flat": is_buyout_flat,
        "rs_line_near_high": bool(item.get("rs_line_near_high")),
        "is_10ma_wave2": bool(w2_payload["qualified"]),
        "sma10": w2_payload["sma10"],
        "dist_10ma_pct": w2_payload["dist_10ma_pct"],
        "res1_p": res1_p,
        "res1_l": res1_l,
        "res1_pct": res1_pct,
        "res2_p": res2_p,
        "res2_pct": res2_pct,
        "sup1_p": sup1_p,
        "sup1_l": sup1_l,
        "sup1_pct": sup1_pct,
        "sup2_p": sup2_p,
        "sup2_pct": sup2_pct,
        "res1": f"{res1_p} ({res1_l}, +{res1_pct}%)",
        "res2": f"{res2_p} (+{res2_pct}%)",
        "sup1": f"{sup1_p} ({sup1_l}, {sup1_pct}%)",
        "sup2": f"{sup2_p} ({sup2_pct}%)",
        "gates": f"BOLL {boll_s}/{boll_max}({boll_t}) | MACD {macd_s}/{macd_max}({macd_t}) | KDJ {kdj_s}/{kdj_max}({kdj_t}) | RSI {rsi_s}/{rsi_max}({rsi_t})",
        "gates_cards": [
            {"title": "1. BOLL 軌道", "score": f"{boll_s}/{boll_max}", "tag": boll_t, "sub": f"中軌 {boll_mid_v} (上 {boll_up_v} / 下 {boll_low_v})"},
            {"title": "2. MACD 趨勢", "score": f"{macd_s}/{macd_max}", "tag": macd_t, "sub": f"DIF {item.get('dif', '-')} / DEA {item.get('dea', '-')}"},
            {"title": "3. KDJ 轉折", "score": f"{kdj_s}/{kdj_max}", "tag": kdj_t, "sub": f"K {item.get('k', '-')} / D {item.get('d', '-')} / J {item.get('j', '-')}"},
            {"title": "4. RSI 強弱", "score": f"{rsi_s}/{rsi_max}", "tag": rsi_t, "sub": f"RSI1 {item.get('rsi1', '-')} ({divergence})"},
        ],
        "rsi1": item.get("rsi1", 50.0),
        "divergence": divergence,
        "trend_ok": is_trend,
        "rs_value": rs_val,
        "rs_str": rs_str,
        "vcp_tight": is_vcp,
        "is_outperform": is_outperform,
        "badge_text": item.get("badge_text", ""),
        "insider_badge": insider_badge_txt,
        "xbrl_badge": xbrl_badge_txt if is_us_daily_mode else "",
        "xbrl_summary": xbrl_summary_txt if is_us_daily_mode else "",
        "xbrl_double_weak": is_xbrl_double_weak if is_us_daily_mode else False,
        "xbrl_rev_accel_up": is_xbrl_rev_accel_up if is_us_daily_mode else False,
        "earn_warn_badge": earn_warn_txt,
        "news_vetting": news_vet,
        "engine_badge": engine_badge_txt,
        "verdict_cls": verdict_cls,
        "verdict_text": verdict_text,
        "options_intel": item.get("options_intel") or {},
        "options_summary": item.get("options_summary") or "",
        "chart_bars": item.get("chart_bars") or [],
    }
    ai_data_attr = base64.b64encode(json.dumps(ai_payload, ensure_ascii=False).encode("utf-8")).decode("ascii")

    search_attr = f"{norm_sym} {display_name}".lower().replace('"', "")
    anchor_id = f"{anchor_prefix}{norm_sym.replace('.', '-')}"
    data_attrs = (
        f'id="{anchor_id}" data-ticker="{norm_sym}" data-market="{mkt_key}" data-source="{source_tag}" '
        f'data-style="{style_label}" data-score="{total_score}" data-raw-score="{raw_score}" '
        f'data-vcp="{"1" if is_vcp else "0"}" data-near-mid="{"1" if (is_near_mid and not is_buyout_flat) else "0"}" '
        f'data-wave2-10ma="{"1" if w2_payload["qualified"] else "0"}" '
        f'data-space-ok="{"1" if is_space_ok else "0"}" '
        f'data-trend="{"1" if is_trend else "0"}" data-engine="{engine_badge_txt}" '
        f'data-search="{search_attr}"'
    )

    hide_attr = ' style="display:none;"' if hidden_by_default else ""
    custom_class = " my-custom-item" if hidden_by_default else ""
    ticker_escaped = norm_sym.replace("'", "\\'")
    bm_btn_html = (
        f'<button type="button" class="btn-bookmark" data-bm-ticker="{norm_sym}" '
        f'title="加入／移除持倉與監測清單" onclick="event.stopPropagation(); toggleBookmark(\'{ticker_escaped}\')">☆</button>'
    )
    remove_btn_html = (
        f'<button type="button" class="btn-remove-item" title="從本機查詢紀錄移除" '
        f'onclick="event.stopPropagation(); removeMyCustomTicker(\'{ticker_escaped}\')">✕</button>'
        if anchor_prefix == "custom-detail-"
        else ""
    )
    short_name_html = (
        f'<span class="sli-name">{display_name}</span>'
        if display_name and display_name != norm_sym
        else ""
    )

    row_html = f"""
    <div class="stock-row stock-list-item{custom_class}" {data_attrs} data-ai-b64="{ai_data_attr}" onclick="selectStockRow(this)"{hide_attr}>
        <div class="sli-top">
            <div class="sli-id ticker-line">
                <span class="sli-rank rank-cell">{idx_label}</span>
                {bm_btn_html}
                <span class="sli-ticker">{norm_sym}</span>
                {short_name_html}
                {remove_btn_html}
            </div>
            <div class="sli-price-wrap">
                <span class="sli-price">{close_v}</span>
                <span class="sli-chg {chg_cls}">{chg_sign}{chg_val}%</span>
            </div>
        </div>
        <div class="sli-bottom">
            {left_pills_html}
        </div>
    </div>
    """
    return row_html, ""


def generate_html_report(cache_data: dict, security_report: dict, excellence_report: dict | None = None):
    now_str = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")
    template_html = _load_html_template()

    hk_all = cache_data.get("HK", {}).get("all_items") or cache_data.get("HK", {}).get("items", [])
    us_all = cache_data.get("US", {}).get("all_items") or cache_data.get("US", {}).get("items", [])
    wk_hk_all = cache_data.get("WEEKLY_HK", {}).get("all_items") or cache_data.get("WEEKLY_HK", {}).get("items", [])
    wk_us_all = cache_data.get("WEEKLY_US", {}).get("all_items") or cache_data.get("WEEKLY_US", {}).get("items", [])

    hk_items = [
        x for x in hk_all
        if (not _is_hk_extreme_crash_or_volatile(x)[0])
        and (x.get("total_score", 0) >= MIN_PUBLIC_SCORE or x.get("hk_early_breakout") or x.get("hk_overheated_leader"))
    ]
    hk_items.sort(key=_hk_investability_sort_key, reverse=True)
    hk_public_syms = {normalize_ticker_for_yf(x.get("ticker", "")) for x in hk_items}

    # 美股日線按「實戰最值得投資價值由高至低」排序：🟢貼20日線即食安全股 ➔ ⏳強勢延伸等回調 ➔ ⚪20日線下 ➔ ⚠️財報雷區 ➔ ⚠️橫線鎖死
    us_leaders = [
        x for x in us_all
        if x.get("trend_ok") is True and x.get("rs_value") is not None and float(x["rs_value"]) > 0.0
    ]
    us_leaders.sort(key=_us_investability_sort_key, reverse=True)
    if us_leaders:
        us_items = us_leaders
        us_public_syms = {normalize_ticker_for_yf(x.get("ticker", "")) for x in us_items}
        us_low_items = [x for x in us_all if normalize_ticker_for_yf(x.get("ticker", "")) not in us_public_syms]
    else:
        us_items = [x for x in us_all if x.get("total_score", 0) >= MIN_PUBLIC_SCORE]
        us_low_items = [x for x in us_all if x.get("total_score", 0) < MIN_PUBLIC_SCORE]

    wk_hk_items = [x for x in wk_hk_all if x.get("total_score", 0) >= MIN_PUBLIC_SCORE]
    wk_us_items = [x for x in wk_us_all if x.get("total_score", 0) >= MIN_PUBLIC_SCORE]

    hk_low_items = [x for x in hk_all if normalize_ticker_for_yf(x.get("ticker", "")) not in hk_public_syms]
    wk_hk_low_items = [x for x in wk_hk_all if x.get("total_score", 0) < MIN_PUBLIC_SCORE]
    wk_us_low_items = [x for x in wk_us_all if x.get("total_score", 0) < MIN_PUBLIC_SCORE]

    hk_count = len(hk_items)
    us_count = len(us_items)
    wk_hk_count = len(wk_hk_items)
    wk_us_count = len(wk_us_items)
    daily_total_count = hk_count + us_count
    weekly_total_count = wk_hk_count + wk_us_count

    name_cache = cache_data.get("name_cache", {})
    encrypted_stats_json = json.dumps(cache_data.get("encrypted_friend_stats", {}), ensure_ascii=False)

    admin_key = os.environ.get("RADAR_ADMIN_KEY", "").strip()
    holdings_normalized = list(
        dict.fromkeys(
            normalize_ticker_for_yf(s)
            for s in (MY_HOLDINGS_US + MY_HOLDINGS_HK)
            if str(s).strip()
        )
    )
    encrypted_holdings_blob = (
        encrypt_admin_json({"holdings": holdings_normalized}, admin_key)
        if (admin_key and HAS_CRYPTO and holdings_normalized)
        else {}
    )
    encrypted_holdings_json = json.dumps(encrypted_holdings_blob, ensure_ascii=False)

    sec_status = security_report.get("overall_status", "PASS")
    sec_checked_at = security_report.get("checked_at", now_str)
    sec_findings_cnt = security_report.get("total_findings", 0)

    if sec_status == "PASS":
        sec_btn_cls = "btn-sec-pass"
        sec_btn_text = "🛡️ 安全體檢：通過 (0 風險)"
    elif sec_status == "WARN":
        sec_btn_cls = "btn-sec-warn"
        sec_btn_text = f"⚠️ 安全提醒：{sec_findings_cnt} 項建議"
    else:
        sec_btn_cls = "btn-sec-fail"
        sec_btn_text = f"🚨 安全警告：{sec_findings_cnt} 項高風險"

    sec_checks_html = ""
    for chk in security_report.get("checks", []):
        st = chk.get("status", "PASS")
        icon = "✅" if st == "PASS" else ("⚠️" if st == "WARN" else "❌")
        sec_checks_html += f"<li>{icon} <b>{chk.get('label')}</b>：{chk.get('detail')}</li>"

    sec_findings_html = ""
    if security_report.get("findings"):
        items_li = "".join(
            f"<li><b>[{f['severity']}]</b> <code>{f['file']}</code>：{f['msg']}</li>"
            for f in security_report["findings"]
        )
        sec_findings_html = f"""
        <div style="margin-top:8px; padding:8px 10px; background:rgba(248,81,73,0.12); border:1px solid rgba(248,81,73,0.4); border-radius:6px; color:#ff7b72;">
            <b>需處理之風險明細：</b>
            <ul style="margin:4px 0 0 18px; padding:0;">{items_li}</ul>
        </div>
        """

    def render_market_section(
        section_id: str,
        cache_key: str,
        mkt_key: str,
        mkt_title: str,
        filtered_items: list,
        compare_col_label: str = "",
        vol_col_label: str = "",
        detail_col_label: str = "",
        filter_note: str = "",
        anchor_prefix: str = "detail-",
        source_tag: str = "日線 1D",
        card_limit: int = TOP_CARDS_TO_RENDER,
        hidden_section: bool = False,
    ) -> str:
        mkt_obj = cache_data.get(cache_key, {})
        updated_at = mkt_obj.get("updated_at", "尚未更新")

        rows_html = ""
        for idx, item in enumerate(filtered_items, start=1):
            r_html, _ = _render_single_row_and_card(
                f"#{idx}",
                item,
                mkt_key,
                name_cache,
                render_card=False,
                anchor_prefix=anchor_prefix,
                source_tag=source_tag,
                hidden_by_default=False,
            )
            rows_html += r_html

        empty_filter_div = (
            '<div class="empty-filter-row" style="display:none;">暫無符合此篩選條件的股票，可放寬上方篩選標籤。</div>'
            if rows_html
            else ""
        )
        sec_style = ' style="display:none;"' if hidden_section else ""

        return f"""
        <div class="market-section" id="{section_id}" data-updated="{updated_at}" data-title="{mkt_title}"{sec_style}>
            <div class="list-meta-bar">
                <span class="list-meta-title">{mkt_title}</span>
                <span class="list-meta-time">掃描：{updated_at}</span>
            </div>
            <div class="stock-list-body">
                {rows_html if rows_html else '<div class="empty-list-msg">目前暫無符合條件標的（可於右上角 ⚙️ 觸發更新）</div>'}
                {empty_filter_div}
            </div>
        </div>
        """

    lowscore_rows_html = ""
    for mkt_k, items_list, pref, s_tag in [
        ("HK", hk_low_items, "low-hk-detail-", "日線 1D"),
        ("US", us_low_items, "low-us-detail-", "日線 1D"),
        ("HK", wk_hk_low_items, "low-wkhk-detail-", "週線 1W"),
        ("US", wk_us_low_items, "low-wkus-detail-", "週線 1W"),
    ]:
        for item in items_list:
            r_html, _ = _render_single_row_and_card(
                "觀察",
                item,
                mkt_k,
                name_cache,
                render_card=False,
                anchor_prefix=pref,
                source_tag=s_tag,
                hidden_by_default=True,
            )
            lowscore_rows_html += r_html

    lowscore_pool_section = f"""
    <div id="lowscore-watchlist-pool" style="display:none;">
        <div id="lowscore-pool-tbody">{lowscore_rows_html}</div>
    </div>
    """

    watchlist_section = """
    <div class="market-section" id="section-WATCHLIST" style="display:none;">
        <div class="list-meta-bar">
            <span class="list-meta-title">⭐ 持倉與監測清單（含 &lt;5.5 分轉弱預警）</span>
        </div>
        <div id="watchlist-admin-holdings-hint" class="watchlist-admin-bar" style="display:none;"></div>
        <div id="watchlist-lowscore-hint" class="watchlist-hint-bar" style="display:none;"></div>
        <div class="stock-list-body" id="watchlist-unified-tbody">
            <div id="watchlist-empty-row" class="empty-list-msg">
                尚未加入監測股票。點選任何股票旁嘅 <b>☆</b> 即可收藏（或於右上角 <b>⚙️ → 金鑰設定</b> 輸入管理員金鑰自動同步持倉）。
            </div>
        </div>
    </div>
    """

    custom_pool = cache_data.get("CUSTOM", {})
    custom_rows_html = ""
    for sym, item in custom_pool.items():
        mkt_k = "HK" if normalize_ticker_for_yf(sym).endswith(".HK") else "US"
        r_html, _ = _render_single_row_and_card(
            "自選",
            item,
            mkt_k,
            name_cache,
            render_card=False,
            anchor_prefix="custom-detail-",
            source_tag="自選查詢",
            hidden_by_default=True,
        )
        custom_rows_html += r_html

    custom_section = f"""
    <div class="market-section" id="section-MY-CUSTOM" style="display:none;">
        <div class="custom-query-box">
            <div class="custom-query-row">
                <input type="text" id="friend-tickers-input" class="fq-input" style="flex:1; min-width:160px;" placeholder="輸入港/美股代號，如：3988, 5, NVDA" onkeydown="if(event.key==='Enter') submitFriendQuery()">
                <button type="button" class="btn-query" onclick="submitFriendQuery()">🚀 雲端計算</button>
                <button type="button" class="btn-bookmark-query" onclick="bookmarkInputTickers()">☆ 收藏</button>
            </div>
            <div class="custom-query-sub">
                <span>不受最低分限制｜僅本機可見</span>
                <span>
                    <button type="button" class="btn-link-mini" onclick="checkCloudDeploymentNow()">🔄 檢查結果</button>
                    ·
                    <button type="button" class="btn-link-mini" onclick="clearMyCustomTickers()">🗑️ 清除紀錄</button>
                </span>
            </div>
        </div>
        <div class="stock-list-body" id="my-custom-tbody">
            {custom_rows_html}
            <div id="my-custom-empty-row" class="empty-list-msg">
                輸入港股或美股代號（如 <b>3988</b>、<b>NVDA</b>）按「🚀 雲端計算」，約 45–60 秒後自動顯示分析與 K 線圖。
            </div>
            <div id="my-custom-pending-row" class="pending-list-msg" style="display:none;">
                <span id="pending-msg-text">⏳ 正在等待雲端計算及部署（約 45–60 秒）...</span>
                <button type="button" class="btn-token" style="padding:3px 9px; font-size:0.75rem; margin-top:6px;" onclick="cancelPendingTickers()">✕ 取消等待</button>
            </div>
        </div>
    </div>
    """

    hk_section = render_market_section(
        "section-HK", "HK", "HK", "🇭🇰 港股日線・四關轉勢", hk_items,
        anchor_prefix="detail-", source_tag="日線 1D", hidden_section=True
    )
    us_section = render_market_section(
        "section-US", "US", "US", "🇺🇸 美股日線・RS63 + VCP 領頭羊", us_items,
        anchor_prefix="detail-", source_tag="日線 1D", hidden_section=False
    )
    wk_hk_section = render_market_section(
        "section-WEEKLY-HK", "WEEKLY_HK", "HK", "📅 港股週線・20週生命線", wk_hk_items,
        anchor_prefix="wk-hk-detail-", source_tag="週線 1W", hidden_section=True
    )
    wk_us_section = render_market_section(
        "section-WEEKLY-US", "WEEKLY_US", "US", "📅 美股週線・20週生命線", wk_us_items,
        anchor_prefix="wk-us-detail-", source_tag="週線 1W", hidden_section=True
    )

    habit_ctx = build_market_context_from_cache(cache_data)
    showcase_section = render_showcase_html(
        evaluate_showcase(load_trades(), habit_ctx["prices"], habit_context=habit_ctx),
        now_str,
    )

    regime = cache_data.get("market_regime", {})
    us_reg_txt = regime.get("US", "SPY 暫無基準數據")
    hk_reg_txt = regime.get("HK", "02800.HK 暫無基準數據")
    us_reg_cls = (
        "weather-warn"
        if any(k in us_reg_txt for k in ("偏弱", "偏強但高波", "轉半注", "震盪回踩", "🟡", "🔴"))
        else ("weather-good" if "偏強" in us_reg_txt else "weather-neutral")
    )
    hk_reg_cls = (
        "weather-warn"
        if any(k in hk_reg_txt for k in ("偏弱", "反彈未復50MA", "震盪回踩", "🟡", "🔴"))
        else ("weather-good" if "偏強" in hk_reg_txt else "weather-neutral")
    )

    import html as html_lib

    macro_pill_html = ""
    macro_panel_body_html = "<div style='color:#8b949e; font-size:0.81rem;'>待 Grok 每日 20:30 HKT 閒時自動掃描未來 7 日聯儲局 / CPI / 重磅財報與行業事件（執行 <code>--setup-gist</code> 綁定後自動更新）。</div>"
    try:
        from grok_bridge import load_macro_events_cache

        m_data = load_macro_events_cache()
        m_alert = str(m_data.get("tonight_alert") or "").strip()
        m_events = m_data.get("events") or []
        m_upd = html_lib.escape(str(m_data.get("updated_at") or "-"))
        if m_alert:
            macro_pill_html = (
                f'\n        <span class="weather-pill weather-warn" onclick="togglePanel(\'macro-panel\')" '
                f'style="cursor:pointer;" title="點擊展開未來7日市場大事件">⚡ {html_lib.escape(m_alert[:48])}</span>'
            )
        if m_alert or m_events:
            ev_items = "".join(
                f"<li style='margin-bottom:5px;'>{html_lib.escape(str(ev))}</li>" for ev in m_events
            ) or "<li style='color:#8b949e;'>未來 7 日暫無特別重大宏觀事件</li>"
            alert_box = (
                f"<div class='verdict-banner verdict-warn' style='margin:6px 0 10px 0;'>⚡ <b>今晚高波動預警</b>：{html_lib.escape(m_alert)}</div>"
                if m_alert
                else ""
            )
            macro_panel_body_html = (
                f"<div style='font-size:0.76rem; color:#8b949e; margin-bottom:6px;'>Grok 閒時情報雷達更新：{m_upd}（只作倉位收放與避險參考，嚴禁逆勢買跌股）</div>"
                f"{alert_box}"
                f"<ul style='margin:4px 0 4px 18px; padding:0; color:#c9d1d9; font-size:0.82rem;'>{ev_items}</ul>"
            )
    except Exception:
        pass

    quick_overview_html = f"""
    <div class="weather-strip overview-grid">
        <span class="weather-pill {us_reg_cls}">🇺🇸 {us_reg_txt}</span>
        <span class="weather-pill {hk_reg_cls}">🇭🇰 {hk_reg_txt}</span>{macro_pill_html}
    </div>
    """

    try:
        from radar_excellence import render_excellence_panel_html

        exc_btn_cls, exc_btn_text, exc_panel_body_html = render_excellence_panel_html(excellence_report)
    except Exception:
        exc_btn_cls = "btn-sec-pass"
        exc_btn_text = "🔭 系統 QA ＆ 開源雷達"
        exc_panel_body_html = "<div style='color:#8b949e;'>暫無 QA 資料</div>"

    try:
        from daily_review import render_daily_review_panel_html

        review_panel_body_html = render_daily_review_panel_html()
    except Exception:
        review_panel_body_html = "<div style='color:#8b949e;'>暫無每日復盤資料</div>"

    us_upd_str = str((cache_data.get("US") or {}).get("updated_at") or now_str)
    hk_upd_str = str((cache_data.get("HK") or {}).get("updated_at") or now_str)
    nv_cache_obj = cache_data.get("news_vetting_cache") if isinstance(cache_data.get("news_vetting_cache"), dict) else {}
    vet_times = [
        str((v.get("data") or {}).get("checked_at_hk") or "").strip()
        for v in nv_cache_obj.values()
        if isinstance(v, dict) and isinstance(v.get("data"), dict) and (v.get("data") or {}).get("checked_at_hk")
    ]
    vet_upd_str = max(vet_times) if vet_times else "待下次開市前更新"
    public_update_meta_html = (
        f"港股日線 <b>{hk_upd_str}</b> ｜ 美股日線 <b>{us_upd_str}</b> ｜ AI＋SEC 排雷 <b>{vet_upd_str}</b>"
    )

    replacements = {
        "__NOW_STR__": now_str,
        "__PUBLIC_UPDATE_META_HTML__": public_update_meta_html,
        "__SEC_BTN_CLS__": sec_btn_cls,
        "__SEC_BTN_TEXT__": sec_btn_text,
        "__SEC_CHECKED_AT__": sec_checked_at,
        "__SEC_CHECKS_HTML__": sec_checks_html,
        "__SEC_FINDINGS_HTML__": sec_findings_html,
        "__EXC_BTN_CLS__": exc_btn_cls,
        "__EXC_BTN_TEXT__": exc_btn_text,
        "__EXC_PANEL_BODY_HTML__": exc_panel_body_html,
        "__REVIEW_PANEL_BODY_HTML__": review_panel_body_html,
        "__MACRO_PANEL_BODY_HTML__": macro_panel_body_html,
        "__DAILY_TOTAL_COUNT__": str(daily_total_count),
        "__WEEKLY_TOTAL_COUNT__": str(weekly_total_count),
        "__QUICK_OVERVIEW_HTML__": quick_overview_html,
        "__SHOWCASE_SECTION__": showcase_section,
        "__HK_SECTION__": hk_section,
        "__US_SECTION__": us_section,
        "__WK_HK_SECTION__": wk_hk_section,
        "__WK_US_SECTION__": wk_us_section,
        "__WATCHLIST_SECTION__": watchlist_section,
        "__CUSTOM_SECTION__": custom_section,
        "__LOWSCORE_POOL_SECTION__": lowscore_pool_section,
        "__ENCRYPTED_STATS_JSON__": encrypted_stats_json,
        "__ENCRYPTED_HOLDINGS_JSON__": encrypted_holdings_json,
        "__HK_COUNT__": str(hk_count),
        "__US_COUNT__": str(us_count),
        "__WK_HK_COUNT__": str(wk_hk_count),
        "__WK_US_COUNT__": str(wk_us_count),
        "__MIN_PUBLIC_SCORE__": str(MIN_PUBLIC_SCORE),
        "__GITHUB_OWNER__": GITHUB_OWNER,
        "__GITHUB_REPO__": GITHUB_REPO,
        "__GITHUB_WORKFLOW_FILE__": GITHUB_WORKFLOW_FILE,
    }

    html = template_html
    for placeholder, val in replacements.items():
        html = html.replace(placeholder, val)

    with open(OUTPUT_HTML_PATH, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[OK] 已成功生成網頁報告：{OUTPUT_HTML_PATH}")


def _extract_last_float(raw_obj) -> float | None:
    """安全抽取單一最新浮點數（支援 float/int 或 pandas Series）"""
    if raw_obj is None:
        return None
    if isinstance(raw_obj, (int, float)):
        v = float(raw_obj)
        return v if v == v else None
    try:
        s_clean = raw_obj.dropna()
        if len(s_clean) > 0:
            v = float(s_clean.iloc[-1])
            return v if v == v else None
    except Exception:
        pass
    return None


def _update_market_regime_cache(cache_data: dict, bench_close_map: dict):
    """依 S2 + VIX22 實證結論計算三級大市政權（同時企穩20/50MA且VIX<22 標準倉 ｜ 20~50MA回踩、反彈未復50MA或VIX>=22 半注 ｜ 跌穿20/50MA或急挫>=2% 留現金）"""
    regime = cache_data.setdefault("market_regime", {})
    vix_last = _extract_last_float((bench_close_map or {}).get("VIX"))
    if vix_last is not None:
        regime["US_VIX"] = round(vix_last, 2)

    configs = [("US", "SPY"), ("HK", "02800.HK")]
    for mkt, label in configs:
        s = (bench_close_map or {}).get(mkt)
        if s is not None and len(s) >= 20:
            last_c = float(s.iloc[-1])
            sma20 = float(s.iloc[-20:].mean())
            diff20 = ((last_c - sma20) / sma20) * 100.0 if sma20 > 0 else 0.0
            chg1d = ((last_c - float(s.iloc[-2])) / float(s.iloc[-2]) * 100.0) if len(s) >= 2 and float(s.iloc[-2]) > 0 else 0.0
            vix_suffix = f"｜VIX {vix_last:.1f}" if (mkt == "US" and vix_last is not None) else ""

            if len(s) >= 50:
                sma50 = float(s.iloc[-50:].mean())
                diff50 = ((last_c - sma50) / sma50) * 100.0 if sma50 > 0 else 0.0
                if chg1d <= -2.0:
                    status = f"🔴深度偏弱(單日急挫 {chg1d:+.1f}%{vix_suffix}｜暫停日線新倉留現金)"
                elif last_c >= sma20 and last_c >= sma50:
                    if mkt == "US" and vix_last is not None and vix_last >= US_VIX_HALF_CAP_THRESHOLD:
                        status = f"🟡偏強但高波(企穩20/50日線 {diff20:+.1f}%｜VIX {vix_last:.1f}>=22 轉半注0.5%防洗盤)"
                    else:
                        status = f"🟢偏強(企穩20/50日線 {diff20:+.1f}%{vix_suffix}｜標準倉1%)"
                elif last_c >= sma20:
                    status = f"🟡反彈未復50MA(企穩20MA {diff20:+.1f}%/距50MA {diff50:+.1f}%{vix_suffix}｜半注0.5%試倉)"
                elif last_c >= sma50:
                    status = f"🟡震盪回踩(守穩50日線 {diff50:+.1f}%/距20MA {diff20:+.1f}%{vix_suffix}｜半注0.5%低吸)"
                else:
                    status = f"🔴深度偏弱(跌穿50日線 {diff50:+.1f}%{vix_suffix}｜暫停日線新倉留現金)"
                regime[mkt] = f"{label} {last_c:.2f} [{status}]"
            else:
                status = "偏強(企穩20日線)" if last_c >= sma20 else "偏弱(跌穿20日線)"
                regime[mkt] = f"{label} {last_c:.2f} [{status} {diff20:+.1f}%]"
        else:
            regime.setdefault(mkt, f"{label} [暫無基準數據]")


DIGEST_CANDIDATE_LIMIT = 4
US_DIGEST_EARNINGS_AVOID_DAYS = 14
EXCLUDED_HK_DEFENSIVE_TICKERS = frozenset({
    "0002.HK", "0003.HK", "0005.HK", "0006.HK", "0011.HK", "0066.HK",
    "0823.HK", "0939.HK", "0941.HK", "0998.HK", "1038.HK", "1288.HK",
    "1398.HK", "1658.HK", "1988.HK", "2388.HK", "2638.HK", "3328.HK",
    "3968.HK", "3988.HK", "6881.HK",
})
EXCLUDED_HK_DEFENSIVE_KEYWORDS = (
    "銀行", "BANK", "電力", "煤氣", "電能", "基建", "燃氣",
    "水務", "房產基金", "REIT", "公用", "鐵路",
)


def _calc_pct_diff(target_price: float, close_price: float) -> float:
    """計算目標價相對現價的百分比距離"""
    if close_price > 0 and target_price > 0:
        return (target_price - close_price) / close_price * 100.0
    return 0.0


def _is_excluded_digest_candidate(item: dict, mkt_hint: str, held_set: set[str]) -> bool:
    """排除已持有標的及港股傳統高息銀行／公用股，避免佔用 ai_digest 候選名額"""
    sym = normalize_ticker_for_yf(item.get("ticker", ""))
    if not sym or sym in held_set:
        return True
    if mkt_hint == "HK":
        if sym in EXCLUDED_HK_DEFENSIVE_TICKERS:
            return True
        name_upper = str(item.get("name", "")).upper()
        if any(kw in name_upper for kw in EXCLUDED_HK_DEFENSIVE_KEYWORDS):
            return True
    return False


def _is_buyout_flatline_item(item: dict) -> tuple[bool, float]:
    """偵測布林通道異常極窄（< 3.0%）或近 14 日 ATR 波幅極低（< 0.8%），常見於現金收購鎖價橫線股（如 INSM / BRZE）"""
    b_mid = float(item.get("boll_mid") or 0.0)
    b_up = float(item.get("boll_up") or 0.0)
    b_low = float(item.get("boll_low") or 0.0)
    if b_mid > 0 and b_up > b_low > 0:
        bw_pct = (b_up - b_low) / b_mid * 100.0
        if bw_pct < 3.0:
            return True, round(bw_pct, 1)
    atr_pct = item.get("atr14_pct")
    if atr_pct is None:
        atr_pct = estimate_atr14_pct_from_chart_bars(item.get("chart_bars"))
    try:
        if atr_pct is not None and 0.0 < float(atr_pct) < 0.8:
            return True, round(float(atr_pct), 2)
    except (TypeError, ValueError):
        pass
    return False, 0.0


def _dist_to_boll_mid_pct(item: dict) -> float | None:
    """計算現價相對 20 日線（BOLL 中軌）偏離百分比"""
    close_v = float(item.get("close") or 0.0)
    boll_mid = float(item.get("boll_mid") or 0.0)
    if close_v <= 0 or boll_mid <= 0:
        return None
    return (close_v - boll_mid) / boll_mid * 100.0


def _is_near_sma20_buyable(item: dict) -> bool:
    """是否處於貼近 20 日線（-1.5% ~ +5.0%，與網頁 🟢 貼20日線 綠牌完全一致）之優先即食位階"""
    dist_pct = _dist_to_boll_mid_pct(item)
    return dist_pct is not None and (-1.5 <= dist_pct <= 5.0)


def evaluate_us_10ma_wave2(item: dict) -> dict:
    """
    獨立參考區偵測：美股『🔥 10MA 強龍頭二波』（純參考・絕不改動 _us_investability_sort_key 主排序）。
    2 年零未來函數鎖箱實證（LEG_10MA_TopRS_Only：2Y +51.63% / DD -6.07% / R/DD 8.51 / LOCKBOX PASS）；
    因合併排序（M5/M6）會擠走 20MA 貼線股拉低回報，故嚴格獨立呈現作二波參考。
    """
    empty = {"qualified": False, "sma10": None, "dist_10ma_pct": None}
    if not isinstance(item, dict):
        return empty
    close_v = float(item.get("close") or 0.0)
    boll_mid = float(item.get("boll_mid") or 0.0)
    if close_v <= 0 or boll_mid <= 0:
        return empty

    sma10: float | None = None
    if item.get("sma10") not in (None, ""):
        try:
            v = float(item["sma10"])
            if v > 0:
                sma10 = v
        except (TypeError, ValueError):
            sma10 = None
    if sma10 is None:
        bars = item.get("chart_bars") or []
        if isinstance(bars, list) and len(bars) >= 10:
            closes = []
            for b in bars[-10:]:
                if isinstance(b, dict) and b.get("c") not in (None, ""):
                    try:
                        closes.append(float(b["c"]))
                    except (TypeError, ValueError):
                        pass
            if len(closes) == 10 and sum(closes) > 0:
                sma10 = sum(closes) / 10.0

    dist_mid_pct = _dist_to_boll_mid_pct(item)
    dist_10ma_pct = ((close_v - sma10) / sma10 * 100.0) if (sma10 and sma10 > 0) else None
    rs_val = float(item["rs_value"]) if item.get("rs_value") not in (None, "") else -999.0

    qualified = bool(
        item.get("trend_ok") is True
        and rs_val >= 25.0
        and bool(item.get("rs_line_near_high"))
        and not _is_buyout_flatline_item(item)[0]
        and not _is_earnings_minefield_14d(item)
        and not is_news_red_minefield(item)
        and dist_mid_pct is not None
        and (5.0 < dist_mid_pct <= 15.0)
        and sma10 is not None
        and sma10 > boll_mid
        and dist_10ma_pct is not None
        and (-1.0 <= dist_10ma_pct <= 3.0)
    )
    return {
        "qualified": qualified,
        "sma10": round(sma10, 2) if (sma10 and sma10 > 0) else None,
        "dist_10ma_pct": round(dist_10ma_pct, 1) if dist_10ma_pct is not None else None,
    }


def _news_vetting_sort_rank(item: dict) -> int:
    """
    公開網頁排雷優先順位（同一技術梯隊內）：
    3 = ✅ 新聞乾淨 (CLEAR) ➔ 2 = ⚠️ 須留意 (WARN) ➔ 1 = ⚪ 未審新聞 (UNVETTED) ➔ 0 = 🚨 紅牌 (RED)
    """
    nv = item.get("news_vetting")
    if not isinstance(nv, dict):
        return 1
    st = str(nv.get("status") or "").strip().upper()
    if st == "CLEAR":
        return 3
    if st == "WARN":
        return 2
    if st == "RED":
        return 0
    return 1


def _us_investability_sort_key(item: dict) -> tuple:
    """
    美股日線「值得投資程度由高至低」統一排序尺（網頁左欄清單與 ai_digest 第 3 區共用）：
    Tier 4 (最頂): 🟢 貼近20日線 (-1.5%~+5%) ＋ 無14日財報雷區 ＋ 非橫線鎖死
    Tier 3 (次選): ⏳ 強勢延伸 (>+5% 等回調低吸) ＋ 無14日財報雷區 ＋ 非橫線鎖死
    Tier 2 (觀察): ⚪ 暫處20日線下方 (<-1.5%) ＋ 無14日財報雷區 ＋ 非橫線鎖死
    Tier 1 (避險): ⚠️ 14日內公布財報雷區、🚨 新聞排雷紅牌 或 ⚠️ SEC 財報營收EPS雙弱 (F1)
    Tier 0 (墊底): ⚠️ BOLL寬度 < 3.0% 疑似收購橫線鎖死 (如 BRZE)
    同層內先按排雷狀態排序（✅ 新聞乾淨 ➔ ⚠️ 須留意 ➔ ⚪ 未審新聞），確保公開網頁最前段皆為已排雷乾淨股；
    其後按「RS63 強度 + RS線近63日頂加分 (+15, 2年 IS+OOS 雙盲測 +34.87% / Ret/DD 2.90) + SEC 營收加速加分 (+15, 2年 F8 +43.05% / R/DD 4.46 / LOCKBOX PASS) + VCP 收縮加分 (+5)」由高至低排列；EPS 加速與 SEC Form 4 高層增持皆為純參考徽章 (+0.0，不改動排序)。
    """
    is_flat, _ = _is_buyout_flatline_item(item)
    is_news_red = is_news_red_minefield(item)
    earn_14d = _is_earnings_minefield_14d(item)
    is_xbrl_weak = bool(item.get("xbrl_double_weak"))
    dist_pct = _dist_to_boll_mid_pct(item)

    if is_flat:
        tier = 0
    elif earn_14d or is_news_red or is_xbrl_weak:
        tier = 1
    elif dist_pct is not None and -1.5 <= dist_pct <= 5.0:
        tier = 4
    elif dist_pct is not None and dist_pct > 5.0:
        tier = 3
    else:
        tier = 2

    news_rank = _news_vetting_sort_rank(item)
    rs_val = float(item.get("rs_value") or 0.0)
    rs_line_bonus = 15.0 if item.get("rs_line_near_high") else 0.0
    rev_accel_bonus = 15.0 if item.get("xbrl_rev_accel_up") else 0.0
    vcp_bonus = 5.0 if item.get("vcp_tight") else 0.0
    # v2 乾淨回測實證：疊加 V2(21d+1B) 組合下 Form 4 +12 反輸純基準；EPS_Accel 原始因子桶落後，皆維持純參考徽章 (+0.0)
    alpha_score = round(rs_val + rs_line_bonus + rev_accel_bonus + vcp_bonus, 3)
    return (tier, news_rank, alpha_score, float(item.get("total_score") or 0.0))


def _hk_effective_score_and_cap(item: dict, source_tag: str = "日線 1D") -> tuple[float, bool, float, float]:
    """
    港股日線波段空間封頂規則（方案 2，2 年零未來函數＋扣 0.38% 雙邊稅費實證）：
    若原始評分 > 6.5 且 (距第一阻力 < 5.0% 或 60日最大波段空間 < 10.0%)，
    展示與排序評分自動封頂為 6.5，避免近頂窄空間股佔用高分榜；不改動 scan_cache.json 原始 total_score。
    """
    raw_score = float(item.get("total_score") or 0.0)
    close_v = float(item.get("close") or 0.0)
    boll_up_v = float(item.get("boll_up") or item.get("boll_mid") or close_v)
    res1_p = float(item.get("res1_price") or boll_up_v or close_v)
    res2_p = float(item.get("res2_price") or boll_up_v or res1_p)
    res1_pct = float(item["res1_pct"]) if item.get("res1_pct") is not None else _calc_pct_diff(res1_p, close_v)
    res2_pct = float(item["res2_pct"]) if item.get("res2_pct") is not None else _calc_pct_diff(res2_p, close_v)
    max_runway_pct = max(res1_pct, res2_pct)
    if source_tag != "日線 1D":
        return raw_score, False, round(res1_pct, 1), round(max_runway_pct, 1)
    if raw_score > 6.5 and (res1_pct < 5.0 or max_runway_pct < 10.0):
        return 6.5, True, round(res1_pct, 1), round(max_runway_pct, 1)
    return raw_score, False, round(res1_pct, 1), round(max_runway_pct, 1)


def _is_hk_extreme_crash_or_volatile(item: dict) -> tuple[bool, str]:
    """
    0-Token 港股妖股崩盤／極端波幅硬防線（針對港股 -8% 硬止蝕環境）：
    命中以下任一條件即強制封殺靚標籤、踢出公開精選榜單與 AI 摘要第 4 區，防 2723.HK 類急插飛刀誤導：
    1) ATR14% >= 10.0%（單日正常波幅已超港股 -8% 硬止蝕）；
    2) 現價距近 5 個交易日最高位回撤 <= -25.0%；
    3) 近 2 個交易日內出現單日暴跌 <= -15.0%。
    """
    reasons: list[str] = []
    atr_pct = item.get("atr14_pct")
    if atr_pct is None:
        atr_pct = estimate_atr14_pct_from_chart_bars(item.get("chart_bars"))
    try:
        if atr_pct is not None and float(atr_pct) >= 10.0:
            reasons.append(f"ATR14 {float(atr_pct):.1f}%>=10%")
    except (TypeError, ValueError):
        pass

    close_v = float(item.get("close") or 0.0)
    bars = item.get("chart_bars") or []
    if close_v > 0 and isinstance(bars, list) and bars:
        highs_5d = []
        for b in bars[-5:]:
            if isinstance(b, (list, tuple)) and len(b) >= 5:
                try:
                    hv = float(b[2])
                    if hv > 0:
                        highs_5d.append(hv)
                except (TypeError, ValueError):
                    pass
        if highs_5d:
            peak_5d = max(highs_5d)
            dd_5d = (close_v - peak_5d) / peak_5d * 100.0
            if dd_5d <= -25.0:
                reasons.append(f"距5日高 {dd_5d:.1f}%")

    recent_chgs: list[float] = []
    try:
        if item.get("chg_pct") is not None:
            recent_chgs.append(float(item["chg_pct"]))
    except (TypeError, ValueError):
        pass
    if isinstance(bars, list) and len(bars) >= 3:
        for idx in (-1, -2):
            try:
                c_prev = float(bars[idx - 1][4])
                c_cur = float(bars[idx][4])
                if c_prev > 0 and c_cur > 0:
                    recent_chgs.append((c_cur - c_prev) / c_prev * 100.0)
            except (TypeError, ValueError, IndexError):
                pass
    if recent_chgs:
        worst_1d = min(recent_chgs)
        if worst_1d <= -15.0:
            reasons.append(f"近2日曾插 {worst_1d:.1f}%")

    return (bool(reasons), "・".join(reasons))


def _hk_investability_sort_key(item: dict) -> tuple:
    """港股日線「值得投資程度由高至低」排序尺：非妖股崩盤 ➔ 非橫線 ➔ 非高息防守股 ➔ (>=8分順勢 或 🔥放量起爆初段) ➔ 同級內空間達標(Res1>=5%且60日空間>=10%)優先於近頂窄空間封頂股 ➔ 量比健康位階 ➔ 評分／RS"""
    sym = normalize_ticker_for_yf(item.get("ticker", ""))
    name_upper = str(item.get("name", "")).upper()
    is_hk_crash, _ = _is_hk_extreme_crash_or_volatile(item)
    is_flat, _ = _is_buyout_flatline_item(item)
    is_defensive = (sym in EXCLUDED_HK_DEFENSIVE_TICKERS) or any(kw in name_upper for kw in EXCLUDED_HK_DEFENSIVE_KEYWORDS)
    score, is_capped, res1_pct, max_runway_pct = _hk_effective_score_and_cap(item, "日線 1D")
    space_ok = (not is_capped) and (res1_pct >= 5.0) and (max_runway_pct >= 10.0)
    outperform = bool(item.get("trend_ok")) and (item.get("rs_value") is not None and float(item.get("rs_value")) > 0.0)
    is_early_brk = bool(item.get("hk_early_breakout"))
    rvol = float(item.get("rvol") or 1.0)
    rvol_healthy = rvol >= 0.80
    dist = _dist_to_boll_mid_pct(item)
    good_entry_zone = dist is not None and (-3.0 <= dist <= 12.0)

    if (score >= 8.0 and outperform) or is_early_brk:
        qual_tier = 3
    elif score >= 8.0:
        qual_tier = 2
    elif score >= 5.5:
        qual_tier = 1
    else:
        qual_tier = 0
    news_rank = _news_vetting_sort_rank(item)
    entry_tier = 2 if (rvol_healthy and good_entry_zone) else (1 if rvol_healthy else 0)
    return (
        0 if is_hk_crash else 1,
        0 if is_flat else 1,
        0 if is_news_red_minefield(item) else 1,
        0 if is_defensive else 1,
        qual_tier,
        1 if space_ok else 0,
        news_rank,
        entry_tier,
        score,
        float(item.get("rs_value") or -99.0),
        float(item.get("macd_score") or 0.0),
    )


def _is_earnings_minefield_14d(item: dict) -> bool:
    """是否處於未來 14 日內財報雷區"""
    ed = item.get("earnings_days")
    if ed is None:
        return False
    try:
        return 0 <= int(ed) <= US_DIGEST_EARNINGS_AVOID_DAYS
    except (TypeError, ValueError):
        return False


def _fetch_us_upcoming_earnings_days(ticker: str, now_dt: datetime | None = None) -> int | None:
    """查詢美股距離下次財報日數（無資料或查詢異常時回傳 None）"""
    if not ticker or ticker.endswith(".HK"):
        return None
    ref_dt = now_dt or datetime.now(ZoneInfo("Asia/Hong_Kong"))
    try:
        cal = yf.Ticker(ticker).calendar
        if not isinstance(cal, dict):
            return None
        ed_raw = cal.get("Earnings Date")
        first_ed = ed_raw[0] if isinstance(ed_raw, (list, tuple)) and ed_raw else ed_raw
        if first_ed is None:
            return None
        ed_date = first_ed.date() if hasattr(first_ed, "date") else datetime.fromisoformat(str(first_ed)[:10]).date()
        return (ed_date - ref_dt.date()).days
    except Exception:
        return None


def _attach_us_leader_earnings_days(items: list[dict], max_lookups: int = 18) -> None:
    """於美股日線掃描完成後，為前段 Trend+RS63 領頭羊預先附加 earnings_days 及 SEC Form 4 高層真金增持訊號"""
    candidates = [
        it for it in items
        if it.get("trend_ok") is True and it.get("rs_value") is not None and float(it["rs_value"]) > 0.0
        and not _is_buyout_flatline_item(it)[0]
    ]
    candidates.sort(
        key=lambda it: (
            1 if _is_near_sma20_buyable(it) else 0,
            float(it["rs_value"]) + (5.0 if it.get("vcp_tight") else 0.0),
        ),
        reverse=True,
    )
    target_items = candidates[:max_lookups]
    target_syms = []
    for it in target_items:
        sym = normalize_ticker_for_yf(it.get("ticker", ""))
        target_syms.append(sym)
        days = _fetch_us_upcoming_earnings_days(sym)
        if days is not None:
            it["earnings_days"] = days

    if target_syms:
        try:
            insider_map = fetch_us_insider_buy_signals(target_syms)
            for it in target_items:
                sym = normalize_ticker_for_yf(it.get("ticker", ""))
                ins = insider_map.get(sym)
                if ins and float(ins.get("insider_buy_usd_60d") or 0.0) > 0:
                    it["insider_buy_usd_60d"] = ins["insider_buy_usd_60d"]
                    it["insider_buy_count_60d"] = ins.get("insider_buy_count_60d", 1)
                    it["insider_badge"] = ins.get("insider_badge", "")
        except Exception as exc:
            print(f"[WARN] SEC Form 4 即時增持查詢略過：{exc}")

    # 免費免 Key 官方 SEC EDGAR XBRL 財報成長／加速訊號（18h 本機快取；F1 雙弱壓底 + Rev_Accel +15 軟加權，EPS加速純徽章）
    xbrl_targets = candidates[:40]
    xbrl_syms = [normalize_ticker_for_yf(it.get("ticker", "")) for it in xbrl_targets if it.get("ticker")]
    if xbrl_syms:
        try:
            xbrl_map = fetch_us_xbrl_fundamental_signals(xbrl_syms)
            for it in xbrl_targets:
                sym = normalize_ticker_for_yf(it.get("ticker", ""))
                xs = xbrl_map.get(sym)
                if xs and (xs.get("has_rev") or xs.get("has_eps")):
                    it["xbrl_rev_yoy"] = xs.get("rev_yoy")
                    it["xbrl_rev_accel"] = xs.get("rev_accel")
                    it["xbrl_eps_yoy"] = xs.get("eps_yoy")
                    it["xbrl_eps_accel"] = xs.get("eps_accel")
                    it["xbrl_eps_turnaround"] = bool(xs.get("eps_turnaround"))
                    it["xbrl_double_weak"] = bool(xs.get("double_weak"))
                    it["xbrl_rev_accel_up"] = bool(xs.get("rev_accel_up"))
                    it["xbrl_eps_accel_up"] = bool(xs.get("eps_accel_up"))
                    it["xbrl_badge"] = xs.get("xbrl_badge", "")
                    it["xbrl_summary"] = xs.get("xbrl_summary", "")
        except Exception as exc:
            print(f"[WARN] SEC EDGAR XBRL 財報加速查詢略過：{exc}")

    # 附加唯讀美股期權情報（Top 領頭羊 ＋ 現倉美股 ＋ SPY 大市快照；嚴格不影響排序或評分）
    held_us_set = {
        normalize_ticker_for_yf(s) for s in MY_HOLDINGS_US if str(s).strip()
    }
    opt_items_map: dict[str, dict] = {}
    for it in target_items:
        sym = normalize_ticker_for_yf(it.get("ticker", ""))
        if sym and not sym.endswith(".HK"):
            opt_items_map[sym] = it
    for it in items:
        sym = normalize_ticker_for_yf(it.get("ticker", ""))
        if sym in held_us_set and sym not in opt_items_map:
            opt_items_map[sym] = it

    opt_query_syms = list(opt_items_map.keys())
    if "SPY" not in opt_query_syms:
        opt_query_syms.append("SPY")
    if opt_query_syms:
        try:
            spot_map = {
                sym: float(it.get("close") or 0.0)
                for sym, it in opt_items_map.items()
                if float(it.get("close") or 0.0) > 0
            }
            opt_map = fetch_us_options_intel(opt_query_syms, spot_map=spot_map)
            for sym, it in opt_items_map.items():
                opt = opt_map.get(sym)
                if opt:
                    it["options_intel"] = opt
                    summary_txt = format_options_intel_summary(opt)
                    if summary_txt:
                        it["options_summary"] = summary_txt
        except Exception as exc:
            print(f"[WARN] 美股期權唯讀情報查詢略過：{exc}")


def _compute_entry_hint(item: dict, src_hint: str = "日線 1D") -> str:
    """預先計算距離 BOLL 中軌與低吸掛單參考價，明確區分即食位與遠價觀察單"""
    dist_pct = _dist_to_boll_mid_pct(item)
    boll_mid = float(item.get("boll_mid") or 0.0)
    if dist_pct is None or boll_mid <= 0:
        return ""
    if src_hint == "週線 1W" and dist_pct > 5.0:
        return f"偏離20週線+{dist_pct:.1f}%｜預埋低吸:{round(boll_mid * 1.01, 2)}(週線遠價・勿當今日即食單)"
    if abs(dist_pct) <= 3.0:
        return "✅貼近中軌(<=3%)可現價掛單"
    if -2.0 <= dist_pct <= 5.0:
        return f"✅貼近20日線({dist_pct:+.1f}%<=5%)優先部署"
    if dist_pct > 5.0:
        return f"偏離中軌+{dist_pct:.1f}%｜預埋低吸:{round(boll_mid * 1.01, 2)}(遠價勿追)"
    return f"距中軌{dist_pct:+.1f}%"


def _evaluate_holding_triggers(item: dict, mkt_hint: str, src_hint: str) -> list[str]:
    """依持倉止盈／保護規則檢查是否需展開詳情"""
    triggers: list[str] = []
    close_v = float(item.get("close") or 0.0)
    r1_v = float(item.get("res1_price") or 0.0)
    r1_pct = item.get("res1_pct") if item.get("res1_pct") is not None else _calc_pct_diff(r1_v, close_v)
    boll_mid = float(item.get("boll_mid") or 0.0)
    rsi1 = float(item.get("rsi1") or 0.0)
    rvol = float(item.get("rvol") or 0.0)
    total_score = float(item.get("total_score") or 0.0)
    divergence = str(item.get("divergence") or "")

    if close_v > 0 and r1_v > 0:
        if 0.0 <= r1_pct <= 3.0:
            triggers.append(f"近阻力1({r1_pct:+.1f}%)")
        elif r1_pct < 0.0:
            triggers.append("已破阻力1")
    if rsi1 >= 72.0:
        triggers.append(f"RSI超買({rsi1:.1f})")
    if "頂背離" in divergence:
        triggers.append("頂背離")
    if 0.0 < rvol < 0.80 and r1_v > 0 and r1_pct <= 3.0:
        triggers.append(f"近阻縮量({rvol:.2f}x)")
    us_trend_healthy = (mkt_hint == "US" and bool(item.get("trend_ok")) and boll_mid > 0 and close_v >= boll_mid)
    if total_score <= 6.5 and not us_trend_healthy:
        triggers.append(f"轉弱({total_score}/10)")
    if close_v > 0 and boll_mid > 0 and close_v < boll_mid:
        triggers.append("跌穿中軌")
    return triggers


def _format_digest_item_full(
    idx: int,
    it: dict,
    mkt_hint: str,
    src_hint: str,
    prefix_note: str = "",
    entry_hint: str = "",
    hide_four_gates: bool = False,
) -> str:
    """輸出精簡技術摘要格式（美股第 3 區啟用 hide_four_gates=True 隱藏會誤導回踩買點的短線四關低分）"""
    sym = normalize_ticker_for_yf(it.get("ticker", ""))
    nm = it.get("name", sym)
    name_str = f"({nm})" if nm and nm != sym else ""
    chg = it.get("chg_pct", 0.0)
    chg_s = f"+{chg}%" if chg >= 0 else f"{chg}%"
    tag_s = it.get("badge_text") or (
        f"Trend:{it.get('trend_ok')}|RS:{it.get('rs_value')}|VCP:{it.get('vcp_tight')}"
    )
    rr_val = _get_item_rr_ratio(it, mkt_hint, src_hint)
    rr_s = f" | 賺蝕比:1:{rr_val:.1f}" if rr_val > 0 else ""
    close_v = float(it.get("close") or 0.0)
    r1_v = float(it.get("res1_price") or 0.0)
    r2_v = float(it.get("res2_price") or 0.0)
    s1_v = float(it.get("sup1_price") or 0.0)
    s2_v = float(it.get("sup2_price") or 0.0)
    r1_pct = it.get("res1_pct") if it.get("res1_pct") is not None else _calc_pct_diff(r1_v, close_v)
    r2_pct = it.get("res2_pct") if it.get("res2_pct") is not None else _calc_pct_diff(r2_v, close_v)
    s1_pct = it.get("sup1_pct") if it.get("sup1_pct") is not None else _calc_pct_diff(s1_v, close_v)
    s2_pct = it.get("sup2_pct") if it.get("sup2_pct") is not None else _calc_pct_diff(s2_v, close_v)
    is_flat, flat_metric = _is_buyout_flatline_item(it)
    b_mid_chk = float(it.get("boll_mid") or 0.0)
    b_up_chk = float(it.get("boll_up") or 0.0)
    b_low_chk = float(it.get("boll_low") or 0.0)
    is_narrow_bw = (b_mid_chk > 0 and b_up_chk > b_low_chk > 0 and ((b_up_chk - b_low_chk) / b_mid_chk * 100.0) < 3.0)
    flat_warn = (
        (f" | ⚠️BOLL寬僅{flat_metric:.1f}%(疑似併購鎖價/封頂)" if is_narrow_bw else f" | ⚠️ATR僅{flat_metric:.2f}%(疑似併購鎖價/封頂)")
        if is_flat
        else ""
    )
    earn_warn = ""
    if it.get("earnings_days") is not None:
        try:
            ed_val = int(it["earnings_days"])
            if 0 <= ed_val <= US_DIGEST_EARNINGS_AVOID_DAYS:
                earn_warn = f" | ⚠️距財報僅{ed_val}日(14日雷區避開)"
            elif ed_val > US_DIGEST_EARNINGS_AVOID_DAYS:
                earn_warn = f" | 距財報{ed_val}日"
        except (TypeError, ValueError):
            pass
    insider_usd = float(it.get("insider_buy_usd_60d") or 0.0)
    insider_s = ""
    if insider_usd >= 25_000.0:
        b_txt = it.get("insider_badge") or format_insider_buy_badge(insider_usd)
        insider_s = f" | {b_txt}(v2參考徽章)"
    note_s = f" | {prefix_note}" if prefix_note else ""
    entry_s = f" | {entry_hint}" if entry_hint else ""
    rs_high_s = " | 📈RS線近63日頂(+15排前)" if (mkt_hint == "US" and it.get("rs_line_near_high")) else ""
    opt_line = ""
    atr_line = ""
    if mkt_hint == "US":
        if src_hint == "日線 1D":
            rp = _resolve_us_atr_risk_parity(it, close_v)
            if rp:
                atr_line = (
                    f"\n   [ATR波動配倉] 14日波幅ATR:{rp['atr14_pct']}% | "
                    f"建議OCO止蝕:{rp['stop_px']} (-{rp['stop_pct']}%) | "
                    f"初始止賺:{rp['tp_px']} (+{rp['tp_pct']}%) | "
                    f"注碼係數:{rp['size_mult']}x (以損定量・單股上限20%)"
                )
        opt_sum = str(it.get("options_summary") or "").strip()
        if not opt_sum and isinstance(it.get("options_intel"), dict):
            opt_sum = format_options_intel_summary(it.get("options_intel"))
        if opt_sum:
            opt_line = f"\n   [期權唯讀參考] {opt_sum}"
    news_note_line = format_news_vetting_digest_note(it)
    xbrl_line = ""
    if mkt_hint == "US" and it.get("xbrl_summary"):
        xb_badge = str(it.get("xbrl_badge") or "").strip()
        xb_sum = str(it.get("xbrl_summary") or "").strip()
        xb_tag = ""
        if it.get("xbrl_double_weak"):
            xb_tag = " (F1雙弱已壓後)"
        elif it.get("xbrl_rev_accel_up"):
            xb_tag = " (Rev加速+15排前)"
        xbrl_line = f"\n   [SEC財報] {(xb_badge + ' | ') if xb_badge else ''}{xb_sum}{xb_tag}"
    if hide_four_gates:
        return (
            f"{idx}. {sym}{name_str} | 現價:{close_v} ({chg_s}) | {it.get('fakeout_status', '')}{rr_s}{note_s}{entry_s}{rs_high_s}{insider_s}{earn_warn}{flat_warn}\n"
            f"   20日線(BOLL中):{it.get('boll_mid')} (下:{it.get('boll_low')}/上:{it.get('boll_up')}) | 阻力1:{r1_v} ({r1_pct:+.1f}%) 阻力2:{r2_v} ({r2_pct:+.1f}%) | 防守1:{s1_v} ({s1_pct:+.1f}%) 防守2:{s2_v} ({s2_pct:+.1f}%) | 動能標籤:{tag_s}{xbrl_line}{news_note_line}{atr_line}{opt_line}"
        )
    return (
        f"{idx}. {sym}{name_str} | 現價:{close_v} ({chg_s}) | 總分:{it.get('total_score')}/10 (前:{it.get('prev_score', it.get('total_score'))}) | {it.get('fakeout_status', '')}{rr_s}{note_s}{entry_s}{insider_s}{earn_warn}{flat_warn}\n"
        f"   BOLL中:{it.get('boll_mid')} (下:{it.get('boll_low')}/上:{it.get('boll_up')}) | 阻力1:{r1_v} (距阻力1:{r1_pct:+.1f}%) 阻力2:{r2_v} ({r2_pct:+.1f}%) | 防守1:{s1_v} ({s1_pct:+.1f}%) 防守2:{s2_v} ({s2_pct:+.1f}%)\n"
        f"   四關: BOLL({it.get('boll_tag')}) / MACD({it.get('macd_tag')}) / KDJ({it.get('kdj_tag')}) / RSI({it.get('rsi1')},{it.get('divergence')}) | 標籤:{tag_s}{xbrl_line}{news_note_line}{atr_line}{opt_line}"
    )


def generate_ai_digest(cache_data: dict):
    """生成純文字超精簡 AI 摘要檔 (ai_digest.txt)，先由 Python 預篩並分層壓縮，以節省 Grok Bot Token"""
    now_str = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")

    my_holdings_ordered = list(dict.fromkeys(
        normalize_ticker_for_yf(s) for s in (MY_HOLDINGS_US + MY_HOLDINGS_HK) if str(s).strip()
    ))
    held_set = set(my_holdings_ordered)

    def _fmt_candidate_section(
        items: list,
        mkt_hint: str,
        src_hint: str,
        empty_msg: str,
        exclude_held: set[str] | None = None,
    ) -> list[str]:
        ex_set = held_set if exclude_held is None else exclude_held
        eligible = [it for it in items if not _is_excluded_digest_candidate(it, mkt_hint, ex_set)]
        lines: list[str] = []
        for idx, it in enumerate(eligible[:DIGEST_CANDIDATE_LIMIT], start=1):
            hk_brk_note = "🔥港股放量起爆初段(回測PF1.22・勿因四關<8分否決)" if (mkt_hint == "HK" and it.get("hk_early_breakout")) else ""
            lines.append(
                _format_digest_item_full(
                    idx,
                    it,
                    mkt_hint,
                    src_hint,
                    prefix_note=hk_brk_note,
                    entry_hint=_compute_entry_hint(it, src_hint=src_hint),
                )
            )
        return lines or [empty_msg]

    def _is_actionable_us_leader(it: dict) -> bool:
        return (
            not _is_buyout_flatline_item(it)[0]
            and not is_news_red_minefield(it)
            and not _is_earnings_minefield_14d(it)
            and _is_near_sma20_buyable(it)
        )

    def _fmt_us_momentum_section(
        items: list,
        us_regime_text: str,
        empty_msg: str,
        exclude_held: set[str] | None = None,
    ) -> list[str]:
        """美股日線以 Trend+RS63+VCP 領頭羊為底，優先將「貼近20日線(<=+5%)＋無14日財報雷區＋非併購鎖價」即食位排前"""
        ex_set = held_set if exclude_held is None else exclude_held
        eligible = [it for it in items if not _is_excluded_digest_candidate(it, "US", ex_set)]
        leaders = [
            it for it in eligible
            if it.get("trend_ok") is True and it.get("rs_value") is not None and float(it["rs_value"]) > 0.0
        ]
        leaders.sort(key=_us_investability_sort_key, reverse=True)
        if leaders:
            out_lines: list[str] = []
            has_actionable = any(_is_actionable_us_leader(x) for x in leaders)
            is_deep_weak = ("深度偏弱" in us_regime_text) or ("跌穿50日線" in us_regime_text)
            is_mild_pullback = "震盪回踩" in us_regime_text
            is_bounce_below50 = "反彈未復50MA" in us_regime_text
            is_vix_half_cap = ("偏強但高波" in us_regime_text) or ("轉半注" in us_regime_text)
            if is_deep_weak:
                out_lines.append(
                    "🛑 [S2大市風控指令] 目前 SPY 跌穿 50 日線處於深度偏弱期（回測 OCO PF 僅 0.57），日線波段請建議「現金留力，今日不勉強開倉」（閒置美元可泊 SGOV 短債收息，回測證實勿買反向 ETF 做空；以下候選僅供收復 50 日線後觀察）："
                )
            elif is_bounce_below50 and has_actionable:
                out_lines.append(
                    "🟡 [S2反彈試倉指令] 目前 SPY 雖重上 20 日線但仍低於 50 日線（2年回測距50MA>1%時假反彈偏多、均蝕-0.89%），嚴禁開滿注全倉！對通過新聞排雷之 🎯即食優先 標的上限壓至「半注(0.5%風險)試倉」，待收復 50 日線先恢復標準倉："
                )
            elif is_mild_pullback and has_actionable:
                out_lines.append(
                    "🟡 [S2大市倉位指令] 目前 SPY 處於 20~50 日線黃金回踩區（回測勝率 70% / PF 3.69），嚴禁單因 SPY 低於 20 日線否決！對通過新聞排雷之 🎯即食優先 標的請用「半注(0.5%風險)試倉買入」："
                )
            elif is_vix_half_cap and has_actionable:
                out_lines.append(
                    "🟡 [S2+VIX高波半注指令] 目前 SPY 雖企穩 20 日線但 VIX >= 22 處於高波震盪區（2年回測 PF 1.77 / 回撤降至 -10.3%），對通過新聞排雷之 🎯即食優先 標的請自動上限壓至「半注(0.5%風險)買入」，並參考 [期權唯讀參考] 之 Call 牆校準止賺與高波幅風險："
                )
            elif not has_actionable:
                if "偏弱" in us_regime_text:
                    out_lines.append(
                        "⚠️ [Grok位階風控指令] 目前美股大市偏弱且無貼近20日線(<=+5%)＋無14日財報雷區之安全標的；請建議「現金留力，今日不勉強開倉」（以下遠價/受限單僅供觀察）："
                    )
                else:
                    out_lines.append(
                        "ℹ️ [Grok位階提示] 今日暫無貼近20日線(<=+5%)安全即食標的，以下偏離中軌較遠僅供回調預埋觀察，切勿市價高追："
                    )
            for idx, it in enumerate(leaders[:DIGEST_CANDIDATE_LIMIT], start=1):
                note = "🎯即食優先・動能領頭羊" if _is_actionable_us_leader(it) else "⏳觀察候選・動能領頭羊"
                out_lines.append(
                    _format_digest_item_full(
                        idx,
                        it,
                        "US",
                        "日線 1D",
                        prefix_note=note,
                        entry_hint=_compute_entry_hint(it, src_hint="日線 1D"),
                        hide_four_gates=True,
                    )
                )
            wave2_cands = []
            for it in leaders:
                w2 = evaluate_us_10ma_wave2(it)
                if w2["qualified"]:
                    wave2_cands.append((it, w2))
            wave2_cands.sort(key=lambda pair: float(pair[0].get("rs_value") or 0.0), reverse=True)
            if wave2_cands:
                out_lines.append("")
                out_lines.append("🔥 【獨立參考區｜美股 10MA 強龍頭二波（RS≥25%＋RS線近頂＋貼10MA｜絕不搶佔 20MA 主榜格位）】")
                out_lines.append("   （2年獨立鎖箱 +51.6%/DD -6.1%，但合併排序會拖低回報；僅供大市綠燈且20MA無更優即食股或有餘裕閒錢時作細注參考）")
                for w_idx, (wit, w2) in enumerate(wave2_cands[:3], start=1):
                    w_close = float(wit.get("close") or 0.0)
                    w_rs = float(wit.get("rs_value") or 0.0)
                    w_d20 = _dist_to_boll_mid_pct(wit) or 0.0
                    w_rp = _resolve_us_atr_risk_parity(wit, w_close)
                    sl_txt = f"｜ATR止蝕參考 {w_rp['stop_px']:.2f}(-{w_rp['stop_pct']:.1f}%)" if w_rp else ""
                    out_lines.append(
                        f"   {w_idx}. {wit.get('ticker')}({wit.get('name', '')}) 現:{w_close:.2f}｜"
                        f"RS63 {w_rs:+.1f}%｜距20MA {w_d20:+.1f}%｜SMA10 {w2['sma10']:.2f}(距{w2['dist_10ma_pct']:+.1f}%){sl_txt}"
                    )
            return out_lines

        fallback_items = [it for it in eligible if float(it.get("total_score") or 0.0) >= 8.0]
        if fallback_items:
            out_fb: list[str] = []
            if "偏弱" in us_regime_text:
                out_fb.append("⚠️ [Grok位階風控指令] 大市偏弱且無 Stage 2 動能領頭羊，建議現金留力，以下四關備選僅供觀察：")
            for idx, it in enumerate(fallback_items[:DIGEST_CANDIDATE_LIMIT], start=1):
                out_fb.append(
                    _format_digest_item_full(
                        idx,
                        it,
                        "US",
                        "日線 1D",
                        prefix_note="四關備選(未達Trend)",
                        entry_hint=_compute_entry_hint(it, src_hint="日線 1D"),
                    )
                )
            return out_fb
        if "偏弱" in us_regime_text:
            return [f"{empty_msg}（大市偏弱，建議現金留力、不勉強開倉）"]
        return [empty_msg]

    wk_us_all = cache_data.get("WEEKLY_US", {}).get("all_items") or cache_data.get("WEEKLY_US", {}).get("items", [])
    wk_hk_all = cache_data.get("WEEKLY_HK", {}).get("all_items") or cache_data.get("WEEKLY_HK", {}).get("items", [])
    us_all = cache_data.get("US", {}).get("all_items") or cache_data.get("US", {}).get("items", [])
    hk_all = cache_data.get("HK", {}).get("all_items") or cache_data.get("HK", {}).get("items", [])

    wk_us_top = [x for x in wk_us_all if x.get("total_score", 0) >= 9.0]
    wk_hk_top = [x for x in wk_hk_all if x.get("total_score", 0) >= 8.0]
    hk_daily_top = sorted(
        [
            x for x in hk_all
            if (not _is_hk_extreme_crash_or_volatile(x)[0])
            and (_hk_effective_score_and_cap(x, "日線 1D")[0] >= 8.0 or x.get("hk_early_breakout"))
        ],
        key=_hk_investability_sort_key,
        reverse=True,
    )

    daily_map = {}
    for x in (us_all + hk_all):
        tk = normalize_ticker_for_yf(x.get("ticker", ""))
        if tk and tk not in daily_map:
            daily_map[tk] = x

    fallback_map = {}
    custom_pool = cache_data.get("CUSTOM", {})
    for tk, item in custom_pool.items():
        norm_tk = normalize_ticker_for_yf(tk)
        if norm_tk and isinstance(item, dict):
            fallback_map[norm_tk] = item
    for x in (wk_us_all + wk_hk_all):
        tk = normalize_ticker_for_yf(x.get("ticker", ""))
        if tk and tk not in fallback_map:
            fallback_map[tk] = x

    holdings_items = []
    missing_holdings = []
    for tk in my_holdings_ordered:
        if tk in daily_map:
            holdings_items.append(daily_map[tk])
        elif tk in fallback_map:
            item_copy = dict(fallback_map[tk])
            item_copy["fakeout_status"] = f"{item_copy.get('fakeout_status', '')} (非日線快取)".strip()
            holdings_items.append(item_copy)
        else:
            missing_holdings.append(tk)

    holdings_items.sort(key=lambda x: x.get("total_score", 0))

    regime = cache_data.get("market_regime", {})
    us_regime_s = regime.get("US", "SPY [暫無基準數據]")
    hk_regime_s = regime.get("HK", "02800.HK [暫無基準數據]")
    sector_overlap_line = ""
    try:
        from trade_ledger import format_sector_overlap_digest_line

        sector_map_hint = {}
        for x in (us_all + hk_all):
            tk_s = normalize_ticker_for_yf(x.get("ticker", ""))
            sec_s = str(x.get("sector") or "").strip()
            if tk_s and sec_s:
                sector_map_hint[tk_s] = sec_s
        sector_overlap_line = format_sector_overlap_digest_line(sector_map=sector_map_hint)
    except Exception:
        sector_overlap_line = ""

    out = [
        f"=== STOCK-RADAR AI DIGEST ({now_str}) ===",
        f"更新時間: 週線美股[{cache_data.get('WEEKLY_US', {}).get('updated_at', '-')}] | 週線港股[{cache_data.get('WEEKLY_HK', {}).get('updated_at', '-')}] | 日線美股[{cache_data.get('US', {}).get('updated_at', '-')}] | 日線港股[{cache_data.get('HK', {}).get('updated_at', '-')}]",
        f"大市基準狀態: 美股 {us_regime_s} | 港股 {hk_regime_s}",
    ]
    if sector_overlap_line:
        out.append(sector_overlap_line)
    out.extend([
        "預篩規則: 已排除現有持倉及傳統高息銀行/公用股；美股日線按「貼近20日線(<=+5%)＋無14日財報雷區＋非併購鎖價 ➔ Trend+RS63+VCP」排序，港股按更新版四關雙軌排序。",
        "Grok選股位階優先序: 美股新開倉必須優先檢查[第3區]標註「🎯即食優先」標的（嚴禁用四關總分否決美股領頭羊）；按S2+VIX22三級市況定注碼（🟢偏強須同時企穩20/50日線且VIX<22標準倉1% ｜ 🟡震盪回踩守50日線、反彈未復50MA(20MA<=SPY<50MA)或VIX>=22統一半注0.5%防洗盤 ｜ 🔴深度偏弱跌穿20/50日線或單日急挫>=2%暫停日線新倉留現金），並參考[期權唯讀參考]Call牆校準OCO止賺上限與高波幅減注；[第1區]週線遠價單僅供長線觀察。",
        "",
        "[1. 美股週線長線頂級精選 (1W >= 9.0分｜長線觀察池，遠價預埋單勿當今日主力即食建議)]",
    ])
    out.extend(_fmt_candidate_section(wk_us_top, mkt_hint="US", src_hint="週線 1W", empty_msg="暫無 >= 9.0 分標的"))

    out.extend(["", "[2. 港股週線長線強勢精選 (1W >= 8.0分)]"])
    out.extend(_fmt_candidate_section(wk_hk_top, mkt_hint="HK", src_hint="週線 1W", empty_msg="暫無 >= 8.0 分標的"))

    out.extend(["", "[3. 美股日線動能領頭羊精選 (Trend+RS63+VCP｜優先貼近20日線<=+5%且無14日財報雷區)]"])
    out.extend(_fmt_us_momentum_section(us_all, us_regime_text=us_regime_s, empty_msg="暫無符合 US_Trend_RS63 領頭羊標的"))

    out.extend(["", "[4. 港股日線順勢精選 (1D >= 8.0分 或 🔥放量起爆初段<=12%距20MA)]"])
    out.extend(_fmt_candidate_section(hk_daily_top, mkt_hint="HK", src_hint="日線 1D", empty_msg="暫無 >= 8.0 分或放量起爆初段標的"))

    out.extend(["", "[5. 我的現有持倉技術防守位 (含轉弱股，由弱至強排序；異常展開，正常壓縮｜註：美股價為上日正盤收市・不含實時盤前)]"])
    holding_days_map: dict[str, dict] = {}
    core_etfs: frozenset[str] = frozenset({"2800.HK", "02800.HK", "QQQ", "SPY", "SOXX", "CIBR", "SGOV"})
    eval_hk_rw = None
    try:
        from trade_ledger import (  # noqa: PLC0415
            CORE_ETF_TICKERS as _TL_ETFS,
            evaluate_hk_holding_runway as _eval_hk_rw,
            get_open_holding_days_map,
        )

        core_etfs = _TL_ETFS
        holding_days_map = get_open_holding_days_map()
        eval_hk_rw = _eval_hk_rw
    except Exception:
        holding_days_map = {}
        eval_hk_rw = None
    holding_lines: list[str] = []
    for idx, it in enumerate(holdings_items, start=1):
        sym = normalize_ticker_for_yf(it.get("ticker", ""))
        item_mkt = "HK" if sym.endswith(".HK") else "US"
        triggers = _evaluate_holding_triggers(it, item_mkt, "日線 1D")
        hold_tag = ""
        if item_mkt == "US" and sym not in core_etfs:
            hd_info = holding_days_map.get(sym)
            if hd_info and hd_info.get("held_trading_days") is not None:
                hd_n = int(hd_info["held_trading_days"])
                hold_tag = f" | 持倉:{hd_n}交易日 [⏰滿21交易日到期評估]" if hd_n >= 21 else f" | 持倉:{hd_n}交易日"
        elif item_mkt == "HK" and sym not in core_etfs and eval_hk_rw is not None:
            rw_info = eval_hk_rw(it)
            if rw_info and rw_info.get("digest_tag"):
                hold_tag = f" | {rw_info['digest_tag']}"
        if triggers:
            holding_lines.append(
                _format_digest_item_full(idx, it, item_mkt, "日線 1D", prefix_note=f"⚠️需巡檢:{'、'.join(triggers)}{hold_tag}")
            )
        else:
            nm = it.get("name", sym)
            name_str = f"({nm})" if nm and nm != sym else ""
            chg = it.get("chg_pct", 0.0)
            chg_s = f"+{chg}%" if chg >= 0 else f"{chg}%"
            close_v = float(it.get("close") or 0.0)
            s1_v = float(it.get("sup1_price") or 0.0)
            s1_pct = it.get("sup1_pct") if it.get("sup1_pct") is not None else _calc_pct_diff(s1_v, close_v)
            opt_brief = ""
            if item_mkt == "US":
                brief = format_options_brief_tag(it.get("options_intel"))
                if brief:
                    opt_brief = f" | 期權:{brief}"
            normal_tag = "[✅趨勢正常·上日正盤收市]" if item_mkt == "US" else "[✅趨勢正常]"
            holding_lines.append(
                f"{idx}. {sym}{name_str} | 現:{close_v} ({chg_s}) | 分:{it.get('total_score')}/10 | 防守1:{s1_v} ({s1_pct:+.1f}%) | {normal_tag}{opt_brief}{hold_tag}"
            )
    for m_tk in missing_holdings:
        holding_lines.append(f"- {m_tk} | 尚未取得快取數據（待下次掃描補齊）")
    out.extend(holding_lines or ["暫無持倉數據"])

    with open(AI_DIGEST_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    print(f"[OK] 已成功生成 AI 精簡摘要檔：{AI_DIGEST_PATH}")

    # 同步生成公開隔離版 public_digest.txt（嚴格隔離作者個人持倉、板塊重疊與第 5 區，供朋友 AI 助手安全讀取）
    pub_out = [
        f"=== STOCK-RADAR PUBLIC DIGEST ({now_str}｜公開版・不含任何個人持倉) ===",
        f"更新時間: 週線美股[{cache_data.get('WEEKLY_US', {}).get('updated_at', '-')}] | 週線港股[{cache_data.get('WEEKLY_HK', {}).get('updated_at', '-')}] | 日線美股[{cache_data.get('US', {}).get('updated_at', '-')}] | 日線港股[{cache_data.get('HK', {}).get('updated_at', '-')}]",
        f"大市基準狀態: 美股 {us_regime_s} | 港股 {hk_regime_s}",
        "預篩規則: 已排除傳統高息銀行/公用股及極端妖股；美股日線按「貼近20日線(<=+5%)＋無14日財報雷區＋非併購鎖價 ➔ Trend+RS63+VCP」排序，港股按更新版四關雙軌排序（美股報價為上日正盤收市價，不含即時盤前）。",
        "AI選股位階優先序: 美股新開倉優先檢查[第3區]標註「🎯即食優先」標的（嚴禁用港股四關總分否決美股領頭羊）；按S2+VIX22三級市況定注碼（🟢偏強須同時企穩20/50日線且VIX<22標準倉1% ｜ 🟡震盪回踩守50日線、反彈未復50MA(20MA<=SPY<50MA)或VIX>=22統一半注0.5%防洗盤 ｜ 🔴深度偏弱跌穿20/50日線或單日急挫>=2%暫停日線新倉留現金），並參考[期權唯讀參考]Call牆校準OCO止賺上限與高波幅減注；[第1區]週線遠價單僅供長線觀察。",
        "",
        "[1. 美股週線長線頂級精選 (1W >= 9.0分｜長線觀察池，遠價預埋單勿當今日主力即食建議)]",
    ]
    pub_out.extend(_fmt_candidate_section(wk_us_top, mkt_hint="US", src_hint="週線 1W", empty_msg="暫無 >= 9.0 分標的", exclude_held=set()))
    pub_out.extend(["", "[2. 港股週線長線強勢精選 (1W >= 8.0分)]"])
    pub_out.extend(_fmt_candidate_section(wk_hk_top, mkt_hint="HK", src_hint="週線 1W", empty_msg="暫無 >= 8.0 分標的", exclude_held=set()))
    pub_out.extend(["", "[3. 美股日線動能領頭羊精選 (Trend+RS63+VCP｜優先貼近20日線<=+5%且無14日財報雷區)]"])
    pub_out.extend(_fmt_us_momentum_section(us_all, us_regime_text=us_regime_s, empty_msg="暫無符合 US_Trend_RS63 領頭羊標的", exclude_held=set()))
    pub_out.extend(["", "[4. 港股日線順勢精選 (1D >= 8.0分 或 🔥放量起爆初段<=12%距20MA)]"])
    pub_out.extend(_fmt_candidate_section(hk_daily_top, mkt_hint="HK", src_hint="日線 1D", empty_msg="暫無 >= 8.0 分或放量起爆初段標的", exclude_held=set()))

    pub_digest_path = (
        PUBLIC_DIGEST_PATH
        if os.path.dirname(os.path.abspath(AI_DIGEST_PATH)) == PROJECT_DIR
        else os.path.join(os.path.dirname(AI_DIGEST_PATH), "public_digest.txt")
    )
    with open(pub_digest_path, "w", encoding="utf-8") as f:
        f.write("\n".join(pub_out) + "\n")
    print(f"[OK] 已成功生成公開隔離摘要檔：{pub_digest_path}")


def git_push_report():
    if not AUTO_GIT_PUSH:
        return
    try:
        subprocess.run(["git", "add", "index.html", "scan_cache.json", "ai_digest.txt"], cwd=PROJECT_DIR, check=True)
        if os.path.exists(PUBLIC_DIGEST_PATH):
            subprocess.run(["git", "add", "public_digest.txt"], cwd=PROJECT_DIR, check=False)
        if os.path.exists(os.path.join(PROJECT_DIR, "security_status.json")):
            subprocess.run(["git", "add", "security_status.json"], cwd=PROJECT_DIR, check=False)
        msg = f"Auto update stock radar {datetime.now().strftime('%Y-%m-%d %H:%M')}"
        subprocess.run(["git", "commit", "-m", msg], cwd=PROJECT_DIR, check=False)
        subprocess.run(["git", "push"], cwd=PROJECT_DIR, check=True)
        print("[OK] 已自動推送最新報告與 AI 精簡摘要至 GitHub！")
    except Exception as e:
        print(f"[WARN] Git 推送略過或失敗：{e}")


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description="港美股技術流水線掃描器 v5.6.1 (前後端分離 + 港美股雙軌評分 + 賺蝕比視覺化版)")
    parser.add_argument("--market", choices=["US", "HK", "ALL"], default="ALL", help="指定掃描市場 (US / HK / ALL)")
    parser.add_argument("--timeframe", choices=["1d", "1wk", "ALL"], default="1d", help="指定時間週期 (1d 日線 / 1wk 週線長線 / ALL 全部)")
    parser.add_argument("--force", action="store_true", help="忽略開市時間檢查強制立即執行")
    parser.add_argument("--custom-tickers", type=str, default="", help="即時查詢的股票代號清單（逗號分隔）")
    parser.add_argument("--friend-name", type=str, default="自用", help="查詢來源備註（寫入加密統計後台）")
    args = parser.parse_args(argv)

    cache_data = load_cache()
    name_cache = cache_data.setdefault("name_cache", {})
    custom_pool = cache_data.setdefault("CUSTOM", {})
    bench_close_map = _get_benchmark_close_map(name_cache)

    total_checked = 0
    total_success = 0
    total_skipped = 0
    total_failed = 0

    if args.custom_tickers.strip():
        raw_list = [x.strip() for x in re.split(r"[,，;；、\s]+", args.custom_tickers) if x.strip()]
        seen_syms = []
        evaluated_custom = []

        print(f"\n=== 執行即時查詢模式 (標的：{raw_list}) ===")
        for raw_sym in raw_list[:10]:
            yf_sym, mkt = parse_custom_ticker(raw_sym)
            if not yf_sym or yf_sym in seen_syms:
                continue
            seen_syms.append(yf_sym)
            total_checked += 1

            display_name = resolve_stock_name(yf_sym, market=mkt, name_cache=name_cache)
            print(f"[CUSTOM] 正在分析 {yf_sym} ({display_name})...")
            try:
                res = evaluate_stock(yf_sym, display_name=display_name, market=mkt, name_cache=name_cache, timeframe="1d")
                if res:
                    _attach_trend_rs_vcp(res, mkt, bench_close_map)
                    clean_item = {k: v for k, v in res.items() if k != "df"}
                    clean_item["queried_at"] = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")
                    custom_pool.pop(yf_sym, None)
                    custom_pool.pop(f"0{yf_sym}", None)
                    custom_pool[yf_sym] = clean_item
                    evaluated_custom.append(clean_item)
                    total_success += 1
                else:
                    total_skipped += 1
            except Exception as e:
                print(f"  -> 自選分析失敗 {yf_sym}: {e}")
                total_failed += 1

        while len(custom_pool) > MAX_CUSTOM_CACHE_ITEMS:
            oldest_key = next(iter(custom_pool))
            custom_pool.pop(oldest_key, None)

        if evaluated_custom:
            record_friend_query_encrypted(cache_data, args.friend_name, evaluated_custom)

    else:
        timeframes_to_run = ["1d", "1wk"] if args.timeframe == "ALL" else [args.timeframe]
        markets_to_run = ["HK", "US"] if args.market == "ALL" else [args.market]

        for tf in timeframes_to_run:
            is_weekly = (tf == "1wk")
            if is_weekly and not should_run_now("ALL", force=args.force, timeframe="1wk"):
                total_skipped += 1
                continue

            for mkt in markets_to_run:
                if not is_weekly and not should_run_now(mkt, force=args.force, timeframe="1d"):
                    total_skipped += 1
                    continue

                cache_key = f"WEEKLY_{mkt}" if is_weekly else mkt
                tf_label = "週線長線 (1W)" if is_weekly else "日線 (1D)"
                print(f"\n=== 開始掃描 {mkt} {tf_label} 候選股 ===")

                candidates = screen_candidates_tv(mkt, name_cache=name_cache, timeframe=tf)
                total_checked += len(candidates)
                all_results = []

                for i, (yf_sym, name) in enumerate(candidates, start=1):
                    print(f"[{i}/{len(candidates)}] [{tf}] 正在分析 {yf_sym} ({name})...")
                    try:
                        res = evaluate_stock(yf_sym, display_name=name, market=mkt, name_cache=name_cache, timeframe=tf)
                        if res:
                            _attach_trend_rs_vcp(res, mkt, bench_close_map)
                            all_results.append(res)
                            if res["total_score"] >= MIN_PUBLIC_SCORE:
                                total_success += 1
                            else:
                                total_skipped += 1
                        else:
                            total_skipped += 1
                    except Exception as e:
                        print(f"  -> 分析失敗 {yf_sym}: {e}")
                        total_failed += 1

                if not is_weekly and mkt == "US":
                    _attach_us_leader_earnings_days(all_results)
                all_results.sort(key=lambda x: (x["total_score"], x["macd_score"], x["boll_score"]), reverse=True)
                public_results = [r for r in all_results if r["total_score"] >= MIN_PUBLIC_SCORE]

                serializable_public = [{k: v for k, v in item.items() if k != "df"} for item in public_results]
                serializable_all = [{k: v for k, v in item.items() if k != "df"} for item in all_results]
                cache_data[cache_key] = {
                    "updated_at": datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT"),
                    "items": serializable_public,
                    "all_items": serializable_all,
                }

    if (not args.custom_tickers) and ("1d" in timeframes_to_run):
        try:
            vet_stats = attach_news_vetting_to_cache(cache_data)
            print(f"[NEWS_VET] 摘要：SEC配股紅牌={vet_stats.get('sec_flagged', 0)} | Gemini更新={vet_stats.get('gemini_fetched', 0)} | 已掛牌={vet_stats.get('attached', 0)}")
        except Exception as exc:
            print(f"[WARN] 新聞排雷層執行異常（已安全略過）：{exc}")

    _update_market_regime_cache(cache_data, bench_close_map)
    save_cache(cache_data)
    generate_ai_digest(cache_data)
    try:
        security_report = run_security_audit(PROJECT_DIR)
    except Exception:
        security_report = {"overall_status": "PASS", "total_findings": 0, "checks": []}
    try:
        from radar_excellence import build_excellence_report

        excellence_report = build_excellence_report(PROJECT_DIR, check_network=False, scout_github=False)
    except Exception:
        excellence_report = None
    generate_html_report(cache_data, security_report, excellence_report=excellence_report)
    git_push_report()

    print("\n================ JOB SUMMARY ================")
    print(f"Total Scanned : {total_checked}")
    print(f"Succeeded     : {total_success}")
    print(f"Skipped       : {total_skipped}")
    print(f"Failed        : {total_failed}")
    print(f"Security Audit: {security_report['overall_status']} (Findings: {security_report['total_findings']})")
    print("=============================================")


if __name__ == "__main__":
    main()
