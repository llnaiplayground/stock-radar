# -*- coding: utf-8 -*-
"""
trade_ledger.py - 公開實戰跟單帳本與網站展示板引擎
以百分比報酬、倉位權重% 與進出場價記錄跟隨策略的實戰表現（不公開帳戶總金額或戶口號碼）。
"""

from __future__ import annotations

import argparse
import csv
import html
import os
from datetime import datetime
from zoneinfo import ZoneInfo

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_LEDGER_PATH = os.path.join(PROJECT_DIR, "trades_ledger.csv")
FIELDNAMES = [
    "trade_id",
    "market",
    "ticker",
    "name",
    "strategy",
    "entry_date",
    "entry_price",
    "weight_pct",
    "stop_price",
    "exit_date",
    "exit_price",
    "notes",
]


def _normalize_symbol(ticker: str) -> str:
    t = str(ticker or "").strip().upper()
    if ":" in t:
        ex, sym = t.split(":", 1)
        if ex == "HKEX":
            return f"{(sym.lstrip('0') or '0').zfill(4)}.HK"
        return sym.replace(".", "-")
    if t.endswith(".HK"):
        code = t[:-3]
        return f"{(code.lstrip('0') or '0').zfill(4)}.HK" if code.isdigit() else t
    if t.isdigit():
        return f"{(t.lstrip('0') or '0').zfill(4)}.HK"
    return t.replace(".", "-")


def _to_float(val: object, default: float | None = None) -> float | None:
    s = str(val or "").strip()
    if not s:
        return default
    try:
        return float(s)
    except ValueError:
        return default


def load_trades(csv_path: str = DEFAULT_LEDGER_PATH) -> list[dict]:
    """讀取實戰交易 CSV，無檔案時回傳空清單"""
    if not os.path.exists(csv_path):
        return []
    rows: list[dict] = []
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            tk = _normalize_symbol(raw.get("ticker", ""))
            entry_px = _to_float(raw.get("entry_price"))
            if not tk or entry_px is None or entry_px <= 0:
                continue
            exit_px = _to_float(raw.get("exit_price"))
            exit_dt = str(raw.get("exit_date") or "").strip()
            status = "CLOSED" if (exit_px is not None and exit_px > 0) else "OPEN"
            rows.append(
                {
                    "trade_id": str(raw.get("trade_id") or "").strip(),
                    "market": str(raw.get("market") or ("HK" if tk.endswith(".HK") else "US")).strip().upper(),
                    "ticker": tk,
                    "name": str(raw.get("name") or tk).strip(),
                    "strategy": str(raw.get("strategy") or "未分類").strip(),
                    "entry_date": str(raw.get("entry_date") or "").strip(),
                    "entry_price": entry_px,
                    "weight_pct": _to_float(raw.get("weight_pct"), 10.0) or 10.0,
                    "stop_price": _to_float(raw.get("stop_price")),
                    "exit_date": exit_dt,
                    "exit_price": exit_px,
                    "notes": str(raw.get("notes") or "").strip(),
                    "status": status,
                }
            )
    return rows


def save_trades(rows: list[dict], csv_path: str = DEFAULT_LEDGER_PATH) -> None:
    """寫回 trades_ledger.csv"""
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in FIELDNAMES})


def record_trade(
    ticker: str,
    entry_price: float,
    weight_pct: float = 10.0,
    stop_price: float | None = None,
    strategy: str = "US_RS63_VCP",
    name: str = "",
    entry_date: str = "",
    notes: str = "",
    csv_path: str = DEFAULT_LEDGER_PATH,
) -> dict:
    """新增一筆新開倉紀錄"""
    rows = load_trades(csv_path)
    norm_tk = _normalize_symbol(ticker)
    market = "HK" if norm_tk.endswith(".HK") else "US"
    next_num = len(rows) + 1
    trade_id = f"T{next_num:03d}"
    dt_str = entry_date.strip() or datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d")
    new_row = {
        "trade_id": trade_id,
        "market": market,
        "ticker": norm_tk,
        "name": name.strip() or norm_tk,
        "strategy": strategy.strip() or "未分類",
        "entry_date": dt_str,
        "entry_price": round(float(entry_price), 4),
        "weight_pct": round(float(weight_pct), 2),
        "stop_price": round(float(stop_price), 4) if stop_price else None,
        "exit_date": "",
        "exit_price": None,
        "notes": notes.strip(),
        "status": "OPEN",
    }
    rows.append(new_row)
    save_trades(rows, csv_path)
    return new_row


def close_trade(
    trade_id: str,
    exit_price: float,
    exit_date: str = "",
    notes: str = "",
    csv_path: str = DEFAULT_LEDGER_PATH,
) -> dict:
    """平倉更新指定 trade_id"""
    rows = load_trades(csv_path)
    target_id = trade_id.strip().upper()
    dt_str = exit_date.strip() or datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d")
    for r in rows:
        if r["trade_id"].upper() == target_id:
            r["exit_price"] = round(float(exit_price), 4)
            r["exit_date"] = dt_str
            r["status"] = "CLOSED"
            if notes.strip():
                r["notes"] = f"{r['notes']} | {notes.strip()}".strip(" |")
            save_trades(rows, csv_path)
            return r
    raise KeyError(f"找不到交易編號：{trade_id}")


def build_price_map_from_cache(cache_data: dict) -> dict[str, float]:
    """從 daily_scanner 的 scan_cache.json 抽出各代號最新收盤／現價"""
    prices: dict[str, float] = {}
    for key in ("US", "HK", "WEEKLY_US", "WEEKLY_HK"):
        block = cache_data.get(key, {})
        items = block.get("all_items") or block.get("items") or []
        for it in items:
            tk = _normalize_symbol(it.get("ticker", ""))
            px = _to_float(it.get("close"))
            if tk and px is not None and px > 0 and tk not in prices:
                prices[tk] = px
    for tk_raw, it in (cache_data.get("CUSTOM") or {}).items():
        if isinstance(it, dict):
            tk = _normalize_symbol(tk_raw)
            px = _to_float(it.get("close"))
            if tk and px is not None and px > 0 and tk not in prices:
                prices[tk] = px
    return prices


def evaluate_showcase(trades: list[dict], price_map: dict[str, float]) -> dict:
    """計算持有中與已平倉交易績效、勝率及策略分類表現"""
    open_positions: list[dict] = []
    closed_trades: list[dict] = []
    strategy_stats: dict[str, dict] = {}

    def _bucket(strat: str) -> dict:
        return strategy_stats.setdefault(
            strat,
            {"count": 0, "closed": 0, "wins": 0, "weighted_sum": 0.0},
        )

    open_weight_sum = 0.0
    open_weighted_ret = 0.0
    closed_weighted_ret = 0.0

    for t in trades:
        entry_px = t["entry_price"]
        weight = t["weight_pct"]
        b = _bucket(t["strategy"])
        b["count"] += 1

        if t["status"] == "CLOSED" and t["exit_price"]:
            ret_pct = (t["exit_price"] - entry_px) / entry_px * 100.0
            contrib = ret_pct * weight / 100.0
            closed_weighted_ret += contrib
            b["closed"] += 1
            b["weighted_sum"] += contrib
            if ret_pct > 0:
                b["wins"] += 1
            hold_days = None
            if t["entry_date"] and t["exit_date"]:
                try:
                    d0 = datetime.fromisoformat(t["entry_date"][:10]).date()
                    d1 = datetime.fromisoformat(t["exit_date"][:10]).date()
                    hold_days = max(0, (d1 - d0).days)
                except ValueError:
                    hold_days = None
            closed_trades.append({**t, "return_pct": round(ret_pct, 2), "contrib_pct": round(contrib, 2), "hold_days": hold_days})
        else:
            cur_px = price_map.get(t["ticker"])
            ret_pct = ((cur_px - entry_px) / entry_px * 100.0) if (cur_px and cur_px > 0) else None
            contrib = (ret_pct * weight / 100.0) if ret_pct is not None else 0.0
            open_weight_sum += weight
            open_weighted_ret += contrib
            b["weighted_sum"] += contrib
            dist_stop = (
                ((cur_px - t["stop_price"]) / cur_px * 100.0)
                if (cur_px and cur_px > 0 and t.get("stop_price"))
                else None
            )
            open_positions.append(
                {
                    **t,
                    "current_price": cur_px,
                    "return_pct": round(ret_pct, 2) if ret_pct is not None else None,
                    "contrib_pct": round(contrib, 2) if ret_pct is not None else None,
                    "dist_stop_pct": round(dist_stop, 1) if dist_stop is not None else None,
                }
            )

    wins = [c["return_pct"] for c in closed_trades if c["return_pct"] > 0]
    losses = [c["return_pct"] for c in closed_trades if c["return_pct"] <= 0]
    closed_cnt = len(closed_trades)
    win_rate = round(len(wins) / closed_cnt * 100.0, 1) if closed_cnt > 0 else None
    avg_win = round(sum(wins) / len(wins), 2) if wins else None
    avg_loss = round(sum(losses) / len(losses), 2) if losses else None

    return {
        "open_positions": open_positions,
        "closed_trades": list(reversed(closed_trades)),
        "open_count": len(open_positions),
        "closed_count": closed_cnt,
        "open_weight_pct": round(open_weight_sum, 1),
        "open_weighted_return_pct": round(open_weighted_ret, 2),
        "closed_weighted_return_pct": round(closed_weighted_ret, 2),
        "total_weighted_return_pct": round(open_weighted_ret + closed_weighted_ret, 2),
        "win_rate_pct": win_rate,
        "avg_win_pct": avg_win,
        "avg_loss_pct": avg_loss,
        "strategy_stats": strategy_stats,
    }


def _fmt_signed_pct(val: float | None, digits: int = 2) -> tuple[str, str]:
    if val is None:
        return "待更新", ""
    cls = "pos" if val > 0 else ("neg" if val < 0 else "")
    return f"{val:+.{digits}f}%", cls


def render_showcase_html(summary: dict, now_str: str) -> str:
    """生成嵌入 index.html 的公開實戰跟單成績展示區"""
    tot_str, tot_cls = _fmt_signed_pct(summary["total_weighted_return_pct"])
    open_str, open_cls = _fmt_signed_pct(summary["open_weighted_return_pct"])
    win_str = f"{summary['win_rate_pct']:.1f}% ({summary['closed_count']}筆)" if summary["win_rate_pct"] is not None else "暫無已平倉"
    if summary["avg_win_pct"] is not None or summary["avg_loss_pct"] is not None:
        aw = f"+{summary['avg_win_pct']:.1f}%" if summary["avg_win_pct"] is not None else "-"
        al = f"{summary['avg_loss_pct']:.1f}%" if summary["avg_loss_pct"] is not None else "-"
        avg_wl_str = f"{aw} / {al}"
    else:
        avg_wl_str = "待累積"

    strat_pills = ""
    for strat_name, st in summary["strategy_stats"].items():
        s_str, s_cls = _fmt_signed_pct(round(st["weighted_sum"], 2))
        strat_pills += (
            f'<span class="showcase-strat-pill">{html.escape(strat_name)}：'
            f'{st["count"]}筆 (<b class="{s_cls}">{s_str}</b>)</span>'
        )

    open_rows = ""
    for p in summary["open_positions"]:
        ret_s, ret_c = _fmt_signed_pct(p["return_pct"])
        cur_s = f"{p['current_price']:.2f}" if p["current_price"] is not None else "待掃描"
        stop_s = f"{p['stop_price']:.2f}" if p.get("stop_price") else "-"
        if p["dist_stop_pct"] is not None:
            stop_s += f" ({p['dist_stop_pct']:+.1f}%)"
        open_rows += (
            f"<tr>"
            f"<td><b>{html.escape(p['ticker'])}</b> <span style='color:#8b949e;'>{html.escape(p['name'])}</span></td>"
            f"<td><span class='source-tag-pill'>{html.escape(p['strategy'])}</span></td>"
            f"<td>{html.escape(p['entry_date'])}</td>"
            f"<td>{p['entry_price']:.2f}</td>"
            f"<td>{cur_s}</td>"
            f"<td class='{ret_c}'>{ret_s}</td>"
            f"<td>{p['weight_pct']:.1f}%</td>"
            f"<td>{stop_s}</td>"
            f"</tr>"
        )
    if not open_rows:
        open_rows = (
            "<tr><td colspan='8' style='text-align:center; color:#8b949e; padding:16px;'>"
            "帳本已於 2026-12-09 啟用，待錄入第一筆跟從雷達的新開倉交易（使用 <code>python trade_ledger.py buy ...</code> 或更新 <code>trades_ledger.csv</code>）。"
            "</td></tr>"
        )

    closed_rows = ""
    for c in summary["closed_trades"][:20]:
        ret_s, ret_c = _fmt_signed_pct(c["return_pct"])
        hold_s = f"{c['hold_days']}日" if c.get("hold_days") is not None else "-"
        closed_rows += (
            f"<tr>"
            f"<td><b>{html.escape(c['ticker'])}</b></td>"
            f"<td>{html.escape(c['strategy'])}</td>"
            f"<td>{html.escape(c['entry_date'])} → {html.escape(c['exit_date'])} ({hold_s})</td>"
            f"<td>{c['entry_price']:.2f} → {c['exit_price']:.2f}</td>"
            f"<td class='{ret_c}'>{ret_s}</td>"
            f"<td>{c['weight_pct']:.1f}%</td>"
            f"</tr>"
        )

    closed_block = ""
    if closed_rows:
        closed_block = f"""
        <details style="margin-top:10px;">
            <summary style="cursor:pointer; color:#79c0ff; font-size:0.84rem; font-weight:600;">📜 展開已平倉交易紀錄（最近 {min(20, summary['closed_count'])} 筆）</summary>
            <div class="table-wrap" style="margin-top:8px; margin-bottom:4px;">
                <table>
                    <thead><tr><th>代號</th><th>策略</th><th>持有期</th><th>買入 → 賣出價</th><th>單筆報酬%</th><th>倉位%</th></tr></thead>
                    <tbody>{closed_rows}</tbody>
                </table>
            </div>
        </details>
        """

    return f"""
    <section id="section-SHOWCASE" class="showcase-section">
        <div class="intraday-ai-head">
            <div class="intraday-ai-title">
                <span>📊 實戰跟單成績展示 (公開透明紀錄)</span>
                <span class="update-tag">更新：{html.escape(now_str)}｜僅展示倉位%與盈虧%</span>
            </div>
            <span class="update-tag">純策略實證紀錄，非投資建議</span>
        </div>
        <div class="showcase-kpi-grid">
            <div class="showcase-kpi"><div class="showcase-kpi-label">實戰總組合貢獻</div><div class="showcase-kpi-val {tot_cls}">{tot_str}</div></div>
            <div class="showcase-kpi"><div class="showcase-kpi-label">持有中倉位 ({summary['open_count']}隻 / {summary['open_weight_pct']:.0f}%)</div><div class="showcase-kpi-val {open_cls}">{open_str}</div></div>
            <div class="showcase-kpi"><div class="showcase-kpi-label">已平倉勝率</div><div class="showcase-kpi-val">{win_str}</div></div>
            <div class="showcase-kpi"><div class="showcase-kpi-label">平均賺 / 平均蝕</div><div class="showcase-kpi-val">{avg_wl_str}</div></div>
        </div>
        {f'<div class="showcase-strat-row">{strat_pills}</div>' if strat_pills else ''}
        <div class="table-wrap" style="margin-bottom:8px;">
            <table>
                <thead><tr><th>標的</th><th>策略來源</th><th>開倉日</th><th>買入價</th><th>最新價</th><th>浮動盈虧%</th><th>倉位%</th><th>止蝕位 (距離)</th></tr></thead>
                <tbody>{open_rows}</tbody>
            </table>
        </div>
        {closed_block}
    </section>
    """


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="管理實戰跟單公開帳本 (trades_ledger.csv)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_buy = sub.add_parser("buy", help="新增一筆開倉紀錄")
    p_buy.add_argument("--ticker", required=True)
    p_buy.add_argument("--price", type=float, required=True)
    p_buy.add_argument("--weight", type=float, default=10.0)
    p_buy.add_argument("--stop", type=float, default=None)
    p_buy.add_argument("--strategy", default="US_RS63_VCP")
    p_buy.add_argument("--name", default="")
    p_buy.add_argument("--date", default="")
    p_buy.add_argument("--notes", default="")

    p_sell = sub.add_parser("sell", help="平倉指定交易編號")
    p_sell.add_argument("--id", required=True)
    p_sell.add_argument("--price", type=float, required=True)
    p_sell.add_argument("--date", default="")
    p_sell.add_argument("--notes", default="")

    sub.add_parser("list", help="列出目前帳本")
    args = parser.parse_args(argv)

    if args.cmd == "buy":
        row = record_trade(
            ticker=args.ticker,
            entry_price=args.price,
            weight_pct=args.weight,
            stop_price=args.stop,
            strategy=args.strategy,
            name=args.name,
            entry_date=args.date,
            notes=args.notes,
        )
        print(f"[OK] 已新增開倉紀錄 {row['trade_id']}: {row['ticker']} @ {row['entry_price']} (倉位 {row['weight_pct']}%)")
    elif args.cmd == "sell":
        row = close_trade(args.id, exit_price=args.price, exit_date=args.date, notes=args.notes)
        ret = (row["exit_price"] - row["entry_price"]) / row["entry_price"] * 100.0
        print(f"[OK] 已平倉 {row['trade_id']}: {row['ticker']} @ {row['exit_price']} ({ret:+.2f}%)")
    else:
        rows = load_trades()
        if not rows:
            print("帳本目前無紀錄。")
        for r in rows:
            print(f"{r['trade_id']} [{r['status']}] {r['ticker']} | {r['strategy']} | 買:{r['entry_price']} | 賣:{r['exit_price'] or '-'} | 倉位:{r['weight_pct']}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
