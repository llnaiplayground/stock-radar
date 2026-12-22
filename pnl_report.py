# -*- coding: utf-8 -*-
"""
pnl_report.py - 方案 A：0-Token 富途雲端 MCP 真實每週／每月扣費賺蝕報告引擎

設計與私隱原則：
1. 100% 唯讀呼叫富途官方雲端 MCP（account_fills_history / account_order_fees / account_cash_logs / account_positions），
   零 AI Token 消耗、零落單權限。
2. 所有含真實金額、股數、手續費與盈虧數字之報表與快取一律存放於倉庫外：
   %LOCALAPPDATA%/stock-radar/reports/（pnl_*.html / pnl_*.csv / order_fees_cache.json / pnl_schedule_state.json），
   嚴禁寫入 GitHub 公開倉庫。
3. 採用嚴格 FIFO（先進先出）配對並按 order_id 股數比例精準分攤富途真實逐項收費
   （佣金、平台費、印花稅、交收費、交易徵費、SFC/FRC 徵費、美股監管費），絕不重複扣費或估數。
4. 支援私密 Telegram 精簡簡報 ＋ 本機完整深色 HTML 儀表板 ＋ Excel UTF-8 BOM CSV 明細，
   並接入既有每 30 分鐘背景排程自動觸發每週六週報與每月 1 號月報（休眠後開機自動補跑）。
"""

from __future__ import annotations

import argparse
import calendar
import csv
import html
import json
import os
import sys
import webbrowser
from collections import defaultdict, deque
from datetime import date, datetime, time as dt_time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from analyzer import normalize_ticker_for_yf  # noqa: E402
from futu_mcp_client import (  # noqa: E402
    FutuMcpClient,
    _extract_mcp_data,
    _normalize_futu_code,
    _to_float,
)
from hk_intraday_radar import _post_telegram_message  # noqa: E402
from trade_ledger import load_trades  # noqa: E402

HK_TZ = ZoneInfo("Asia/Hong_Kong")
LOCAL_APPDATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "stock-radar",
)
REPORTS_DIR = os.path.join(LOCAL_APPDATA_DIR, "reports")
FEES_CACHE_PATH = os.path.join(REPORTS_DIR, "order_fees_cache.json")
PNL_SCHEDULE_STATE_PATH = os.path.join(REPORTS_DIR, "pnl_schedule_state.json")
DEFAULT_USD_TO_HKD = 7.78
FIFO_LOOKBACK_DAYS = 90
MOBILE_DIVIDER = "━━━━━━━━━━━━━━"
MOBILE_SUB_DIVIDER = "──────────────"

# 歸類富途逐項收費名稱至統一中文科目
FEE_CATEGORY_MAP: tuple[tuple[tuple[str, ...], str], ...] = (
    (("commission", "佣金"), "佣金"),
    (("platform", "平台"), "平台費"),
    (("stamp", "印花"), "印花稅"),
    (("settlement", "交收"), "交收費"),
    (("sfc", "frc", "trading fee", "levy", "徵費", "交易費"), "交易及監管徵費"),
    (("consolidated audit", "sec ", "taf", "cat", "監管"), "美股監管費"),
)


def classify_fee_item(raw_type: str) -> str:
    low = str(raw_type or "").strip().lower()
    for keys, label in FEE_CATEGORY_MAP:
        if any(k in low for k in keys):
            return label
    return "其他雜費"


def _parse_ts_to_hk_dt(raw_ts: Any) -> datetime | None:
    if raw_ts in (None, ""):
        return None
    if isinstance(raw_ts, (int, float)) or (isinstance(raw_ts, str) and raw_ts.isdigit()):
        val = int(raw_ts)
        if val > 10**14:  # microseconds
            return datetime.fromtimestamp(val / 1_000_000.0, tz=HK_TZ)
        if val > 10**11:  # milliseconds
            return datetime.fromtimestamp(val / 1_000.0, tz=HK_TZ)
        return datetime.fromtimestamp(val, tz=HK_TZ)
    try:
        dt = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=HK_TZ)
        return dt.astimezone(HK_TZ)
    except ValueError:
        return None


def _is_valid_fill_status(raw_status: Any) -> bool:
    s = str(raw_status or "").strip().upper()
    if not s:
        return True
    return s in ("OK", "FILLED", "FILLED_ALL", "PARTIAL_FILLED", "NORMAL", "COMPLETE", "COMPLETED")


def _select_active_account_id(client: FutuMcpClient) -> str:
    acc_data = _extract_mcp_data(client.call_tool("account_authorized_trd_accs"))
    accounts = acc_data.get("accounts") if isinstance(acc_data, dict) else (acc_data if isinstance(acc_data, list) else [])
    if not accounts:
        raise RuntimeError("富途 MCP 未回傳授權交易帳戶。")
    for acc in accounts:
        acc_id = str(acc.get("account_id_str") or acc.get("acc_id") or "").strip()
        if not acc_id:
            continue
        try:
            pos = _extract_mcp_data(client.call_tool("account_positions", {"acc_id": acc_id}))
            if isinstance(pos, list) and len(pos) > 0:
                return acc_id
        except Exception:
            continue
    return str(accounts[0].get("account_id_str") or accounts[0].get("acc_id") or "").strip()


def fetch_fills_history_paginated(
    client: FutuMcpClient,
    acc_id: str,
    trd_market: str,
    start_dt: datetime,
    end_dt: datetime,
    max_pages: int = 20,
) -> list[dict[str, Any]]:
    """分頁拉取富途指定市場歷史成交紀錄（去重 deal_id，僅保留有效成交）"""
    start_us = str(int(start_dt.timestamp() * 1_000_000))
    end_us = str(int(end_dt.timestamp() * 1_000_000))
    seen_deals: set[str] = set()
    fills_out: list[dict[str, Any]] = []
    page_flag = ""

    for _ in range(max_pages):
        args: dict[str, Any] = {
            "acc_id": acc_id,
            "trd_market": trd_market,
            "start": start_us,
            "end": end_us,
            "page_size": 50,
        }
        if page_flag:
            args["page_flag"] = page_flag
        payload = _extract_mcp_data(client.call_tool("account_fills_history", args))
        if isinstance(payload, dict):
            rows = payload.get("order_fills") or payload.get("fills") or []
            next_flag = str(payload.get("page_flag") or "").strip()
            completed = bool(payload.get("completed")) if "completed" in payload else (not next_flag)
        elif isinstance(payload, list):
            rows = payload
            next_flag = ""
            completed = True
        else:
            break

        if not isinstance(rows, list) or not rows:
            break

        for r in rows:
            if not isinstance(r, dict):
                continue
            if not _is_valid_fill_status(r.get("status")):
                continue
            deal_id = str(r.get("deal_id") or f"{r.get('order_id')}:{r.get('create_time')}:{r.get('qty')}:{r.get('price')}")
            if deal_id in seen_deals:
                continue
            seen_deals.add(deal_id)
            qty = _to_float(r.get("qty"))
            price = _to_float(r.get("price"))
            if qty <= 0 or price <= 0:
                continue
            tk, mkt = _normalize_futu_code(str(r.get("code") or ""))
            mkt_final = mkt if mkt in ("HK", "US") else trd_market
            dt_hk = _parse_ts_to_hk_dt(r.get("create_time")) or _parse_ts_to_hk_dt(r.get("update_time"))
            if dt_hk is None:
                continue
            side_raw = str(r.get("trd_side") or "").strip().upper()
            side = "SELL" if "SELL" in side_raw else ("BUY" if "BUY" in side_raw else "")
            if not side:
                continue
            fills_out.append(
                {
                    "deal_id": deal_id,
                    "order_id": str(r.get("order_id") or "").strip(),
                    "market": mkt_final,
                    "currency": "HKD" if mkt_final == "HK" else "USD",
                    "ticker": tk,
                    "name": str(r.get("stock_name") or tk).strip(),
                    "side": side,
                    "qty": qty,
                    "price": price,
                    "ts_hk": dt_hk,
                    "trade_date": dt_hk.strftime("%Y-%m-%d"),
                }
            )

        if completed or not next_flag or next_flag == page_flag:
            break
        page_flag = next_flag

    fills_out.sort(key=lambda x: (x["ts_hk"], x["side"], x["deal_id"]))
    return fills_out


def _load_json_dict(path: str) -> dict[str, Any]:
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _save_json_dict(path: str, data: dict[str, Any]) -> None:
    if not path:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def fetch_order_fees_cached(
    client: FutuMcpClient,
    acc_id: str,
    order_ids: list[str],
    cache_path: str = FEES_CACHE_PATH,
) -> dict[str, dict[str, Any]]:
    """逐張 order_id 查詢富途真實收費明細，並永久快取至倉庫外（歷史單不重複查詢）"""
    cache = _load_json_dict(cache_path)
    out: dict[str, dict[str, Any]] = {}
    dirty = False

    for oid_raw in dict.fromkeys(str(o).strip() for o in order_ids if str(o).strip()):
        if oid_raw in cache and isinstance(cache[oid_raw], dict) and "total_fee" in cache[oid_raw]:
            out[oid_raw] = cache[oid_raw]
            continue
        try:
            fd = _extract_mcp_data(client.call_tool("account_order_fees", {"acc_id": acc_id, "order_id": oid_raw}))
            if not isinstance(fd, dict):
                continue
            cur = str(fd.get("currency") or "").strip().upper()
            total_fee = _to_float(fd.get("total_fee"))
            breakdown: dict[str, float] = {}
            sum_items = 0.0
            for fi in fd.get("fees") or []:
                if not isinstance(fi, dict):
                    continue
                amt = _to_float(fi.get("amount"))
                if amt == 0:
                    continue
                cat = classify_fee_item(str(fi.get("type") or ""))
                breakdown[cat] = round(breakdown.get(cat, 0.0) + amt, 4)
                sum_items += amt
            if total_fee <= 0 and sum_items > 0:
                total_fee = sum_items
            entry = {
                "order_id": oid_raw,
                "currency": cur,
                "total_fee": round(total_fee, 4),
                "breakdown": breakdown,
            }
            cache[oid_raw] = entry
            out[oid_raw] = entry
            dirty = True
        except Exception:
            out[oid_raw] = {"order_id": oid_raw, "currency": "", "total_fee": 0.0, "breakdown": {}, "missing": True}

    if dirty:
        _save_json_dict(cache_path, cache)
    return out


def fetch_cash_logs_non_trade(
    client: FutuMcpClient,
    acc_id: str,
    start_dt: datetime,
    end_dt: datetime,
    max_pages: int = 10,
) -> list[dict[str, Any]]:
    """讀取期內股息／利息／雜項現金流（排除股票買賣交收本金，免與已實現賺蝕重複）"""
    begin_us = int(start_dt.timestamp() * 1_000_000)
    end_us = int(end_dt.timestamp() * 1_000_000)
    non_trade_keywords = ("股息", "紅利", "分紅", "利息", "息", "dividend", "interest", "coupon", "withholding", "預扣", "adr", "保管", "custody")
    items: list[dict[str, Any]] = []
    page_flag = ""

    for _ in range(max_pages):
        args: dict[str, Any] = {
            "acc_id": acc_id,
            "begin_time": begin_us,
            "end_time": end_us,
            "page_size": 20,
        }
        if page_flag:
            args["page_flag"] = page_flag
        try:
            payload = _extract_mcp_data(client.call_tool("account_cash_logs", args))
        except Exception:
            break
        if not isinstance(payload, dict):
            break
        logs = payload.get("cash_logs") or []
        next_flag = str(payload.get("page_flag") or "").strip()
        completed = bool(payload.get("completed")) if "completed" in payload else (not next_flag)
        for row in logs:
            if not isinstance(row, dict):
                continue
            tx_name = str(row.get("transaction_name") or "").strip()
            low = tx_name.lower()
            if not any(kw in low for kw in non_trade_keywords):
                continue
            chg = _to_float(row.get("cash_change"))
            dt_hk = _parse_ts_to_hk_dt(row.get("created_time"))
            items.append(
                {
                    "date": dt_hk.strftime("%Y-%m-%d") if dt_hk else "",
                    "transaction_name": tx_name,
                    "symbol": str(row.get("symbol") or "").strip(),
                    "cash_change": round(chg, 2),
                }
            )
        if completed or not next_flag or next_flag == page_flag:
            break
        page_flag = next_flag
    return items


def _match_ledger_source(
    ticker: str,
    exit_date: str,
    entry_date: str,
    ledger_trades: list[dict[str, Any]],
) -> str:
    """比對 trades_ledger.csv 區分 AI 建議 vs 私人操作（優先平倉日 ±2 日，其次開倉日 ±2 日）"""
    norm_tk = normalize_ticker_for_yf(ticker)
    try:
        x_dt = datetime.strptime(exit_date[:10], "%Y-%m-%d").date()
    except ValueError:
        x_dt = None
    try:
        e_dt = datetime.strptime(entry_date[:10], "%Y-%m-%d").date()
    except ValueError:
        e_dt = None

    for t in ledger_trades:
        if normalize_ticker_for_yf(str(t.get("ticker") or "")) != norm_tk:
            continue
        t_exit = str(t.get("exit_date") or "").strip()[:10]
        if t_exit and x_dt:
            try:
                if abs((datetime.strptime(t_exit, "%Y-%m-%d").date() - x_dt).days) <= 2:
                    return str(t.get("source") or "OTHER").upper()
            except ValueError:
                pass

    for t in ledger_trades:
        if normalize_ticker_for_yf(str(t.get("ticker") or "")) != norm_tk:
            continue
        t_entry = str(t.get("entry_date") or "").strip()[:10]
        if t_entry and e_dt:
            try:
                if abs((datetime.strptime(t_entry, "%Y-%m-%d").date() - e_dt).days) <= 2:
                    return str(t.get("source") or "OTHER").upper()
            except ValueError:
                pass
    return "OTHER"


def _to_hkd(amount: float, currency: str, usd_to_hkd: float) -> float:
    return amount * usd_to_hkd if str(currency or "").upper() == "USD" else amount


def compute_fifo_pnl_report(
    fills: list[dict[str, Any]],
    order_fees: dict[str, dict[str, Any]],
    start_date: date,
    end_date: date,
    period_key: str,
    period_label: str,
    ledger_trades: list[dict[str, Any]] | None = None,
    usd_to_hkd: float = DEFAULT_USD_TO_HKD,
    open_positions_summary: list[dict[str, Any]] | None = None,
    non_trade_cash_logs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    嚴格執行 FIFO 批次配對並精準按成交股數比例分攤每張 order_id 的真實費用。
    回傳完整結構化報告 dict（含總覽、港美分項、AI vs 私人分項、費用科目拆解與逐筆明細）。
    """
    ledger = ledger_trades or []

    # 1) 統計每張 order_id 總成交股數，避免分批成交重複扣除整張單費用
    order_total_qty: dict[str, float] = defaultdict(float)
    for f in fills:
        oid = str(f.get("order_id") or "").strip()
        if oid:
            order_total_qty[oid] += float(f["qty"])

    def _alloc_fee(fill: dict[str, Any]) -> tuple[float, dict[str, float], str]:
        oid = str(fill.get("order_id") or "").strip()
        if not oid or oid not in order_fees:
            return 0.0, {}, str(fill.get("currency") or "HKD")
        f_info = order_fees[oid]
        tot_q = order_total_qty.get(oid) or float(fill["qty"])
        ratio = (float(fill["qty"]) / tot_q) if tot_q > 0 else 1.0
        cur = str(f_info.get("currency") or fill.get("currency") or "HKD").upper()
        alloc_total = float(f_info.get("total_fee") or 0.0) * ratio
        alloc_bd = {k: float(v) * ratio for k, v in (f_info.get("breakdown") or {}).items()}
        return alloc_total, alloc_bd, cur

    # 2) 按時間排序跑 FIFO 隊列，並同步累計「報告期內」真實發生之總費用與科目
    sorted_fills = sorted(fills, key=lambda x: (x["ts_hk"], x["side"], x["deal_id"]))
    queues: dict[tuple[str, str], deque[dict[str, Any]]] = defaultdict(deque)
    matched_trades: list[dict[str, Any]] = []

    period_cash_fees_hkd = 0.0
    period_fee_breakdown_hkd: dict[str, float] = defaultdict(float)
    period_fee_breakdown_by_mkt: dict[str, dict[str, float]] = {"HK": defaultdict(float), "US": defaultdict(float)}
    period_turnover_hkd = 0.0
    period_unmatched_buy_fees_hkd = 0.0
    period_buy_count = 0
    period_sell_count = 0

    # 先找出每一筆 BUY 在 FIFO 配對結束後是否仍有剩餘（用來分辨期內未平倉買單手續費）
    all_buys_in_period: list[dict[str, Any]] = []

    for f in sorted_fills:
        f_date = datetime.strptime(f["trade_date"], "%Y-%m-%d").date()
        in_period = start_date <= f_date <= end_date
        f_fee, f_bd, f_cur = _alloc_fee(f)
        mkt = str(f["market"]).upper()
        cur = str(f.get("currency") or ("HKD" if mkt == "HK" else "USD")).upper()
        qty = float(f["qty"])
        price = float(f["price"])

        if in_period:
            period_turnover_hkd += _to_hkd(qty * price, cur, usd_to_hkd)
            period_cash_fees_hkd += _to_hkd(f_fee, f_cur, usd_to_hkd)
            for cat, amt in f_bd.items():
                hkd_amt = _to_hkd(amt, f_cur, usd_to_hkd)
                period_fee_breakdown_hkd[cat] += hkd_amt
                period_fee_breakdown_by_mkt[mkt][cat] += hkd_amt
            if f["side"] == "BUY":
                period_buy_count += 1
            else:
                period_sell_count += 1

        key = (mkt, f["ticker"])
        if f["side"] == "BUY":
            lot = {
                "ticker": f["ticker"],
                "name": f["name"],
                "market": mkt,
                "currency": cur,
                "entry_date": f["trade_date"],
                "entry_dt": f["ts_hk"],
                "entry_price": price,
                "orig_qty": qty,
                "rem_qty": qty,
                "fee_per_share": (f_fee / qty) if qty > 0 else 0.0,
                "fee_currency": f_cur,
                "in_period": in_period,
            }
            queues[key].append(lot)
            if in_period:
                all_buys_in_period.append(lot)
        else:
            rem_sell = qty
            sell_fee_per_share = (f_fee / qty) if qty > 0 else 0.0
            agg_qty = 0.0
            agg_buy_notional = 0.0
            agg_buy_fee = 0.0
            agg_sell_fee = 0.0
            first_entry_date = ""
            earliest_entry_dt = None

            while rem_sell > 1e-9 and queues[key]:
                lot = queues[key][0]
                take = min(rem_sell, lot["rem_qty"])
                lot["rem_qty"] -= take
                rem_sell -= take
                if not first_entry_date:
                    first_entry_date = lot["entry_date"]
                    earliest_entry_dt = lot["entry_dt"]
                agg_qty += take
                agg_buy_notional += take * lot["entry_price"]
                agg_buy_fee += take * lot["fee_per_share"]
                agg_sell_fee += take * sell_fee_per_share
                if lot["rem_qty"] <= 1e-9:
                    queues[key].popleft()

            if in_period and agg_qty > 0:
                avg_entry = agg_buy_notional / agg_qty
                gross = agg_qty * (price - avg_entry)
                tot_fee = agg_buy_fee + agg_sell_fee
                net = gross - tot_fee
                net_pct = (net / agg_buy_notional * 100.0) if agg_buy_notional > 0 else 0.0
                hold_days = (f["ts_hk"].date() - earliest_entry_dt.date()).days if earliest_entry_dt else None
                src = _match_ledger_source(f["ticker"], f["trade_date"], first_entry_date, ledger)
                matched_trades.append(
                    {
                        "market": mkt,
                        "currency": cur,
                        "ticker": f["ticker"],
                        "name": f["name"],
                        "source": src,
                        "entry_date": first_entry_date,
                        "exit_date": f["trade_date"],
                        "hold_days": hold_days,
                        "qty": round(agg_qty, 4),
                        "avg_entry_price": round(avg_entry, 4),
                        "exit_price": round(price, 4),
                        "gross_pnl": round(gross, 2),
                        "buy_fee": round(agg_buy_fee, 2),
                        "sell_fee": round(agg_sell_fee, 2),
                        "total_fee": round(tot_fee, 2),
                        "net_pnl": round(net, 2),
                        "net_return_pct": round(net_pct, 2),
                        "gross_pnl_hkd": round(_to_hkd(gross, cur, usd_to_hkd), 2),
                        "total_fee_hkd": round(_to_hkd(tot_fee, cur, usd_to_hkd), 2),
                        "net_pnl_hkd": round(_to_hkd(net, cur, usd_to_hkd), 2),
                    }
                )

    for lot in all_buys_in_period:
        if lot["rem_qty"] > 1e-9:
            period_unmatched_buy_fees_hkd += _to_hkd(lot["rem_qty"] * lot["fee_per_share"], lot["fee_currency"], usd_to_hkd)

    # 3) 彙整指標
    def _summarize_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
        gross_h = sum(r["gross_pnl_hkd"] for r in rows)
        fee_h = sum(r["total_fee_hkd"] for r in rows)
        net_h = sum(r["net_pnl_hkd"] for r in rows)
        wins = [r["net_pnl_hkd"] for r in rows if r["net_pnl_hkd"] > 0]
        losses = [r["net_pnl_hkd"] for r in rows if r["net_pnl_hkd"] <= 0]
        win_rate = round(len(wins) / len(rows) * 100.0, 1) if rows else None
        sum_loss = abs(sum(losses))
        pf = round(sum(wins) / sum_loss, 2) if sum_loss > 0 else (99.0 if wins else None)
        return {
            "count": len(rows),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate_pct": win_rate,
            "profit_factor": pf,
            "gross_pnl_hkd": round(gross_h, 2),
            "total_fee_hkd": round(fee_h, 2),
            "net_pnl_hkd": round(net_h, 2),
        }

    def _summarize_native(rows: list[dict[str, Any]], cur: str) -> dict[str, float]:
        sub = [r for r in rows if r["currency"] == cur]
        return {
            "count": len(sub),
            "gross_pnl": round(sum(r["gross_pnl"] for r in sub), 2),
            "total_fee": round(sum(r["total_fee"] for r in sub), 2),
            "net_pnl": round(sum(r["net_pnl"] for r in sub), 2),
        }

    total_sum = _summarize_group(matched_trades)
    by_market = {
        "HK": {**_summarize_group([r for r in matched_trades if r["market"] == "HK"]), "native": _summarize_native(matched_trades, "HKD")},
        "US": {**_summarize_group([r for r in matched_trades if r["market"] == "US"]), "native": _summarize_native(matched_trades, "USD")},
    }
    by_source = {
        "AI": _summarize_group([r for r in matched_trades if r["source"] == "AI"]),
        "PERSONAL": _summarize_group([r for r in matched_trades if r["source"] == "PERSONAL"]),
        "OTHER": _summarize_group([r for r in matched_trades if r["source"] not in ("AI", "PERSONAL")]),
    }

    fee_ratio_of_turnover = round(period_cash_fees_hkd / period_turnover_hkd * 100.0, 3) if period_turnover_hkd > 0 else 0.0
    fee_drag_of_gross = (
        round(total_sum["total_fee_hkd"] / abs(total_sum["gross_pnl_hkd"]) * 100.0, 1)
        if abs(total_sum["gross_pnl_hkd"]) > 0
        else None
    )

    best_trade = max(matched_trades, key=lambda r: r["net_pnl_hkd"]) if matched_trades else None
    worst_trade = min(matched_trades, key=lambda r: r["net_pnl_hkd"]) if matched_trades else None

    return {
        "period_key": period_key,
        "period_label": period_label,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "usd_to_hkd": usd_to_hkd,
        "generated_at_hk": datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M HKT"),
        "summary": total_sum,
        "period_cash_fees_hkd": round(period_cash_fees_hkd, 2),
        "period_unmatched_buy_fees_hkd": round(period_unmatched_buy_fees_hkd, 2),
        "period_turnover_hkd": round(period_turnover_hkd, 2),
        "period_buy_count": period_buy_count,
        "period_sell_count": period_sell_count,
        "fee_ratio_of_turnover_pct": fee_ratio_of_turnover,
        "fee_drag_of_gross_pct": fee_drag_of_gross,
        "fee_breakdown_hkd": {k: round(v, 2) for k, v in sorted(period_fee_breakdown_hkd.items(), key=lambda x: -x[1])},
        "fee_breakdown_by_mkt_hkd": {
            m: {k: round(v, 2) for k, v in sorted(d.items(), key=lambda x: -x[1])}
            for m, d in period_fee_breakdown_by_mkt.items()
        },
        "by_market": by_market,
        "by_source": by_source,
        "best_trade": best_trade,
        "worst_trade": worst_trade,
        "trades": sorted(matched_trades, key=lambda r: (r["exit_date"], r["ticker"]), reverse=True),
        "open_positions": open_positions_summary or [],
        "non_trade_cash_logs": non_trade_cash_logs or [],
    }


def _fmt_hkd(val: float, signed: bool = False) -> str:
    if signed:
        return f"+HK${val:,.2f}" if val >= 0 else f"-HK${abs(val):,.2f}"
    return f"HK${val:,.2f}"


def _fmt_cur(val: float, cur: str, signed: bool = False) -> str:
    prefix = "US$" if str(cur).upper() == "USD" else "HK$"
    if signed:
        return f"+{prefix}{val:,.2f}" if val >= 0 else f"-{prefix}{abs(val):,.2f}"
    return f"{prefix}{val:,.2f}"


def format_pnl_telegram_message(report: dict[str, Any], html_filename: str = "") -> str:
    """產出手機易讀 Telegram HTML 私密扣費賺蝕簡報"""
    s = report["summary"]
    hk = report["by_market"]["HK"]
    us = report["by_market"]["US"]
    ai_s = report["by_source"]["AI"]
    per_s = report["by_source"]["PERSONAL"]
    oth_s = report["by_source"]["OTHER"]

    net_icon = "🟢" if s["net_pnl_hkd"] >= 0 else "🔴"
    wr_txt = f"{s['win_rate_pct']:.1f}%" if s["win_rate_pct"] is not None else "暫無平倉"
    pf_txt = f"{s['profit_factor']:.2f}" if s["profit_factor"] is not None else "-"
    drag_txt = f"（佔已實現毛利 {report['fee_drag_of_gross_pct']:.1f}%）" if report.get("fee_drag_of_gross_pct") is not None else ""

    lines = [
        f"💰 <b>【Stock-Radar 扣費真實賺蝕報告】</b>",
        f"📅 區間：{html.escape(report['period_label'])}（{report['start_date']} 至 {report['end_date']}）",
        MOBILE_DIVIDER,
        "",
        f"<b>{net_icon} 總覽（統一折算 HKD｜1 USD ≈ {report['usd_to_hkd']} HKD）</b>",
        f"• 毛賺蝕（未扣費）：<b>{_fmt_hkd(s['gross_pnl_hkd'], signed=True)}</b>",
        f"• 已平倉配對費用：<b>-{_fmt_hkd(s['total_fee_hkd'])}</b>{drag_txt}",
        f"• <b>真實淨賺蝕：{_fmt_hkd(s['net_pnl_hkd'], signed=True)}</b>",
        f"• 已平倉筆數：{s['count']} 筆（勝率 <b>{wr_txt}</b>｜PF <b>{pf_txt}</b>）",
        f"• 期內總實付費用（含未平倉買單）：{_fmt_hkd(report['period_cash_fees_hkd'])}（費率 {report['fee_ratio_of_turnover_pct']:.3f}%）",
    ]

    if report.get("fee_breakdown_hkd"):
        lines.extend(["", MOBILE_SUB_DIVIDER, "", "<b>🧾 期內費用拆解（HKD）</b>"])
        for cat, amt in list(report["fee_breakdown_hkd"].items())[:6]:
            lines.append(f"• {html.escape(cat)}：{_fmt_hkd(amt)}")

    lines.extend([
        "",
        MOBILE_SUB_DIVIDER,
        "",
        "<b>🌏 港美市場扣費對比</b>",
        f"• 🇭🇰 港股：{hk['count']} 筆｜淨 <b>{_fmt_cur(hk['native']['net_pnl'], 'HKD', signed=True)}</b>（費 {_fmt_cur(hk['native']['total_fee'], 'HKD')}）",
        f"• 🇺🇸 美股：{us['count']} 筆｜淨 <b>{_fmt_cur(us['native']['net_pnl'], 'USD', signed=True)}</b>（費 {_fmt_cur(us['native']['total_fee'], 'USD')}）",
    ])

    lines.extend([
        "",
        MOBILE_SUB_DIVIDER,
        "",
        "<b>⚔️ AI 建議 vs 私人操作（扣費後）</b>",
        f"• 🤖 AI：{ai_s['count']} 筆｜淨 <b>{_fmt_hkd(ai_s['net_pnl_hkd'], signed=True)}</b>",
        f"• 👤 私人：{per_s['count']} 筆｜淨 <b>{_fmt_hkd(per_s['net_pnl_hkd'], signed=True)}</b>",
    ])
    if oth_s["count"] > 0:
        lines.append(f"• ⚪ 其他／未分類：{oth_s['count']} 筆｜淨 <b>{_fmt_hkd(oth_s['net_pnl_hkd'], signed=True)}</b>")

    best = report.get("best_trade")
    worst = report.get("worst_trade")
    if best or worst:
        lines.extend(["", MOBILE_SUB_DIVIDER, "", "<b>🏆 焦點交易（扣費淨額）</b>"])
        if best:
            lines.append(f"• 最佳：<b>{html.escape(best['ticker'])}</b> {_fmt_cur(best['net_pnl'], best['currency'], signed=True)} ({best['net_return_pct']:+.2f}%)")
        if worst and worst is not best:
            lines.append(f"• 最差：<b>{html.escape(worst['ticker'])}</b> {_fmt_cur(worst['net_pnl'], worst['currency'], signed=True)} ({worst['net_return_pct']:+.2f}%)")

    if html_filename:
        lines.extend([
            "",
            MOBILE_DIVIDER,
            f"📁 完整明細已安全存於本機倉庫外：\n<code>{html.escape(html_filename)}</code>",
        ])
    return "\n".join(lines)


def write_local_pnl_reports(report: dict[str, Any], reports_dir: str = REPORTS_DIR) -> dict[str, str]:
    """將完整逐筆 HTML 儀表板與 Excel UTF-8 BOM CSV 寫入倉庫外私密資料夾"""
    os.makedirs(reports_dir, exist_ok=True)
    safe_key = "".join(ch if (ch.isalnum() or ch in ("-", "_")) else "_" for ch in report["period_key"])
    html_path = os.path.join(reports_dir, f"pnl_{safe_key}.html")
    csv_path = os.path.join(reports_dir, f"pnl_{safe_key}.csv")

    # 1) CSV (UTF-8 BOM 方便 Excel 直接開)
    csv_fields = [
        "market", "ticker", "name", "source", "entry_date", "exit_date", "hold_days",
        "qty", "avg_entry_price", "exit_price", "currency",
        "gross_pnl", "buy_fee", "sell_fee", "total_fee", "net_pnl", "net_return_pct",
        "gross_pnl_hkd", "total_fee_hkd", "net_pnl_hkd",
    ]
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=csv_fields)
        w.writeheader()
        for r in report["trades"]:
            w.writerow({k: r.get(k, "") for k in csv_fields})

    # 2) 純靜態本機深色 HTML 儀表板（零外部 CDN、零洩漏風險）
    s = report["summary"]
    net_cls = "pos" if s["net_pnl_hkd"] >= 0 else "neg"
    fee_rows = "".join(
        f"<tr><td>{html.escape(cat)}</td><td class='num'>{_fmt_hkd(amt)}</td>"
        f"<td class='num'>{(amt / report['period_cash_fees_hkd'] * 100.0):.1f}%</td></tr>"
        for cat, amt in report["fee_breakdown_hkd"].items()
    ) if report["period_cash_fees_hkd"] > 0 else "<tr><td colspan='3' class='muted'>期內無交易收費</td></tr>"

    trade_rows = ""
    for r in report["trades"]:
        rc = "pos" if r["net_pnl"] >= 0 else "neg"
        trade_rows += (
            f"<tr><td>{html.escape(r['exit_date'])}</td>"
            f"<td><b>{html.escape(r['ticker'])}</b> <span class='muted'>{html.escape(r['name'])}</span></td>"
            f"<td>{html.escape(r['source'])}</td>"
            f"<td class='num'>{r['qty']:g}</td>"
            f"<td class='num'>{r['avg_entry_price']:.2f} → {r['exit_price']:.2f}</td>"
            f"<td class='num'>{_fmt_cur(r['gross_pnl'], r['currency'], signed=True)}</td>"
            f"<td class='num neg'>-{_fmt_cur(r['total_fee'], r['currency'])}</td>"
            f"<td class='num {rc}'><b>{_fmt_cur(r['net_pnl'], r['currency'], signed=True)}</b> ({r['net_return_pct']:+.2f}%)</td></tr>"
        )
    if not trade_rows:
        trade_rows = "<tr><td colspan='8' class='muted' style='text-align:center;padding:18px;'>期內暫無已平倉配對紀錄</td></tr>"

    cash_log_rows = "".join(
        f"<tr><td>{html.escape(x['date'])}</td><td>{html.escape(x['transaction_name'])}</td>"
        f"<td>{html.escape(x['symbol'])}</td><td class='num'>{x['cash_change']:+.2f}</td></tr>"
        for x in report.get("non_trade_cash_logs") or []
    ) or "<tr><td colspan='4' class='muted'>期內暫無股息／利息紀錄</td></tr>"

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stock-Radar 私密扣費賺蝕報告 · {html.escape(report['period_label'])}</title>
<style>
body{{background:#0d1117;color:#c9d1d9;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans TC",sans-serif;margin:0;padding:24px;line-height:1.5;}}
.wrap{{max-width:1100px;margin:0 auto;}}
h1{{color:#f0f6fc;font-size:1.35rem;margin:0 0 4px;}}
.sub{{color:#8b949e;font-size:0.85rem;margin-bottom:18px;}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin-bottom:18px;}}
.kpi{{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:14px;}}
.kpi-l{{font-size:0.78rem;color:#8b949e;}}
.kpi-v{{font-size:1.25rem;font-weight:700;color:#f0f6fc;margin-top:4px;}}
.card{{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:16px;margin-bottom:16px;overflow-x:auto;}}
.card h2{{color:#79c0ff;font-size:0.98rem;margin:0 0 10px;}}
table{{width:100%;border-collapse:collapse;font-size:0.84rem;}}
th,td{{padding:8px 10px;border-bottom:1px solid #21262d;text-align:left;white-space:nowrap;}}
th{{color:#8b949e;font-weight:600;}}
.num{{text-align:right;font-variant-numeric:tabular-nums;}}
.pos{{color:#3fb950;}} .neg{{color:#ff7b72;}} .muted{{color:#8b949e;}}
.note{{font-size:0.78rem;color:#e3b341;margin-top:8px;}}
</style></head><body><div class="wrap">
<h1>💰 Stock-Radar 真實扣費賺蝕報告｜{html.escape(report['period_label'])}</h1>
<div class="sub">區間：{report['start_date']} 至 {report['end_date']} ｜ 生成時間：{report['generated_at_hk']} ｜ 折算匯率：1 USD = {report['usd_to_hkd']} HKD ｜ <b>本機私密檔・嚴禁上傳公開倉庫</b></div>
<div class="kpis">
  <div class="kpi"><div class="kpi-l">已平倉毛賺蝕 (HKD)</div><div class="kpi-v">{_fmt_hkd(s['gross_pnl_hkd'], signed=True)}</div></div>
  <div class="kpi"><div class="kpi-l">已平倉配對總費用 (HKD)</div><div class="kpi-v neg">-{_fmt_hkd(s['total_fee_hkd'])}</div></div>
  <div class="kpi"><div class="kpi-l">真實淨賺蝕 (HKD)</div><div class="kpi-v {net_cls}">{_fmt_hkd(s['net_pnl_hkd'], signed=True)}</div></div>
  <div class="kpi"><div class="kpi-l">期內實付總費用（含未平倉買單）</div><div class="kpi-v">{_fmt_hkd(report['period_cash_fees_hkd'])}</div></div>
</div>
<div class="card"><h2>🧾 期內費用科目拆解（含已平倉＋未平倉買單）</h2>
<table><thead><tr><th>費用科目</th><th class="num">金額 (HKD)</th><th class="num">佔總費用%</th></tr></thead><tbody>{fee_rows}</tbody></table>
<div class="note">期內成交額：{_fmt_hkd(report['period_turnover_hkd'])} ｜ 總實付費率：{report['fee_ratio_of_turnover_pct']:.3f}% ｜ 其中未平倉買單費用：{_fmt_hkd(report['period_unmatched_buy_fees_hkd'])}</div></div>
<div class="card"><h2>📊 港美市場 ＆ AI vs 私人對比（扣費後）</h2>
<table><thead><tr><th>分組</th><th class="num">筆數</th><th class="num">勝率</th><th class="num">毛賺蝕 (HKD)</th><th class="num">總費用 (HKD)</th><th class="num">淨賺蝕 (HKD)</th></tr></thead><tbody>
<tr><td>🇭🇰 港股</td><td class="num">{report['by_market']['HK']['count']}</td><td class="num">{report['by_market']['HK']['win_rate_pct'] if report['by_market']['HK']['win_rate_pct'] is not None else '-'}%</td><td class="num">{_fmt_hkd(report['by_market']['HK']['gross_pnl_hkd'], True)}</td><td class="num neg">-{_fmt_hkd(report['by_market']['HK']['total_fee_hkd'])}</td><td class="num">{_fmt_hkd(report['by_market']['HK']['net_pnl_hkd'], True)}</td></tr>
<tr><td>🇺🇸 美股</td><td class="num">{report['by_market']['US']['count']}</td><td class="num">{report['by_market']['US']['win_rate_pct'] if report['by_market']['US']['win_rate_pct'] is not None else '-'}%</td><td class="num">{_fmt_hkd(report['by_market']['US']['gross_pnl_hkd'], True)}</td><td class="num neg">-{_fmt_hkd(report['by_market']['US']['total_fee_hkd'])}</td><td class="num">{_fmt_hkd(report['by_market']['US']['net_pnl_hkd'], True)}</td></tr>
<tr><td>🤖 AI 建議</td><td class="num">{report['by_source']['AI']['count']}</td><td class="num">{report['by_source']['AI']['win_rate_pct'] if report['by_source']['AI']['win_rate_pct'] is not None else '-'}%</td><td class="num">{_fmt_hkd(report['by_source']['AI']['gross_pnl_hkd'], True)}</td><td class="num neg">-{_fmt_hkd(report['by_source']['AI']['total_fee_hkd'])}</td><td class="num">{_fmt_hkd(report['by_source']['AI']['net_pnl_hkd'], True)}</td></tr>
<tr><td>👤 私人操作</td><td class="num">{report['by_source']['PERSONAL']['count']}</td><td class="num">{report['by_source']['PERSONAL']['win_rate_pct'] if report['by_source']['PERSONAL']['win_rate_pct'] is not None else '-'}%</td><td class="num">{_fmt_hkd(report['by_source']['PERSONAL']['gross_pnl_hkd'], True)}</td><td class="num neg">-{_fmt_hkd(report['by_source']['PERSONAL']['total_fee_hkd'])}</td><td class="num">{_fmt_hkd(report['by_source']['PERSONAL']['net_pnl_hkd'], True)}</td></tr>
</tbody></table></div>
<div class="card"><h2>📜 已平倉逐筆 FIFO 明細（原幣扣費後）</h2>
<table><thead><tr><th>平倉日</th><th>標的</th><th>來源</th><th class="num">股數</th><th class="num">買入 → 賣出價</th><th class="num">毛賺蝕</th><th class="num">實扣費用</th><th class="num">真實淨賺蝕 (%)</th></tr></thead><tbody>{trade_rows}</tbody></table></div>
<div class="card"><h2>💵 期內股息／利息／雜項現金流（不計入已實現毛利）</h2>
<table><thead><tr><th>日期</th><th>項目</th><th>代號</th><th class="num">金額（原幣）</th></tr></thead><tbody>{cash_log_rows}</tbody></table></div>
</div></body></html>"""
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_doc)
    return {"html_path": html_path, "csv_path": csv_path}


def resolve_period_range(
    period: str,
    now_dt: datetime | None = None,
    month_str: str = "",
    start_str: str = "",
    end_str: str = "",
) -> tuple[date, date, str, str]:
    ref_d = (now_dt or datetime.now(HK_TZ)).date()
    p = str(period or "mtd").strip().lower()
    if start_str and end_str:
        s_d = date.fromisoformat(start_str)
        e_d = date.fromisoformat(end_str)
        return s_d, e_d, f"custom_{s_d:%Y%m%d}_{e_d:%Y%m%d}", f"自訂區間 {s_d}–{e_d}"
    if month_str:
        y, m = [int(x) for x in month_str.strip().split("-", 1)]
        last_day = calendar.monthrange(y, m)[1]
        return date(y, m, 1), date(y, m, last_day), f"{y:04d}-{m:02d}", f"{y} 年 {m} 月月報"
    if p == "weekly":
        # 若週六／週日執行，統計剛剛結束的週一至週五；若平日執行則統計本週一至今
        monday = ref_d - timedelta(days=ref_d.weekday())
        friday = monday + timedelta(days=4)
        e_d = friday if ref_d.weekday() >= 5 else ref_d
        iso_y, iso_w, _ = monday.isocalendar()
        return monday, e_d, f"{iso_y:04d}-W{iso_w:02d}", f"{iso_y} 第 {iso_w} 週週報"
    if p == "monthly":
        first_this = date(ref_d.year, ref_d.month, 1)
        last_prev = first_this - timedelta(days=1)
        first_prev = date(last_prev.year, last_prev.month, 1)
        return first_prev, last_prev, f"{last_prev.year:04d}-{last_prev.month:02d}", f"{last_prev.year} 年 {last_prev.month} 月月報"
    first_cur = date(ref_d.year, ref_d.month, 1)
    return first_cur, ref_d, f"{ref_d.year:04d}-{ref_d.month:02d}_MTD", f"{ref_d.year} 年 {ref_d.month} 月至今（MTD）"


def generate_pnl_report(
    period: str = "mtd",
    now_dt: datetime | None = None,
    month_str: str = "",
    start_str: str = "",
    end_str: str = "",
    send_telegram: bool = False,
    open_html: bool = False,
    client: FutuMcpClient | None = None,
    reports_dir: str = REPORTS_DIR,
    fees_cache_path: str = FEES_CACHE_PATH,
) -> dict[str, Any]:
    ref_dt = now_dt or datetime.now(HK_TZ)
    start_d, end_d, p_key, p_label = resolve_period_range(
        period, now_dt=ref_dt, month_str=month_str, start_str=start_str, end_str=end_str
    )
    fetch_start_dt = datetime.combine(start_d - timedelta(days=FIFO_LOOKBACK_DAYS), dt_time(0, 0), tzinfo=HK_TZ)
    fetch_end_dt = datetime.combine(end_d, dt_time(23, 59, 59), tzinfo=HK_TZ)
    period_start_dt = datetime.combine(start_d, dt_time(0, 0), tzinfo=HK_TZ)

    mcp = client or FutuMcpClient()
    acc_id = _select_active_account_id(mcp)
    hk_fills = fetch_fills_history_paginated(mcp, acc_id, "HK", fetch_start_dt, fetch_end_dt)
    us_fills = fetch_fills_history_paginated(mcp, acc_id, "US", fetch_start_dt, fetch_end_dt)
    all_fills = hk_fills + us_fills

    order_ids = [f["order_id"] for f in all_fills if f.get("order_id")]
    order_fees = fetch_order_fees_cached(mcp, acc_id, order_ids, cache_path=fees_cache_path)
    cash_logs = fetch_cash_logs_non_trade(mcp, acc_id, period_start_dt, fetch_end_dt)

    ledger_p = os.path.join(PROJECT_DIR, "trades_ledger.csv")
    ledger_trades = load_trades(ledger_p) if os.path.exists(ledger_p) else []

    report = compute_fifo_pnl_report(
        fills=all_fills,
        order_fees=order_fees,
        start_date=start_d,
        end_date=end_d,
        period_key=p_key,
        period_label=p_label,
        ledger_trades=ledger_trades,
        usd_to_hkd=DEFAULT_USD_TO_HKD,
        non_trade_cash_logs=cash_logs,
    )
    paths = write_local_pnl_reports(report, reports_dir=reports_dir)
    report["html_path"] = paths["html_path"]
    report["csv_path"] = paths["csv_path"]

    if send_telegram:
        tg_msg = format_pnl_telegram_message(report, html_filename=paths["html_path"])
        _post_telegram_message(tg_msg, parse_mode="HTML")

    if open_html and os.path.exists(paths["html_path"]):
        try:
            webbrowser.open(f"file:///{paths['html_path'].replace(os.sep, '/')}")
        except Exception:
            pass
    return report


def maybe_run_scheduled_pnl_reports(
    now_dt: datetime | None = None,
    state_path: str = PNL_SCHEDULE_STATE_PATH,
    reports_dir: str = REPORTS_DIR,
    fees_cache_path: str = FEES_CACHE_PATH,
    client: FutuMcpClient | None = None,
) -> dict[str, bool]:
    """供每 30m 排程呼叫：逢週六/日 >=09:10 發週報；逢每月 1–5 號 >=09:00 發上月月報（嚴格去重）"""
    ref_dt = now_dt or datetime.now(HK_TZ)
    state = _load_json_dict(state_path)
    out = {"weekly_sent": False, "monthly_sent": False}
    dirty = False

    # 1) 每週扣費週報（週六 >=09:10 或週日自動補跑）
    if (ref_dt.weekday() == 5 and ref_dt.time() >= dt_time(9, 10)) or (ref_dt.weekday() == 6 and ref_dt.time() >= dt_time(5, 30)):
        _, _, wk_key, _ = resolve_period_range("weekly", now_dt=ref_dt)
        if state.get("last_weekly_key") != wk_key:
            generate_pnl_report(
                period="weekly",
                now_dt=ref_dt,
                send_telegram=True,
                client=client,
                reports_dir=reports_dir,
                fees_cache_path=fees_cache_path,
            )
            state["last_weekly_key"] = wk_key
            out["weekly_sent"] = True
            dirty = True

    # 2) 每月完整扣費月報（每月 1–5 日 >=09:00 自動跑上月並支援休眠補跑）
    if 1 <= ref_dt.day <= 5 and ref_dt.time() >= dt_time(9, 0):
        _, _, m_key, _ = resolve_period_range("monthly", now_dt=ref_dt)
        if state.get("last_monthly_key") != m_key:
            generate_pnl_report(
                period="monthly",
                now_dt=ref_dt,
                send_telegram=True,
                client=client,
                reports_dir=reports_dir,
                fees_cache_path=fees_cache_path,
            )
            state["last_monthly_key"] = m_key
            out["monthly_sent"] = True
            dirty = True

    if dirty:
        _save_json_dict(state_path, state)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stock-Radar 富途雲端 MCP 真實扣費賺蝕報告（0 AI Token）")
    parser.add_argument("--period", choices=("weekly", "monthly", "mtd"), default="mtd", help="報告區間類型")
    parser.add_argument("--month", default="", help="指定月份（例：2026-12）")
    parser.add_argument("--start", default="", help="自訂開始日期 YYYY-MM-DD")
    parser.add_argument("--end", default="", help="自訂結束日期 YYYY-MM-DD")
    parser.add_argument("--telegram", action="store_true", help="同時發送私密簡報至 Telegram")
    parser.add_argument("--open", action="store_true", help="完成後於瀏覽器打開本機 HTML 報表")
    args = parser.parse_args(argv)

    rep = generate_pnl_report(
        period=args.period,
        month_str=args.month,
        start_str=args.start,
        end_str=args.end,
        send_telegram=args.telegram,
        open_html=args.open,
    )
    s = rep["summary"]
    print(
        f"[OK] {rep['period_label']} 已生成 | 平倉 {s['count']} 筆 | "
        f"毛 {_fmt_hkd(s['gross_pnl_hkd'], True)} | "
        f"配對費 -{_fmt_hkd(s['total_fee_hkd'])} | "
        f"淨 {_fmt_hkd(s['net_pnl_hkd'], True)} | "
        f"期內實付總費 {_fmt_hkd(rep['period_cash_fees_hkd'])}"
    )
    print(f"HTML: {rep['html_path']}")
    print(f"CSV : {rep['csv_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
