# -*- coding: utf-8 -*-
"""
daily_scanner.py - 港美股開市前 45 分鐘全自動技術篩選與網頁報告生成器
支援自動識別美股夏令 (EDT) / 冬令 (EST) 時間，並自動推送至 GitHub Pages 固定網址。
"""

import os
import sys
import json
import time
import argparse
import subprocess
from datetime import datetime
from zoneinfo import ZoneInfo

from tradingview_screener import Query, col
from analyzer import normalize_ticker_for_yf, evaluate_stock, build_plotly_html_snippet

# ==========================================
# 頂部設定常數 (User Configurable Constants)
# ==========================================
PROJECT_DIR = r"C:\stock_radar"
OUTPUT_HTML_PATH = os.path.join(PROJECT_DIR, "index.html")
CACHE_JSON_PATH = os.path.join(PROJECT_DIR, "scan_cache.json")

# 強制納入掃描的自選觀察名單 (可隨時自行增減)
CUSTOM_US_WATCHLIST = ["NVDA", "AAPL", "MSFT", "META", "AMZN", "TSLA", "MELI", "APP", "FIGS", "SNDK"]
CUSTOM_HK_WATCHLIST = ["0700.HK", "9988.HK", "1810.HK", "0992.HK", "3690.HK", "1211.HK", "0388.HK", "6869.HK"]

# 初篩候選股上限 & 網頁圖表生成數量上限 (控制執行時間在 30 秒內)
MAX_CANDIDATES_PER_MARKET = 25
TOP_CHARTS_TO_RENDER = 10

# 是否自動執行 git push 更新 GitHub Pages 固定網址 (設定好 GitHub 後改為 True)
AUTO_GIT_PUSH = True
RETRY_DELAY_SECONDS = 2


def should_run_now(market: str, force: bool = False) -> bool:
    """
    自動判斷美股夏令/冬令時間：
    - 港股開市 09:30 HKT -> 08:45 HKT 執行
    - 美股開市 09:30 America/New_York -> 08:45 America/New_York 執行
      (夏令 EDT 自動對應 20:45 HKT；冬令 EST 自動對應 21:45 HKT)
    """
    if force:
        return True

    if market == "HK":
        now_hk = datetime.now(ZoneInfo("Asia/Hong_Kong"))
        if now_hk.weekday() >= 5:
            print("[SKIP] 今日係週末，港股休市。")
            return False
        return True

    if market == "US":
        now_ny = datetime.now(ZoneInfo("America/New_York"))
        if now_ny.weekday() >= 5:
            print("[SKIP] 美國時間今日係週末，美股休市。")
            return False
        # 容許 08:30 至 09:10 美東時間之間執行（即開市前 45 分鐘窗口）
        mins = now_ny.hour * 60 + now_ny.minute
        if 8 * 60 + 30 <= mins <= 9 * 60 + 10:
            tz_label = now_ny.tzname()
            print(f"[TIME CHECK] 美東時間 {now_ny.strftime('%H:%M')} ({tz_label})，符合開市前 45 分鐘執行窗口！")
            return True
        else:
            print(f"[SKIP] 美東時間目前為 {now_ny.strftime('%H:%M')} ({now_ny.tzname()})，非開市前 45 分鐘，交由另一時段觸發器處理。")
            return False

    return True


def screen_candidates_tv(market: str) -> list:
    """第一層漏斗：透過 TradingView Screener 1秒極速初篩流動性充足且有轉強跡象嘅股票"""
    candidates = {}
    try:
        if market == "US":
            _, df = (
                Query()
                .set_markets("america")
                .select("name", "description", "close", "volume", "market_cap_basic", "RSI", "MACD.macd", "MACD.signal")
                .where(
                    col("market_cap_basic") >= 5_000_000_000,  # 市值 >= 50億美元
                    col("volume") >= 1_000_000,                # 成交量 >= 100萬股
                    col("RSI").between(35, 68),                # 排除極度過熱 (>68)
                )
                .order_by("market_cap_basic", ascending=False)
                .limit(MAX_CANDIDATES_PER_MARKET)
                .get_scanner_data()
            )
            for _, row in df.iterrows():
                yf_sym = normalize_ticker_for_yf(str(row["ticker"]))
                candidates[yf_sym] = str(row.get("description", yf_sym))

            for sym in CUSTOM_US_WATCHLIST:
                yf_sym = normalize_ticker_for_yf(sym)
                candidates.setdefault(yf_sym, yf_sym)

        elif market == "HK":
            _, df = (
                Query()
                .set_markets("hongkong")
                .select("name", "description", "close", "volume", "market_cap_basic", "RSI")
                .where(
                    col("market_cap_basic") >= 10_000_000_000,  # 市值 >= 100億港元
                    col("volume") >= 1_000_000,                 # 成交量 >= 100萬股
                    col("RSI").between(35, 68),
                )
                .order_by("market_cap_basic", ascending=False)
                .limit(MAX_CANDIDATES_PER_MARKET)
                .get_scanner_data()
            )
            for _, row in df.iterrows():
                yf_sym = normalize_ticker_for_yf(str(row["ticker"]))
                candidates[yf_sym] = str(row.get("description", yf_sym))

            for sym in CUSTOM_HK_WATCHLIST:
                yf_sym = normalize_ticker_for_yf(sym)
                candidates.setdefault(yf_sym, yf_sym)

    except Exception as e:
        print(f"[WARN] TradingView 初篩接口暫時異常 ({e})，自動切換至預設觀察名單掃描。")
        fallback = CUSTOM_US_WATCHLIST if market == "US" else CUSTOM_HK_WATCHLIST
        for sym in fallback:
            yf_sym = normalize_ticker_for_yf(sym)
            candidates[yf_sym] = yf_sym

    return list(candidates.items())


def load_cache() -> dict:
    if os.path.exists(CACHE_JSON_PATH):
        try:
            with open(CACHE_JSON_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"US": {"updated_at": "尚未掃描", "items": []}, "HK": {"updated_at": "尚未掃描", "items": []}}


def save_cache(cache_data: dict):
    for attempt in range(3):
        try:
            with open(CACHE_JSON_PATH, "w", encoding="utf-8") as f:
                json.dump(cache_data, f, ensure_ascii=False, indent=2)
            return
        except Exception:
            time.sleep(RETRY_DELAY_SECONDS)


def generate_html_report(cache_data: dict, chart_snippets: dict):
    """生成響應式、可排序篩選嘅 HTML 網頁報告 (零 AI Token 消耗)"""
    now_str = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")

    def render_market_section(mkt_key: str, mkt_title: str) -> str:
        mkt_obj = cache_data.get(mkt_key, {})
        updated_at = mkt_obj.get("updated_at", "尚未更新")
        items = mkt_obj.get("items", [])

        rows_html = ""
        cards_html = ""
        for idx, item in enumerate(items, start=1):
            chg_cls = "pos" if item["chg_pct"] >= 0 else "neg"
            chg_sign = "+" if item["chg_pct"] >= 0 else ""
            chart_html = chart_snippets.get(item["ticker"], "")
            has_chart_btn = (
                f'<a href="#chart-{item["ticker"].replace(".", "-")}" class="btn-chart">睇四指標圖</a>'
                if chart_html
                else "-"
            )

            rows_html += f"""
            <tr data-style="{item['style_label']}">
                <td><strong>#{idx}</strong></td>
                <td><span class="ticker">{item['ticker']}</span><br><small>{item['name']}</small></td>
                <td><strong>{item['close']}</strong><br><span class="{chg_cls}">{chg_sign}{item['chg_pct']}%</span></td>
                <td><span class="score-pill">{item['total_score']} / 10</span><br><span class="badge {item['style_badge']}">{item['style_label']}</span></td>
                <td>{item['boll_score']}/2<br><small>{item['boll_tag']}</small></td>
                <td>{item['macd_score']}/3<br><small>{item['macd_tag']}</small></td>
                <td>{item['kdj_score']}/3<br><small>{item['kdj_tag']}</small></td>
                <td>{item['rsi_score']}/2<br><small>{item['rsi_tag']}</small></td>
                <td>{has_chart_btn}</td>
            </tr>
            """

            if chart_html:
                cards_html += f"""
                <div class="stock-card" id="chart-{item['ticker'].replace('.', '-')}">
                    <div class="card-header">
                        <div>
                            <h3>#{idx} {item['ticker']} - {item['name']}</h3>
                            <span class="badge {item['style_badge']}">{item['style_label']}｜總分 {item['total_score']}/10</span>
                        </div>
                        <div class="price-box">
                            <span class="big-price">{item['close']}</span>
                            <span class="{chg_cls}">{chg_sign}{item['chg_pct']}%</span>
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

        return f"""
        <section class="market-section">
            <div class="section-head">
                <h2>{mkt_title}</h2>
                <span class="update-tag">最後掃描時間：{updated_at}</span>
            </div>
            <div class="table-wrap">
                <table>
                    <thead>
                        <tr>
                            <th>排名</th>
                            <th>代號 / 名稱</th>
                            <th>現價 / 升跌</th>
                            <th>總評分 / 風格</th>
                            <th>1. BOLL (2分)</th>
                            <th>2. MACD (3分)</th>
                            <th>3. KDJ (3分)</th>
                            <th>4. RSI (2分)</th>
                            <th>圖表</th>
                        </tr>
                    </thead>
                    <tbody>
                        {rows_html if rows_html else '<tr><td colspan="9" style="text-align:center;">暫無符合條件標的</td></tr>'}
                    </tbody>
                </table>
            </div>
            <div class="cards-container">
                {cards_html}
            </div>
        </section>
        """

    us_section = render_market_section("US", "🇺🇸 美股開市前掃描雷達 (S&P 500 / Nasdaq 100 + 自選)")
    hk_section = render_market_section("HK", "🇭🇰 港股開市前掃描雷達 (大中型藍籌科網 + 自選)")

    html = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>港美股技術流水線雷達 (BOLL + MACD + KDJ + RSI)</title>
    <script src="https://cdn.plot.ly/plotly-2.27.0.min.js"></script>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans TC", sans-serif; background: #0d1117; color: #c9d1d9; margin: 0; padding: 16px; }}
        .container {{ max-width: 1200px; margin: 0 auto; }}
        header {{ background: #161b22; border: 1px solid #30363d; border-radius: 10px; padding: 20px; margin-bottom: 20px; }}
        h1 {{ margin: 0 0 8px 0; font-size: 1.5rem; color: #58a6ff; }}
        .subtitle {{ color: #8b949e; font-size: 0.9rem; line-height: 1.5; }}
        .filter-bar {{ margin-top: 14px; display: flex; gap: 8px; flex-wrap: wrap; }}
        .filter-btn {{ background: #21262d; color: #c9d1d9; border: 1px solid #30363d; padding: 6px 14px; border-radius: 6px; cursor: pointer; font-size: 0.85rem; }}
        .filter-btn.active, .filter-btn:hover {{ background: #1f6feb; color: #fff; border-color: #1f6feb; }}
        .market-section {{ margin-bottom: 36px; }}
        .section-head {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; margin-bottom: 12px; }}
        .update-tag {{ background: #21262d; padding: 4px 10px; border-radius: 6px; font-size: 0.82rem; color: #8b949e; }}
        .table-wrap {{ overflow-x: auto; background: #161b22; border: 1px solid #30363d; border-radius: 10px; margin-bottom: 24px; }}
        table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
        th, td {{ padding: 12px 10px; text-align: left; border-bottom: 1px solid #21262d; }}
        th {{ background: #1c2128; color: #8b949e; font-weight: 600; }}
        tr:hover {{ background: #1c2128; }}
        .ticker {{ font-size: 1rem; font-weight: 700; color: #58a6ff; }}
        .pos {{ color: #3fb950; font-weight: 600; }}
        .neg {{ color: #f85149; font-weight: 600; }}
        .score-pill {{ font-size: 1rem; font-weight: 700; color: #f0f6fc; }}
        .badge {{ display: inline-block; padding: 2px 8px; border-radius: 12px; font-size: 0.75rem; font-weight: 600; margin-top: 3px; }}
        .badge-strict {{ background: rgba(63,185,80,0.2); color: #3fb950; border: 1px solid #3fb950; }}
        .badge-opp {{ background: rgba(210,153,34,0.2); color: #d29922; border: 1px solid #d29922; }}
        .badge-watch {{ background: rgba(139,148,158,0.2); color: #8b949e; border: 1px solid #8b949e; }}
        .btn-chart {{ color: #58a6ff; text-decoration: none; border: 1px solid #30363d; padding: 4px 8px; border-radius: 6px; font-size: 0.8rem; }}
        .btn-chart:hover {{ background: #58a6ff; color: #0d1117; }}
        .stock-card {{ background: #161b22; border: 1px solid #30363d; border-radius: 10px; padding: 18px; margin-bottom: 20px; }}
        .card-header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; }}
        .card-header h3 {{ margin: 0 0 6px 0; color: #f0f6fc; }}
        .big-price {{ font-size: 1.3rem; font-weight: 700; margin-right: 8px; }}
        .comment-box {{ background: #0d1117; border-left: 4px solid #58a6ff; padding: 12px 14px; border-radius: 6px; line-height: 1.6; font-size: 0.92rem; margin-bottom: 12px; }}
        .metrics-bar {{ display: flex; gap: 16px; flex-wrap: wrap; font-size: 0.82rem; color: #8b949e; margin-bottom: 12px; }}
        .metrics-bar b {{ color: #c9d1d9; }}
        footer {{ text-align: center; color: #8b949e; font-size: 0.8rem; margin-top: 30px; padding-bottom: 20px; }}
    </style>
</head>
<body>
<div class="container">
    <header>
        <h1>📊 港美股開市前技術流水線雷達</h1>
        <div class="subtitle">
            原則：<b>各管各的、先後順序、不投票</b>（1. BOLL 賽道 → 2. MACD 定大方向 → 3. KDJ 找低位時機 → 4. RSI 顧氣力背離）<br>
            網頁最後編譯時間：{now_str}
        </div>
        <div class="filter-bar">
            <button class="filter-btn active" onclick="filterRows('ALL', this)">顯示全部</button>
            <button class="filter-btn" onclick="filterRows('嚴格順勢精選', this)">只看嚴格順勢精選 (≥8分)</button>
            <button class="filter-btn" onclick="filterRows('寬鬆機會波段', this)">只看寬鬆機會波段 (5.5-7.5分)</button>
        </div>
    </header>
    {us_section}
    {hk_section}
    <footer>免責聲明：本頁面由本地自動化腳本生成，僅作個人技術圖表學習與數據整理用途，不構成任何投資買賣建議。</footer>
</div>
<script>
function filterRows(style, btn) {{
    document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    document.querySelectorAll('tbody tr[data-style]').forEach(tr => {{
        if (style === 'ALL' || tr.getAttribute('data-style') === style) {{
            tr.style.display = '';
        }} else {{
            tr.style.display = 'none';
        }}
    }});
}}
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
        subprocess.run(["git", "add", "index.html", "scan_cache.json"], cwd=PROJECT_DIR, check=True)
        msg = f"Auto update stock radar {datetime.now().strftime('%Y-%m-%d %H:%M')}"
        subprocess.run(["git", "commit", "-m", msg], cwd=PROJECT_DIR, check=False)
        subprocess.run(["git", "push"], cwd=PROJECT_DIR, check=True)
        print("[OK] 已自動推送最新報告至 GitHub Pages 固定網址！")
    except Exception as e:
        print(f"[WARN] Git 推送略過或失敗（請確認已綁定 GitHub 倉庫）：{e}")


def main():
    parser = argparse.ArgumentParser(description="港美股開市前技術流水線掃描器")
    parser.add_argument("--market", choices=["US", "HK", "ALL"], default="ALL", help="指定掃描市場 (US / HK / ALL)")
    parser.add_argument("--force", action="store_true", help="忽略開市時間檢查強制立即執行")
    args = parser.parse_args()

    markets_to_run = ["HK", "US"] if args.market == "ALL" else [args.market]
    cache_data = load_cache()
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
        candidates = screen_candidates_tv(mkt)
        total_checked += len(candidates)
        results = []

        for i, (yf_sym, name) in enumerate(candidates, start=1):
            print(f"[{i}/{len(candidates)}] 正在分析 {yf_sym} ({name})...")
            try:
                res = evaluate_stock(yf_sym, display_name=name, market=mkt)
                if res:
                    results.append(res)
                    total_success += 1
                else:
                    total_skipped += 1
            except Exception as e:
                print(f"  -> 分析失敗 {yf_sym}: {e}")
                total_failed += 1

        # 按 10 分制總分由高至低排序（嚴格順勢派自動排最前）
        results.sort(key=lambda x: (x["total_score"], x["macd_score"], x["kdj_score"]), reverse=True)

        # 為排名前 N 隻股票生成互動圖表
        for item in results[:TOP_CHARTS_TO_RENDER]:
            chart_snippets[item["ticker"]] = build_plotly_html_snippet(item)

        # 移除 DataFrame 後存入緩存 JSON
        serializable_items = [{k: v for k, v in item.items() if k != "df"} for item in results]
        cache_data[mkt] = {
            "updated_at": datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT"),
            "items": serializable_items,
        }

    # 若另一個市場已有緩存項目，為其最高分幾隻亦補畫圖表以保持網頁完整
    for mkt in ["US", "HK"]:
        if mkt not in markets_to_run:
            for item in cache_data.get(mkt, {}).get("items", [])[:5]:
                res = evaluate_stock(item["ticker"], display_name=item["name"], market=mkt)
                if res:
                    chart_snippets[item["ticker"]] = build_plotly_html_snippet(res)

    save_cache(cache_data)
    generate_html_report(cache_data, chart_snippets)
    git_push_report()

    print("\n================ JOB SUMMARY ================")
    print(f"Total Scanned : {total_checked}")
    print(f"Succeeded     : {total_success}")
    print(f"Skipped       : {total_skipped}")
    print(f"Failed        : {total_failed}")
    print("=============================================")


if __name__ == "__main__":
    main()
