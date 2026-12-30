# -*- coding: utf-8 -*-
"""
us_open_hunter.py - 美股開市首兩小時（09:30–11:30 ET / 冬令 22:30–00:30 HKT）5 日波段獵手
依據 502 隻美股近 60 日 15m 實測結論（PF 1.20–1.33, 勝率 55%–56.6%）：
1. 僅於美股開市首兩小時（09:30–11:30 ET，自動適應冬夏令）偵測放量初段突破
2. 條件：股價 >= $10、市值 >= $20億、升幅 +2%~+15%、RVOL >= 2.5x（可調）、成交額 >= $1,000萬、VWAP 乖離 0%~3.5%
3. 自動排除已持有倉位、核心 ETF 與未來 7 日內有財報之標的（防財報跳空雷）
4. 每日限推播最強前 2 隻至 Telegram，直接給出富途 Limit / Stop-Limit（5日波段 SL -7% / TP +10%~+15%）參數
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, time as dt_time
from zoneinfo import ZoneInfo

import requests

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

import daily_scanner as ds  # noqa: E402
from analyzer import normalize_ticker_for_yf  # noqa: E402
from hk_intraday_radar import DEFAULT_EQUITY_HKD, _post_telegram_message  # noqa: E402
from local_advisor import CORE_ETF_TICKERS, USD_TO_HKD, fetch_upcoming_earnings_days  # noqa: E402
from grok_bridge import load_portfolio_state, push_to_grok_webhook, write_and_sync_live_signals  # noqa: E402

US_TZ = ZoneInfo("America/New_York")
HK_TZ = ZoneInfo("Asia/Hong_Kong")

MIN_PRICE_USD = 10.0
MIN_MARKET_CAP_USD = 2_000_000_000
MIN_CHG_PCT = 2.0
MAX_CHG_PCT = 6.5          # 60d 15m 回測實證：+2%~+6.5% 勝率 59%~62% (+1.25%/筆)；>6.5% 追高勝率跌至 30%~41%
DEFAULT_MIN_RVOL = 2.0
MAX_CLIMAX_RVOL = 5.5      # 過濾 >5.5x 開盤天量見頂衰竭陷阱（回測 >5x 勝率跌至 46%）
TIER_A_MIN_RVOL = 2.5      # 甜點區 2.5x~5.5x 配 10% 標準波段倉，2.0x~2.49x 配 5% 半倉
MIN_TURNOVER_USD = 15_000_000
MAX_VWAP_DIFF_PCT = 1.8    # 緊貼 VWAP (0%~1.8%) 勝率 55%~58%，>1.8% 期望值轉負
OPEN_SETTLE_MINUTES = 15   # 開市首 15 分鐘（09:30-09:44 ET）觀察洗盤，09:45 ET 起正式觸發

MIN_RESONANT_INDUSTRY_PEERS = 3
MIN_RESONANT_SECTOR_PEERS = 10
PREMARKET_RADAR_START = dt_time(9, 0)
PREMARKET_RADAR_END = dt_time(9, 29)

STOP_LOSS_PCT = 7.0
STOP_LIMIT_BUFFER_PCT = 0.5
TP1_PCT = 10.0
TP2_PCT = 15.0
HOLD_TRADING_DAYS = 5
DEFAULT_MAX_DAILY_ALERTS = 3  # 擴闊至最多 3 隻交 Grok 做新聞排雷／汰弱留強，避免否決 1 隻後無股可揀
EARNINGS_AVOID_DAYS = 7

SLEEP_CUTOFF_HKT = dt_time(23, 45)  # 配合 00:00 睡覺作息，23:45 HKT 準時截龍靜音
SLEEP_WAKE_HKT = dt_time(5, 30)     # 00:00-05:29 HKT 靜音免打擾

US_HUNTER_STATE_PATH = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "stock-radar",
    "us_hunter_alert_state.json",
)


def _load_hunter_day_state(et_day: str, state_path: str | None) -> dict:
    """讀取當日跨視窗共用推播狀態鎖（防背景排程與桌面黑框重複發送相同 Telegram 訊號）"""
    base = {"et_day": et_day, "premarket_sent": False, "sent_tickers": []}
    if not state_path or not os.path.exists(state_path):
        return base
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("et_day") == et_day:
            base["premarket_sent"] = bool(data.get("premarket_sent"))
            raw_tks = data.get("sent_tickers") or []
            if isinstance(raw_tks, list):
                base["sent_tickers"] = [str(x) for x in raw_tks if str(x).strip()]
    except Exception:
        pass
    return base


def _save_hunter_day_state(et_day: str, premarket_sent: bool, sent_tickers: set[str], state_path: str | None) -> None:
    """以原子寫入保存當日已推播紀錄至本機狀態檔"""
    if not state_path:
        return
    payload = {
        "et_day": et_day,
        "premarket_sent": bool(premarket_sent),
        "sent_tickers": sorted(sent_tickers),
        "updated_at": datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M:%S HKT"),
    }
    try:
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
        tmp_path = f"{state_path}.{os.getpid()}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, state_path)
    except Exception as exc:
        print(f"[WARN] 寫入美股獵手去重鎖失敗：{exc}")


def is_hk_quiet_hours(now_dt: datetime) -> bool:
    """判斷是否處於香港睡眠靜音時段（23:45 HKT 至翌晨 05:29 HKT）"""
    hk_dt = now_dt.astimezone(HK_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ)
    t = hk_dt.time()
    return (t >= SLEEP_CUTOFF_HKT) or (t < SLEEP_WAKE_HKT)


def is_us_premarket_radar_window(now_dt: datetime) -> bool:
    """判斷是否處於美股開市前 30 分鐘板塊資金流向雷達窗口（09:00–09:29 ET，冬令 22:00–22:29 HKT / 夏令 21:00–21:29 HKT）"""
    et_dt = now_dt.astimezone(US_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ).astimezone(US_TZ)
    if et_dt.weekday() >= 5:
        return False
    t = et_dt.time()
    return PREMARKET_RADAR_START <= t <= PREMARKET_RADAR_END


def is_us_opening_settle_period(now_dt: datetime) -> bool:
    """判斷是否處於美股剛開市首 15 分鐘洗盤觀察期（09:30–09:44 ET）"""
    et_dt = now_dt.astimezone(US_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ).astimezone(US_TZ)
    if et_dt.weekday() >= 5:
        return False
    t = et_dt.time()
    return dt_time(9, 30) <= t < dt_time(9, 30 + OPEN_SETTLE_MINUTES)


def is_us_first2h_session(now_dt: datetime, respect_sleep_cutoff: bool = True) -> bool:
    """判斷是否處於美股開市首兩小時有效進場窗口（09:45–11:30 ET，且預設遵守香港 23:45 睡前截龍）"""
    if respect_sleep_cutoff and is_hk_quiet_hours(now_dt):
        return False
    et_dt = now_dt.astimezone(US_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ).astimezone(US_TZ)
    if et_dt.weekday() >= 5:
        return False
    t = et_dt.time()
    return dt_time(9, 30 + OPEN_SETTLE_MINUTES) <= t <= dt_time(11, 30)


def _minutes_left_in_first2h(now_dt: datetime) -> int:
    et_dt = now_dt.astimezone(US_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ).astimezone(US_TZ)
    cutoff = et_dt.replace(hour=11, minute=30, second=0, microsecond=0)
    return int((cutoff - et_dt).total_seconds() // 60)


def classify_us_tier(rvol_val: float, vwap_diff: float) -> tuple[str, float]:
    """依 RVOL 與 VWAP 乖離判定倉位分級（Tier A 10% / Tier B 5%）"""
    if rvol_val >= TIER_A_MIN_RVOL and 0.0 <= vwap_diff <= MAX_VWAP_DIFF_PCT:
        return "Tier A", 0.10
    if rvol_val >= 2.0 and 0.0 <= vwap_diff <= MAX_VWAP_DIFF_PCT:
        return "Tier B", 0.05
    return "Tier C", 0.0


ALLOWED_US_EXCHANGES = frozenset({"NYSE", "NASDAQ"})

_NON_COMMON_SYM_RE = re.compile(
    r"(?:/P[A-Z0-9]*$|-P[A-Z0-9]*$|\.PR[A-Z0-9.]*$|/W[A-Z0-9]*$|-WT[A-Z0-9]*$|\.W[ST]?$|/U$|/R$)",
    flags=re.IGNORECASE,
)
_NON_COMMON_NAME_KEYWORDS = (
    "PREFERRED",
    "PREF ",
    "MANDATORY CONVERTIBLE",
    "CONVERTIBLE PREF",
    "DEPOSITARY SHARE",
    "WARRANT",
    "優先股",
    "优先股",
    "可轉債",
    "認股證",
)


def is_non_common_us_security(raw_sym: str, code: str = "", name: str = "") -> bool:
    """剔除美股強制轉換優先股、權證與特殊衍生代號（如 HPE/PC、BAC-PL），防止霸佔每晚 3 隻獵手名額"""
    sym_part = (raw_sym.split(":", 1)[1] if ":" in str(raw_sym or "") else str(raw_sym or code or "")).strip().upper()
    code_part = str(code or "").strip().upper()
    for cand in (sym_part, code_part):
        if cand and _NON_COMMON_SYM_RE.search(cand):
            return True
    nm_up = str(name or "").upper()
    if any(k in nm_up for k in _NON_COMMON_NAME_KEYWORDS):
        return True
    return False

SECTOR_CN_LABELS = {
    "Electronic Technology": "電子科技/半導體/軍工",
    "Technology Services": "軟件與科技服務",
    "Finance": "金融/加密貨幣/Fintech",
    "Health Technology": "醫療與生物科技",
    "Producer Manufacturing": "工業製造與設備",
    "Retail Trade": "零售電商",
    "Consumer Services": "消費與旅遊服務",
    "Energy Minerals": "能源與油氣",
    "Non-Energy Minerals": "礦業與稀有金屬",
    "Utilities": "公用電力與核能",
    "Communications": "通訊與媒體",
    "Transportation": "航運與物流",
}


def _translate_sector(sec: str, ind: str = "") -> str:
    cn_sec = SECTOR_CN_LABELS.get(sec, sec or "其他板塊")
    return f"{cn_sec}({ind})" if ind else cn_sec


def fetch_us_premarket_sector_flow(min_pre_vol: int = 15_000, max_scan: int = 350) -> dict:
    """開市前掃描美股中大型股盤前升跌與成交，統計資金流入／流出最強板塊與細分行業"""
    url = "https://scanner.tradingview.com/america/scan"
    payload = {
        "filter": [
            {"left": "type", "operation": "equal", "right": "stock"},
            {"left": "close", "operation": "egreater", "right": MIN_PRICE_USD},
            {"left": "market_cap_basic", "operation": "egreater", "right": MIN_MARKET_CAP_USD},
            {"left": "premarket_volume", "operation": "egreater", "right": min_pre_vol},
        ],
        "options": {"lang": "en"},
        "markets": ["america"],
        "symbols": {"query": {"types": []}, "tickers": []},
        "columns": [
            "name",
            "description",
            "close",
            "premarket_change",
            "premarket_volume",
            "sector",
            "industry",
            "exchange",
        ],
        "sort": {"sortBy": "premarket_volume", "sortOrder": "desc"},
        "range": [0, max_scan],
    }
    resp = requests.post(
        url,
        json=payload,
        headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
        timeout=15,
    )
    resp.raise_for_status()
    rows = resp.json().get("data", [])

    ind_groups: dict[str, dict] = {}
    sec_groups: dict[str, dict] = {}
    total_up = 0
    total_down = 0

    for item in rows:
        raw_sym = str(item.get("s", ""))
        cols = item.get("d", [])
        if len(cols) < 7:
            continue
        code, desc, close, pre_chg, pre_vol, sec, ind = cols[:7]
        exch_raw = str(cols[7] if len(cols) > 7 and cols[7] else (raw_sym.split(":")[0] if ":" in raw_sym else "")).upper()
        if exch_raw and exch_raw not in ALLOWED_US_EXCHANGES:
            continue
        if pre_chg is None:
            continue
        pchg = float(pre_chg)
        tk = normalize_ticker_for_yf(raw_sym or str(code or ""))
        sec_name = str(sec or "Unknown")
        ind_name = str(ind or sec_name)

        if pchg >= 1.5:
            total_up += 1
        elif pchg <= -1.5:
            total_down += 1

        for grp_map, key_label, disp in [
            (ind_groups, ind_name, _translate_sector(sec_name, ind_name)),
            (sec_groups, sec_name, SECTOR_CN_LABELS.get(sec_name, sec_name)),
        ]:
            g = grp_map.setdefault(key_label, {"label": disp, "up": [], "down": [], "all_chgs": []})
            g["all_chgs"].append(pchg)
            if pchg >= 1.5:
                g["up"].append((tk, round(pchg, 2)))
            elif pchg <= -1.5:
                g["down"].append((tk, round(pchg, 2)))

    def _rank_inflow(grp_map: dict, min_cnt: int) -> list[dict]:
        ranked = []
        for _, g in grp_map.items():
            if len(g["up"]) < min_cnt:
                continue
            ups = sorted(g["up"], key=lambda x: -x[1])
            avg_up = round(sum(x[1] for x in ups) / len(ups), 2)
            ranked.append({
                "label": g["label"],
                "up_count": len(ups),
                "down_count": len(g["down"]),
                "avg_up_pct": avg_up,
                "leaders": ups[:3],
            })
        ranked.sort(key=lambda x: (-x["up_count"], -x["avg_up_pct"]))
        return ranked

    hot_industries = _rank_inflow(ind_groups, min_cnt=2)
    hot_sectors = _rank_inflow(sec_groups, min_cnt=3)

    weak_sectors = []
    for _, g in sec_groups.items():
        if len(g["down"]) >= 3 and len(g["down"]) > len(g["up"]):
            downs = sorted(g["down"], key=lambda x: x[1])
            avg_dn = round(sum(x[1] for x in downs) / len(downs), 2)
            weak_sectors.append({"label": g["label"], "down_count": len(downs), "avg_down_pct": avg_dn, "laggards": downs[:2]})
    weak_sectors.sort(key=lambda x: (-x["down_count"], x["avg_down_pct"]))

    return {
        "total_scanned": len(rows),
        "total_up": total_up,
        "total_down": total_down,
        "hot_industries": hot_industries[:3],
        "hot_sectors": hot_sectors[:3],
        "weak_sectors": weak_sectors[:2],
    }


def _load_us_holding_stop_map() -> dict[str, float]:
    """讀取本機現倉美股止蝕價（優先 trades_ledger.csv，零個資外洩）"""
    stop_map: dict[str, float] = {}
    try:
        from trade_ledger import load_trades  # noqa: PLC0415

        for row in load_trades():
            if str(row.get("status", "")).upper() != "OPEN":
                continue
            tk = normalize_ticker_for_yf(row.get("ticker", ""))
            if not tk or tk.endswith(".HK"):
                continue
            try:
                sp = float(row.get("stop_price") or 0.0)
                if sp > 0:
                    stop_map[tk] = sp
            except (TypeError, ValueError):
                pass
    except Exception:
        pass
    return stop_map


def fetch_us_holdings_premarket_alerts(
    holdings_us: list[str] | None = None,
    stop_map: dict[str, float] | None = None,
    drop_threshold_pct: float = -3.0,
    near_sl_pct: float = 2.0,
) -> list[dict]:
    """
    美股盤前（約 22:00 HKT / 09:00 ET）掃描現倉美股盤前異動：
    - 盤前跌幅 <= drop_threshold_pct（預設 -3.0%），或
    - 盤前價已逼近或跌穿參考 OCO 止蝕價（<= stop_px * (1 + near_sl_pct%)）
    回傳按盤前跌幅由重至輕排序之警報清單（絕不含股數或金額）。
    """
    raw_list = holdings_us if holdings_us is not None else list(getattr(ds, "MY_HOLDINGS_US", []))
    held_syms = [
        normalize_ticker_for_yf(t)
        for t in raw_list
        if str(t).strip() and not normalize_ticker_for_yf(t).endswith(".HK")
    ]
    held_syms = list(dict.fromkeys(held_syms))
    if not held_syms:
        return []

    sl_lookup = stop_map if stop_map is not None else _load_us_holding_stop_map()
    url = "https://scanner.tradingview.com/america/scan"
    payload = {
        "filter": [
            {"left": "name", "operation": "in_range", "right": held_syms},
        ],
        "options": {"lang": "en"},
        "markets": ["america"],
        "columns": [
            "name",
            "close",
            "premarket_close",
            "premarket_change",
            "premarket_volume",
        ],
        "range": [0, max(50, len(held_syms) * 3)],
    }

    resp = requests.post(
        url,
        json=payload,
        headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
        timeout=12,
    )
    resp.raise_for_status()
    rows = resp.json().get("data", [])

    alerts: list[dict] = []
    seen: set[str] = set()
    held_set = set(held_syms)
    for r in rows:
        d = r.get("d", [])
        if len(d) < 5:
            continue
        code = normalize_ticker_for_yf(str(d[0] or ""))
        if code not in held_set or code in seen:
            continue
        prev_c = float(d[1] or 0.0)
        pre_c = float(d[2] or 0.0)
        pre_chg = d[3]
        pre_vol = int(float(d[4] or 0.0))
        if pre_c <= 0 or pre_chg is None:
            continue
        pre_chg_f = float(pre_chg)
        seen.add(code)

        stop_px = float(sl_lookup.get(code) or 0.0)
        dist_sl_pct = ((pre_c - stop_px) / stop_px * 100.0) if stop_px > 0 else None
        breached_sl = bool(stop_px > 0 and pre_c <= stop_px)
        near_sl = bool(dist_sl_pct is not None and dist_sl_pct <= near_sl_pct)
        sharp_drop = pre_chg_f <= drop_threshold_pct

        if sharp_drop or near_sl:
            reasons: list[str] = []
            if breached_sl:
                reasons.append(f"已穿止蝕${stop_px:.2f}")
            elif near_sl:
                reasons.append(f"逼近止蝕${stop_px:.2f}(+{dist_sl_pct:.1f}%)")
            if sharp_drop:
                reasons.append(f"盤前急跌{pre_chg_f:+.1f}%")
            alerts.append({
                "ticker": code,
                "prev_close": round(prev_c, 2),
                "pre_price": round(pre_c, 2),
                "pre_chg_pct": round(pre_chg_f, 2),
                "pre_vol": pre_vol,
                "stop_px": round(stop_px, 2) if stop_px > 0 else None,
                "dist_to_sl_pct": round(dist_sl_pct, 2) if dist_sl_pct is not None else None,
                "breached_sl": breached_sl,
                "reasons": reasons,
            })

    alerts.sort(key=lambda x: (0 if x["breached_sl"] else 1, x["pre_chg_pct"]))
    return alerts


FREE_PYTHON_RADAR_BANNER = "⚙️ 【Stock-Radar 免費數據雷達｜純掃描・非 AI 建議】"


def build_premarket_sector_telegram_message(
    flow: dict,
    now_dt: datetime,
    holding_alerts: list[dict] | None = None,
) -> str:
    """組裝開市前 30 分鐘美股板塊資金流向雷達（含現倉盤前急跌／逼近止蝕預警）Telegram 簡報"""
    hk_dt = now_dt.astimezone(HK_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ)
    et_dt = hk_dt.astimezone(US_TZ)
    up_n = flow.get("total_up", 0)
    dn_n = flow.get("total_down", 0)
    mood = "🟢 盤前資金偏多" if up_n > dn_n * 1.2 else ("🔴 盤前資金偏弱" if dn_n > up_n * 1.2 else "🟡 盤前多空分化")

    lines = [
        FREE_PYTHON_RADAR_BANNER,
        "【🧭 美股盤前板塊資金流向雷達（開市核實參考）】",
        f"⚡ 時間：{hk_dt.strftime('%Y-%m-%d %H:%M HKT')}（美東 {et_dt.strftime('%H:%M ET')}）",
        f"📊 盤前活躍股廣度：{mood}（升>=1.5% 共 {up_n} 隻 ｜ 跌<=-1.5% 共 {dn_n} 隻）",
        "────────────────────",
    ]

    if holding_alerts is not None:
        if holding_alerts:
            lines.append("🚨 【現倉美股盤前急跌／逼近止蝕預警】")
            for ha in holding_alerts:
                sl_seg = f"｜{'／'.join(ha['reasons'])}" if ha.get("reasons") else ""
                lines.append(
                    f"• {ha['ticker']}：盤前 ${ha['pre_price']:.2f} ({ha['pre_chg_pct']:+.1f}%｜昨收 ${ha['prev_close']:.2f}){sl_seg}"
                )
            lines.append("💡 核對突發新聞：若為薄盤插針且 OCO 設「僅限正規盤 (RTH)」可待 22:30 開市觀察；若爆基本面利空請果斷處理。")
        else:
            lines.append("✅ 現倉美股盤前平穩（無急跌 <=-3% 或逼近止蝕異動）。")
        lines.append("────────────────────")

    hot_list = flow.get("hot_industries") or flow.get("hot_sectors") or []
    if hot_list:
        lines.append("🔥 【資金明顯流入板塊／細分行業】")
        for idx, h in enumerate(hot_list[:3], start=1):
            ld_str = ", ".join(f"{tk}({chg:+.1f}%)" for tk, chg in h["leaders"])
            lines.append(f"{idx}. {h['label']}：{h['up_count']} 隻齊升（均 {h['avg_up_pct']:+.1f}%）\n   領頭：{ld_str}")
    else:
        lines.append("⚪ 今晚盤前暫無明顯集中湧入之單一板塊（以個股獨立表現為主）。")

    weak_list = flow.get("weak_sectors") or []
    if weak_list:
        w_parts = [f"{w['label']}({w['down_count']}隻跌, 均{w['avg_down_pct']:.1f}%)" for w in weak_list[:2]]
        lines.append(f"\n❄️ 資金流出避開：{' ｜ '.join(w_parts)}")

    lines.append("────────────────────")
    lines.append("💡 方案2A紀律：切勿盤前盲追高開 >6.5% 股；待開市 15 分鐘後（09:45 ET）系統將自動優先捕捉上述強勢板塊內緊貼 VWAP (<=1.8%) 之初段突破股。")
    return "\n".join(lines)


def fetch_us_intraday_sector_breadth(max_scan: int = 350) -> tuple[dict[str, int], dict[str, int]]:
    """統計開市當刻全美股各板塊與細分行業中「升 >=1.5% 且企穩 VWAP 上方」之活躍股數量，供方案 2A 板塊共振核實"""
    url = "https://scanner.tradingview.com/america/scan"
    payload = {
        "filter": [
            {"left": "type", "operation": "equal", "right": "stock"},
            {"left": "close", "operation": "egreater", "right": MIN_PRICE_USD},
            {"left": "market_cap_basic", "operation": "egreater", "right": MIN_MARKET_CAP_USD},
            {"left": "change", "operation": "egreater", "right": 1.5},
            {"left": "Value.Traded", "operation": "egreater", "right": 5_000_000},
        ],
        "options": {"lang": "en"},
        "markets": ["america"],
        "symbols": {"query": {"types": []}, "tickers": []},
        "columns": ["name", "close", "VWAP", "sector", "industry", "exchange"],
        "sort": {"sortBy": "Value.Traded", "sortOrder": "desc"},
        "range": [0, max_scan],
    }
    sec_counts: dict[str, int] = {}
    ind_counts: dict[str, int] = {}
    try:
        resp = requests.post(
            url,
            json=payload,
            headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
            timeout=12,
        )
        resp.raise_for_status()
        for item in resp.json().get("data", []):
            raw_sym = str(item.get("s", ""))
            cols = item.get("d", [])
            if len(cols) < 5:
                continue
            _, close, vwap, sec, ind = cols[:5]
            exch_raw = str(cols[5] if len(cols) > 5 and cols[5] else (raw_sym.split(":")[0] if ":" in raw_sym else "")).upper()
            if exch_raw and exch_raw not in ALLOWED_US_EXCHANGES:
                continue
            if close is None or vwap is None or float(close) < float(vwap):
                continue
            if sec:
                sec_counts[str(sec)] = sec_counts.get(str(sec), 0) + 1
            if ind:
                ind_counts[str(ind)] = ind_counts.get(str(ind), 0) + 1
    except Exception:
        pass
    return sec_counts, ind_counts


def fetch_us_open_movers(
    min_rvol: float = DEFAULT_MIN_RVOL,
    max_scan: int = 100,
    sector_breadth: tuple[dict[str, int], dict[str, int]] | None = None,
    hard_sector_only: bool = False,
) -> list[dict]:
    """從 TradingView 抓取美股開市初段甜點突破股（升 2%~6.5%、時段量比 2.0~5.5x、緊貼 VWAP 0%~1.8%），並按方案 2A 板塊資金共振優先排序"""
    url = "https://scanner.tradingview.com/america/scan"
    payload = {
        "filter": [
            {"left": "type", "operation": "equal", "right": "stock"},
            {"left": "close", "operation": "egreater", "right": MIN_PRICE_USD},
            {"left": "market_cap_basic", "operation": "egreater", "right": MIN_MARKET_CAP_USD},
            {"left": "change", "operation": "in_range", "right": [MIN_CHG_PCT, MAX_CHG_PCT]},
            {"left": "relative_volume_intraday|5", "operation": "in_range", "right": [min_rvol, MAX_CLIMAX_RVOL]},
            {"left": "Value.Traded", "operation": "egreater", "right": MIN_TURNOVER_USD},
        ],
        "options": {"lang": "zh"},
        "markets": ["america"],
        "symbols": {"query": {"types": []}, "tickers": []},
        "columns": [
            "name",
            "description",
            "close",
            "change",
            "relative_volume_intraday|5",
            "Value.Traded",
            "VWAP",
            "market_cap_basic",
            "exchange",
            "relative_volume_10d_calc",
            "sector",
            "industry",
        ],
        "sort": {"sortBy": "relative_volume_intraday|5", "sortOrder": "desc"},
        "range": [0, max_scan],
    }

    resp = requests.post(
        url,
        json=payload,
        headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
        timeout=15,
    )
    resp.raise_for_status()
    rows = resp.json().get("data", [])

    sec_counts, ind_counts = sector_breadth if sector_breadth is not None else fetch_us_intraday_sector_breadth()
    held_us = {normalize_ticker_for_yf(t) for t in getattr(ds, "MY_HOLDINGS_US", [])}
    out: list[dict] = []

    for item in rows:
        raw_sym = str(item.get("s", ""))
        cols = item.get("d", [])
        if len(cols) < 7:
            continue
        code, name, close, chg, intraday_rvol, turnover, vwap = cols[:7]
        if is_non_common_us_security(raw_sym, str(code or ""), str(name or "")):
            continue
        exch_raw = str(cols[8] if len(cols) > 8 and cols[8] else (raw_sym.split(":")[0] if ":" in raw_sym else "")).upper()
        if exch_raw and exch_raw not in ALLOWED_US_EXCHANGES:
            continue
        ticker = normalize_ticker_for_yf(raw_sym or str(code or ""))
        if not ticker or ticker in held_us or ticker in CORE_ETF_TICKERS:
            continue
        if close is None or vwap is None or float(vwap) <= 0 or float(close) < float(vwap):
            continue
        if turnover is not None and float(turnover) < MIN_TURNOVER_USD:
            continue

        close_v = float(close)
        vwap_v = float(vwap)
        vwap_diff = round((close_v - vwap_v) / vwap_v * 100.0, 2)
        if not (0.0 <= vwap_diff <= MAX_VWAP_DIFF_PCT):
            continue

        chg_v = round(float(chg or 0.0), 2)
        if not (MIN_CHG_PCT <= chg_v <= MAX_CHG_PCT):
            continue

        raw_10d_rvol = cols[9] if len(cols) > 9 else None
        effective_rvol = intraday_rvol if intraday_rvol is not None else raw_10d_rvol
        rvol_v = round(float(effective_rvol or 0.0), 2)
        if not (min_rvol <= rvol_v <= MAX_CLIMAX_RVOL):
            continue
        tier_label, alloc = classify_us_tier(rvol_v, vwap_diff)
        if tier_label == "Tier C":
            continue

        sector_str = str(cols[10] or "") if len(cols) > 10 else ""
        industry_str = str(cols[11] or "") if len(cols) > 11 else ""
        s_peers = sec_counts.get(sector_str, 0)
        i_peers = ind_counts.get(industry_str, 0)
        is_resonant = (i_peers >= MIN_RESONANT_INDUSTRY_PEERS) or (s_peers >= MIN_RESONANT_SECTOR_PEERS)
        if hard_sector_only and not is_resonant:
            continue

        sec_disp = SECTOR_CN_LABELS.get(sector_str, sector_str or "美股")
        if i_peers >= MIN_RESONANT_INDUSTRY_PEERS:
            sector_tag = f"🔥 行業資金共振：{sec_disp}（同細分業 {i_peers} 隻齊升企穩VWAP）"
        elif s_peers >= MIN_RESONANT_SECTOR_PEERS:
            sector_tag = f"🔥 板塊資金共振：{sec_disp}（同板塊 {s_peers} 隻齊升企穩VWAP）"
        else:
            sector_tag = f"⚪ 個股獨立異動：{sec_disp}（同業暫無大面積齊升，留意獨立消息）"

        out.append({
            "Ticker": ticker,
            "Name": str(name or ticker),
            "Close": round(close_v, 2),
            "Chg_Pct": chg_v,
            "RVOL": rvol_v,
            "VWAP": round(vwap_v, 2),
            "VWAP_Diff_Pct": vwap_diff,
            "Turnover_M": round(float(turnover or 0.0) / 1_000_000.0, 1),
            "Signal_Tier": tier_label,
            "Alloc": alloc,
            "Sector": sector_str,
            "Industry": industry_str,
            "Sector_Resonant": is_resonant,
            "Sector_Peers": max(i_peers, s_peers),
            "Sector_Tag": sector_tag,
        })

    # 方案 2A 核心排序：板塊／行業共振優先，同層內必將 Tier A (10%主攻倉) 置頂於 Tier B (5%半倉) 之上，再取最緊貼 VWAP 標的
    out.sort(
        key=lambda x: (
            0 if x["Sector_Resonant"] else 1,
            0 if x.get("Signal_Tier") == "Tier A" else 1,
            x["VWAP_Diff_Pct"],
            -x["Sector_Peers"],
            -x["RVOL"],
        )
    )
    return out


def _tier_display_sort_key(item: dict) -> tuple:
    """輸出與推播顯示排序：強制將所有 Tier A (10%倉) 置頂集中顯示，再列 Tier B (5%倉)，杜絕 B->A->B 梅花間竹"""
    tier_rank = 0 if item.get("Signal_Tier") == "Tier A" else (1 if item.get("Signal_Tier") == "Tier B" else 2)
    res_rank = 0 if item.get("Sector_Resonant", True) else 1
    return (
        tier_rank,
        res_rank,
        float(item.get("VWAP_Diff_Pct") or 0.0),
        -float(item.get("RVOL") or 0.0),
    )


def verify_live_intraday_quote_yf(ticker: str, et_day: str) -> dict | None:
    """
    以 yfinance 即時 5 分鐘正規盤 K 線二次核實真現價與當日真實 VWAP（耗時 < 1 秒），
    專門攔截 TradingView 免費 API 對 NYSE 股票 15 分鐘延遲（09:45:00 ET 誤傳昨收價，如 IAG/NOV 假升實跌）的假訊號。
    離線或抓取失敗時回傳 None（保持向下兼容不中斷）。
    """
    try:
        import yfinance as yf

        df = yf.download(ticker, period="5d", interval="5m", prepost=False, progress=False, auto_adjust=False)
        if df is None or df.empty:
            return None
        if hasattr(df.columns, "nlevels") and df.columns.nlevels > 1:
            df = df.copy()
            df.columns = df.columns.get_level_values(0)
        df = df.dropna(subset=["Close", "High", "Low"])
        if df.empty:
            return None

        idx = df.index
        if getattr(idx, "tz", None) is None:
            et_idx = idx.tz_localize("UTC").tz_convert(US_TZ)
        else:
            et_idx = idx.tz_convert(US_TZ)

        df = df.copy()
        df["_et_day"] = [ts.strftime("%Y-%m-%d") for ts in et_idx]
        today_df = df[df["_et_day"] == et_day]
        prev_df = df[df["_et_day"] < et_day]

        if today_df.empty:
            if not prev_df.empty:
                return {"ok": False, "reason": "今日正規盤尚無即時成交K線（疑似15m延遲昨收快照）"}
            return None

        live_close = float(today_df["Close"].iloc[-1])
        prev_close = float(prev_df["Close"].iloc[-1]) if not prev_df.empty else None

        tp_s = (today_df["High"].astype(float) + today_df["Low"].astype(float) + today_df["Close"].astype(float)) / 3.0
        vols = today_df["Volume"].astype(float) if "Volume" in today_df.columns else None
        vol_sum = float(vols.sum()) if vols is not None else 0.0
        live_vwap = float((tp_s * vols).sum() / vol_sum) if (vols is not None and vol_sum > 0) else float(tp_s.mean())
        if live_vwap <= 0 or live_close <= 0:
            return None

        vwap_diff_pct = (live_close - live_vwap) / live_vwap * 100.0
        live_chg_pct = ((live_close - prev_close) / prev_close * 100.0) if (prev_close and prev_close > 0) else None

        if live_chg_pct is not None and live_chg_pct < MIN_CHG_PCT:
            return {"ok": False, "reason": f"即時真價 ${live_close:.2f} ({live_chg_pct:+.2f}%) 未達升幅門檻（攔截延遲昨收假訊號）"}
        if live_chg_pct is not None and live_chg_pct > MAX_CHG_PCT + 1.0:
            return {"ok": False, "reason": f"即時真價已過熱追高 ({live_chg_pct:+.2f}%)"}
        if vwap_diff_pct < -0.15:
            return {"ok": False, "reason": f"即時真價 ${live_close:.2f} 已跌穿 VWAP ${live_vwap:.2f} ({vwap_diff_pct:+.2f}%)"}
        if vwap_diff_pct > MAX_VWAP_DIFF_PCT + 0.4:
            return {"ok": False, "reason": f"即時 VWAP 乖離已拉闊至 {vwap_diff_pct:+.2f}%"}

        return {
            "ok": True,
            "close": round(live_close, 2),
            "vwap": round(live_vwap, 2),
            "vwap_diff_pct": round(max(0.0, vwap_diff_pct), 2),
            "chg_pct": round(live_chg_pct, 2) if live_chg_pct is not None else None,
        }
    except Exception:
        return None


def filter_candidates_with_earnings(
    candidates: list[dict],
    check_earnings: bool = True,
    now_dt: datetime | None = None,
    max_pick: int = DEFAULT_MAX_DAILY_ALERTS,
    verify_live_quote: bool = False,
) -> tuple[list[dict], list[str]]:
    """過濾 TradingView 15m 延遲昨收假訊號與 7 日內財報股，保留最強前 max_pick 隻並強制將 Tier A 置頂排列"""
    picked: list[dict] = []
    skipped_reasons: list[str] = []
    ref_dt = now_dt or datetime.now(HK_TZ)
    et_day = (ref_dt.astimezone(US_TZ) if ref_dt.tzinfo else ref_dt.replace(tzinfo=HK_TZ).astimezone(US_TZ)).strftime("%Y-%m-%d")

    for item in candidates:
        if len(picked) >= max_pick:
            break
        tk = item["Ticker"]
        item_copy = dict(item)

        if verify_live_quote:
            q_chk = verify_live_intraday_quote_yf(tk, et_day=et_day)
            if isinstance(q_chk, dict):
                if not q_chk.get("ok"):
                    skipped_reasons.append(f"{tk}（{q_chk.get('reason')}）")
                    continue
                item_copy["Close"] = q_chk["close"]
                item_copy["VWAP"] = q_chk["vwap"]
                item_copy["VWAP_Diff_Pct"] = q_chk["vwap_diff_pct"]
                if q_chk.get("chg_pct") is not None:
                    item_copy["Chg_Pct"] = q_chk["chg_pct"]

        days_to_er = fetch_upcoming_earnings_days(tk, now_dt=now_dt) if check_earnings else None
        if days_to_er is not None and -1 <= days_to_er <= EARNINGS_AVOID_DAYS:
            skipped_reasons.append(f"{tk}（距財報 {days_to_er} 日，自動避雷）")
            continue
        item_copy["Earnings_Days"] = days_to_er
        picked.append(item_copy)

    picked.sort(key=_tier_display_sort_key)
    return picked, skipped_reasons


def _clean_company_name(raw_name: str, max_len: int = 20) -> str:
    """裁走冗長英文公司尾綴，令手機單行閱讀更清爽"""
    s = str(raw_name or "").strip()
    for suffix in (
        ", Inc.", " Inc.", " Incorporated", " Corporation", " Corp.", " Plc Class A",
        " Class A", " Holdings Ltd.", " Holdings", " Limited", " Ltd.", " Co.", " Group",
    ):
        if s.endswith(suffix):
            s = s[: -len(suffix)].strip()
    return s[:max_len].strip() or raw_name


def _build_public_safe_signal_summary(picked: list[dict], now_dt: datetime) -> str:
    """組裝不含個人資產股數之純技術訊號摘要（按 Tier A 置頂分組），供寫入 live_signals.txt 及 GitHub Raw URL"""
    hk_dt = now_dt.astimezone(HK_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ)
    ordered = sorted(picked, key=_tier_display_sort_key)
    lines = [f"美股開市初段 5 日波段候選（{hk_dt.strftime('%Y-%m-%d %H:%M HKT')}｜Tier A 置頂，Tier C 弱量/追高已剔除）"]
    for idx, row in enumerate(ordered, start=1):
        px = float(row["Close"])
        sl_trig = round(px * (1.0 - STOP_LOSS_PCT / 100.0), 2)
        tp1 = round(px * (1.0 + TP1_PCT / 100.0), 2)
        tp2 = round(px * (1.0 + TP2_PCT / 100.0), 2)
        tier_s = row.get("Signal_Tier") or "Tier B"
        alloc_pct = int(round(float(row.get("Alloc") or (0.10 if tier_s == "Tier A" else 0.05)) * 100))
        lines.append(
            f"{idx}. [{tier_s} {alloc_pct}%倉] {row['Ticker']} ({_clean_company_name(row['Name'])}) | 現價 ${px:.2f} ({row['Chg_Pct']:+.2f}%) | "
            f"時段量比 {row['RVOL']:.2f}x | VWAP乖離 {row['VWAP_Diff_Pct']:+.2f}% | "
            f"富途OCO止損 ${sl_trig:.2f} (-7%) / 止盈 ${tp1:.2f}~${tp2:.2f} | {row.get('Sector_Tag', '')}"
        )
    return "\n".join(lines)


def build_us_swing_telegram_message(
    picked: list[dict],
    now_dt: datetime,
    equity_hkd: float = DEFAULT_EQUITY_HKD,
    reports_dir: str | None = None,
) -> str:
    """組裝美股開市首兩小時 5 日短波段 Telegram 行動卡（Tier A 置頂分組標題＋手機隔行清爽版）"""
    hk_dt = now_dt.astimezone(HK_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ)
    et_dt = hk_dt.astimezone(US_TZ)
    if et_dt.time() < dt_time(9, 30):
        win_note = "尚未開市（盤前預覽模式；23:45 HKT 睡前截龍）"
    else:
        mins_left = _minutes_left_in_first2h(hk_dt)
        win_note = f"首2H窗口餘 {mins_left} 分鐘（23:45 HKT 睡前截龍）" if mins_left > 0 else "已過首2H窗口"

    ordered = sorted(picked, key=_tier_display_sort_key)
    tier_a_list = [r for r in ordered if r.get("Signal_Tier") == "Tier A"]
    tier_b_list = [r for r in ordered if r.get("Signal_Tier") != "Tier A"]

    header = "\n".join([
        FREE_PYTHON_RADAR_BANNER,
        "【🦅 美股開市首2H｜5日短波段買入訊號（非即日平倉）】",
        f"⚡ {hk_dt.strftime('%Y-%m-%d %H:%M HKT')}（美東 {et_dt.strftime('%H:%M ET')}）",
        f"⏱️ {win_note}",
        f"📌 分級總覽：Tier A 主攻 {len(tier_a_list)} 隻 ｜ Tier B 半注 {len(tier_b_list)} 隻（Tier C 弱量/追高已剔除）",
        "━━━━━━━━━━━━━━",
    ])

    num_icons = ("1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣")
    running_idx = 0
    tier_sections: list[str] = []

    def _render_card(row: dict, icon: str) -> str:
        short_nm = _clean_company_name(row.get("Name", row["Ticker"]))
        px = float(row["Close"])
        alloc = float(row.get("Alloc") or (0.10 if row.get("Signal_Tier") == "Tier A" else 0.05))
        pos_usd = (equity_hkd * alloc) / USD_TO_HKD
        shares = max(1, int(pos_usd // px))
        actual_usd = shares * px
        sl_trig = round(px * (1.0 - STOP_LOSS_PCT / 100.0), 2)
        tp1 = round(px * (1.0 + TP1_PCT / 100.0), 2)
        tp2 = round(px * (1.0 + TP2_PCT / 100.0), 2)
        er_days = row.get("Earnings_Days")
        er_text = f"財報{er_days}日後" if er_days is not None else "無近期財報"
        sec_tag = row.get("Sector_Tag") or "⚪ 板塊狀態未標註"
        tier_badge = "🏆 Tier A (10%倉)" if row.get("Signal_Tier") == "Tier A" else "🥈 Tier B (5%倉)"
        fee_seg = ""
        try:
            from pnl_report import estimate_order_roundtrip_fee  # noqa: PLC0415

            fe = estimate_order_roundtrip_fee("US", shares, px)
            if fe.get("short_label"):
                fee_seg = f"｜{fe['short_label']}"
        except Exception:
            fee_seg = ""
        return (
            f"{icon} {row['Ticker']} ({short_nm})｜現 ${px:.2f} ({row['Chg_Pct']:+.2f}%)\n"
            f"{sec_tag}\n"
            f"📊 {tier_badge}｜量比 {row['RVOL']:.2f}x｜VWAP {row['VWAP_Diff_Pct']:+.2f}%｜{er_text}\n"
            f"🛒 買入：{shares} 股 (約US${actual_usd:,.0f}{fee_seg})｜Limit ${px:.2f} GTC (允許盤前盤後)\n"
            f"🛡️ 富途 OCO 止損：${sl_trig:.2f} (-{STOP_LOSS_PCT:.0f}%)｜止盈：${tp1:.2f} (+{TP1_PCT:.0f}%) ~ ${tp2:.2f} (+{TP2_PCT:.0f}%)｜GTC 僅限正規盤 (RTH)【防盤前插針】【嚴禁夜盤】"
        )

    if tier_a_list:
        a_cards = []
        for row in tier_a_list:
            icon = num_icons[running_idx] if running_idx < len(num_icons) else f"#{running_idx + 1}"
            running_idx += 1
            a_cards.append(_render_card(row, icon))
        tier_sections.append(
            "🏆 【Tier A 主力推介（10%倉｜強量比 2.5x–5.5x）】\n\n" + "\n\n──────────────\n\n".join(a_cards)
        )

    if tier_b_list:
        b_cards = []
        for row in tier_b_list:
            icon = num_icons[running_idx] if running_idx < len(num_icons) else f"#{running_idx + 1}"
            running_idx += 1
            b_cards.append(_render_card(row, icon))
        tier_sections.append(
            "🥈 【Tier B 半注推介（5%倉｜溫和放量 2.0x–2.49x）】\n\n" + "\n\n──────────────\n\n".join(b_cards)
        )

    body = "\n\n━━━━━━━━━━━━━━\n\n".join(tier_sections)
    footer = (
        "\n━━━━━━━━━━━━━━\n"
        f"💡 波段紀律：首日跌穿VWAP勿急斬，給予 {HOLD_TRADING_DAYS} 個交易日行出波段；第5日收市前平倉。"
    )
    msg = f"{header}\n\n{body}{footer}"
    try:
        from pnl_report import REPORTS_DIR as _PNL_DIR, append_local_fee_reminder  # noqa: PLC0415

        target_dir = reports_dir if reports_dir is not None else _PNL_DIR
        msg = append_local_fee_reminder(msg, reports_dir=target_dir, now_dt=hk_dt)
    except Exception:
        pass
    return msg


def run_once(
    equity_hkd: float = DEFAULT_EQUITY_HKD,
    min_rvol: float = DEFAULT_MIN_RVOL,
    max_daily: int = DEFAULT_MAX_DAILY_ALERTS,
    check_earnings: bool = True,
    send_telegram: bool = True,
    force_scan: bool = False,
    hard_sector_only: bool = False,
    state_path: str | None = None,
) -> list[dict]:
    now_dt = datetime.now(HK_TZ)
    et_dt = now_dt.astimezone(US_TZ)
    et_day = et_dt.strftime("%Y-%m-%d")
    in_window = is_us_first2h_session(now_dt)

    if not in_window and not force_scan:
        print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')} / {et_dt.strftime('%H:%M ET')}] 非美股開市首兩小時（09:45–11:30 ET），略過掃描。")
        return []

    day_state = _load_hunter_day_state(et_day, state_path)
    sent_today = set(day_state["sent_tickers"])
    if send_telegram and not force_scan and len(sent_today) >= max_daily:
        print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] 今日（{et_day} ET）跨視窗累計已達 {max_daily} 隻上限（{sorted(sent_today)}），略過重複推播。")
        return []

    raw_candidates = fetch_us_open_movers(min_rvol=min_rvol, hard_sector_only=hard_sector_only)
    if send_telegram and not force_scan:
        raw_candidates = [c for c in raw_candidates if c["Ticker"] not in sent_today]
    rem_slots = max(1, max_daily - len(sent_today)) if (send_telegram and not force_scan) else max_daily
    picked, skipped = filter_candidates_with_earnings(
        raw_candidates,
        check_earnings=check_earnings,
        now_dt=now_dt,
        max_pick=rem_slots,
        verify_live_quote=(in_window and check_earnings),
    )
    if skipped:
        print(f"[INFO] 財報排雷已跳過：{', '.join(skipped)}")

    if not picked:
        print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] 暫無符合美股開市首2H條件之標的。")
        return []

    msg = build_us_swing_telegram_message(picked, now_dt=now_dt, equity_hkd=equity_hkd)
    print("\n" + msg)
    if send_telegram:
        if _post_telegram_message(msg):
            for item in picked:
                sent_today.add(item["Ticker"])
            _save_hunter_day_state(et_day, day_state["premarket_sent"], sent_today, state_path)
            pub_summary = _build_public_safe_signal_summary(picked, now_dt=now_dt)
            write_and_sync_live_signals("美股開市首2H 5日短波段訊號", pub_summary, candidates=picked)
    return picked


def run_premarket_once(send_telegram: bool = True, state_path: str | None = None) -> dict:
    """單次執行美股開市前板塊資金流向雷達（具備跨視窗本機檔案去重鎖）"""
    now_dt = datetime.now(HK_TZ)
    et_day = now_dt.astimezone(US_TZ).strftime("%Y-%m-%d")
    day_state = _load_hunter_day_state(et_day, state_path)
    if send_telegram and day_state["premarket_sent"]:
        print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] 今日（{et_day} ET）盤前板塊資金流向簡報已發送過，略過重複推播。")
        return {"skipped_duplicate": True}

    flow = fetch_us_premarket_sector_flow()
    holding_alerts = None
    try:
        holding_alerts = fetch_us_holdings_premarket_alerts()
    except Exception as exc:
        print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] [WARN] 現倉盤前異動檢查略過：{exc}")
    msg = build_premarket_sector_telegram_message(flow, now_dt=now_dt, holding_alerts=holding_alerts)
    print("\n" + msg)
    if send_telegram:
        if _post_telegram_message(msg):
            _save_hunter_day_state(et_day, True, set(day_state["sent_tickers"]), state_path)
    return flow


def run_local_loop(
    interval_seconds: int = 120,
    equity_hkd: float = DEFAULT_EQUITY_HKD,
    min_rvol: float = DEFAULT_MIN_RVOL,
    max_daily: int = DEFAULT_MAX_DAILY_ALERTS,
    check_earnings: bool = True,
    hard_sector_only: bool = False,
    max_cycles: int = 0,
    exit_at_cutoff: bool = False,
    state_path: str | None = None,
) -> None:
    """本機美股盤前板塊雷達（09:00 ET）＋開市首2H 5日波段輪詢（09:45–11:30 ET，具備跨視窗去重鎖）"""
    alerted_by_day: dict[str, set[str]] = {}
    premarket_sent_days: set[str] = set()
    cycle = 0
    mode_tag = "2B硬過濾" if hard_sector_only else "2A板塊共振優先"
    print(
        f"[LOOP] 啟動美股獵手（{mode_tag}｜09:00 ET 盤前板塊雷達 ＋ 09:45–11:30 ET 初段波段捕捉｜"
        f"升2%~6.5%｜VWAP<=1.8%｜量比 {min_rvol:.1f}~{MAX_CLIMAX_RVOL:.1f}x｜每日上限 {max_daily} 隻；Ctrl+C 停止）"
    )

    while max_cycles <= 0 or cycle < max_cycles:
        cycle += 1
        if max_cycles <= 0:
            try:
                import importlib

                importlib.reload(ds)
            except Exception:
                pass
        now_dt = datetime.now(HK_TZ)
        et_dt = now_dt.astimezone(US_TZ)
        et_day = et_dt.strftime("%Y-%m-%d")
        disk_state = _load_hunter_day_state(et_day, state_path)
        sent_today = alerted_by_day.setdefault(et_day, set())
        sent_today.update(disk_state["sent_tickers"])
        if disk_state["premarket_sent"]:
            premarket_sent_days.add(et_day)

        if is_us_premarket_radar_window(now_dt) and et_day not in premarket_sent_days:
            try:
                flow = fetch_us_premarket_sector_flow()
                holding_alerts = None
                try:
                    holding_alerts = fetch_us_holdings_premarket_alerts()
                except Exception as exc:
                    print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] [WARN] 現倉盤前異動檢查略過：{exc}")
                p_msg = build_premarket_sector_telegram_message(flow, now_dt=now_dt, holding_alerts=holding_alerts)
                if _post_telegram_message(p_msg):
                    premarket_sent_days.add(et_day)
                    _save_hunter_day_state(et_day, True, sent_today, state_path)
                    print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] 已發送今日美股盤前板塊資金流向雷達簡報。")
            except Exception as exc:
                print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] [WARN] 盤前板塊掃描異常：{exc}")
        elif is_us_opening_settle_period(now_dt):
            print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')} / {et_dt.strftime('%H:%M ET')}] 美股剛開市首 15 分鐘洗盤觀察期（待 09:45 ET 企穩 VWAP 後啟動掃描）...")
        elif not is_us_first2h_session(now_dt):
            if exit_at_cutoff and (is_hk_quiet_hours(now_dt) or et_dt.time() > dt_time(11, 30)):
                print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] 已達 23:45 HKT 睡前截龍或首2H結束，自動結束今日排程。")
                break
            print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')} / {et_dt.strftime('%H:%M ET')}] 非美股首2H有效窗口（09:45–11:30 ET），待命 {interval_seconds}s...")
        elif len(sent_today) >= max_daily:
            print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] 今日（{et_day} ET）已達到 {max_daily} 隻推播上限（{sorted(sent_today)}），今日不再追單。")
            if exit_at_cutoff:
                break
        else:
            try:
                raw_candidates = fetch_us_open_movers(min_rvol=min_rvol, hard_sector_only=hard_sector_only)
                # 發送前再次讀取磁碟狀態鎖，防止背景排程與桌面視窗同秒撞車重複推播
                latest_disk = _load_hunter_day_state(et_day, state_path)
                sent_today.update(latest_disk["sent_tickers"])
                unseen = [c for c in raw_candidates if c["Ticker"] not in sent_today]
                remaining_slots = max(0, max_daily - len(sent_today))
                picked, skipped = (
                    filter_candidates_with_earnings(
                        unseen,
                        check_earnings=check_earnings,
                        now_dt=now_dt,
                        max_pick=remaining_slots,
                        verify_live_quote=check_earnings,
                    )
                    if remaining_slots > 0
                    else ([], [])
                )
                if skipped:
                    print(f"[{now_dt.strftime('%H:%M HKT')}] 財報排雷跳過：{', '.join(skipped)}")
                if picked:
                    live_eq = float(load_portfolio_state(default_equity_hkd=equity_hkd).get("equity_hkd") or equity_hkd)
                    msg = build_us_swing_telegram_message(picked, now_dt=now_dt, equity_hkd=live_eq)
                    if _post_telegram_message(msg):
                        for item in picked:
                            sent_today.add(item["Ticker"])
                        _save_hunter_day_state(et_day, et_day in premarket_sent_days, sent_today, state_path)
                        pub_summary = _build_public_safe_signal_summary(picked, now_dt=now_dt)
                        write_and_sync_live_signals("美股開市首2H 5日短波段訊號", pub_summary, candidates=picked)
                        print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] 已推播 {[p['Ticker'] for p in picked]}（今日累計 {len(sent_today)}/{max_daily}）")
                else:
                    print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] 首2H掃描完成：暫無新增達標標的（今日已推 {len(sent_today)}/{max_daily}）")
            except Exception as exc:
                print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] [WARN] 輪詢掃描異常：{exc}")

        if max_cycles > 0 and cycle >= max_cycles:
            break
        time.sleep(max(15, interval_seconds))


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description="美股開市首兩小時 5 日波段獵手")
    parser.add_argument("--loop", action="store_true", help="啟動持續輪詢模式（僅於美股 09:30–11:30 ET 掃描）")
    parser.add_argument("--interval", type=int, default=120, help="輪詢間隔秒數（預設 120 秒）")
    parser.add_argument("--equity", type=float, default=DEFAULT_EQUITY_HKD, help="總資產 HKD（預設 400000）")
    parser.add_argument("--min-rvol", type=float, default=DEFAULT_MIN_RVOL, help="最低量比門檻（預設 2.5）")
    parser.add_argument("--max-daily", type=int, default=DEFAULT_MAX_DAILY_ALERTS, help="每日最多推播隻數（預設 2）")
    parser.add_argument("--no-earnings", action="store_true", help="略過 yfinance 財報日排雷")
    parser.add_argument("--premarket", action="store_true", help="立即執行一次美股盤前板塊資金流向雷達")
    parser.add_argument("--hard-sector", action="store_true", help="切換為方案 2B 硬過濾（僅推播板塊/行業共振股）")
    parser.add_argument("--until-cutoff", action="store_true", help="配合定時排程：到達 23:45 HKT 睡前截龍或滿額後自動結束程式")
    parser.add_argument("--force", action="store_true", help="單次模式強制立即掃描測試（不限時段）")
    parser.add_argument("--no-telegram", action="store_true", help="僅終端預覽不發送 Telegram")
    args = parser.parse_args(argv)

    if args.premarket:
        run_premarket_once(send_telegram=not args.no_telegram, state_path=US_HUNTER_STATE_PATH)
    elif args.loop:
        run_local_loop(
            interval_seconds=args.interval,
            equity_hkd=args.equity,
            min_rvol=args.min_rvol,
            max_daily=args.max_daily,
            check_earnings=not args.no_earnings,
            hard_sector_only=args.hard_sector,
            exit_at_cutoff=args.until_cutoff,
            state_path=US_HUNTER_STATE_PATH,
        )
    else:
        run_once(
            equity_hkd=args.equity,
            min_rvol=args.min_rvol,
            max_daily=args.max_daily,
            check_earnings=not args.no_earnings,
            send_telegram=not args.no_telegram,
            force_scan=args.force,
            hard_sector_only=args.hard_sector,
            state_path=US_HUNTER_STATE_PATH,
        )


if __name__ == "__main__":
    main()
