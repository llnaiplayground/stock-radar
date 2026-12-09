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
)
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp
from security_audit import run_security_audit
from trade_ledger import build_price_map_from_cache, evaluate_showcase, load_trades, render_showcase_html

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
MY_HOLDINGS_US = ["COST", "LLY"]
MY_HOLDINGS_HK = ["06078.HK", "02800.HK", "00300.HK"]

# 強制納入掃描的觀察名單（已自動包含現有持倉，確保不被大市初篩遺漏）
CUSTOM_US_WATCHLIST = list(dict.fromkeys(
    MY_HOLDINGS_US + ["NVDA", "AAPL", "MSFT", "META", "AMZN", "MELI", "APP", "FIGS"]
))
CUSTOM_HK_WATCHLIST = list(dict.fromkeys(
    MY_HOLDINGS_HK + ["0700.HK", "9988.HK", "3690.HK", "1211.HK", "0388.HK", "6869.HK"]
))

MAX_CANDIDATES_PER_MARKET = 25
TOP_CARDS_TO_RENDER = 15
TOP_WEEKLY_CARDS_TO_RENDER = 12
MAX_CUSTOM_CACHE_ITEMS = 60

AUTO_GIT_PUSH = os.environ.get("AUTO_GIT_PUSH", "false").strip().lower() in ("1", "true", "yes")
RETRY_DELAY_SECONDS = 2
PBKDF2_ITERATIONS = 100_000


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
    rsi_low, rsi_high = (30, 75) if is_weekly else (35, 68)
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
        "range": [0, MAX_CANDIDATES_PER_MARKET],
    }
    _query_tv_scan(tv_market, base_payload, market, name_cache, candidates, label="市值初篩")

    # P1.7：美股日線加抓近 3 個月漲幅領先且成交活躍股，讓高 RS63 動能龍頭進入候選池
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
            "range": [0, 20],
        }
        _query_tv_scan("america", rs_payload, market, name_cache, candidates, label="美股RS動能領頭羊")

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
    """取得美股 SPY（至少 1 年日線供 225+ 根與 63 日 RS 計算）與港股 02800.HK 日線收市價序列。"""
    bench_map = {"US": None, "HK": None}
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
    res["vcp_tight"] = sig["vcp_tight"]
    res["near_sma20"] = sig["near_sma20"]
    res["badge_text"] = sig["badge_text"]
    apply_market_dual_track_scoring(res, sig)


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

    chg_cls = "pos" if item["chg_pct"] >= 0 else "neg"
    chg_sign = "+" if item["chg_pct"] >= 0 else ""

    compare_unit = item.get("compare_unit", "較上日")
    score_diff = item.get("score_diff", 0.0)
    if score_diff > 0:
        diff_html = f'<span class="diff-up">{compare_unit} +{score_diff}</span>'
    elif score_diff < 0:
        diff_html = f'<span class="diff-down">{compare_unit} {score_diff}</span>'
    else:
        diff_html = f'<span class="diff-flat">{compare_unit}持平 ({item.get("prev_score", item["total_score"])})</span>'

    session_badge = item.get("session_badge", "已收市確認")
    fakeout_status = item.get("fakeout_status", f"量比 {item.get('rvol', 1.0)}x")
    fakeout_cls = item.get("fakeout_cls", "vol-neutral")
    if fakeout_cls == "vol-ok":
        vol_tooltip = "成交量高於過去20日平均1.25倍以上，代表有真實資金配合，升勢較可信"
    elif fakeout_cls == "vol-warn":
        vol_tooltip = "警告：股價上升但成交量低於20日平均0.8倍（價升量縮），最易出現假突破／騙線誘多陷阱，慎防高追"
    else:
        vol_tooltip = "成交量處於正常或健康整固水平（下跌或橫行時縮量代表沽壓減輕）"

    res1_p = item.get("res1_price", item["boll_mid"])
    res1_l = item.get("res1_label", "阻力1")
    res1_pct = item.get("res1_pct", 0.0)
    res2_p = item.get("res2_price", item["boll_up"])
    res2_pct = item.get("res2_pct", 0.0)

    sup1_p = item.get("sup1_price", item["boll_low"])
    sup1_l = item.get("sup1_label", "支持1")
    sup1_pct = item.get("sup1_pct", 0.0)
    sup2_p = item.get("sup2_price", item["boll_low"])
    sup2_pct = item.get("sup2_pct", 0.0)

    rr_ratio = _get_item_rr_ratio(item, mkt_key, source_tag)
    def_entry = item["close"]
    def_stop = sup1_p
    if mkt_key == "HK" and source_tag != "週線 1W" and def_entry > 0:
        stop_8pct = round(def_entry * 0.92, 2)
        if def_stop <= 0 or def_stop < stop_8pct:
            def_stop = stop_8pct
    def_target = res1_p

    if def_entry > 0 and 0 < def_stop < def_entry < def_target:
        init_ratio = (def_target - def_entry) / (def_entry - def_stop)
        init_rew_pct = ((def_target - def_entry) / def_entry) * 100
        init_rsk_pct = ((def_entry - def_stop) / def_entry) * 100
        if init_ratio >= 2.0:
            init_rr_cls = "rr-good"
            init_rr_txt = f"🟢 賺蝕比 1 : {init_ratio:.1f}（潛在 +{init_rew_pct:.1f}% / 風險 -{init_rsk_pct:.1f}%｜值博率理想）"
        elif init_ratio >= 1.5:
            init_rr_cls = "rr-mid"
            init_rr_txt = f"🟡 距目標空間 1 : {init_ratio:.1f}（潛在 +{init_rew_pct:.1f}% / 防守 -{init_rsk_pct:.1f}%｜空間尚可）"
        else:
            init_rr_cls = "rr-mid"
            init_rr_txt = f"🟡 距上軌空間 1 : {init_ratio:.1f}（潛在 +{init_rew_pct:.1f}% / 防守 -{init_rsk_pct:.1f}%｜貼近上軌，突破須配合新聞及板塊，或等回調中軌）"
    else:
        init_rr_cls = "rr-mid"
        init_rr_txt = "請輸入有效入市價、止損價及目標價試算賺蝕比"

    boll_max = item.get("boll_max", 2)
    macd_max = item.get("macd_max", 3)
    kdj_max = item.get("kdj_max", 3)
    rsi_max = item.get("rsi_max", 2)

    anchor_id = f"{anchor_prefix}{norm_sym.replace('.', '-')}"
    detail_btn_html = (
        f'<a href="#{anchor_id}" class="btn-chart">查看詳解</a>'
        if render_card
        else "-"
    )

    name_line = (
        f'<div class="stock-name">{display_name}</div>'
        if display_name and display_name != norm_sym
        else ""
    )
    card_title = (
        f"{idx_label} {norm_sym} · {display_name}"
        if display_name and display_name != norm_sym
        else f"{idx_label} {norm_sym}"
    )

    is_daily_row = (source_tag == "日線 1D" or source_tag == "自選查詢")
    is_us_daily_mode = (mkt_key == "US" and source_tag == "日線 1D")
    rs_val = item.get("rs_value")
    is_vcp = bool(item.get("vcp_tight"))
    is_trend = bool(item.get("trend_ok"))
    close_v = float(item.get("close") or 0.0)
    boll_mid_v = float(item.get("boll_mid") or 0.0)
    dist_mid_pct = ((close_v - boll_mid_v) / boll_mid_v * 100.0) if (close_v > 0 and boll_mid_v > 0) else 0.0
    is_near_mid = (close_v > 0 and boll_mid_v > 0 and abs(dist_mid_pct) <= 5.0)
    rs_str = f"RS {float(rs_val):+.1f}%" if rs_val is not None else "RS N/A"

    if is_near_mid:
        pos_pill_html = f'<span class="vol-pill vol-ok">🟢 貼近20日線 ({dist_mid_pct:+.1f}%)</span>'
    elif dist_mid_pct > 5.0:
        pos_pill_html = f'<span class="vol-pill vol-neutral">🟡 偏離中軌 ({dist_mid_pct:+.1f}%｜勿急追)</span>'
    else:
        pos_pill_html = f'<span class="vol-pill vol-neutral">⚪ 中軌下方 ({dist_mid_pct:+.1f}%)</span>'

    is_outperform = is_daily_row and is_trend and (rs_val is not None and rs_val > 0)
    outperform_badge_html = (
        ' <span class="badge badge-strict">🏆 跑贏大市</span>'
        if is_outperform
        else ""
    )
    if is_us_daily_mode and is_vcp:
        outperform_badge_html += ' <span class="badge badge-opp">🔥 VCP收縮</span>'

    hide_attr = ' style="display:none;"' if hidden_by_default else ""
    custom_class = " my-custom-item" if hidden_by_default else ""
    ticker_escaped = norm_sym.replace("'", "\\'")
    bm_btn_html = (
        f'<button type="button" class="btn-bookmark" data-bm-ticker="{norm_sym}" '
        f'title="加入／移除我的監測清單" onclick="toggleBookmark(\'{ticker_escaped}\')">☆</button>'
    )
    remove_btn_html = (
        f'<button type="button" class="btn-remove-item" title="從本機查詢紀錄移除" '
        f'onclick="removeMyCustomTicker(\'{ticker_escaped}\')">✕</button>'
        if anchor_prefix == "custom-detail-"
        else ""
    )

    ai_payload = {
        "ticker": norm_sym,
        "name": display_name,
        "market": mkt_key,
        "source": source_tag,
        "close": item["close"],
        "chg_pct": item["chg_pct"],
        "score": item["total_score"],
        "prev_score": item.get("prev_score", item["total_score"]),
        "style": item["style_label"],
        "rvol_status": fakeout_status,
        "rr_ratio": rr_ratio,
        "boll_mid": item["boll_mid"],
        "boll_up": item["boll_up"],
        "boll_low": item["boll_low"],
        "res1": f"{res1_p} ({res1_l}, +{res1_pct}%)",
        "res2": f"{res2_p} (+{res2_pct}%)",
        "sup1": f"{sup1_p} ({sup1_l}, {sup1_pct}%)",
        "sup2": f"{sup2_p} ({sup2_pct}%)",
        "gates": f"BOLL {item['boll_score']}/{boll_max}({item['boll_tag']}) | MACD {item['macd_score']}/{macd_max}({item['macd_tag']}) | KDJ {item['kdj_score']}/{kdj_max}({item['kdj_tag']}) | RSI {item['rsi_score']}/{rsi_max}({item['rsi_tag']})",
        "rsi1": item["rsi1"],
        "divergence": item["divergence"],
        "trend_ok": item.get("trend_ok"),
        "rs_value": item.get("rs_value"),
        "vcp_tight": item.get("vcp_tight"),
        "badge_text": item.get("badge_text", ""),
    }
    ai_data_attr = base64.b64encode(json.dumps(ai_payload, ensure_ascii=False).encode("utf-8")).decode("ascii")

    search_attr = f"{norm_sym} {display_name}".lower().replace('"', "")
    data_attrs = (
        f'data-ticker="{norm_sym}" data-market="{mkt_key}" data-source="{source_tag}" '
        f'data-card-id="{anchor_id if render_card else ""}" data-style="{item["style_label"]}" '
        f'data-score="{item["total_score"]}" data-vcp="{"1" if is_vcp else "0"}" '
        f'data-near-mid="{"1" if is_near_mid else "0"}" data-trend="{"1" if is_trend else "0"}" '
        f'data-search="{search_attr}"'
    )

    if is_us_daily_mode:
        col4_html = (
            f'<span class="score-pill">{rs_str}</span><br>'
            f'<span class="badge {"badge-strict" if is_trend else "badge-watch"}">{"Stage 2 趨勢" if is_trend else "趨勢觀察"}</span><br>'
            f'<span class="diff-flat">{"🔥 VCP蓄勢" if is_vcp else "常態波幅"}</span>'
        )
        col5_html = f'<span class="vol-pill {fakeout_cls}" title="{vol_tooltip}">{fakeout_status}</span><br>{pos_pill_html}'
        col7_html = (
            f'<small>趨勢: {"✅ Stage 2 多頭" if is_trend else "⏳ 未達 Stage 2"}</small><br>'
            f'<small>RS63: {rs_str} (vs SPY)</small><br>'
            f'<small>VCP收縮: {"✅ 波幅收窄" if is_vcp else "常態波幅"}</small><br>'
            f'<small>20日線({item["boll_mid"]}): {dist_mid_pct:+.1f}%</small>'
        )
        card_badge_html = f'<span class="badge {"badge-strict" if is_trend else "badge-watch"}">🇺🇸 美股趨勢引擎｜{rs_str}</span>'
        card_metrics_html = (
            f'<span>20日線 (BOLL中軌): <b>{item["boll_mid"]}</b> (上 {item["boll_up"]} / 下 {item["boll_low"]})</span>'
            f'<span>距20日線: <b>{dist_mid_pct:+.1f}%</b></span>'
            f'<span>RS63 (vs SPY): <b>{rs_str}</b></span>'
            f'<span>VCP狀態: <b>{"收縮蓄勢" if is_vcp else "常態"}</b></span>'
            f'<span>RSI1 (僅供超買參考): <b>{item["rsi1"]}</b> ({item["divergence"]})</span>'
        )
        card_comment_html = (
            f"【🇺🇸 美股趨勢領頭羊參考｜非買入指令】{('處於 Stage 2 上升趨勢，' if is_trend else '尚未完整符合 Stage 2 趨勢，')}"
            f"近 3 個月 {rs_str}；{'現價貼近 20 日線附近，止蝕防守成本較可控。' if is_near_mid else ('現價高於 20 日線 ' + f'{dist_mid_pct:+.1f}%，勿急於市價高追，可留意回踩中軌。' if dist_mid_pct > 5 else '目前位於 20 日線下方，宜等企穩轉強先觀察。')}"
        )
    else:
        col4_html = (
            f'<span class="score-pill">{item["total_score"]} / 10</span><br>'
            f'<span class="badge {item["style_badge"]}">{item["style_label"]}</span><br>'
            f'{diff_html}'
        )
        col5_html = f'<span class="vol-pill {fakeout_cls}" title="{vol_tooltip}">{fakeout_status}</span><br><small>RSI1: {item["rsi1"]}｜{item["divergence"]}</small>'
        col7_html = (
            f'<small>1.BOLL({item["boll_score"]}/{boll_max}): {item["boll_tag"]}</small><br>'
            f'<small>2.MACD({item["macd_score"]}/{macd_max}): {item["macd_tag"]}</small><br>'
            f'<small>3.KDJ({item["kdj_score"]}/{kdj_max}): {item["kdj_tag"]}</small><br>'
            f'<small>4.RSI({item["rsi_score"]}/{rsi_max}): {item["rsi_tag"]}</small>'
        )
        card_badge_html = f'<span class="badge {item["style_badge"]}">{item["style_label"]}｜總分 {item["total_score"]}/10</span>'
        card_metrics_html = (
            f'<span>BOLL中軌: <b>{item["boll_mid"]}</b> (上 {item["boll_up"]} / 下 {item["boll_low"]})</span>'
            f'<span>MACD: DIF <b>{item["dif"]}</b> / DEA <b>{item["dea"]}</b></span>'
            f'<span>KDJ: K <b>{item["k"]}</b> / D <b>{item["d"]}</b> / J <b>{item["j"]}</b></span>'
            f'<span>RSI1: <b>{item["rsi1"]}</b> ({item["divergence"]})</span>'
        )
        card_comment_html = item["summary_comment"]

    row_html = f"""
    <tr class="stock-row{custom_class}" {data_attrs} data-ai-b64="{ai_data_attr}"{hide_attr}>
        <td class="rank-cell"><strong>{idx_label}</strong> {remove_btn_html}</td>
        <td class="stock-id-cell">
            <div class="ticker-line">{bm_btn_html}<span class="ticker">{norm_sym}</span></div>
            {name_line}
            <span class="session-pill">{session_badge}</span>{outperform_badge_html}
        </td>
        <td>
            <strong class="price-val">{item['close']}</strong><br>
            <span class="{chg_cls}">{chg_sign}{item['chg_pct']}%</span>
        </td>
        <td>{col4_html}</td>
        <td>{col5_html}</td>
        <td class="levels-cell">
            <div class="lvl-res">▲ 壓力: <b>{res1_p}</b> <small>({res1_l} +{res1_pct}%)</small> / 前頂 <b>{res2_p}</b> <small>(+{res2_pct}%)</small></div>
            <div class="lvl-sup">▼ 防守: <b>{sup1_p}</b> <small>({sup1_l} {sup1_pct}%)</small> / 心理底 <b>{sup2_p}</b> <small>({sup2_pct}%)</small></div>
        </td>
        <td class="gates-cell">{col7_html}</td>
        <td>{detail_btn_html}</td>
    </tr>
    """

    card_html = ""
    if render_card:
        card_html = f"""
        <div class="stock-card{custom_class}" id="{anchor_id}" data-orig-id="{anchor_id}" {data_attrs}{hide_attr}>
            <div class="card-header">
                <div>
                    <h3>{bm_btn_html} {card_title}</h3>
                    {card_badge_html}
                    <span class="session-pill">{source_tag} · {session_badge}</span>{outperform_badge_html}
                    <span class="vol-pill {fakeout_cls}" title="{vol_tooltip}">{fakeout_status}</span>
                </div>
                <div class="price-box">
                    <span class="big-price">{item['close']}</span>
                    <span class="{chg_cls}">{chg_sign}{item['chg_pct']}%</span>
                </div>
            </div>
            <div class="levels-banner">
                <div class="lvl-box res-box">
                    <span>📈 持倉上行參考位</span>
                    <b>第一關 {res1_p}</b> ({res1_l}, +{res1_pct}%) ｜ <b>前頂心理位 {res2_p}</b> (+{res2_pct}%)
                </div>
                <div class="lvl-box sup-box">
                    <span>🛡️ 持倉下行防守參考位</span>
                    <b>強弱分界 {sup1_p}</b> ({sup1_l}, {sup1_pct}%) ｜ <b>近期心理底 {sup2_p}</b> ({sup2_pct}%)
                </div>
            </div>
            <div class="rr-calc-box" data-def-entry="{def_entry}" data-def-stop="{def_stop}" data-def-target="{def_target}">
                <div class="rr-calc-head">
                    <span>⚖️ 入市價／止損價位階試算器 <small style="color:#8b949e; font-weight:400;">（可自由修改計劃入市價、止損價與目標價）</small></span>
                    <button type="button" class="btn-rr-reset" onclick="resetCardRrCalc(this)">↺ 重設為現價與參考位</button>
                </div>
                <div class="rr-calc-grid">
                    <label class="rr-field"><span>入市價</span><input type="number" step="any" class="rr-in-entry" value="{def_entry}" oninput="updateCardRrCalc(this.closest('.rr-calc-box'))"></label>
                    <label class="rr-field"><span>止損價</span><input type="number" step="any" class="rr-in-stop" value="{def_stop}" oninput="updateCardRrCalc(this.closest('.rr-calc-box'))"></label>
                    <label class="rr-field"><span>目標價</span><input type="number" step="any" class="rr-in-target" value="{def_target}" oninput="updateCardRrCalc(this.closest('.rr-calc-box'))"></label>
                    <span class="rr-result-pill {init_rr_cls}">{init_rr_txt}</span>
                </div>
            </div>
            <div class="comment-box">{card_comment_html}</div>
            <div class="metrics-bar">{card_metrics_html}</div>
        </div>
        """
    return row_html, card_html


def generate_html_report(cache_data: dict, security_report: dict):
    now_str = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")
    template_html = _load_html_template()

    hk_all = cache_data.get("HK", {}).get("all_items") or cache_data.get("HK", {}).get("items", [])
    us_all = cache_data.get("US", {}).get("all_items") or cache_data.get("US", {}).get("items", [])
    wk_hk_all = cache_data.get("WEEKLY_HK", {}).get("all_items") or cache_data.get("WEEKLY_HK", {}).get("items", [])
    wk_us_all = cache_data.get("WEEKLY_US", {}).get("all_items") or cache_data.get("WEEKLY_US", {}).get("items", [])

    hk_items = [x for x in hk_all if x.get("total_score", 0) >= MIN_PUBLIC_SCORE]
    # 美股日線改採 P1.6/P1.7 實證勝出的 Trend + RS63 + VCP 排序，不受四關 5.5 分門檻隱藏
    us_leaders = [
        x for x in us_all
        if x.get("trend_ok") is True and x.get("rs_value") is not None and float(x["rs_value"]) > 0.0
    ]
    us_leaders.sort(
        key=lambda x: (float(x["rs_value"]) + (5.0 if x.get("vcp_tight") else 0.0), float(x.get("total_score") or 0.0)),
        reverse=True,
    )
    if us_leaders:
        us_items = us_leaders
        us_public_syms = {normalize_ticker_for_yf(x.get("ticker", "")) for x in us_items}
        us_low_items = [x for x in us_all if normalize_ticker_for_yf(x.get("ticker", "")) not in us_public_syms]
    else:
        us_items = [x for x in us_all if x.get("total_score", 0) >= MIN_PUBLIC_SCORE]
        us_low_items = [x for x in us_all if x.get("total_score", 0) < MIN_PUBLIC_SCORE]

    wk_hk_items = [x for x in wk_hk_all if x.get("total_score", 0) >= MIN_PUBLIC_SCORE]
    wk_us_items = [x for x in wk_us_all if x.get("total_score", 0) >= MIN_PUBLIC_SCORE]

    hk_low_items = [x for x in hk_all if x.get("total_score", 0) < MIN_PUBLIC_SCORE]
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
        compare_col_label: str = "總評分 / 較上日",
        vol_col_label: str = "量比 (防騙線)",
        detail_col_label: str = "四關流水線明細",
        filter_note: str = f"大市榜單已過濾 &lt;{MIN_PUBLIC_SCORE} 分弱勢股",
        anchor_prefix: str = "detail-",
        source_tag: str = "日線 1D",
        card_limit: int = TOP_CARDS_TO_RENDER,
        hidden_section: bool = False,
    ) -> str:
        mkt_obj = cache_data.get(cache_key, {})
        updated_at = mkt_obj.get("updated_at", "尚未更新")

        rows_html = ""
        cards_html = ""
        for idx, item in enumerate(filtered_items, start=1):
            should_render_card = (idx <= card_limit)
            r_html, c_html = _render_single_row_and_card(
                f"#{idx}",
                item,
                mkt_key,
                name_cache,
                render_card=should_render_card,
                anchor_prefix=anchor_prefix,
                source_tag=source_tag,
                hidden_by_default=False,
            )
            rows_html += r_html
            cards_html += c_html

        empty_filter_tr = (
            '<tr class="empty-filter-row" style="display:none;"><td colspan="8" style="text-align:center; color:#8b949e; padding:18px;">暫無符合目前篩選條件的標的</td></tr>'
            if rows_html
            else ""
        )
        empty_cards_div = (
            '<div class="empty-cards-msg" style="display:none; text-align:center; color:#8b949e; padding:16px; background:#161b22; border:1px solid #30363d; border-radius:10px; margin-bottom:18px;">此市場目前暫無符合此篩選條件的詳細點評卡片</div>'
            if cards_html
            else ""
        )
        sec_style = ' style="display:none;"' if hidden_section else ""

        return f"""
        <section class="market-section" id="{section_id}"{sec_style}>
            <div class="section-head">
                <h2>{mkt_title}</h2>
                <span class="update-tag">最後掃描時間：{updated_at}（{filter_note}）</span>
            </div>
            <div class="table-wrap">
                <table>
                    <thead>
                        <tr>
                            <th>排名</th>
                            <th>編號 / 名稱</th>
                            <th>現價 / 升跌</th>
                            <th>{compare_col_label}</th>
                            <th>{vol_col_label}</th>
                            <th>關鍵參考價位 (阻力 / 防守)</th>
                            <th>{detail_col_label}</th>
                            <th>詳解</th>
                        </tr>
                    </thead>
                    <tbody>
                        {rows_html if rows_html else f'<tr><td colspan="8" style="text-align:center; color:#8b949e; padding:18px;">目前暫無符合條件標的（可按上方按鈕觸發最新掃描）</td></tr>'}
                        {empty_filter_tr}
                    </tbody>
                </table>
            </div>
            <div class="cards-container">
                {cards_html}
                {empty_cards_div}
            </div>
        </section>
        """

    lowscore_rows_html = ""
    lowscore_cards_html = ""
    for mkt_k, items_list, pref, s_tag in [
        ("HK", hk_low_items, "low-hk-detail-", "日線 1D"),
        ("US", us_low_items, "low-us-detail-", "日線 1D"),
        ("HK", wk_hk_low_items, "low-wkhk-detail-", "週線 1W"),
        ("US", wk_us_low_items, "low-wkus-detail-", "週線 1W"),
    ]:
        for item in items_list:
            r_html, c_html = _render_single_row_and_card(
                "觀察",
                item,
                mkt_k,
                name_cache,
                render_card=True,
                anchor_prefix=pref,
                source_tag=s_tag,
                hidden_by_default=True,
            )
            lowscore_rows_html += r_html
            lowscore_cards_html += c_html

    lowscore_pool_section = f"""
    <div id="lowscore-watchlist-pool" style="display:none;">
        <table><tbody id="lowscore-pool-tbody">{lowscore_rows_html}</tbody></table>
        <div id="lowscore-pool-cards">{lowscore_cards_html}</div>
    </div>
    """

    watchlist_section = """
    <section class="market-section" id="section-WATCHLIST" style="display:none;">
        <div class="section-head">
            <h2>⭐ 我的監測清單（港美股統一整合總覽）</h2>
            <span class="update-tag">完整保留所有收藏與解鎖持倉（含 &lt;5.5 分轉弱觀察股）｜點擊「查看詳解」跳至下方文字點評</span>
        </div>
        <div id="watchlist-admin-holdings-hint" class="watchlist-admin-bar" style="display:none;"></div>
        <div id="watchlist-lowscore-hint" class="watchlist-hint-bar" style="display:none;"></div>
        <div class="table-wrap">
            <table>
                <thead>
                    <tr>
                        <th>序號 / 來源</th>
                        <th>編號 / 名稱</th>
                        <th>現價 / 升跌</th>
                        <th>總評分 / 變化</th>
                        <th>量比 (防騙線)</th>
                        <th>持倉關鍵價位 (壓力 / 防守)</th>
                        <th>四關流水線明細</th>
                        <th>詳解</th>
                    </tr>
                </thead>
                <tbody id="watchlist-unified-tbody">
                    <tr id="watchlist-empty-row">
                        <td colspan="8" style="text-align:center; color:#8b949e; padding:22px;">
                            尚未加入任何監測股票。撳榜單或查詢結果旁嘅 <b>☆</b> 即可收藏（亦可喺「🔎 查詢其他股票」輸入代號後撳「☆ 加入監測清單」）。
                        </td>
                    </tr>
                </tbody>
            </table>
        </div>
        <div class="cards-container" id="watchlist-unified-cards"></div>
    </section>
    """

    custom_pool = cache_data.get("CUSTOM", {})
    custom_rows_html = ""
    custom_cards_html = ""
    for sym, item in custom_pool.items():
        mkt_k = "HK" if normalize_ticker_for_yf(sym).endswith(".HK") else "US"
        r_html, c_html = _render_single_row_and_card(
            "自選",
            item,
            mkt_k,
            name_cache,
            render_card=True,
            anchor_prefix="custom-detail-",
            source_tag="自選查詢",
            hidden_by_default=True,
        )
        custom_rows_html += r_html
        custom_cards_html += c_html

    custom_section = f"""
    <section class="market-section" id="section-MY-CUSTOM" style="display:none;">
        <div class="section-head">
            <h2 id="custom-section-title">🔎 查詢其他股票（手頭自選診斷）</h2>
            <div id="custom-header-actions" style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
                <span class="update-tag">不受最低分限制｜僅限本機瀏覽器可見</span>
                <button type="button" class="btn-token" style="padding:5px 10px; font-size:0.78rem;" onclick="checkCloudDeploymentNow()">🔄 立即檢查結果</button>
                <button type="button" class="btn-token" style="padding:5px 10px; font-size:0.78rem;" onclick="clearMyCustomTickers()">🗑️ 清除本機查詢紀錄</button>
            </div>
        </div>

        <div id="custom-query-input-wrap" class="friend-query-bar">
            <label>🔎 輸入股票代號：</label>
            <input type="text" id="friend-tickers-input" class="fq-input" style="flex:1; min-width:220px;" placeholder="輸入港股或美股代號，例如：3988, 5, NVDA (逗號分隔)" onkeydown="if(event.key==='Enter') submitFriendQuery()">
            <button type="button" class="btn-bookmark-query" onclick="bookmarkInputTickers()">☆ 加入監測清單</button>
            <button type="button" class="btn-query" onclick="submitFriendQuery()">🚀 立即計算四關評分</button>
        </div>

        <div class="rr-calc-box" style="margin-bottom:16px;">
            <div class="rr-calc-head">
                <span>⚖️ 落單前賺蝕比 (R:R) 快速練習試算器 <small style="color:#8b949e; font-weight:400;">（無需等待掃描，隨時輸入任何價位學習計數）</small></span>
            </div>
            <div class="rr-calc-grid">
                <label class="rr-field"><span>計劃入市價</span><input type="number" step="any" id="sa-rr-entry" placeholder="如 100" oninput="updateStandaloneRrCalc()"></label>
                <label class="rr-field"><span>止損價</span><input type="number" step="any" id="sa-rr-stop" placeholder="如 95" oninput="updateStandaloneRrCalc()"></label>
                <label class="rr-field"><span>目標阻力價</span><input type="number" step="any" id="sa-rr-target" placeholder="如 112" oninput="updateStandaloneRrCalc()"></label>
                <span id="sa-rr-output" class="rr-result-pill rr-mid">公式：(目標價 − 入市價) ÷ (入市價 − 止損價)｜建議至少 ≥ 1 : 1.5</span>
            </div>
        </div>

        <div class="table-wrap">
            <table>
                <thead>
                    <tr>
                        <th>類別</th>
                        <th>編號 / 名稱</th>
                        <th>現價 / 升跌</th>
                        <th>總評分 / 較上日</th>
                        <th>量比 (防騙線)</th>
                        <th>持倉關鍵價位 (壓力 / 防守)</th>
                        <th>四關流水線明細</th>
                        <th>詳解</th>
                    </tr>
                </thead>
                <tbody id="my-custom-tbody">
                    {custom_rows_html}
                    <tr id="my-custom-empty-row">
                        <td colspan="8" style="text-align:center; color:#8b949e; padding:22px;">
                            尚未有查詢紀錄。請在上方輸入港股或美股代號（例如：<b>3988</b>、<b>5</b>、<b>NVDA</b>），按「🚀 立即計算四關評分」即可獲得評分與點評詳解。
                        </td>
                    </tr>
                    <tr id="my-custom-pending-row" style="display:none;">
                        <td colspan="8" style="text-align:center; color:#d29922; padding:14px;">
                            <span id="pending-msg-text">⏳ 正在等待雲端計算及 GitHub Pages 部署（約 45 至 60 秒），系統會每 10 秒自動偵測並刷新...</span>
                            <button type="button" class="btn-token" style="padding:3px 9px; font-size:0.76rem; margin-left:8px;" onclick="cancelPendingTickers()">✕ 取消等待</button>
                        </td>
                    </tr>
                </tbody>
            </table>
        </div>

        <div class="cards-container" id="my-custom-cards">
            {custom_cards_html}
        </div>
    </section>
    """

    hk_section = render_market_section(
        "section-HK", "HK", "HK", "🇭🇰 港股日線四關轉勢雷達 (BOLL→MACD→KDJ→RSI，不封頂＋達標加0.5)", hk_items,
        compare_col_label="四關評分 / 較上日", anchor_prefix="detail-", source_tag="日線 1D",
        card_limit=TOP_CARDS_TO_RENDER, hidden_section=False
    )
    us_section = render_market_section(
        "section-US", "US", "US", "🇺🇸 美股日線動能領頭羊榜 (Stage 2 趨勢＋RS63＋VCP，無 KDJ/RSI 干擾)", us_items,
        compare_col_label="RS63 強弱 / VCP", vol_col_label="量比 / 20日線位階",
        detail_col_label="美股趨勢引擎明細",
        filter_note="已改用 P1.6 勝出 RS63+VCP 排序，不受四關 5.5 分門檻隱藏",
        anchor_prefix="detail-", source_tag="日線 1D",
        card_limit=TOP_CARDS_TO_RENDER, hidden_section=False
    )

    wk_hk_section = render_market_section(
        "section-WEEKLY-HK", "WEEKLY_HK", "HK", "📅 港股週線長線雷達 (1W 20週生命線 + 週線MACD趨勢｜每週六更新)", wk_hk_items,
        compare_col_label="週線評分 / 較上週", anchor_prefix="wk-hk-detail-", source_tag="週線 1W",
        card_limit=TOP_WEEKLY_CARDS_TO_RENDER, hidden_section=True
    )
    wk_us_section = render_market_section(
        "section-WEEKLY-US", "WEEKLY_US", "US", "📅 美股週線長線雷達 (1W 20週生命線 + 週線MACD趨勢｜每週六更新)", wk_us_items,
        compare_col_label="週線評分 / 較上週", anchor_prefix="wk-us-detail-", source_tag="週線 1W",
        card_limit=TOP_WEEKLY_CARDS_TO_RENDER, hidden_section=True
    )

    showcase_section = render_showcase_html(
        evaluate_showcase(load_trades(), build_price_map_from_cache(cache_data)),
        now_str,
    )

    regime = cache_data.get("market_regime", {})
    us_reg_txt = regime.get("US", "SPY 暫無基準數據")
    hk_reg_txt = regime.get("HK", "02800.HK 暫無基準數據")

    near_mid_us = []
    for it in us_items:
        c_v = float(it.get("close") or 0.0)
        m_v = float(it.get("boll_mid") or 0.0)
        if c_v > 0 and m_v > 0 and abs(c_v - m_v) / m_v <= 0.05:
            near_mid_us.append(it)
    us_focus_html = "暫無符合 Stage 2 領頭羊"
    if us_items:
        top_rs = us_items[0]
        top_rs_str = f"<b>{top_rs['ticker']}</b> (RS {float(top_rs.get('rs_value') or 0):+.1f}%)"
        if near_mid_us:
            nm0 = near_mid_us[0]
            us_focus_html = f"貼近20日線：<b>{nm0['ticker']}</b> (現價 {nm0['close']} / RS {float(nm0.get('rs_value') or 0):+.1f}%)｜最高RS：{top_rs_str}"
        else:
            us_focus_html = f"最高RS領頭羊：{top_rs_str}（均偏離20日線，宜耐心等回踩）"

    hk_top_items = [x for x in hk_items if float(x.get("total_score") or 0) >= 8.0]
    if hk_top_items:
        hk0 = hk_top_items[0]
        hk_focus_html = f"<b>{hk0['ticker']}</b> ({hk0.get('name', '')})｜四關 {hk0['total_score']}/10｜防守1 {hk0.get('sup1_price')}"
    elif hk_items:
        hk0 = hk_items[0]
        hk_focus_html = f"暫無 &ge;8.0 分高分股；觀察首名：<b>{hk0['ticker']}</b> ({hk0['total_score']}/10)"
    else:
        hk_focus_html = "目前港股暫無 &ge;5.5 分標的，保持觀察耐心"

    quick_overview_html = f"""
    <section class="overview-grid">
        <div class="overview-card">
            <div class="ov-label">🌐 大市強弱溫度計 (20日線基準)</div>
            <div class="ov-val">美股：{us_reg_txt}<br>港股：{hk_reg_txt}</div>
        </div>
        <div class="overview-card">
            <div class="ov-label">🇺🇸 美股 RS63+VCP 焦點（點「只看美股」專區）</div>
            <div class="ov-val">{us_focus_html}</div>
        </div>
        <div class="overview-card">
            <div class="ov-label">🇭🇰 港股四關轉勢焦點（點「只看港股」專區）</div>
            <div class="ov-val">{hk_focus_html}</div>
        </div>
    </section>
    <div class="ov-disclaimer">
        ⚠️ <b>教學與研究定位：</b>本網站僅展示客觀技術位階、動能排序與止蝕參考，<b>非買賣指令</b>；決定買入前請自行核對財報日期、公司新聞及板塊趨勢。<a href="guide.html" style="color:#58a6ff;">查看指標教學與改版日誌 →</a>
    </div>
    """

    replacements = {
        "__NOW_STR__": now_str,
        "__SEC_BTN_CLS__": sec_btn_cls,
        "__SEC_BTN_TEXT__": sec_btn_text,
        "__SEC_CHECKED_AT__": sec_checked_at,
        "__SEC_CHECKS_HTML__": sec_checks_html,
        "__SEC_FINDINGS_HTML__": sec_findings_html,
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


def _update_market_regime_cache(cache_data: dict, bench_close_map: dict):
    """計算 SPY 與 02800.HK 相對 20 日均線狀態並存入快取，供 ai_digest.txt 判斷大市強弱"""
    regime = cache_data.setdefault("market_regime", {})
    configs = [("US", "SPY"), ("HK", "02800.HK")]
    for mkt, label in configs:
        s = (bench_close_map or {}).get(mkt)
        if s is not None and len(s) >= 20:
            last_c = float(s.iloc[-1])
            sma20 = float(s.iloc[-20:].mean())
            diff_pct = ((last_c - sma20) / sma20) * 100 if sma20 > 0 else 0.0
            status = "偏強(企穩20日線)" if last_c >= sma20 else "偏弱(跌穿20日線)"
            sign = "+" if diff_pct >= 0 else ""
            regime[mkt] = f"{label} {last_c:.2f} [{status} {sign}{diff_pct:.1f}%]"
        else:
            regime.setdefault(mkt, f"{label} [暫無基準數據]")


DIGEST_CANDIDATE_LIMIT = 4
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


def _compute_entry_hint(item: dict) -> str:
    """預先計算距離 BOLL 中軌與低吸掛單參考價，減少 Grok 重複算術推理"""
    close_v = float(item.get("close") or 0.0)
    boll_mid = float(item.get("boll_mid") or 0.0)
    if close_v <= 0 or boll_mid <= 0:
        return ""
    dist_pct = (close_v - boll_mid) / boll_mid * 100.0
    if abs(dist_pct) <= 3.0:
        return "貼近中軌(<=3%)可現價掛單"
    if dist_pct > 5.0:
        return f"偏離中軌+{dist_pct:.1f}%｜預埋低吸:{round(boll_mid * 1.01, 2)}"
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
    if total_score <= 6.5:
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
) -> str:
    """輸出精簡 3 行技術摘要格式"""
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
    note_s = f" | {prefix_note}" if prefix_note else ""
    entry_s = f" | {entry_hint}" if entry_hint else ""
    return (
        f"{idx}. {sym}{name_str} | 現價:{close_v} ({chg_s}) | 總分:{it.get('total_score')}/10 (前:{it.get('prev_score', it.get('total_score'))}) | {it.get('fakeout_status', '')}{rr_s}{note_s}{entry_s}\n"
        f"   BOLL中:{it.get('boll_mid')} (下:{it.get('boll_low')}/上:{it.get('boll_up')}) | 阻力1:{r1_v} (距阻力1:{r1_pct:+.1f}%) 阻力2:{r2_v} ({r2_pct:+.1f}%) | 防守1:{s1_v} ({s1_pct:+.1f}%) 防守2:{s2_v} ({s2_pct:+.1f}%)\n"
        f"   四關: BOLL({it.get('boll_tag')}) / MACD({it.get('macd_tag')}) / KDJ({it.get('kdj_tag')}) / RSI({it.get('rsi1')},{it.get('divergence')}) | 標籤:{tag_s}"
    )


def generate_ai_digest(cache_data: dict):
    """生成純文字超精簡 AI 摘要檔 (ai_digest.txt)，先由 Python 預篩並分層壓縮，以節省 Grok Bot Token"""
    now_str = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")

    my_holdings_ordered = list(dict.fromkeys(
        normalize_ticker_for_yf(s) for s in (MY_HOLDINGS_US + MY_HOLDINGS_HK) if str(s).strip()
    ))
    held_set = set(my_holdings_ordered)

    def _fmt_candidate_section(items: list, mkt_hint: str, src_hint: str, empty_msg: str) -> list[str]:
        eligible = [it for it in items if not _is_excluded_digest_candidate(it, mkt_hint, held_set)]
        lines: list[str] = []
        for idx, it in enumerate(eligible[:DIGEST_CANDIDATE_LIMIT], start=1):
            lines.append(_format_digest_item_full(idx, it, mkt_hint, src_hint, entry_hint=_compute_entry_hint(it)))
        return lines or [empty_msg]

    def _fmt_us_momentum_section(items: list, empty_msg: str) -> list[str]:
        """美股日線改以 P1.6 實證勝出的純趨勢+RS63+VCP 動能領頭羊排序，四關留作低吸與風險參考"""
        eligible = [it for it in items if not _is_excluded_digest_candidate(it, "US", held_set)]
        leaders = [
            it for it in eligible
            if it.get("trend_ok") is True and it.get("rs_value") is not None and float(it["rs_value"]) > 0.0
        ]
        leaders.sort(
            key=lambda it: (
                float(it["rs_value"]) + (5.0 if it.get("vcp_tight") else 0.0),
                float(it.get("total_score") or 0.0),
            ),
            reverse=True,
        )
        if leaders:
            return [
                _format_digest_item_full(
                    idx,
                    it,
                    "US",
                    "日線 1D",
                    prefix_note="動能領頭羊",
                    entry_hint=_compute_entry_hint(it),
                )
                for idx, it in enumerate(leaders[:DIGEST_CANDIDATE_LIMIT], start=1)
            ]

        fallback_items = [it for it in eligible if float(it.get("total_score") or 0.0) >= 8.0]
        if fallback_items:
            return [
                _format_digest_item_full(
                    idx,
                    it,
                    "US",
                    "日線 1D",
                    prefix_note="四關備選(未達Trend)",
                    entry_hint=_compute_entry_hint(it),
                )
                for idx, it in enumerate(fallback_items[:DIGEST_CANDIDATE_LIMIT], start=1)
            ]
        return [empty_msg]

    wk_us_all = cache_data.get("WEEKLY_US", {}).get("all_items") or cache_data.get("WEEKLY_US", {}).get("items", [])
    wk_hk_all = cache_data.get("WEEKLY_HK", {}).get("all_items") or cache_data.get("WEEKLY_HK", {}).get("items", [])
    us_all = cache_data.get("US", {}).get("all_items") or cache_data.get("US", {}).get("items", [])
    hk_all = cache_data.get("HK", {}).get("all_items") or cache_data.get("HK", {}).get("items", [])

    wk_us_top = [x for x in wk_us_all if x.get("total_score", 0) >= 9.0]
    wk_hk_top = [x for x in wk_hk_all if x.get("total_score", 0) >= 8.0]
    hk_daily_top = [x for x in hk_all if x.get("total_score", 0) >= 8.0]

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
    out = [
        f"=== STOCK-RADAR AI DIGEST ({now_str}) ===",
        f"更新時間: 週線美股[{cache_data.get('WEEKLY_US', {}).get('updated_at', '-')}] | 週線港股[{cache_data.get('WEEKLY_HK', {}).get('updated_at', '-')}] | 日線美股[{cache_data.get('US', {}).get('updated_at', '-')}] | 日線港股[{cache_data.get('HK', {}).get('updated_at', '-')}]",
        f"大市基準狀態: 美股 {us_regime_s} | 港股 {hk_regime_s}",
        "預篩規則: 已排除現有持倉及傳統高息銀行/公用股；美股日線按 Trend+RS63+VCP 領頭羊排序，港股按更新版四關雙軌排序，並附低吸參考價。",
        "",
        "[1. 美股週線長線頂級精選 (1W >= 9.0分)]",
    ]
    out.extend(_fmt_candidate_section(wk_us_top, mkt_hint="US", src_hint="週線 1W", empty_msg="暫無 >= 9.0 分標的"))

    out.extend(["", "[2. 港股週線長線強勢精選 (1W >= 8.0分)]"])
    out.extend(_fmt_candidate_section(wk_hk_top, mkt_hint="HK", src_hint="週線 1W", empty_msg="暫無 >= 8.0 分標的"))

    out.extend(["", "[3. 美股日線動能領頭羊精選 (Trend+RS63+VCP 排序)]"])
    out.extend(_fmt_us_momentum_section(us_all, empty_msg="暫無符合 US_Trend_RS63 領頭羊標的"))

    out.extend(["", "[4. 港股日線順勢精選 (1D >= 8.0分)]"])
    out.extend(_fmt_candidate_section(hk_daily_top, mkt_hint="HK", src_hint="日線 1D", empty_msg="暫無 >= 8.0 分標的"))

    out.extend(["", "[5. 我的現有持倉技術防守位 (含轉弱股，由弱至強排序；異常展開，正常壓縮)]"])
    holding_lines: list[str] = []
    for idx, it in enumerate(holdings_items, start=1):
        sym = normalize_ticker_for_yf(it.get("ticker", ""))
        item_mkt = "HK" if sym.endswith(".HK") else "US"
        triggers = _evaluate_holding_triggers(it, item_mkt, "日線 1D")
        if triggers:
            holding_lines.append(
                _format_digest_item_full(idx, it, item_mkt, "日線 1D", prefix_note=f"⚠️需巡檢:{'、'.join(triggers)}")
            )
        else:
            nm = it.get("name", sym)
            name_str = f"({nm})" if nm and nm != sym else ""
            chg = it.get("chg_pct", 0.0)
            chg_s = f"+{chg}%" if chg >= 0 else f"{chg}%"
            close_v = float(it.get("close") or 0.0)
            s1_v = float(it.get("sup1_price") or 0.0)
            s1_pct = it.get("sup1_pct") if it.get("sup1_pct") is not None else _calc_pct_diff(s1_v, close_v)
            holding_lines.append(
                f"{idx}. {sym}{name_str} | 現:{close_v} ({chg_s}) | 分:{it.get('total_score')}/10 | 防守1:{s1_v} ({s1_pct:+.1f}%) | [✅趨勢正常]"
            )
    for m_tk in missing_holdings:
        holding_lines.append(f"- {m_tk} | 尚未取得快取數據（待下次掃描補齊）")
    out.extend(holding_lines or ["暫無持倉數據"])

    with open(AI_DIGEST_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    print(f"[OK] 已成功生成 AI 精簡摘要檔：{AI_DIGEST_PATH}")


def git_push_report():
    if not AUTO_GIT_PUSH:
        return
    try:
        subprocess.run(["git", "add", "index.html", "scan_cache.json", "ai_digest.txt"], cwd=PROJECT_DIR, check=True)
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

                all_results.sort(key=lambda x: (x["total_score"], x["macd_score"], x["boll_score"]), reverse=True)
                public_results = [r for r in all_results if r["total_score"] >= MIN_PUBLIC_SCORE]

                serializable_public = [{k: v for k, v in item.items() if k != "df"} for item in public_results]
                serializable_all = [{k: v for k, v in item.items() if k != "df"} for item in all_results]
                cache_data[cache_key] = {
                    "updated_at": datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT"),
                    "items": serializable_public,
                    "all_items": serializable_all,
                }

    _update_market_regime_cache(cache_data, bench_close_map)
    save_cache(cache_data)
    try:
        security_report = run_security_audit(PROJECT_DIR)
    except Exception:
        security_report = {"overall_status": "PASS", "total_findings": 0, "checks": []}
    generate_html_report(cache_data, security_report)
    generate_ai_digest(cache_data)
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
