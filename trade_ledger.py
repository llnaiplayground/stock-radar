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
import re
from datetime import date, datetime, timedelta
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
US_TIME_REVIEW_TRADING_DAYS = 21
CORE_ETF_TICKERS = frozenset({"2800.HK", "02800.HK", "QQQ", "SPY", "SOXX", "CIBR", "SGOV"})


def count_trading_days_held(entry_date_str: str, ref_dt: datetime | None = None) -> int | None:
    """計算自開倉日後至基準日止經歷之平日交易日數（剔除週末，精確覆蓋波段持倉期）。"""
    raw = str(entry_date_str or "").strip()[:10]
    if not raw:
        return None
    try:
        start_d = date.fromisoformat(raw)
    except ValueError:
        return None
    end_d = (ref_dt or datetime.now(ZoneInfo("Asia/Hong_Kong"))).date()
    if end_d <= start_d:
        return 0
    cnt = 0
    cur = start_d + timedelta(days=1)
    while cur <= end_d:
        if cur.weekday() < 5:
            cnt += 1
        cur += timedelta(days=1)
    return cnt


def get_open_holding_days_map(
    ledger_path: str = DEFAULT_LEDGER_PATH,
    ref_dt: datetime | None = None,
) -> dict[str, dict]:
    """讀取帳本內所有未平倉標的之持倉交易日數（同時建立 4/5 碼港股別名防對不上）。"""
    if not ledger_path or not os.path.exists(ledger_path):
        return {}
    try:
        trades = load_trades(ledger_path)
    except Exception:
        return {}

    result: dict[str, dict] = {}
    for t in trades:
        if str(t.get("status") or "").upper() != "OPEN":
            continue
        raw_tk = str(t.get("ticker") or "").strip().upper()
        entry_raw = str(t.get("entry_date") or "").strip()[:10]
        if not raw_tk or not entry_raw:
            continue
        days = count_trading_days_held(entry_raw, ref_dt=ref_dt)
        if days is None:
            continue
        mkt = str(t.get("market") or ("HK" if raw_tk.endswith(".HK") else "US")).strip().upper()
        is_etf = raw_tk in CORE_ETF_TICKERS
        rec = {
            "entry_date": entry_raw,
            "held_trading_days": days,
            "market": mkt,
            "time_review_21d": bool(mkt == "US" and (not is_etf) and days >= US_TIME_REVIEW_TRADING_DAYS),
        }
        aliases = [raw_tk]
        if raw_tk.endswith(".HK"):
            code_part = raw_tk[:-3]
            if code_part.isdigit():
                aliases.append(f"{code_part.zfill(4)}.HK")
                aliases.append(f"{code_part.zfill(5)}.HK")
        for key in dict.fromkeys(aliases):
            prev = result.get(key)
            if prev is None or days > prev["held_trading_days"]:
                result[key] = rec
    return result


def evaluate_hk_holding_runway(item: dict) -> dict | None:
    """
    評估港股非 ETF 持倉達成 +15% 中長線波段目標之空間與動能（86 隻港股 2 年零未來函數 8,081 快照實證）：
    - HARD_TARGET（難達 +15%）：60 日最大空間 < 10.0% 且 (RS20 < 0% 或 縮量 < 0.7x 或 Res1 < 3.0%)
    - QUALIFIED（合資格中長強股）：60 日最大空間 >= 10.0% 且 RS20 > +5.0%
    """
    if not isinstance(item, dict):
        return None
    sym = str(item.get("ticker") or "").strip().upper()
    if sym and (not sym.endswith(".HK") or sym in CORE_ETF_TICKERS):
        return None
    close_v = float(item.get("close") or 0.0)
    if close_v <= 0:
        return None

    def _pct(px_val: object, precomp: object) -> float | None:
        if precomp is not None and precomp != "":
            try:
                return float(precomp)
            except (TypeError, ValueError):
                pass
        if px_val is not None and px_val != "":
            try:
                px_f = float(px_val)
                if px_f > 0:
                    return (px_f / close_v - 1.0) * 100.0
            except (TypeError, ValueError):
                pass
        return None

    r1_pct = _pct(item.get("res1_price"), item.get("res1_pct"))
    r2_pct = _pct(item.get("res2_price"), item.get("res2_pct"))
    candidates = [x for x in (r1_pct, r2_pct) if x is not None]
    if not candidates:
        return None
    res1_f = r1_pct if r1_pct is not None else r2_pct
    res2_f = r2_pct if r2_pct is not None else r1_pct
    max_runway = max(candidates)

    rs_val = None
    if item.get("rs_value") is not None and item.get("rs_value") != "":
        try:
            rs_val = float(item["rs_value"])
        except (TypeError, ValueError):
            rs_val = None
    rvol = None
    if item.get("rvol") is not None and item.get("rvol") != "":
        try:
            rvol = float(item["rvol"])
        except (TypeError, ValueError):
            rvol = None

    if max_runway < 10.0:
        if rs_val is not None and rs_val < 0.0:
            reason = f"跑輸盈富(RS {rs_val:+.1f}%)"
            hit_21d, hit_oos = 9.1, 6.8
        elif rvol is not None and rvol < 0.7:
            reason = f"縮量({rvol:.2f}x)"
            hit_21d, hit_oos = 10.3, 7.6
        elif res1_f is not None and res1_f < 3.0:
            reason = f"極窄貼頂(Res1 {res1_f:+.1f}%)"
            hit_21d, hit_oos = 10.6, 3.7
        else:
            return None
        return {
            "status": "HARD_TARGET",
            "res1_pct": round(float(res1_f), 1),
            "res2_pct": round(float(res2_f), 1),
            "max_runway_pct": round(float(max_runway), 1),
            "rs_value": round(rs_val, 2) if rs_val is not None else None,
            "rvol": round(rvol, 2) if rvol is not None else None,
            "reason": reason,
            "hit_21d_pct": hit_21d,
            "hit_oos_pct": hit_oos,
            "digest_tag": (
                f"[🔄港轉美候選:空間{max_runway:.1f}%<10%・{reason}・"
                f"21日達+15%僅{hit_21d:.1f}%(OOS {hit_oos:.1f}%)]"
            ),
            "note": (
                f"空間僅 {max_runway:.1f}%(<10%)｜{reason}｜"
                f"實證21日達+15%僅 {hit_21d:.1f}%(OOS {hit_oos:.1f}%)｜"
                "轉倉費約0.24%–0.54% vs 美股V2均+2.44%/13.1日"
            ),
        }

    if max_runway >= 10.0 and rs_val is not None and rs_val > 5.0:
        return {
            "status": "QUALIFIED",
            "res1_pct": round(float(res1_f), 1),
            "res2_pct": round(float(res2_f), 1),
            "max_runway_pct": round(float(max_runway), 1),
            "rs_value": round(rs_val, 2),
            "rvol": round(rvol, 2) if rvol is not None else None,
            "reason": f"空間充足+RS強({rs_val:+.1f}%)",
            "hit_21d_pct": 21.3,
            "hit_oos_pct": 16.4,
            "digest_tag": (
                f"[✅港股空間達標:空間{max_runway:.1f}%・RS {rs_val:+.1f}%・"
                "21日達+15%約21.3%(勿誤沽)]"
            ),
            "note": (
                f"空間 {max_runway:.1f}% 達標且 RS {rs_val:+.1f}% 強勢（21日達+15%約21.3%），合資格續抱勿誤沽"
            ),
        }
    return None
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


_SECTOR_TICKER_MAP: dict[str, tuple[str, ...]] = {
    "航空/旅遊": ("DAL", "0293.HK", "UAL", "AAL", "LUV", "0753.HK", "0670.HK", "1055.HK", "BKNG", "ABNB", "MAR", "HLT", "RCL", "CCL"),
    "AI/算力/半導體": ("SMCI", "NXPI", "NVDA", "AMD", "AVGO", "TSM", "ASML", "KLAC", "LRCX", "AMAT", "MKSI", "INTC", "QCOM", "TXN", "MU", "MRVL", "ANET", "COHR", "APH", "TEL", "0100.HK", "SHAZ", "0981.HK", "1347.HK", "6869.HK"),
    "消費電子/光學": ("2018.HK", "2382.HK", "0992.HK", "0285.HK"),
    "電力/工業/國防": ("GEV", "NOC", "LMT", "RTX", "GD", "BAH", "VNT", "ETN", "PWR", "PH", "EMR", "GLW", "CAT", "DE", "HON", "GE", "URI"),
    "醫藥/醫療": ("GMAB", "LLY", "NVO", "UNH", "JNJ", "ABBV", "MRK", "ISRG", "SYK", "BSX", "6078.HK", "KNSA", "ROIV", "RPRX", "WAT", "ILMN", "ZBH", "EW", "MDT", "1093.HK", "2269.HK", "6160.HK", "GKOS", "MRNA", "GILD", "INSM", "KOD", "AMGN", "VRTX", "REGN", "BMY", "PFE", "2268.HK", "2359.HK", "2228.HK", "1177.HK", "1801.HK"),
    "消費/零售/餐飲": ("6862.HK", "0300.HK", "COST", "WMT", "TGT", "FIGS", "DUOL", "PG", "KO", "PEP", "MCD", "SBUX", "NKE", "9992.HK", "9633.HK", "0291.HK", "1929.HK"),
    "互聯網/軟件/金融": ("0700.HK", "9988.HK", "1810.HK", "3690.HK", "9618.HK", "9999.HK", "0165.HK", "1299.HK", "0388.HK", "COIN", "CRCL", "SHOP", "MA", "V", "BRK-B", "MSFT", "AAPL", "GOOGL", "META", "AMZN", "PLTR", "CRM", "NOW", "SNOW", "CRWD", "PANW", "NTSK", "ZS", "OKTA", "NET", "FTNT", "CYBR", "RBRK", "BOX", "PCOR", "NAVN", "GEN", "DDOG"),
    "ETF/指數": ("2800.HK", "2828.HK", "3033.HK", "SPY", "QQQ", "IWM", "DIA", "SGOV", "SH", "TLT"),
}


def _clean_habit_text(text: object, max_len: int = 120) -> str:
    s = str(text or "").replace("\r", " ").replace("\n", " ").strip()
    s = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email]", s)
    s = re.sub(r"[A-Za-z]:\\[^\s]+", "[path]", s)
    return s[:max_len]


def _infer_trade_sector(ticker: str, name: str = "", sector_map: dict[str, str] | None = None) -> str:
    """將港美股代號映射為中文板塊名稱（用於合併持倉行業重疊預警）"""
    tk = _normalize_symbol(ticker)
    if sector_map:
        mapped = sector_map.get(tk) or sector_map.get(str(ticker or "").strip().upper())
        if mapped:
            return _clean_habit_text(mapped, 32)
    for sec_name, members in _SECTOR_TICKER_MAP.items():
        if tk in members:
            return sec_name
    nm = f"{tk} {name}".upper()
    if any(k in nm for k in ("AIRLINE", "AIRWAYS", "航空", "TRAVEL")):
        return "航空/旅遊"
    if any(k in nm for k in ("ETF", "TRACKER FUND", "盈富")):
        return "ETF/指數"
    if any(k in nm for k in ("SEMICONDUCTOR", "MICRO", "AI ", "CHIP", "光通訊", "算力")):
        return "AI/算力/半導體"
    if any(k in nm for k in ("PHARMA", "BIO", "MEDICAL", "HEALTH", "THERAPEUTICS", "GILEAD", "MODERNA", "GLAUKOS", "ONCOLOGY", "醫療", "醫藥", "生物", "製藥", "藥業")):
        return "醫藥/醫療"
    return "其他個股"


def build_market_context_from_cache(cache_data: dict) -> dict:
    """從 scan_cache.json 抽取最新價格、歷史 20 日均線 (entry_sma20_map) 與大市紅燈日期備援"""
    prices = build_price_map_from_cache(cache_data or {})
    entry_sma20_map: dict[str, dict[str, float]] = {}

    def _ingest_bars(tk_raw: str, bars: object) -> None:
        tk = _normalize_symbol(tk_raw)
        if not tk or not isinstance(bars, list):
            return
        for bar in bars:
            if not isinstance(bar, (list, tuple)) or len(bar) < 6:
                continue
            dt_s = str(bar[0] or "").strip()[:10]
            sma20 = _to_float(bar[5])
            if dt_s and sma20 is not None and sma20 > 0:
                entry_sma20_map.setdefault(tk, {})[dt_s] = sma20

    for key in ("US", "HK", "WEEKLY_US", "WEEKLY_HK"):
        block = (cache_data or {}).get(key) or {}
        for it in (block.get("all_items") or block.get("items") or []):
            if isinstance(it, dict):
                _ingest_bars(it.get("ticker", ""), it.get("chart_bars"))
    for tk_raw, it in ((cache_data or {}).get("CUSTOM") or {}).items():
        if isinstance(it, dict):
            _ingest_bars(tk_raw, it.get("chart_bars"))

    red_regime_dates: dict[str, set[str]] = {"US": set(), "HK": set()}
    regime = (cache_data or {}).get("market_regime") or {}
    for mkt in ("US", "HK"):
        reg_txt = str(regime.get(mkt) or "")
        if any(k in reg_txt for k in ("🔴", "深度偏弱", "跌穿 50", "跌穿50")):
            dt_upd = str(((cache_data or {}).get(mkt) or {}).get("updated_at") or "")[:10]
            if dt_upd:
                red_regime_dates[mkt].add(dt_upd)

    return {
        "prices": prices,
        "entry_sma20_map": entry_sma20_map,
        "red_regime_dates": red_regime_dates,
    }


def _lookup_entry_sma20(tk: str, entry_date: str, entry_sma20_map: dict[str, dict[str, float]] | None) -> float | None:
    if not entry_sma20_map or not entry_date:
        return None
    bars = entry_sma20_map.get(tk)
    if not bars:
        return None
    dt_s = entry_date[:10]
    if dt_s in bars:
        return bars[dt_s]
    try:
        target_d = datetime.fromisoformat(dt_s).date()
    except ValueError:
        return None
    for delta in range(1, 6):
        prev_s = (target_d - timedelta(days=delta)).isoformat()
        if prev_s in bars:
            return bars[prev_s]
    return None


def _is_entry_red_regime(mkt: str, entry_date: str, notes: str, red_regime_dates: dict[str, set[str]] | set[str] | None) -> bool:
    if any(k in (notes or "") for k in ("紅燈", "🔴")):
        return True
    if not red_regime_dates or not entry_date:
        return False
    dt_s = entry_date[:10]
    if isinstance(red_regime_dates, dict):
        return dt_s in (red_regime_dates.get(mkt) or set())
    return dt_s in red_regime_dates


def _is_overruled_grok_veto(tk: str, entry_date: str, notes: str, grok_decisions: list[dict] | None) -> bool:
    if "逆否決" in (notes or ""):
        return True
    if not grok_decisions or not entry_date:
        return False
    try:
        entry_d = datetime.fromisoformat(entry_date[:10]).date()
    except ValueError:
        return False
    for d in grok_decisions:
        if _normalize_symbol(d.get("ticker", "")) != tk:
            continue
        if str(d.get("verdict") or "").strip().upper() != "VETO":
            continue
        dec_raw = str(d.get("date") or d.get("ts") or "").strip()[:10]
        if not dec_raw:
            continue
        try:
            dec_d = datetime.fromisoformat(dec_raw).date()
        except ValueError:
            continue
        if 0 <= (entry_d - dec_d).days <= 5:
            return True
    return False


def analyze_personal_trading_habits(
    trades: list[dict],
    price_map: dict[str, float],
    entry_sma20_map: dict[str, dict[str, float]] | None = None,
    red_regime_dates: dict[str, set[str]] | set[str] | None = None,
    sector_map: dict[str, str] | None = None,
    grok_decisions: list[dict] | None = None,
    min_stat_sample: int = 20,
) -> dict:
    """
    0 Token 量化分析個人買賣習慣與利弊（只輸出百分比、日數與筆數，絕不輸出金額或股數）。
    涵蓋 6 大維度：倉位與單筆風險、止蝕衛生、高追 vs 貼線、大市紅燈逆勢出手、盈虧比/逆否決對賭、同板塊重疊。
    """
    if not trades:
        return {
            "sample_size": {"total": 0, "personal": 0, "ai": 0, "closed": 0},
            "sample_maturity": f"尚無交易紀錄（待累積滿 {min_stat_sample} 筆後顯著性提升）",
            "checks": [],
            "strengths": [],
            "risks": [],
            "summary_line": "尚無交易紀錄，待成交同步後自動啟動買賣習慣與利弊體檢。",
        }

    enriched: list[dict] = []
    for raw_t in trades:
        tk = _normalize_symbol(raw_t.get("ticker", ""))
        src = normalize_trade_source(raw_t.get("source", ""), raw_t.get("strategy", ""), raw_t.get("notes", ""))
        mkt = str(raw_t.get("market") or ("HK" if tk.endswith(".HK") else "US")).strip().upper()
        entry = float(raw_t.get("entry_price") or 0.0)
        weight = float(raw_t.get("weight_pct") or 0.0)
        stop = _to_float(raw_t.get("stop_price"))
        exit_px = _to_float(raw_t.get("exit_price"))
        status = "CLOSED" if (exit_px is not None and exit_px > 0) else "OPEN"
        cur_px = exit_px if status == "CLOSED" else price_map.get(tk)
        ret_pct = ((cur_px - entry) / entry * 100.0) if (cur_px and cur_px > 0 and entry > 0) else None
        stop_abs_pct = (abs(entry - stop) / entry * 100.0) if (stop and stop > 0 and entry > 0) else None
        risk_pct = (weight * stop_abs_pct / 100.0) if (stop_abs_pct is not None and weight > 0) else None

        hold_days = None
        if status == "CLOSED" and raw_t.get("entry_date") and raw_t.get("exit_date"):
            try:
                d0 = datetime.fromisoformat(str(raw_t["entry_date"])[:10]).date()
                d1 = datetime.fromisoformat(str(raw_t["exit_date"])[:10]).date()
                hold_days = max(0, (d1 - d0).days)
            except ValueError:
                hold_days = None

        sma20_entry = _lookup_entry_sma20(tk, str(raw_t.get("entry_date") or ""), entry_sma20_map)
        dist20_pct = ((entry - sma20_entry) / sma20_entry * 100.0) if (sma20_entry and sma20_entry > 0 and entry > 0) else None
        notes_s = _clean_habit_text(raw_t.get("notes", ""), 140)
        enriched.append({
            **raw_t,
            "ticker": tk,
            "source": src,
            "market": mkt,
            "entry": entry,
            "weight": weight,
            "stop": stop,
            "status": status,
            "ret_pct": ret_pct,
            "stop_abs_pct": stop_abs_pct,
            "risk_pct": risk_pct,
            "hold_days": hold_days,
            "dist20_pct": dist20_pct,
            "is_red_regime": _is_entry_red_regime(mkt, str(raw_t.get("entry_date") or ""), notes_s, red_regime_dates),
            "is_overruled_veto": _is_overruled_grok_veto(tk, str(raw_t.get("entry_date") or ""), notes_s, grok_decisions),
            "sector": _infer_trade_sector(tk, str(raw_t.get("name") or ""), sector_map=sector_map),
        })

    per_trades = [t for t in enriched if t["source"] == "PERSONAL"]
    ai_trades = [t for t in enriched if t["source"] == "AI"]
    closed_all = [t for t in enriched if t["status"] == "CLOSED" and t["ret_pct"] is not None]
    total_cnt = len(enriched)
    maturity_short = f"早期觀察<{min_stat_sample}筆" if total_cnt < min_stat_sample else "統計有效"
    sample_maturity = (
        f"早期觀察（累計 {total_cnt}/{min_stat_sample} 筆，數據未達統計顯著，暫不宜憑短期勝負大改紀律）"
        if total_cnt < min_stat_sample
        else f"統計有效（已累積 {total_cnt} 筆交易，可作紀律校準依據）"
    )

    checks: list[dict] = []
    strengths: list[str] = []
    risks: list[str] = []

    # 1. 倉位紀律 & 單筆風險
    per_avg_w = round(sum(t["weight"] for t in per_trades) / len(per_trades), 1) if per_trades else None
    ai_avg_w = round(sum(t["weight"] for t in ai_trades) / len(ai_trades), 1) if ai_trades else None
    risk_rows = [t for t in enriched if t["risk_pct"] is not None]
    over_cap = [t for t in risk_rows if t["risk_pct"] > 1.05]
    near_cap = [t for t in risk_rows if 0.90 <= t["risk_pct"] <= 1.05]
    ratio_heavy = (per_avg_w is not None and ai_avg_w is not None and ai_avg_w > 0 and per_avg_w >= 1.35 * ai_avg_w)
    if over_cap:
        sizing_status = "ALERT"
    elif near_cap or ratio_heavy:
        sizing_status = "WARN"
    else:
        sizing_status = "GOOD"
    per_w_txt = f"{per_avg_w:.1f}%" if per_avg_w is not None else "-"
    ai_w_txt = f"{ai_avg_w:.1f}%" if ai_avg_w is not None else "-"
    max_risk_t = max(risk_rows, key=lambda x: x["risk_pct"]) if risk_rows else None
    max_risk_txt = f"{max_risk_t['ticker']} {max_risk_t['risk_pct']:.2f}%" if max_risk_t else "待計"
    sizing_metric = f"私人均倉 {per_w_txt} vs AI {ai_w_txt}｜最大單筆風險 {max_risk_txt}"
    if over_cap:
        names = "、".join(f"{t['ticker']}({t['risk_pct']:.2f}%)" for t in over_cap[:3])
        sizing_verdict = f"單筆風險突破 1.0% 紅線（{names}），高止蝕股必須按「以損定量」縮倉。"
        risks.append(f"私人注碼偏重：均倉 {per_w_txt}（AI {ai_w_txt}），{names} 單筆風險超 1.0% 紅線，連輸易傷元氣。")
    elif near_cap or ratio_heavy:
        note_parts = []
        if ratio_heavy:
            note_parts.append(f"私人平均注碼 ({per_w_txt}) 顯著高於 AI ({ai_w_txt})")
        if near_cap:
            names = "、".join(f"{t['ticker']}({t['risk_pct']:.2f}%)" for t in near_cap[:3])
            note_parts.append(f"{names} 單筆風險貼近 1.0% 上限")
        sizing_verdict = "；".join(note_parts) + "，遇大市急跌時宜主動調低倉位。"
        risks.append(f"私人注碼偏重（均倉 {per_w_txt} vs AI {ai_w_txt}，最大單筆風險 {max_risk_txt}），遇急跌回撤會比 AI 放大。")
    else:
        sizing_verdict = "單筆最大虧損受控於 1.0% 風險上限內，倉位分佈均衡。"
        if risk_rows:
            strengths.append(f"單筆風險控制穩健（最高 {max_risk_txt}，全數守住 1% 風險上限）。")
    checks.append({"id": "sizing_risk", "title": "倉位紀律 ＆ 單筆風險", "status": sizing_status, "metric": sizing_metric, "verdict": sizing_verdict})

    # 2. 止蝕衛生 & 執行紀律
    with_stop = [t for t in enriched if t["stop_abs_pct"] is not None]
    missing_stop = [t for t in enriched if t["stop_abs_pct"] is None]
    stop_cov = round(len(with_stop) / total_cnt * 100.0, 1)
    tight_stops = [t for t in with_stop if t["stop_abs_pct"] < 2.5]
    wide_stops = [t for t in with_stop if t["stop_abs_pct"] > 10.0]
    if missing_stop:
        stop_status = "ALERT"
    elif tight_stops or wide_stops:
        stop_status = "WARN"
    else:
        stop_status = "GOOD"
    stop_metric = f"止蝕覆蓋 {stop_cov:.0f}%（{len(with_stop)}/{total_cnt}筆）｜過緊 {len(tight_stops)}｜偏闊 {len(wide_stops)}"
    if stop_cov == 100.0:
        strengths.append("止蝕執行力滿分（100% 持倉皆設硬止蝕，徹底避開虧損拖成死貨的散戶通病）。")
    if missing_stop:
        miss_names = "、".join(t["ticker"] for t in missing_stop[:3])
        stop_verdict = f"發現漏設止蝕：{miss_names}，請立即補設富途 OCO 保護。"
        risks.append(f"止蝕未全覆蓋：{miss_names} 欠止蝕價，存在無底洞風險。")
    elif tight_stops or wide_stops:
        parts = []
        if tight_stops:
            tight_sorted = sorted(tight_stops, key=lambda t: t["stop_abs_pct"])
            t_str = "、".join(f"{t['ticker']}(-{t['stop_abs_pct']:.1f}%)" for t in tight_sorted[:6])
            if len(tight_sorted) > 6:
                t_str += f" 等共{len(tight_sorted)}筆"
            parts.append("過緊(<2.5%): " + t_str)
        if wide_stops:
            wide_sorted = sorted(wide_stops, key=lambda t: t["stop_abs_pct"], reverse=True)
            w_str = "、".join(f"{t['ticker']}(-{t['stop_abs_pct']:.1f}%)" for t in wide_sorted[:6])
            if len(wide_sorted) > 6:
                w_str += f" 等共{len(wide_sorted)}筆"
            parts.append("偏闊(>10%): " + w_str)
        stop_verdict = f"100% 有設止蝕值得嘉許，但止蝕闊度呈兩極化（{'；'.join(parts)}）。"
        risks.append(f"止蝕闊度兩極化（{'；'.join(parts)}）：過緊易被開市噪音震走，偏闊須嚴格減注。")
    else:
        stop_verdict = "全數設妥止蝕且闊度落在 2.5%–10.0% 合理區間。"
    checks.append({"id": "stop_hygiene", "title": "止蝕衛生 ＆ 執行紀律", "status": stop_status, "metric": stop_metric, "verdict": stop_verdict})

    # 3. 高追 vs 貼線低吸實效
    covered_20 = [t for t in enriched if t["dist20_pct"] is not None]
    if not covered_20:
        chase_status = "INFO"
        chase_metric = "0 筆對齊 20MA（待歷史 K 線累積）"
        chase_verdict = "買入當日距 20 日線數據尚待隨每日掃描自動累積，累積後將對比貼線 vs 高追真實勝率。"
    else:
        near_b = [t for t in covered_20 if t["dist20_pct"] <= 5.0]
        ext_b = [t for t in covered_20 if 5.0 < t["dist20_pct"] <= 10.0]
        chase_b = [t for t in covered_20 if t["dist20_pct"] > 10.0]

        def _avg_r(rows: list[dict]) -> float | None:
            vals = [x["ret_pct"] for x in rows if x["ret_pct"] is not None]
            return round(sum(vals) / len(vals), 2) if vals else None

        near_avg, ext_avg, chase_avg = _avg_r(near_b), _avg_r(ext_b), _avg_r(chase_b)
        per_cov_20 = [t for t in covered_20 if t["source"] == "PERSONAL"]
        per_chase = [t for t in per_cov_20 if t["dist20_pct"] > 10.0]
        per_chase_ratio = (len(per_chase) / len(per_cov_20)) if per_cov_20 else 0.0
        chase_metric = (
            f"貼線(<=5%): {len(near_b)}筆({f'{near_avg:+.1f}%' if near_avg is not None else '-'})"
            f"｜延伸: {len(ext_b)}筆｜高追(>10%): {len(chase_b)}筆({f'{chase_avg:+.1f}%' if chase_avg is not None else '-'})"
        )
        if (chase_avg is not None and chase_avg < 0) or (per_chase_ratio >= 0.50 and len(per_cov_20) >= 2):
            chase_status = "WARN"
            chase_verdict = f"私人高追(>20MA+10%)佔比達 {per_chase_ratio*100:.0f}%，歷史回測顯示極易遇回吐洗盤，宜嚴控追高倉位。"
            risks.append(f"追強傾向偏高（私人已對齊交易中 {per_chase_ratio*100:.0f}% 高於 20MA 逾 +10%），回調時易捱雙倍波幅。")
        else:
            chase_status = "GOOD"
            chase_verdict = "買入位階大多貼近 20 日線或回踩承接區，未見過度追高失控。"
            if near_avg is not None and near_avg > 0 and near_b:
                strengths.append(f"貼 20 日線低吸勝效佳（{len(near_b)} 筆貼線股平均回報 {near_avg:+.1f}%）。")
    checks.append({"id": "entry_chase_vs_pullback", "title": "高追 vs 貼線低吸實效", "status": chase_status, "metric": chase_metric, "verdict": chase_verdict})

    # 4. 大市紅燈逆勢出手體檢
    per_red = [t for t in per_trades if t["is_red_regime"]]
    if not per_red:
        has_red_ref = bool(red_regime_dates and (any(red_regime_dates.values()) if isinstance(red_regime_dates, dict) else len(red_regime_dates) > 0))
        reg_status = "GOOD" if has_red_ref else "INFO"
        reg_metric = "紅燈期私人逆勢開倉：0 筆"
        reg_verdict = "未見於大市破 50 日線深度偏弱期大舉逆勢開私人重倉，大市防守紀律良好。" if has_red_ref else "暫無標註紅燈日開倉紀錄，後續將隨每日大市狀態自動核對。"
    else:
        red_avg_w = round(sum(t["weight"] for t in per_red) / len(per_red), 1)
        red_rets = [t["ret_pct"] for t in per_red if t["ret_pct"] is not None]
        red_avg_r = round(sum(red_rets) / len(red_rets), 2) if red_rets else None
        red_wr = round(sum(1 for r in red_rets if r > 0) / len(red_rets) * 100.0, 0) if red_rets else None
        reg_metric = f"紅燈私人出手 {len(per_red)} 筆｜均倉 {red_avg_w:.1f}%｜勝率 {f'{red_wr:.0f}%' if red_wr is not None else '-'}｜均 {f'{red_avg_r:+.1f}%' if red_avg_r is not None else '-'}"
        if red_avg_w >= 7.0 or (red_avg_r is not None and red_avg_r < 0):
            reg_status = "WARN"
            reg_verdict = (
                f"於大市紅燈期間仍以平均 {red_avg_w:.1f}% 倉位逆勢出手（高於 AI 紅燈 <=5% 半倉防守線）；"
                + ("實戰已錄負回報，應優先留現金。" if (red_avg_r is not None and red_avg_r < 0) else "雖暫錄正回報，但樣本尚少切忌誤當常態（慎防熊市反彈倖存者偏差）。")
            )
            risks.append(f"大市紅燈期私人仍用均倉 {red_avg_w:.1f}% 逆勢出手（{len(per_red)} 筆），慎防短線好彩掩蓋系統性風險。")
        else:
            reg_status = "GOOD"
            reg_verdict = "紅燈期有節制地控制私人注碼，未見盲目重倉接飛刀。"
    checks.append({"id": "regime_discipline", "title": "大市紅燈逆勢出手體檢", "status": reg_status, "metric": reg_metric, "verdict": reg_verdict})

    # 5. 盈虧比・持倉節奏 & 逆 Grok 否決對賭
    closed_wins = [t for t in closed_all if t["ret_pct"] > 0]
    closed_losses = [t for t in closed_all if t["ret_pct"] <= 0]
    avg_win = round(sum(t["ret_pct"] for t in closed_wins) / len(closed_wins), 2) if closed_wins else None
    avg_loss = round(sum(t["ret_pct"] for t in closed_losses) / len(closed_losses), 2) if closed_losses else None
    payoff_ratio = round(avg_win / abs(avg_loss), 2) if (avg_win is not None and avg_loss is not None and avg_loss < 0) else None
    win_days = [t["hold_days"] for t in closed_wins if t.get("hold_days") is not None]
    loss_days = [t["hold_days"] for t in closed_losses if t.get("hold_days") is not None]
    avg_win_d = round(sum(win_days) / len(win_days), 1) if win_days else None
    avg_loss_d = round(sum(loss_days) / len(loss_days), 1) if loss_days else None

    veto_overrules = [t for t in per_trades if t["is_overruled_veto"]]
    veto_rets = [t["ret_pct"] for t in veto_overrules if t["ret_pct"] is not None]
    veto_wins = sum(1 for r in veto_rets if r > 0)
    veto_avg = round(sum(veto_rets) / len(veto_rets), 2) if veto_rets else None

    payoff_parts = [f"盈虧比 {f'{payoff_ratio:.2f}x' if payoff_ratio is not None else '待累積'}（均賺 {f'{avg_win:+.1f}%' if avg_win is not None else '-'} / 均蝕 {f'{avg_loss:.1f}%' if avg_loss is not None else '-'}）"]
    if avg_win_d is not None or avg_loss_d is not None:
        payoff_parts.append(f"持倉日 贏{f'{avg_win_d:.1f}' if avg_win_d is not None else '-'}d vs 蝕{f'{avg_loss_d:.1f}' if avg_loss_d is not None else '-'}d")
    if veto_overrules:
        payoff_parts.append(f"逆Grok否決 {len(veto_overrules)}筆（{veto_wins}勝｜均{f'{veto_avg:+.1f}%' if veto_avg is not None else '-'}）")
    payoff_metric = "｜".join(payoff_parts)

    per_active_rets = [t["ret_pct"] for t in per_trades if t["ret_pct"] is not None]
    per_active_wr = round(sum(1 for r in per_active_rets if r > 0) / len(per_active_rets) * 100.0, 0) if per_active_rets else None
    if len(strengths) < 3 and per_active_wr is not None and per_active_wr >= 55.0 and len(per_active_rets) >= 2:
        strengths.append(f"私人自主選股嗅覺敏銳（{len(per_active_rets)} 筆有價交易正報酬率達 {per_active_wr:.0f}%，善捕焦點強勢股）。")

    if (payoff_ratio is not None and payoff_ratio < 1.0) or (
        avg_win_d is not None and avg_loss_d is not None and avg_win_d < avg_loss_d and len(closed_wins) >= 2 and len(closed_losses) >= 2
    ):
        payoff_status = "WARN"
        payoff_verdict = "已平倉呈現賺少蝕多或太早止賺、蝕單揸得久現象，須讓強勢贏家飛盡並用移動止賺鎖利。"
        risks.append(f"盈虧節奏偏弱（盈虧比 {payoff_ratio or 0:.2f}x），切忌見微利急走、蝕單死守。")
    elif closed_all or veto_overrules:
        payoff_status = "GOOD"
        if payoff_ratio is not None and payoff_ratio >= 1.5 and len(strengths) < 3:
            strengths.append(f"已平倉盈虧比達 {payoff_ratio:.2f}x（賺幅明顯大過蝕幅，截斷虧損讓利潤奔跑）。")
        payoff_verdict = (
            f"目前已平倉賺幅表現健康" + (f"（盈虧比 {payoff_ratio:.2f}x）" if payoff_ratio is not None else "")
            + (f"；逆 Grok 否決自行買入 {len(veto_overrules)} 筆目前平均 {veto_avg:+.1f}%，持續追蹤誰眼光更準。" if veto_overrules and veto_avg is not None else "。")
        )
    else:
        payoff_status = "INFO"
        payoff_verdict = "待更多已平倉樣本累積後計算真實盈虧比與贏單/蝕單持有節奏。"
    checks.append({"id": "payoff_and_veto_pk", "title": "盈虧比・持倉節奏 ＆ 逆否決對賭", "status": payoff_status, "metric": payoff_metric, "verdict": payoff_verdict})

    # 6. 同行業隱形重疊預警（合併 AI + 私人持有中非 ETF 倉位）
    open_non_etf = [t for t in enriched if t["status"] == "OPEN" and t["sector"] != "ETF/指數"]
    sec_buckets: dict[str, dict] = {}
    for t in open_non_etf:
        sb = sec_buckets.setdefault(t["sector"], {"weight": 0.0, "members": []})
        sb["weight"] += t["weight"]
        sb["members"].append(f"{t['ticker']}({t['source']} {t['weight']:.1f}%)")
    sorted_secs = sorted(sec_buckets.items(), key=lambda kv: kv[1]["weight"], reverse=True)
    if not sorted_secs:
        sec_status = "GOOD"
        sec_metric = "無活躍個股持倉重疊"
        sec_verdict = "目前無單一行業過度集中。"
    else:
        top_sec, top_info = sorted_secs[0]
        top_w = round(top_info["weight"], 1)
        sec_metric = f"最高集中板塊：{top_sec} {top_w:.1f}%（{' + '.join(top_info['members'][:4])}）"
        if top_w > 22.0:
            sec_status = "ALERT"
            sec_verdict = f"合併 AI 與私人倉後，{top_sec} 總曝險高達 {top_w:.1f}%（超過 22% 上限），極易因單一行業利空雙重受創。"
            risks.append(f"同板塊隱形重疊過高：{top_sec} 合計佔總倉 {top_w:.1f}%（{' + '.join(top_info['members'][:3])}），忌兩邊重覆買同一主題。")
        elif top_w > 15.0:
            sec_status = "WARN"
            sec_verdict = f"合併 AI 與私人倉後，{top_sec} 達 {top_w:.1f}%（已逾 15% 提醒線），留意同主題關聯風險。"
            risks.append(f"同板塊隱形重疊：{top_sec} 合計 {top_w:.1f}%（{' + '.join(top_info['members'][:3])}），受同一宏觀／油價或政策衝擊。")
        else:
            sec_status = "GOOD"
            sec_verdict = "持倉分散於不同板塊，單一行業總佔比均 <= 15%。"
    checks.append({"id": "sector_concentration", "title": "同行業隱形重疊預警", "status": sec_status, "metric": sec_metric, "verdict": sec_verdict})

    top_risk_short = risks[0].split("：", 1)[0] if risks else "紀律暫無明顯紅旗"
    summary_line = (
        f"樣本 {total_cnt} 筆（私人 {len(per_trades)} ／ AI {len(ai_trades)}，{maturity_short}）"
        f"｜止蝕覆蓋 {stop_cov:.0f}%｜私人均倉 {per_w_txt} vs AI {ai_w_txt}｜重點：{top_risk_short}"
    )

    return {
        "sample_size": {"total": total_cnt, "personal": len(per_trades), "ai": len(ai_trades), "closed": len(closed_all)},
        "sample_maturity": sample_maturity,
        "checks": checks,
        "strengths": strengths[:3],
        "risks": risks[:3],
        "summary_line": summary_line,
    }


def format_sector_overlap_digest_line(
    ledger_path: str | None = None,
    sector_map: dict[str, str] | None = None,
    alert_pct: float = 22.0,
    warn_pct: float = 15.0,
) -> str:
    """
    彙整持有中（AI + 私人）非 ETF 持倉之同行業權重佔比（純百分比，零股數與銀碼），
    供 ai_digest.txt 與 Grok Bot 作為「軟提醒」（嚴禁硬禁買，尊重 2 年回測結論）。
    """
    trades = load_trades(ledger_path) if ledger_path is not None else load_trades()
    sec_buckets: dict[str, dict] = {}
    for tr in trades:
        if tr.get("exit_date") or tr.get("exit_price"):
            continue
        tk = str(tr.get("ticker") or "").strip().upper()
        if not tk:
            continue
        sec = _infer_trade_sector(tk, str(tr.get("name") or ""), sector_map=sector_map)
        if sec in ("ETF/指數", "其他個股"):
            continue
        try:
            w = float(tr.get("weight_pct") or 0.0)
        except Exception:
            w = 0.0
        if w <= 0:
            continue
        src = str(tr.get("source") or "AI").strip().upper()
        sb = sec_buckets.setdefault(sec, {"weight": 0.0, "members": []})
        sb["weight"] += w
        sb["members"].append(f"{tk}({src} {w:.1f}%)")

    if not sec_buckets:
        return ""
    sorted_secs = sorted(sec_buckets.items(), key=lambda kv: kv[1]["weight"], reverse=True)
    top_sec, top_info = sorted_secs[0]
    top_w = round(top_info["weight"], 1)
    members_str = " + ".join(top_info["members"][:5])
    if top_w > alert_pct:
        return (
            f"合併倉位板塊重疊提醒: ⚠️ {top_sec} 合計 {top_w:.1f}%（{members_str}｜已超 {alert_pct:.0f}% 軟提醒線；"
            f"優先分散至非重疊板塊或同板塊新單改半注 0.5% 風險，嚴禁單因重疊一票否決強勢動能股）"
        )
    if top_w > warn_pct:
        return (
            f"合併倉位板塊重疊提醒: 🟡 {top_sec} 合計 {top_w:.1f}%（{members_str}｜已逾 {warn_pct:.0f}% 關注線，留意同主題關聯波動）"
        )
    return ""


def evaluate_showcase(
    trades: list[dict],
    price_map: dict[str, float],
    habit_context: dict | None = None,
) -> dict:
    """
    分離評估「🤖 AI 建議買入」與「👤 私人自主決定」兩本實戰帳：
    預設頂層指標僅計入 source == 'AI' 交易（保持 AI 實戰成績純淨），並附帶 personal、PK 比較與 0-Token 行為習慣體檢數據。
    """
    ai_trades = [t for t in trades if normalize_trade_source(t.get("source", ""), t.get("strategy", ""), t.get("notes", "")) == "AI"]
    personal_trades = [t for t in trades if normalize_trade_source(t.get("source", ""), t.get("strategy", ""), t.get("notes", "")) == "PERSONAL"]

    ai_sum = _evaluate_trade_bucket(ai_trades, price_map)
    per_sum = _evaluate_trade_bucket(personal_trades, price_map)
    ctx = habit_context or {}
    habit_audit = analyze_personal_trading_habits(
        trades,
        price_map,
        entry_sma20_map=ctx.get("entry_sma20_map"),
        red_regime_dates=ctx.get("red_regime_dates"),
        sector_map=ctx.get("sector_map"),
        grok_decisions=ctx.get("grok_decisions"),
    )

    return {
        **ai_sum,
        "ai": ai_sum,
        "personal": per_sum,
        "habit_audit": habit_audit,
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
            f"<td><b>{html.escape(c['ticker'])}</b> <span style='color:#8b949e;'>{html.escape(c['name'])}</span></td>"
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
                    <thead><tr><th>標的</th><th>策略</th><th>持有期</th><th>買入 → 賣出價</th><th>單筆報酬%</th><th>倉位%</th></tr></thead>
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


def _render_habit_audit_html(habit_audit: dict | None) -> str:
    """渲染 🧠 個人買賣習慣與利弊體檢（純百分比・0 Token）分頁"""
    ha = habit_audit or {}
    checks = ha.get("checks") or []
    if not checks:
        msg = html.escape(str(ha.get("summary_line") or "尚無足夠交易紀錄，待開倉同步後自動啟動體檢。"))
        return f"<div class='verdict-banner verdict-neutral' style='margin-top:4px;'>{msg}</div>"

    icon_map = {"GOOD": "✅", "WARN": "⚠️", "ALERT": "🚨", "INFO": "ℹ️"}
    color_map = {"GOOD": "#3fb950", "WARN": "#d29922", "ALERT": "#f85149", "INFO": "#58a6ff"}
    maturity = html.escape(str(ha.get("sample_maturity") or ""))
    summary_line = html.escape(str(ha.get("summary_line") or ""))

    strengths = ha.get("strengths") or []
    risks = ha.get("risks") or []
    str_li = "".join(f"<li style='margin-bottom:4px; color:#c9d1d9;'>✅ {html.escape(str(s))}</li>" for s in strengths) or "<li style='color:#8b949e;'>暫待更多成交累積正面統計。</li>"
    rsk_li = "".join(f"<li style='margin-bottom:4px; color:#c9d1d9;'>⚠️ {html.escape(str(r))}</li>" for r in risks) or "<li style='color:#3fb950;'>✅ 目前暫無明顯行為隱患。</li>"

    rows_html = ""
    for c in checks:
        st = str(c.get("status") or "INFO")
        ic = icon_map.get(st, "ℹ️")
        clr = color_map.get(st, "#8b949e")
        rows_html += (
            f"<tr>"
            f"<td><b>{html.escape(str(c.get('title') or ''))}</b></td>"
            f"<td><span style='color:{clr}; font-weight:700;'>{ic} {html.escape(st)}</span></td>"
            f"<td style='font-size:0.82rem; color:#e6edf3;'>{html.escape(str(c.get('metric') or ''))}</td>"
            f"<td style='font-size:0.82rem; color:#8b949e;'>{html.escape(str(c.get('verdict') or ''))}</td>"
            f"</tr>"
        )

    return f"""
        <div class="verdict-banner verdict-neutral" style="margin-top:4px; margin-bottom:10px;">
            <div><b>🧠 體檢總評（0 Token 量化覆盤）：</b>{summary_line}</div>
            <div style="font-size:0.78rem; color:#8b949e; margin-top:4px;">📌 樣本成熟度：{maturity}</div>
        </div>
        <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(260px, 1fr)); gap:10px; margin-bottom:12px;">
            <div style="padding:10px 12px; background:#0d1117; border:1px solid #23863655; border-radius:8px;">
                <div style="font-size:0.82rem; color:#3fb950; font-weight:700; margin-bottom:6px;">💪 做得啱嘅實盤好習慣（要保持）</div>
                <ul style="margin:0 0 0 16px; padding:0; font-size:0.81rem;">{str_li}</ul>
            </div>
            <div style="padding:10px 12px; background:#0d1117; border:1px solid #d2992255; border-radius:8px;">
                <div style="font-size:0.82rem; color:#d29922; font-weight:700; margin-bottom:6px;">🩺 要留神嘅潛在風險（防失守）</div>
                <ul style="margin:0 0 0 16px; padding:0; font-size:0.81rem;">{rsk_li}</ul>
            </div>
        </div>
        <div class="table-wrap" style="margin-bottom:8px;">
            <table>
                <thead><tr><th>體檢維度</th><th>燈號</th><th>實盤數據（純 % / 日數）</th><th>教練診斷與調整建議</th></tr></thead>
                <tbody>{rows_html}</tbody>
            </table>
        </div>
    """


def render_showcase_html(summary: dict, now_str: str) -> str:
    """生成嵌入 index.html 的實戰成績展示區（方案 A：預設只顯示 🤖 AI 建議，支援切換 👤 私人決定、⚖️ PK 對比與 🧠 個人習慣體檢）"""
    ai_b = summary.get("ai") or summary
    per_b = summary.get("personal") or _evaluate_trade_bucket([], {})
    habit_audit = summary.get("habit_audit")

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
    habits_html = _render_habit_audit_html(habit_audit)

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
            <button type="button" class="filter-btn" id="sc-btn-HABITS" onclick="switchShowcaseView('HABITS')">🧠 個人習慣與利弊體檢</button>
        </div>
        <div id="sc-pane-AI">{ai_html}</div>
        <div id="sc-pane-PERSONAL" style="display:none;">{per_html}</div>
        <div id="sc-pane-COMPARE" style="display:none;">{pk_html}</div>
        <div id="sc-pane-HABITS" style="display:none;">{habits_html}</div>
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
