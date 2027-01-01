# -*- coding: utf-8 -*-
"""
daily_review.py - 方案 B：每日 17:15 HKT 閒時自動復盤・漏網大牛股四關死因解剖 ＆ 決策正反面歸因引擎
核心目標（諗盡辦法幫實盤搵更多錢，0 額外日間 Telegram 滋擾）：
1. 漏網大牛股「四關死因解剖」（只看高流動性主流股，剔除毫子仙股與 ETF，嚴格以 T-1 前一日已知指標零未來函數歸因）：
   - 死因 ① 初篩池盲區 (GATE_1_UNIVERSE)   : 次新股不足 63 日線、或 T-1 市值／成交額未過初篩門檻
   - 死因 ② 技術濾網攔截 (GATE_2_TECH)     : T-1 偏離 20MA 過遠被判延伸等回調、未入 Stage 2、四關未夠分或開市越過首 2H +6.5% 上限
   - 死因 ③ 大市紅燈／Grok 否決 (GATE_3_VETO): Python 雷達其實已捉到上榜，但因大市破 50MA 防守或 Grok 判 VETO 未買
   - 死因 ④ 純突發跳空事件 (GATE_4_EVENT_GAP): T-1 無量價異動，開市直接跳空暴升（收購/批藥/財報賭博股，免自責・勿亂改技術濾網）
2. 已做決定（Grok BUY/SWITCH/VETO ＋ AI vs 私人實戰持倉）每日即時正反面效果與原因歸因（僅百分比，0 私隱金額或股數）
3. 滾動 10 日「最貴濾網排行榜」➔ 自動提煉【🧪 待 Antigravity 回測賺錢提案】
4. 聯動 Grok 20:30 HKT 閒時預製：輸出 daily_review.md 上 GitHub Raw 供 Grok 查漏網牛股新聞題材與同板塊未爆升接力龍頭，並從 Secret Gist 自動回收整合。
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import requests

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from analyzer import calculate_indicators, normalize_ticker_for_yf  # noqa: E402
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp  # noqa: E402
from security_audit import run_security_audit  # noqa: E402
from trade_ledger import build_price_map_from_cache, load_trades  # noqa: E402

HK_TZ = ZoneInfo("Asia/Hong_Kong")
DAILY_REVIEW_JSON_PATH = os.path.join(PROJECT_DIR, "daily_review.json")
DAILY_REVIEW_MD_PATH = os.path.join(PROJECT_DIR, "daily_review.md")

LOCAL_APPDATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "stock-radar",
)
REVIEW_HISTORY_PATH = os.path.join(LOCAL_APPDATA_DIR, "daily_review_history.jsonl")

GATE_LABELS = {
    "GATE_1_UNIVERSE": "① 初篩池盲區",
    "GATE_2_EXTENDED": "② 技術濾網：偏離20MA嫌貴等回調",
    "GATE_2_TECH_SCORE": "② 技術濾網：T-1趨勢/量比未達起爆線",
    "GATE_2_FIRST2H_CAP": "② 技術濾網：開市急升越過首2H +6.5%上限",
    "GATE_3_GROK_VETO": "③ 雷達已捉到・Grok否決/大市紅燈攔截",
    "GATE_3_RADAR_UNBOUGHT": "③ 雷達已上榜・觀察/未執行開倉",
    "GATE_4_EVENT_GAP": "④ 純突發跳空事件(免自責・勿改濾網)",
}


def _clean_public_str(text: str, max_len: int = 160) -> str:
    s = str(text or "").replace("\r", " ").replace("\n", " ").strip()
    s = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email]", s)
    s = re.sub(r"[A-Za-z]:\\[^\s]+", "[path]", s)
    return s[:max_len]


def fetch_market_top_gainers_tv(market: str, top_n: int = 5) -> list[dict]:
    """透過 TradingView Screener 抓取當日港美高流動性主流大升股（自動過濾毫子仙股、OTC 及 ETF）"""
    mkt = market.upper()
    if mkt == "HK":
        url = "https://scanner.tradingview.com/hongkong/scan"
        min_chg = 6.0
        payload = {
            "filter": [
                {"left": "market_cap_basic", "operation": "greater", "right": 10_000_000_000},
                {"left": "Value.Traded", "operation": "greater", "right": 120_000_000},
                {"left": "close", "operation": "greater", "right": 2.0},
                {"left": "change", "operation": "greater", "right": min_chg},
            ],
            "options": {"lang": "zh_TW"},
            "markets": ["hongkong"],
            "symbols": {"query": {"types": ["stock", "dr"]}},
            "columns": ["name", "description", "close", "change", "Value.Traded", "market_cap_basic", "relative_volume_10d_calc", "sector"],
            "sort": {"sortBy": "change", "sortOrder": "desc"},
            "range": [0, max(12, top_n * 3)],
        }
    else:
        url = "https://scanner.tradingview.com/america/scan"
        min_chg = 8.0
        payload = {
            "filter": [
                {"left": "market_cap_basic", "operation": "greater", "right": 2_000_000_000},
                {"left": "Value.Traded", "operation": "greater", "right": 30_000_000},
                {"left": "close", "operation": "greater", "right": 8.0},
                {"left": "change", "operation": "greater", "right": min_chg},
                {"left": "exchange", "operation": "in_range", "right": ["NASDAQ", "NYSE", "AMEX"]},
            ],
            "options": {"lang": "en"},
            "markets": ["america"],
            "symbols": {"query": {"types": ["stock", "dr"]}},
            "columns": ["name", "description", "close", "change", "Value.Traded", "market_cap_basic", "relative_volume_10d_calc", "sector"],
            "sort": {"sortBy": "change", "sortOrder": "desc"},
            "range": [0, max(12, top_n * 3)],
        }

    try:
        resp = requests.post(url, json=payload, headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
        if resp.status_code != 200:
            return []
        rows = resp.json().get("data") or []
    except Exception:
        return []

    out: list[dict] = []
    for item in rows:
        d = item.get("d") or []
        if len(d) < 6:
            continue
        raw_sym = str(d[0] or "").strip()
        if mkt == "HK":
            tk = f"{raw_sym.zfill(4)}.HK" if raw_sym.isdigit() else normalize_ticker_for_yf(raw_sym)
        else:
            if "." in raw_sym or "/" in raw_sym:
                continue
            tk = normalize_ticker_for_yf(raw_sym)
        desc = _clean_public_str(str(d[1] or tk), 40)
        if any(bad in desc.upper() for bad in ("ETF", "TRUST", "WARRANT", "BULL", "BEAR", "ACQUISITION")):
            continue
        out.append({
            "market": mkt,
            "ticker": tk,
            "name": desc,
            "close": round(float(d[2] or 0.0), 2),
            "chg_pct": round(float(d[3] or 0.0), 2),
            "turnover": float(d[4] or 0.0),
            "market_cap": float(d[5] or 0.0),
            "rvol": round(float(d[6] or 1.0), 2) if d[6] is not None else 1.0,
            "sector": _clean_public_str(str(d[7] or ""), 36) if len(d) > 7 and d[7] else "",
        })
        if len(out) >= top_n:
            break
    return out


def classify_missed_mover_root_cause(
    mover: dict,
    hist_df: pd.DataFrame | None,
    bench_close: pd.Series | None,
    digest_text: str = "",
    live_signals_text: str = "",
    decisions_history: list[dict] | None = None,
) -> dict:
    """
    以 T-1（大升前一日收市已知數據）零未來函數解剖單隻大升股為何漏網：
    回傳結構化歸因字典（含 gate_code, gate_label, detail, needs_grok_catalyst）。
    """
    tk = normalize_ticker_for_yf(str(mover.get("ticker") or ""))
    mkt = str(mover.get("market") or ("HK" if tk.endswith(".HK") else "US")).upper()
    chg_pct = float(mover.get("chg_pct") or 0.0)

    # 先檢查是否已被 Grok 評估否決或其實已在雷達榜上
    matched_dec = [
        r for r in (decisions_history or [])
        if normalize_ticker_for_yf(str(r.get("ticker") or "")) == tk
    ]
    if matched_dec:
        last_d = matched_dec[-1]
        v = str(last_d.get("verdict") or "").upper()
        rc = _clean_public_str(str(last_d.get("reason_cat") or "OTHER"), 24)
        if v == "VETO":
            return {
                **mover,
                "gate_code": "GATE_3_GROK_VETO",
                "gate_label": GATE_LABELS["GATE_3_GROK_VETO"],
                "detail": f"雷達已捕捉，但被 Grok 一票否決（原因:{rc}｜{_clean_public_str(last_d.get('note', ''), 55)}）",
                "needs_grok_catalyst": True,
            }

    cand_digest = (digest_text or "").split("[5. 我的現有持倉", 1)[0]
    pat = re.compile(rf"(?<![A-Z0-9\.\-]){re.escape(tk)}(?![A-Z0-9])")
    if pat.search(cand_digest) or pat.search(live_signals_text or ""):
        return {
            **mover,
            "gate_code": "GATE_3_RADAR_UNBOUGHT",
            "gate_label": GATE_LABELS["GATE_3_RADAR_UNBOUGHT"],
            "detail": "Python 雷達其實已納入候選池（因大市深度偏弱防守、位階偏高觀察或未落單而錯過）",
            "needs_grok_catalyst": True,
        }

    if hist_df is None or len(hist_df) < 5:
        return {
            **mover,
            "gate_code": "GATE_1_UNIVERSE",
            "gate_label": GATE_LABELS["GATE_1_UNIVERSE"],
            "detail": "歷史 K 線不足或新上市次新股，未進入常規技術掃描池",
            "needs_grok_catalyst": True,
        }

    df = hist_df.dropna(subset=["Close", "High", "Low", "Open"]).copy()
    if len(df) < 25:
        return {
            **mover,
            "gate_code": "GATE_1_UNIVERSE",
            "gate_label": GATE_LABELS["GATE_1_UNIVERSE"],
            "detail": f"上市僅 {len(df)} 個交易日（次新股不足 63 日 RS 動能歷史，如新股半新股爆發）",
            "needs_grok_catalyst": True,
        }

    t0 = df.iloc[-1]
    t_prev_df = df.iloc[:-1].copy()
    t1 = t_prev_df.iloc[-1]
    prev_c = float(t1["Close"])
    t0_open = float(t0["Open"])
    open_gap_pct = ((t0_open - prev_c) / prev_c * 100.0) if prev_c > 0 else 0.0

    ind_prev = calculate_indicators(t_prev_df)
    r1 = ind_prev.iloc[-1]
    b_mid = float(r1.get("BOLL_MID") or 0.0)
    dist20_t1 = ((prev_c - b_mid) / b_mid * 100.0) if b_mid > 0 else 0.0
    vol_ma20 = float(r1.get("VOL_MA20") or 0.0)
    rvol_t1 = (float(t1.get("Volume") or 0.0) / vol_ma20) if vol_ma20 > 0 else 1.0

    # 死因 ④：開市直接巨幅跳空（美股 >=+9% / 港股 >=+7%），且 T-1 無明顯放量先兆
    gap_thresh = 7.0 if mkt == "HK" else 9.0
    if open_gap_pct >= gap_thresh and rvol_t1 < 1.6:
        return {
            **mover,
            "open_gap_pct": round(open_gap_pct, 2),
            "dist20_t1_pct": round(dist20_t1, 2),
            "gate_code": "GATE_4_EVENT_GAP",
            "gate_label": GATE_LABELS["GATE_4_EVENT_GAP"],
            "detail": f"開市直接跳空 {open_gap_pct:+.1f}%（T-1 量比僅 {rvol_t1:.2f}x 無先兆），屬突發財報/收購/消息跳空，技術系統不應強賭",
            "needs_grok_catalyst": False,
        }

    # 檢查 T-1 成交額是否原本太冷清（初篩池盲區）
    t1_turnover = prev_c * float(t1.get("Volume") or 0.0)
    min_prev_turn = 70_000_000 if mkt == "HK" else 15_000_000
    if 0 < t1_turnover < min_prev_turn:
        return {
            **mover,
            "open_gap_pct": round(open_gap_pct, 2),
            "dist20_t1_pct": round(dist20_t1, 2),
            "gate_code": "GATE_1_UNIVERSE",
            "gate_label": GATE_LABELS["GATE_1_UNIVERSE"],
            "detail": f"T-1 成交額偏低（未入活躍初篩池），今日突發放量 {mover.get('rvol', 1.0)}x 起爆",
            "needs_grok_catalyst": True,
        }

    if mkt == "US":
        if len(t_prev_df) < 63:
            return {
                **mover,
                "open_gap_pct": round(open_gap_pct, 2),
                "dist20_t1_pct": round(dist20_t1, 2),
                "gate_code": "GATE_1_UNIVERSE",
                "gate_label": GATE_LABELS["GATE_1_UNIVERSE"],
                "detail": f"上市僅 {len(t_prev_df)} 日（未滿 63 日 RS63 計算門檻）",
                "needs_grok_catalyst": True,
            }
        if dist20_t1 > 5.0:
            return {
                **mover,
                "open_gap_pct": round(open_gap_pct, 2),
                "dist20_t1_pct": round(dist20_t1, 2),
                "gate_code": "GATE_2_EXTENDED",
                "gate_label": GATE_LABELS["GATE_2_EXTENDED"],
                "detail": f"T-1 已高於 20MA +{dist20_t1:.1f}%（超過 +5% 即食上限被判等回調），結果不回調繼續逼空大升",
                "needs_grok_catalyst": True,
            }
        if open_gap_pct >= 5.0 or chg_pct >= 9.5:
            bt_s = bench_close.iloc[:-1] if (bench_close is not None and len(bench_close) > 65) else None
            sig = evaluate_trend_rs_vcp(ind_prev, bt_s, market="US") if bt_s is not None else {"trend_ok": False}
            if not sig.get("trend_ok"):
                return {
                    **mover,
                    "open_gap_pct": round(open_gap_pct, 2),
                    "dist20_t1_pct": round(dist20_t1, 2),
                    "gate_code": "GATE_2_TECH_SCORE",
                    "gate_label": GATE_LABELS["GATE_2_TECH_SCORE"],
                    "detail": f"T-1 處於 50/200MA 下方（未入 Stage 2 上升趨勢，距 20MA {dist20_t1:+.1f}%），屬低位跌深反彈股",
                    "needs_grok_catalyst": True,
                }
            return {
                **mover,
                "open_gap_pct": round(open_gap_pct, 2),
                "dist20_t1_pct": round(dist20_t1, 2),
                "gate_code": "GATE_2_FIRST2H_CAP",
                "gate_label": GATE_LABELS["GATE_2_FIRST2H_CAP"],
                "detail": f"開市初段快速衝破首 2H +6.5% 追高上限（開市跳空 {open_gap_pct:+.1f}% ➔ 收市 +{chg_pct:.1f}%）",
                "needs_grok_catalyst": True,
            }
    else:
        if dist20_t1 > 12.0:
            return {
                **mover,
                "open_gap_pct": round(open_gap_pct, 2),
                "dist20_t1_pct": round(dist20_t1, 2),
                "gate_code": "GATE_2_EXTENDED",
                "gate_label": GATE_LABELS["GATE_2_EXTENDED"],
                "detail": f"T-1 已偏離 20MA +{dist20_t1:.1f}%（>12% 被列連升過熱觀察防接火棒），今日仍慣性衝高",
                "needs_grok_catalyst": True,
            }

    return {
        **mover,
        "open_gap_pct": round(open_gap_pct, 2),
        "dist20_t1_pct": round(dist20_t1, 2),
        "gate_code": "GATE_2_TECH_SCORE",
        "gate_label": GATE_LABELS["GATE_2_TECH_SCORE"],
        "detail": f"T-1 尚未觸發起爆條件（T-1 距 20MA {dist20_t1:+.1f}%、量比 {rvol_t1:.2f}x），今日首日放量啟動（可留意回踩二次上車）",
        "needs_grok_catalyst": True,
    }


def evaluate_daily_decisions_and_holdings(
    decisions: list[dict],
    trades: list[dict],
    price_map: dict[str, float],
    item_map: dict[str, dict] | None = None,
) -> dict:
    """
    即時檢討近 10 日內每一筆 Grok 建議（BUY/SWITCH/VETO）與實戰持倉（AI vs PERSONAL）的正反面效果與背後原因。
    全程只輸出百分比與技術/事件原因，絕不輸出任何個人金額或股數。
    """
    imap = item_map or {}
    decision_reviews: list[dict] = []

    for rec in decisions[-15:]:
        tk = normalize_ticker_for_yf(str(rec.get("ticker") or ""))
        v = str(rec.get("verdict") or "WAIT").upper()
        if v not in ("BUY", "SWITCH", "VETO"):
            continue
        try:
            ref_px = float(rec.get("price") or 0.0)
        except (TypeError, ValueError):
            continue
        cur_px = float(price_map.get(tk) or 0.0)
        if ref_px <= 0 or cur_px <= 0:
            continue
        ret_pct = round((cur_px - ref_px) / ref_px * 100.0, 2)
        rc = _clean_public_str(str(rec.get("reason_cat") or "OTHER"), 24)
        it = imap.get(tk) or {}
        rvol_now = float(it.get("rvol") or 1.0)
        b_mid = float(it.get("boll_mid") or 0.0)
        above_20 = (cur_px >= b_mid) if b_mid > 0 else (ret_pct >= 0)

        if v in ("BUY", "SWITCH"):
            if ret_pct >= 1.5:
                effect = "POSITIVE"
                why = f"✅ 正面獲利 ({ret_pct:+.2f}%)：{'企穩20MA且量能配合' if above_20 else '短線反彈兌現'}（量比 {rvol_now:.2f}x）"
            elif ret_pct <= -1.5:
                effect = "ADVERSE"
                why = f"⚠️ 反面受壓 ({ret_pct:+.2f}%)：{'跌穿20MA受大市或回吐拖累' if not above_20 else '突破後縮量震盪洗盤'}，嚴守 OCO 止損"
            else:
                effect = "NEUTRAL"
                why = f"⚪ 持平整固 ({ret_pct:+.2f}%)：剛建倉於成本區窄幅蓄勢"
        else:  # VETO（誠實三分類：僅實質大跌 <= -5% 才計真避大雷，不將橫行悶股充作避雷）
            if ret_pct <= -5.0:
                effect = "POSITIVE"
                why = f"🛡️ 真避大雷 (否決後大跌 {ret_pct:+.2f}%)：因 {rc} 否決，成功減少買入大跌股"
            elif ret_pct >= 5.0:
                effect = "ADVERSE"
                why = f"😭 疑似錯殺 (否決後升 {ret_pct:+.2f}%)：雖因 {rc} 否決，但個股強勢走高（檢討 {rc} 是否過緊）"
            else:
                effect = "NEUTRAL"
                why = f"😐 普通橫行／未見大雷 (否決後 {ret_pct:+.2f}%)：非大跌股，僅省機會成本（原因:{rc}）"

        decision_reviews.append({
            "date": str(rec.get("date") or str(rec.get("ts") or "")[:10]),
            "ticker": tk,
            "verdict": v,
            "reason_cat": rc,
            "eval_price": round(ref_px, 2),
            "current_price": round(cur_px, 2),
            "ret_pct": ret_pct,
            "effect": effect,
            "attribution": why,
        })

    holding_reviews: list[dict] = []
    for tr in trades:
        if tr.get("status") != "OPEN":
            continue
        tk = normalize_ticker_for_yf(str(tr.get("ticker") or ""))
        src = str(tr.get("source") or "AI").upper()
        e_px = float(tr.get("entry_price") or 0.0)
        cur_px = float(price_map.get(tk) or 0.0)
        if e_px <= 0 or cur_px <= 0:
            continue
        ret_pct = round((cur_px - e_px) / e_px * 100.0, 2)
        it = imap.get(tk) or {}
        b_mid = float(it.get("boll_mid") or 0.0)
        r1 = float(it.get("res1_price") or 0.0)
        rvol = float(it.get("rvol") or 1.0)

        if ret_pct >= 10.0 and (b_mid <= 0 or cur_px >= b_mid):
            tp_hint = "🚀 浮盈強勢 (>=+10% 企穩20MA)：可考慮將富途 OCO 止賺上調一級捉大浪，並將止損推至成本+5%鎖利防回吐"
        elif r1 > 0 and 0 <= (r1 - cur_px) / cur_px * 100.0 <= 2.5:
            tp_hint = f"🎯 逼近第一阻力 ({r1})：若放量突破可上調止賺，若縮量受阻維持原 OCO 鎖利"
        else:
            tp_hint = "🛡️ 結構正常：維持現有富途 OCO 止盈止損保護"

        holding_reviews.append({
            "ticker": tk,
            "name": _clean_public_str(str(tr.get("name") or tk), 28),
            "source": src,
            "ret_pct": ret_pct,
            "tp_adjustment_hint": tp_hint,
        })

    return {
        "decision_reviews": decision_reviews,
        "holding_reviews": holding_reviews,
    }


def synthesize_alpha_hypothesis(missed_movers: list[dict], decision_reviews: list[dict], gate_counts_10d: dict[str, int]) -> str:
    """根據滾動 10 日漏網死因統計與 Grok 否決表現，自動提煉最高價值的下一條回測賺錢提案"""
    adverse_regime_vetoes = [
        d for d in decision_reviews
        if d.get("verdict") == "VETO" and d.get("effect") == "ADVERSE" and "REGIME" in str(d.get("reason_cat") or "").upper()
    ]
    if adverse_regime_vetoes:
        tks = "、".join(d["ticker"] for d in adverse_regime_vetoes[:3])
        return (
            f"🧪 【回測提案 #1：港美強勢起爆股於大市破 50MA 時之豁免半注機制】"
            f"近期 {tks} 被大市紅燈 (REGIME) 否決後仍逆市走強；建議於 backtest/ 驗證「當個股量比 >=2.0x 且行業共振時，大市破 50MA 改允許 0.25%~0.5% 輕倉試單」能否提升總回報。"
        )

    non_gap_counts = {k: int(v) for k, v in (gate_counts_10d or {}).items() if k != "GATE_4_EVENT_GAP" and int(v) > 0}
    if non_gap_counts:
        top_gate = max(non_gap_counts.items(), key=lambda kv: kv[1])[0]
        cnt = non_gap_counts[top_gate]
        if top_gate == "GATE_2_EXTENDED":
            return (
                f"🧪 【回測提案：強勢逼空股 10 日線二波上車機制（近10日累計 {cnt} 隻漏網）】"
                f"多隻大牛股因 T-1 偏離 20MA >+5% 被判等回調而一路不回頭；可於 backtest/ 測試「RS Top 5 超強股改以緊貼 10MA (<=3%) 作二波買點」之勝率與回撤。"
            )
        if top_gate == "GATE_2_FIRST2H_CAP":
            return (
                f"🧪 【回測提案：美股首 2H 強板塊共振股放寬升幅上限至 +8.5%（近10日累計 {cnt} 隻漏網）】"
                f"部分真龍頭開市 15 分鐘已升 +6.6%~+8.5% 被現有 6.5% 上限攔截；可於 us_intraday_backtest.py 實證「僅對同業 >=5 隻共振之 Tier A 股放寬至 +8.5%」的期望值。"
            )
        if top_gate == "GATE_3_GROK_VETO":
            return (
                f"🧪 【回測提案：精細化 Grok 一票否決條件（近10日累計 {cnt} 隻被攔截後大升）】"
                f"檢視被否決後仍大升之標的，區分「真抽水配股（必否決）」與「純大市偏弱（可半注參與）」以釋放更多實戰利潤。"
            )
        if top_gate == "GATE_1_UNIVERSE":
            return (
                f"🧪 【回測提案：次新股／中小型突發放量股獨立觀察通道（近10日累計 {cnt} 隻漏網）】"
                f"部分大升股因上市未滿 63 日或前一日成交較靜未入池；可評估新增「上市 20~62 日＋單日成交 >=2億 HKD / $40M USD 突破股」輕倉通道。"
            )

    if missed_movers:
        return "🧪 【回測提案：持續累積 5~10 個交易日漏網牛股樣本】系統正每日自動記錄死因分佈，滿 5 日後將自動鎖定最高勝率之濾網放寬方向。"
    return "✅ 今日無明顯非跳空漏網漏洞，現有雙軌選股與富途動態 OCO 紀律運作理想。"


def load_existing_daily_review(path: str = DAILY_REVIEW_JSON_PATH) -> dict:
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def build_daily_review_report(
    base_dir: str = PROJECT_DIR,
    fetch_live: bool = True,
    now_dt: datetime | None = None,
    history_path: str = REVIEW_HISTORY_PATH,
) -> dict:
    """執行每日 17:15 HKT 閒時復盤：解剖漏網牛股死因 ＋ 檢討已做決定正反面效果 ＋ 合併 Grok 閒時題材接力筆記"""
    import daily_scanner as ds
    from grok_bridge import load_grok_decisions_history, load_macro_events_cache

    ref_dt = now_dt or datetime.now(HK_TZ)
    now_str = ref_dt.strftime("%Y-%m-%d %H:%M HKT")
    today_s = ref_dt.strftime("%Y-%m-%d")

    cache_p = os.path.join(base_dir, "scan_cache.json")
    cache_data: dict = {}
    if os.path.exists(cache_p):
        try:
            with open(cache_p, "r", encoding="utf-8") as f:
                cache_data = json.load(f)
        except Exception:
            cache_data = {}

    price_map = build_price_map_from_cache(cache_data)
    item_map: dict[str, dict] = {}
    for sec_k in ("US", "HK", "WEEKLY_US", "WEEKLY_HK"):
        for it in (cache_data.get(sec_k, {}).get("all_items") or cache_data.get(sec_k, {}).get("items") or []):
            tk = normalize_ticker_for_yf(str(it.get("ticker") or ""))
            if tk and tk not in item_map:
                item_map[tk] = it
    for tk, it in (cache_data.get("CUSTOM") or {}).items():
        ntk = normalize_ticker_for_yf(tk)
        if ntk and isinstance(it, dict) and ntk not in item_map:
            item_map[ntk] = it

    digest_txt = ""
    dp = os.path.join(base_dir, "ai_digest.txt")
    if os.path.exists(dp):
        with open(dp, "r", encoding="utf-8", errors="ignore") as f:
            digest_txt = f.read()

    live_sig_txt = ""
    lp = os.path.join(base_dir, "live_signals.txt")
    if os.path.exists(lp):
        with open(lp, "r", encoding="utf-8", errors="ignore") as f:
            live_sig_txt = f.read()

    decisions_hist = load_grok_decisions_history()
    ledger_p = os.path.join(base_dir, "trades_ledger.csv")
    trades = load_trades(ledger_p) if os.path.exists(ledger_p) else []

    held_set = {normalize_ticker_for_yf(x) for x in (ds.MY_HOLDINGS_US + ds.MY_HOLDINGS_HK)}
    for tr in trades:
        if tr.get("status") == "OPEN":
            held_set.add(normalize_ticker_for_yf(tr["ticker"]))

    missed_movers: list[dict] = []
    if fetch_live:
        import yfinance as yf

        bench_map: dict[str, pd.Series] = {}
        for mkt, b_tk in (("HK", "2800.HK"), ("US", "SPY")):
            try:
                bdf = yf.download(b_tk, period="6mo", interval="1d", progress=False, auto_adjust=False)
                if bdf is not None and not bdf.empty:
                    if isinstance(bdf.columns, pd.MultiIndex):
                        bdf.columns = bdf.columns.get_level_values(0)
                    bench_map[mkt] = bdf["Close"].dropna()
            except Exception:
                pass

        for mkt in ("HK", "US"):
            raw_gainers = fetch_market_top_gainers_tv(mkt, top_n=4)
            picked_mkt = 0
            for g in raw_gainers:
                tk = g["ticker"]
                if tk in held_set:
                    continue
                hist_df = None
                try:
                    hdf = yf.download(tk, period="6mo", interval="1d", progress=False, auto_adjust=False)
                    if hdf is not None and not hdf.empty:
                        if isinstance(hdf.columns, pd.MultiIndex):
                            hdf.columns = hdf.columns.get_level_values(0)
                        hist_df = hdf
                except Exception:
                    hist_df = None

                analyzed = classify_missed_mover_root_cause(
                    g,
                    hist_df=hist_df,
                    bench_close=bench_map.get(mkt),
                    digest_text=digest_txt,
                    live_signals_text=live_sig_txt,
                    decisions_history=decisions_hist,
                )
                missed_movers.append(analyzed)
                picked_mkt += 1
                if picked_mkt >= 3:
                    break

    # 若離線模式則保留上次漏網清單以便重繪面板
    prev_rep = load_existing_daily_review(os.path.join(base_dir, "daily_review.json"))
    if not missed_movers and prev_rep.get("missed_movers"):
        missed_movers = prev_rep["missed_movers"]

    # 為待檢討的 Grok 決策補齊最新現價（若不在 scan_cache 內且允許連網）
    if fetch_live:
        import yfinance as yf

        missing_px_tks = {
            normalize_ticker_for_yf(str(r.get("ticker") or ""))
            for r in decisions_hist[-15:]
            if r.get("ticker")
        } | {
            normalize_ticker_for_yf(str(t.get("ticker") or ""))
            for t in trades
            if t.get("status") == "OPEN"
        }
        for tk in missing_px_tks:
            if tk and (tk not in price_map or price_map[tk] <= 0):
                try:
                    qdf = yf.download(tk, period="5d", interval="1d", progress=False, auto_adjust=False)
                    if qdf is not None and not qdf.empty:
                        if isinstance(qdf.columns, pd.MultiIndex):
                            qdf.columns = qdf.columns.get_level_values(0)
                        price_map[tk] = float(qdf["Close"].dropna().iloc[-1])
                except Exception:
                    pass

    outcome_bundle = evaluate_daily_decisions_and_holdings(
        decisions=decisions_hist,
        trades=trades,
        price_map=price_map,
        item_map=item_map,
    )
    gate_counts_10d = _append_and_tally_history(today_s, missed_movers, history_path=history_path)
    hypothesis = synthesize_alpha_hypothesis(missed_movers, outcome_bundle["decision_reviews"], gate_counts_10d)

    # 讀取 Grok 20:30 閒時寫回 Secret Gist (macro_events.json -> missed_catalysts) 的題材催化與同板塊接力建議
    # 若某標的亦出現於今日 Python 第二節漏網死因表，統一以第二節權威 gate_label 對齊，杜絕二／三節歸因口徑矛盾
    mm_gate_by_tk = {
        str(m.get("ticker") or "").strip().upper(): str(m.get("gate_label") or "").strip()
        for m in missed_movers
        if m.get("ticker") and m.get("gate_label")
    }
    macro_cache = load_macro_events_cache(os.path.join(base_dir, "macro_events.json"))
    raw_catalysts = [
        _clean_public_str(x, 180)
        for x in (macro_cache.get("missed_catalysts") or prev_rep.get("grok_missed_catalysts") or [])
        if str(x).strip()
    ][:5]
    grok_catalysts: list[str] = []
    _skip_tokens = {"MISSED", "HK", "US", "BUY", "VETO", "WAIT", "CLEAN", "REGIME"}
    for line in raw_catalysts:
        reconciled = line
        m_hk = re.search(r"\b(\d{4,5}\.HK)\b", line, re.IGNORECASE)
        tk_u = ""
        if m_hk:
            raw_hk = m_hk.group(1).upper()
            tk_u = f"{(raw_hk[:-3].lstrip('0') or '0').zfill(4)}.HK"
        else:
            for cand in re.findall(r"\b([A-Z]{1,6}(?:-[A-Z])?)\b", line):
                if cand in mm_gate_by_tk and cand not in _skip_tokens:
                    tk_u = cand
                    break
        auth_gate = mm_gate_by_tk.get(tk_u) if tk_u else ""
        if auth_gate:
            reconciled = re.sub(r"[①②③④][^；|]+", auth_gate, reconciled, count=1)
        grok_catalysts.append(reconciled)

    grok_query_targets = [
        f"{m['ticker']}({m['name']} {m['chg_pct']:+.1f}%｜{m['gate_label']})"
        for m in missed_movers
        if m.get("needs_grok_catalyst", True)
    ][:3]

    report = {
        "reviewed_at": now_str,
        "review_date": today_s,
        "missed_movers": missed_movers,
        "grok_query_targets": grok_query_targets,
        "grok_missed_catalysts": grok_catalysts,
        "decision_reviews": outcome_bundle["decision_reviews"],
        "holding_reviews": outcome_bundle["holding_reviews"],
        "gate_counts_10d": gate_counts_10d,
        "alpha_hypothesis": hypothesis,
    }

    json_out = os.path.join(base_dir, "daily_review.json")
    md_out = os.path.join(base_dir, "daily_review.md")
    try:
        with open(json_out, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        with open(md_out, "w", encoding="utf-8") as f:
            f.write(render_daily_review_markdown(report))
    except Exception as exc:
        print(f"[WARN] 寫入 daily_review 報告失敗：{exc}")

    return report


def _append_and_tally_history(today_s: str, missed_movers: list[dict], history_path: str = REVIEW_HISTORY_PATH) -> dict[str, int]:
    """於倉庫外本機記錄每日死因計數（滾動保留近 10 日），回傳近 10 日各死因累計次數"""
    existing: list[dict] = []
    if history_path and os.path.exists(history_path):
        try:
            with open(history_path, "r", encoding="utf-8") as f:
                for ln in f:
                    if ln.strip():
                        obj = json.loads(ln)
                        if isinstance(obj, dict) and obj.get("date") != today_s:
                            existing.append(obj)
        except Exception:
            existing = []

    day_counts = dict(Counter(str(m.get("gate_code") or "OTHER") for m in missed_movers))
    top_movers_slim = [
        {
            "market": str(m.get("market") or "").upper(),
            "ticker": str(m.get("ticker") or "").strip(),
            "name": str(m.get("name") or "").strip()[:20],
            "chg_pct": round(float(m.get("chg_pct") or 0.0), 2),
            "gate_code": str(m.get("gate_code") or "OTHER"),
            "gate_label": str(m.get("gate_label") or GATE_LABELS.get(str(m.get("gate_code") or "OTHER"), "其他")),
        }
        for m in sorted(missed_movers, key=lambda x: abs(float(x.get("chg_pct") or 0.0)), reverse=True)[:6]
        if m.get("ticker")
    ]
    existing.append({"date": today_s, "counts": day_counts, "top_movers": top_movers_slim})
    existing = existing[-10:]

    if history_path:
        try:
            os.makedirs(os.path.dirname(history_path), exist_ok=True)
            with open(history_path, "w", encoding="utf-8") as f:
                for row in existing:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            pass

    agg: Counter = Counter()
    for row in existing:
        for k, v in (row.get("counts") or {}).items():
            agg[k] += int(v)
    return dict(agg)


def summarize_weekly_missed_movers(
    base_dir: str = PROJECT_DIR,
    history_path: str = REVIEW_HISTORY_PATH,
    lookback_days: int = 7,
    now_dt: datetime | None = None,
) -> dict:
    """彙總過去 N 日漏網大升股死因分佈、Top 5 代表股與反思優化提案（0-Token 純公開安全資料）"""
    from datetime import timedelta

    ref_dt = now_dt or datetime.now(HK_TZ)
    cutoff = (ref_dt - timedelta(days=lookback_days)).strftime("%Y-%m-%d")

    gate_counts: Counter = Counter()
    days_seen: set[str] = set()
    movers_pool: list[dict] = []
    seen_mover_keys: set[tuple[str, str]] = set()

    def _add_mover(dt_s: str, m: dict) -> None:
        tk = str(m.get("ticker") or "").strip()
        if not tk:
            return
        k = (dt_s, tk.upper())
        if k in seen_mover_keys:
            return
        seen_mover_keys.add(k)
        gc = str(m.get("gate_code") or "OTHER")
        movers_pool.append(
            {
                "date": dt_s,
                "market": str(m.get("market") or "").upper(),
                "ticker": tk,
                "name": str(m.get("name") or tk).strip()[:20],
                "chg_pct": round(float(m.get("chg_pct") or 0.0), 2),
                "gate_code": gc,
                "gate_label": str(m.get("gate_label") or GATE_LABELS.get(gc, "其他")),
            }
        )

    if history_path and os.path.exists(history_path):
        try:
            with open(history_path, "r", encoding="utf-8") as f:
                for ln in f:
                    if not ln.strip():
                        continue
                    row = json.loads(ln)
                    if not isinstance(row, dict):
                        continue
                    dt_s = str(row.get("date") or "")[:10]
                    if not dt_s or dt_s < cutoff:
                        continue
                    days_seen.add(dt_s)
                    for k, v in (row.get("counts") or {}).items():
                        gate_counts[str(k)] += int(v or 0)
                    for mv in row.get("top_movers") or []:
                        if isinstance(mv, dict):
                            _add_mover(dt_s, mv)
        except Exception:
            pass

    rep = load_existing_daily_review(os.path.join(base_dir, "daily_review.json")) or {}
    rep_date = str(rep.get("reviewed_at") or "")[:10]
    rep_mm = rep.get("missed_movers") or []
    if rep_mm and (not rep_date or rep_date >= cutoff):
        use_dt = rep_date or ref_dt.strftime("%Y-%m-%d")
        for mv in rep_mm:
            if isinstance(mv, dict):
                _add_mover(use_dt, mv)
        if not gate_counts:
            days_seen.add(use_dt)
            for mv in rep_mm:
                if isinstance(mv, dict):
                    gate_counts[str(mv.get("gate_code") or "OTHER")] += 1

    total_missed = sum(gate_counts.values())
    cause_breakdown = [
        {
            "gate_code": gc,
            "gate_label": GATE_LABELS.get(gc, gc),
            "count": int(cnt),
            "share_pct": round(cnt / total_missed * 100.0, 1) if total_missed > 0 else 0.0,
        }
        for gc, cnt in gate_counts.most_common()
    ]
    top_movers = sorted(movers_pool, key=lambda x: x["chg_pct"], reverse=True)[:5]

    alpha_hypothesis = str(rep.get("alpha_hypothesis") or "").strip()
    if not alpha_hypothesis and cause_breakdown:
        alpha_hypothesis = synthesize_alpha_hypothesis(top_movers, [], dict(gate_counts))

    sorted_days = sorted(days_seen)
    date_range = f"{sorted_days[0]}..{sorted_days[-1]}" if sorted_days else ""
    if total_missed > 0 and cause_breakdown:
        top_c = cause_breakdown[0]
        summary_line = (
            f"近 {len(sorted_days) or 1} 交易日累計 {total_missed} 隻漏網大升股｜"
            f"頭號死因：{top_c['gate_label']} ({top_c['count']} 隻 / {top_c['share_pct']:.0f}%)"
        )
    else:
        summary_line = f"近 {lookback_days} 日暫無漏網大升股統計紀錄。"

    return {
        "window_days": lookback_days,
        "days_covered": len(sorted_days),
        "date_range": date_range,
        "total_missed": total_missed,
        "cause_breakdown": cause_breakdown,
        "top_movers": top_movers,
        "alpha_hypothesis": alpha_hypothesis,
        "summary_line": summary_line,
    }


def render_daily_review_markdown(report: dict) -> str:
    """輸出供本機、Antigravity 及 Grok 20:30 閒時讀取的 Markdown 復盤報告（全脫敏公開資訊）"""
    lines = [
        f"# 🧠 Stock-Radar 每日閒時復盤・漏網牛股死因 ＆ 決策歸因報告",
        f"- **復盤時間：** `{report.get('reviewed_at', '-')}`",
        f"- **最高價值優化提案：** {report.get('alpha_hypothesis', '-')}",
        "",
        "## 一、待 Grok 20:30 閒時補查新聞題材與同板塊接力名單 (`[GROK_2030_MISSED_TARGETS]`)",
    ]
    targets = report.get("grok_query_targets") or []
    if targets:
        for t in targets:
            lines.append(f"- {t}")
    else:
        lines.append("- 今日無非跳空漏網強勢股需補查新聞。")

    lines.extend(["", "## 二、今日港美漏網大升股「四關死因解剖」（T-1 零未來函數）"])
    mm = report.get("missed_movers") or []
    if not mm:
        lines.append("- 今日暫無符合主流流動性門檻之漏網暴升股。")
    else:
        for m in mm:
            lines.append(
                f"- **[{m.get('market')}] `{m.get('ticker')}` ({m.get('name')})** 收 `{m.get('close')}` (**`{float(m.get('chg_pct') or 0):+.2f}%`**)｜"
                f"**{m.get('gate_label')}** ➔ {m.get('detail')}"
            )

    lines.extend(["", "## 三、Grok 20:30 閒時新聞催化劑 ＆ 同板塊未爆升接力龍頭"])
    cats = report.get("grok_missed_catalysts") or []
    if cats:
        for c in cats:
            lines.append(f"- {c}")
    else:
        lines.append("- 待今晚 20:30 HKT Grok 閒時 Routine 自動查證新聞催化並寫回 Secret Gist。")

    lines.extend(["", "## 四、近期建議（BUY / VETO）與持倉動態止賺檢討（僅百分比）"])
    drs = report.get("decision_reviews") or []
    if drs:
        for d in drs:
            lines.append(
                f"- `[{d['date']}]` **{d['ticker']}** (`{d['verdict']}` @ `{d['eval_price']}` ➔ 現 `{d['current_price']}`)：{d['attribution']}"
            )
    else:
        lines.append("- 尚無已結算或進行中之 Grok 候選決策紀錄。")

    hrs = report.get("holding_reviews") or []
    if hrs:
        lines.extend(["", "### 現有持倉動態止賺／保護位巡檢提示"])
        for h in hrs:
            src_lbl = "🤖AI" if h["source"] == "AI" else "👤私人"
            lines.append(f"- **[{src_lbl}] `{h['ticker']}` ({h['name']})** 帳面 `{h['ret_pct']:+.2f}%` ➔ {h['tp_adjustment_hint']}")

    return "\n".join(lines).strip() + "\n"


def render_daily_review_panel_html(report: dict | None = None) -> str:
    """生成嵌入 radar_template.html #review-panel 的互動復盤面板 HTML"""
    rep = report if (report and isinstance(report, dict)) else load_existing_daily_review()
    if not rep:
        return "<div style='color:#8b949e; font-size:0.82rem;'>尚未產生每日復盤報告（逢交易日 17:15 HKT 自動靜默執行，或本機執行 <code>python daily_review.py</code>）。</div>"

    rev_at = html.escape(str(rep.get("reviewed_at") or "-"))
    hyp = html.escape(str(rep.get("alpha_hypothesis") or ""))

    mm_rows = []
    for m in (rep.get("missed_movers") or []):
        tk = html.escape(str(m.get("ticker") or ""))
        nm = html.escape(str(m.get("name") or ""))
        mkt = html.escape(str(m.get("market") or ""))
        chg = float(m.get("chg_pct") or 0.0)
        gl = html.escape(str(m.get("gate_label") or ""))
        dtl = html.escape(str(m.get("detail") or ""))
        mm_rows.append(
            f"<li style='margin-bottom:6px;'>"
            f"<span class='badge badge-opp'>{mkt}</span> <b style='color:#f0f6fc;'>{tk}</b> ({nm}) "
            f"<span class='pos' style='font-weight:700;'>{chg:+.2f}%</span> ｜ "
            f"<span style='color:#79c0ff; font-weight:600;'>{gl}</span>：{dtl}</li>"
        )
    mm_html = (
        f"<ul style='margin:5px 0 10px 18px; padding:0; color:#c9d1d9; font-size:0.8rem;'>{''.join(mm_rows)}</ul>"
        if mm_rows
        else "<div style='color:#8b949e; font-size:0.8rem; margin-bottom:10px;'>今日無符合主流門檻之漏網暴升股。</div>"
    )

    cat_rows = [
        f"<li style='margin-bottom:4px;'>💡 {html.escape(str(c))}</li>"
        for c in (rep.get("grok_missed_catalysts") or [])
    ]
    cat_html = (
        f"<ul style='margin:5px 0 10px 18px; padding:0; color:#3fb950; font-size:0.8rem;'>{''.join(cat_rows)}</ul>"
        if cat_rows
        else "<div style='color:#8b949e; font-size:0.79rem; margin-bottom:10px;'>待 20:30 HKT Grok 閒時查證爆升新聞題材與同板塊未升接力股後自動填入。</div>"
    )

    dec_rows = []
    for d in (rep.get("decision_reviews") or []):
        dec_rows.append(
            f"<li style='margin-bottom:4px;'>"
            f"<code>{html.escape(str(d.get('date')))}</code> <b style='color:#f0f6fc;'>{html.escape(str(d.get('ticker')))}</b> "
            f"[{html.escape(str(d.get('verdict')))}]：{html.escape(str(d.get('attribution')))}</li>"
        )
    dec_html = (
        f"<ul style='margin:5px 0 8px 18px; padding:0; color:#c9d1d9; font-size:0.8rem;'>{''.join(dec_rows)}</ul>"
        if dec_rows
        else "<div style='color:#8b949e; font-size:0.79rem;'>尚無近期 Grok 決策歸因紀錄。</div>"
    )

    return (
        f"<div style='padding:8px 11px; margin-bottom:10px; background:rgba(56,139,253,0.12); border:1px solid #388bfd; border-radius:8px; color:#c9d1d9; font-size:0.81rem;'>"
        f"<b>{hyp}</b> <span style='color:#8b949e; font-size:0.75rem;'>（更新：{rev_at}）</span></div>"
        f"<div style='font-size:0.81rem; color:#f0883e; font-weight:700;'>🔍 今日港美漏網大升股「四關死因解剖」（T-1 零未來函數）</div>"
        f"{mm_html}"
        f"<div style='font-size:0.81rem; color:#3fb950; font-weight:700;'>🔗 Grok 20:30 閒時題材拆解 ＆ 同板塊接力機會</div>"
        f"{cat_html}"
        f"<div style='font-size:0.81rem; color:#79c0ff; font-weight:700;'>⚖️ 近期建議（BUY / VETO）正反面效果歸因</div>"
        f"{dec_html}"
    )


def build_morning_review_brief_lines(base_dir: str = PROJECT_DIR) -> list[str]:
    """提供 2~3 行精簡復盤結論嵌入 05:30 HKT 晨間早報（0 額外日間推播）"""
    rep = load_existing_daily_review(os.path.join(base_dir, "daily_review.json"))
    if not rep:
        return []
    out = ["", "🧠 【昨日復盤精華 ＆ 題材接力】"]
    mm = rep.get("missed_movers") or []
    if mm:
        top_mm = "、".join(f"{m['ticker']}({m['chg_pct']:+.1f}%·{m['gate_label'][:6]})" for m in mm[:3])
        out.append(f"• 漏網歸因：{top_mm}")
    cats = rep.get("grok_missed_catalysts") or []
    if cats:
        out.append(f"• 題材接力：{cats[0][:110]}")
    elif rep.get("alpha_hypothesis"):
        out.append(f"• 優化焦點：{str(rep['alpha_hypothesis'])[:110]}")
    return out if len(out) > 2 else []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stock-Radar 方案 B：每日 17:15 HKT 閒時自動復盤與漏網牛股死因解剖")
    parser.add_argument("--offline", action="store_true", help="離線重繪模式（不呼叫外部行情 API）")
    parser.add_argument("--rebuild-html", action="store_true", help="復盤後同步更新本機 index.html")
    parser.add_argument("--auto-sync", action="store_true", help="復盤後自動檢查私隱並同步 daily_review.md / index.html 上 GitHub（供 20:30 Grok 閒時讀取）")
    args = parser.parse_args(argv)

    rep = build_daily_review_report(base_dir=PROJECT_DIR, fetch_live=not args.offline)
    print(render_daily_review_markdown(rep))

    if args.rebuild_html or args.auto_sync:
        import daily_scanner as ds

        cache_data = ds.load_cache()
        sec_rep = run_security_audit(PROJECT_DIR)
        ds.generate_html_report(cache_data, sec_rep)

    if args.auto_sync:
        sec_check = run_security_audit(PROJECT_DIR)
        if int(sec_check.get("total_findings") or 0) != 0:
            print("[ERROR] 安全審查未通過，中止自動上傳！")
            return 1
        from grok_bridge import _load_local_secret, sync_repo_to_github_api

        if _load_local_secret("GITHUB_PAT"):
            res = sync_repo_to_github_api(commit_msg=f"Auto daily idle post-mortem review ({rep.get('review_date')})")
            print("[DAILY_REVIEW_SYNC]", res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
