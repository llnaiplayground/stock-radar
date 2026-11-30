# -*- coding: utf-8 -*-
"""
daily_scanner.py - 港美股技術流水線全自動掃描與互動網頁生成器 (v4.1 書籤監測清單 + 個人化連結安全分級版)
功能更新：
1. Bookmark 股票與「我的監測清單」：本機 localStorage (radar_watchlist_v1) 儲存標準化代號，榜單每行及查詢列旁一鍵 ☆/★ 收藏，不觸發 GitHub Actions
2. 市場顯示新增「⭐ 我的監測清單 (N)」：支援與右邊「策略篩選」疊加，空清單時顯示引導提示
3. 專屬連結安全分級：網址 # 錨點僅傳遞稱呼/預設市場/預設監測清單（不放 Token），純看榜單免金鑰；即時查詢需本機持有觸發權限 Token
4. 個人化隔離顯示：每位朋友打開網頁只見到港美股大市榜單 + 自己部機查詢過嘅股票與書籤，互不干擾
5. 端對端加密管理員後台：朋友查詢統計經 AES-256-GCM 加密寫入 scan_cache.json，輸入 RADAR_ADMIN_KEY 解鎖後台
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

from tradingview_screener import Query, col
from analyzer import (
    normalize_ticker_for_yf,
    resolve_stock_name,
    evaluate_stock,
    build_plotly_html_snippet,
)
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

# GitHub 公開倉庫設定 (用於網頁內一鍵觸發更新與朋友即時查詢，絕不存放任何私密 Token)
GITHUB_OWNER = "llnaiplayground"
GITHUB_REPO = "stock-radar"
GITHUB_WORKFLOW_FILE = "update_radar.yml"

# 強制納入掃描的自選觀察名單 (公開倉庫可見，請勿加入私密資訊)
CUSTOM_US_WATCHLIST = ["NVDA", "AAPL", "MSFT", "META", "AMZN", "TSLA", "MELI", "APP", "FIGS", "SNDK"]
CUSTOM_HK_WATCHLIST = ["0700.HK", "9988.HK", "1810.HK", "0992.HK", "3690.HK", "1211.HK", "0388.HK", "6869.HK"]

MAX_CANDIDATES_PER_MARKET = 25
TOP_CHARTS_TO_RENDER = 10
MAX_CUSTOM_CACHE_ITEMS = 60

AUTO_GIT_PUSH = True
RETRY_DELAY_SECONDS = 2
PBKDF2_ITERATIONS = 100_000


# ==========================================
# 端對端密碼學加密引擎 (AES-256-GCM + PBKDF2)
# ==========================================
def _derive_aes_key(admin_key: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=PBKDF2_ITERATIONS,
    )
    return kdf.derive(admin_key.encode("utf-8"))


def decrypt_friend_stats(encrypted_blob: dict, admin_key: str) -> dict:
    """使用 RADAR_ADMIN_KEY 解密既有朋友查詢統計；若無密文或首次建立則回傳空結構"""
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
        print(f"[WARN] 既有加密統計解密失敗（可能更換了 RADAR_ADMIN_KEY），將以新密鑰重新初始化：{e}")
    return default_stats


def encrypt_friend_stats(stats_data: dict, admin_key: str) -> dict:
    """使用 AES-256-GCM 將朋友查詢統計加密為亂碼密文"""
    if not admin_key:
        return {}
    if not HAS_CRYPTO:
        print("[WARN] 未安裝 cryptography 套件，為保障隱私已略過統計寫入。")
        return {}

    salt = os.urandom(16)
    iv = os.urandom(12)
    key = _derive_aes_key(admin_key, salt)
    aesgcm = AESGCM(key)
    plaintext = json.dumps(stats_data, ensure_ascii=False).encode("utf-8")
    ct = aesgcm.encrypt(iv, plaintext, None)
    return {
        "v": 1,
        "alg": "AES-256-GCM-PBKDF2",
        "iter": PBKDF2_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "iv": base64.b64encode(iv).decode("ascii"),
        "ct": base64.b64encode(ct).decode("ascii"),
    }


def record_friend_query_encrypted(cache_data: dict, friend_name: str, evaluated_items: list):
    """更新朋友關注統計並以端對端加密形式寫入 cache_data"""
    admin_key = os.environ.get("RADAR_ADMIN_KEY", "").strip()
    if not admin_key:
        print("[WARN] 未設定 RADAR_ADMIN_KEY Secret，為確保公開倉庫零洩漏，已略過統計紀錄。")
        return

    existing_blob = cache_data.get("encrypted_friend_stats", {})
    stats = decrypt_friend_stats(existing_blob, admin_key)

    clean_friend = (friend_name or "訪客").strip()[:30] or "訪客"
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
        print(f"[OK] 已將「{clean_friend}」的 {len(evaluated_items)} 隻股票查詢紀錄端對端加密。")


# ==========================================
# 股票代號智能標準化 (支援 5 / 0005.HK / NVDA)
# ==========================================
def parse_custom_ticker(raw_sym: str) -> tuple[str, str]:
    """將使用者輸入（如 '5', '0005.HK', 'nvda'）轉換為 (yf_ticker, market)"""
    s = raw_sym.strip().upper()
    if not s:
        return "", "US"

    if re.fullmatch(r"\d{1,5}", s):
        padded = s.zfill(4) if len(s) <= 4 else s
        return f"{padded}.HK", "HK"

    m_hk = re.fullmatch(r"(\d{1,5})\.HK", s)
    if m_hk:
        digits = m_hk.group(1)
        padded = digits.zfill(4) if len(digits) <= 4 else digits
        return f"{padded}.HK", "HK"

    yf_sym = normalize_ticker_for_yf(s)
    market = "HK" if yf_sym.endswith(".HK") else "US"
    return yf_sym, market


def should_run_now(market: str, force: bool = False) -> bool:
    """時間窗口過濾"""
    if force:
        return True

    if market == "HK":
        now_hk = datetime.now(ZoneInfo("Asia/Hong_Kong"))
        if now_hk.weekday() >= 5:
            print("[SKIP] 今日係週末，港股休市。")
            return False
        mins = now_hk.hour * 60 + now_hk.minute
        if 8 * 60 + 30 <= mins <= 16 * 60 + 30:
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


def screen_candidates_tv(market: str, name_cache: dict) -> list:
    """第一層漏斗：透過 TradingView Screener 1秒極速初篩，並同時解析股票名稱"""
    candidates = {}
    try:
        if market == "US":
            _, df = (
                Query()
                .set_markets("america")
                .select("name", "description", "close", "volume", "market_cap_basic", "RSI")
                .where(
                    col("market_cap_basic") >= 5_000_000_000,
                    col("volume") >= 1_000_000,
                    col("RSI").between(35, 68),
                )
                .order_by("market_cap_basic", ascending=False)
                .limit(MAX_CANDIDATES_PER_MARKET)
                .get_scanner_data()
            )
            for _, row in df.iterrows():
                yf_sym = normalize_ticker_for_yf(str(row["ticker"]))
                candidates[yf_sym] = resolve_stock_name(
                    yf_sym, market="US", raw_name=str(row.get("description", "")), name_cache=name_cache
                )

            for sym in CUSTOM_US_WATCHLIST:
                yf_sym = normalize_ticker_for_yf(sym)
                if yf_sym not in candidates:
                    candidates[yf_sym] = resolve_stock_name(yf_sym, market="US", name_cache=name_cache)

        elif market == "HK":
            _, df = (
                Query()
                .set_markets("hongkong")
                .select("name", "description", "close", "volume", "market_cap_basic", "RSI")
                .where(
                    col("market_cap_basic") >= 10_000_000_000,
                    col("volume") >= 1_000_000,
                    col("RSI").between(35, 68),
                )
                .order_by("market_cap_basic", ascending=False)
                .limit(MAX_CANDIDATES_PER_MARKET)
                .get_scanner_data()
            )
            for _, row in df.iterrows():
                yf_sym = normalize_ticker_for_yf(str(row["ticker"]))
                candidates[yf_sym] = resolve_stock_name(
                    yf_sym, market="HK", raw_name=str(row.get("description", "")), name_cache=name_cache
                )

            for sym in CUSTOM_HK_WATCHLIST:
                yf_sym = normalize_ticker_for_yf(sym)
                if yf_sym not in candidates:
                    candidates[yf_sym] = resolve_stock_name(yf_sym, market="HK", name_cache=name_cache)

    except Exception as e:
        print(f"[WARN] TradingView 初篩接口異常 ({e})，切換至預設觀察名單。")
        fallback = CUSTOM_US_WATCHLIST if market == "US" else CUSTOM_HK_WATCHLIST
        for sym in fallback:
            yf_sym = normalize_ticker_for_yf(sym)
            candidates[yf_sym] = resolve_stock_name(yf_sym, market=market, name_cache=name_cache)

    return list(candidates.items())


def load_cache() -> dict:
    if os.path.exists(CACHE_JSON_PATH):
        try:
            with open(CACHE_JSON_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                data.setdefault("name_cache", {})
                data.setdefault("CUSTOM", {})
                data.setdefault("encrypted_friend_stats", {})
                return data
        except Exception:
            pass
    return {
        "US": {"updated_at": "尚未掃描", "items": []},
        "HK": {"updated_at": "尚未掃描", "items": []},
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


def _render_single_row_and_card(
    idx_label: str,
    item: dict,
    mkt_key: str,
    name_cache: dict,
    chart_snippets: dict,
    hidden_by_default: bool = False,
) -> tuple[str, str]:
    """渲染單一表格列 (tr) 及詳細圖表卡片 (div)"""
    display_name = resolve_stock_name(
        item["ticker"], market=mkt_key, raw_name=item.get("name", ""), name_cache=name_cache
    )
    item["name"] = display_name

    chg_cls = "pos" if item["chg_pct"] >= 0 else "neg"
    chg_sign = "+" if item["chg_pct"] >= 0 else ""

    score_diff = item.get("score_diff", 0.0)
    if score_diff > 0:
        diff_html = f'<span class="diff-up">較上日 +{score_diff}</span>'
    elif score_diff < 0:
        diff_html = f'<span class="diff-down">較上日 {score_diff}</span>'
    else:
        diff_html = f'<span class="diff-flat">較上日持平 ({item.get("prev_score", item["total_score"])})</span>'

    session_badge = item.get("session_badge", "已收市確認")
    fakeout_status = item.get("fakeout_status", f"量比 {item.get('rvol', 1.0)}x")
    fakeout_cls = item.get("fakeout_cls", "vol-neutral")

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

    chart_html = chart_snippets.get(item["ticker"], "")
    anchor_prefix = "custom-chart-" if hidden_by_default else "chart-"
    anchor_id = f"{anchor_prefix}{item['ticker'].replace('.', '-')}"
    has_chart_btn = (
        f'<a href="#{anchor_id}" class="btn-chart">睇圖與詳解</a>'
        if chart_html
        else "-"
    )

    name_line = (
        f'<div class="stock-name">{display_name}</div>'
        if display_name and display_name != item["ticker"]
        else ""
    )
    card_title = (
        f"{idx_label} {item['ticker']} · {display_name}"
        if display_name and display_name != item["ticker"]
        else f"{idx_label} {item['ticker']}"
    )

    hide_attr = ' style="display:none;"' if hidden_by_default else ""
    custom_class = " my-custom-item" if hidden_by_default else ""
    ticker_escaped = item["ticker"].replace("'", "\\'")
    bm_btn_html = (
        f'<button type="button" class="btn-bookmark" data-bm-ticker="{item["ticker"]}" '
        f'title="加入／移除我的監測清單" onclick="toggleBookmark(\'{ticker_escaped}\')">☆</button>'
    )

    row_html = f"""
    <tr class="stock-row{custom_class}" data-ticker="{item['ticker']}" data-style="{item['style_label']}" data-score="{item['total_score']}"{hide_attr}>
        <td><strong>{idx_label}</strong></td>
        <td class="stock-id-cell">
            <div class="ticker-line">{bm_btn_html}<span class="ticker">{item['ticker']}</span></div>
            {name_line}
            <span class="session-pill">{session_badge}</span>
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
            <span class="vol-pill {fakeout_cls}">{fakeout_status}</span><br>
            <small>RSI1: {item['rsi1']}｜{item['divergence']}</small>
        </td>
        <td class="levels-cell">
            <div class="lvl-res">▲ 壓力: <b>{res1_p}</b> <small>({res1_l} +{res1_pct}%)</small> / 前頂 <b>{res2_p}</b> <small>(+{res2_pct}%)</small></div>
            <div class="lvl-sup">▼ 防守: <b>{sup1_p}</b> <small>({sup1_l} {sup1_pct}%)</small> / 心理底 <b>{sup2_p}</b> <small>({sup2_pct}%)</small></div>
        </td>
        <td class="gates-cell">
            <small>1.BOLL({item['boll_score']}/2): {item['boll_tag']}</small><br>
            <small>2.MACD({item['macd_score']}/3): {item['macd_tag']}</small><br>
            <small>3.KDJ({item['kdj_score']}/3): {item['kdj_tag']}</small><br>
            <small>4.RSI({item['rsi_score']}/2): {item['rsi_tag']}</small>
        </td>
        <td>{has_chart_btn}</td>
    </tr>
    """

    card_html = ""
    if chart_html:
        card_html = f"""
        <div class="stock-card{custom_class}" id="{anchor_id}" data-ticker="{item['ticker']}" data-style="{item['style_label']}" data-score="{item['total_score']}"{hide_attr}>
            <div class="card-header">
                <div>
                    <h3>{bm_btn_html} {card_title}</h3>
                    <span class="badge {item['style_badge']}">{item['style_label']}｜總分 {item['total_score']}/10</span>
                    <span class="session-pill">{session_badge}</span>
                    <span class="vol-pill {fakeout_cls}">{fakeout_status}</span>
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
            <div class="comment-box">{item['summary_comment']}</div>
            <div class="metrics-bar">
                <span>BOLL中軌: <b>{item['boll_mid']}</b> (上 {item['boll_up']} / 下 {item['boll_low']})</span>
                <span>MACD: DIF <b>{item['dif']}</b> / DEA <b>{item['dea']}</b></span>
                <span>KDJ: K <b>{item['k']}</b> / D <b>{item['d']}</b> / J <b>{item['j']}</b></span>
                <span>RSI1: <b>{item['rsi1']}</b> ({item['divergence']})</span>
            </div>
            <div class="plotly-wrap">{chart_html}</div>
        </div>
        """
    return row_html, card_html


def generate_html_report(cache_data: dict, chart_snippets: dict, security_report: dict):
    """生成包含 Bookmark 監測清單、朋友即時查詢、本機隔離顯示及端對端加密後台嘅互動網頁"""
    now_str = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")
    hk_count = len(cache_data.get("HK", {}).get("items", []))
    us_count = len(cache_data.get("US", {}).get("items", []))
    name_cache = cache_data.get("name_cache", {})
    encrypted_stats_json = json.dumps(cache_data.get("encrypted_friend_
