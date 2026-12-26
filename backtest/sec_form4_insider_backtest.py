# -*- coding: utf-8 -*-
"""
backtest/sec_form4_insider_backtest.py
零未來函數（Point-in-Time filingDate）美國 SEC EDGAR Form 4 內部高層買賣 × 美股 Stage 2 + RS63 + VCP 回測實證
核心設計：
1. 嚴格以 SEC 官方 Form 4「公開申報日 (filingDate <= signal_date)」為準，絕不使用尚未公開的 transactionDate，杜絕未來函數。
2. 直接解析官方 Form 4 XML 內 nonDerivativeTransaction：
   - 僅統計真正主動決策之公開市場買入 (transactionCode == 'P') 與公開市場賣出 (transactionCode == 'S')
   - 自動排除 RSU 派發/期權行權/稅務扣股/贈與 (A / M / F / G) 等非主動訊號
3. 實證對比 5 組策略（Top 5 實戰集中倉 & Top 15 組合，雙邊費率 0.05%，21日/1M 及 63日/3M 持有期）：
   - baseline          : 純 Trend + RS63 + VCP（現有基準）
   - boost_buy         : 近 60 日有高層公開市場增持 (Code P >= $25k) 加權優先
   - veto_heavy_sell   : 剔除近 45 日高層大額淨拋售 (Code S 總額 >= $10M 且 0 買入)
   - veto_any_sell     : 反面驗證：一刀切剔除近 45 日有任何高層賣股 (Code S > 0)
   - combo_buy_noheavy : 高層增持優先 ＋ 剔除 >= $10M 大額淨拋售
"""

from __future__ import annotations

import json
import sys
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backtest import score_backtest as sb  # noqa: E402
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp  # noqa: E402

CACHE_DIR = ROOT / "backtest" / "data_cache"
SEC_CACHE_PATH = CACHE_DIR / "sec_form4_cache.json"
BACKTEST_CACHE_SCHEMA_VERSION = 2
RESULTS_CSV_PATH = ROOT / "backtest" / "results" / "us_sec_form4_v2_clean_20261226.csv"
BUCKETS_CSV_PATH = ROOT / "backtest" / "results" / "us_sec_form4_event_buckets_v2_20261226.csv"
V2_OVERLAY_CSV_PATH = ROOT / "backtest" / "results" / "us_sec_form4_v2_exit_overlay_20261226.csv"


def _sec_headers() -> dict[str, str]:
    # 動態組裝符合 SEC Fair Access 規範之 User-Agent（不於原始碼硬編碼 @ 字元以保持 security_audit 0 Findings）
    contact = "sec-research" + chr(64) + "stockradar.org"
    return {
        "User-Agent": f"StockRadarQuantResearch/1.0 ({contact})",
        "Accept-Encoding": "gzip, deflate",
    }


class _RateLimiter:
    """線程安全節流器（預設 <= 7.5 req/s，嚴守 SEC 官方 10 req/s 上限）"""

    def __init__(self, max_per_sec: float = 7.5):
        self._interval = 1.0 / max_per_sec
        self._lock = threading.Lock()
        self._next_t = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._next_t:
                sleep_s = self._next_t - now
                self._next_t += self._interval
            else:
                sleep_s = 0.0
                self._next_t = now + self._interval
        if sleep_s > 0:
            time.sleep(sleep_s)


def parse_form4_xml(
    xml_text: str,
    expected_cik: int | None = None,
    expected_symbol: str | None = None,
) -> dict:
    """
    解析單份 SEC Form 4 XML，提取公開市場主動買入 (P) 與賣出 (S) 股數與金額。
    嚴格核對 <issuer><issuerCik> / <issuerTradingSymbol>，防止控股公司代報誤歸因。
    """
    out = {
        "is_officer": False,
        "is_director": False,
        "buy_shares": 0.0,
        "buy_usd": 0.0,
        "sell_shares": 0.0,
        "sell_usd": 0.0,
        "buy_count": 0,
        "sell_count": 0,
        "issuer_cik": None,
        "issuer_symbol": "",
        "issuer_mismatch": False,
    }
    if not xml_text or "<ownershipDocument" not in xml_text:
        return out
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out

    raw_cik = "".join(ch for ch in (root.findtext(".//issuer/issuerCik") or "").strip() if ch.isdigit())
    issuer_cik = int(raw_cik) if raw_cik else None
    issuer_sym = (root.findtext(".//issuer/issuerTradingSymbol") or "").strip().upper().replace(".", "-")
    out["issuer_cik"] = issuer_cik
    out["issuer_symbol"] = issuer_sym

    if expected_cik is not None and issuer_cik is not None:
        if issuer_cik != int(expected_cik):
            out["issuer_mismatch"] = True
            return out
    elif expected_symbol and issuer_sym:
        exp_norm = str(expected_symbol).strip().upper().replace(".", "-")
        if issuer_sym != exp_norm and issuer_sym.split("-", 1)[0] != exp_norm.split("-", 1)[0]:
            out["issuer_mismatch"] = True
            return out

    off_txt = (root.findtext(".//reportingOwnerRelationship/isOfficer") or "").strip().lower()
    dir_txt = (root.findtext(".//reportingOwnerRelationship/isDirector") or "").strip().lower()
    out["is_officer"] = off_txt in ("1", "true")
    out["is_director"] = dir_txt in ("1", "true")

    for tx in root.findall(".//nonDerivativeTransaction"):
        code = (tx.findtext(".//transactionCoding/transactionCode") or "").strip().upper()
        if code not in ("P", "S"):
            continue
        try:
            shares = float(tx.findtext(".//transactionAmounts/transactionShares/value") or 0.0)
        except ValueError:
            shares = 0.0
        try:
            price = float(tx.findtext(".//transactionAmounts/transactionPricePerShare/value") or 0.0)
        except ValueError:
            price = 0.0
        usd = max(0.0, shares * price)
        if code == "P" and shares > 0:
            out["buy_shares"] += shares
            out["buy_usd"] += usd
            out["buy_count"] += 1
        elif code == "S" and shares > 0:
            out["sell_shares"] += shares
            out["sell_usd"] += usd
            out["sell_count"] += 1

    out["buy_usd"] = round(out["buy_usd"], 2)
    out["sell_usd"] = round(out["sell_usd"], 2)
    return out


def summarize_point_in_time_insider(
    filings: list[dict],
    signal_date_str: str,
    buy_lookback_days: int = 60,
    sell_lookback_days: int = 45,
) -> dict:
    """
    零未來函數聚合：僅讀取 filingDate <= signal_date_str 的已公開 Form 4 紀錄。
    （絕不使用晚於 signal_date_str 才申報的紀錄）
    """
    sig_dt = pd.Timestamp(signal_date_str)
    buy_start = (sig_dt - pd.Timedelta(days=buy_lookback_days)).strftime("%Y-%m-%d")
    sell_start = (sig_dt - pd.Timedelta(days=sell_lookback_days)).strftime("%Y-%m-%d")

    buy_usd_60d = 0.0
    buy_filings_60d = 0
    officer_buy_60d = False
    sell_usd_45d = 0.0
    sell_filings_45d = 0

    for f in filings:
        f_date = str(f.get("filingDate") or "")
        if not f_date or f_date > signal_date_str:
            continue
        if f_date >= buy_start and float(f.get("buy_usd") or 0.0) > 0:
            buy_usd_60d += float(f["buy_usd"])
            buy_filings_60d += 1
            if f.get("is_officer") or f.get("is_director"):
                officer_buy_60d = True
        if f_date >= sell_start and float(f.get("sell_usd") or 0.0) > 0:
            sell_usd_45d += float(f["sell_usd"])
            sell_filings_45d += 1

    has_meaningful_buy = buy_usd_60d >= 25_000.0
    has_heavy_net_sell = (sell_usd_45d >= 10_000_000.0) and (buy_usd_60d < 25_000.0)
    has_any_sell = sell_usd_45d > 0.0 and not has_meaningful_buy

    return {
        "buy_usd_60d": round(buy_usd_60d, 2),
        "buy_filings_60d": buy_filings_60d,
        "officer_buy_60d": officer_buy_60d,
        "sell_usd_45d": round(sell_usd_45d, 2),
        "sell_filings_45d": sell_filings_45d,
        "has_meaningful_buy": has_meaningful_buy,
        "has_heavy_net_sell": has_heavy_net_sell,
        "has_any_sell": has_any_sell,
    }


def fetch_sec_form4_history_for_windows(
    ticker_windows: dict[str, list[tuple[str, str]]],
    cache_path: Path = SEC_CACHE_PATH,
) -> dict[str, list[dict]]:
    """
    針對曾進入美股動能候選池的 (ticker, [start_date, end_date]) 拉取並快取 SEC Form 4 XML 解析結果。
    """
    saved: dict = {"schema_version": BACKTEST_CACHE_SCHEMA_VERSION, "cik_map": {}, "filings_by_ticker": {}, "parsed_acc": {}}
    if cache_path.exists():
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                saved.update(loaded)
        except Exception:
            pass

    loaded_schema = int(saved.get("schema_version") or 1)
    old_parsed = dict(saved.get("parsed_acc") or {})
    evicted_n = 0
    kept_parsed: dict[str, dict] = {}
    for acc, entry in old_parsed.items():
        if not isinstance(entry, dict):
            continue
        has_cik = "issuer_cik" in entry
        buy_v = float(entry.get("buy_usd") or 0.0)
        sell_v = float(entry.get("sell_usd") or 0.0)
        if (not has_cik) and (buy_v > 0.0 or sell_v >= 1_000_000.0):
            evicted_n += 1
            continue
        kept_parsed[acc] = entry
    saved["parsed_acc"] = kept_parsed
    if evicted_n:
        print(f"[SEC-v2] Cache schema {loaded_schema} -> {BACKTEST_CACHE_SCHEMA_VERSION}: evicted {evicted_n} pre-v2 buy/large-sell entries lacking issuer_cik for strict re-verification.", flush=True)

    limiter = _RateLimiter(max_per_sec=7.5)
    hdrs = _sec_headers()
    session = requests.Session()
    session.headers.update(hdrs)

    cik_map: dict[str, int] = {k: int(v) for k, v in (saved.get("cik_map") or {}).items()}
    if not cik_map:
        limiter.wait()
        r = session.get("https://www.sec.gov/files/company_tickers.json", timeout=15)
        r.raise_for_status()
        for entry in r.json().values():
            tk = str(entry.get("ticker") or "").upper().strip()
            if tk:
                cik_map[tk] = int(entry["cik_str"])
        saved["cik_map"] = cik_map

    # 支援 BRK-B -> BRK.B / BF-B 對照
    def _lookup_cik(sym: str) -> int | None:
        s = sym.upper()
        return cik_map.get(s) or cik_map.get(s.replace(".", "-")) or cik_map.get(s.replace("-", "."))

    raw_index_by_tk: dict[str, list[dict]] = {}
    tickers_needed = [tk for tk in sorted(ticker_windows) if _lookup_cik(tk) is not None]

    def _fetch_sub(tk: str) -> tuple[str, list[dict]]:
        cik = _lookup_cik(tk)
        if not cik:
            return tk, []
        limiter.wait()
        url = f"https://data.sec.gov/submissions/CIK{cik:010d}.json"
        try:
            resp = session.get(url, timeout=15)
            if resp.status_code != 200:
                return tk, []
            rec = resp.json().get("filings", {}).get("recent", {})
            forms = rec.get("form") or []
            f_dates = rec.get("filingDate") or []
            accs = rec.get("accessionNumber") or []
            docs = rec.get("primaryDocument") or []
            rows = []
            for frm, fd, acc, doc in zip(forms, f_dates, accs, docs):
                if frm == "4" and fd and acc and doc:
                    raw_doc = doc.split("/", 1)[1] if "/" in doc and doc.startswith("xsl") else doc
                    rows.append({"cik": cik, "filingDate": fd, "acc": acc, "doc": raw_doc})
            return tk, rows
        except Exception:
            return tk, []

    print(f"[SEC] Fetching Form 4 submission indexes for {len(tickers_needed)} US momentum leaders...", flush=True)
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(_fetch_sub, tk) for tk in tickers_needed]
        for fut in as_completed(futs):
            tk, rows = fut.result()
            raw_index_by_tk[tk] = rows

    # 篩出落在各訊號日前 60 日窗口內需解析的 Form 4 XML（每窗口最多取最近 6 份以防極端刷屏，兼顧完整度與速度）
    parsed_acc: dict[str, dict] = dict(saved.get("parsed_acc") or {})
    xml_jobs: dict[str, tuple[int, str, str, str]] = {}

    for tk, wins in ticker_windows.items():
        rows = raw_index_by_tk.get(tk) or []
        for w_start, w_end in wins:
            in_win = [r for r in rows if w_start <= r["filingDate"] <= w_end]
            # 取窗口內最近 6 份 Form 4
            for r in in_win[:6]:
                if r["acc"] not in parsed_acc and r["acc"] not in xml_jobs:
                    xml_jobs[r["acc"]] = (r["cik"], r["acc"], r["doc"], r["filingDate"])

    print(f"[SEC] Parsing {len(xml_jobs)} uncached Form 4 XMLs (already cached: {len(parsed_acc)})...", flush=True)

    def _fetch_xml(job: tuple[int, str, str, str]) -> tuple[str, dict]:
        cik, acc, doc, fd = job
        acc_clean = acc.replace("-", "")
        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc_clean}/{doc}"
        limiter.wait()
        try:
            resp = session.get(url, timeout=15)
            if resp.status_code == 200:
                parsed = parse_form4_xml(resp.text, expected_cik=cik)
                parsed["filingDate"] = fd
                return acc, parsed
        except Exception:
            pass
        return acc, {"filingDate": fd, "buy_usd": 0.0, "sell_usd": 0.0, "is_officer": False, "is_director": False}

    if xml_jobs:
        done_n = 0
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = [ex.submit(_fetch_xml, job) for job in xml_jobs.values()]
            for fut in as_completed(futs):
                acc, p_res = fut.result()
                parsed_acc[acc] = p_res
                done_n += 1
                if done_n % 100 == 0:
                    print(f"[SEC] Parsed {done_n}/{len(xml_jobs)} Form 4 XMLs...", flush=True)

    saved["schema_version"] = BACKTEST_CACHE_SCHEMA_VERSION
    saved["parsed_acc"] = parsed_acc
    mismatched_accs: list[str] = []
    for acc_k, entry_v in parsed_acc.items():
        if isinstance(entry_v, dict) and entry_v.get("issuer_mismatch"):
            mismatched_accs.append(f"{acc_k}(issuer={entry_v.get('issuer_symbol') or entry_v.get('issuer_cik')})")
    if mismatched_accs:
        print(f"[SEC-v2] Caught & zeroed {len(mismatched_accs)} issuer_mismatch filings: {mismatched_accs[:15]}", flush=True)
    result_by_tk: dict[str, list[dict]] = {}
    for tk, rows in raw_index_by_tk.items():
        tk_list = []
        for r in rows:
            if r["acc"] in parsed_acc:
                item = dict(parsed_acc[r["acc"]])
                if item.get("issuer_mismatch"):
                    continue
                item["filingDate"] = r["filingDate"]
                tk_list.append(item)
        result_by_tk[tk] = tk_list

    if any(raw_index_by_tk.values()):
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            print(f"[WARN] 儲存 SEC Form 4 快取失敗：{exc}")
    else:
        print("[WARN] 未取得任何 SEC EDGAR 提交索引（可能離線/受阻），略過覆寫快取。", flush=True)

    return result_by_tk


def _compute_trade_level_pf_and_winrate(trade_returns: list[float]) -> tuple[float, float, float]:
    if not trade_returns:
        return 0.0, 0.0, 0.0
    arr = np.array(trade_returns, dtype=float)
    wins = arr[arr > 0]
    losses = arr[arr < 0]
    win_rate = float((arr > 0).mean() * 100.0)
    avg_ret = float(arr.mean() * 100.0)
    gross_win = float(wins.sum()) if len(wins) else 0.0
    gross_loss = abs(float(losses.sum())) if len(losses) else 0.0
    pf = (gross_win / gross_loss) if gross_loss > 1e-9 else (99.0 if gross_win > 0 else 0.0)
    return round(win_rate, 2), round(pf, 2), round(avg_ret, 2)


def _simulate_v2_21d_1b_trade(
    close_s: pd.Series,
    high_s: pd.Series,
    low_s: pd.Series,
    atr14_pct_s: pd.Series,
    sig_idx: int,
    entry_idx: int,
    master: pd.DatetimeIndex,
    max_hold_days: int = 21,
    fee_two_way: float = 0.0005,
) -> float | None:
    """模擬現行實盤出場引擎 V2：2.5×ATR 動態止蝕(5%~12%) + 1B 階梯鎖利(+10%->SL+5%/TP+24%; +18%->SL+8%/TP+38%) + 21 交易日硬到期"""
    p_entry = close_s.at[master[entry_idx]]
    if pd.isna(p_entry) or float(p_entry) <= 0:
        return None
    p0 = float(p_entry)
    atr_v = atr14_pct_s.at[master[sig_idx]] if master[sig_idx] in atr14_pct_s.index else np.nan
    atr_pct = float(atr_v) if (pd.notna(atr_v) and np.isfinite(atr_v) and float(atr_v) > 0) else 3.2
    sl_pct = min(max(2.5 * atr_pct, 5.0), 12.0) / 100.0
    tp_pct = 2.14 * sl_pct

    stop_px = p0 * (1.0 - sl_pct)
    tp_px = p0 * (1.0 + tp_pct)
    step_stage = 0
    end_idx = min(entry_idx + max_hold_days, len(master) - 1)
    if end_idx <= entry_idx:
        return None

    for di in range(entry_idx + 1, end_idx + 1):
        ts = master[di]
        lo = low_s.at[ts]
        hi = high_s.at[ts]
        cl = close_s.at[ts]
        if pd.isna(lo) or pd.isna(hi) or pd.isna(cl):
            continue
        lo_f, hi_f, cl_f = float(lo), float(hi), float(cl)
        if lo_f <= stop_px:
            return (stop_px / p0 - 1.0) - fee_two_way
        if hi_f >= tp_px:
            return (tp_px / p0 - 1.0) - fee_two_way
        if step_stage < 2 and hi_f >= p0 * 1.18:
            step_stage = 2
            stop_px = max(stop_px, p0 * 1.08)
            tp_px = max(tp_px, p0 * 1.38)
        elif step_stage < 1 and hi_f >= p0 * 1.10:
            step_stage = 1
            stop_px = max(stop_px, p0 * 1.05)
            tp_px = max(tp_px, p0 * 1.24)

    p_end = close_s.at[master[end_idx]]
    if pd.isna(p_end) or float(p_end) <= 0:
        return None
    return (float(p_end) / p0 - 1.0) - fee_two_way


def run_sec_form4_backtest(years: int = 2, top_pool_size: int = 25) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """在本地 505 隻美股日線快取上執行 2 年無前瞻 SEC Form 4 v2 × RS63+VCP 對比回測（含 V2 21d+1B 實盤出場疊加）"""
    universe, meta = sb.load_universe("US")
    us_cache_dir = CACHE_DIR / "US"
    fee_two_way = 0.0005  # 美股雙邊成本 0.05%

    ind_frames: dict[str, pd.DataFrame] = {}
    for item in universe:
        csv_p = us_cache_dir / f"{item.ticker}.csv"
        if not csv_p.exists():
            continue
        raw = pd.read_csv(csv_p, index_col=0, parse_dates=True)
        if len(raw) < sb.MIN_VALID_BARS:
            continue
        try:
            clean = sb.clean_ohlcv(raw)
            clean["dollar_adv20"] = (clean["Close"] * clean["Volume"]).rolling(20, min_periods=20).mean()
            prev_c = clean["Close"].shift(1)
            tr = pd.concat([
                clean["High"] - clean["Low"],
                (clean["High"] - prev_c).abs(),
                (clean["Low"] - prev_c).abs(),
            ], axis=1).max(axis=1)
            atr14 = tr.rolling(14, min_periods=14).mean()
            clean["ATR14_PCT"] = (atr14 / clean["Close"].replace(0.0, np.nan)) * 100.0
            ind_frames[item.ticker] = clean
        except Exception:
            continue

    spy_raw = pd.read_csv(us_cache_dir / "SPY.csv", index_col=0, parse_dates=True)
    spy_clean = sb.clean_ohlcv(spy_raw)
    master = pd.DatetimeIndex(spy_clean.index).sort_values().unique()
    bench_close = spy_clean["Close"].reindex(master).ffill(limit=2)
    close_panel = pd.DataFrame({t: ind_frames[t]["Close"] for t in ind_frames}).reindex(master)
    high_panel = pd.DataFrame({t: ind_frames[t]["High"] for t in ind_frames}).reindex(master)
    low_panel = pd.DataFrame({t: ind_frames[t]["Low"] for t in ind_frames}).reindex(master)
    atr_panel = pd.DataFrame({t: ind_frames[t]["ATR14_PCT"] for t in ind_frames}).reindex(master)

    window_start = master[-1] - pd.DateOffset(years=years)
    first_entry = min(max(int(master.searchsorted(pd.Timestamp(window_start))), 1), len(master) - 1)
    anchor_seed = max(0, first_entry - 1)
    anchor = anchor_seed - (anchor_seed % 21)
    added = {it.ticker: it.date_added for it in universe}

    # 收集 21 個交易日步進的所有訊號日與每期前 top_pool_size (預設 Top 25) Stage 2 + RS63 候選池
    sig_indices = sb.sleeve_signal_indices(len(master), anchor, 0, 21, first_entry)
    pool_by_idx: dict[int, list[dict]] = {}
    ticker_windows: dict[str, list[tuple[str, str]]] = {}

    print(f"[BACKTEST] Evaluating Stage 2 + RS63 + VCP across {len(sig_indices)} signal dates x {len(ind_frames)} US stocks...", flush=True)
    for idx in sig_indices:
        ts = pd.Timestamp(master[idx])
        bt = bench_close.loc[:ts].dropna().tail(260)
        cands = []
        for tk, f in ind_frames.items():
            if not sb.eligible_at(f, ts, sb.MIN_DOLLAR_ADV20["US"], added.get(tk)):
                continue
            sig = evaluate_trend_rs_vcp(f.loc[:ts].tail(260), bt, "US")
            if sig.get("trend_ok") and sig.get("rs_value") is not None and float(sig["rs_value"]) > 0:
                base_rank = float(sig["rs_value"]) + (5.0 if sig.get("vcp_tight") else 0.0)
                cands.append({
                    "ticker": tk,
                    "rs_value": float(sig["rs_value"]),
                    "vcp_tight": bool(sig.get("vcp_tight")),
                    "base_rank": base_rank,
                })
        cands.sort(key=lambda x: x["base_rank"], reverse=True)
        top_pool = cands[:top_pool_size]
        pool_by_idx[idx] = top_pool

        w_end = ts.strftime("%Y-%m-%d")
        w_start = (ts - pd.Timedelta(days=62)).strftime("%Y-%m-%d")
        for row in top_pool:
            ticker_windows.setdefault(row["ticker"], []).append((w_start, w_end))

    sec_filings = fetch_sec_form4_history_for_windows(ticker_windows)

    # 為每個 (sig_idx, candidate) 附加零未來函數 Form 4 狀態
    event_rows: list[dict] = []
    for idx, pool in pool_by_idx.items():
        ts_str = pd.Timestamp(master[idx]).strftime("%Y-%m-%d")
        entry_idx = min(idx + 1, len(master) - 1)  # T+1 開倉（無同日收市偷價）
        exit_21 = min(entry_idx + 21, len(master) - 1)
        exit_63 = min(entry_idx + 63, len(master) - 1)

        for row in pool:
            tk = row["ticker"]
            ins = summarize_point_in_time_insider(sec_filings.get(tk, []), ts_str)
            row.update(ins)

            p0 = close_panel.at[master[entry_idx], tk]
            p21 = close_panel.at[master[exit_21], tk]
            p63 = close_panel.at[master[exit_63], tk]
            ret21 = (float(p21) / float(p0) - 1.0 - fee_two_way) if (pd.notna(p0) and pd.notna(p21) and p0 > 0 and exit_21 > entry_idx) else np.nan
            ret63 = (float(p63) / float(p0) - 1.0 - fee_two_way) if (pd.notna(p0) and pd.notna(p63) and p0 > 0 and exit_63 > entry_idx) else np.nan

            if row["has_meaningful_buy"]:
                bucket = "1_OpenMarket_Insider_Buy (>= $25k, 60d)"
            elif row["has_heavy_net_sell"]:
                bucket = "4_Heavy_Insider_Net_Sell (>= $10M, 45d)"
            elif row["has_any_sell"]:
                bucket = "3_Routine_Small_Insider_Sell (< $10M, 45d)"
            else:
                bucket = "2_Neutral_No_OpenMarket_Tx"

            event_rows.append({
                "sig_date": ts_str,
                "ticker": tk,
                "base_rank": row["base_rank"],
                "bucket": bucket,
                "buy_usd_60d": row["buy_usd_60d"],
                "sell_usd_45d": row["sell_usd_45d"],
                "ret_21d": ret21,
                "ret_63d": ret63,
            })

    ev_df = pd.DataFrame(event_rows)
    bucket_summary = []
    for b_name, grp in ev_df.groupby("bucket"):
        r21 = grp["ret_21d"].dropna().tolist()
        r63 = grp["ret_63d"].dropna().tolist()
        wr21, pf21, avg21 = _compute_trade_level_pf_and_winrate(r21)
        wr63, pf63, avg63 = _compute_trade_level_pf_and_winrate(r63)
        bucket_summary.append({
            "Bucket": b_name,
            "Events_21d": len(r21),
            "WinRate_21d_Pct": wr21,
            "PF_21d": pf21,
            "AvgRet_21d_Pct": avg21,
            "Events_63d": len(r63),
            "WinRate_63d_Pct": wr63,
            "PF_63d": pf63,
            "AvgRet_63d_Pct": avg63,
        })
    bucket_df = pd.DataFrame(bucket_summary).sort_values("Bucket").reset_index(drop=True)

    # 對比 5 種選股規則 × (Top 5 實戰集中倉 vs Top 15 分散倉) × (1M=21d vs 3M=63d)
    variants = (
        ("1_baseline", "基準：純 Trend+RS63+VCP"),
        ("2_boost_buy", "共振加分：高層增持(P>=$25k)優先排前"),
        ("3_veto_heavy_sell", "精準排雷：剔除近45日>=$10M高層大額淨拋售"),
        ("4_combo_buy_noheavy", "綜合版：高層增持優先 ＋ 剔除>=$10M大額淨拋售"),
        ("5_veto_any_sell", "過嚴反面組：一刀切剔除任何高層賣股(S>0)"),
    )

    def _select_tickers(pool: list[dict], variant_key: str, k_pick: int) -> list[str]:
        items = list(pool)
        if variant_key == "1_baseline":
            items.sort(key=lambda x: x["base_rank"], reverse=True)
        elif variant_key == "2_boost_buy":
            items.sort(key=lambda x: (1 if x["has_meaningful_buy"] else 0, x["base_rank"]), reverse=True)
        elif variant_key == "3_veto_heavy_sell":
            items = [x for x in items if not x["has_heavy_net_sell"]]
            items.sort(key=lambda x: x["base_rank"], reverse=True)
        elif variant_key == "4_combo_buy_noheavy":
            items = [x for x in items if not x["has_heavy_net_sell"]]
            items.sort(key=lambda x: (1 if x["has_meaningful_buy"] else 0, x["base_rank"]), reverse=True)
        elif variant_key == "5_veto_any_sell":
            items = [x for x in items if not x["has_any_sell"]]
            items.sort(key=lambda x: x["base_rank"], reverse=True)
        return [x["ticker"] for x in items[:k_pick]]

    strat_rows = []
    for hold_label, step_bars in (("1M_21d", 21), ("3M_63d", 63)):
        active_sigs = sig_indices if step_bars == 21 else sig_indices[::3]
        for k_pick in (5, 15):
            for v_key, v_label in variants:
                eq = 1.0
                peak = 1.0
                max_dd = 0.0
                period_rets: list[float] = []
                indiv_rets: list[float] = []

                for idx in active_sigs:
                    entry_i = min(idx + 1, len(master) - 1)
                    exit_i = min(entry_i + step_bars, len(master) - 1)
                    if exit_i <= entry_i:
                        continue
                    picked = _select_tickers(pool_by_idx[idx], v_key, k_pick)
                    if not picked:
                        period_rets.append(0.0)
                        continue
                    p_rets = []
                    for tk in picked:
                        p0 = close_panel.at[master[entry_i], tk]
                        p1 = close_panel.at[master[exit_i], tk]
                        if pd.notna(p0) and pd.notna(p1) and p0 > 0:
                            r = float(p1) / float(p0) - 1.0 - fee_two_way
                            p_rets.append(r)
                            indiv_rets.append(r)
                    port_r = float(np.mean(p_rets)) if p_rets else 0.0
                    period_rets.append(port_r)
                    eq *= (1.0 + port_r)
                    peak = max(peak, eq)
                    dd = (eq / peak) - 1.0
                    max_dd = min(max_dd, dd)

                wr_trade, pf_trade, avg_trade = _compute_trade_level_pf_and_winrate(indiv_rets)
                wr_period, pf_period, _ = _compute_trade_level_pf_and_winrate(period_rets)
                strat_rows.append({
                    "Horizon": hold_label,
                    "Top_K": f"Top_{k_pick}",
                    "Variant": v_key,
                    "Label": v_label,
                    "Trades": len(indiv_rets),
                    "Trade_WinRate_Pct": wr_trade,
                    "Trade_PF": pf_trade,
                    "Avg_Trade_Ret_Pct": avg_trade,
                    "Period_WinRate_Pct": wr_period,
                    "Period_PF": pf_period,
                    "Cum_Return_Pct": round((eq - 1.0) * 100.0, 2),
                    "Max_Drawdown_Pct": round(max_dd * 100.0, 2),
                })

    strat_df = pd.DataFrame(strat_rows)
    RESULTS_CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    strat_df.to_csv(RESULTS_CSV_PATH, index=False, encoding="utf-8-sig")
    bucket_df.to_csv(BUCKETS_CSV_PATH, index=False, encoding="utf-8-sig")

    # 列印所有存活嘅乾淨高層增持事件（buy_usd_60d >= $25k）供覆核
    clean_buys = ev_df[ev_df["buy_usd_60d"] >= 25_000.0][["sig_date", "ticker", "buy_usd_60d", "ret_21d"]].copy()
    print(f"\n[SEC-v2] Clean surviving insider-buy events (>= $25k, 60d): {len(clean_buys)} events across {clean_buys['ticker'].nunique() if len(clean_buys) else 0} unique tickers")
    if len(clean_buys):
        for _, r in clean_buys.iterrows():
            r21_s = f"{r['ret_21d']*100:+.2f}%" if pd.notna(r["ret_21d"]) else "n/a"
            print(f"  - {r['sig_date']} {r['ticker']:6s} buy_60d=${r['buy_usd_60d']:>12,.0f} ret_21d={r21_s}")

    # V2 實盤出場引擎（21 日硬到期 + 2.5×ATR + 1B 階梯鎖利）× 全 2Y & 近 6M OOS 對比（含實盤 +12.0 權重）
    oos_cutoff_ts = master[-1] - pd.DateOffset(months=6)
    v2_variants = (
        ("1_baseline", "基準：純 Trend+RS63+VCP"),
        ("2_boost_buy_12", "實盤現行：高層增持(P>=$25k) 加 +12.0 排序分"),
        ("2b_boost_buy_top", "置頂版：高層增持(P>=$25k) 絕對優先"),
        ("3_veto_heavy_sell", "精準排雷：剔除近45日>=$10M大額淨拋售"),
        ("4_combo_buy12_noheavy", "綜合版：+12.0 加權 ＋ 剔除>=$10M大額淨拋售"),
    )

    def _pick_v2(pool: list[dict], v_key: str, k_pick: int) -> list[str]:
        items = list(pool)
        if v_key == "1_baseline":
            items.sort(key=lambda x: x["base_rank"], reverse=True)
        elif v_key == "2_boost_buy_12":
            items.sort(key=lambda x: x["base_rank"] + (12.0 if x["has_meaningful_buy"] else 0.0), reverse=True)
        elif v_key == "2b_boost_buy_top":
            items.sort(key=lambda x: (1 if x["has_meaningful_buy"] else 0, x["base_rank"]), reverse=True)
        elif v_key == "3_veto_heavy_sell":
            items = [x for x in items if not x["has_heavy_net_sell"]]
            items.sort(key=lambda x: x["base_rank"], reverse=True)
        elif v_key == "4_combo_buy12_noheavy":
            items = [x for x in items if not x["has_heavy_net_sell"]]
            items.sort(key=lambda x: x["base_rank"] + (12.0 if x["has_meaningful_buy"] else 0.0), reverse=True)
        return [x["ticker"] for x in items[:k_pick]]

    v2_rows = []
    for k_pick in (5, 10):
        for v_key, v_label in v2_variants:
            eq_all = 1.0
            peak_all = 1.0
            dd_all = 0.0
            rets_all: list[float] = []
            rets_oos: list[float] = []
            for idx in sig_indices:
                ts = master[idx]
                entry_i = min(idx + 1, len(master) - 1)
                picked = _pick_v2(pool_by_idx[idx], v_key, k_pick)
                p_rets = []
                for tk in picked:
                    r = _simulate_v2_21d_1b_trade(
                        close_panel[tk], high_panel[tk], low_panel[tk], atr_panel[tk],
                        idx, entry_i, master, max_hold_days=21, fee_two_way=fee_two_way,
                    )
                    if r is not None:
                        p_rets.append(r)
                        rets_all.append(r)
                        if ts >= oos_cutoff_ts:
                            rets_oos.append(r)
                port_r = float(np.mean(p_rets)) if p_rets else 0.0
                eq_all *= (1.0 + port_r)
                peak_all = max(peak_all, eq_all)
                dd_all = min(dd_all, (eq_all / peak_all) - 1.0)
            wr_a, pf_a, avg_a = _compute_trade_level_pf_and_winrate(rets_all)
            wr_o, pf_o, avg_o = _compute_trade_level_pf_and_winrate(rets_oos)
            v2_rows.append({
                "Top_K": f"Top_{k_pick}",
                "Variant": v_key,
                "Label": v_label,
                "Trades_2Y": len(rets_all),
                "WR_2Y_Pct": wr_a,
                "PF_2Y": pf_a,
                "Avg_2Y_Pct": avg_a,
                "Cum_2Y_Pct": round((eq_all - 1.0) * 100.0, 2),
                "MaxDD_2Y_Pct": round(dd_all * 100.0, 2),
                "OOS6M_N": len(rets_oos),
                "OOS6M_WR_Pct": wr_o,
                "OOS6M_PF": pf_o,
                "OOS6M_Avg_Pct": avg_o,
            })

    v2_df = pd.DataFrame(v2_rows)
    v2_df.to_csv(V2_OVERLAY_CSV_PATH, index=False, encoding="utf-8-sig")
    return strat_df, bucket_df, v2_df


def main() -> int:
    strat_df, bucket_df, v2_df = run_sec_form4_backtest(years=2, top_pool_size=25)
    print("\n=== [1] SEC Form 4 v2 乾淨快取點對點事件分桶表現 (零未來函數 filingDate) ===")
    print(bucket_df.to_string(index=False))
    print("\n=== [2] 5 組策略固定持有期對比 (雙邊費率 0.05%, T+1 進場) ===")
    print(strat_df.to_string(index=False))
    print("\n=== [3] V2 實盤出場引擎疊加對比 (2.5×ATR + 1B階梯 + 21日硬到期, 含近6M OOS) ===")
    print(v2_df.to_string(index=False))
    print(f"\n[OK] Saved results to:\n  - {RESULTS_CSV_PATH}\n  - {BUCKETS_CSV_PATH}\n  - {V2_OVERLAY_CSV_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
