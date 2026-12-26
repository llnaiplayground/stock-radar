# -*- coding: utf-8 -*-
"""
backtest/lockbox_guard.py
三段式鎖箱盲測（IS / VAL / LOCKBOX）防過擬合閘門與每週查詢限額稽核日誌。
靈感來自《全自動量化策略工廠架構解析》Lockbox 防 OOS 洩漏架構：
- 將 2 年以上交易日切分為互不重疊之 IS / VAL（126 交易日）/ LOCKBOX（126 交易日）
- 嚴格限制同一研究系列（study_family）每滾動 7 日查驗 LOCKBOX 次數（預設上限 3 次），
  防止反覆用同一段近 6 個月 OOS 調參造成間接過擬合。
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

HK_TZ = ZoneInfo("Asia/Hong_Kong")
DEFAULT_VAL_DAYS = 126
DEFAULT_LOCKBOX_DAYS = 126
DEFAULT_WEEKLY_QUOTA = 3
DEFAULT_AUDIT_LOG_PATH = Path(__file__).resolve().parent / "results" / "lockbox_audit_log.json"


def compute_three_way_splits(
    dates: pd.DatetimeIndex,
    val_days: int = DEFAULT_VAL_DAYS,
    lockbox_days: int = DEFAULT_LOCKBOX_DAYS,
) -> dict[str, Any]:
    """將交易日序列切分為互不重疊之 IS / VAL / LOCKBOX 三段時間窗。"""
    if val_days <= 0 or lockbox_days <= 0:
        raise ValueError("val_days 與 lockbox_days 必須為正整數")

    uniq = pd.DatetimeIndex(sorted(pd.to_datetime(dates).tz_localize(None).unique()))
    min_required = val_days + lockbox_days + 20
    if len(uniq) <= min_required:
        raise ValueError(
            f"交易日數不足（現有 {len(uniq)} 日，至少需要 > {min_required} 日以切分 IS / VAL / LOCKBOX）"
        )

    lockbox_start = uniq[-lockbox_days]
    lockbox_end = uniq[-1]
    val_start = uniq[-(val_days + lockbox_days)]
    val_end = uniq[-(lockbox_days + 1)]
    is_start = uniq[0]
    is_end = uniq[-(val_days + lockbox_days + 1)]

    def assign_phase(dt: Any) -> str:
        ts = pd.Timestamp(dt)
        if ts.tzinfo is not None:
            ts = ts.tz_localize(None)
        if ts >= lockbox_start:
            return "LOCKBOX"
        if ts >= val_start:
            return "VAL"
        return "IS"

    return {
        "is_start": is_start,
        "is_end": is_end,
        "val_start": val_start,
        "val_end": val_end,
        "lockbox_start": lockbox_start,
        "lockbox_end": lockbox_end,
        "is_days": int(len(uniq) - val_days - lockbox_days),
        "val_days": int(val_days),
        "lockbox_days": int(lockbox_days),
        "assign_phase": assign_phase,
    }


def summarize_returns(rets: list[float] | pd.Series) -> dict[str, float | int]:
    """統計單組淨回報率（以小數表示，如 0.05 = +5%）之勝率、均幅、總和與 Profit Factor。"""
    s = pd.Series(rets, dtype="float64").dropna()
    n = int(len(s))
    if n == 0:
        return {
            "n": 0,
            "win_rate_pct": 0.0,
            "avg_ret_pct": 0.0,
            "sum_ret_pct": 0.0,
            "pf": 0.0,
        }
    wins = s[s > 0]
    losses = s[s < 0]
    gross_win = float(wins.sum())
    gross_loss = float(abs(losses.sum()))
    if gross_loss > 0:
        pf = gross_win / gross_loss
    elif gross_win > 0:
        pf = 99.99
    else:
        pf = 0.0

    return {
        "n": n,
        "win_rate_pct": round(float((s > 0).mean() * 100.0), 1),
        "avg_ret_pct": round(float(s.mean() * 100.0), 2),
        "sum_ret_pct": round(float(s.sum() * 100.0), 2),
        "pf": round(float(pf), 2),
    }


def evaluate_lockbox_gate(
    trades_df: pd.DataFrame,
    val_start: pd.Timestamp,
    lockbox_start: pd.Timestamp,
    date_col: str = "entry_date",
    ret_col: str = "net_ret",
    min_is_pf: float = 1.25,
    min_val_pf: float = 1.10,
    min_lockbox_trades: int = 3,
    min_lockbox_pf: float = 1.05,
) -> dict[str, Any]:
    """
    依三段式閘門評估交易紀錄是否具備實盤晉級資格：
    - LOCKBOX 樣本 < min_lockbox_trades => INSUFFICIENT_LOCKBOX_SAMPLE
    - IS 樣本 = 0 或 PF < min_is_pf => FAIL_IS
    - VAL 樣本 = 0 或 PF < min_val_pf => FAIL_VAL
    - LOCKBOX PF < min_lockbox_pf 或均賺 <= 0 => FAIL_LOCKBOX
    - 全部通過 => PASS
    """
    val_ts = pd.Timestamp(val_start)
    lb_ts = pd.Timestamp(lockbox_start)
    if val_ts.tzinfo is not None:
        val_ts = val_ts.tz_localize(None)
    if lb_ts.tzinfo is not None:
        lb_ts = lb_ts.tz_localize(None)

    if trades_df is None or len(trades_df) == 0:
        empty = summarize_returns([])
        return {
            "verdict": "INSUFFICIENT_LOCKBOX_SAMPLE",
            "passed": False,
            "is": empty,
            "val": empty,
            "lockbox": empty,
            "all": empty,
        }

    dt_series = pd.to_datetime(trades_df[date_col]).dt.tz_localize(None)
    ret_series = pd.to_numeric(trades_df[ret_col], errors="coerce")

    is_mask = dt_series < val_ts
    val_mask = (dt_series >= val_ts) & (dt_series < lb_ts)
    lb_mask = dt_series >= lb_ts

    is_stats = summarize_returns(ret_series[is_mask])
    val_stats = summarize_returns(ret_series[val_mask])
    lb_stats = summarize_returns(ret_series[lb_mask])
    all_stats = summarize_returns(ret_series)

    if lb_stats["n"] < min_lockbox_trades:
        verdict = "INSUFFICIENT_LOCKBOX_SAMPLE"
    elif is_stats["n"] == 0 or is_stats["pf"] < min_is_pf:
        verdict = "FAIL_IS"
    elif val_stats["n"] == 0 or val_stats["pf"] < min_val_pf:
        verdict = "FAIL_VAL"
    elif lb_stats["pf"] < min_lockbox_pf or lb_stats["avg_ret_pct"] <= 0.0:
        verdict = "FAIL_LOCKBOX"
    else:
        verdict = "PASS"

    return {
        "verdict": verdict,
        "passed": verdict == "PASS",
        "is": is_stats,
        "val": val_stats,
        "lockbox": lb_stats,
        "all": all_stats,
    }


def _parse_ts_hkt(raw: str) -> datetime | None:
    try:
        cleaned = str(raw).replace(" HKT", "").strip()
        return datetime.strptime(cleaned, "%Y-%m-%d %H:%M:%S").replace(tzinfo=HK_TZ)
    except Exception:
        try:
            return datetime.strptime(cleaned, "%Y-%m-%d %H:%M").replace(tzinfo=HK_TZ)
        except Exception:
            return None


def record_lockbox_peek(
    study_family: str,
    description: str,
    verdict_summary: str,
    audit_log_path: Path | str = DEFAULT_AUDIT_LOG_PATH,
    weekly_quota: int = DEFAULT_WEEKLY_QUOTA,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """記錄一次 LOCKBOX 盲測查驗，並追蹤同系列滾動 7 日查驗配額。"""
    log_path = Path(audit_log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    cur_dt = now_dt if now_dt is not None else datetime.now(HK_TZ)
    if cur_dt.tzinfo is None:
        cur_dt = cur_dt.replace(tzinfo=HK_TZ)
    window_start = cur_dt - timedelta(days=7)

    entries: list[dict[str, Any]] = []
    if log_path.exists():
        try:
            raw_text = log_path.read_text(encoding="utf-8").strip()
            if raw_text:
                loaded = json.loads(raw_text)
                if isinstance(loaded, list):
                    entries = loaded
        except Exception:
            entries = []

    used_recent = 0
    for item in entries:
        if item.get("study_family") != study_family:
            continue
        ts = _parse_ts_hkt(str(item.get("ts_hkt") or ""))
        if ts is not None and window_start <= ts <= cur_dt:
            used_recent += 1

    weekly_used = used_recent + 1
    quota_exceeded = weekly_used > weekly_quota
    remaining = max(0, weekly_quota - weekly_used)

    record = {
        "ts_hkt": cur_dt.strftime("%Y-%m-%d %H:%M:%S HKT"),
        "study_family": str(study_family),
        "description": str(description),
        "verdict_summary": str(verdict_summary),
        "weekly_used": int(weekly_used),
        "weekly_quota": int(weekly_quota),
        "quota_exceeded": bool(quota_exceeded),
    }
    entries.append(record)

    fd, tmp_name = tempfile.mkstemp(prefix=".lockbox_tmp_", suffix=".json", dir=str(log_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(entries, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, log_path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass

    return {
        "used_this_week": int(weekly_used),
        "weekly_quota": int(weekly_quota),
        "quota_exceeded": bool(quota_exceeded),
        "remaining": int(remaining),
    }
