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
    "source",
    "entry_date",
    "entry_price",
    "weight_pct",
    "stop_price",
    "exit_date",
    "exit_price",
    "notes",
]

PERSONAL_SOURCE_KEYWORDS = ("PERSONAL", "MANUAL", "SELF", "USER", "HUMAN", "私人", "自主", "個人", "心水")
AI_SOURCE_KEYWORDS = ("AI", "RADAR", "GROK", "BOT", "雷達")


def normalize_trade_source(raw_source: object = "", strategy: str = "", notes: str = "") -> str:
    """將交易決策來源統一正規化為 'AI'（跟隨 AI 建議）或 'PERSONAL'（私人自主決定）"""
    s = str(raw_source or "").strip().upper()
    if s:
        if any(k in s for k in PERSONAL_SOURCE_KEYWORDS):
            return "PERSONAL"
        if any(k in s for k in AI_SOURCE_KEYWORDS):
            return "AI"
    combined = f"{strategy} {notes}".upper()
    if any(k in combined for k in PERSONAL_SOURCE_KEYWORDS):
        return "PERSONAL"
    return "AI"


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
            strat_s = str(raw.get("strategy") or "未分類").strip()
            notes_s = str(raw.get("notes") or "").strip()
            src_s = normalize_trade_source(raw.get("source", ""), strategy=strat_s, notes=notes_s)
            rows.append(
                {
                    "trade_id": str(raw.get("trade_id") or "").strip(),
                    "market": str(raw.get("market") or ("HK" if tk.endswith(".HK") else "US")).strip().upper(),
                    "ticker": tk,
                    "name": str(raw.get("name") or tk).strip(),
                    "strategy": strat_s,
                    "source": src_s,
                    "entry_date": str(raw.get("entry_date") or "").strip(),
                    "entry_price": entry_px,
                    "weight_pct": _to_float(raw.get("weight_pct"), 10.0) or 10.0,
                    "stop_price": _to_float(raw.get("stop_price")),
                    "exit_date": exit_dt,
                    "exit_price": exit_px,
                    "notes": notes_s,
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
    source: str = "AI",
    csv_path: str = DEFAULT_LEDGER_PATH,
) -> dict:
    """新增一筆新開倉紀錄（預設 source='AI'，私人自主買入可傳入 source='PERSONAL'）"""
    rows = load_trades(csv_path)
    norm_tk = _normalize_symbol(ticker)
    market = "HK" if norm_tk.endswith(".HK") else "US"
    next_num = len(rows) + 1
    trade_id = f"T{next_num:03d}"
    dt_str = entry_date.strip() or datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d")
    strat_clean = strategy.strip() or "未分類"
    notes_clean = notes.strip()
    src_norm = normalize_trade_source(source, strategy=strat_clean, notes=notes_clean)
    new_row = {
        "trade_id": trade_id,
        "market": market,
        "ticker": norm_tk,
        "name": name.strip() or norm_tk,
        "strategy": strat_clean,
        "source": src_norm,
        "entry_date": dt_str,
        "entry_price": round(float(entry_price), 4),
        "weight_pct": round(float(weight_pct), 2),
        "stop_price": round(float(stop_price), 4) if stop_price else None,
        "exit_date": "",
        "exit_price": None,
        "notes": notes_clean,
        "status": "OPEN",
    }
    rows.append(new_row)
    save_trades(rows, csv_path)
    return new_row


def tag_trade_source(
    trade_id: str,
    source: str,
    csv_path: str = DEFAULT_LEDGER_PATH,
) -> dict:
    """手動切換某筆交易的來源分類（'AI' 或 'PERSONAL'）"""
    rows = load_trades(csv_path)
    target_id = trade_id.strip().upper()
    norm_src = normalize_trade_source(source)
    for r in rows:
        if r["trade_id"].upper() == target_id:
            r["source"] = norm_src
            save_trades(rows, csv_path)
            return r
    raise KeyError(f"找不到交易編號：{trade_id}")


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


def _evaluate_trade_bucket(trades: list[dict], price_map: dict[str, float]) -> dict:
    """對單一來源分組（AI 或 PERSONAL）計算持有中與已平倉績效、勝率、單筆均報酬及策略表現"""
    open_positions: list[dict] = []
    closed_trades: list[dict] = []
    strategy_stats: dict[str, dict] = {}
    all_trade_rets: list[float] = []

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
            all_trade_rets.append(ret_pct)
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
            if ret_pct is not None:
                all_trade_rets.append(ret_pct)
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
    avg_single_ret = round(sum(all_trade_rets) / len(all_trade_rets), 2) if all_trade_rets else None
    active_win_rate = round(sum(1 for r in all_trade_rets if r > 0) / len(all_trade_rets) * 100.0, 1) if all_trade_rets else None

    return {
        "total_count": len(trades),
        "open_positions": open_positions,
        "closed_trades": list(reversed(closed_trades)),
        "open_count": len(open_positions),
        "closed_count": closed_cnt,
        "open_weight_pct": round(open_weight_sum, 1),
        "open_weighted_return_pct": round(open_weighted_ret, 2),
        "closed_weighted_return_pct": round(closed_weighted_ret, 2),
        "total_weighted_return_pct": round(open_weighted_ret + closed_weighted_ret, 2),
        "win_rate_pct": win_rate,
        "active_win_rate_pct": active_win_rate,
        "avg_single_return_pct": avg_single_ret,
        "avg_win_pct": avg_win,
        "avg_loss_pct": avg_loss,
        "strategy_stats": strategy_stats,
    }


def evaluate_showcase(trades: list[dict], price_map: dict[str, float]) -> dict:
    """
    分離評估「🤖 AI 建議買入」與「👤 私人自主決定」兩本實戰帳：
    預設頂層指標僅計入 source == 'AI' 交易（保持 AI 實戰成績純淨），並附帶 personal 及 PK 比較數據。
    """
    ai_trades = [t for t in trades if normalize_trade_source(t.get("source", ""), t.get("strategy", ""), t.get("notes", "")) == "AI"]
    personal_trades = [t for t in trades if normalize_trade_source(t.get("source", ""), t.get("strategy", ""), t.get("notes", "")) == "PERSONAL"]

    ai_sum = _evaluate_trade_bucket(ai_trades, price_map)
    per_sum = _evaluate_trade_bucket(personal_trades, price_map)

    return {
        **ai_sum,
        "ai": ai_sum,
        "personal": per_sum,
    }


def _fmt_signed_pct(val: float | None, digits: int = 2) -> tuple[str, str]:
    if val is None:
        return "待更新", ""
    cls = "pos" if val > 0 else ("neg" if val < 0 else "")
    return f"{val:+.{digits}f}%", cls


def _render_single_bucket_html(bucket: dict, empty_msg: str) -> str:
    """渲染單一帳本（🤖 AI 或 👤 私人）之 KPI 卡、策略膠囊與持倉／平倉表格"""
    tot_str, tot_cls = _fmt_signed_pct(bucket["total_weighted_return_pct"])
    open_str, open_cls = _fmt_signed_pct(bucket["open_weighted_return_pct"])
    win_str = f"{bucket['win_rate_pct']:.1f}% ({bucket['closed_count']}筆)" if bucket["win_rate_pct"] is not None else "暫無已平倉"
    if bucket["avg_win_pct"] is not None or bucket["avg_loss_pct"] is not None:
        aw = f"+{bucket['avg_win_pct']:.1f}%" if bucket["avg_win_pct"] is not None else "-"
        al = f"{bucket['avg_loss_pct']:.1f}%" if bucket["avg_loss_pct"] is not None else "-"
        avg_wl_str = f"{aw} / {al}"
    else:
        avg_wl_str = "待累積"

    strat_pills = ""
    for strat_name, st in bucket["strategy_stats"].items():
        s_str, s_cls = _fmt_signed_pct(round(st["weighted_sum"], 2))
        strat_pills += (
            f'<span class="showcase-strat-pill">{html.escape(strat_name)}：'
            f'{st["count"]}筆 (<b class="{s_cls}">{s_str}</b>)</span>'
        )

    open_rows = ""
    for p in bucket["open_positions"]:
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
            f"<tr><td colspan='8' style='text-align:center; color:#8b949e; padding:16px;'>{empty_msg}</td></tr>"
        )

    closed_rows = ""
    for c in bucket["closed_trades"][:20]:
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
            <summary style="cursor:pointer; color:#79c0ff; font-size:0.84rem; font-weight:600;">📜 展開已平倉交易紀錄（最近 {min(20, bucket['closed_count'])} 筆）</summary>
            <div class="table-wrap" style="margin-top:8px; margin-bottom:4px;">
                <table>
                    <thead><tr><th>代號</th><th>策略</th><th>持有期</th><th>買入 → 賣出價</th><th>單筆報酬%</th><th>倉位%</th></tr></thead>
                    <tbody>{closed_rows}</tbody>
                </table>
            </div>
        </details>
        """

    return f"""
        <div class="showcase-kpi-grid">
            <div class="showcase-kpi"><div class="showcase-kpi-label">總組合回報貢獻</div><div class="showcase-kpi-val {tot_cls}">{tot_str}</div></div>
            <div class="showcase-kpi"><div class="showcase-kpi-label">持有中倉位 ({bucket['open_count']}隻 / {bucket['open_weight_pct']:.0f}%)</div><div class="showcase-kpi-val {open_cls}">{open_str}</div></div>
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
    """


def _render_pk_compare_html(ai_b: dict, per_b: dict) -> str:
    """渲染 🤖 AI 建議 vs 👤 私人自主決定 並排 PK 成績表"""
    ai_tot_s, ai_tot_c = _fmt_signed_pct(ai_b["total_weighted_return_pct"])
    per_tot_s, per_tot_c = _fmt_signed_pct(per_b["total_weighted_return_pct"])
    ai_avg_s, ai_avg_c = _fmt_signed_pct(ai_b.get("avg_single_return_pct"))
    per_avg_s, per_avg_c = _fmt_signed_pct(per_b.get("avg_single_return_pct"))

    ai_act_wr = f"{ai_b['active_win_rate_pct']:.1f}%" if ai_b.get("active_win_rate_pct") is not None else "待累積"
    per_act_wr = f"{per_b['active_win_rate_pct']:.1f}%" if per_b.get("active_win_rate_pct") is not None else "待累積"
    ai_cls_wr = f"{ai_b['win_rate_pct']:.1f}% ({ai_b['closed_count']}筆)" if ai_b["win_rate_pct"] is not None else "暫無平倉"
    per_cls_wr = f"{per_b['win_rate_pct']:.1f}% ({per_b['closed_count']}筆)" if per_b["win_rate_pct"] is not None else "暫無平倉"

    diff_tot = round(ai_b["total_weighted_return_pct"] - per_b["total_weighted_return_pct"], 2)
    if ai_b.get("total_count", 0) == 0 or per_b.get("total_count", 0) == 0:
        verdict_banner = "⏳ <b>PK 觀察期</b>：AI 帳本與私人帳本已正式分開統計，隨交易樣本累積將自動呈現兩者超額差距。"
    elif diff_tot > 0.05:
        verdict_banner = f"🏆 <b>目前領先：🤖 AI 建議實戰</b>（組合總貢獻領先私人決定 <b class='pos'>{diff_tot:+.2f}%</b>）"
    elif diff_tot < -0.05:
        verdict_banner = f"🏆 <b>目前領先：👤 私人自主決定</b>（組合總貢獻領先 AI 建議 <b class='pos'>{-diff_tot:+.2f}%</b>）"
    else:
        verdict_banner = "🤝 <b>目前戰況：旗鼓相當</b>（兩邊組合總貢獻差距 <= 0.05%）"

    return f"""
        <div class="verdict-banner verdict-neutral" style="margin-top:4px; margin-bottom:12px;">{verdict_banner}</div>
        <div class="table-wrap" style="margin-bottom:8px;">
            <table>
                <thead>
                    <tr>
                        <th>比較維度（純百分比%）</th>
                        <th>🤖 AI 建議買入</th>
                        <th>👤 私人自主決定</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td><b>總出手筆數（持有中 ／ 已平倉）</b></td>
                        <td>{ai_b.get('total_count', 0)} 筆（持 {ai_b['open_count']} ／ 平 {ai_b['closed_count']}）</td>
                        <td>{per_b.get('total_count', 0)} 筆（持 {per_b['open_count']} ／ 平 {per_b['closed_count']}）</td>
                    </tr>
                    <tr>
                        <td><b>實戰總組合回報貢獻%</b></td>
                        <td class="{ai_tot_c}"><b>{ai_tot_s}</b></td>
                        <td class="{per_tot_c}"><b>{per_tot_s}</b></td>
                    </tr>
                    <tr>
                        <td><b>單筆平均回報%（含在倉浮盈虧）</b></td>
                        <td class="{ai_avg_c}">{ai_avg_s}</td>
                        <td class="{per_avg_c}">{per_avg_s}</td>
                    </tr>
                    <tr>
                        <td><b>整體正報酬率%（含在倉＋平倉）</b></td>
                        <td>{ai_act_wr}</td>
                        <td>{per_act_wr}</td>
                    </tr>
                    <tr>
                        <td><b>已平倉落袋勝率%</b></td>
                        <td>{ai_cls_wr}</td>
                        <td>{per_cls_wr}</td>
                    </tr>
                </tbody>
            </table>
        </div>
    """


def render_showcase_html(summary: dict, now_str: str) -> str:
    """生成嵌入 index.html 的實戰成績展示區（方案 A：預設只顯示 🤖 AI 建議，支援切換 👤 私人決定 與 ⚖️ PK 對比）"""
    ai_b = summary.get("ai") or summary
    per_b = summary.get("personal") or _evaluate_trade_bucket([], {})

    ai_cnt = ai_b.get("total_count", ai_b["open_count"] + ai_b["closed_count"])
    per_cnt = per_b.get("total_count", per_b["open_count"] + per_b["closed_count"])

    ai_html = _render_single_bucket_html(
        ai_b,
        "帳本已於 2026-12-09 啟用，待錄入第一筆跟從雷達的新開倉交易（使用 <code>python trade_ledger.py buy ...</code> 或更新 <code>trades_ledger.csv</code>）。",
    )
    per_html = _render_single_bucket_html(
        per_b,
        "目前暫無私人自主決定之持有中倉位（非 AI 推薦之自主買入將自動分流至此獨立統計）。",
    )
    pk_html = _render_pk_compare_html(ai_b, per_b)

    return f"""
    <section id="section-SHOWCASE" class="showcase-section">
        <div class="intraday-ai-head">
            <div class="intraday-ai-title">
                <span>📊 實戰成績檢討（預設僅展示 🤖 AI 建議買入）</span>
                <span class="update-tag">更新：{html.escape(now_str)}｜僅展示倉位%與盈虧%</span>
            </div>
            <span class="update-tag">AI vs 私人分帳獨立統計</span>
        </div>
        <div class="filter-chips" style="margin:8px 0 12px 0;">
            <button type="button" class="filter-btn active" id="sc-btn-AI" onclick="switchShowcaseView('AI')">🤖 AI 建議實戰 ({ai_cnt})</button>
            <button type="button" class="filter-btn" id="sc-btn-PERSONAL" onclick="switchShowcaseView('PERSONAL')">👤 私人自主決定 ({per_cnt})</button>
            <button type="button" class="filter-btn" id="sc-btn-COMPARE" onclick="switchShowcaseView('COMPARE')">⚖️ AI vs 私人 PK 比較</button>
        </div>
        <div id="sc-pane-AI">{ai_html}</div>
        <div id="sc-pane-PERSONAL" style="display:none;">{per_html}</div>
        <div id="sc-pane-COMPARE" style="display:none;">{pk_html}</div>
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
    p_buy.add_argument("--source", default="AI", choices=["AI", "PERSONAL", "ai", "personal"], help="決策來源：AI 或 PERSONAL")
    p_buy.add_argument("--name", default="")
    p_buy.add_argument("--date", default="")
    p_buy.add_argument("--notes", default="")

    p_tag = sub.add_parser("tag", help="更改指定交易編號的來源標籤（AI 或 PERSONAL）")
    p_tag.add_argument("--id", required=True)
    p_tag.add_argument("--source", required=True, choices=["AI", "PERSONAL", "ai", "personal"])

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
            source=args.source,
        )
        print(f"[OK] 已新增開倉紀錄 {row['trade_id']} [{row['source']}]: {row['ticker']} @ {row['entry_price']} (倉位 {row['weight_pct']}%)")
    elif args.cmd == "tag":
        row = tag_trade_source(args.id, args.source)
        print(f"[OK] 已將 {row['trade_id']} ({row['ticker']}) 歸類為 [{row['source']}]")
    elif args.cmd == "sell":
        row = close_trade(args.id, exit_price=args.price, exit_date=args.date, notes=args.notes)
        ret = (row["exit_price"] - row["entry_price"]) / row["entry_price"] * 100.0
        print(f"[OK] 已平倉 {row['trade_id']}: {row['ticker']} @ {row['exit_price']} ({ret:+.2f}%)")
    else:
        rows = load_trades()
        if not rows:
            print("帳本目前無紀錄。")
        for r in rows:
            print(f"{r['trade_id']} [{r['status']}|{r.get('source', 'AI')}] {r['ticker']} | {r['strategy']} | 買:{r['entry_price']} | 賣:{r['exit_price'] or '-'} | 倉位:{r['weight_pct']}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
