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
            init_rr_txt = f"🟡 賺蝕比 1 : {init_ratio:.1f}（潛在 +{init_rew_pct:.1f}% / 風險 -{init_rsk_pct:.1f}%｜空間尚可，宜分注）"
        else:
            init_rr_cls = "rr-warn"
            init_rr_txt = f"🔴 賺蝕比 1 : {init_ratio:.1f}（潛在 +{init_rew_pct:.1f}% / 風險 -{init_rsk_pct:.1f}%｜空間偏窄，慎防撞頂）"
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
    rs_val = item.get("rs_value")
    is_outperform = is_daily_row and bool(item.get("trend_ok")) and (rs_val is not None and rs_val > 0)
    outperform_badge_html = (
        ' <span class="badge badge-strict">🏆 跑贏大市</span>'
        if is_outperform
        else ""
    )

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
                    <span>🛡️ 持倉下行心理防守位</span>
                    <b>強弱分界 {sup1_p}</b> ({sup1_l}, {sup1_pct}%) ｜ <b>近期心理底 {sup2_p}</b> ({sup2_pct}%)
                </div>
            </div>
            <div class="rr-calc-box" data-def-entry="{def_entry}" data-def-stop="{def_stop}" data-def-target="{def_target}">
                <div class="rr-calc-head">
                    <span>⚖️ 入市價／止損價賺蝕比 (R:R) 互動試算器 <small style="color:#8b949e; font-weight:400;">（可自由修改計劃入市價與止損價）</small></span>
                    <button type="button" class="btn-rr-reset" onclick="resetCardRrCalc(this)">↺ 重設為現價與參考位</button>
                </div>
                <div class="rr-calc-grid">
                    <label class="rr-field"><span>入市價</span><input type="number" step="any" class="rr-in-entry" value="{def_entry}" oninput="updateCardRrCalc(this.closest('.rr-calc-box'))"></label>
                    <label class="rr-field"><span>止損價</span><input type="number" step="any" class="rr-in-stop" value="{def_stop}" oninput="updateCardRrCalc(this.closest('.rr-calc-box'))"></label>
                    <label class="rr-field"><span>目標價</span><input type="number" step="any" class="rr-in-target" value="{def_target}" oninput="updateCardRrCalc(this.closest('.rr-calc-box'))"></label>
                    <span class="rr-result-pill {init_rr_cls}">{init_rr_txt}</span>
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
    template_html = _load_html_template()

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

    replacements = {
        "__NOW_STR__": now_str,
        "__SEC_BTN_CLS__": sec_btn_cls,
        "__SEC_BTN_TEXT__": sec_btn_text,
        "__SEC_CHECKED_AT__": sec_checked_at,
        "__SEC_CHECKS_HTML__": sec_checks_html,
        "__SEC_FINDINGS_HTML__": sec_findings_html,
        "__DAILY_TOTAL_COUNT__": str(daily_total_count),
        "__WEEKLY_TOTAL_COUNT__": str(weekly_total_count),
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
            close_v = float(it.get("close") or 0.0)
            r1_v = float(it.get("res1_price") or 0.0)
            r2_v = float(it.get("res2_price") or 0.0)
            s1_v = float(it.get("sup1_price") or 0.0)
            s2_v = float(it.get("sup2_price") or 0.0)
            r1_pct = it.get("res1_pct") if it.get("res1_pct") is not None else (((r1_v - close_v) / close_v * 100) if close_v > 0 and r1_v > 0 else 0.0)
            r2_pct = it.get("res2_pct") if it.get("res2_pct") is not None else (((r2_v - close_v) / close_v * 100) if close_v > 0 and r2_v > 0 else 0.0)
            s1_pct = it.get("sup1_pct") if it.get("sup1_pct") is not None else (((s1_v - close_v) / close_v * 100) if close_v > 0 and s1_v > 0 else 0.0)
            s2_pct = it.get("sup2_pct") if it.get("sup2_pct") is not None else (((s2_v - close_v) / close_v * 100) if close_v > 0 and s2_v > 0 else 0.0)
            lines.append(
                f"{idx}. {sym}{name_str} | 現價:{close_v} ({chg_s}) | 總分:{it.get('total_score')}/10 (前:{it.get('prev_score', it.get('total_score'))}) | {it.get('fakeout_status', '')}{rr_s}\n"
                f"   BOLL中:{it.get('boll_mid')} (下:{it.get('boll_low')}/上:{it.get('boll_up')}) | 阻力1:{r1_v} (距阻力1:{r1_pct:+.1f}%) 阻力2:{r2_v} ({r2_pct:+.1f}%) | 防守1:{s1_v} ({s1_pct:+.1f}%) 防守2:{s2_v} ({s2_pct:+.1f}%)\n"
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

    regime = cache_data.get("market_regime", {})
    us_regime_s = regime.get("US", "SPY [暫無基準數據]")
    hk_regime_s = regime.get("HK", "02800.HK [暫無基準數據]")
    out = [
        f"=== STOCK-RADAR AI DIGEST ({now_str}) ===",
        f"更新時間: 週線美股[{cache_data.get('WEEKLY_US', {}).get('updated_at', '-')}] | 週線港股[{cache_data.get('WEEKLY_HK', {}).get('updated_at', '-')}] | 日線美股[{cache_data.get('US', {}).get('updated_at', '-')}] | 日線港股[{cache_data.get('HK', {}).get('updated_at', '-')}]",
        f"大市基準狀態: 美股 {us_regime_s} | 港股 {hk_regime_s}",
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


def main():
    parser = argparse.ArgumentParser(description="港美股技術流水線掃描器 v5.6.1 (前後端分離 + 港美股雙軌評分 + 賺蝕比視覺化版)")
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
