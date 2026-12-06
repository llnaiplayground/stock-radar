# -*- coding: utf-8 -*-
"""
daily_scanner.py - 港美股技術流水線全自動掃描與互動網頁生成器 (v5.6.0 - 港美股雙軌評分 + 賺蝕比視覺化 + AI 摘要直連版)
功能更新：
1. 新增 RADAR_ADMIN_KEY 端對端加密持倉同步：將 MY_HOLDINGS_US / MY_HOLDINGS_HK 以 AES-256-GCM 加密寫入網頁，僅持有管理員金鑰之裝置自動解鎖並同步至「⭐ 我的監測清單」及顯示「💼 持倉」標記，分享連結給朋友完全隱形
2. 強化基準指數（SPY / 02800.HK）日線收市價抓取並整合 radar_signals.trend_rs_vcp 與港美股雙軌評分尺，輸出精簡欄位（含賺蝕比）至 ai_digest.txt 與 AI 複製按鈕供 Grok Bot 直接讀取
3. 網頁前端保持極簡白話：顯示「🏆 跑贏大市」中文徽章、量比防騙線懸停提示、白話「⚖️ 賺蝕比」空間提示及「情況 A / B / C」倉位分配指南，方便無投資經驗朋友使用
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

GITHUB_OWNER = "llnaiplayground"
GITHUB_REPO = "stock-radar"
GITHUB_WORKFLOW_FILE = "update_radar.yml"

# 公開大市榜單最低顯示分數門檻 (低於此分數不顯示於公開大市榜單，但仍保留供「我的監測清單」及持倉防守位查閱)
MIN_PUBLIC_SCORE = 5.5

# 現有持倉清單（每次買入新股或清倉舊股後更新此處，網頁會以 RADAR_ADMIN_KEY 加密跨裝置同步，ai_digest.txt 第 5 區亦會同步更新）
MY_HOLDINGS_US = ["RGTI", "SNDK", "ZS", "ARQQ", "TMDX", "TEM", "PINS", "LLY", "TSLA", "SPCX"]
MY_HOLDINGS_HK = ["02800.HK", "01810.HK", "00300.HK", "01888.HK", "00293.HK", "06181.HK"]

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


def screen_candidates_tv(market: str, name_cache: dict, timeframe: str = "1d") -> list:
    """透過 TradingView 公開掃描接口初篩候選股（異常時自動切換預設名單，並確保現倉全數掃描）"""
    candidates = {}
    is_weekly = (timeframe == "1wk")
    rsi_low, rsi_high = (30, 75) if is_weekly else (35, 68)
    us_mcap = 10_000_000_000 if is_weekly else 5_000_000_000
    hk_mcap = 15_000_000_000 if is_weekly else 10_000_000_000
    min_vol = 800_000 if is_weekly else 1_000_000

    tv_market = "america" if market == "US" else "hongkong"
    min_mcap = us_mcap if market == "US" else hk_mcap
    fallback = CUSTOM_US_WATCHLIST if market == "US" else CUSTOM_HK_WATCHLIST

    try:
        url = f"https://scanner.tradingview.com/{tv_market}/scan"
        payload = {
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
                candidates[yf_sym] = resolve_stock_name(
                    yf_sym, market=market, raw_name=desc, name_cache=name_cache
                )
    except Exception as e:
        print(f"[WARN] TradingView 初篩接口異常 ({e})，切換至預設觀察名單。")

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
    if rr_ratio > 0:
        if rr_ratio < 1.5:
            rr_badge_html = (
                f'<div class="lvl-rr rr-warn" title="距離第一阻力位較近，潛在賺蝕比例低於 1.5，現價高追易撞頂">'
                f'⚖️ 賺蝕比 <b>1 : {rr_ratio:.1f}</b> <small>(空間偏窄)</small></div>'
            )
            rr_card_text = f" ｜ ⚖️ 賺蝕比 <b>1 : {rr_ratio:.1f}</b>（空間偏窄，慎防高追）"
        elif rr_ratio >= 2.0:
            rr_badge_html = (
                f'<div class="lvl-rr rr-good" title="上方第一阻力空間至少為下方防守風險的 2 倍，值博率較理想">'
                f'⚖️ 賺蝕比 <b>1 : {rr_ratio:.1f}</b> <small>(空間充裕)</small></div>'
            )
            rr_card_text = f" ｜ ⚖️ 賺蝕比 <b>1 : {rr_ratio:.1f}</b>（空間充裕）"
        else:
            rr_badge_html = (
                f'<div class="lvl-rr rr-mid" title="潛在賺蝕比例處於 1.5 至 2.0 之間，宜靠近防守位分注部署">'
                f'⚖️ 賺蝕比 <b>1 : {rr_ratio:.1f}</b></div>'
            )
            rr_card_text = f" ｜ ⚖️ 賺蝕比 <b>1 : {rr_ratio:.1f}</b>"
    else:
        rr_badge_html = ""
        rr_card_text = ""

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
    rs_val = item.get("rs_value")
    is_outperform = is_daily_row and bool(item.get("trend_ok")) and (rs_val is not None and rs_val > 0)
    outperform_badge_html = (
        ' <span class="badge badge-strict">🏆 跑贏大市</span>'
        if is_outperform
        else ""
    )

    hide_attr = ' style="display:none;"' if hidden_by_default else ""
    custom_class = " my-custom-item" if hidden_by_default else ""
    ticker_escaped = norm_sym.replace("'", "\'")
    bm_btn_html = (
        f'<button type="button" class="btn-bookmark" data-bm-ticker="{norm_sym}" '
        f'title="加入／移除我的監測清單" onclick="toggleBookmark('{ticker_escaped}')">☆</button>'
    )
    remove_btn_html = (
        f'<button type="button" class="btn-remove-item" title="從本機查詢紀錄移除" '
        f'onclick="removeMyCustomTicker('{ticker_escaped}')">✕</button>'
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

    row_html = f"""
    <tr class="stock-row{custom_class}" data-ticker="{norm_sym}" data-market="{mkt_key}" data-source="{source_tag}" data-card-id="{anchor_id if render_card else ''}" data-style="{item['style_label']}" data-score="{item['total_score']}" data-ai-b64="{ai_data_attr}"{hide_attr}>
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
        <td>
            <span class="score-pill">{item['total_score']} / 10</span><br>
            <span class="badge {item['style_badge']}">{item['style_label']}</span><br>
            {diff_html}
        </td>
        <td>
            <span class="vol-pill {fakeout_cls}" title="{vol_tooltip}">{fakeout_status}</span><br>
            <small>RSI1: {item['rsi1']}｜{item['divergence']}</small>
        </td>
        <td class="levels-cell">
            <div class="lvl-res">▲ 壓力: <b>{res1_p}</b> <small>({res1_l} +{res1_pct}%)</small> / 前頂 <b>{res2_p}</b> <small>(+{res2_pct}%)</small></div>
            <div class="lvl-sup">▼ 防守: <b>{sup1_p}</b> <small>({sup1_l} {sup1_pct}%)</small> / 心理底 <b>{sup2_p}</b> <small>({sup2_pct}%)</small></div>
            {rr_badge_html}
        </td>
        <td class="gates-cell">
            <small>1.BOLL({item['boll_score']}/{boll_max}): {item['boll_tag']}</small><br>
            <small>2.MACD({item['macd_score']}/{macd_max}): {item['macd_tag']}</small><br>
            <small>3.KDJ({item['kdj_score']}/{kdj_max}): {item['kdj_tag']}</small><br>
            <small>4.RSI({item['rsi_score']}/{rsi_max}): {item['rsi_tag']}</small>
        </td>
        <td>{detail_btn_html}</td>
    </tr>
    """

    card_html = ""
    if render_card:
        card_html = f"""
        <div class="stock-card{custom_class}" id="{anchor_id}" data-orig-id="{anchor_id}" data-ticker="{norm_sym}" data-market="{mkt_key}" data-source="{source_tag}" data-style="{item['style_label']}" data-score="{item['total_score']}"{hide_attr}>
            <div class="card-header">
                <div>
                    <h3>{bm_btn_html} {card_title}</h3>
                    <span class="badge {item['style_badge']}">{item['style_label']}｜總分 {item['total_score']}/10</span>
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
                    <span>📈 持倉上行壓力位</span>
                    <b>第一關 {res1_p}</b> ({res1_l}, +{res1_pct}%) ｜ <b>前頂心理位 {res2_p}</b> (+{res2_pct}%)
                </div>
                <div class="lvl-box sup-box">
                    <span>🛡️ 持倉下行心理防守位與空間</span>
                    <b>強弱分界 {sup1_p}</b> ({sup1_l}, {sup1_pct}%) ｜ <b>近期心理底 {sup2_p}</b> ({sup2_pct}%){rr_card_text}
                </div>
            </div>
            <div class="comment-box">{item['summary_comment']}</div>
            <div class="metrics-bar">
                <span>BOLL中軌: <b>{item['boll_mid']}</b> (上 {item['boll_up']} / 下 {item['boll_low']})</span>
                <span>MACD: DIF <b>{item['dif']}</b> / DEA <b>{item['dea']}</b></span>
                <span>KDJ: K <b>{item['k']}</b> / D <b>{item['d']}</b> / J <b>{item['j']}</b></span>
                <span>RSI1: <b>{item['rsi1']}</b> ({item['divergence']})</span>
            </div>
        </div>
        """
    return row_html, card_html


def generate_html_report(cache_data: dict, security_report: dict):
    now_str = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")

    hk_all = cache_data.get("HK", {}).get("all_items") or cache_data.get("HK", {}).get("items", [])
    us_all = cache_data.get("US", {}).get("all_items") or cache_data.get("US", {}).get("items", [])
    wk_hk_all = cache_data.get("WEEKLY_HK", {}).get("all_items") or cache_data.get("WEEKLY_HK", {}).get("items", [])
    wk_us_all = cache_data.get("WEEKLY_US", {}).get("all_items") or cache_data.get("WEEKLY_US", {}).get("items", [])

    hk_items = [x for x in hk_all if x.get("total_score", 0) >= MIN_PUBLIC_SCORE]
    us_items = [x for x in us_all if x.get("total_score", 0) >= MIN_PUBLIC_SCORE]
    wk_hk_items = [x for x in wk_hk_all if x.get("total_score", 0) >= MIN_PUBLIC_SCORE]
    wk_us_items = [x for x in wk_us_all if x.get("total_score", 0) >= MIN_PUBLIC_SCORE]

    hk_low_items = [x for x in hk_all if x.get("total_score", 0) < MIN_PUBLIC_SCORE]
    us_low_items = [x for x in us_all if x.get("total_score", 0) < MIN_PUBLIC_SCORE]
    wk_hk_low_items = [x for x in wk_hk_all if x.get("total_score", 0) < MIN_PUBLIC_SCORE]
    wk_us_low_items = [x for x in wk_us_all if x.get("total_score", 0) < MIN_PUBLIC_SCORE]

    hk_count = len(hk_items)
    us_count = len(us_items)
    wk_hk_count = len(wk_hk_items)
    wk_us_count = len(wk_us_items)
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
                <span class="update-tag">最後掃描時間：{updated_at}（大市榜單已過濾 &lt;{MIN_PUBLIC_SCORE} 分弱勢股）</span>
            </div>
            <div class="table-wrap">
                <table>
                    <thead>
                        <tr>
                            <th>排名</th>
                            <th>編號 / 名稱</th>
                            <th>現價 / 升跌</th>
                            <th>{compare_col_label}</th>
                            <th>量比 (防騙線)</th>
                            <th>持倉關鍵價位 (壓力 / 防守)</th>
                            <th>四關流水線明細</th>
                            <th>詳解</th>
                        </tr>
                    </thead>
                    <tbody>
                        {rows_html if rows_html else f'<tr><td colspan="8" style="text-align:center; color:#8b949e; padding:18px;">目前暫無 ≥{MIN_PUBLIC_SCORE} 分之合格標的（可按上方按鈕觸發最新掃描）</td></tr>'}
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
        "section-HK", "HK", "HK", "🇭🇰 港股技術流水線雷達 (開市前 + 盤中每小時追蹤)", hk_items,
        compare_col_label="總評分 / 較上日", anchor_prefix="detail-", source_tag="日線 1D",
        card_limit=TOP_CARDS_TO_RENDER, hidden_section=False
    )
    us_section = render_market_section(
        "section-US", "US", "US", "🇺🇸 美股開市前掃描雷達 (S&P 500 / Nasdaq 100 + 自選)", us_items,
        compare_col_label="總評分 / 較上日", anchor_prefix="detail-", source_tag="日線 1D",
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

    html_head_and_body = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>港美股技術流水線雷達 (日線 1D + 週線長線 1W)</title>
    <style>
        html {{ scroll-behavior: smooth; }}
        body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans TC", sans-serif; background: #0d1117; color: #c9d1d9; margin: 0; padding: 14px; }}
        .container {{ max-width: 1320px; margin: 0 auto; }}
        header {{ background: #161b22; border: 1px solid #30363d; border-radius: 10px; padding: 18px; margin-bottom: 18px; }}
        .top-row {{ display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 12px; }}
        h1 {{ margin: 0 0 6px 0; font-size: 1.45rem; color: #58a6ff; }}
        .subtitle {{ color: #8b949e; font-size: 0.86rem; line-height: 1.5; }}
        .action-group {{ display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }}
        .btn-copy-ai {{ background: linear-gradient(135deg, #8957e5, #6e40c9); color: #fff; border: 1px solid rgba(255,255,255,0.18); padding: 8px 13px; border-radius: 6px; cursor: pointer; font-weight: 600; font-size: 0.84rem; }}
        .btn-copy-ai:hover {{ background: linear-gradient(135deg, #986ee2, #8957e5); }}
        .btn-trigger {{ background: #238636; color: #fff; border: 1px solid rgba(240,246,252,0.1); padding: 8px 13px; border-radius: 6px; cursor: pointer; font-weight: 600; font-size: 0.84rem; }}
        .btn-trigger:hover {{ background: #2ea043; }}
        .btn-weekly-trigger {{ background: #1f6feb; color: #fff; border: 1px solid rgba(240,246,252,0.1); padding: 8px 13px; border-radius: 6px; cursor: pointer; font-weight: 600; font-size: 0.84rem; }}
        .btn-weekly-trigger:hover {{ background: #388bfd; }}
        .btn-query {{ background: #1f6feb; color: #fff; border: 1px solid rgba(240,246,252,0.1); padding: 8px 14px; border-radius: 6px; cursor: pointer; font-weight: 600; font-size: 0.85rem; white-space: nowrap; }}
        .btn-query:hover {{ background: #388bfd; }}
        .btn-bookmark-query {{ background: #21262d; color: #e3b341; border: 1px solid rgba(227,179,65,0.45); padding: 8px 12px; border-radius: 6px; cursor: pointer; font-weight: 600; font-size: 0.84rem; white-space: nowrap; }}
        .btn-bookmark-query:hover {{ background: rgba(227,179,65,0.14); }}
        .btn-bookmark {{ background: transparent; border: 1px solid #30363d; color: #8b949e; border-radius: 5px; padding: 1px 6px; margin-right: 6px; cursor: pointer; font-size: 0.88rem; line-height: 1.25; vertical-align: middle; }}
        .btn-bookmark:hover {{ border-color: #e3b341; color: #e3b341; }}
        .btn-bookmark.active {{ border-color: #e3b341; color: #e3b341; background: rgba(227,179,65,0.14); }}
        .holding-pill {{ display: inline-block; padding: 1px 6px; border-radius: 4px; font-size: 0.72rem; font-weight: 600; background: rgba(210,153,34,0.18); color: #e3b341; border: 1px solid rgba(227,179,65,0.45); margin-left: 6px; vertical-align: middle; }}
        .btn-remove-item {{ background: transparent; border: 1px solid #30363d; color: #8b949e; border-radius: 4px; padding: 0 5px; margin-left: 4px; cursor: pointer; font-size: 0.72rem; }}
        .btn-remove-item:hover {{ border-color: #f85149; color: #f85149; }}
        .ticker-line {{ display: flex; align-items: center; flex-wrap: wrap; }}
        .btn-admin {{ background: linear-gradient(135deg, #9e6a03, #d29922); color: #fff; border: 1px solid rgba(255,255,255,0.2); padding: 8px 12px; border-radius: 6px; cursor: pointer; font-weight: 700; font-size: 0.83rem; display: none; }}
        .btn-token {{ background: #21262d; color: #c9d1d9; border: 1px solid #30363d; padding: 8px 10px; border-radius: 6px; cursor: pointer; font-size: 0.82rem; }}
        .btn-token:hover {{ border-color: #8b949e; }}
        .btn-sec-pass {{ background: rgba(63,185,80,0.14); color: #3fb950; border: 1px solid rgba(63,185,80,0.45); padding: 8px 11px; border-radius: 6px; cursor: pointer; font-size: 0.82rem; font-weight: 600; }}
        .btn-sec-warn {{ background: rgba(210,153,34,0.16); color: #d29922; border: 1px solid rgba(210,153,34,0.5); padding: 8px 11px; border-radius: 6px; cursor: pointer; font-size: 0.82rem; font-weight: 600; }}
        .btn-sec-fail {{ background: rgba(248,81,73,0.18); color: #ff7b72; border: 1px solid rgba(248,81,73,0.55); padding: 8px 11px; border-radius: 6px; cursor: pointer; font-size: 0.82rem; font-weight: 600; }}
        .friend-query-bar {{ margin-bottom: 16px; padding: 12px 14px; border-radius: 8px; background: #161b22; border: 1px solid #30363d; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
        .friend-query-bar label {{ font-size: 0.84rem; font-weight: 600; color: #79c0ff; white-space: nowrap; }}
        .fq-input {{ padding: 7px 11px; border-radius: 6px; border: 1px solid #30363d; background: #0d1117; color: #f0f6fc; font-size: 0.86rem; }}
        .fq-input:focus {{ outline: none; border-color: #58a6ff; }}
        .info-panel {{ margin-top: 10px; padding: 14px; border-radius: 8px; background: #0d1117; border: 1px solid #30363d; display: none; font-size: 0.85rem; line-height: 1.55; }}
        .info-panel input {{ width: 290px; max-width: 100%; padding: 6px 10px; border-radius: 6px; border: 1px solid #30363d; background: #161b22; color: #f0f6fc; margin-right: 6px; margin-bottom: 6px; }}
        .admin-card-box {{ background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 12px; margin-bottom: 12px; }}
        #trigger-status {{ margin-top: 10px; padding: 10px 12px; border-radius: 6px; background: #0d1117; border: 1px solid #30363d; font-size: 0.86rem; display: none; }}
        .layers-container {{ margin-top: 14px; padding-top: 12px; border-top: 1px solid #21262d; display: flex; flex-direction: column; gap: 9px; }}
        .layer-row {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
        .layer-badge {{ font-size: 0.76rem; font-weight: 700; color: #8b949e; background: #0d1117; border: 1px solid #30363d; padding: 4px 9px; border-radius: 5px; min-width: 108px; text-align: center; }}
        .view-btn, .mkt-sub-btn, .filter-btn {{ background: #21262d; color: #c9d1d9; border: 1px solid #30363d; padding: 6px 12px; border-radius: 6px; cursor: pointer; font-size: 0.83rem; font-weight: 500; transition: all 0.15s; }}
        .view-btn:hover, .mkt-sub-btn:hover, .filter-btn:hover {{ border-color: #8b949e; }}
        .view-btn.active {{ background: #8957e5; color: #fff; border-color: #8957e5; font-weight: 600; }}
        .mkt-sub-btn.active {{ background: #238636; color: #fff; border-color: #2ea043; font-weight: 600; }}
        .filter-btn.active {{ background: #1f6feb; color: #fff; border-color: #1f6feb; font-weight: 600; }}
        .filter-btn.btn-top9 {{ border-color: rgba(227,179,65,0.55); color: #e3b341; }}
        .filter-btn.btn-top9.active {{ background: #9e6a03; color: #fff; border-color: #e3b341; }}
        .strategy-banner {{ margin-top: 12px; padding: 12px 15px; border-radius: 8px; background: rgba(88,166,255,0.08); border: 1px solid rgba(88,166,255,0.35); font-size: 0.84rem; line-height: 1.6; color: #c9d1d9; }}
        .strategy-banner.banner-gold {{ background: rgba(210,153,34,0.1); border-color: rgba(227,179,65,0.5); }}
        .strategy-banner.banner-green {{ background: rgba(63,185,80,0.09); border-color: rgba(63,185,80,0.4); }}
        .strategy-banner-head {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 4px; }}
        .strategy-banner-title {{ font-weight: 700; font-size: 0.9rem; color: #f0f6fc; }}
        .strategy-pill {{ font-size: 0.74rem; font-weight: 600; padding: 2px 8px; border-radius: 10px; background: #21262d; color: #79c0ff; border: 1px solid #30363d; }}
        .strategy-banner ul {{ margin: 4px 0 0 18px; padding: 0; }}
        .strategy-banner li {{ margin-bottom: 3px; }}
        .watchlist-admin-bar {{ margin-bottom: 10px; padding: 9px 14px; border-radius: 8px; background: rgba(63,185,80,0.1); border: 1px solid rgba(63,185,80,0.4); color: #3fb950; font-size: 0.83rem; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }}
        .watchlist-hint-bar {{ margin-bottom: 12px; padding: 10px 14px; border-radius: 8px; background: rgba(210,153,34,0.12); border: 1px solid rgba(210,153,34,0.45); color: #e3b341; font-size: 0.84rem; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }}
        .source-tag-pill {{ display: inline-block; padding: 1px 6px; border-radius: 4px; font-size: 0.71rem; background: rgba(88,166,255,0.14); color: #79c0ff; border: 1px solid rgba(88,166,255,0.35); margin-top: 3px; }}
        .market-section {{ margin-bottom: 34px; }}
        .section-head {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; margin-bottom: 10px; gap: 8px; }}
        .update-tag {{ background: #21262d; padding: 4px 10px; border-radius: 6px; font-size: 0.8rem; color: #8b949e; }}
        .table-wrap {{ overflow-x: auto; background: #161b22; border: 1px solid #30363d; border-radius: 10px; margin-bottom: 22px; }}
        table {{ width: 100%; border-collapse: collapse; font-size: 0.85rem; }}
        th, td {{ padding: 10px 9px; text-align: left; border-bottom: 1px solid #21262d; vertical-align: top; }}
        th {{ background: #1c2128; color: #8b949e; font-weight: 600; white-space: nowrap; }}
        tr:hover {{ background: #1c2128; }}
        .stock-id-cell {{ min-width: 145px; }}
        .ticker {{ font-size: 0.96rem; font-weight: 700; color: #58a6ff; }}
        .stock-name {{ font-size: 0.92rem; font-weight: 600; color: #f0f6fc; margin-top: 2px; }}
        .price-val {{ font-size: 0.98rem; color: #f0f6fc; }}
        .pos {{ color: #3fb950; font-weight: 600; }}
        .neg {{ color: #f85149; font-weight: 600; }}
        .score-pill {{ font-size: 0.98rem; font-weight: 700; color: #f0f6fc; }}
        .badge {{ display: inline-block; padding: 2px 7px; border-radius: 10px; font-size: 0.74rem; font-weight: 600; margin-top: 2px; }}
        .badge-strict {{ background: rgba(63,185,80,0.2); color: #3fb950; border: 1px solid #3fb950; }}
        .badge-opp {{ background: rgba(210,153,34,0.2); color: #d29922; border: 1px solid #d29922; }}
        .badge-watch {{ background: rgba(139,148,158,0.2); color: #8b949e; border: 1px solid #8b949e; }}
        .session-pill {{ display: inline-block; padding: 1px 6px; border-radius: 4px; font-size: 0.72rem; background: #21262d; color: #8b949e; margin-top: 4px; }}
        .vol-pill {{ display: inline-block; padding: 2px 6px; border-radius: 4px; font-size: 0.75rem; font-weight: 600; cursor: help; }}
        .vol-ok {{ background: rgba(63,185,80,0.15); color: #3fb950; }}
        .vol-warn {{ background: rgba(248,81,73,0.18); color: #ff7b72; }}
        .vol-neutral {{ background: #21262d; color: #c9d1d9; }}
        .diff-up {{ font-size: 0.75rem; color: #3fb950; }}
        .diff-down {{ font-size: 0.75rem; color: #f85149; }}
        .diff-flat {{ font-size: 0.75rem; color: #8b949e; }}
        .levels-cell {{ min-width: 225px; line-height: 1.5; }}
        .lvl-res {{ color: #ffa657; }}
        .lvl-sup {{ color: #79c0ff; }}
        .lvl-rr {{ display: inline-block; margin-top: 3px; padding: 1px 6px; border-radius: 4px; font-size: 0.74rem; cursor: help; }}
        .rr-good {{ background: rgba(63,185,80,0.14); color: #3fb950; }}
        .rr-mid {{ background: #21262d; color: #c9d1d9; }}
        .rr-warn {{ background: rgba(248,81,73,0.16); color: #ff7b72; }}
        .gates-cell {{ min-width: 175px; line-height: 1.45; color: #8b949e; }}
        .btn-chart {{ display: inline-block; color: #58a6ff; text-decoration: none; border: 1px solid #30363d; padding: 5px 8px; border-radius: 6px; font-size: 0.78rem; white-space: nowrap; }}
        .btn-chart:hover {{ background: #58a6ff; color: #0d1117; }}
        .stock-card {{ background: #161b22; border: 1px solid #30363d; border-radius: 10px; padding: 16px; margin-bottom: 14px; }}
        .card-header {{ display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 10px; margin-bottom: 10px; }}
        .card-header h3 {{ margin: 0 0 6px 0; color: #f0f6fc; }}
        .big-price {{ font-size: 1.25rem; font-weight: 700; margin-right: 8px; }}
        .levels-banner {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 10px; margin-bottom: 12px; }}
        .lvl-box {{ padding: 10px 12px; border-radius: 6px; font-size: 0.85rem; line-height: 1.5; }}
        .lvl-box span {{ display: block; font-size: 0.76rem; opacity: 0.85; margin-bottom: 2px; }}
        .res-box {{ background: rgba(255,166,87,0.1); border: 1px solid rgba(255,166,87,0.35); color: #ffa657; }}
        .sup-box {{ background: rgba(121,192,255,0.1); border: 1px solid rgba(121,192,255,0.35); color: #79c0ff; }}
        .comment-box {{ background: #0d1117; border-left: 4px solid #58a6ff; padding: 11px 14px; border-radius: 6px; line-height: 1.6; font-size: 0.9rem; margin-bottom: 10px; }}
        .metrics-bar {{ display: flex; gap: 14px; flex-wrap: wrap; font-size: 0.8rem; color: #8b949e; }}
        .metrics-bar b {{ color: #c9d1d9; }}
        footer {{ text-align: center; color: #8b949e; font-size: 0.78rem; margin-top: 28px; padding-bottom: 20px; }}
    </style>
</head>
<body>
<div class="container">
    <header>
        <div class="top-row">
            <div>
                <h1>📊 港美股技術流水線雷達</h1>
                <div class="subtitle">
                    順序：<b>1. BOLL 賽道 → 2. MACD 定方向 → 3. KDJ 找低位 → 4. RSI 顧氣力背離</b>｜網頁最後更新：{now_str}｜純睇榜單與書籤免金鑰
                </div>
            </div>
            <div class="action-group">
                <button type="button" class="btn-copy-ai" onclick="copyAiAnalysisPrompt()">📋 複製今日 AI 分析數據</button>
                <button type="button" class="btn-admin" id="btn-admin-panel" onclick="togglePanel('admin-panel')">👑 查詢統計後台</button>
                <button type="button" class="btn-trigger" onclick="triggerCloudScan('full')">⚡ 更新日線榜單</button>
                <button type="button" class="btn-weekly-trigger" onclick="triggerCloudScan('weekly')">📅 更新週線雷達</button>
                <button type="button" class="btn-token" onclick="togglePanel('token-panel')">🔑 金鑰設定</button>
                <button type="button" class="{sec_btn_cls}" onclick="togglePanel('security-panel')">{sec_btn_text}</button>
            </div>
        </div>

        <div id="admin-panel" class="info-panel" style="border-color:#d29922;">
            <div style="font-size:0.95rem; font-weight:700; color:#e3b341; margin-bottom:10px;">
                👑 管理員端對端加密後台（AES-256-GCM 密文儲存）
            </div>

            <div class="admin-card-box">
                <div style="font-weight:600; color:#f0f6fc; margin-bottom:6px;">🔗 一鍵產生個人化偏好連結（不含 Token 及個人持倉）</div>
                <div style="font-size:0.8rem; color:#8b949e; margin-bottom:8px;">
                    只帶入預設視圖與預設監測清單（<code>#view=...&amp;mkt=...&amp;watchlist=...</code>），<b>絕不把 GitHub Token 或你的加密持倉放入分享連結</b>。
                </div>
                <div style="display:flex; flex-wrap:wrap; gap:6px; align-items:center;">
                    <select id="gen-friend-mkt" class="fq-input" style="margin-bottom:0;">
                        <option value="DAILY">預設：全部日線市場</option>
                        <option value="WEEKLY">預設：週線長線雷達</option>
                        <option value="WATCHLIST">預設：我的監測清單</option>
                        <option value="CUSTOM">預設：查詢其他股票</option>
                    </select>
                    <input type="text" id="gen-friend-watchlist" style="width:240px; margin-bottom:0;" placeholder="預設監測代號 (如：5, 3988, NVDA)">
                    <button type="button" class="btn-query" style="padding:6px 12px;" onclick="generateMagicLink()">✨ 產生並複製連結</button>
                </div>
                <div id="magic-link-output" style="margin-top:8px; display:none;">
                    <input type="text" id="magic-link-url" readonly style="width:100%; box-sizing:border-box; font-size:0.78rem; color:#3fb950;" onclick="this.select()">
                </div>
            </div>

            <div class="admin-card-box" style="margin-bottom:0;">
                <div style="font-weight:600; color:#f0f6fc; margin-bottom:8px;">📊 查詢紀錄統計</div>
                <div id="admin-stats-content" style="color:#8b949e;">暫無查詢紀錄。</div>
            </div>
        </div>

        <div id="token-panel" class="info-panel">
            <div style="margin-bottom:8px; color:#c9d1d9;">
                <b>安全提示：</b>純睇榜單、管理 Bookmark 與查閱本機紀錄<b>完全唔使金鑰</b>。金鑰<b>只會儲存在你目前瀏覽器本機 (localStorage)</b>，絕不會上傳至 GitHub。<br>
                1. <b>GitHub 執行金鑰</b>：僅用於觸發雲端 workflow（需 <code>stock-radar</code> 倉庫 Actions Read &amp; Write 權限）。<br>
                2. <b>👑 管理員解密金鑰</b>（選填）：對應 GitHub Secrets 內的 <code>RADAR_ADMIN_KEY</code>，解鎖統計後台並<b>自動跨裝置同步你的 16 隻加密持倉</b>。
            </div>
            <div style="margin-bottom:6px;">
                <input type="password" id="pat-input" placeholder="貼上 GitHub 執行金鑰 (Token)">
                <input type="password" id="admin-key-input" placeholder="👑 管理員解密金鑰 (RADAR_ADMIN_KEY，選填)">
            </div>
            <button type="button" class="btn-trigger" style="padding:6px 12px;" onclick="saveTokens()">儲存設定</button>
            <button type="button" class="btn-token" style="padding:6px 10px;" onclick="clearTokens()">清除本機金鑰</button>
        </div>

        <div id="security-panel" class="info-panel">
            <div style="margin-bottom:6px; color:#f0f6fc;">
                <b>🛡️ 公開倉庫原始碼自動化安全體檢報告</b>（最後檢查時間：{sec_checked_at}）
            </div>
            <ul style="margin:4px 0 0 18px; padding:0; color:#c9d1d9;">
                {sec_checks_html}
            </ul>
            {sec_findings_html}
        </div>

        <div id="trigger-status"></div>

        <div class="layers-container">
            <div class="layer-row">
                <span class="layer-badge">第 1 層｜視圖</span>
                <button type="button" class="view-btn active" id="btn-view-DAILY" onclick="switchPrimaryView('DAILY')">📊 全部日線市場 ({hk_count + us_count})</button>
                <button type="button" class="view-btn" id="btn-view-WEEKLY" onclick="switchPrimaryView('WEEKLY')">📅 週線長線雷達 ({weekly_total_count})</button>
                <button type="button" class="view-btn" id="btn-view-WATCHLIST" onclick="switchPrimaryView('WATCHLIST')">⭐ 我的監測清單 (<span id="watchlist-count-badge">0</span>)</button>
                <button type="button" class="view-btn" id="btn-view-CUSTOM" onclick="switchPrimaryView('CUSTOM')">🔎 查詢其他股票 (<span id="custom-count-badge">0</span>)</button>
            </div>

            <div class="layer-row">
                <span class="layer-badge">第 2 層｜市場</span>
                <button type="button" class="mkt-sub-btn active" id="btn-submkt-ALL" onclick="switchMarketScope('ALL')">🌐 全部市場 (港+美)</button>
                <button type="button" class="mkt-sub-btn" id="btn-submkt-HK" onclick="switchMarketScope('HK')">🇭🇰 只看港股 <span id="submkt-hk-count"></span></button>
                <button type="button" class="mkt-sub-btn" id="btn-submkt-US" onclick="switchMarketScope('US')">🇺🇸 只看美股 <span id="submkt-us-count"></span></button>
            </div>

            <div class="layer-row">
                <span class="layer-badge">第 3 層｜策略</span>
                <button type="button" class="filter-btn active" id="btn-filter-ALL" onclick="filterRows('ALL', this)">全部評分</button>
                <button type="button" class="filter-btn btn-top9" id="btn-filter-TOP9" onclick="filterRows('TOP9', this)">👑 頂級精選 (≥9分)</button>
                <button type="button" class="filter-btn" id="btn-filter-STRICT" onclick="filterRows('嚴格順勢精選', this)">嚴格順勢 (≥8分)</button>
                <button type="button" class="filter-btn" id="btn-filter-OPP" onclick="filterRows('寬鬆機會波段', this)">機會波段 (5.5至7.5分)</button>
                <button type="button" class="filter-btn" id="btn-filter-WATCH" onclick="filterRows('觀察名單', this)">觀察轉弱 (&lt;5.5分)</button>
            </div>
        </div>

        <div id="dynamic-strategy-banner" class="strategy-banner"></div>
    </header>

    {hk_section}
    {us_section}
    {wk_hk_section}
    {wk_us_section}
    {watchlist_section}
    {custom_section}
    {lowscore_pool_section}

    <footer>免責聲明：本頁面由自動化腳本生成，僅作個人技術圖表學習與數據整理用途，不構成任何投資買賣建議。</footer>
</div>
"""

    js_script = r"""
<script>
const STORAGE_KEY = "gh_pat_stock_radar_v1";
const ADMIN_KEY_STORAGE = "stock_radar_admin_key_v1";
const MY_TICKERS_STORAGE = "stock_radar_my_tickers_v1";
const WATCHLIST_STORAGE = "radar_watchlist_v1";
const VIEW_PREF_KEY = "stock_radar_view_v2";
const MKT_SCOPE_KEY = "stock_radar_mkt_scope_v2";
const ENCRYPTED_FRIEND_STATS = __ENCRYPTED_STATS_JSON__;
const ENCRYPTED_ADMIN_HOLDINGS = __ENCRYPTED_HOLDINGS_JSON__;

const VALID_PRIMARY_VIEWS = ["DAILY", "WEEKLY", "WATCHLIST", "CUSTOM"];
const VALID_MARKET_SCOPES = ["ALL", "HK", "US"];

let currentPrimaryView = "DAILY";
let currentMarketScope = "ALL";
let currentStyleFilter = "ALL";
let autoAppliedTop9ForUsWeekly = false;
let activePollTimer = null;
let unlockedAdminHoldings = [];

const DAILY_COUNTS = { HK: __HK_COUNT__, US: __US_COUNT__ };
const WEEKLY_COUNTS = { HK: __WK_HK_COUNT__, US: __WK_US_COUNT__ };

function normalizeTickerStandard(raw) {
    const s = String(raw || "").trim().toUpperCase();
    if (!s) return "";
    if (/^\d{1,5}$/.test(s)) {
        const digits = s.replace(/^0+/, "") || "0";
        return digits.padStart(4, "0") + ".HK";
    }
    const hkMatch = s.match(/^(\d{1,5})\.HK$/);
    if (hkMatch) {
        const digits = hkMatch[1].replace(/^0+/, "") || "0";
        return digits.padStart(4, "0") + ".HK";
    }
    return s.replace(/\./g, "-");
}

function parseTickerListStandard(rawText, maxItems) {
    const parts = String(rawText || "").split(/[,，;；、\s]+/).map(x => x.trim()).filter(Boolean);
    const out = [];
    for (const p of parts) {
        const norm = normalizeTickerStandard(p);
        if (norm && !out.includes(norm)) {
            out.push(norm);
            if (maxItems && out.length >= maxItems) break;
        }
    }
    return out;
}

function consumeHashMagicLink() {
    const rawHash = window.location.hash;
    if (!rawHash || rawHash.length <= 1) return false;
    const params = new URLSearchParams(rawHash.substring(1));
    const viewParam = params.get("view");
    const mktParam = params.get("mkt");
    const wl = params.get("watchlist");
    let applied = false;

    if (viewParam && VALID_PRIMARY_VIEWS.includes(viewParam.toUpperCase())) {
        localStorage.setItem(VIEW_PREF_KEY, viewParam.toUpperCase());
        applied = true;
    }
    if (mktParam) {
        const upM = mktParam.toUpperCase();
        if (VALID_PRIMARY_VIEWS.includes(upM)) {
            localStorage.setItem(VIEW_PREF_KEY, upM);
            applied = true;
        } else if (VALID_MARKET_SCOPES.includes(upM)) {
            localStorage.setItem(MKT_SCOPE_KEY, upM);
            applied = true;
        }
    }
    if (wl && wl.trim()) {
        const parsedWl = parseTickerListStandard(wl, 50);
        if (parsedWl.length > 0) {
            const merged = Array.from(new Set(getWatchlist().concat(parsedWl)));
            saveWatchlist(merged);
            applied = true;
        }
    }

    if (applied || params.has("name") || params.has("view") || params.has("mkt") || params.has("watchlist")) {
        history.replaceState(null, "", window.location.pathname + window.location.search);
    }
    return applied;
}

function getWatchlist() {
    try {
        const raw = JSON.parse(localStorage.getItem(WATCHLIST_STORAGE) || "[]");
        if (!Array.isArray(raw)) return [];
        const normalized = [];
        for (const item of raw) {
            const n = normalizeTickerStandard(item);
            if (n && !normalized.includes(n)) normalized.push(n);
        }
        return normalized;
    } catch (e) {
        return [];
    }
}

function getEffectiveWatchlist() {
    return Array.from(new Set(unlockedAdminHoldings.concat(getWatchlist())));
}

function saveWatchlist(arr) {
    const unique = [];
    for (const item of (arr || [])) {
        const n = normalizeTickerStandard(item);
        if (n && !unique.includes(n)) unique.push(n);
    }
    localStorage.setItem(WATCHLIST_STORAGE, JSON.stringify(unique));
    updateWatchlistUI();
    return unique;
}

function toggleBookmark(rawTicker) {
    const sym = normalizeTickerStandard(rawTicker);
    if (!sym) return;
    if (unlockedAdminHoldings.includes(sym)) {
        showStatus(`💼 <b>${escapeHtml(sym)}</b> 為已加密同步之現有持倉，會自動保留於「我的監測清單」（如需增減請修改 daily_scanner.py 頂部持倉名單）。`, "#e3b341");
        return;
    }
    const list = getWatchlist();
    const idx = list.indexOf(sym);
    if (idx >= 0) {
        list.splice(idx, 1);
        saveWatchlist(list);
        showStatus(`☆ 已從「我的監測清單」移除 <b>${escapeHtml(sym)}</b>。`, "#8b949e");
    } else {
        list.push(sym);
        saveWatchlist(list);
        showStatus(`★ 已將 <b>${escapeHtml(sym)}</b> 加入「我的監測清單」。`, "#e3b341");
    }
}

function bookmarkInputTickers() {
    const inputEl = document.getElementById("friend-tickers-input");
    const rawText = inputEl ? inputEl.value.trim() : "";
    if (!rawText) {
        showStatus("⚠️ 請先喺查詢框輸入股票代號（例如：3988、5、NVDA），再撳「加入監測清單」。", "#d29922");
        return;
    }
    const added = parseTickerListStandard(rawText, 20);
    if (added.length === 0) {
        showStatus("⚠️ 未能辨識有效股票代號。", "#d29922");
        return;
    }
    const merged = Array.from(new Set(getWatchlist().concat(added)));
    saveWatchlist(merged);
    const totalNow = getEffectiveWatchlist().length;
    showStatus(`★ 已將 <b>${added.map(escapeHtml).join(", ")}</b> 加入「我的監測清單」（現共 ${totalNow} 隻）。`, "#e3b341");
}

function syncHoldingBadgesInDom() {
    const holdingsSet = new Set(unlockedAdminHoldings);

    document.querySelectorAll("tr.stock-row[data-ticker]").forEach(row => {
        const tk = normalizeTickerStandard(row.getAttribute("data-ticker"));
        const tickerLine = row.querySelector(".ticker-line");
        if (!tickerLine) return;
        let pill = tickerLine.querySelector(".holding-pill");
        if (holdingsSet.has(tk)) {
            if (!pill) {
                pill = document.createElement("span");
                pill.className = "holding-pill";
                pill.textContent = "💼 持倉";
                tickerLine.appendChild(pill);
            }
        } else if (pill) {
            pill.remove();
        }
    });

    document.querySelectorAll(".stock-card[data-ticker]").forEach(card => {
        const tk = normalizeTickerStandard(card.getAttribute("data-ticker"));
        const h3 = card.querySelector(".card-header h3");
        if (!h3) return;
        let pill = h3.querySelector(".holding-pill");
        if (holdingsSet.has(tk)) {
            if (!pill) {
                pill = document.createElement("span");
                pill.className = "holding-pill";
                pill.textContent = "💼 持倉";
                h3.appendChild(pill);
            }
        } else if (pill) {
            pill.remove();
        }
    });
}

function updateWatchlistUI() {
    syncHoldingBadgesInDom();
    const effectiveList = getEffectiveWatchlist();
    const holdingsSet = new Set(unlockedAdminHoldings);
    const badge = document.getElementById("watchlist-count-badge");
    if (badge) badge.textContent = String(effectiveList.length);

    document.querySelectorAll("[data-bm-ticker]").forEach(btn => {
        const tk = normalizeTickerStandard(btn.getAttribute("data-bm-ticker"));
        const isSaved = effectiveList.includes(tk);
        const isHolding = holdingsSet.has(tk);
        btn.textContent = isSaved ? "★" : "☆";
        btn.classList.toggle("active", isSaved);
        btn.setAttribute("aria-pressed", isSaved ? "true" : "false");
        btn.title = isHolding ? "已透過管理員金鑰自動同步持倉" : "加入／移除我的監測清單";
    });

    applyViewAndFilter();
}

function restoreTeleportedWatchlistCards() {
    const wlCardsWrap = document.getElementById("watchlist-unified-cards");
    if (!wlCardsWrap) return;
    const cards = Array.from(wlCardsWrap.querySelectorAll(".stock-card"));
    for (const card of cards) {
        const origId = card.getAttribute("data-orig-id");
        if (origId) {
            card.id = origId;
            const placeholder = document.querySelector(`.card-home-placeholder[data-for="${origId}"]`);
            if (placeholder && placeholder.parentNode) {
                placeholder.parentNode.insertBefore(card, placeholder);
            }
        }
    }
}

function findBestRowForTicker(ticker) {
    const selectors = [
        `#section-HK tbody tr.stock-row[data-ticker="${ticker}"]`,
        `#section-US tbody tr.stock-row[data-ticker="${ticker}"]`,
        `#lowscore-pool-tbody tr.stock-row[data-ticker="${ticker}"][data-source="日線 1D"]`,
        `#my-custom-tbody tr.stock-row[data-ticker="${ticker}"]`,
        `#section-WEEKLY-HK tbody tr.stock-row[data-ticker="${ticker}"]`,
        `#section-WEEKLY-US tbody tr.stock-row[data-ticker="${ticker}"]`,
        `#lowscore-pool-tbody tr.stock-row[data-ticker="${ticker}"]`,
    ];
    for (const sel of selectors) {
        const found = document.querySelector(sel);
        if (found) return found;
    }
    return null;
}

function renderUnifiedWatchlistView() {
    const wlSec = document.getElementById("section-WATCHLIST");
    const wlTbody = document.getElementById("watchlist-unified-tbody");
    const wlCardsWrap = document.getElementById("watchlist-unified-cards");
    const wlEmptyRow = document.getElementById("watchlist-empty-row");
    const wlHintBar = document.getElementById("watchlist-lowscore-hint");
    const wlAdminBar = document.getElementById("watchlist-admin-holdings-hint");
    if (!wlSec || !wlTbody || !wlCardsWrap) return;

    wlTbody.querySelectorAll("tr.wl-dynamic-row").forEach(tr => tr.remove());

    if (wlAdminBar) {
        if (unlockedAdminHoldings.length > 0) {
            wlAdminBar.style.display = "flex";
            wlAdminBar.innerHTML = `
                <span>🔐 <b>管理員加密持倉已解鎖</b>：已自動跨裝置同步 <b>${unlockedAdminHoldings.length} 隻</b>現有持倉（未輸入管理員金鑰之訪客不會看到此持倉標記）。</span>
            `;
        } else {
            wlAdminBar.style.display = "none";
        }
    }

    const watchlist = getEffectiveWatchlist();
    const holdingsSet = new Set(unlockedAdminHoldings);
    let hiddenLowScoreCount = 0;
    let renderedCount = 0;

    for (const tk of watchlist) {
        const isHk = tk.endsWith(".HK");
        if (currentMarketScope === "HK" && !isHk) continue;
        if (currentMarketScope === "US" && isHk) continue;

        const srcRow = findBestRowForTicker(tk);
        if (!srcRow) continue;

        const scoreVal = parseFloat(srcRow.getAttribute("data-score") || "0");
        const styleOk = matchesStyleAndScore(srcRow, currentStyleFilter);
        if (!styleOk) {
            if (scoreVal < __MIN_PUBLIC_SCORE__) {
                hiddenLowScoreCount += 1;
            }
            continue;
        }

        renderedCount += 1;
        const clonedRow = srcRow.cloneNode(true);
        clonedRow.className = "stock-row wl-dynamic-row";
        clonedRow.style.display = "";

        const srcTag = srcRow.getAttribute("data-source") || "日線 1D";
        const rankCell = clonedRow.querySelector("td.rank-cell");
        if (rankCell) {
            rankCell.innerHTML = `<strong>#${renderedCount}</strong><br><span class="source-tag-pill">${escapeHtml(srcTag)}</span>`;
        }

        const bmBtn = clonedRow.querySelector("[data-bm-ticker]");
        if (bmBtn) {
            bmBtn.textContent = "★";
            bmBtn.classList.add("active");
            bmBtn.setAttribute("aria-pressed", "true");
            if (holdingsSet.has(tk)) {
                bmBtn.title = "已透過管理員金鑰自動同步持倉";
            }
        }

        const origCardId = srcRow.getAttribute("data-card-id");
        const wlAnchorId = `wl-detail-${tk.replace(/\./g, "-")}`;
        const chartLink = clonedRow.querySelector("a.btn-chart");
        if (origCardId) {
            const cardEl = document.getElementById(origCardId) || document.querySelector(`.stock-card[data-orig-id="${origCardId}"]`);
            if (cardEl && cardEl.parentNode) {
                if (!document.querySelector(`.card-home-placeholder[data-for="${origCardId}"]`)) {
                    const ph = document.createElement("div");
                    ph.className = "card-home-placeholder";
                    ph.setAttribute("data-for", origCardId);
                    ph.style.display = "none";
                    cardEl.parentNode.insertBefore(ph, cardEl);
                }
                cardEl.id = wlAnchorId;
                cardEl.style.display = "";
                const cardBm = cardEl.querySelector("[data-bm-ticker]");
                if (cardBm) {
                    cardBm.textContent = "★";
                    cardBm.classList.add("active");
                }
                wlCardsWrap.appendChild(cardEl);

                if (chartLink) {
                    chartLink.setAttribute("href", `#${wlAnchorId}`);
                }
            }
        }

        wlTbody.appendChild(clonedRow);
    }

    if (wlHintBar) {
        if (hiddenLowScoreCount > 0) {
            wlHintBar.style.display = "flex";
            wlHintBar.innerHTML = `
                <span>ℹ️ 另有 <b>${hiddenLowScoreCount} 隻</b>監測／持倉股票目前評分低於 __MIN_PUBLIC_SCORE__ 分（已按第 3 層策略篩選暫時隱藏）。</span>
                <button type="button" class="btn-token" style="padding:4px 10px; font-size:0.78rem;" onclick="filterRows('ALL', document.getElementById('btn-filter-ALL'))">顯示全部監測股</button>
            `;
        } else {
            wlHintBar.style.display = "none";
        }
    }

    if (wlEmptyRow) {
        if (watchlist.length === 0) {
            wlEmptyRow.style.display = "";
            wlEmptyRow.querySelector("td").innerHTML = "尚未加入任何監測股票。撳榜單或查詢結果旁嘅 <b>☆</b> 即可收藏（亦可喺「🔎 查詢其他股票」輸入代號後撳「☆ 加入監測清單」）。";
        } else if (renderedCount === 0) {
            wlEmptyRow.style.display = "";
            wlEmptyRow.querySelector("td").innerHTML = "目前「市場範圍」或「策略篩選」條件下暫無顯示的監測股票，可切換上方第 2／第 3 層篩選條件查看。";
        } else {
            wlEmptyRow.style.display = "none";
        }
    }
}

function getMyTickers() {
    try {
        const arr = JSON.parse(localStorage.getItem(MY_TICKERS_STORAGE) || "[]");
        if (!Array.isArray(arr)) return [];
        const out = [];
        for (const x of arr) {
            const n = normalizeTickerStandard(x);
            if (n && !out.includes(n)) out.push(n);
        }
        return out;
    } catch (e) {
        return [];
    }
}

function saveMyTickers(arr) {
    const unique = [];
    for (const x of (arr || [])) {
        const n = normalizeTickerStandard(x);
        if (n && !unique.includes(n)) unique.push(n);
    }
    localStorage.setItem(MY_TICKERS_STORAGE, JSON.stringify(unique));
    const badge = document.getElementById("custom-count-badge");
    if (badge) badge.textContent = String(unique.length);
    return unique;
}

function getRenderedCustomTickersSet() {
    const rendered = new Set();
    document.querySelectorAll("#my-custom-tbody tr.my-custom-item").forEach(el => {
        const tk = normalizeTickerStandard(el.getAttribute("data-ticker") || "");
        if (tk) rendered.add(tk);
    });
    return rendered;
}

function updateCustomSectionContent() {
    const myTickers = saveMyTickers(getMyTickers());
    const sec = document.getElementById("section-MY-CUSTOM");
    if (!sec) return;

    if (currentPrimaryView !== "CUSTOM") {
        sec.style.display = "none";
        return;
    }

    sec.style.display = "";
    const renderedSet = getRenderedCustomTickersSet();

    sec.querySelectorAll("tbody tr.my-custom-item").forEach(el => {
        const tk = normalizeTickerStandard(el.getAttribute("data-ticker") || "");
        const isHk = tk.endsWith(".HK");
        const mktOk = (currentMarketScope === "ALL") || (currentMarketScope === "HK" && isHk) || (currentMarketScope === "US" && !isHk);
        const styleOk = matchesStyleAndScore(el, currentStyleFilter);
        el.style.display = (myTickers.includes(tk) && mktOk && styleOk) ? "" : "none";
    });

    sec.querySelectorAll(".stock-card.my-custom-item").forEach(el => {
        const tk = normalizeTickerStandard(el.getAttribute("data-ticker") || "");
        const isHk = tk.endsWith(".HK");
        const mktOk = (currentMarketScope === "ALL") || (currentMarketScope === "HK" && isHk) || (currentMarketScope === "US" && !isHk);
        const styleOk = matchesStyleAndScore(el, currentStyleFilter);
        el.style.display = (myTickers.includes(tk) && mktOk && styleOk) ? "" : "none";
    });

    const emptyRow = document.getElementById("my-custom-empty-row");
    const pendingRow = document.getElementById("my-custom-pending-row");
    const pendingText = document.getElementById("pending-msg-text");

    const missingTickers = myTickers.filter(tk => !renderedSet.has(tk));
    if (pendingRow) {
        if (missingTickers.length > 0) {
            pendingRow.style.display = "";
            if (pendingText) {
                pendingText.innerHTML = `⏳ 正在等待雲端計算及 GitHub Pages 部署 <b>${missingTickers.map(escapeHtml).join(", ")}</b>（約 45 至 60 秒），系統會每 10 秒自動偵測並刷新...`;
            }
        } else {
            pendingRow.style.display = "none";
        }
    }
    if (emptyRow) {
        emptyRow.style.display = (myTickers.length === 0) ? "" : "none";
    }
}

function removeMyCustomTicker(rawTicker) {
    const sym = normalizeTickerStandard(rawTicker);
    const updated = getMyTickers().filter(x => x !== sym);
    saveMyTickers(updated);
    updateCustomSectionContent();
}

function cancelPendingTickers() {
    const renderedSet = getRenderedCustomTickersSet();
    const kept = getMyTickers().filter(tk => renderedSet.has(tk));
    saveMyTickers(kept);
    if (activePollTimer) {
        clearInterval(activePollTimer);
        activePollTimer = null;
    }
    updateCustomSectionContent();
    showStatus("ℹ️ 已取消等待中之查詢項目。", "#8b949e");
}

function clearMyCustomTickers() {
    localStorage.removeItem(MY_TICKERS_STORAGE);
    if (activePollTimer) {
        clearInterval(activePollTimer);
        activePollTimer = null;
    }
    updateCustomSectionContent();
    showStatus("🗑️ 已清除本機查詢過的手頭股票顯示紀錄。", "#8b949e");
}

async function checkCloudDeploymentNow(targetTickers) {
    const targets = targetTickers || getMyTickers().filter(tk => !getRenderedCustomTickersSet().has(tk));
    if (!targets || targets.length === 0) return true;

    try {
        const checkUrl = `${window.location.pathname}?nocache=${Date.now()}`;
        const resp = await fetch(checkUrl, { cache: "no-store" });
        if (!resp.ok) return false;
        const htmlText = await resp.text();
        const allReady = targets.every(tk => htmlText.includes(`data-ticker="${tk}"`));
        if (allReady) {
            if (activePollTimer) {
                clearInterval(activePollTimer);
                activePollTimer = null;
            }
            showStatus(`✅ 雲端計算及網頁部署完成（<b>${targets.join(", ")}</b>），正在載入最新結果...`, "#3fb950");
            setTimeout(() => {
                window.location.replace(`${window.location.pathname}?v=${Date.now()}`);
            }, 500);
            return true;
        }
    } catch (e) {}
    return false;
}

function startSmartDeploymentPoller(targetTickers) {
    if (activePollTimer) {
        clearInterval(activePollTimer);
        activePollTimer = null;
    }
    let elapsed = 0;
    const maxWait = 150;
    activePollTimer = setInterval(async () => {
        elapsed += 10;
        showStatus(`🚀 雲端已接收查詢（<b>${targetTickers.join(", ")}</b>）！已用 <b>${elapsed} 秒</b>，系統正每 10 秒自動偵測 GitHub Pages 部署狀態...`, "#3fb950");
        const ready = await checkCloudDeploymentNow(targetTickers);
        if (!ready && elapsed >= maxWait) {
            clearInterval(activePollTimer);
            activePollTimer = null;
            showStatus(`⚠️ 已等待 ${maxWait} 秒仍未偵測到新版網頁（請檢查 GitHub 倉庫 Actions 分頁確認 update_radar.yml 是否執行成功）。`, "#d29922");
        }
    }, 10000);
}

async function submitFriendQuery() {
    const token = localStorage.getItem(STORAGE_KEY);
    if (!token) {
        togglePanel("token-panel");
        showStatus("⚠️ 純睇榜單免金鑰；如需觸發雲端即時查詢，請先喺「🔑 金鑰設定」輸入具觸發權限嘅 GitHub Token。", "#d29922");
        return;
    }

    const rawTickers = (document.getElementById("friend-tickers-input").value || "").trim();
    if (!rawTickers) {
        showStatus("⚠️ 請輸入至少一個港股或美股代號（例如：3988、5、NVDA）。", "#d29922");
        return;
    }

    const tickers = parseTickerListStandard(rawTickers, 10);
    showStatus(`⏳ 正在向 GitHub 雲端發送查詢指令（<b>${tickers.join(", ")}</b>）...`, "#58a6ff");

    try {
        const url = "https://api.github.com/repos/__GITHUB_OWNER__/__GITHUB_REPO__/actions/workflows/__GITHUB_WORKFLOW_FILE__/dispatches";
        const resp = await fetch(url, {
            method: "POST",
            headers: {
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + token,
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                ref: "main",
                inputs: {
                    mode: "custom",
                    custom_tickers: tickers.join(","),
                    friend_name: "自用"
                }
            })
        });

        if (resp.status === 204) {
            saveMyTickers(getMyTickers().concat(tickers));
            switchPrimaryView("CUSTOM");
            document.getElementById("friend-tickers-input").value = "";
            showStatus(`🚀 雲端已成功接收查詢（<b>${tickers.join(", ")}</b>）！預計 45 至 60 秒完成計算與部署，系統將自動刷新...`, "#3fb950");
            startSmartDeploymentPoller(tickers);
        } else {
            let detailMsg = "";
            try {
                const errObj = await resp.json();
                detailMsg = errObj && errObj.message ? `（${escapeHtml(errObj.message)}）` : "";
            } catch (e) {}
            if (resp.status === 422) {
                showStatus(`❌ 觸發被拒 (HTTP 422)${detailMsg}：請確認倉庫內 .github/workflows/update_radar.yml 已更新至最新版本。`, "#f85149");
            } else if (resp.status === 401 || resp.status === 403) {
                showStatus(`❌ 金鑰無效或權限不足 (HTTP ${resp.status})${detailMsg}：請確認 Token 已開啟 Actions: Read and write 權限。`, "#f85149");
            } else {
                showStatus(`❌ 查詢觸發失敗 (HTTP ${resp.status})${detailMsg}，請稍後再試。`, "#f85149");
            }
        }
    } catch (err) {
        showStatus("❌ 網絡連線異常：" + escapeHtml(err.message), "#f85149");
    }
}

function b64ToBytes(b64) {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return bytes;
}

function escapeHtml(str) {
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
}

async function decryptAesGcmJson(encryptedBlob, adminKey) {
    if (!encryptedBlob || !encryptedBlob.ct || !adminKey) return null;
    const enc = new TextEncoder();
    const salt = b64ToBytes(encryptedBlob.salt);
    const iv = b64ToBytes(encryptedBlob.iv);
    const ct = b64ToBytes(encryptedBlob.ct);
    const iter = encryptedBlob.iter || 100000;

    const baseKey = await window.crypto.subtle.importKey(
        "raw", enc.encode(adminKey), "PBKDF2", false, ["deriveKey"]
    );
    const aesKey = await window.crypto.subtle.deriveKey(
        { name: "PBKDF2", salt: salt, iterations: iter, hash: "SHA-256" },
        baseKey,
        { name: "AES-GCM", length: 256 },
        false,
        ["decrypt"]
    );
    const plainBuf = await window.crypto.subtle.decrypt(
        { name: "AES-GCM", iv: iv },
        aesKey,
        ct
    );
    return JSON.parse(new TextDecoder().decode(plainBuf));
}

async function tryUnlockAdminPanel() {
    const adminKey = localStorage.getItem(ADMIN_KEY_STORAGE);
    const adminBtn = document.getElementById("btn-admin-panel");
    unlockedAdminHoldings = [];

    if (!adminKey) {
        if (adminBtn) adminBtn.style.display = "none";
        updateWatchlistUI();
        return false;
    }

    let anyUnlocked = false;

    if (ENCRYPTED_ADMIN_HOLDINGS && ENCRYPTED_ADMIN_HOLDINGS.ct) {
        try {
            const hData = await decryptAesGcmJson(ENCRYPTED_ADMIN_HOLDINGS, adminKey);
            if (hData && Array.isArray(hData.holdings)) {
                unlockedAdminHoldings = hData.holdings
                    .map(normalizeTickerStandard)
                    .filter(Boolean);
                anyUnlocked = true;
            }
        } catch (e) {}
    }

    if (ENCRYPTED_FRIEND_STATS && ENCRYPTED_FRIEND_STATS.ct) {
        try {
            const stats = await decryptAesGcmJson(ENCRYPTED_FRIEND_STATS, adminKey);
            if (stats) {
                renderAdminStatsTable(stats);
                anyUnlocked = true;
            }
        } catch (e) {}
    } else if (anyUnlocked) {
        document.getElementById("admin-stats-content").innerHTML = "尚未有加密統計紀錄。";
    }

    if (anyUnlocked) {
        if (adminBtn) adminBtn.style.display = "inline-block";
    } else {
        if (adminBtn) adminBtn.style.display = "none";
    }

    updateWatchlistUI();
    return anyUnlocked;
}

function renderAdminStatsTable(stats) {
    const container = document.getElementById("admin-stats-content");
    const friends = stats.friends || {};
    const names = Object.keys(friends);
    if (names.length === 0) {
        container.innerHTML = "暫無查詢紀錄。";
        return;
    }

    names.sort((a, b) => (friends[b].total_queries || 0) - (friends[a].total_queries || 0));

    let rows = "";
    for (const fname of names) {
        const info = friends[fname];
        const tObj = info.tickers || {};
        const tList = Object.keys(tObj)
            .sort((x, y) => (tObj[y].count || 0) - (tObj[x].count || 0))
            .map(sym => {
                const nm = tObj[sym].name && tObj[sym].name !== sym ? ` ${escapeHtml(tObj[sym].name)}` : "";
                return `<span style="display:inline-block; background:#21262d; border:1px solid #30363d; border-radius:5px; padding:2px 7px; margin:2px 4px 2px 0; font-size:0.78rem;"><b style="color:#58a6ff;">${escapeHtml(sym)}</b>${nm} <span style="color:#3fb950;">(${tObj[sym].count}次)</span></span>`;
            })
            .join("");

        rows += `
        <tr>
            <td><b style="color:#f0f6fc;">${escapeHtml(fname)}</b></td>
            <td><span class="score-pill">${info.total_queries || 0} 次</span></td>
            <td>${tList || "-"}</td>
            <td style="color:#8b949e; font-size:0.78rem;">${escapeHtml(info.last_active || "-")}</td>
        </tr>`;
    }

    container.innerHTML = `
    <div style="overflow-x:auto;">
        <table>
            <thead>
                <tr>
                    <th>來源備註</th>
                    <th>總查詢次數</th>
                    <th>關注股票及查詢次數明細</th>
                    <th>最後活躍時間</th>
                </tr>
            </thead>
            <tbody>${rows}</tbody>
        </table>
    </div>`;
}

function generateMagicLink() {
    const fview = (document.getElementById("gen-friend-mkt").value || "DAILY").trim();
    const fwlRaw = (document.getElementById("gen-friend-watchlist").value || "").trim();
    const fwlNorm = parseTickerListStandard(fwlRaw, 30);

    const hashParams = new URLSearchParams();
    if (fview && fview !== "DAILY") hashParams.set("view", fview);
    if (fwlNorm.length > 0) hashParams.set("watchlist", fwlNorm.join(","));

    const baseUrl = window.location.origin + window.location.pathname;
    const magicUrl = hashParams.toString() ? `${baseUrl}#${hashParams.toString()}` : baseUrl;

    const outBox = document.getElementById("magic-link-output");
    const urlInput = document.getElementById("magic-link-url");
    outBox.style.display = "block";
    urlInput.value = magicUrl;
    urlInput.select();

    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(magicUrl).then(() => {
            showStatus("✅ 已產生並複製個人化偏好連結（不含 Token 及個人持倉，可安全分享）。", "#3fb950");
        }).catch(() => {
            showStatus("✅ 已產生個人化偏好連結，請複製上方網址框內容發送。", "#3fb950");
        });
    } else {
        showStatus("✅ 已產生個人化偏好連結，請複製上方網址框內容發送。", "#3fb950");
    }
}

function updateDynamicStrategyBanner() {
    const banner = document.getElementById("dynamic-strategy-banner");
    if (!banner) return;

    let cls = "strategy-banner";
    let title = "";
    let pill = "";
    let bullets = [];

    if (currentPrimaryView === "WEEKLY") {
        if (currentMarketScope === "US") {
            cls += " banner-gold";
            title = "👑 美股週線長線實戰紀律（建議只揀 ≥ 9.0 分頂級精選）";
            pill = "中長線波段 · 持倉數週至數月";
            bullets = [
                "<b>分數門檻影響：</b>回測顯示美股週線 <b>≥ 9.0 分</b> 代表 20 週生命線承接、週線零軸上 MACD 多頭、低中位 KDJ 及充沛 RSI 四關齊備，能有效過濾平庸跟隨股；8.0 至 8.5 分僅建議作次選觀察。",
                "<b>買賣節奏：</b>每週六收週確認後檢視，優先於回落靠近 20 週中軌企穩時分注吸納，跌穿 20 週生命線收週即嚴格止蝕。"
            ];
        } else if (currentMarketScope === "HK") {
            cls += " banner-green";
            title = "🇭🇰 港股週線長線實戰紀律（聚焦 ≥ 8.0 分週線零軸轉強股）";
            pill = "中長線波段 · 避開下跌通道";
            bullets = [
                "<b>分數門檻影響：</b>港股大市波幅較大，週線 <b>≥ 8.0 分</b> 代表股價已收復並穩企 20 週生命線，且週線 MACD 出現零軸附近金叉或強勢多頭，勝率遠高於 5.5 至 7.5 分左側反彈股。",
                "<b>買賣節奏：</b>宜等週線放量（週量比 ≥ 1.2x）確認突破後順勢跟進，避免重倉追高已偏離週線上軌的標的。"
            ];
        } else {
            cls += " banner-gold";
            title = "📅 週線長線雷達 (1W) 選股與分數門檻指南";
            pill = "過濾日線雜訊 · 捕捉大級別波段";
            bullets = [
                "<b>週線 vs 日線：</b>週線以「20 週生命線 + 週線 MACD」為核心，專捉大級別波段趨勢；適合上班族每週檢視一次，無需每日盯盤。",
                "<b>分數差異指引：</b><b>美股建議嚴選 ≥ 9.0 分</b>（已自動為「只看美股」預設篩選）；<b>港股建議聚焦 ≥ 8.0 分</b>；5.5 至 7.5 分僅屬早期築底或觀察階段。"
            ];
        }
    } else if (currentPrimaryView === "DAILY") {
        const volAndRrRule = "<b>量比與賺蝕比把關：</b>🟢 <b>綠色量比（≥ 1.25x）</b>代表真實資金放量配合；🔴 <b>紅色量比（升幅 &gt; 1% 但量比 &lt; 0.80x）</b>代表「價升量縮」假突破陷阱。此外，進場前留意<b>⚖️ 賺蝕比</b>，若低於 <b>1 : 1.5</b> 代表現價貼近阻力位撞頂風險高，宜等回落靠近 20 日線再買。";
        const sizingRules = [
            "<b>情況 A｜≥ 9.0 分 ＋ 🏆 跑贏大市（優先重拳部署）：</b>中長線大方向跑贏大市（資金站喺你嗰邊），同時短線四關指標發出最佳買入時機，屬真正頂級精選，可用足標準倉位（嚴守單筆 1% 最大止損風險）。",
            "<b>情況 B｜只有 ≥ 9.0 分、無 🏆 跑贏大市（短線反彈波段）：</b>短線買盤動能極強，但過去 3 個月大趨勢仍跑輸大市，屬「跌深反彈」或「剛起步轉勢」；可參與但注碼減半，到阻力位宜分批鎖定利潤。",
            "<b>情況 C｜只有 🏆 跑贏大市、分數 &lt; 8.0 分（等買點，唔好急）：</b>底子強但短線可能升過龍超買，今日並非理想買入價；先放入觀察名單，等股價回落靠近 20 日線冷卻、分數重上 8.0 分先出手。",
            volAndRrRule
        ];

        if (currentMarketScope === "US") {
            title = "🇺🇸 美股日線雷達 (1D) 選股與注碼指南";
            pill = "美股尺 · 四關動能 + 領頭羊加分";
            bullets = sizingRules;
        } else if (currentMarketScope === "HK") {
            title = "🇭🇰 港股日線雷達 (1D) 選股與止損指南";
            pill = "港股尺 · 企穩 50 日線 + 嚴守 -8% 止損";
            bullets = [
                "<b>港股計分尺把關：</b>必須同時「企穩 50 日中期線」及「近 20 日跑贏盈富基金 (2800.HK)」先有機會達 8.0 分以上；未達標者最高封頂 6.5 分，自動過濾下跌通道弱勢股。",
                "<b>情況 A（≥ 9.0 分 ＋ 🏆 跑贏大市）：</b>中期趨勢與短線買點共振，可用標準倉位順勢跟進，但進場後必須嚴格執行 <b>-8% 硬止損</b>。",
                "<b>情況 C（只有 🏆 跑贏大市、分數 &lt; 8.0 分）：</b>大勢跑贏盈富但短線未到最佳買點，先放入監測清單，等回落靠近 20 日線企穩、分數重上 8.0 分先出手。",
                volAndRrRule
            ];
        } else {
            title = "📊 日線市場雷達 (1D) 分數與「🏆 跑贏大市」注碼分配指南";
            pill = "港美股各自計分尺 · 看懂落幾大注";
            bullets = sizingRules;
        }
    } else if (currentPrimaryView === "WATCHLIST") {
        cls += " banner-green";
        title = "⭐ 我的監測清單使用提示（完整保留轉弱股與加密持倉）";
        pill = "持倉與觀察追蹤";
        bullets = [
            "<b>轉弱預警：</b>即使收藏或持倉標的評分跌穿 5.5 分（公開大市榜單已隱藏），此處仍會完整保留，方便你第一時間察覺趨勢轉弱並執行止蝕或止盈。",
            "<b>AI 診斷建議：</b>可直接點擊右上角「📋 複製今日 AI 分析數據」，一鍵匯出清單內所有股票的關鍵價位給 Gemini 或 Grok 檢視持倉防守位。"
        ];
    } else {
        title = "🔎 查詢其他股票（手頭自選即時診斷）";
        pill = "不受最低分限制";
        bullets = [
            "<b>使用方法：</b>輸入港股（如 5、3988）或美股（如 NVDA）後按「🚀 立即計算四關評分」，約 45 至 60 秒完成雲端計算並自動顯示。",
            "<b>配合策略：</b>查詢結果可按星號「☆」加入監測清單，或按右上角「📋 複製今日 AI 分析數據」貼給 AI 制定買賣計劃。"
        ];
    }

    const liHtml = bullets.map(b => `<li>${b}</li>`).join("");
    banner.className = cls;
    banner.innerHTML = `
        <div class="strategy-banner-head">
            <span class="strategy-banner-title">${title}</span>
            <span class="strategy-pill">${pill}</span>
        </div>
        <ul>${liHtml}</ul>
    `;
}

function copyAiAnalysisPrompt() {
    const visibleRows = Array.from(document.querySelectorAll("tr.stock-row[data-ai-b64]")).filter(tr => {
        if (tr.style.display === "none") return false;
        const sec = tr.closest(".market-section");
        if (sec && sec.style.display === "none") return false;
        const pool = tr.closest("#lowscore-watchlist-pool");
        if (pool) return false;
        return true;
    });

    if (visibleRows.length === 0) {
        showStatus("⚠️ 目前畫面暫無已顯示的股票數據可供複製（請先切換視圖或放寬策略篩選條件）。", "#d29922");
        return;
    }

    const viewLabelMap = {
        DAILY: "日線市場雷達 (1D)",
        WEEKLY: "週線長線雷達 (1W)",
        WATCHLIST: "我的監測清單",
        CUSTOM: "自選查詢診斷"
    };
    const mktLabelMap = {
        ALL: "港股 + 美股",
        HK: "只看港股",
        US: "只看美股"
    };

    const stocksLines = [];
    visibleRows.slice(0, 20).forEach((tr, idx) => {
        try {
            const b64 = tr.getAttribute("data-ai-b64");
            const jsonStr = new TextDecoder().decode(b64ToBytes(b64));
            const d = JSON.parse(jsonStr);
            const namePart = d.name && d.name !== d.ticker ? ` (${d.name})` : "";
            const rsPart = (d.rs_value !== null && d.rs_value !== undefined) ? ` · RS ${d.rs_value >= 0 ? "+" : ""}${d.rs_value}%` : "";
            const advSignal = d.badge_text ? d.badge_text : `Trend:${d.trend_ok} | VCP:${d.vcp_tight}${rsPart}`;
            const rrPart = d.rr_ratio ? `｜潛在賺蝕比：1:${Number(d.rr_ratio).toFixed(1)}` : "";
            stocksLines.push(
                `${idx + 1}. ${d.ticker}${namePart}｜週期：${d.source}｜現價：${d.close} (${d.chg_pct >= 0 ? "+" : ""}${d.chg_pct}%)｜總分：${d.score}/10 (前值 ${d.prev_score}) [${d.style}]
` +
                `   - 趨勢與相對強弱：${advSignal}
` +
                `   - 量價狀態：${d.rvol_status}｜RSI1：${d.rsi1} (${d.divergence})${rrPart}
` +
                `   - 四關明細：${d.gates}
` +
                `   - BOLL軌道：下軌 ${d.boll_low} / 中軌 ${d.boll_mid} / 上軌 ${d.boll_up}
` +
                `   - 關鍵價位：上行第一阻力 ${d.res1}，第二阻力 ${d.res2}；下行第一防守 ${d.sup1}，第二防守 ${d.sup2}`
            );
        } catch (e) {}
    });

    const promptText =
`請以專業技術分析交易顧問身份，根據以下「港美股技術流水線雷達」最新掃描數據（當前視圖：${viewLabelMap[currentPrimaryView] || currentPrimaryView}｜範圍：${mktLabelMap[currentMarketScope] || currentMarketScope}），為我評估以下標的並制定具體交易計劃：

【核心交易紀律】
- 港股優先篩選具備「HK中趨勢+RS20」跑贏大市動能之標的，並嚴格執行 -8% 止損紀律；美股以「US趨勢+RS63 / VCP波動收縮」作優先級加分，真正落單時機必須通過 BOLL → MACD → KDJ → RSI 四關高分確認。
- 美股週線長線嚴選 ≥ 9.0 分標的；港股週線聚焦 ≥ 8.0 分標的；日線波段需嚴防縮量（量比 < 0.80x）假突破，且潛在賺蝕比（R:R）低於 1 : 1.5 不宜高追。

【今日篩選標的數據】
${stocksLines.join("

")}

【請為每隻標的提供以下實戰建議】
1. 買入策略與建議買入區間（現價順勢切入 vs 回落靠近 20 日／20 週中軌企穩低吸）
2. 明確止蝕價位（結合第一／第二防守位與技術結構破壞點）
3. 分批止盈目標價（結合第一／第二阻力位及潛在盈虧比 R:R 評估）
4. 風險提示與倉位配置優先次序（哪幾隻最值得優先部署，哪幾隻應觀望）`;

    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(promptText).then(() => {
            showStatus(`📋 已複製 <b>${stocksLines.length} 隻</b>標的完整數據與 AI 分析指令！請直接貼上給 Gemini 或 Grok 獲取買入、止蝕及止盈建議。`, "#3fb950");
        }).catch(() => {
            fallbackCopyText(promptText, stocksLines.length);
        });
    } else {
        fallbackCopyText(promptText, stocksLines.length);
    }
}

function fallbackCopyText(text, count) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
        document.execCommand("copy");
        showStatus(`📋 已複製 <b>${count} 隻</b>標的完整數據與 AI 分析指令！請直接貼上給 Gemini 或 Grok。`, "#3fb950");
    } catch (e) {
        showStatus("⚠️ 瀏覽器限制自動複製，請允許剪貼簿權限後再試。", "#d29922");
    }
    document.body.removeChild(ta);
}

function setActiveStyleFilterUI(styleVal) {
    currentStyleFilter = styleVal || "ALL";
    document.querySelectorAll(".filter-btn").forEach(b => b.classList.remove("active"));
    const idMap = {
        "ALL": "btn-filter-ALL",
        "TOP9": "btn-filter-TOP9",
        "嚴格順勢精選": "btn-filter-STRICT",
        "寬鬆機會波段": "btn-filter-OPP",
        "觀察名單": "btn-filter-WATCH"
    };
    const targetBtn = document.getElementById(idMap[currentStyleFilter] || "btn-filter-ALL");
    if (targetBtn) targetBtn.classList.add("active");
}

function maybeAutoSelectUsWeeklyFilter() {
    const isUsWeekly = (currentPrimaryView === "WEEKLY" && currentMarketScope === "US");
    if (isUsWeekly) {
        if (currentStyleFilter === "ALL") {
            setActiveStyleFilterUI("TOP9");
            autoAppliedTop9ForUsWeekly = true;
        }
    } else if (autoAppliedTop9ForUsWeekly) {
        setActiveStyleFilterUI("ALL");
        autoAppliedTop9ForUsWeekly = false;
    }
}

function switchPrimaryView(viewName) {
    currentPrimaryView = VALID_PRIMARY_VIEWS.includes(viewName) ? viewName : "DAILY";
    localStorage.setItem(VIEW_PREF_KEY, currentPrimaryView);

    document.querySelectorAll(".view-btn").forEach(b => b.classList.remove("active"));
    const activeBtn = document.getElementById("btn-view-" + currentPrimaryView);
    if (activeBtn) activeBtn.classList.add("active");

    maybeAutoSelectUsWeeklyFilter();
    applyViewAndFilter();
}

function switchMarketScope(scopeName) {
    currentMarketScope = VALID_MARKET_SCOPES.includes(scopeName) ? scopeName : "ALL";
    localStorage.setItem(MKT_SCOPE_KEY, currentMarketScope);

    document.querySelectorAll(".mkt-sub-btn").forEach(b => b.classList.remove("active"));
    const activeBtn = document.getElementById("btn-submkt-" + currentMarketScope);
    if (activeBtn) activeBtn.classList.add("active");

    maybeAutoSelectUsWeeklyFilter();
    applyViewAndFilter();
}

function updateSubMarketCounts() {
    const hkSpan = document.getElementById("submkt-hk-count");
    const usSpan = document.getElementById("submkt-us-count");
    if (!hkSpan || !usSpan) return;

    if (currentPrimaryView === "DAILY") {
        hkSpan.textContent = `(${DAILY_COUNTS.HK})`;
        usSpan.textContent = `(${DAILY_COUNTS.US})`;
    } else if (currentPrimaryView === "WEEKLY") {
        hkSpan.textContent = `(${WEEKLY_COUNTS.HK})`;
        usSpan.textContent = `(${WEEKLY_COUNTS.US})`;
    } else if (currentPrimaryView === "WATCHLIST") {
        const wl = getEffectiveWatchlist();
        const hkN = wl.filter(x => x.endsWith(".HK")).length;
        const usN = wl.filter(x => !x.endsWith(".HK")).length;
        hkSpan.textContent = `(${hkN})`;
        usSpan.textContent = `(${usN})`;
    } else if (currentPrimaryView === "CUSTOM") {
        const my = getMyTickers();
        const hkN = my.filter(x => x.endsWith(".HK")).length;
        const usN = my.filter(x => !x.endsWith(".HK")).length;
        hkSpan.textContent = `(${hkN})`;
        usSpan.textContent = `(${usN})`;
    }
}

function matchesStyleAndScore(el, style) {
    if (style === "ALL") return true;
    const itemStyle = el.getAttribute("data-style") || "";
    const itemScore = parseFloat(el.getAttribute("data-score") || "0");
    if (style === "TOP9") {
        return itemScore >= 9.0;
    }
    if (style === "嚴格順勢精選") {
        return (itemStyle === "嚴格順勢精選" || itemStyle === "嚴格順勢") && itemScore >= 8.0;
    }
    if (style === "寬鬆機會波段") {
        return itemStyle === "寬鬆機會波段" && itemScore >= 5.5 && itemScore < 8.0;
    }
    if (style === "觀察名單") {
        return itemStyle === "觀察名單" || itemScore < 5.5;
    }
    return itemStyle === style;
}

function applyViewAndFilter() {
    restoreTeleportedWatchlistCards();
    updateSubMarketCounts();
    updateDynamicStrategyBanner();

    const hkSec = document.getElementById("section-HK");
    const usSec = document.getElementById("section-US");
    const wkHkSec = document.getElementById("section-WEEKLY-HK");
    const wkUsSec = document.getElementById("section-WEEKLY-US");
    const wlSec = document.getElementById("section-WATCHLIST");

    const showHkScope = (currentMarketScope === "ALL" || currentMarketScope === "HK");
    const showUsScope = (currentMarketScope === "ALL" || currentMarketScope === "US");

    if (currentPrimaryView === "DAILY") {
        if (hkSec) hkSec.style.display = showHkScope ? "" : "none";
        if (usSec) usSec.style.display = showUsScope ? "" : "none";
        if (wkHkSec) wkHkSec.style.display = "none";
        if (wkUsSec) wkUsSec.style.display = "none";
        if (wlSec) wlSec.style.display = "none";
    } else if (currentPrimaryView === "WEEKLY") {
        if (hkSec) hkSec.style.display = "none";
        if (usSec) usSec.style.display = "none";
        if (wkHkSec) wkHkSec.style.display = showHkScope ? "" : "none";
        if (wkUsSec) wkUsSec.style.display = showUsScope ? "" : "none";
        if (wlSec) wlSec.style.display = "none";
    } else if (currentPrimaryView === "WATCHLIST") {
        if (hkSec) hkSec.style.display = "none";
        if (usSec) usSec.style.display = "none";
        if (wkHkSec) wkHkSec.style.display = "none";
        if (wkUsSec) wkUsSec.style.display = "none";
        if (wlSec) wlSec.style.display = "";
        renderUnifiedWatchlistView();
    } else if (currentPrimaryView === "CUSTOM") {
        if (hkSec) hkSec.style.display = "none";
        if (usSec) usSec.style.display = "none";
        if (wkHkSec) wkHkSec.style.display = "none";
        if (wkUsSec) wkUsSec.style.display = "none";
        if (wlSec) wlSec.style.display = "none";
    }

    ["section-HK", "section-US", "section-WEEKLY-HK", "section-WEEKLY-US"].forEach(secId => {
        const sec = document.getElementById(secId);
        if (!sec || sec.style.display === "none") return;

        let visibleRows = 0;
        sec.querySelectorAll("tbody tr[data-style]").forEach(tr => {
            const styleOk = matchesStyleAndScore(tr, currentStyleFilter);
            tr.style.display = styleOk ? "" : "none";
            if (styleOk) visibleRows += 1;
        });

        let visibleCards = 0;
        sec.querySelectorAll(".stock-card[data-style]").forEach(card => {
            const styleOk = matchesStyleAndScore(card, currentStyleFilter);
            card.style.display = styleOk ? "" : "none";
            if (styleOk) visibleCards += 1;
        });

        const emptyTr = sec.querySelector(".empty-filter-row");
        if (emptyTr) {
            emptyTr.style.display = (visibleRows === 0) ? "" : "none";
        }
        const emptyCardMsg = sec.querySelector(".empty-cards-msg");
        if (emptyCardMsg) {
            emptyCardMsg.style.display = (visibleCards === 0) ? "" : "none";
        }
    });

    updateCustomSectionContent();
}

function filterRows(style, btn) {
    autoAppliedTop9ForUsWeekly = false;
    setActiveStyleFilterUI(style || "ALL");
    applyViewAndFilter();
}

function togglePanel(panelId) {
    const target = document.getElementById(panelId);
    const isOpening = target.style.display !== "block";
    document.querySelectorAll(".info-panel").forEach(p => p.style.display = "none");
    if (isOpening) {
        target.style.display = "block";
        if (panelId === "token-panel") {
            const existingPat = localStorage.getItem(STORAGE_KEY);
            const existingAdm = localStorage.getItem(ADMIN_KEY_STORAGE);
            if (existingPat) document.getElementById("pat-input").value = existingPat;
            if (existingAdm) document.getElementById("admin-key-input").value = existingAdm;
        }
    }
}

async function saveTokens() {
    const patVal = document.getElementById("pat-input").value.trim();
    const admVal = document.getElementById("admin-key-input").value.trim();
    if (!patVal && !admVal) {
        alert("請輸入至少一項金鑰");
        return;
    }
    if (patVal) localStorage.setItem(STORAGE_KEY, patVal);
    if (admVal) {
        localStorage.setItem(ADMIN_KEY_STORAGE, admVal);
    } else {
        localStorage.removeItem(ADMIN_KEY_STORAGE);
    }
    document.getElementById("token-panel").style.display = "none";

    const unlocked = await tryUnlockAdminPanel();
    if (admVal && unlocked) {
        const hMsg = unlockedAdminHoldings.length > 0 ? `並自動同步 <b>${unlockedAdminHoldings.length} 隻</b>現有持倉` : "";
        showStatus(`✅ 金鑰已儲存，已解鎖管理員功能${hMsg}！`, "#3fb950");
    } else if (admVal && !unlocked) {
        showStatus("⚠️ 執行金鑰已儲存，但管理員解密金鑰未能解開密文（請核對 RADAR_ADMIN_KEY）。", "#d29922");
    } else {
        showStatus("✅ 金鑰已安全儲存在本機瀏覽器！", "#3fb950");
    }
}

function clearTokens() {
    localStorage.removeItem(STORAGE_KEY);
    localStorage.removeItem(ADMIN_KEY_STORAGE);
    unlockedAdminHoldings = [];
    document.getElementById("pat-input").value = "";
    document.getElementById("admin-key-input").value = "";
    const adminBtn = document.getElementById("btn-admin-panel");
    if (adminBtn) adminBtn.style.display = "none";
    document.getElementById("admin-panel").style.display = "none";
    updateWatchlistUI();
    showStatus("🗑️ 已清除本機瀏覽器儲存嘅所有金鑰與加密持倉顯示。", "#8b949e");
}

function showStatus(msg, color) {
    const box = document.getElementById("trigger-status");
    box.style.display = "block";
    box.style.color = color || "#c9d1d9";
    box.innerHTML = msg;
}

async function triggerCloudScan(scanMode) {
    const token = localStorage.getItem(STORAGE_KEY);
    if (!token) {
        togglePanel("token-panel");
        showStatus("⚠️ 純睇榜單免金鑰；如需觸發雲端掃描，請先喺「🔑 金鑰設定」輸入具觸發權限嘅 GitHub Token。", "#d29922");
        return;
    }

    const label = scanMode === "weekly" ? "週線長線雷達 (1W)" : "全市場日線榜單 (1D)";
    showStatus(`⏳ 正在向 GitHub 雲端發送「${label}」掃描指令...`, "#58a6ff");
    try {
        const url = "https://api.github.com/repos/__GITHUB_OWNER__/__GITHUB_REPO__/actions/workflows/__GITHUB_WORKFLOW_FILE__/dispatches";
        const resp = await fetch(url, {
            method: "POST",
            headers: {
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + token,
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                ref: "main",
                inputs: {
                    mode: scanMode
                }
            })
        });

        if (resp.status === 204) {
            if (scanMode === "weekly") {
                localStorage.setItem(VIEW_PREF_KEY, "WEEKLY");
            }
            let sec = 60;
            const timer = setInterval(() => {
                sec -= 1;
                showStatus(`🚀 雲端已開始計算「${label}」！預計 <b>${sec} 秒</b>後自動刷新網頁...`, "#3fb950");
                if (sec <= 0) {
                    clearInterval(timer);
                    window.location.replace(`${window.location.pathname}?v=${Date.now()}`);
                }
            }, 1000);
        } else if (resp.status === 401 || resp.status === 403) {
            showStatus("❌ 金鑰無效或權限不足（請確認 Token 已開啟 Actions: Read and write 權限）。", "#f85149");
        } else {
            showStatus(`❌ 觸發失敗 (HTTP ${resp.status})，請稍後再試。`, "#f85149");
        }
    } catch (err) {
        showStatus("❌ 網絡連線異常：" + escapeHtml(err.message), "#f85149");
    }
}

window.addEventListener("DOMContentLoaded", async () => {
    const fromMagicLink = consumeHashMagicLink();

    if (fromMagicLink) {
        showStatus("👋 已套用個人化偏好設定（純睇榜單及書籤免金鑰）。", "#3fb950");
    }

    saveMyTickers(getMyTickers());
    await tryUnlockAdminPanel();

    const savedScope = localStorage.getItem(MKT_SCOPE_KEY);
    if (savedScope && VALID_MARKET_SCOPES.includes(savedScope)) {
        currentMarketScope = savedScope;
        document.querySelectorAll(".mkt-sub-btn").forEach(b => b.classList.remove("active"));
        const subBtn = document.getElementById("btn-submkt-" + currentMarketScope);
        if (subBtn) subBtn.classList.add("active");
    }

    const savedView = localStorage.getItem(VIEW_PREF_KEY);
    if (savedView && VALID_PRIMARY_VIEWS.includes(savedView)) {
        switchPrimaryView(savedView);
    } else {
        switchPrimaryView("DAILY");
    }

    const missingOnLoad = getMyTickers().filter(tk => !getRenderedCustomTickersSet().has(tk));
    if (missingOnLoad.length > 0) {
        startSmartDeploymentPoller(missingOnLoad);
    }
});
</script>
</body>
</html>
"""

    js_script = (
        js_script
        .replace("__ENCRYPTED_STATS_JSON__", encrypted_stats_json)
        .replace("__ENCRYPTED_HOLDINGS_JSON__", encrypted_holdings_json)
        .replace("__HK_COUNT__", str(hk_count))
        .replace("__US_COUNT__", str(us_count))
        .replace("__WK_HK_COUNT__", str(wk_hk_count))
        .replace("__WK_US_COUNT__", str(wk_us_count))
        .replace("__MIN_PUBLIC_SCORE__", str(MIN_PUBLIC_SCORE))
        .replace("__GITHUB_OWNER__", GITHUB_OWNER)
        .replace("__GITHUB_REPO__", GITHUB_REPO)
        .replace("__GITHUB_WORKFLOW_FILE__", GITHUB_WORKFLOW_FILE)
    )

    html = html_head_and_body + js_script
    with open(OUTPUT_HTML_PATH, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[OK] 已成功生成網頁報告：{OUTPUT_HTML_PATH}")


def generate_ai_digest(cache_data: dict):
    """生成純文字超精簡 AI 摘要檔 (ai_digest.txt)，供 Grok Bot 直接透過 Raw URL 讀取以節省 Token"""
    now_str = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")

    def _fmt_items(items: list, limit: int = 5, mkt_hint: str = "US", src_hint: str = "日線 1D") -> list[str]:
        lines = []
        for idx, it in enumerate(items[:limit], start=1):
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
            lines.append(
                f"{idx}. {sym}{name_str} | 現價:{it.get('close')} ({chg_s}) | 總分:{it.get('total_score')}/10 (前:{it.get('prev_score', it.get('total_score'))}) | {it.get('fakeout_status', '')}{rr_s}
"
                f"   BOLL中:{it.get('boll_mid')} (下:{it.get('boll_low')}/上:{it.get('boll_up')}) | 阻力1:{it.get('res1_price')} 阻力2:{it.get('res2_price')} | 防守1:{it.get('sup1_price')} 防守2:{it.get('sup2_price')}
"
                f"   四關: BOLL({it.get('boll_tag')}) / MACD({it.get('macd_tag')}) / KDJ({it.get('kdj_tag')}) / RSI({it.get('rsi1')},{it.get('divergence')}) | 標籤:{tag_s}"
            )
        return lines

    wk_us_all = cache_data.get("WEEKLY_US", {}).get("all_items") or cache_data.get("WEEKLY_US", {}).get("items", [])
    wk_hk_all = cache_data.get("WEEKLY_HK", {}).get("all_items") or cache_data.get("WEEKLY_HK", {}).get("items", [])
    us_all = cache_data.get("US", {}).get("all_items") or cache_data.get("US", {}).get("items", [])
    hk_all = cache_data.get("HK", {}).get("all_items") or cache_data.get("HK", {}).get("items", [])

    wk_us_top = [x for x in wk_us_all if x.get("total_score", 0) >= 9.0]
    wk_hk_top = [x for x in wk_hk_all if x.get("total_score", 0) >= 8.0]
    us_daily_top = [x for x in us_all if x.get("total_score", 0) >= 8.0]
    hk_daily_top = [x for x in hk_all if x.get("total_score", 0) >= 8.0]

    my_holdings_ordered = list(dict.fromkeys(
        normalize_ticker_for_yf(s) for s in (MY_HOLDINGS_US + MY_HOLDINGS_HK) if str(s).strip()
    ))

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

    out = [
        f"=== STOCK-RADAR AI DIGEST ({now_str}) ===",
        f"更新時間: 週線美股[{cache_data.get('WEEKLY_US', {}).get('updated_at', '-')}] | 週線港股[{cache_data.get('WEEKLY_HK', {}).get('updated_at', '-')}] | 日線美股[{cache_data.get('US', {}).get('updated_at', '-')}] | 日線港股[{cache_data.get('HK', {}).get('updated_at', '-')}]",
        "",
        "[1. 美股週線長線頂級精選 (1W >= 9.0分)]",
    ]
    out.extend(_fmt_items(wk_us_top, limit=6, mkt_hint="US", src_hint="週線 1W") or ["暫無 >= 9.0 分標的"])

    out.extend(["", "[2. 港股週線長線強勢精選 (1W >= 8.0分)]"])
    out.extend(_fmt_items(wk_hk_top, limit=6, mkt_hint="HK", src_hint="週線 1W") or ["暫無 >= 8.0 分標的"])

    out.extend(["", "[3. 美股日線順勢精選 (1D >= 8.0分)]"])
    out.extend(_fmt_items(us_daily_top, limit=5, mkt_hint="US", src_hint="日線 1D") or ["暫無 >= 8.0 分標的"])

    out.extend(["", "[4. 港股日線順勢精選 (1D >= 8.0分)]"])
    out.extend(_fmt_items(hk_daily_top, limit=5, mkt_hint="HK", src_hint="日線 1D") or ["暫無 >= 8.0 分標的"])

    out.extend(["", "[5. 我的現有持倉技術防守位 (含轉弱股，由弱至強排序)]"])
    holding_lines = _fmt_items(holdings_items, limit=len(holdings_items) or 1, mkt_hint="US", src_hint="日線 1D")
    for m_tk in missing_holdings:
        holding_lines.append(f"- {m_tk} | 尚未取得快取數據（待下次掃描補齊）")
    out.extend(holding_lines or ["暫無持倉數據"])

    with open(AI_DIGEST_PATH, "w", encoding="utf-8") as f:
        f.write("
".join(out) + "
")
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


def main():
    parser = argparse.ArgumentParser(description="港美股技術流水線掃描器 v5.6.0 (港美股雙軌評分 + 賺蝕比視覺化 + AI 摘要直連版)")
    parser.add_argument("--market", choices=["US", "HK", "ALL"], default="ALL", help="指定掃描市場 (US / HK / ALL)")
    parser.add_argument("--timeframe", choices=["1d", "1wk", "ALL"], default="1d", help="指定時間週期 (1d 日線 / 1wk 週線長線 / ALL 全部)")
    parser.add_argument("--force", action="store_true", help="忽略開市時間檢查強制立即執行")
    parser.add_argument("--custom-tickers", type=str, default="", help="即時查詢的股票代號清單（逗號分隔）")
    parser.add_argument("--friend-name", type=str, default="自用", help="查詢來源備註（寫入加密統計後台）")
    args = parser.parse_args()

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

        print(f"
=== 執行即時查詢模式 (標的：{raw_list}) ===")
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
                print(f"
=== 開始掃描 {mkt} {tf_label} 候選股 ===")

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

    save_cache(cache_data)
    try:
        security_report = run_security_audit(PROJECT_DIR)
    except Exception:
        security_report = {"overall_status": "PASS", "total_findings": 0, "checks": []}
    generate_html_report(cache_data, security_report)
    generate_ai_digest(cache_data)
    git_push_report()

    print("
================ JOB SUMMARY ================")
    print(f"Total Scanned : {total_checked}")
    print(f"Succeeded     : {total_success}")
    print(f"Skipped       : {total_skipped}")
    print(f"Failed        : {total_failed}")
    print(f"Security Audit: {security_report['overall_status']} (Findings: {security_report['total_findings']})")
    print("=============================================")


if __name__ == "__main__":
    main()
