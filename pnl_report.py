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
REPORTS_STORE_PATH = os.path.join(REPORTS_DIR, "pnl_reports_store.json")
PNL_HUB_HTML_PATH = os.path.join(REPORTS_DIR, "pnl_hub.html")
AI_ADOPTION_CUTOFF_DATE = "2026-12-09"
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
    fetched_since_save = 0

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
            fetched_since_save += 1
            if cache_path and fetched_since_save >= 25:
                _save_json_dict(cache_path, cache)
                fetched_since_save = 0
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
    period_order_ids: set[str] = set()

    # 先找出每一筆 BUY 在 FIFO 配對結束後是否仍有剩餘（用來分辨期內未平倉買單手續費）
    all_buys_in_period: list[dict[str, Any]] = []
    raw_matched_chunks: list[dict[str, Any]] = []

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
            oid_s = str(f.get("order_id") or f.get("deal_id") or "").strip()
            if oid_s:
                period_order_ids.add(oid_s)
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
                src = _match_ledger_source(f["ticker"], f["trade_date"], first_entry_date, ledger)
                raw_matched_chunks.append(
                    {
                        "market": mkt,
                        "currency": cur,
                        "ticker": f["ticker"],
                        "name": f["name"],
                        "source": src,
                        "entry_date": first_entry_date,
                        "earliest_entry_dt": earliest_entry_dt,
                        "exit_date": f["trade_date"],
                        "exit_dt": f["ts_hk"],
                        "qty": agg_qty,
                        "buy_notional": agg_buy_notional,
                        "sell_notional": agg_qty * price,
                        "buy_fee": agg_buy_fee,
                        "sell_fee": agg_sell_fee,
                    }
                )

    # 將同市場、同股票、同平倉日、同來源之分批拆單成交合併為 1 筆邏輯平倉交易（保持總賺蝕與總費用精確不變）
    grouped_chunks: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for ch in raw_matched_chunks:
        gkey = (ch["market"], ch["ticker"], ch["exit_date"], ch["source"])
        grouped_chunks[gkey].append(ch)

    for gkey, chunks in grouped_chunks.items():
        mkt, ticker, exit_date, src = gkey
        cur = chunks[0]["currency"]
        name = chunks[0]["name"]
        tot_qty = sum(c["qty"] for c in chunks)
        buy_notional = sum(c["buy_notional"] for c in chunks)
        sell_notional = sum(c["sell_notional"] for c in chunks)
        buy_fee = sum(c["buy_fee"] for c in chunks)
        sell_fee = sum(c["sell_fee"] for c in chunks)
        tot_fee = buy_fee + sell_fee
        gross = sell_notional - buy_notional
        net = gross - tot_fee
        avg_entry = (buy_notional / tot_qty) if tot_qty > 0 else 0.0
        avg_exit = (sell_notional / tot_qty) if tot_qty > 0 else 0.0
        net_pct = (net / buy_notional * 100.0) if buy_notional > 0 else 0.0
        entry_dates = [c["entry_date"] for c in chunks if c["entry_date"]]
        first_entry_date = min(entry_dates) if entry_dates else ""
        entry_dts = [c["earliest_entry_dt"] for c in chunks if c["earliest_entry_dt"] is not None]
        exit_dts = [c["exit_dt"] for c in chunks if c["exit_dt"] is not None]
        hold_days = (max(exit_dts).date() - min(entry_dts).date()).days if (entry_dts and exit_dts) else None
        matched_trades.append(
            {
                "market": mkt,
                "currency": cur,
                "ticker": ticker,
                "name": name,
                "source": src,
                "entry_date": first_entry_date,
                "exit_date": exit_date,
                "hold_days": hold_days,
                "fill_count": len(chunks),
                "qty": round(tot_qty, 4),
                "avg_entry_price": round(avg_entry, 4),
                "exit_price": round(avg_exit, 4),
                "gross_pnl": round(gross, 2),
                "buy_fee": round(buy_fee, 2),
                "sell_fee": round(sell_fee, 2),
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
        "period_order_count": len(period_order_ids) if period_order_ids else (period_buy_count + period_sell_count),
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


def load_reports_store(reports_dir: str = REPORTS_DIR) -> dict[str, Any]:
    store_path = os.path.join(reports_dir, "pnl_reports_store.json")
    raw = _load_json_dict(store_path)
    monthly = raw.get("monthly") if isinstance(raw.get("monthly"), dict) else {}
    weekly = raw.get("weekly") if isinstance(raw.get("weekly"), dict) else {}
    return {
        "updated_at_hk": str(raw.get("updated_at_hk") or ""),
        "monthly": dict(sorted(monthly.items())),
        "weekly": dict(sorted(weekly.items())),
    }


def estimate_order_roundtrip_fee(market: str, shares: int, price: float) -> dict[str, Any]:
    """估算單筆港股／美股一買一賣來回手續費與稅金（純本地估計，提醒避免微利短炒幫券商打工）。"""
    mkt = str(market or "US").strip().upper()
    qty = max(0, int(shares or 0))
    px = max(0.0, float(price or 0.0))
    turnover = qty * px
    cur = "HK$" if mkt == "HK" else "US$"
    if qty <= 0 or px <= 0 or turnover <= 0:
        return {"currency": cur, "fee_native": 0.0, "pct": 0.0, "short_label": ""}

    if mkt == "HK":
        # 港股：雙邊印花稅 0.20% + 交易徵費/交收費 + 富途平台費 HK$15x2（估約 0.38%，最低 HK$36）
        fee_val = round(max(36.0, turnover * 0.0038), 1)
        pct = round((fee_val / turnover) * 100.0, 2)
        return {
            "currency": "HK$",
            "fee_native": fee_val,
            "pct": pct,
            "short_label": f"估計來回稅費約 HK${fee_val:,.0f} ({pct:.2f}%・含0.2%印花稅)",
        }

    # 美股：富途佣金+平台費約 US$0.0099/股/邊（單邊最低 US$1.99，上限 1%）× 雙邊
    one_side = max(1.99, min(qty * 0.0099, turnover * 0.01))
    fee_val = round(one_side * 2.0, 2)
    pct = round((fee_val / turnover) * 100.0, 2)
    low_px_warn = "・⚠️<$10低價股費貴" if px < 10.0 else ""
    return {
        "currency": "US$",
        "fee_native": fee_val,
        "pct": pct,
        "short_label": f"估計來回費約 US${fee_val:,.1f} ({pct:.2f}%{low_px_warn})",
    }


def get_local_cumulative_fee_summary(
    reports_dir: str = REPORTS_DIR,
    now_dt: datetime | None = None,
) -> dict[str, Any] | None:
    """僅從倉庫外 pnl_reports_store.json 讀取本月及全年實付手續費與稅金總額（絕不上雲或寫入公開檔）。"""
    store_path = os.path.join(reports_dir, "pnl_reports_store.json")
    if not reports_dir or not os.path.exists(store_path):
        return None
    store = load_reports_store(reports_dir)
    monthly = store.get("monthly") or {}
    if not monthly:
        return None

    ref_d = (now_dt or datetime.now(HK_TZ)).date()
    cur_year = ref_d.strftime("%Y")
    cur_month = ref_d.strftime("%Y-%m")

    ytd_fees = 0.0
    ytd_orders = 0
    for k, rep in monthly.items():
        if not isinstance(rep, dict) or not str(k).startswith(f"{cur_year}-"):
            continue
        ytd_fees += float(rep.get("period_cash_fees_hkd") or 0.0)
        ytd_orders += int(
            rep.get("period_order_count")
            or (int(rep.get("period_buy_count") or 0) + int(rep.get("period_sell_count") or 0))
        )

    cur_rep = monthly.get(cur_month) if isinstance(monthly.get(cur_month), dict) else {}
    mtd_fees = float(cur_rep.get("period_cash_fees_hkd") or 0.0)
    mtd_orders = int(
        cur_rep.get("period_order_count")
        or (int(cur_rep.get("period_buy_count") or 0) + int(cur_rep.get("period_sell_count") or 0))
    )

    if ytd_fees <= 0.0 and mtd_fees <= 0.0:
        return None
    return {
        "year": cur_year,
        "month": cur_month,
        "mtd_fees_hkd": round(mtd_fees, 2),
        "ytd_fees_hkd": round(ytd_fees, 2),
        "mtd_orders": mtd_orders,
        "ytd_orders": ytd_orders,
    }


def format_telegram_fee_reminder_line(
    reports_dir: str = REPORTS_DIR,
    now_dt: datetime | None = None,
) -> str:
    """產出 1 行私密 Telegram 費用紀律提醒（無快取時回傳空字串，絕不影響測試與公開檔案）。"""
    info = get_local_cumulative_fee_summary(reports_dir=reports_dir, now_dt=now_dt)
    if not info:
        return ""
    if info["mtd_fees_hkd"] > 0:
        return (
            f"💸 費用紀律提醒：本月實付手續費及稅金約 HK${info['mtd_fees_hkd']:,.0f}"
            f"（{info['year']} 全年累計 HK${info['ytd_fees_hkd']:,.0f}）"
            "｜精選高把握機會先出手，免白蝕交易費！"
        )
    return (
        f"💸 費用紀律提醒：{info['year']} 累計已付手續費及稅金約 HK${info['ytd_fees_hkd']:,.0f}"
        "｜精選高把握機會先出手，免白蝕交易費！"
    )


def append_local_fee_reminder(
    msg: str,
    reports_dir: str = REPORTS_DIR,
    now_dt: datetime | None = None,
) -> str:
    """【嚴格限私密 Telegram 推播前呼叫】冪等附加 1 行累計費用紀律提醒。"""
    txt = str(msg or "")
    if not txt.strip() or "費用紀律提醒" in txt:
        return txt
    line = format_telegram_fee_reminder_line(reports_dir=reports_dir, now_dt=now_dt)
    if not line:
        return txt
    return f"{txt.rstrip()}\n\n──────────────\n{line}"


def upsert_report_to_store(report: dict[str, Any], reports_dir: str = REPORTS_DIR) -> dict[str, Any]:
    """將月報或週報寫入倉庫外 pnl_reports_store.json（2026-12_MTD 自動正規化為 2026-12 方便月結無縫覆蓋）"""
    os.makedirs(reports_dir, exist_ok=True)
    store = load_reports_store(reports_dir)
    p_key = str(report.get("period_key") or "").strip()
    entry = dict(report)
    if "-W" in p_key:
        store["weekly"][p_key] = entry
    elif len(p_key) >= 7 and p_key[4] == "-" and p_key[:4].isdigit() and p_key[5:7].isdigit():
        norm_m = p_key[:7]
        entry["is_mtd"] = p_key.endswith("_MTD")
        entry["month_key"] = norm_m
        store["monthly"][norm_m] = entry
    else:
        return store

    store["monthly"] = dict(sorted(store["monthly"].items()))
    store["weekly"] = dict(sorted(store["weekly"].items()))
    store["updated_at_hk"] = datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M HKT")
    _save_json_dict(os.path.join(reports_dir, "pnl_reports_store.json"), store)
    return store


def compute_ai_era_comparison(
    monthly_map: dict[str, dict[str, Any]],
    ai_cutoff: str = AI_ADOPTION_CUTOFF_DATE,
) -> dict[str, Any]:
    """以 ai_cutoff（預設 2026-12-09）做分界，並排統計用 AI 前 vs 用 AI 後之真實扣費指標"""
    seen_sig: set[tuple[Any, ...]] = set()
    pre_trades: list[dict[str, Any]] = []
    post_trades: list[dict[str, Any]] = []
    min_pre_date: date | None = None
    max_pre_date: date | None = None
    min_post_date: date | None = None
    max_post_date: date | None = None
    cutoff_d = date.fromisoformat(ai_cutoff)
    ai_month = ai_cutoff[:7]

    for m_key in sorted(monthly_map.keys()):
        rep = monthly_map[m_key] or {}
        s_str = str(rep.get("start_date") or "")[:10]
        e_str = str(rep.get("end_date") or "")[:10]
        try:
            if s_str:
                sd = date.fromisoformat(s_str)
                if sd < cutoff_d:
                    min_pre_date = min(min_pre_date, sd) if min_pre_date else sd
                else:
                    min_post_date = min(min_post_date, sd) if min_post_date else sd
            if e_str:
                ed = date.fromisoformat(e_str)
                if ed < cutoff_d:
                    max_pre_date = max(max_pre_date, ed) if max_pre_date else ed
                else:
                    max_post_date = max(max_post_date, ed) if max_post_date else ed
                    if min_post_date is None:
                        min_post_date = cutoff_d
        except ValueError:
            pass

        for t in rep.get("trades") or []:
            sig = (
                t.get("market"), t.get("ticker"), t.get("entry_date"),
                t.get("exit_date"), t.get("qty"), t.get("exit_price"),
                t.get("net_pnl_hkd"),
            )
            if sig in seen_sig:
                continue
            seen_sig.add(sig)
            ex_d = str(t.get("exit_date") or "")[:10]
            if ex_d and ex_d >= ai_cutoff:
                post_trades.append(t)
            else:
                pre_trades.append(t)

    def _agg_era(rows: list[dict[str, Any]], d_lo: date | None, d_hi: date | None) -> dict[str, Any]:
        gross_h = sum(float(r.get("gross_pnl_hkd") or 0.0) for r in rows)
        fee_h = sum(float(r.get("total_fee_hkd") or 0.0) for r in rows)
        net_h = sum(float(r.get("net_pnl_hkd") or 0.0) for r in rows)
        wins = [float(r.get("net_pnl_hkd") or 0.0) for r in rows if float(r.get("net_pnl_hkd") or 0.0) > 0]
        losses = [float(r.get("net_pnl_hkd") or 0.0) for r in rows if float(r.get("net_pnl_hkd") or 0.0) <= 0]
        wr = round(len(wins) / len(rows) * 100.0, 1) if rows else None
        sum_loss = abs(sum(losses))
        pf = round(sum(wins) / sum_loss, 2) if sum_loss > 0 else (99.0 if wins else None)
        avg_net = round(net_h / len(rows), 2) if rows else 0.0
        hold_vals = [float(r.get("hold_days") or 0.0) for r in rows if r.get("hold_days") is not None]
        avg_hold = round(sum(hold_vals) / len(hold_vals), 1) if hold_vals else 0.0
        span_days = max(1, (d_hi - d_lo).days + 1) if (d_lo and d_hi and d_hi >= d_lo) else 0
        m_factor = (30.4 / span_days) if span_days > 0 else 0.0
        return {
            "count": len(rows),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate_pct": wr,
            "profit_factor": pf,
            "gross_pnl_hkd": round(gross_h, 2),
            "total_fee_hkd": round(fee_h, 2),
            "net_pnl_hkd": round(net_h, 2),
            "avg_net_pnl_hkd": avg_net,
            "avg_hold_days": avg_hold,
            "span_days": span_days,
            "monthly_trade_pace": round(len(rows) * m_factor, 1) if m_factor > 0 else 0.0,
            "monthly_fee_pace": round(fee_h * m_factor, 0) if m_factor > 0 else 0.0,
            "date_from": d_lo.isoformat() if d_lo else "",
            "date_to": d_hi.isoformat() if d_hi else "",
        }

    # 若 pre_trades 跨到 2026-12-08，調整上界精確覆蓋到 ai_cutoff 前一日
    eff_pre_hi = max(max_pre_date, cutoff_d - timedelta(days=1)) if (min_pre_date and max_pre_date and max_pre_date < cutoff_d) else max_pre_date
    if min_pre_date and eff_pre_hi is None:
        eff_pre_hi = cutoff_d - timedelta(days=1)

    pre_m_reps = [r for k, r in monthly_map.items() if k < ai_month]
    post_m_reps = [r for k, r in monthly_map.items() if k >= ai_month]
    monthly_cash_fee_pre = round(sum(float(r.get("period_cash_fees_hkd") or 0.0) for r in pre_m_reps) / len(pre_m_reps), 0) if pre_m_reps else 0.0
    monthly_cash_fee_post = round(sum(float(r.get("period_cash_fees_hkd") or 0.0) for r in post_m_reps) / len(post_m_reps), 0) if post_m_reps else 0.0
    monthly_orders_pre = round(sum(int(r.get("period_order_count") or (int(r.get("period_buy_count") or 0) + int(r.get("period_sell_count") or 0))) for r in pre_m_reps) / len(pre_m_reps), 1) if pre_m_reps else 0.0
    monthly_orders_post = round(sum(int(r.get("period_order_count") or (int(r.get("period_buy_count") or 0) + int(r.get("period_sell_count") or 0))) for r in post_m_reps) / len(post_m_reps), 1) if post_m_reps else 0.0

    return {
        "ai_cutoff": ai_cutoff,
        "ai_month": ai_month,
        "pre_ai": _agg_era(pre_trades, min_pre_date, eff_pre_hi),
        "post_ai": _agg_era(post_trades, min_post_date, max_post_date),
        "monthly_cash_fee_pre": monthly_cash_fee_pre,
        "monthly_cash_fee_post": monthly_cash_fee_post,
        "monthly_orders_pre": monthly_orders_pre,
        "monthly_orders_post": monthly_orders_post,
        "pre_months_count": len(pre_m_reps),
        "post_months_count": len(post_m_reps),
    }


def build_pnl_hub_html(
    store: dict[str, Any] | None = None,
    reports_dir: str = REPORTS_DIR,
    ai_cutoff: str = AI_ADOPTION_CUTOFF_DATE,
) -> str:
    """生成 100% 離線本機單一整合儀表板 pnl_hub.html（零外部 CDN、零上雲）"""
    os.makedirs(reports_dir, exist_ok=True)
    data = store if store is not None else load_reports_store(reports_dir)
    monthly = dict(sorted((data.get("monthly") or {}).items()))
    weekly = dict(sorted((data.get("weekly") or {}).items()))
    ai_cmp = compute_ai_era_comparison(monthly, ai_cutoff=ai_cutoff)

    payload = {
        "updated_at_hk": data.get("updated_at_hk") or datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M HKT"),
        "ai_comparison": ai_cmp,
        "monthly": monthly,
        "weekly": weekly,
    }
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    hub_html = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stock-Radar 私密扣費戰報總覽（12 個月趨勢・月報・週報）</title>
<style>
*{{box-sizing:border-box;}}
body{{background:#0d1117;color:#c9d1d9;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans TC",sans-serif;margin:0;padding:18px;line-height:1.5;}}
.wrap{{max-width:1280px;margin:0 auto;}}
.topbar{{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;background:#161b22;border:1px solid #30363d;border-radius:12px;padding:14px 18px;margin-bottom:14px;}}
.topbar h1{{margin:0;font-size:1.25rem;color:#f0f6fc;}}
.sub{{color:#8b949e;font-size:0.8rem;margin-top:3px;}}
.priv-badge{{display:inline-block;padding:4px 10px;border-radius:999px;font-size:0.75rem;font-weight:700;background:rgba(63,185,80,0.12);color:#3fb950;border:1px solid rgba(63,185,80,0.4);}}
.tabs{{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:16px;}}
.tab-btn{{background:#161b22;color:#c9d1d9;border:1px solid #30363d;border-radius:8px;padding:9px 15px;font-size:0.88rem;font-weight:700;cursor:pointer;}}
.tab-btn.active{{background:#1f6feb;color:#fff;border-color:#388bfd;}}
.tab-btn:hover:not(.active){{border-color:#58a6ff;color:#f0f6fc;}}
.era-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(310px,1fr));gap:12px;margin-bottom:14px;}}
.era-card{{background:#161b22;border:1px solid #30363d;border-radius:12px;padding:14px 16px;}}
.era-card.post{{border-color:rgba(88,166,255,0.55);background:linear-gradient(135deg,rgba(56,139,253,0.1),rgba(22,27,34,0.98));}}
.era-title{{font-size:0.95rem;font-weight:800;color:#f0f6fc;margin-bottom:8px;display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;}}
.era-meta{{font-size:0.75rem;color:#8b949e;font-weight:400;}}
.era-metrics{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;}}
.em{{background:#0d1117;border:1px solid #21262d;border-radius:8px;padding:8px 10px;}}
.em-l{{font-size:0.73rem;color:#8b949e;}}
.em-v{{font-size:1.05rem;font-weight:700;color:#f0f6fc;margin-top:2px;font-variant-numeric:tabular-nums;}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin-bottom:14px;}}
.kpi{{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:13px 15px;}}
.kpi-l{{font-size:0.77rem;color:#8b949e;}}
.kpi-v{{font-size:1.25rem;font-weight:800;color:#f0f6fc;margin-top:3px;font-variant-numeric:tabular-nums;}}
.kpi-s{{font-size:0.74rem;color:#8b949e;margin-top:3px;}}
.card{{background:#161b22;border:1px solid #30363d;border-radius:12px;padding:14px 16px;margin-bottom:14px;overflow-x:auto;}}
.card-head{{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;}}
.card h2{{color:#79c0ff;font-size:0.96rem;margin:0;}}
.legend{{font-size:0.74rem;color:#8b949e;display:flex;flex-wrap:wrap;gap:10px;}}
.chart-box{{position:relative;width:100%;height:260px;}}
canvas.pnl-chart{{width:100%;height:260px;display:block;cursor:crosshair;}}
.tooltip{{position:absolute;pointer-events:none;background:rgba(13,17,23,0.96);border:1px solid #58a6ff;border-radius:8px;padding:7px 10px;font-size:0.76rem;color:#f0f6fc;white-space:nowrap;display:none;z-index:10;box-shadow:0 4px 14px rgba(0,0,0,0.45);}}
.pills{{display:flex;flex-wrap:wrap;gap:7px;margin-bottom:14px;}}
.pill-btn{{background:#0d1117;color:#c9d1d9;border:1px solid #30363d;border-radius:999px;padding:6px 13px;font-size:0.81rem;font-weight:600;cursor:pointer;}}
.pill-btn.active{{background:#238636;border-color:#2ea043;color:#fff;}}
.pill-btn:hover:not(.active){{border-color:#58a6ff;color:#f0f6fc;}}
.search-in{{background:#0d1117;border:1px solid #30363d;color:#f0f6fc;border-radius:6px;padding:5px 10px;font-size:0.82rem;min-width:210px;outline:none;}}
.search-in:focus{{border-color:#58a6ff;}}
table{{width:100%;border-collapse:collapse;font-size:0.82rem;}}
th,td{{padding:8px 10px;border-bottom:1px solid #21262d;text-align:left;white-space:nowrap;}}
th{{color:#8b949e;font-weight:600;background:#1c2128;}}
tr.clickable{{cursor:pointer;}}
tr.clickable:hover td{{background:rgba(56,139,253,0.08);}}
.num{{text-align:right;font-variant-numeric:tabular-nums;}}
.pos{{color:#3fb950;}} .neg{{color:#ff7b72;}} .neu{{color:#e3b341;}} .muted{{color:#8b949e;}}
.tag-ai{{display:inline-block;padding:1px 6px;border-radius:6px;font-size:0.7rem;background:rgba(88,166,255,0.16);color:#79c0ff;border:1px solid rgba(88,166,255,0.4);margin-left:4px;}}
.tag-mtd{{display:inline-block;padding:1px 6px;border-radius:6px;font-size:0.7rem;background:rgba(210,153,34,0.16);color:#e3b341;border:1px solid rgba(210,153,34,0.4);margin-left:4px;}}
.empty-msg{{padding:28px;text-align:center;color:#8b949e;font-size:0.9rem;}}
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div>
      <h1>📊 Stock-Radar 私密扣費戰報總覽（12 個月趨勢・月報・週報）</h1>
      <div class="sub" id="hub-meta">最後更新：— ｜ AI 啟用分界：— ｜ 統一折算 HKD</div>
    </div>
    <span class="priv-badge">🔒 純本機私密・零上傳雲端</span>
  </div>

  <div class="tabs">
    <button type="button" class="tab-btn active" id="tab-overview" onclick="switchHubTab('overview')">📈 12 個月趨勢 ＆ AI 前後對比</button>
    <button type="button" class="tab-btn" id="tab-monthly" onclick="switchHubTab('monthly')">📅 每月報告</button>
    <button type="button" class="tab-btn" id="tab-weekly" onclick="switchHubTab('weekly')">🗓️ 每週報告</button>
  </div>

  <section id="pane-overview"></section>
  <section id="pane-monthly" style="display:none;"></section>
  <section id="pane-weekly" style="display:none;"></section>
</div>

<script id="pnl-hub-data" type="application/json">{safe_json}</script>
<script>
const HUB = JSON.parse(document.getElementById("pnl-hub-data").textContent || "{{}}");
const MONTHLY = HUB.monthly || {{}};
const WEEKLY = HUB.weekly || {{}};
const MONTH_KEYS = Object.keys(MONTHLY).sort();
const WEEK_KEYS = Object.keys(WEEKLY).sort();
const AI_CMP = HUB.ai_comparison || {{}};
let curTab = "overview";
let selMonth = MONTH_KEYS.length ? MONTH_KEYS[MONTH_KEYS.length - 1] : "";
let selWeek = WEEK_KEYS.length ? WEEK_KEYS[WEEK_KEYS.length - 1] : "";

function esc(s) {{
  return String(s ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
}}
function fmtHkd(v, signed=false) {{
  const n = Number(v || 0);
  const abs = Math.abs(n).toLocaleString("en-US", {{minimumFractionDigits:0, maximumFractionDigits:0}});
  if (!signed) return "HK$" + abs;
  return (n >= 0 ? "+HK$" : "-HK$") + abs;
}}
function fmtHkd2(v, signed=false) {{
  const n = Number(v || 0);
  const abs = Math.abs(n).toLocaleString("en-US", {{minimumFractionDigits:2, maximumFractionDigits:2}});
  if (!signed) return "HK$" + abs;
  return (n >= 0 ? "+HK$" : "-HK$") + abs;
}}
function fmtCur(v, cur, signed=false) {{
  const n = Number(v || 0);
  const pfx = String(cur || "HKD").toUpperCase() === "USD" ? "US$" : "HK$";
  const abs = Math.abs(n).toLocaleString("en-US", {{minimumFractionDigits:2, maximumFractionDigits:2}});
  if (!signed) return pfx + abs;
  return (n >= 0 ? "+" : "-") + pfx + abs;
}}
function clsPnL(v) {{ return Number(v || 0) >= 0 ? "pos" : "neg"; }}

function switchHubTab(tab) {{
  curTab = tab;
  ["overview","monthly","weekly"].forEach(t => {{
    document.getElementById("tab-" + t).classList.toggle("active", t === tab);
    document.getElementById("pane-" + t).style.display = (t === tab) ? "" : "none";
  }});
  if (tab === "overview") drawAllCharts();
  if (tab === "monthly") renderPeriodView("monthly");
  if (tab === "weekly") renderPeriodView("weekly");
}}

function openMonthDetail(mKey) {{
  selMonth = mKey;
  switchHubTab("monthly");
}}

function renderOverview() {{
  const metaEl = document.getElementById("hub-meta");
  if (metaEl) {{
    metaEl.textContent = `最後更新：${{HUB.updated_at_hk || "—"}} ｜ AI 啟用分界：${{AI_CMP.ai_cutoff || "2026-12-09"}} ｜ 涵蓋 ${{MONTH_KEYS.length}} 個月 ＆ ${{WEEK_KEYS.length}} 週 ｜ 統一折算 HKD`;
  }}
  const pane = document.getElementById("pane-overview");
  if (!MONTH_KEYS.length) {{
    pane.innerHTML = `<div class="card empty-msg">暫無月報數據，請先執行 <code>pnl_report.py --backfill-from 2026-01</code>。</div>`;
    return;
  }}

  let totGross = 0, totFeeCash = 0, totFeeMatched = 0, totNet = 0, totClosed = 0, totWins = 0, totOrders = 0, totStamp = 0;
  let cum = 0;
  const rowsHtml = MONTH_KEYS.map(mk => {{
    const r = MONTHLY[mk];
    const s = r.summary || {{}};
    const hk = (r.by_market || {{}}).HK || {{}};
    const us = (r.by_market || {{}}).US || {{}};
    const ordCnt = Number(r.period_order_count || (Number(r.period_buy_count||0) + Number(r.period_sell_count||0)));
    totGross += Number(s.gross_pnl_hkd || 0);
    totFeeMatched += Number(s.total_fee_hkd || 0);
    totFeeCash += Number(r.period_cash_fees_hkd || 0);
    totNet += Number(s.net_pnl_hkd || 0);
    totClosed += Number(s.count || 0);
    totWins += Number(s.wins || 0);
    totOrders += ordCnt;
    totStamp += Number(((r.fee_breakdown_hkd || {{}})["印花稅"]) || 0);
    cum += Number(s.net_pnl_hkd || 0);
    const wrTxt = s.win_rate_pct != null ? `${{s.win_rate_pct.toFixed(1)}}%` : "—";
    const pfTxt = s.profit_factor != null ? `${{Number(s.profit_factor).toFixed(2)}}` : "—";
    const badges = (mk >= (AI_CMP.ai_month || "2026-12") ? `<span class="tag-ai">🤖 AI</span>` : "") + (r.is_mtd ? `<span class="tag-mtd">MTD</span>` : "");
    return `<tr class="clickable" onclick="openMonthDetail('${{mk}}')">
      <td><b>${{mk}}</b>${{badges}}</td>
      <td class="num">${{ordCnt}}</td>
      <td class="num">${{s.count || 0}}</td>
      <td class="num">${{wrTxt}}</td>
      <td class="num">${{pfTxt}}</td>
      <td class="num">${{fmtHkd(s.gross_pnl_hkd, true)}}</td>
      <td class="num neg">-${{fmtHkd(r.period_cash_fees_hkd)}}</td>
      <td class="num ${{clsPnL(s.net_pnl_hkd)}}"><b>${{fmtHkd(s.net_pnl_hkd, true)}}</b></td>
      <td class="num ${{clsPnL(cum)}}">${{fmtHkd(cum, true)}}</td>
      <td class="num ${{clsPnL(hk.net_pnl_hkd)}}">${{fmtHkd(hk.net_pnl_hkd, true)}}</td>
      <td class="num ${{clsPnL(us.net_pnl_hkd)}}">${{fmtHkd(us.net_pnl_hkd, true)}}</td>
    </tr>`;
  }}).join("");

  const pre = AI_CMP.pre_ai || {{}};
  const post = AI_CMP.post_ai || {{}};
  const wrAll = totClosed > 0 ? `${{(totWins / totClosed * 100).toFixed(1)}}%` : "—";
  const stampPct = totFeeCash > 0 ? `${{(totStamp / totFeeCash * 100).toFixed(1)}}%` : "0%";

  pane.innerHTML = `
    <div class="era-grid">
      <div class="era-card">
        <div class="era-title">
          <span>👤 啟用 AI 前（純人工）</span>
          <span class="era-meta">${{esc(pre.date_from || "—")}} 至 ${{esc(pre.date_to || "—")}}（${{pre.span_days || 0}} 日）</span>
        </div>
        <div class="era-metrics">
          <div class="em"><div class="em-l">累計真實淨盈虧</div><div class="em-v ${{clsPnL(pre.net_pnl_hkd)}}">${{fmtHkd(pre.net_pnl_hkd, true)}}</div></div>
          <div class="em"><div class="em-l">勝率 / PF</div><div class="em-v">${{pre.win_rate_pct != null ? pre.win_rate_pct.toFixed(1)+'%' : '—'}} / ${{pre.profit_factor != null ? Number(pre.profit_factor).toFixed(2) : '—'}}</div></div>
          <div class="em"><div class="em-l">已平倉 / 月均節奏</div><div class="em-v">${{pre.count || 0}} 筆（${{pre.monthly_trade_pace || 0}}/月）</div></div>
          <div class="em"><div class="em-l">配對總費用 / 均持倉</div><div class="em-v neg">-${{fmtHkd(pre.total_fee_hkd)}} <span class="muted" style="font-size:0.74rem;">${{pre.avg_hold_days || 0}}日</span></div></div>
        </div>
      </div>

      <div class="era-card post">
        <div class="era-title">
          <span>🤖 啟用 AI 後（Stock-Radar）</span>
          <span class="era-meta">${{esc(post.date_from || "—")}} 至 ${{esc(post.date_to || "—")}}（${{post.span_days || 0}} 日）</span>
        </div>
        <div class="era-metrics">
          <div class="em"><div class="em-l">累計真實淨盈虧</div><div class="em-v ${{clsPnL(post.net_pnl_hkd)}}">${{fmtHkd(post.net_pnl_hkd, true)}}</div></div>
          <div class="em"><div class="em-l">勝率 / PF</div><div class="em-v">${{post.win_rate_pct != null ? post.win_rate_pct.toFixed(1)+'%' : '—'}} / ${{post.profit_factor != null ? Number(post.profit_factor).toFixed(2) : '—'}}</div></div>
          <div class="em"><div class="em-l">已平倉 / 月均節奏</div><div class="em-v">${{post.count || 0}} 筆（${{post.monthly_trade_pace || 0}}/月）</div></div>
          <div class="em"><div class="em-l">配對總費用 / 均持倉</div><div class="em-v neg">-${{fmtHkd(post.total_fee_hkd)}} <span class="muted" style="font-size:0.74rem;">${{post.avg_hold_days || 0}}日</span></div></div>
        </div>
      </div>
    </div>

    <div class="kpis">
      <div class="kpi"><div class="kpi-l">12 個月累計毛賺蝕 (HKD)</div><div class="kpi-v">${{fmtHkd(totGross, true)}}</div><div class="kpi-s">未扣手續費及印花稅</div></div>
      <div class="kpi"><div class="kpi-l">12 個月實付總費用 (HKD)</div><div class="kpi-v neg">-${{fmtHkd(totFeeCash)}}</div><div class="kpi-s">其中香港印花稅佔 ${{stampPct}}（${{fmtHkd(totStamp)}}）</div></div>
      <div class="kpi"><div class="kpi-l">12 個月扣費真實淨賺蝕</div><div class="kpi-v ${{clsPnL(totNet)}}">${{fmtHkd(totNet, true)}}</div><div class="kpi-s">配對費用 -${{fmtHkd(totFeeMatched)}}</div></div>
      <div class="kpi"><div class="kpi-l">全年勝率 / 買賣活躍度</div><div class="kpi-v">${{wrAll}}</div><div class="kpi-s">已平倉 ${{totClosed}} 筆 ｜ 總落單 ${{totOrders}} 張</div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>1. 每月扣費淨盈虧（柱）＆ 12 個月累計淨盈虧（線）</h2>
        <div class="legend"><span style="color:#3fb950;">█ 正回報</span><span style="color:#ff7b72;">█ 負回報</span><span style="color:#58a6ff;">━ 累計淨額</span><span style="color:#d2a8ff;">┆ 🤖 啟用 AI</span></div>
      </div>
      <div class="chart-box"><canvas id="chart-net-cum" class="pnl-chart"></canvas><div id="tip-net-cum" class="tooltip"></div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>2. 每月出手頻率（總單數／平倉筆數）vs 實付手續費及稅金（線）</h2>
        <div class="legend"><span style="color:#58a6ff;">█ 總成交單數</span><span style="color:#8b949e;">█ 已平倉筆數</span><span style="color:#e3b341;">━ 實付總費用 (HKD)</span></div>
      </div>
      <div class="chart-box"><canvas id="chart-activity-fee" class="pnl-chart"></canvas><div id="tip-activity-fee" class="tooltip"></div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>3. 每月港股 vs 美股淨盈虧 ＆ 勝率（%）趨勢</h2>
        <div class="legend"><span style="color:#3fb950;">█ 港股淨盈虧</span><span style="color:#ffa657;">█ 美股淨盈虧</span><span style="color:#d2a8ff;">━ 勝率 (%)</span></div>
      </div>
      <div class="chart-box"><canvas id="chart-wr-mkt" class="pnl-chart"></canvas><div id="tip-wr-mkt" class="tooltip"></div></div>
    </div>

    <div class="card">
      <div class="card-head"><h2>📋 12 個月彙總表（點擊任何月份即跳入詳細報告）</h2></div>
      <table>
        <thead><tr>
          <th>月份</th><th class="num">總單數</th><th class="num">平倉筆數</th><th class="num">勝率</th><th class="num">PF</th>
          <th class="num">毛賺蝕</th><th class="num">實付費用</th><th class="num">淨賺蝕</th><th class="num">累計淨額</th>
          <th class="num">🇭🇰 港股淨額</th><th class="num">🇺🇸 美股淨額</th>
        </tr></thead>
        <tbody>${{rowsHtml}}</tbody>
      </table>
    </div>
  `;
  drawAllCharts();
}}

function setupCanvas(id) {{
  const c = document.getElementById(id);
  if (!c) return null;
  const r = c.getBoundingClientRect();
  const w = Math.max(320, r.width || 900);
  const h = Math.max(220, r.height || 260);
  const dpr = window.devicePixelRatio || 1;
  c.width = Math.round(w * dpr);
  c.height = Math.round(h * dpr);
  const ctx = c.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  return {{c, ctx, w, h}};
}}

function drawAiMarker(ctx, xPos, padT, plotH) {{
  ctx.save();
  ctx.strokeStyle = "rgba(210,168,255,0.75)";
  ctx.setLineDash([4, 4]);
  ctx.lineWidth = 1.4;
  ctx.beginPath();
  ctx.moveTo(xPos, padT);
  ctx.lineTo(xPos, padT + plotH);
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.fillStyle = "#d2a8ff";
  ctx.font = "bold 10.5px sans-serif";
  ctx.textAlign = "center";
  ctx.fillText("🤖 AI", xPos, padT + 10);
  ctx.restore();
}}

function bindChartTip(canvas, tipId, n, padL, plotW, fmtFn) {{
  const tip = document.getElementById(tipId);
  if (!tip) return;
  canvas.onmousemove = (e) => {{
    const rect = canvas.getBoundingClientRect();
    const rx = e.clientX - rect.left - padL;
    const idx = Math.max(0, Math.min(n - 1, Math.floor((rx / Math.max(1, plotW)) * n)));
    tip.innerHTML = fmtFn(idx);
    tip.style.display = "block";
    const tx = Math.min(rect.width - 190, Math.max(8, e.clientX - rect.left + 12));
    tip.style.left = tx + "px";
    tip.style.top = "10px";
  }};
  canvas.onmouseleave = () => {{ tip.style.display = "none"; }};
}}

function drawAllCharts() {{
  if (!MONTH_KEYS.length) return;
  const aiIdx = MONTH_KEYS.indexOf(AI_CMP.ai_month || "2026-12");
  const nets = MONTH_KEYS.map(k => Number((MONTHLY[k].summary || {{}}).net_pnl_hkd || 0));
  const cums = []; nets.reduce((a, v) => {{ const s = a + v; cums.push(s); return s; }}, 0);
  const orders = MONTH_KEYS.map(k => Number(MONTHLY[k].period_order_count || (Number(MONTHLY[k].period_buy_count||0)+Number(MONTHLY[k].period_sell_count||0))));
  const closed = MONTH_KEYS.map(k => Number((MONTHLY[k].summary || {{}}).count || 0));
  const fees = MONTH_KEYS.map(k => Number(MONTHLY[k].period_cash_fees_hkd || 0));
  const hks = MONTH_KEYS.map(k => Number(((MONTHLY[k].by_market || {{}}).HK || {{}}).net_pnl_hkd || 0));
  const uss = MONTH_KEYS.map(k => Number(((MONTHLY[k].by_market || {{}}).US || {{}}).net_pnl_hkd || 0));
  const wrs = MONTH_KEYS.map(k => (MONTHLY[k].summary || {{}}).win_rate_pct);
  const shortLbl = MONTH_KEYS.map(k => k.slice(5) + "月");

  const padL = 62, padR = 62, padT = 22, padB = 26;
  const n = MONTH_KEYS.length;

  // Chart 1: Monthly Net PnL + Cumulative
  const g1 = setupCanvas("chart-net-cum");
  if (g1) {{
    const {{c, ctx, w, h}} = g1;
    const plotW = w - padL - padR, plotH = h - padT - padB;
    const stepX = plotW / n;
    const maxAbs = Math.max(1000, ...nets.map(Math.abs));
    const yBar = v => padT + plotH/2 - (v / (maxAbs * 1.15)) * (plotH/2);
    const minC = Math.min(0, ...cums), maxC = Math.max(1000, ...cums);
    const spanC = Math.max(1000, maxC - minC);
    const yCum = v => padT + (1 - (v - minC) / spanC) * plotH;

    ctx.strokeStyle = "#21262d"; ctx.beginPath(); ctx.moveTo(padL, padT + plotH/2); ctx.lineTo(padL+plotW, padT + plotH/2); ctx.stroke();
    ctx.fillStyle = "#8b949e"; ctx.font = "10.5px monospace"; ctx.textAlign = "right";
    ctx.fillText(fmtHkd(maxAbs), padL-6, padT+10);
    ctx.fillText("HK$0", padL-6, padT+plotH/2+4);
    ctx.fillText("-" + fmtHkd(maxAbs), padL-6, padT+plotH-2);
    ctx.textAlign = "left";
    ctx.fillStyle = "#58a6ff";
    ctx.fillText(fmtHkd(maxC, true), padL+plotW+5, padT+10);
    ctx.fillText(fmtHkd(minC, true), padL+plotW+5, padT+plotH-2);

    const bw = Math.max(8, stepX * 0.56);
    nets.forEach((v, i) => {{
      const x = padL + (i + 0.5)*stepX - bw/2;
      const y0 = yBar(0), y1 = yBar(v);
      ctx.fillStyle = v >= 0 ? "rgba(63,185,80,0.72)" : "rgba(248,81,73,0.75)";
      ctx.fillRect(x, Math.min(y0,y1), bw, Math.max(2, Math.abs(y1-y0)));
      ctx.fillStyle = "#8b949e"; ctx.textAlign = "center"; ctx.font = "10.5px sans-serif";
      ctx.fillText(shortLbl[i], padL + (i+0.5)*stepX, h - 7);
    }});
    if (aiIdx >= 0) drawAiMarker(ctx, padL + aiIdx * stepX, padT, plotH);
    ctx.strokeStyle = "#58a6ff"; ctx.lineWidth = 2.2; ctx.beginPath();
    cums.forEach((v, i) => {{ const x = padL + (i+0.5)*stepX, y = yCum(v); if (i===0) ctx.moveTo(x,y); else ctx.lineTo(x,y); }});
    ctx.stroke();
    cums.forEach((v, i) => {{ ctx.fillStyle = "#58a6ff"; ctx.beginPath(); ctx.arc(padL+(i+0.5)*stepX, yCum(v), 3, 0, Math.PI*2); ctx.fill(); }});
    bindChartTip(c, "tip-net-cum", n, padL, plotW, i => `<b>${{MONTH_KEYS[i]}}</b><br>單月淨額：<span class="${{clsPnL(nets[i])}}">${{fmtHkd2(nets[i],true)}}</span><br>累計淨額：${{fmtHkd2(cums[i],true)}}`);
  }}

  // Chart 2: Orders/Closed vs Fees
  const g2 = setupCanvas("chart-activity-fee");
  if (g2) {{
    const {{c, ctx, w, h}} = g2;
    const plotW = w - padL - padR, plotH = h - padT - padB;
    const stepX = plotW / n;
    const maxAct = Math.max(5, ...orders, ...closed) * 1.15;
    const maxFee = Math.max(200, ...fees) * 1.15;
    const yAct = v => padT + (1 - v / maxAct) * plotH;
    const yFee = v => padT + (1 - v / maxFee) * plotH;

    ctx.strokeStyle = "#21262d"; ctx.beginPath(); ctx.moveTo(padL, padT+plotH); ctx.lineTo(padL+plotW, padT+plotH); ctx.stroke();
    ctx.fillStyle = "#8b949e"; ctx.font = "10.5px monospace"; ctx.textAlign = "right";
    ctx.fillText(Math.round(maxAct) + "單", padL-6, padT+10);
    ctx.fillText("0", padL-6, padT+plotH-2);
    ctx.textAlign = "left"; ctx.fillStyle = "#e3b341";
    ctx.fillText(fmtHkd(maxFee), padL+plotW+5, padT+10);
    ctx.fillText("HK$0", padL+plotW+5, padT+plotH-2);

    const bw = Math.max(5, stepX * 0.28);
    orders.forEach((v, i) => {{
      const cx = padL + (i + 0.5)*stepX;
      ctx.fillStyle = "rgba(88,166,255,0.65)";
      ctx.fillRect(cx - bw - 1, yAct(v), bw, Math.max(1, padT+plotH - yAct(v)));
      ctx.fillStyle = "rgba(139,148,158,0.65)";
      ctx.fillRect(cx + 1, yAct(closed[i]), bw, Math.max(1, padT+plotH - yAct(closed[i])));
      ctx.fillStyle = "#8b949e"; ctx.textAlign = "center"; ctx.font = "10.5px sans-serif";
      ctx.fillText(shortLbl[i], cx, h - 7);
    }});
    if (aiIdx >= 0) drawAiMarker(ctx, padL + aiIdx * stepX, padT, plotH);
    ctx.strokeStyle = "#e3b341"; ctx.lineWidth = 2.2; ctx.beginPath();
    fees.forEach((v, i) => {{ const x = padL+(i+0.5)*stepX, y = yFee(v); if (i===0) ctx.moveTo(x,y); else ctx.lineTo(x,y); }});
    ctx.stroke();
    fees.forEach((v, i) => {{ ctx.fillStyle = "#e3b341"; ctx.beginPath(); ctx.arc(padL+(i+0.5)*stepX, yFee(v), 3, 0, Math.PI*2); ctx.fill(); }});
    bindChartTip(c, "tip-activity-fee", n, padL, plotW, i => `<b>${{MONTH_KEYS[i]}}</b><br>總成交單：${{orders[i]}} 張<br>已平倉：${{closed[i]}} 筆<br>實付費用：<span class="neg">-${{fmtHkd2(fees[i])}}</span>`);
  }}

  // Chart 3: HK vs US Net PnL + Win Rate %
  const g3 = setupCanvas("chart-wr-mkt");
  if (g3) {{
    const {{c, ctx, w, h}} = g3;
    const plotW = w - padL - padR, plotH = h - padT - padB;
    const stepX = plotW / n;
    const maxM = Math.max(1000, ...hks.map(Math.abs), ...uss.map(Math.abs)) * 1.15;
    const yM = v => padT + plotH/2 - (v / maxM) * (plotH/2);
    const yWr = v => padT + (1 - v / 100) * plotH;

    ctx.strokeStyle = "#21262d"; ctx.beginPath(); ctx.moveTo(padL, padT+plotH/2); ctx.lineTo(padL+plotW, padT+plotH/2); ctx.stroke();
    ctx.fillStyle = "#8b949e"; ctx.font = "10.5px monospace"; ctx.textAlign = "right";
    ctx.fillText(fmtHkd(maxM), padL-6, padT+10);
    ctx.fillText("HK$0", padL-6, padT+plotH/2+4);
    ctx.fillText("-" + fmtHkd(maxM), padL-6, padT+plotH-2);
    ctx.textAlign = "left"; ctx.fillStyle = "#d2a8ff";
    ctx.fillText("100%", padL+plotW+5, padT+10);
    ctx.fillText("50%", padL+plotW+5, padT+plotH/2+4);
    ctx.fillText("0%", padL+plotW+5, padT+plotH-2);

    const bw = Math.max(5, stepX * 0.28);
    MONTH_KEYS.forEach((_, i) => {{
      const cx = padL + (i+0.5)*stepX;
      const y0 = yM(0);
      ctx.fillStyle = "rgba(63,185,80,0.72)";
      ctx.fillRect(cx - bw - 1, Math.min(y0, yM(hks[i])), bw, Math.max(1, Math.abs(yM(hks[i])-y0)));
      ctx.fillStyle = "rgba(255,166,87,0.78)";
      ctx.fillRect(cx + 1, Math.min(y0, yM(uss[i])), bw, Math.max(1, Math.abs(yM(uss[i])-y0)));
      ctx.fillStyle = "#8b949e"; ctx.textAlign = "center"; ctx.font = "10.5px sans-serif";
      ctx.fillText(shortLbl[i], cx, h - 7);
    }});
    if (aiIdx >= 0) drawAiMarker(ctx, padL + aiIdx * stepX, padT, plotH);
    ctx.strokeStyle = "#d2a8ff"; ctx.lineWidth = 2.0; ctx.beginPath();
    let started = false;
    wrs.forEach((v, i) => {{
      if (v == null) return;
      const x = padL+(i+0.5)*stepX, y = yWr(v);
      if (!started) {{ ctx.moveTo(x,y); started = true; }} else ctx.lineTo(x,y);
    }});
    ctx.stroke();
    wrs.forEach((v, i) => {{
      if (v == null) return;
      ctx.fillStyle = "#d2a8ff"; ctx.beginPath(); ctx.arc(padL+(i+0.5)*stepX, yWr(v), 3, 0, Math.PI*2); ctx.fill();
    }});
    bindChartTip(c, "tip-wr-mkt", n, padL, plotW, i => `<b>${{MONTH_KEYS[i]}}</b><br>港股：${{fmtHkd2(hks[i],true)}}<br>美股：${{fmtHkd2(uss[i],true)}}<br>勝率：${{wrs[i]!=null ? wrs[i].toFixed(1)+'%' : '—'}}`);
  }}
}}

function renderPeriodView(kind) {{
  const isWeekly = kind === "weekly";
  const map = isWeekly ? WEEKLY : MONTHLY;
  const keys = (isWeekly ? WEEK_KEYS : MONTH_KEYS).slice().reverse();
  const pane = document.getElementById(isWeekly ? "pane-weekly" : "pane-monthly");
  if (!keys.length) {{
    pane.innerHTML = `<div class="card empty-msg">暫無${{isWeekly ? "每週" : "每月"}}報告紀錄。${{isWeekly ? "逢週六朝早系統會自動追加最新週報。" : ""}}</div>`;
    return;
  }}
  let activeKey = isWeekly ? selWeek : selMonth;
  if (!map[activeKey]) activeKey = keys[0];
  if (isWeekly) selWeek = activeKey; else selMonth = activeKey;
  const r = map[activeKey];
  const s = r.summary || {{}};
  const hk = (r.by_market || {{}}).HK || {{}};
  const us = (r.by_market || {{}}).US || {{}};
  const aiS = (r.by_source || {{}}).AI || {{}};
  const perS = (r.by_source || {{}}).PERSONAL || {{}};
  const ordCnt = Number(r.period_order_count || (Number(r.period_buy_count||0)+Number(r.period_sell_count||0)));

  const pillsHtml = keys.map(k => {{
    const act = k === activeKey ? "active" : "";
    return `<button type="button" class="pill-btn ${{act}}" onclick="${{isWeekly ? `selWeek='${{k}}'` : `selMonth='${{k}}'`}};renderPeriodView('${{kind}}')">${{k}}${{map[k].is_mtd ? " (MTD)" : ""}}</button>`;
  }}).join("");

  const bdRows = Object.entries(r.fee_breakdown_hkd || {{}}).map(([cat, amt]) => {{
    const pct = Number(r.period_cash_fees_hkd || 0) > 0 ? (Number(amt) / Number(r.period_cash_fees_hkd) * 100).toFixed(1) : "0.0";
    return `<tr><td>${{esc(cat)}}</td><td class="num">${{fmtHkd2(amt)}}</td><td class="num">${{pct}}%</td></tr>`;
  }}).join("") || `<tr><td colspan="3" class="muted">期內無交易收費</td></tr>`;

  const trades = r.trades || [];
  const tRows = trades.map(t => {{
    const searchStr = `${{t.ticker}} ${{t.name}} ${{t.source}}`.toLowerCase();
    return `<tr class="trow-${{kind}}" data-q="${{esc(searchStr)}}">
      <td>${{esc(t.exit_date)}}</td>
      <td><b>${{esc(t.ticker)}}</b> <span class="muted">${{esc(t.name)}}</span></td>
      <td>${{esc(t.source)}}</td>
      <td class="num">${{t.hold_days}}日</td>
      <td class="num">${{t.qty}}</td>
      <td class="num">${{Number(t.avg_entry_price).toFixed(2)}} → ${{Number(t.exit_price).toFixed(2)}}</td>
      <td class="num">${{fmtCur(t.gross_pnl, t.currency, true)}}</td>
      <td class="num neg">-${{fmtCur(t.total_fee, t.currency)}}</td>
      <td class="num ${{clsPnL(t.net_pnl)}}"><b>${{fmtCur(t.net_pnl, t.currency, true)}}</b> (${{Number(t.net_return_pct)>=0?'+':''}}${{Number(t.net_return_pct).toFixed(2)}}%)</td>
    </tr>`;
  }}).join("") || `<tr><td colspan="9" class="empty-msg">期內暫無已平倉配對紀錄</td></tr>`;

  const cRows = (r.non_trade_cash_logs || []).map(x => `<tr><td>${{esc(x.date)}}</td><td>${{esc(x.transaction_name)}}</td><td>${{esc(x.symbol)}}</td><td class="num">${{Number(x.cash_change)>=0?'+':''}}${{Number(x.cash_change).toFixed(2)}}</td></tr>`).join("") || `<tr><td colspan="4" class="muted">期內暫無股息／利息紀錄</td></tr>`;

  pane.innerHTML = `
    <div class="pills">${{pillsHtml}}</div>
    <div class="kpis">
      <div class="kpi"><div class="kpi-l">${{esc(r.period_label)}}｜毛賺蝕</div><div class="kpi-v">${{fmtHkd2(s.gross_pnl_hkd, true)}}</div><div class="kpi-s">${{r.start_date}} 至 ${{r.end_date}}</div></div>
      <div class="kpi"><div class="kpi-l">期內實付總費用（含未平倉買單）</div><div class="kpi-v neg">-${{fmtHkd2(r.period_cash_fees_hkd)}}</div><div class="kpi-s">成交費率 ${{Number(r.fee_ratio_of_turnover_pct||0).toFixed(3)}}% ｜ 總單 ${{ordCnt}} 張</div></div>
      <div class="kpi"><div class="kpi-l">已平倉扣費淨賺蝕</div><div class="kpi-v ${{clsPnL(s.net_pnl_hkd)}}">${{fmtHkd2(s.net_pnl_hkd, true)}}</div><div class="kpi-s">配對費用 -${{fmtHkd2(s.total_fee_hkd)}}</div></div>
      <div class="kpi"><div class="kpi-l">勝率 / Profit Factor</div><div class="kpi-v">${{s.win_rate_pct != null ? s.win_rate_pct.toFixed(1)+'%' : '—'}}</div><div class="kpi-s">${{s.count || 0}} 筆平倉 ｜ PF ${{s.profit_factor != null ? Number(s.profit_factor).toFixed(2) : '—'}}</div></div>
    </div>
    <div class="era-grid">
      <div class="card" style="margin-bottom:0;">
        <div class="card-head"><h2>🧾 費用科目拆解 (HKD)</h2></div>
        <table><thead><tr><th>費用科目</th><th class="num">金額</th><th class="num">佔比</th></tr></thead><tbody>${{bdRows}}</tbody></table>
      </div>
      <div class="card" style="margin-bottom:0;">
        <div class="card-head"><h2>🌏 港美市場 ＆ AI vs 私人對比</h2></div>
        <table><thead><tr><th>分組</th><th class="num">筆數</th><th class="num">勝率</th><th class="num">費用</th><th class="num">淨額 (HKD)</th></tr></thead><tbody>
          <tr><td>🇭🇰 港股</td><td class="num">${{hk.count||0}}</td><td class="num">${{hk.win_rate_pct!=null?hk.win_rate_pct+'%':'—'}}</td><td class="num neg">-${{fmtHkd(hk.total_fee_hkd)}}</td><td class="num ${{clsPnL(hk.net_pnl_hkd)}}">${{fmtHkd(hk.net_pnl_hkd,true)}}</td></tr>
          <tr><td>🇺🇸 美股</td><td class="num">${{us.count||0}}</td><td class="num">${{us.win_rate_pct!=null?us.win_rate_pct+'%':'—'}}</td><td class="num neg">-${{fmtHkd(us.total_fee_hkd)}}</td><td class="num ${{clsPnL(us.net_pnl_hkd)}}">${{fmtHkd(us.net_pnl_hkd,true)}}</td></tr>
          <tr><td>🤖 AI 建議</td><td class="num">${{aiS.count||0}}</td><td class="num">${{aiS.win_rate_pct!=null?aiS.win_rate_pct+'%':'—'}}</td><td class="num neg">-${{fmtHkd(aiS.total_fee_hkd)}}</td><td class="num ${{clsPnL(aiS.net_pnl_hkd)}}">${{fmtHkd(aiS.net_pnl_hkd,true)}}</td></tr>
          <tr><td>👤 私人操作</td><td class="num">${{perS.count||0}}</td><td class="num">${{perS.win_rate_pct!=null?perS.win_rate_pct+'%':'—'}}</td><td class="num neg">-${{fmtHkd(perS.total_fee_hkd)}}</td><td class="num ${{clsPnL(perS.net_pnl_hkd)}}">${{fmtHkd(perS.net_pnl_hkd,true)}}</td></tr>
        </tbody></table>
      </div>
    </div>
    <div class="card" style="margin-top:14px;">
      <div class="card-head">
        <h2>📜 已平倉逐筆 FIFO 明細（原幣扣費後）</h2>
        <input type="text" class="search-in" placeholder="🔍 篩選代號、名稱或來源..." oninput="filterTrades('${{kind}}', this.value)">
      </div>
      <table><thead><tr><th>平倉日</th><th>標的</th><th>來源</th><th class="num">持有</th><th class="num">股數</th><th class="num">買入 → 賣出</th><th class="num">毛賺蝕</th><th class="num">實扣費用</th><th class="num">淨賺蝕 (%)</th></tr></thead><tbody>${{tRows}}</tbody></table>
    </div>
    <div class="card">
      <div class="card-head"><h2>💵 期內股息／利息／雜項現金流</h2></div>
      <table><thead><tr><th>日期</th><th>項目</th><th>代號</th><th class="num">金額（原幣）</th></tr></thead><tbody>${{cRows}}</tbody></table>
    </div>
  `;
}}

function filterTrades(kind, q) {{
  const low = String(q || "").trim().toLowerCase();
  document.querySelectorAll(".trow-" + kind).forEach(tr => {{
    tr.style.display = (!low || (tr.getAttribute("data-q") || "").includes(low)) ? "" : "none";
  }});
}}

window.addEventListener("resize", () => {{ if (curTab === "overview") drawAllCharts(); }});
renderOverview();
</script>
</body>
</html>"""

    hub_path = os.path.join(reports_dir, "pnl_hub.html")
    with open(hub_path, "w", encoding="utf-8") as f:
        f.write(hub_html)
    return hub_path


def create_desktop_hub_shortcut(hub_path: str = PNL_HUB_HTML_PATH) -> str:
    """於桌面建立一鍵開啟整合版面 pnl_hub.html 的捷徑（.url）"""
    try:
        from migrate_tool import find_desktop_dir  # noqa: PLC0415

        desktop = find_desktop_dir(PROJECT_DIR)
    except Exception:
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    os.makedirs(desktop, exist_ok=True)
    url_file = f"file:///{os.path.abspath(hub_path).replace(os.sep, '/')}"
    shortcut_path = os.path.join(desktop, "Stock_Radar_扣費戰報總覽.url")
    with open(shortcut_path, "w", encoding="utf-8") as f:
        f.write(f"[InternetShortcut]\nURL={url_file}\n")
    return shortcut_path


def backfill_monthly_history(
    start_month: str = "2026-01",
    end_date: date | None = None,
    include_current_week: bool = True,
    client: FutuMcpClient | None = None,
    reports_dir: str = REPORTS_DIR,
    fees_cache_path: str = FEES_CACHE_PATH,
    open_hub: bool = False,
) -> dict[str, Any]:
    """一次過回補 start_month 至 end_date 全部分月扣費報告（含前 90 日 FIFO 種子）並生成 pnl_hub.html"""
    y0, m0 = [int(x) for x in start_month.strip().split("-", 1)]
    first_m = date(y0, m0, 1)
    end_d = end_date or datetime.now(HK_TZ).date()
    seed_start = first_m - timedelta(days=FIFO_LOOKBACK_DAYS)

    mcp = client or FutuMcpClient()
    acc_id = _select_active_account_id(mcp)

    # 按 90 日分段拉取，避免單次區間過長遺漏歷史成交
    seen_deals: set[str] = set()
    all_fills: list[dict[str, Any]] = []
    cur_s = seed_start
    while cur_s <= end_d:
        cur_e = min(end_d, cur_s + timedelta(days=89))
        sdt = datetime.combine(cur_s, dt_time(0, 0), tzinfo=HK_TZ)
        edt = datetime.combine(cur_e, dt_time(23, 59, 59), tzinfo=HK_TZ)
        for mkt in ("HK", "US"):
            chunk = fetch_fills_history_paginated(mcp, acc_id, mkt, sdt, edt, max_pages=40)
            for fl in chunk:
                did = str(fl.get("deal_id") or "")
                if did and did in seen_deals:
                    continue
                if did:
                    seen_deals.add(did)
                all_fills.append(fl)
        cur_s = cur_e + timedelta(days=1)

    all_fills.sort(key=lambda x: (x["ts_hk"], x["side"], x["deal_id"]))
    order_ids = list(dict.fromkeys(f["order_id"] for f in all_fills if f.get("order_id")))
    print(f"[BACKFILL] 已拉取成交 {len(all_fills)} 筆（獨立訂單 {len(order_ids)} 張），正同步逐單真實收費快取...")
    order_fees = fetch_order_fees_cached(mcp, acc_id, order_ids, cache_path=fees_cache_path)

    ledger_p = os.path.join(PROJECT_DIR, "trades_ledger.csv")
    ledger_trades = load_trades(ledger_p) if os.path.exists(ledger_p) else []

    # 逐月計算並寫入 CSV + store
    months_done: list[str] = []
    y_cur, m_cur = y0, m0
    while (y_cur, m_cur) <= (end_d.year, end_d.month):
        ms = date(y_cur, m_cur, 1)
        last_dom = calendar.monthrange(y_cur, m_cur)[1]
        is_mtd = (y_cur == end_d.year and m_cur == end_d.month and end_d.day < last_dom)
        me = end_d if is_mtd else date(y_cur, m_cur, last_dom)
        p_key = f"{y_cur:04d}-{m_cur:02d}_MTD" if is_mtd else f"{y_cur:04d}-{m_cur:02d}"
        p_lbl = f"{y_cur} 年 {m_cur} 月至今（MTD）" if is_mtd else f"{y_cur} 年 {m_cur} 月月報"
        cash_logs = []
        try:
            cash_logs = fetch_cash_logs_non_trade(
                mcp, acc_id,
                datetime.combine(ms, dt_time(0, 0), tzinfo=HK_TZ),
                datetime.combine(me, dt_time(23, 59, 59), tzinfo=HK_TZ),
            )
        except Exception:
            cash_logs = []
        rep = compute_fifo_pnl_report(
            fills=all_fills,
            order_fees=order_fees,
            start_date=ms,
            end_date=me,
            period_key=p_key,
            period_label=p_lbl,
            ledger_trades=ledger_trades,
            usd_to_hkd=DEFAULT_USD_TO_HKD,
            non_trade_cash_logs=cash_logs,
        )
        write_local_pnl_reports(rep, reports_dir=reports_dir)
        upsert_report_to_store(rep, reports_dir=reports_dir)
        months_done.append(f"{y_cur:04d}-{m_cur:02d}")
        if m_cur == 12:
            y_cur += 1
            m_cur = 1
        else:
            m_cur += 1

    if include_current_week:
        ws, we, wk_key, wk_lbl = resolve_period_range("weekly", now_dt=datetime.combine(end_d, dt_time(12, 0), tzinfo=HK_TZ))
        wk_rep = compute_fifo_pnl_report(
            fills=all_fills,
            order_fees=order_fees,
            start_date=ws,
            end_date=we,
            period_key=wk_key,
            period_label=wk_lbl,
            ledger_trades=ledger_trades,
            usd_to_hkd=DEFAULT_USD_TO_HKD,
            non_trade_cash_logs=[],
        )
        write_local_pnl_reports(wk_rep, reports_dir=reports_dir)
        upsert_report_to_store(wk_rep, reports_dir=reports_dir)

    store = load_reports_store(reports_dir)
    hub_path = build_pnl_hub_html(store=store, reports_dir=reports_dir)
    if open_hub and os.path.exists(hub_path):
        try:
            webbrowser.open(f"file:///{hub_path.replace(os.sep, '/')}")
        except Exception:
            pass
    return {
        "hub_path": hub_path,
        "months_done": months_done,
        "fills_count": len(all_fills),
        "orders_count": len(order_ids),
        "ai_comparison": compute_ai_era_comparison(store["monthly"]),
    }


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
    upsert_report_to_store(report, reports_dir=reports_dir)
    hub_path = build_pnl_hub_html(reports_dir=reports_dir)
    report["html_path"] = paths["html_path"]
    report["csv_path"] = paths["csv_path"]
    report["hub_path"] = hub_path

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
    parser.add_argument("--backfill-from", default="", help="一次過回補指定起始月份至今日（例：2026-01）並更新 pnl_hub.html")
    parser.add_argument("--rebuild-hub", action="store_true", help="由現有 pnl_reports_store.json 重建整合版面 pnl_hub.html")
    parser.add_argument("--create-shortcut", action="store_true", help="於桌面建立一鍵開啟整合版面捷徑")
    parser.add_argument("--telegram", action="store_true", help="同時發送私密簡報至 Telegram")
    parser.add_argument("--open", action="store_true", help="完成後於瀏覽器打開本機 HTML 報表")
    args = parser.parse_args(argv)

    if args.backfill_from.strip():
        res = backfill_monthly_history(start_month=args.backfill_from.strip(), open_hub=args.open)
        print(f"[OK] 已完成 {len(res['months_done'])} 個月回補（{res['months_done'][0]}..{res['months_done'][-1]}）| 成交 {res['fills_count']} 筆 | 訂單 {res['orders_count']} 張")
        print(f"HUB : {res['hub_path']}")
        if args.create_shortcut:
            sc = create_desktop_hub_shortcut(res["hub_path"])
            print(f"捷徑: {sc}")
        return 0

    if args.rebuild_hub:
        hub_path = build_pnl_hub_html()
        print(f"[OK] 已重建整合版面：{hub_path}")
        if args.create_shortcut:
            sc = create_desktop_hub_shortcut(hub_path)
            print(f"捷徑: {sc}")
        if args.open and os.path.exists(hub_path):
            try:
                webbrowser.open(f"file:///{hub_path.replace(os.sep, '/')}")
            except Exception:
                pass
        return 0

    rep = generate_pnl_report(
        period=args.period,
        month_str=args.month,
        start_str=args.start,
        end_str=args.end,
        send_telegram=args.telegram,
        open_html=args.open,
    )
    if args.create_shortcut:
        sc = create_desktop_hub_shortcut(rep["hub_path"])
        print(f"捷徑: {sc}")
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
    print(f"HUB : {rep['hub_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
