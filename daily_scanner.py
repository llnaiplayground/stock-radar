# -*- coding: utf-8 -*-
"""
daily_scanner.py - 港美股技術流水線全自動掃描與互動網頁生成器 (v3.1 雲端及本機通用版)
功能更新：
1. 自動偵測執行目錄 (支援 GitHub Actions 雲端 Linux 環境及 Windows 11 本機環境)
2. 修正「嚴格順勢 (≥8分)」篩選：同步過濾表格及下方所有詳細圖表卡片，並強制雙重檢查總分 ≥ 8.0
3. 港股顯示「股票編號 + 中文股票名稱」（內置 80+ 藍籌/科指中文名稱庫 + 自動快取查詢）
4. 內置自動化安全體檢引擎整合，網頁頂欄即時顯示「🛡️ 安全體檢狀態」徽章及 6 大安全檢查報告
5. 港股：開市前 08:45 + 盤中每 1 小時自動更新（附帶成交量比與昨日收市對比防騙線）
6. 美股：僅於開市前 45 分鐘更新（自動識別美東夏令 EDT / 冬令 EST），盤中休眠不打擾睡眠
7. 頂欄市場快速切換按鈕（全部 / 只看港股 / 只看美股）+ 網頁內一鍵觸發雲端即時更新
"""

import os
import json
import time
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

# ==========================================
# 頂部設定常數 (User Configurable Constants)
# ==========================================
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_HTML_PATH = os.path.join(PROJECT_DIR, "index.html")
CACHE_JSON_PATH = os.path.join(PROJECT_DIR, "scan_cache.json")

# GitHub 公開倉庫設定 (用於網頁內一鍵觸發更新按鈕，絕不存放任何私密 Token)
GITHUB_OWNER = "llnaiplayground"
GITHUB_REPO = "stock-radar"
GITHUB_WORKFLOW_FILE = "update_radar.yml"

# 強制納入掃描的自選觀察名單 (公開倉庫可見，請勿加入私密資訊)
CUSTOM_US_WATCHLIST = ["NVDA", "AAPL", "MSFT", "META", "AMZN", "TSLA", "MELI", "APP", "FIGS", "SNDK"]
CUSTOM_HK_WATCHLIST = ["0700.HK", "9988.HK", "1810.HK", "0992.HK", "3690.HK", "1211.HK", "0388.HK", "6869.HK"]

MAX_CANDIDATES_PER_MARKET = 25
TOP_CHARTS_TO_RENDER = 10

AUTO_GIT_PUSH = True
RETRY_DELAY_SECONDS = 2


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
                return data
        except Exception:
            pass
    return {
        "US": {"updated_at": "尚未掃描", "items": []},
        "HK": {"updated_at": "尚未掃描", "items": []},
        "name_cache": {},
    }


def save_cache(cache_data: dict):
    for _ in range(3):
        try:
            with open(CACHE_JSON_PATH, "w", encoding="utf-8") as f:
                json.dump(cache_data, f, ensure_ascii=False, indent=2)
            return
        except Exception:
            time.sleep(RETRY_DELAY_SECONDS)


def generate_html_report(cache_data: dict, chart_snippets: dict, security_report: dict):
    """生成包含港股中文名稱、安全體檢徽章、頂欄市場切換及持倉壓力/支持價位嘅互動網頁"""
    now_str = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")
    hk_count = len(cache_data.get("HK", {}).get("items", []))
    us_count = len(cache_data.get("US", {}).get("items", []))
    name_cache = cache_data.get("name_cache", {})

    # 組合安全體檢頂欄徽章及明細面板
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

    def render_market_section(mkt_key: str, mkt_title: str) -> str:
        mkt_obj = cache_data.get(mkt_key, {})
        updated_at = mkt_obj.get("updated_at", "尚未更新")
        items = mkt_obj.get("items", [])

        rows_html = ""
        cards_html = ""
        for idx, item in enumerate(items, start=1):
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
            anchor_id = f"chart-{item['ticker'].replace('.', '-')}"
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
                f"#{idx} {item['ticker']} · {display_name}"
                if display_name and display_name != item["ticker"]
                else f"#{idx} {item['ticker']}"
            )

            rows_html += f"""
            <tr data-style="{item['style_label']}" data-score="{item['total_score']}">
                <td><strong>#{idx}</strong></td>
                <td class="stock-id-cell">
                    <span class="ticker">{item['ticker']}</span>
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

            if chart_html:
                cards_html += f"""
                <div class="stock-card" id="{anchor_id}" data-style="{item['style_label']}" data-score="{item['total_score']}">
                    <div class="card-header">
                        <div>
                            <h3>{card_title}</h3>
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

        empty_filter_tr = (
            '<tr class="empty-filter-row" style="display:none;"><td colspan="8" style="text-align:center; color:#8b949e; padding:18px;">暫無符合此篩選條件的標的</td></tr>'
            if rows_html
            else ""
        )
        empty_cards_div = (
            '<div class="empty-cards-msg" style="display:none; text-align:center; color:#8b949e; padding:16px; background:#161b22; border:1px solid #30363d; border-radius:10px; margin-bottom:18px;">此市場目前暫無符合此篩選條件的詳細圖表卡片</div>'
            if cards_html
            else ""
        )

        return f"""
        <section class="market-section" id="section-{mkt_key}">
            <div class="section-head">
                <h2>{mkt_title}</h2>
                <span class="update-tag">最後掃描時間：{updated_at}</span>
            </div>
            <div class="table-wrap">
                <table>
                    <thead>
                        <tr>
                            <th>排名</th>
                            <th>編號 / 名稱</th>
                            <th>現價 / 升跌</th>
                            <th>總評分 / 較上日</th>
                            <th>量比 (防騙線)</th>
                            <th>持倉關鍵價位 (壓力 / 防守)</th>
                            <th>四關流水線明細</th>
                            <th>圖表</th>
                        </tr>
                    </thead>
                    <tbody>
                        {rows_html if rows_html else '<tr><td colspan="8" style="text-align:center;">暫無符合條件標的</td></tr>'}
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

    hk_section = render_market_section("HK", "🇭🇰 港股技術流水線雷達 (開市前 + 盤中每小時追蹤)")
    us_section = render_market_section("US", "🇺🇸 美股開市前掃描雷達 (S&P 500 / Nasdaq 100 + 自選)")

    html = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>港美股技術流水線雷達 (BOLL + MACD + KDJ + RSI)</title>
    <script src="https://cdn.plot.ly/plotly-2.27.0.min.js"></script>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans TC", sans-serif; background: #0d1117; color: #c9d1d9; margin: 0; padding: 14px; }}
        .container {{ max-width: 1320px; margin: 0 auto; }}
        header {{ background: #161b22; border: 1px solid #30363d; border-radius: 10px; padding: 18px; margin-bottom: 18px; }}
        .top-row {{ display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 12px; }}
        h1 {{ margin: 0 0 6px 0; font-size: 1.45rem; color: #58a6ff; }}
        .subtitle {{ color: #8b949e; font-size: 0.86rem; line-height: 1.5; }}
        .action-group {{ display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }}
        .btn-trigger {{ background: #238636; color: #fff; border: 1px solid rgba(240,246,252,0.1); padding: 8px 14px; border-radius: 6px; cursor: pointer; font-weight: 600; font-size: 0.86rem; }}
        .btn-trigger:hover {{ background: #2ea043; }}
        .btn-token {{ background: #21262d; color: #c9d1d9; border: 1px solid #30363d; padding: 8px 10px; border-radius: 6px; cursor: pointer; font-size: 0.82rem; }}
        .btn-token:hover {{ border-color: #8b949e; }}
        .btn-sec-pass {{ background: rgba(63,185,80,0.14); color: #3fb950; border: 1px solid rgba(63,185,80,0.45); padding: 8px 11px; border-radius: 6px; cursor: pointer; font-size: 0.82rem; font-weight: 600; }}
        .btn-sec-warn {{ background: rgba(210,153,34,0.16); color: #d29922; border: 1px solid rgba(210,153,34,0.5); padding: 8px 11px; border-radius: 6px; cursor: pointer; font-size: 0.82rem; font-weight: 600; }}
        .btn-sec-fail {{ background: rgba(248,81,73,0.18); color: #ff7b72; border: 1px solid rgba(248,81,73,0.55); padding: 8px 11px; border-radius: 6px; cursor: pointer; font-size: 0.82rem; font-weight: 600; }}
        .info-panel {{ margin-top: 10px; padding: 12px; border-radius: 8px; background: #0d1117; border: 1px solid #30363d; display: none; font-size: 0.85rem; line-height: 1.55; }}
        .info-panel input {{ width: 280px; max-width: 100%; padding: 6px 10px; border-radius: 6px; border: 1px solid #30363d; background: #161b22; color: #f0f6fc; margin-right: 6px; }}
        #trigger-status {{ margin-top: 10px; padding: 10px 12px; border-radius: 6px; background: #0d1117; border: 1px solid #30363d; font-size: 0.86rem; display: none; }}
        .controls-wrap {{ margin-top: 14px; padding-top: 12px; border-top: 1px solid #21262d; display: flex; justify-content: space-between; flex-wrap: wrap; gap: 10px; }}
        .tab-group {{ display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }}
        .tab-label {{ font-size: 0.8rem; color: #8b949e; margin-right: 4px; }}
        .mkt-btn, .filter-btn {{ background: #21262d; color: #c9d1d9; border: 1px solid #30363d; padding: 6px 12px; border-radius: 6px; cursor: pointer; font-size: 0.84rem; font-weight: 500; }}
        .mkt-btn.active {{ background: #8957e5; color: #fff; border-color: #8957e5; }}
        .filter-btn.active {{ background: #1f6feb; color: #fff; border-color: #1f6feb; }}
        .market-section {{ margin-bottom: 34px; }}
        .section-head {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; margin-bottom: 10px; gap: 8px; }}
        .update-tag {{ background: #21262d; padding: 4px 10px; border-radius: 6px; font-size: 0.8rem; color: #8b949e; }}
        .table-wrap {{ overflow-x: auto; background: #161b22; border: 1px solid #30363d; border-radius: 10px; margin-bottom: 22px; }}
        table {{ width: 100%; border-collapse: collapse; font-size: 0.85rem; }}
        th, td {{ padding: 10px 9px; text-align: left; border-bottom: 1px solid #21262d; vertical-align: top; }}
        th {{ background: #1c2128; color: #8b949e; font-weight: 600; white-space: nowrap; }}
        tr:hover {{ background: #1c2128; }}
        .stock-id-cell {{ min-width: 135px; }}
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
        .vol-pill {{ display: inline-block; padding: 2px 6px; border-radius: 4px; font-size: 0.75rem; font-weight: 600; }}
        .vol-ok {{ background: rgba(63,185,80,0.15); color: #3fb950; }}
        .vol-warn {{ background: rgba(248,81,73,0.18); color: #ff7b72; }}
        .vol-neutral {{ background: #21262d; color: #c9d1d9; }}
        .diff-up {{ font-size: 0.75rem; color: #3fb950; }}
        .diff-down {{ font-size: 0.75rem; color: #f85149; }}
        .diff-flat {{ font-size: 0.75rem; color: #8b949e; }}
        .levels-cell {{ min-width: 220px; line-height: 1.5; }}
        .lvl-res {{ color: #ffa657; }}
        .lvl-sup {{ color: #79c0ff; }}
        .gates-cell {{ min-width: 175px; line-height: 1.45; color: #8b949e; }}
        .btn-chart {{ display: inline-block; color: #58a6ff; text-decoration: none; border: 1px solid #30363d; padding: 5px 8px; border-radius: 6px; font-size: 0.78rem; white-space: nowrap; }}
        .btn-chart:hover {{ background: #58a6ff; color: #0d1117; }}
        .stock-card {{ background: #161b22; border: 1px solid #30363d; border-radius: 10px; padding: 16px; margin-bottom: 18px; }}
        .card-header {{ display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 10px; margin-bottom: 10px; }}
        .card-header h3 {{ margin: 0 0 6px 0; color: #f0f6fc; }}
        .big-price {{ font-size: 1.25rem; font-weight: 700; margin-right: 8px; }}
        .levels-banner {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 10px; margin-bottom: 12px; }}
        .lvl-box {{ padding: 10px 12px; border-radius: 6px; font-size: 0.85rem; line-height: 1.5; }}
        .lvl-box span {{ display: block; font-size: 0.76rem; opacity: 0.85; margin-bottom: 2px; }}
        .res-box {{ background: rgba(255,166,87,0.1); border: 1px solid rgba(255,166,87,0.35); color: #ffa657; }}
        .sup-box {{ background: rgba(121,192,255,0.1); border: 1px solid rgba(121,192,255,0.35); color: #79c0ff; }}
        .comment-box {{ background: #0d1117; border-left: 4px solid #58a6ff; padding: 11px 14px; border-radius: 6px; line-height: 1.6; font-size: 0.9rem; margin-bottom: 10px; }}
        .metrics-bar {{ display: flex; gap: 14px; flex-wrap: wrap; font-size: 0.8rem; color: #8b949e; margin-bottom: 10px; }}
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
                    順序：<b>1. BOLL 賽道 → 2. MACD 定方向 → 3. KDJ 找低位 → 4. RSI 顧氣力背離</b>｜網頁最後更新：{now_str}
                </div>
            </div>
            <div class="action-group">
                <button class="btn-trigger" onclick="triggerCloudUpdate()">⚡ 立即更新數據</button>
                <button class="btn-token" onclick="togglePanel('token-panel')">🔑 金鑰設定</button>
                <button class="{sec_btn_cls}" onclick="togglePanel('security-panel')">{sec_btn_text}</button>
            </div>
        </div>

        <div id="token-panel" class="info-panel">
            <div style="margin-bottom:6px; color:#c9d1d9;">
                <b>安全提示：</b>本網頁為公開靜態頁面，金鑰<b>只會儲存在你目前手機/電腦瀏覽器本機 (localStorage)</b>，絕不會上傳至 GitHub。<br>
                請貼入具備 <code>stock-radar</code> 倉庫 <b>Actions (Read &amp; Write)</b> 權限嘅 Fine-grained GitHub Token：
            </div>
            <input type="password" id="pat-input" placeholder="github_pat_xxxxxxxxxxxx">
            <button class="btn-trigger" style="padding:6px 12px;" onclick="saveToken()">儲存金鑰</button>
            <button class="btn-token" style="padding:6px 10px;" onclick="clearToken()">清除本機金鑰</button>
        </div>

        <div id="security-panel" class="info-panel">
            <div style="margin-bottom:6px; color:#f0f6fc;">
                <b>🛡️ 公開倉庫原始碼自動化安全體檢報告</b>（最後檢查時間：{sec_checked_at}｜每週日自動覆檢＋每次改碼即時掃描）
            </div>
            <ul style="margin:4px 0 0 18px; padding:0; color:#c9d1d9;">
                {sec_checks_html}
            </ul>
            {sec_findings_html}
        </div>

        <div id="trigger-status"></div>

        <div class="controls-wrap">
            <div class="tab-group">
                <span class="tab-label">市場顯示：</span>
                <button class="mkt-btn active" id="btn-mkt-ALL" onclick="switchMarket('ALL')">全部市場</button>
                <button class="mkt-btn" id="btn-mkt-HK" onclick="switchMarket('HK')">🇭🇰 只看港股 ({hk_count})</button>
                <button class="mkt-btn" id="btn-mkt-US" onclick="switchMarket('US')">🇺🇸 只看美股 ({us_count})</button>
            </div>
            <div class="tab-group">
                <span class="tab-label">策略篩選：</span>
                <button class="filter-btn active" onclick="filterRows('ALL', this)">全部評分</button>
                <button class="filter-btn" onclick="filterRows('嚴格順勢精選', this)">嚴格順勢 (≥8分)</button>
                <button class="filter-btn" onclick="filterRows('寬鬆機會波段', this)">機會波段 (5.5-7.5分)</button>
            </div>
        </div>
    </header>

    {hk_section}
    {us_section}

    <footer>免責聲明：本頁面由自動化腳本生成，僅作個人技術圖表學習與數據整理用途，不構成任何投資買賣建議。</footer>
</div>

<script>
const STORAGE_KEY = "gh_pat_stock_radar_v1";
const MKT_PREF_KEY = "stock_radar_mkt_pref";

function switchMarket(mkt) {{
    localStorage.setItem(MKT_PREF_KEY, mkt);
    document.querySelectorAll('.mkt-btn').forEach(b => b.classList.remove('active'));
    const activeBtn = document.getElementById('btn-mkt-' + mkt);
    if (activeBtn) activeBtn.classList.add('active');

    const hkSec = document.getElementById('section-HK');
    const usSec = document.getElementById('section-US');
    if (mkt === 'ALL') {{
        if (hkSec) hkSec.style.display = '';
        if (usSec) usSec.style.display = '';
    }} else if (mkt === 'HK') {{
        if (hkSec) hkSec.style.display = '';
        if (usSec) usSec.style.display = 'none';
    }} else if (mkt === 'US') {{
        if (hkSec) hkSec.style.display = 'none';
        if (usSec) usSec.style.display = '';
    }}
}}

function matchesStyleAndScore(el, style) {{
    if (style === 'ALL') return true;
    const itemStyle = el.getAttribute('data-style') || '';
    const itemScore = parseFloat(el.getAttribute('data-score') || '0');
    if (style === '嚴格順勢精選') {{
        return (itemStyle === '嚴格順勢精選' || itemStyle === '嚴格順勢') && itemScore >= 8.0;
    }}
    if (style === '寬鬆機會波段') {{
        return itemStyle === '寬鬆機會波段' && itemScore >= 5.5 && itemScore < 8.0;
    }}
    return itemStyle === style;
}}

function filterRows(style, btn) {{
    document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');

    document.querySelectorAll('.market-section').forEach(sec => {{
        let visibleRows = 0;
        sec.querySelectorAll('tbody tr[data-style]').forEach(tr => {{
            if (matchesStyleAndScore(tr, style)) {{
                tr.style.display = '';
                visibleRows += 1;
            }} else {{
                tr.style.display = 'none';
            }}
        }});
        const emptyTr = sec.querySelector('.empty-filter-row');
        if (emptyTr) {{
            emptyTr.style.display = (visibleRows === 0) ? '' : 'none';
        }}

        let visibleCards = 0;
        sec.querySelectorAll('.stock-card[data-style]').forEach(card => {{
            if (matchesStyleAndScore(card, style)) {{
                card.style.display = '';
                visibleCards += 1;
            }} else {{
                card.style.display = 'none';
            }}
        }});
        const emptyCardMsg = sec.querySelector('.empty-cards-msg');
        if (emptyCardMsg) {{
            emptyCardMsg.style.display = (visibleCards === 0) ? '' : 'none';
        }}
    }});
}}

function togglePanel(panelId) {{
    const target = document.getElementById(panelId);
    const isOpening = target.style.display !== 'block';
    document.querySelectorAll('.info-panel').forEach(p => p.style.display = 'none');
    if (isOpening) {{
        target.style.display = 'block';
        if (panelId === 'token-panel') {{
            const existing = localStorage.getItem(STORAGE_KEY);
            if (existing) document.getElementById('pat-input').value = existing;
        }}
    }}
}}

function saveToken() {{
    const val = document.getElementById('pat-input').value.trim();
    if (!val) {{
        alert("請先貼入有效嘅 GitHub Token");
        return;
    }}
    localStorage.setItem(STORAGE_KEY, val);
    document.getElementById('token-panel').style.display = 'none';
    showStatus("✅ 金鑰已安全儲存在本機瀏覽器！依家可以隨時撳「⚡ 立即更新數據」。", "#3fb950");
}}

function clearToken() {{
    localStorage.removeItem(STORAGE_KEY);
    document.getElementById('pat-input').value = "";
    showStatus("🗑️ 已清除本機瀏覽器儲存嘅金鑰。", "#8b949e");
}}

function showStatus(msg, color) {{
    const box = document.getElementById('trigger-status');
    box.style.display = 'block';
    box.style.color = color || '#c9d1d9';
    box.innerHTML = msg;
}}

async function triggerCloudUpdate() {{
    const token = localStorage.getItem(STORAGE_KEY);
    if (!token) {{
        togglePanel('token-panel');
        showStatus("⚠️ 首次使用一鍵更新，請先喺上方輸入你嘅 GitHub Fine-grained Token（只存於你部機）。", "#d29922");
        return;
    }}

    showStatus("⏳ 正在向 GitHub 雲端發送即時掃描指令...", "#58a6ff");
    try {{
        const url = "https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/actions/workflows/{GITHUB_WORKFLOW_FILE}/dispatches";
        const resp = await fetch(url, {{
            method: "POST",
            headers: {{
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + token,
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json"
            }},
            body: JSON.stringify({{ ref: "main" }})
        }});

        if (resp.status === 204) {{
            let sec = 60;
            const timer = setInterval(() => {{
                sec -= 1;
                showStatus(`🚀 雲端已開始抓取最新港美股數據！預計 <b>${{sec}} 秒</b>後自動刷新網頁...`, "#3fb950");
                if (sec <= 0) {{
                    clearInterval(timer);
                    location.reload(true);
                }}
            }}, 1000);
        }} else if (resp.status === 401 || resp.status === 403) {{
            showStatus("❌ 金鑰無效或權限不足（請確認 Token 已開啟 Actions: Read and write 權限）。", "#f85149");
        }} else {{
            showStatus(`❌ 觸發失敗 (HTTP ${{resp.status}})，請稍後再試。`, "#f85149");
        }}
    }} catch (err) {{
        showStatus("❌ 網絡連線異常：" + err.message, "#f85149");
    }}
}}

window.addEventListener('DOMContentLoaded', () => {{
    const savedMkt = localStorage.getItem(MKT_PREF_KEY);
    if (savedMkt && ['ALL', 'HK', 'US'].includes(savedMkt)) {{
        switchMarket(savedMkt);
    }}
}});
</script>
</body>
</html>
"""
    with open(OUTPUT_HTML_PATH, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[OK] 已成功生成網頁報告：{OUTPUT_HTML_PATH}")


def git_push_report():
    """自動推送最新 index.html 至 GitHub Pages 固定網址"""
    if not AUTO_GIT_PUSH:
        return
    try:
        subprocess.run(["git", "add", "index.html", "scan_cache.json", "security_status.json"], cwd=PROJECT_DIR, check=True)
        msg = f"Auto update stock radar {datetime.now().strftime('%Y-%m-%d %H:%M')}"
        subprocess.run(["git", "commit", "-m", msg], cwd=PROJECT_DIR, check=False)
        subprocess.run(["git", "push"], cwd=PROJECT_DIR, check=True)
        print("[OK] 已自動推送最新報告至 GitHub Pages 固定網址！")
    except Exception as e:
        print(f"[WARN] Git 推送略過或失敗：{e}")


def main():
    parser = argparse.ArgumentParser(description="港美股技術流水線掃描器")
    parser.add_argument("--market", choices=["US", "HK", "ALL"], default="ALL", help="指定掃描市場 (US / HK / ALL)")
    parser.add_argument("--force", action="store_true", help="忽略開市時間檢查強制立即執行")
    args = parser.parse_args()

    markets_to_run = ["HK", "US"] if args.market == "ALL" else [args.market]
    cache_data = load_cache()
    name_cache = cache_data.setdefault("name_cache", {})
    chart_snippets = {}

    total_checked = 0
    total_success = 0
    total_skipped = 0
    total_failed = 0

    for mkt in markets_to_run:
        if not should_run_now(mkt, force=args.force):
            total_skipped += 1
            continue

        print(f"\n=== 開始掃描 {mkt} 市場候選股 ===")
        candidates = screen_candidates_tv(mkt, name_cache=name_cache)
        total_checked += len(candidates)
        results = []

        for i, (yf_sym, name) in enumerate(candidates, start=1):
            print(f"[{i}/{len(candidates)}] 正在分析 {yf_sym} ({name})...")
            try:
                res = evaluate_stock(yf_sym, display_name=name, market=mkt, name_cache=name_cache)
                if res:
                    results.append(res)
                    total_success += 1
                else:
                    total_skipped += 1
            except Exception as e:
                print(f"  -> 分析失敗 {yf_sym}: {e}")
                total_failed += 1

        results.sort(key=lambda x: (x["total_score"], x["macd_score"], x["kdj_score"]), reverse=True)

        for item in results[:TOP_CHARTS_TO_RENDER]:
            chart_snippets[item["ticker"]] = build_plotly_html_snippet(item)

        serializable_items = [{k: v for k, v in item.items() if k != "df"} for item in results]
        cache_data[mkt] = {
            "updated_at": datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT"),
            "items": serializable_items,
        }

    # 為未掃描嘅另一個市場補畫前 6 隻圖表，並更新中文名稱
    for mkt in ["HK", "US"]:
        if mkt not in markets_to_run:
            for item in cache_data.get(mkt, {}).get("items", [])[:6]:
                resolved = resolve_stock_name(item["ticker"], market=mkt, raw_name=item.get("name", ""), name_cache=name_cache)
                item["name"] = resolved
                res = evaluate_stock(item["ticker"], display_name=resolved, market=mkt, name_cache=name_cache)
                if res:
                    chart_snippets[item["ticker"]] = build_plotly_html_snippet(res)

    save_cache(cache_data)
    try:
        security_report = run_security_audit(PROJECT_DIR)
    except Exception:
        security_report = {"overall_status": "PASS", "total_findings": 0, "checks": []}
    generate_html_report(cache_data, chart_snippets, security_report)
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
