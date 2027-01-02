# -*- coding: utf-8 -*-
"""
radar_signals/sec_xbrl.py
免費免 Key 美股官方 SEC EDGAR XBRL 季度財報成長與加速訊號模組（100% Point-in-Time・18h 本機快取）。

實證依據（backtest/us_fundamental_accel_bt.py，502 隻美股、477/479 覆蓋、2Y + 三段式 Lockbox 盲測）：
- F1（雙弱壓底：Rev YoY < -5% 且 EPS YoY < -10%）：2Y +37.82% (vs 純技術 +32.00%) / $PF 1.64 / 全階段零退步。
- F8（F1 雙弱壓底 ＋ Rev_Accel > 0 軟加權 +15）：2Y +43.05% / $PF 1.77 / 最大回撤 -9.65% / R/DD 4.46 / LOCKBOX PASS。
- EPS_Accel > 0 僅作純參考徽章（+0.0），不額外疊加權重。
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import requests

from radar_signals.sec_form4 import _sec_headers

US_TZ = ZoneInfo("America/New_York")
CACHE_TTL_SECONDS = 18 * 3600
CACHE_SCHEMA_VERSION = 1

REVENUE_TAGS = (
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "Revenues",
    "SalesRevenueNet",
    "SalesRevenueGoodsNet",
    "TotalRevenuesAndOtherIncome",
)
EPS_TAGS = (
    "EarningsPerShareDiluted",
    "EarningsPerShareBasicAndDiluted",
    "EarningsPerShareBasic",
)
VALID_FORMS = frozenset({"10-Q", "10-K", "10-Q/A", "10-K/A"})


def _default_cache_path() -> str:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return os.path.join(base, "stock-radar", "sec_xbrl_live_cache.json")


def _parse_iso(d_str: str | None) -> date | None:
    if not d_str:
        return None
    try:
        return date.fromisoformat(str(d_str)[:10])
    except ValueError:
        return None


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def extract_quarterly_series(
    us_gaap: dict,
    tag_candidates: tuple[str, ...],
    unit_key: str,
    min_end: str = "2023-01-01",
) -> list[dict[str, Any]]:
    """抽取單季 duration 數據（80–105 日）並由 FY 10-K 減 9M YTD 補齊缺失 Q4，完整保留原始 filed 日期。"""
    q_items: list[dict[str, Any]] = []
    fy_items: list[dict[str, Any]] = []
    m9_items: list[dict[str, Any]] = []

    for tag in tag_candidates:
        node = us_gaap.get(tag)
        if not isinstance(node, dict):
            continue
        entries = (node.get("units") or {}).get(unit_key) or []
        for e in entries:
            form = str(e.get("form") or "").upper()
            if form not in VALID_FORMS:
                continue
            s_d = _parse_iso(e.get("start"))
            e_d = _parse_iso(e.get("end"))
            f_d = _parse_iso(e.get("filed"))
            val = e.get("val")
            if s_d is None or e_d is None or f_d is None or val is None:
                continue
            if str(e_d) < min_end:
                continue
            try:
                val_f = float(val)
            except (TypeError, ValueError):
                continue
            days = (e_d - s_d).days
            rec = {"s": s_d.isoformat(), "e": e_d.isoformat(), "f": f_d.isoformat(), "v": val_f, "tag": tag}
            if 80 <= days <= 105:
                q_items.append(rec)
            elif 350 <= days <= 385 and form in ("10-K", "10-K/A"):
                fy_items.append(rec)
            elif 260 <= days <= 290:
                m9_items.append(rec)

    m9_by_tag_start: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for m in m9_items:
        m9_by_tag_start.setdefault((m["tag"], m["s"]), []).append(m)

    derived_q4: list[dict[str, Any]] = []
    for fy in fy_items:
        cands = [m for m in m9_by_tag_start.get((fy["tag"], fy["s"]), []) if m["f"] <= fy["f"] and m["e"] < fy["e"]]
        if not cands:
            continue
        cands.sort(key=lambda x: (x["e"], x["f"]))
        best_m9 = cands[-1]
        m9_e = _parse_iso(best_m9["e"])
        fy_e = _parse_iso(fy["e"])
        if m9_e is None or fy_e is None:
            continue
        if not (80 <= (fy_e - m9_e).days <= 105):
            continue
        derived_q4.append({
            "s": best_m9["e"],
            "e": fy["e"],
            "f": fy["f"],
            "v": round(fy["v"] - best_m9["v"], 4),
            "tag": fy["tag"],
        })

    tag_rank = {t: i for i, t in enumerate(tag_candidates)}
    by_ef: dict[tuple[str, str], dict[str, Any]] = {}
    for r in q_items + derived_q4:
        k = (r["e"], r["f"])
        prev = by_ef.get(k)
        if prev is None or tag_rank.get(r["tag"], 99) < tag_rank.get(prev["tag"], 99):
            by_ef[k] = r
    out = sorted(by_ef.values(), key=lambda x: (x["e"], x["f"]))
    return [{"e": x["e"], "f": x["f"], "v": x["v"]} for x in out]


def compute_pit_xbrl_signal(records_bundle: dict | None, as_of_date: str | None = None) -> dict[str, Any]:
    """嚴格按 filed <= as_of_date 計算季度營收／EPS 年增率、加速度與雙弱旗標。"""
    ref_s = str(as_of_date or datetime.now(US_TZ).strftime("%Y-%m-%d"))[:10]
    ref_d = _parse_iso(ref_s) or datetime.now(US_TZ).date()

    out: dict[str, Any] = {
        "has_rev": False,
        "has_eps": False,
        "rev_yoy": None,
        "rev_accel": None,
        "eps_yoy": None,
        "eps_accel": None,
        "eps_turnaround": False,
        "double_weak": False,
        "rev_accel_up": False,
        "eps_accel_up": False,
        "xbrl_badge": "",
        "xbrl_summary": "",
    }
    if not isinstance(records_bundle, dict):
        return out

    def _as_of_quarters(items: list[dict]) -> list[tuple[date, float]]:
        latest_by_end: dict[str, dict] = {}
        for r in items or []:
            if not isinstance(r, dict):
                continue
            f_s = str(r.get("f") or "")[:10]
            e_s = str(r.get("e") or "")[:10]
            if not f_s or not e_s or f_s > ref_s:
                continue
            prev = latest_by_end.get(e_s)
            if prev is None or f_s >= str(prev.get("f") or "")[:10]:
                latest_by_end[e_s] = r
        parsed: list[tuple[date, float]] = []
        for e_s, r in latest_by_end.items():
            e_d = _parse_iso(e_s)
            if e_d is not None and r.get("v") is not None:
                parsed.append((e_d, float(r["v"])))
        parsed.sort(key=lambda x: x[0])
        return parsed

    def _yoy_for_idx(qs: list[tuple[date, float]], idx: int, is_eps: bool) -> tuple[float | None, bool]:
        if idx < 0 or idx >= len(qs):
            return None, False
        cur_d, cur_v = qs[idx]
        prev_match = None
        for j in range(idx - 1, -1, -1):
            gap = (cur_d - qs[j][0]).days
            if 340 <= gap <= 390:
                prev_match = qs[j][1]
                break
            if gap > 420:
                break
        if prev_match is None:
            return None, False
        if is_eps:
            if prev_match <= 0 and cur_v > 0:
                return 100.0, True
            if abs(prev_match) < 0.05:
                return None, False
            return round(_clamp((cur_v - prev_match) / abs(prev_match) * 100.0, -200.0, 200.0), 1), False
        if prev_match <= 0:
            return None, False
        return round(_clamp((cur_v - prev_match) / prev_match * 100.0, -100.0, 300.0), 1), False

    rev_qs = _as_of_quarters(records_bundle.get("rev") or [])
    if rev_qs and (ref_d - rev_qs[-1][0]).days <= 200:
        r_cur, _ = _yoy_for_idx(rev_qs, len(rev_qs) - 1, is_eps=False)
        r_prv, _ = _yoy_for_idx(rev_qs, len(rev_qs) - 2, is_eps=False)
        if r_cur is not None:
            out["has_rev"] = True
            out["rev_yoy"] = r_cur
            if r_prv is not None:
                out["rev_accel"] = round(r_cur - r_prv, 1)

    eps_qs = _as_of_quarters(records_bundle.get("eps") or [])
    if eps_qs and (ref_d - eps_qs[-1][0]).days <= 200:
        e_cur, turned = _yoy_for_idx(eps_qs, len(eps_qs) - 1, is_eps=True)
        e_prv, _ = _yoy_for_idx(eps_qs, len(eps_qs) - 2, is_eps=True)
        out["eps_turnaround"] = turned
        if e_cur is not None:
            out["has_eps"] = True
            out["eps_yoy"] = e_cur
            if e_prv is not None:
                out["eps_accel"] = round(e_cur - e_prv, 1)

    out["double_weak"] = bool(
        out["has_rev"]
        and out["has_eps"]
        and float(out["rev_yoy"]) < -5.0
        and float(out["eps_yoy"]) < -10.0
    )
    out["rev_accel_up"] = bool(out["rev_accel"] is not None and float(out["rev_accel"]) > 0.0)
    out["eps_accel_up"] = bool(out["eps_accel"] is not None and float(out["eps_accel"]) > 0.0)
    badge, summary = format_xbrl_badges(out)
    out["xbrl_badge"] = badge
    out["xbrl_summary"] = summary
    return out


def format_xbrl_badges(sig: dict | None) -> tuple[str, str]:
    """格式化網頁與摘要共用之 SEC 財報精簡徽章與單行說明。"""
    if not isinstance(sig, dict) or (not sig.get("has_rev") and not sig.get("has_eps")):
        return "", ""
    badge = ""
    if sig.get("double_weak"):
        badge = "⚠️ 營收EPS雙弱"
    elif sig.get("rev_accel_up"):
        badge = "📈 營收加速"
    elif sig.get("eps_accel_up"):
        badge = "💰 EPS加速"

    parts: list[str] = []
    if sig.get("has_rev") and sig.get("rev_yoy") is not None:
        r_txt = f"營收YoY {float(sig['rev_yoy']):+.1f}%"
        if sig.get("rev_accel") is not None:
            ra = float(sig["rev_accel"])
            r_txt += f"({'加速' if ra > 0 else '減速'}{ra:+.1f}pp)"
        parts.append(r_txt)
    if sig.get("has_eps") and sig.get("eps_yoy") is not None:
        e_lbl = "轉虧為盈" if sig.get("eps_turnaround") else f"{float(sig['eps_yoy']):+.1f}%"
        e_txt = f"EPS YoY {e_lbl}"
        if sig.get("eps_accel") is not None and not sig.get("eps_turnaround"):
            ea = float(sig["eps_accel"])
            e_txt += f"({'加速' if ea > 0 else '減速'}{ea:+.1f}pp)"
        parts.append(e_txt)
    return badge, "｜".join(parts)


def fetch_us_xbrl_fundamental_signals(
    tickers: list[str],
    cache_path: str | None = None,
    force_refresh: bool = False,
    session: requests.Session | None = None,
    as_of_date: str | None = None,
) -> dict[str, dict[str, Any]]:
    """
    批次讀取美股官方免費 SEC EDGAR XBRL 財報成長與加速訊號（18h 本機快取；離線自動回退舊快取）。
    """
    clean_tks = sorted({str(t or "").strip().upper() for t in tickers if str(t or "").strip() and not str(t).upper().endswith(".HK")})
    if not clean_tks:
        return {}

    c_path = cache_path or _default_cache_path()
    now_ts = time.time()
    cache: dict[str, Any] = {"schema_version": CACHE_SCHEMA_VERSION, "cik_map": {}, "cik_updated_ts": 0, "items": {}}
    if os.path.exists(c_path):
        try:
            with open(c_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict) and loaded.get("schema_version") == CACHE_SCHEMA_VERSION:
                cache = loaded
        except Exception:
            pass

    items_cache: dict[str, Any] = cache.setdefault("items", {})
    cik_map: dict[str, int] = {str(k).upper(): int(v) for k, v in (cache.get("cik_map") or {}).items()}
    dirty = False

    stale_tks = [
        tk for tk in clean_tks
        if force_refresh
        or tk not in items_cache
        or (now_ts - float((items_cache.get(tk) or {}).get("fetched_ts") or 0.0)) > CACHE_TTL_SECONDS
    ]

    if stale_tks:
        sess = session or requests.Session()
        sess.headers.update(_sec_headers())
        if not cik_map or (now_ts - float(cache.get("cik_updated_ts") or 0.0)) > 7 * 86400:
            try:
                rm = sess.get("https://www.sec.gov/files/company_tickers.json", timeout=12)
                if rm.status_code == 200:
                    for entry in rm.json().values():
                        tk_s = str(entry.get("ticker") or "").strip().upper()
                        if tk_s and entry.get("cik_str") is not None:
                            cik_map[tk_s] = int(entry["cik_str"])
                            cik_map[tk_s.replace("-", ".")] = int(entry["cik_str"])
                    cache["cik_map"] = cik_map
                    cache["cik_updated_ts"] = now_ts
                    dirty = True
            except Exception:
                pass

        for tk in stale_tks:
            cik = cik_map.get(tk) or cik_map.get(tk.replace("-", "."))
            if not cik:
                continue
            try:
                r = sess.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json", timeout=15)
                if r.status_code == 200:
                    gaap = (r.json().get("facts") or {}).get("us-gaap") or {}
                    items_cache[tk] = {
                        "fetched_ts": now_ts,
                        "cik": cik,
                        "rev": extract_quarterly_series(gaap, REVENUE_TAGS, "USD"),
                        "eps": extract_quarterly_series(gaap, EPS_TAGS, "USD/shares"),
                    }
                    dirty = True
                time.sleep(0.12)
            except Exception:
                continue

    if dirty:
        try:
            os.makedirs(os.path.dirname(c_path), exist_ok=True)
            fd, tmp_p = tempfile.mkstemp(prefix=".xbrl_", suffix=".json", dir=os.path.dirname(c_path))
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
            os.replace(tmp_p, c_path)
        except Exception:
            pass

    return {tk: compute_pit_xbrl_signal(items_cache.get(tk), as_of_date=as_of_date) for tk in clean_tks if tk in items_cache}
