# -*- coding: utf-8 -*-
"""
analyzer.py - 核心技術指標計算、港股中文名稱解析、日線/週線雙週期10分制評分、防騙線與賺蝕比驗證、持倉關鍵價位及互動圖表引擎
"""

import time
from datetime import datetime
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import yfinance as yf

# ==========================================
# 頂部設定常數 (User Configurable Constants)
# ==========================================
HISTORY_PERIOD_DAILY = "6mo"
HISTORY_PERIOD_WEEKLY = "2y"
MAX_RETRIES = 3
RETRY_DELAY_SECONDS = 2

# 指標參數 (與富途牛牛預設一致)
BOLL_PERIOD = 20
BOLL_STD = 2
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9
KDJ_N = 9
KDJ_M1 = 3
KDJ_M2 = 3
RSI_PERIODS = (6, 12, 24)

# 常用港股中文名稱對照表
HK_STOCK_CN_NAMES = {
    "0001.HK": "長和",
    "0002.HK": "中電控股",
    "0003.HK": "香港中華煤氣",
    "0005.HK": "匯豐控股",
    "0006.HK": "電能實業",
    "0011.HK": "恒生銀行",
    "0012.HK": "恒基地產",
    "0016.HK": "新鴻基地產",
    "0017.HK": "新世界發展",
    "0027.HK": "銀河娛樂",
    "0066.HK": "港鐵公司",
    "0101.HK": "恒隆地產",
    "0175.HK": "吉利汽車",
    "0241.HK": "阿里健康",
    "0267.HK": "中信股份",
    "0268.HK": "金蝶國際",
    "0285.HK": "比亞迪電子",
    "0288.HK": "萬洲國際",
    "0291.HK": "華潤啤酒",
    "0386.HK": "中國石油化工股份",
    "0388.HK": "香港交易所",
    "0669.HK": "創科實業",
    "0688.HK": "中國海外發展",
    "0700.HK": "騰訊控股",
    "0762.HK": "中國聯通",
    "0823.HK": "領展房產基金",
    "0836.HK": "華潤電力",
    "0857.HK": "中國石油股份",
    "0868.HK": "信義玻璃",
    "0883.HK": "中國海洋石油",
    "0909.HK": "明源雲",
    "0914.HK": "海螺水泥",
    "0939.HK": "建設銀行",
    "0941.HK": "中國移動",
    "0960.HK": "龍湖集團",
    "0968.HK": "信義光能",
    "0981.HK": "中芯國際",
    "0992.HK": "聯想集團",
    "1024.HK": "快手-W",
    "1038.HK": "長江基建集團",
    "1044.HK": "恒安國際",
    "1088.HK": "中國神華",
    "1093.HK": "石藥集團",
    "1109.HK": "華潤置地",
    "1113.HK": "長實集團",
    "1177.HK": "中國生物製藥",
    "1211.HK": "比亞迪股份",
    "1299.HK": "友邦保險",
    "1347.HK": "華虹半導體",
    "1378.HK": "中國宏橋",
    "1398.HK": "工商銀行",
    "1801.HK": "信達生物",
    "1810.HK": "小米集團-W",
    "1876.HK": "百威亞太",
    "1928.HK": "金沙中國有限公司",
    "1929.HK": "周大福",
    "1997.HK": "九龍倉置業",
    "2015.HK": "理想汽車-W",
    "2018.HK": "瑞聲科技",
    "2020.HK": "安踏體育",
    "2269.HK": "藥明生物",
    "2313.HK": "申洲國際",
    "2318.HK": "中國平安",
    "2319.HK": "蒙牛乳業",
    "2328.HK": "中國財險",
    "2331.HK": "李寧",
    "2333.HK": "長城汽車",
    "2359.HK": "藥明康德",
    "2382.HK": "舜宇光學科技",
    "2388.HK": "中銀香港",
    "2601.HK": "中國太保",
    "2628.HK": "中國人壽",
    "2688.HK": "新奧能源",
    "2800.HK": "盈富基金",
    "2828.HK": "恒生中國企業",
    "3033.HK": "南方恒生科技",
    "3690.HK": "美團-W",
    "3968.HK": "招商銀行",
    "3988.HK": "中國銀行",
    "6098.HK": "碧桂園服務",
    "6160.HK": "百濟神州",
    "6618.HK": "京東健康",
    "6690.HK": "海爾智家",
    "6862.HK": "海底撈",
    "6869.HK": "長飛光纖光纜",
    "9618.HK": "京東集團-SW",
    "9633.HK": "農夫山泉",
    "9866.HK": "蔚來-SW",
    "9868.HK": "小鵬汽車-W",
    "9888.HK": "百度集團-SW",
    "9926.HK": "康方生物",
    "9961.HK": "攜程集團-S",
    "9988.HK": "阿里巴巴-W",
    "9999.HK": "網易-S",
}


def normalize_ticker_for_yf(ticker: str) -> str:
    """將 TradingView 或簡寫代號轉換為 yfinance 格式 (例如 HKEX:700 -> 0700.HK, 03988 -> 3988.HK)"""
    t = ticker.strip().upper()
    if ":" in t:
        exchange, sym = t.split(":", 1)
        if exchange == "HKEX":
            digits = sym.lstrip("0") or "0"
            return f"{digits.zfill(4)}.HK"
        return sym.replace(".", "-")
    if t.endswith(".HK"):
        code = t.replace(".HK", "")
        if code.isdigit():
            digits = code.lstrip("0") or "0"
            return f"{digits.zfill(4)}.HK"
        return f"{code.zfill(4)}.HK"
    if t.isdigit():
        digits = t.lstrip("0") or "0"
        return f"{digits.zfill(4)}.HK"
    return t.replace(".", "-")


def resolve_stock_name(yf_ticker: str, market: str = "HK", raw_name: str = "", name_cache: dict = None) -> str:
    """智能解析股票名稱"""
    yf_sym = normalize_ticker_for_yf(yf_ticker)

    if market == "HK" and yf_sym in HK_STOCK_CN_NAMES:
        return HK_STOCK_CN_NAMES[yf_sym]

    if name_cache and yf_sym in name_cache and name_cache[yf_sym] != yf_sym:
        return name_cache[yf_sym]

    cleaned_raw = (raw_name or "").strip()
    if cleaned_raw and cleaned_raw.upper() != yf_sym and not cleaned_raw.replace(".HK", "").isdigit():
        if name_cache is not None:
            name_cache[yf_sym] = cleaned_raw
        return cleaned_raw

    try:
        info = yf.Ticker(yf_sym).info
        fetched = info.get("shortName") or info.get("longName") or ""
        fetched = str(fetched).strip()
        if fetched:
            if name_cache is not None:
                name_cache[yf_sym] = fetched
            return fetched
    except Exception:
        pass

    return yf_sym


def fetch_ohlcv(yf_ticker: str, period: str = None, interval: str = "1d") -> pd.DataFrame:
    """帶重試機制下載日線 (1d) 或週線 (1wk) 數據"""
    if period is None:
        period = HISTORY_PERIOD_WEEKLY if interval == "1wk" else HISTORY_PERIOD_DAILY

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            df = yf.download(yf_ticker, period=period, interval=interval, progress=False, auto_adjust=False)
            if df is not None and not df.empty:
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)
                df = df.dropna(subset=["Close", "High", "Low"]).copy()
                if len(df) >= 36:
                    return df
        except Exception:
            pass
        if attempt < MAX_RETRIES:
            time.sleep(RETRY_DELAY_SECONDS)
    return pd.DataFrame()


def calculate_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """計算 BOLL, MACD, KDJ (9,3,3) 及 RSI (6,12,24)"""
    data = df.copy()
    close = data["Close"]
    high = data["High"]
    low = data["Low"]

    # 1. BOLL (20, 2)
    data["BOLL_MID"] = close.rolling(window=BOLL_PERIOD).mean()
    std = close.rolling(window=BOLL_PERIOD).std(ddof=0)
    data["BOLL_UPPER"] = data["BOLL_MID"] + BOLL_STD * std
    data["BOLL_LOWER"] = data["BOLL_MID"] - BOLL_STD * std

    # 2. MACD (12, 26, 9)
    ema_fast = close.ewm(span=MACD_FAST, adjust=False).mean()
    ema_slow = close.ewm(span=MACD_SLOW, adjust=False).mean()
    data["DIF"] = ema_fast - ema_slow
    data["DEA"] = data["DIF"].ewm(span=MACD_SIGNAL, adjust=False).mean()
    data["MACD_HIST"] = (data["DIF"] - data["DEA"]) * 2

    # 3. KDJ (9, 3, 3)
    low_n = low.rolling(window=KDJ_N, min_periods=1).min()
    high_n = high.rolling(window=KDJ_N, min_periods=1).max()
    rsv = ((close - low_n) / (high_n - low_n).replace(0, np.nan) * 100).fillna(50.0)

    k_vals = np.zeros(len(data))
    d_vals = np.zeros(len(data))
    k_prev, d_prev = 50.0, 50.0
    for i, r in enumerate(rsv):
        k_curr = (2.0 / KDJ_M1) * k_prev + (1.0 / KDJ_M1) * r
        d_curr = (2.0 / KDJ_M2) * d_prev + (1.0 / KDJ_M2) * k_curr
        k_vals[i] = k_curr
        d_vals[i] = d_curr
        k_prev, d_prev = k_curr, d_curr

    data["K"] = k_vals
    data["D"] = d_vals
    data["J"] = 3 * data["K"] - 2 * data["D"]

    # 4. RSI (6, 12, 24)
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    for idx, p in enumerate(RSI_PERIODS, start=1):
        avg_gain = gain.ewm(alpha=1.0 / p, adjust=False).mean()
        avg_loss = loss.ewm(alpha=1.0 / p, adjust=False).mean()
        rs = avg_gain / avg_loss.replace(0, np.nan)
        data[f"RSI{idx}"] = (100 - (100 / (1 + rs))).fillna(50.0)

    # 5. ATR (14) — 用於美股動態防掃止蝕與反比例風險配倉
    prev_close = close.shift(1)
    true_range = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    data["ATR14"] = true_range.rolling(window=14, min_periods=14).mean()
    data["ATR14_PCT"] = (data["ATR14"] / close.replace(0, np.nan)) * 100.0

    # 5. 20週期平均成交量
    if "Volume" in data.columns:
        data["VOL_MA20"] = data["Volume"].shift(1).rolling(window=20, min_periods=5).mean()
    else:
        data["VOL_MA20"] = np.nan

    return data


def detect_rsi_divergence(df: pd.DataFrame, lookback: int = 25) -> str:
    """檢測近 25 根 K 線內有否出現 RSI1 頂背離或底背離"""
    if len(df) < lookback + 5:
        return "無明顯背離"
    sub = df.tail(lookback)
    half = lookback // 2
    first_half = sub.iloc[:half]
    second_half = sub.iloc[half:]

    p_high1, p_high2 = first_half["High"].max(), second_half["High"].max()
    r_high1, r_high2 = first_half["RSI1"].max(), second_half["RSI1"].max()
    if p_high2 > p_high1 * 1.01 and r_high2 < r_high1 - 3.0 and r_high1 > 62:
        return "頂背離警告"

    p_low1, p_low2 = first_half["Low"].min(), second_half["Low"].min()
    r_low1, r_low2 = first_half["RSI1"].min(), second_half["RSI1"].min()
    if p_low2 < p_low1 * 0.99 and r_low2 > r_low1 + 3.0 and r_low1 < 38:
        return "底背離支持"

    return "無明顯背離"


def check_hk_session_status() -> tuple[bool, float]:
    """判斷港股目前是否處於盤中交易時段，並計算已開市時間比例"""
    now_hk = datetime.now(ZoneInfo("Asia/Hong_Kong"))
    if now_hk.weekday() >= 5:
        return False, 1.0

    mins = now_hk.hour * 60 + now_hk.minute
    if mins < 9 * 60 + 30 or mins >= 16 * 60 + 5:
        return False, 1.0

    if 9 * 60 + 30 <= mins <= 12 * 60:
        elapsed = max(15, mins - (9 * 60 + 30))
    elif 12 * 60 < mins < 13 * 60:
        elapsed = 150
    else:
        elapsed = 150 + (mins - 13 * 60)

    fraction = min(1.0, max(0.08, elapsed / 330.0))
    return True, fraction


def compute_reward_risk_ratio(close: float, target_price: float, stop_price: float) -> float:
    """計算潛在賺蝕比例 (Reward-to-Risk Ratio)"""
    if close <= 0 or target_price <= close or stop_price >= close:
        return 0.0
    reward = target_price - close
    risk = close - stop_price
    if risk <= 0:
        return 0.0
    return round(reward / risk, 2)


def estimate_atr14_pct_from_chart_bars(chart_bars: list | None) -> float | None:
    """從快取 chart_bars（[日期, O, H, L, C, ...]）估算 14 日 ATR 百分比，向下相容舊快取。"""
    if not chart_bars or len(chart_bars) < 15:
        return None
    tail = chart_bars[-15:]
    trs: list[float] = []
    prev_c: float | None = None
    last_c = 0.0
    for bar in tail:
        try:
            h_v = float(bar[2])
            l_v = float(bar[3])
            c_v = float(bar[4])
        except Exception:
            continue
        if prev_c is not None:
            tr_v = max(h_v - l_v, abs(h_v - prev_c), abs(l_v - prev_c))
            trs.append(tr_v)
        prev_c = c_v
        last_c = c_v
    if len(trs) < 14 or last_c <= 0:
        return None
    atr14 = sum(trs[-14:]) / 14.0
    if atr14 <= 0:
        return None
    return round((atr14 / last_c) * 100.0, 2)


def compute_us_atr_risk_parity(entry_px: float, atr14_pct: float | None) -> dict | None:
    """
    美股日線 Risk Parity（經 502 股 2 年 IS+OOS 雙盲測實證）：
    - 止蝕：2.5 x ATR14%，封死 [5.0%, 12.0%]（高波股放鬆防掃止蝕、低波股收緊止蝕）
    - 初始止賺：按 15/7 (~2.14x) 賺蝕比例對稱推算（約 +10.7% ~ +25.7%）
    - 注碼係數：7.0 / stop_pct，封死 [0.45x, 1.25x]（確保單筆最大虧損銀碼恆定）
    """
    if entry_px is None or entry_px <= 0 or atr14_pct is None:
        return None
    try:
        atr_val = float(atr14_pct)
        px = float(entry_px)
    except (TypeError, ValueError):
        return None
    if not (np.isfinite(atr_val) and atr_val > 0 and np.isfinite(px) and px > 0):
        return None

    stop_pct = min(12.0, max(5.0, round(2.5 * atr_val, 2)))
    tp_pct = round(stop_pct * (15.0 / 7.0), 1)
    size_mult = round(min(1.25, max(0.45, 7.0 / stop_pct)), 2)
    stop_px = round(px * (1.0 - stop_pct / 100.0), 2)
    tp_px = round(px * (1.0 + tp_pct / 100.0), 2)
    return {
        "atr14_pct": round(atr_val, 2),
        "stop_pct": round(stop_pct, 1),
        "stop_px": stop_px,
        "tp_pct": tp_pct,
        "tp_px": tp_px,
        "size_mult": size_mult,
    }


def extract_recent_chart_bars(df: pd.DataFrame, max_bars: int = 45) -> list[list]:
    """擷取最近 N 根 K 線與 BOLL(20) 軌道作輕量互動圖表渲染（[日期, Open, High, Low, Close, Mid, Up, Low]）。"""
    if df is None or getattr(df, "empty", True):
        return []
    tail = df.tail(max_bars)
    bars: list[list] = []
    for idx_val, row in tail.iterrows():
        try:
            d_str = idx_val.strftime("%Y-%m-%d") if hasattr(idx_val, "strftime") else str(idx_val)[:10]
            o_v = round(float(row["Open"]), 3)
            h_v = round(float(row["High"]), 3)
            l_v = round(float(row["Low"]), 3)
            c_v = round(float(row["Close"]), 3)
            bm = round(float(row["BOLL_MID"]), 3) if pd.notna(row.get("BOLL_MID")) else c_v
            bu = round(float(row["BOLL_UPPER"]), 3) if pd.notna(row.get("BOLL_UPPER")) else h_v
            bl = round(float(row["BOLL_LOWER"]), 3) if pd.notna(row.get("BOLL_LOWER")) else l_v
            bars.append([d_str, o_v, h_v, l_v, c_v, bm, bu, bl])
        except Exception:
            continue
    return bars


def _score_daily_snapshot(df_slice: pd.DataFrame, divergence: str) -> tuple[float, dict]:
    """日線 (1D) 10 分制評分引擎"""
    curr = df_slice.iloc[-1]
    prev = df_slice.iloc[-2]

    close = float(curr["Close"])
    prev_close = float(prev["Close"])
    boll_up = float(curr["BOLL_UPPER"])
    boll_mid = float(curr["BOLL_MID"])
    boll_low = float(curr["BOLL_LOWER"])

    dif = float(curr["DIF"])
    dea = float(curr["DEA"])
    hist = float(curr["MACD_HIST"])
    prev_dif = float(prev["DIF"])
    prev_dea = float(prev["DEA"])

    k = float(curr["K"])
    d = float(curr["D"])
    j = float(curr["J"])
    prev_k = float(prev["K"])
    prev_d = float(prev["D"])
    rsi1 = float(curr["RSI1"])

    # 1. BOLL (2.0)
    if close >= boll_mid * 1.003 and close <= boll_up * 1.01:
        boll_score = 2.0
        boll_tag = "企穩中軌強勢區"
        boll_note = f"現價 {close:.2f} 企穩喺布林中軌 ({boll_mid:.2f}) 之上，處於強勢賽道，上方阻力留意上軌 {boll_up:.2f}。"
    elif close >= boll_mid and close < boll_mid * 1.003:
        boll_score = 1.5
        boll_tag = "剛觸及中軌邊緣"
        boll_note = f"現價 {close:.2f} 啱啱貼近中軌 ({boll_mid:.2f}) 邊緣，需觀察收市能否企穩以防假突破。"
    elif close > boll_up * 1.01:
        boll_score = 1.0
        boll_tag = "衝破上軌偏熱"
        boll_note = f"現價 {close:.2f} 已衝破上軌 ({boll_up:.2f})，短線走勢極強但偏離中軌較遠，小心高追震盪。"
    elif close >= boll_low * 0.98 and close > prev_close:
        boll_score = 1.0
        boll_tag = "下軌附近反彈"
        boll_note = f"現價 {close:.2f} 仍處於中軌 ({boll_mid:.2f}) 下方弱勢區，但於下軌 ({boll_low:.2f}) 附近出現止跌反彈。"
    else:
        boll_score = 0.0
        boll_tag = "中軌下方偏弱"
        boll_note = f"現價 {close:.2f} 受制於中軌 ({boll_mid:.2f}) 之下，趨勢尚未轉強。"

    # 2. MACD (3.0)
    macd_golden_cross = (prev_dif <= prev_dea) and (dif > dea)
    if dif > 0 and dea > 0 and dif > dea:
        macd_score = 3.0
        macd_tag = "零軸上多頭確認"
        macd_note = f"DIF ({dif:.2f}) 與 DEA ({dea:.2f}) 穩企 0 軸以上且多頭排列，大方向明確向上。"
    elif dif > 0 and dea <= 0 and dif > dea:
        macd_score = 2.5
        macd_tag = "DIF上穿零軸轉強"
        macd_note = f"DIF ({dif:.2f}) 已率先衝上 0 軸且高於 DEA ({dea:.2f})，處於由弱轉強嘅主升啟動段。"
    elif dif > 0 and dea > 0 and dif <= dea and hist > float(prev["MACD_HIST"]):
        macd_score = 2.0
        macd_tag = "零軸上回調靠攏"
        macd_note = "兩線仍企穩 0 軸以上強勢區，紅柱收窄準備再次金叉（典型強勢股空中加油）。"
    elif dif <= 0 and (macd_golden_cross or (dif > dea and hist > 0)):
        macd_score = 1.0
        macd_tag = "零軸下超賣反彈"
        macd_note = f"DIF ({dif:.2f}) 仍處 0 軸以下負數區，目前金叉僅屬跌深技術反彈，大趨勢尚未完全轉牛。"
    else:
        macd_score = 0.0
        macd_tag = "空頭或弱勢整理"
        macd_note = f"DIF ({dif:.2f}) 低於 DEA ({dea:.2f}) 且動能未轉強，大方向仍需時間修復。"

    # 3. KDJ (3.0)
    kdj_golden_cross = (prev_k <= prev_d) and (k > d)
    if (kdj_golden_cross or (k > d and prev_k < 35)) and k < 50 and j < 75:
        kdj_score = 3.0
        kdj_tag = "低位金叉起步"
        kdj_note = f"K ({k:.1f}) 於低位上穿 D ({d:.1f})，J 值 {j:.1f} 剛起步發力，屬最佳低吸時機。"
    elif k > d and k < 68 and j < 82:
        kdj_score = 2.0
        kdj_tag = "中軸金叉推進"
        kdj_note = f"K ({k:.1f}) > D ({d:.1f}) 保持向上發散，短線動能健康且未到 80 超買區。"
    elif k <= d and k < 30:
        kdj_score = 1.0
        kdj_tag = "超賣區待金叉"
        kdj_note = f"K ({k:.1f}) 已回落至超賣區冷卻，正等待向上穿過 D ({d:.1f}) 確認轉強。"
    else:
        kdj_score = 0.0
        kdj_tag = "高位超買或死叉"
        kdj_note = f"K ({k:.1f}) / J ({j:.1f}) 已處高位超買或向下交叉，短線不宜高追。"

    # 4. RSI (2.0)
    if divergence == "頂背離警告" or rsi1 >= 72:
        rsi_score = 0.0
        rsi_tag = "過熱或頂背離風險"
        rsi_note = f"RSI1 達 {rsi1:.1f}（{divergence}），短線氣力透支或出現見頂背離警號，應收緊止賺。"
    elif 45 <= rsi1 <= 66 and divergence != "頂背離警告":
        rsi_score = 2.0
        rsi_tag = "氣力充沛無背離"
        rsi_note = f"RSI1 企穩 {rsi1:.1f}（50 中軸強勢區且未過熱），{divergence}，續航力充足。"
    elif divergence == "底背離支持" and rsi1 >= 35:
        rsi_score = 1.5
        rsi_tag = "底背離止跌回暖"
        rsi_note = f"RSI1 報 {rsi1:.1f}，近期出現底背離訊號，顯示下跌動能耗盡並開始回暖。"
    else:
        rsi_score = 0.5
        rsi_tag = "氣力偏弱觀察"
        rsi_note = f"RSI1 報 {rsi1:.1f}，買盤氣力尚待進一步企穩 50 中軸確認。"

    total = round(boll_score + macd_score + kdj_score + rsi_score, 1)
    details = {
        "boll_score": boll_score,
        "macd_score": macd_score,
        "kdj_score": kdj_score,
        "rsi_score": rsi_score,
        "boll_max": 2,
        "macd_max": 3,
        "kdj_max": 3,
        "rsi_max": 2,
        "boll_tag": boll_tag,
        "macd_tag": macd_tag,
        "kdj_tag": kdj_tag,
        "rsi_tag": rsi_tag,
        "boll_note": boll_note,
        "macd_note": macd_note,
        "kdj_note": kdj_note,
        "rsi_note": rsi_note,
    }
    return total, details


def _score_weekly_snapshot(df_slice: pd.DataFrame, divergence: str) -> tuple[float, dict]:
    """週線 (1W) 長線機會 10 分制評分引擎 (重 20 週生命線與週線 MACD 趨勢，放寬長線強勢股 RSI 容忍度)"""
    curr = df_slice.iloc[-1]
    prev = df_slice.iloc[-2]

    close = float(curr["Close"])
    low_val = float(curr["Low"])
    prev_close = float(prev["Close"])
    boll_up = float(curr["BOLL_UPPER"])
    boll_mid = float(curr["BOLL_MID"])
    boll_low = float(curr["BOLL_LOWER"])

    dif = float(curr["DIF"])
    dea = float(curr["DEA"])
    hist = float(curr["MACD_HIST"])
    prev_dif = float(prev["DIF"])
    prev_dea = float(prev["DEA"])
    prev_hist = float(prev["MACD_HIST"])

    k = float(curr["K"])
    d = float(curr["D"])
    j = float(curr["J"])
    prev_k = float(prev["K"])
    prev_d = float(prev["D"])
    rsi1 = float(curr["RSI1"])

    # 1. 週線 BOLL (20週生命線，滿分 2.5 分)
    if close >= boll_mid * 0.995 and close <= boll_up * 1.02:
        boll_score = 2.5
        if low_val <= boll_mid * 1.015:
            boll_tag = "回踩20週線獲支持"
            boll_note = f"週線回踩 20 週中軌生命線 ({boll_mid:.2f}) 獲承接並企穩，屬長線理想低吸位置。"
        else:
            boll_tag = "穩企20週線強勢道"
            boll_note = f"現價 {close:.2f} 穩企 20 週生命線 ({boll_mid:.2f}) 之上，長線上升通道完整，上方週線阻力 {boll_up:.2f}。"
    elif close >= boll_mid * 0.985 and close > prev_close:
        boll_score = 2.0
        boll_tag = "剛收復20週生命線"
        boll_note = f"現價 {close:.2f} 剛收復 20 週中軌 ({boll_mid:.2f})，長線趨勢開始由弱轉強。"
    elif close > boll_up * 1.02:
        boll_score = 1.5
        boll_tag = "突破週線上軌主升"
        boll_note = f"現價 {close:.2f} 突破週線上軌 ({boll_up:.2f}) 進入主升浪，順勢持有但不宜重倉高追。"
    elif close >= boll_low * 0.97 and close > prev_close:
        boll_score = 1.0
        boll_tag = "週線下軌築底反彈"
        boll_note = f"現價處 20 週線 ({boll_mid:.2f}) 下方，但於週線下軌 ({boll_low:.2f}) 出現長線止跌訊號。"
    else:
        boll_score = 0.0
        boll_tag = "20週線下方弱勢"
        boll_note = f"現價 {close:.2f} 仍受制於 20 週生命線 ({boll_mid:.2f}) 之下，長線尚未轉牛。"

    # 2. 週線 MACD (長線核心引擎，滿分 3.5 分)
    macd_golden_cross = (prev_dif <= prev_dea) and (dif > dea)
    if dif > 0 and dea > 0 and dif > dea:
        macd_score = 3.5
        macd_tag = "週線零軸上多頭"
        macd_note = f"週線 DIF ({dif:.2f}) 與 DEA ({dea:.2f}) 企穩 0 軸以上多頭排列，中長線主升格局確立。"
    elif dif > dea and (macd_golden_cross or (dif > -0.5 and hist > prev_hist)):
        macd_score = 3.0
        macd_tag = "週線零軸附近金叉"
        macd_note = f"週線於 0 軸附近出現黃金交叉（DIF {dif:.2f} > DEA {dea:.2f}），屬長線波段關鍵起漲訊號。"
    elif dif > 0 and dea > 0 and dif <= dea and hist > prev_hist:
        macd_score = 2.0
        macd_tag = "週線零軸上蓄勢"
        macd_note = "週線兩線仍企穩 0 軸上方強勢區，綠柱收窄準備再次金叉（長線空中加油）。"
    elif dif <= 0 and (macd_golden_cross or hist > prev_hist):
        macd_score = 1.0
        macd_tag = "週線零軸下築底"
        macd_note = f"週線 DIF ({dif:.2f}) 仍處 0 軸下方，動能開始改善屬長線左側築底觀察。"
    else:
        macd_score = 0.0
        macd_tag = "週線空頭調整"
        macd_note = f"週線 DIF ({dif:.2f}) 低於 DEA ({dea:.2f})，長線調整浪尚未結束。"

    # 3. 週線 KDJ (中線波段節奏，滿分 2.0 分)
    kdj_golden_cross = (prev_k <= prev_d) and (k > d)
    if (kdj_golden_cross or (k > d and prev_k < 45)) and k < 65:
        kdj_score = 2.0
        kdj_tag = "週線低中位金叉"
        kdj_note = f"週線 K ({k:.1f}) 於低中位上穿 D ({d:.1f})，J 值 {j:.1f} 剛啟動，中長線切入時機理想。"
    elif k > d and k < 82:
        kdj_score = 1.5
        kdj_tag = "週線多頭推進"
        kdj_note = f"週線 K ({k:.1f}) > D ({d:.1f}) 保持向上發散，長線趨勢穩步推進。"
    elif k <= d and k < 32:
        kdj_score = 1.0
        kdj_tag = "週線超賣待金叉"
        kdj_note = f"週線 K ({k:.1f}) 已回落至長線超賣區，等待週線金叉確認反轉。"
    else:
        kdj_score = 0.0
        kdj_tag = "週線高位或死叉"
        kdj_note = f"週線 K ({k:.1f}) / J ({j:.1f}) 處於高位或向下交叉，短線追高風險偏高。"

    # 4. 週線 RSI (放寬長線強勢股容忍度，滿分 2.0 分)
    if divergence == "頂背離警告" or rsi1 >= 82:
        rsi_score = 0.0
        rsi_tag = "週線頂背離/極熱"
        rsi_note = f"週線 RSI1 達 {rsi1:.1f}（{divergence}），長線獲利盤累積較重，宜分段鎖定利潤。"
    elif 48 <= rsi1 < 82 and divergence != "頂背離警告":
        rsi_score = 2.0
        rsi_tag = "週線氣力充沛"
        rsi_note = f"週線 RSI1 企穩 {rsi1:.1f}（50 強弱分界線上方且無頂背離），長線資金承接力強。"
    elif divergence == "底背離支持" and rsi1 >= 35:
        rsi_score = 1.5
        rsi_tag = "週線底背離轉強"
        rsi_note = f"週線 RSI1 報 {rsi1:.1f}，出現週線級別底背離訊號，長線下跌動能耗盡。"
    else:
        rsi_score = 0.5
        rsi_tag = "週線氣力偏弱"
        rsi_note = f"週線 RSI1 報 {rsi1:.1f}，長線買盤動能尚待企穩 50 中軸確認。"

    total = round(boll_score + macd_score + kdj_score + rsi_score, 1)
    details = {
        "boll_score": boll_score,
        "macd_score": macd_score,
        "kdj_score": kdj_score,
        "rsi_score": rsi_score,
        "boll_max": 2.5,
        "macd_max": 3.5,
        "kdj_max": 2,
        "rsi_max": 2,
        "boll_tag": boll_tag,
        "macd_tag": macd_tag,
        "kdj_tag": kdj_tag,
        "rsi_tag": rsi_tag,
        "boll_note": boll_note,
        "macd_note": macd_note,
        "kdj_note": kdj_note,
        "rsi_note": rsi_note,
    }
    return total, details


def _drop_hk_preopen_auction_bar(
    df: pd.DataFrame,
    market: str,
    now_hk: datetime | None = None,
) -> pd.DataFrame:
    """
    防止港股開市前競價時段 (00:00–09:29 HKT) Yahoo Finance 回傳殘缺競價暫報價污染日線指標：
    若當前香港時間為交易日 09:30 前且最後一根日線日期為今日，自動剔除該未開市暫報列，
    沿用已收市確認之上日完整日線。
    """
    if str(market or "").upper() != "HK" or df is None or df.empty or len(df) < 37:
        return df
    ref_hk = now_hk if now_hk is not None else datetime.now(ZoneInfo("Asia/Hong_Kong"))
    if ref_hk.weekday() >= 5:
        return df
    if (ref_hk.hour, ref_hk.minute) >= (9, 30):
        return df
    try:
        last_idx = df.index[-1]
        last_date = last_idx.date() if hasattr(last_idx, "date") else pd.Timestamp(last_idx).date()
        if last_date == ref_hk.date():
            return df.iloc[:-1].copy()
    except Exception:
        pass
    return df


def evaluate_stock(
    yf_ticker: str,
    display_name: str = "",
    market: str = "US",
    name_cache: dict = None,
    timeframe: str = "1d",
) -> dict:
    """執行日線 (1d) 或週線 (1wk) 完整流水線評分 (10分制)、名稱解析、量比與賺蝕比驗證、關鍵價位與評語生成"""
    yf_ticker = normalize_ticker_for_yf(yf_ticker)
    is_weekly = (timeframe == "1wk")
    df_raw = fetch_ohlcv(yf_ticker, interval="1wk" if is_weekly else "1d")
    if df_raw.empty:
        return {}
    if not is_weekly:
        df_raw = _drop_hk_preopen_auction_bar(df_raw, market=market)

    df = calculate_indicators(df_raw)
    if len(df) < 35 or pd.isna(df["BOLL_MID"].iloc[-1]):
        return {}

    resolved_name = resolve_stock_name(yf_ticker, market=market, raw_name=display_name, name_cache=name_cache)

    curr = df.iloc[-1]
    prev = df.iloc[-2]

    close = float(curr["Close"])
    prev_close = float(prev["Close"])
    chg_pct = (close - prev_close) / prev_close * 100 if prev_close else 0.0

    boll_up = float(curr["BOLL_UPPER"])
    boll_mid = float(curr["BOLL_MID"])
    boll_low = float(curr["BOLL_LOWER"])

    dif = float(curr["DIF"])
    dea = float(curr["DEA"])
    k = float(curr["K"])
    d = float(curr["D"])
    j = float(curr["J"])
    rsi1 = float(curr["RSI1"])

    divergence = detect_rsi_divergence(df)
    prev_divergence = detect_rsi_divergence(df.iloc[:-1])

    scorer = _score_weekly_snapshot if is_weekly else _score_daily_snapshot
    total_score, det = scorer(df, divergence)
    prev_score, _ = scorer(df.iloc[:-1], prev_divergence)
    score_diff = round(total_score - prev_score, 1)

    curr_vol = float(curr["Volume"]) if "Volume" in curr and not pd.isna(curr["Volume"]) else 0.0
    vol_ma20 = float(curr["VOL_MA20"]) if not pd.isna(curr["VOL_MA20"]) and curr["VOL_MA20"] > 0 else 0.0

    if is_weekly:
        now_hk = datetime.now(ZoneInfo("Asia/Hong_Kong"))
        is_weekend = now_hk.weekday() >= 5
        rvol = round(curr_vol / vol_ma20, 2) if (vol_ma20 > 0 and curr_vol > 0) else 1.0
        session_badge = "週線已收週確認" if is_weekend else "本週進行中 (1W)"
        if rvol >= 1.2:
            fakeout_status = f"週量比 {rvol:.2f}x (長線放量)"
            fakeout_cls = "vol-ok"
            fakeout_note = f"【週線量價】本週成交量達 20 週均量 {rvol:.2f} 倍，機構長線資金介入明顯。"
        elif rvol < 0.75:
            fakeout_status = f"週量比 {rvol:.2f}x (縮量整理)"
            fakeout_cls = "vol-neutral"
            fakeout_note = f"【週線量價】本週量比 {rvol:.2f}x 屬縮量整固，等待週線放量突破確認。"
        else:
            fakeout_status = f"週量比 {rvol:.2f}x (週線常態)"
            fakeout_cls = "vol-neutral"
            fakeout_note = f"【週線量價】週成交量比 {rvol:.2f}x 維持穩健水平。"

        swing_high_long = float(df["High"].tail(52).max())
        swing_low_long = float(df["Low"].tail(26).min())

        if close < boll_mid * 0.995:
            res1_price = boll_mid
            res1_label = "20週中軌"
        else:
            res1_price = boll_up
            res1_label = "週線上軌"

        res2_price = max(swing_high_long, res1_price)
        res2_label = "52週波段頂" if swing_high_long >= res1_price else "週線延伸頂"

        if close >= boll_mid:
            sup1_price = boll_mid
            sup1_label = "20週生命線"
        else:
            sup1_price = boll_low
            sup1_label = "週線下軌"

        sup2_price = min(swing_low_long, sup1_price)
        sup2_label = "26週心理底" if swing_low_long <= sup1_price else "週線底線"
        compare_unit = "較上週"
    else:
        is_intraday = False
        session_fraction = 1.0
        if market == "HK":
            is_intraday, session_fraction = check_hk_session_status()

        if vol_ma20 > 0 and curr_vol > 0:
            projected_vol = curr_vol / session_fraction if is_intraday else curr_vol
            rvol = round(projected_vol / vol_ma20, 2)
        else:
            rvol = 1.0

        if is_intraday:
            session_badge = "盤中進行中｜未收市"
            if rvol >= 1.25:
                fakeout_status = f"量比 {rvol:.2f}x (放量配合)"
                fakeout_cls = "vol-ok"
                fakeout_note = f"【盤中驗證】目前處於交易時段（未收市），推算全日量比達 {rvol:.2f}x，成交量配合升勢，假突破風險較低。"
            elif rvol < 0.80 and chg_pct > 1.0:
                fakeout_status = f"量比 {rvol:.2f}x (⚠️縮量防騙線)"
                fakeout_cls = "vol-warn"
                fakeout_note = f"【⚠️ 盤中防騙線提醒】股價雖升 {chg_pct:.1f}%，但推算全日量比僅 {rvol:.2f}x（明顯縮量），慎防無量虛升騙線，建議等 15:30 臨近收市確認。"
            else:
                fakeout_status = f"量比 {rvol:.2f}x (盤中觀察)"
                fakeout_cls = "vol-neutral"
                fakeout_note = f"【盤中觀察】目前尚未收市，量比 {rvol:.2f}x 屬正常水平，指標仍可能隨收市價變動。"
        else:
            session_badge = "已收市確認"
            if rvol >= 1.25:
                fakeout_status = f"量比 {rvol:.2f}x (放量確認)"
                fakeout_cls = "vol-ok"
                fakeout_note = f"【已收市確認】全日成交量比達 {rvol:.2f}x（高於20日均量），訊號具備真實資金支持。"
            elif rvol < 0.80 and chg_pct > 1.0:
                fakeout_status = f"量比 {rvol:.2f}x (縮量反彈)"
                fakeout_cls = "vol-warn"
                fakeout_note = f"【量價提醒】上日雖收升但量比僅 {rvol:.2f}x，後續需補量先能延續升勢。"
            else:
                fakeout_status = f"量比 {rvol:.2f}x (已收市)"
                fakeout_cls = "vol-neutral"
                fakeout_note = f"【已收市確認】日線已正式定型（量比 {rvol:.2f}x），指標無盤中變動風險。"

        swing_high_60 = float(df["High"].tail(60).max())
        swing_low_30 = float(df["Low"].tail(30).min())

        if close < boll_mid * 0.995:
            res1_price = boll_mid
            res1_label = "BOLL中軌"
        else:
            res1_price = boll_up
            res1_label = "BOLL上軌"

        res2_price = max(swing_high_60, res1_price)
        res2_label = "60日波段頂" if swing_high_60 >= res1_price else "通道延伸頂"

        if close >= boll_mid:
            sup1_price = boll_mid
            sup1_label = "BOLL中軌"
        else:
            sup1_price = boll_low
            sup1_label = "BOLL下軌"

        sup2_price = min(swing_low_30, sup1_price)
        sup2_label = "30日心理底" if swing_low_30 <= sup1_price else "通道底線"
        compare_unit = "較上日"

    res1_pct = round((res1_price - close) / close * 100, 1)
    res2_pct = round((res2_price - close) / close * 100, 1)
    sup1_pct = round((sup1_price - close) / close * 100, 1)
    sup2_pct = round((sup2_price - close) / close * 100, 1)

    rr_ratio = compute_reward_risk_ratio(close, res1_price, sup1_price)
    if rr_ratio > 0:
        if rr_ratio < 1.5:
            rr_note = f"（⚠️ 潛在賺蝕比約 1 : {rr_ratio:.1f}，距離上方阻力較近，慎防高追撞頂）"
        elif rr_ratio >= 2.0:
            rr_note = f"（潛在賺蝕比約 1 : {rr_ratio:.1f}，空間充裕）"
        else:
            rr_note = f"（潛在賺蝕比約 1 : {rr_ratio:.1f}）"
    else:
        rr_note = ""

    if total_score >= 8.0:
        style_label = "嚴格順勢精選"
        style_badge = "badge-strict"
    elif total_score >= 5.5:
        style_label = "寬鬆機會波段"
        style_badge = "badge-opp"
    else:
        style_label = "觀察名單"
        style_badge = "badge-watch"

    tf_prefix = "【週線長線 1W】" if is_weekly else ""
    raw_atr_pct = curr.get("ATR14_PCT") if hasattr(curr, "get") else None
    atr14_pct = round(float(raw_atr_pct), 2) if (raw_atr_pct is not None and pd.notna(raw_atr_pct) and float(raw_atr_pct) > 0) else None
    atr_risk_parity = compute_us_atr_risk_parity(close, atr14_pct) if (market == "US" and timeframe == "1d") else None
    summary_comment = (
        f"{tf_prefix}【{style_label}｜總分 {total_score}/10（{compare_unit} {prev_score}/10）】{fakeout_note} "
        f"1. BOLL：{det['boll_note']} "
        f"2. MACD：{det['macd_note']} "
        f"3. KDJ：{det['kdj_note']} "
        f"4. RSI：{det['rsi_note']} "
        f"【持倉參考】上行壓力留意 {res1_price:.2f}（{res1_label}，+{res1_pct}%）及前頂 {res2_price:.2f}（+{res2_pct}%）；"
        f"下行心理防守位留意 {sup1_price:.2f}（{sup1_label}，{sup1_pct}%）及近期低位 {sup2_price:.2f}（{sup2_pct}%）{rr_note}。"
    )

    return {
        "ticker": yf_ticker,
        "name": resolved_name,
        "market": market,
        "timeframe": timeframe,
        "close": round(close, 3),
        "chg_pct": round(chg_pct, 2),
        "total_score": total_score,
        "prev_score": prev_score,
        "score_diff": score_diff,
        "compare_unit": compare_unit,
        "session_badge": session_badge,
        "rvol": rvol,
        "rr_ratio": rr_ratio,
        "fakeout_status": fakeout_status,
        "fakeout_cls": fakeout_cls,
        "style_label": style_label,
        "style_badge": style_badge,
        "boll_score": det["boll_score"],
        "macd_score": det["macd_score"],
        "kdj_score": det["kdj_score"],
        "rsi_score": det["rsi_score"],
        "boll_max": det["boll_max"],
        "macd_max": det["macd_max"],
        "kdj_max": det["kdj_max"],
        "rsi_max": det["rsi_max"],
        "boll_tag": det["boll_tag"],
        "macd_tag": det["macd_tag"],
        "kdj_tag": det["kdj_tag"],
        "rsi_tag": det["rsi_tag"],
        "boll_mid": round(boll_mid, 2),
        "boll_up": round(boll_up, 2),
        "boll_low": round(boll_low, 2),
        "res1_price": round(res1_price, 2),
        "res1_label": res1_label,
        "res1_pct": res1_pct,
        "res2_price": round(res2_price, 2),
        "res2_label": res2_label,
        "res2_pct": res2_pct,
        "sup1_price": round(sup1_price, 2),
        "sup1_label": sup1_label,
        "sup1_pct": sup1_pct,
        "sup2_price": round(sup2_price, 2),
        "sup2_label": sup2_label,
        "sup2_pct": sup2_pct,
        "dif": round(dif, 3),
        "dea": round(dea, 3),
        "macd_hist": round(float(curr["MACD_HIST"]), 4),
        "prev_macd_hist": round(float(prev["MACD_HIST"]), 4),
        "k": round(k, 1),
        "d": round(d, 1),
        "j": round(j, 1),
        "rsi1": round(rsi1, 1),
        "atr14_pct": atr14_pct,
        "atr_risk_parity": atr_risk_parity,
        "divergence": divergence,
        "summary_comment": summary_comment,
        "chart_bars": extract_recent_chart_bars(df, 45),
        "df": df,
    }


def apply_market_dual_track_scoring(res: dict, sig: dict) -> None:
    """根據港美股回測驗證結果，套用各自市場評分尺與無術語白話點評（僅作用於日線 1D）。"""
    if not isinstance(res, dict) or not isinstance(sig, dict):
        return
    if res.get("timeframe") != "1d":
        return

    mkt = str(res.get("market", "US")).upper()
    raw_score = float(res.get("total_score", 0.0))
    prev_score = float(res.get("prev_score", raw_score))
    close = float(res.get("close", 0.0))
    boll_mid = float(res.get("boll_mid", 0.0))
    res1_price = float(res.get("res1_price", 0.0))
    sup1_price = float(res.get("sup1_price", 0.0))
    rvol = float(res.get("rvol", 1.0))

    trend_ok = bool(sig.get("trend_ok"))
    rs_val = sig.get("rs_value")
    vcp_tight = bool(sig.get("vcp_tight"))
    near_sma20 = bool(sig.get("near_sma20"))

    final_score = raw_score
    market_rule_note = ""

    if mkt == "HK":
        stop_8pct = round(close * 0.92, 2) if close > 0 else 0.0
        effective_stop = max(sup1_price, stop_8pct) if sup1_price > 0 else stop_8pct
        rr_ratio = compute_reward_risk_ratio(close, res1_price, effective_stop)
        res["rr_ratio"] = rr_ratio
        rr_warn = (
            f"【⚠️ 賺蝕空間提醒】距離第一阻力 {res1_price:.2f} 空間有限，潛在賺蝕比僅 1 : {rr_ratio:.1f}，切忌高追。"
            if (0 < rr_ratio < 1.5) else ""
        )

        rs_desc = f"跑贏盈富 {rs_val:+.1f}%" if (rs_val is not None and rs_val > 0) else (
            f"跑輸盈富 {rs_val:+.1f}%" if rs_val is not None else "大市強弱數據不足"
        )
        dist_mid_pct = ((close - boll_mid) / boll_mid * 100.0) if (close > 0 and boll_mid > 0) else 999.0
        dif_v = float(res.get("dif", 0.0))
        dea_v = float(res.get("dea", 0.0))
        hist_v = float(res.get("macd_hist", dif_v - dea_v))
        prev_hist_v = float(res.get("prev_macd_hist", hist_v))
        rsi1_v = float(res.get("rsi1", 50.0))
        rs20_v = float(rs_val) if rs_val is not None else -999.0

        # 2 年港股回測驗證（扣 0.35% 雙邊印花稅）：初段放量突破 (0%~+12% 距20MA) 21d 勝率 54.1% / PF 1.22；>20% 高追勝率跌至 29.9%
        is_hk_early_breakout = (
            (0.0 <= dist_mid_pct <= 12.0)
            and (dif_v > dea_v)
            and (hist_v >= prev_hist_v)
            and (rvol >= 1.3)
            and (rs20_v >= 5.0)
            and (55.0 <= rsi1_v <= 78.0)
        )
        is_hk_overheated_leader = (dist_mid_pct > 12.0) and (dif_v > dea_v) and (rs20_v >= 15.0)
        res["hk_early_breakout"] = bool(is_hk_early_breakout)
        res["hk_overheated_leader"] = bool(is_hk_overheated_leader)

        if trend_ok:
            final_score = min(10.0, round(raw_score + 0.5, 1))
            market_rule_note = (
                f"【🇭🇰 港股中期趨勢確認 +0.5 分】股價穩企 50 日中期線上方且近 20 日{rs_desc}，符合港股順勢標準；"
                f"若進場，建議嚴格以買入價 -8%（現價參考約 {stop_8pct:.2f}）作為硬止損底線。{rr_warn}"
            )
        elif is_hk_early_breakout:
            market_rule_note = (
                f"【🔥 港股放量起爆初段】剛突破／企穩 20 日線（+{dist_mid_pct:.1f}%）且量比 {rvol:.2f}x 配合（近 20 日{rs_desc}，回測勝率 54.1% / PF 1.22）；"
                f"如參與波段須嚴守 -8%（約 {stop_8pct:.2f}）富途 OCO 止損。{rr_warn}"
            )
        else:
            market_rule_note = (
                f"【🇭🇰 港股反彈觀察（未達中期趨勢）】目前未同時滿足「企穩 50 日線」及「跑贏盈富」（近 20 日{rs_desc}），"
                f"可保留作反彈跟進但宜控制注碼，切忌重倉；如短線參與必須嚴守 -8%（約 {stop_8pct:.2f}）止損。{rr_warn}"
            )
    else:
        rr_ratio = compute_reward_risk_ratio(close, res1_price, sup1_price)
        res["rr_ratio"] = rr_ratio
        rr_warn = (
            f"【⚠️ 賺蝕空間提醒】現價貼近第一阻力 {res1_price:.2f}，潛在賺蝕比僅 1 : {rr_ratio:.1f}，宜等回落靠近 20 日線或放量突破後再部署。"
            if (0 < rr_ratio < 1.5) else ""
        )

        rs_desc = f"跑贏標普 {rs_val:+.1f}%" if (rs_val is not None and rs_val > 0) else (
            f"跑輸標普 {rs_val:+.1f}%" if rs_val is not None else "大市強弱數據不足"
        )
        bonus = 0.0
        if trend_ok:
            bonus += 0.5
            if vcp_tight:
                bonus += 0.5
        final_score = min(10.0, round(raw_score + bonus, 1))

        if near_sma20:
            entry_tip = f"現價貼近 20 日平均線（{boll_mid:.2f}）支持位，可留意企穩表現分注考慮，唔使高追。"
        elif close > boll_mid * 1.04:
            entry_tip = f"現價已升離 20 日平均線（{boll_mid:.2f}）較遠，切忌盲目高追，宜等股價回落靠近 20 日線企穩先考慮。"
        elif rvol >= 1.25:
            entry_tip = "今日成交量明顯放大，屬放量轉強訊號，可留意突破近期阻力位後嘅順勢跟進機會。"
        else:
            entry_tip = "現價處於 20 日平均線附近整固，宜等成交量放大並企穩阻力位先確認跟進。"

        if trend_ok and vcp_tight:
            market_rule_note = (
                f"【🇺🇸 美股強勢領頭羊 +{bonus:.1f} 分】中長線上升趨勢完整、近 3 個月{rs_desc}，且近期波幅明顯收窄蓄勢；{entry_tip}{rr_warn}"
            )
        elif trend_ok:
            market_rule_note = (
                f"【🇺🇸 美股強勢趨勢 +{bonus:.1f} 分】中長線上升趨勢完整且近 3 個月{rs_desc}；{entry_tip}{rr_warn}"
            )
        else:
            market_rule_note = (
                f"【🇺🇸 美股波段觀察】目前未完全符合中長線領頭羊條件（近 3 個月{rs_desc}），主要按四關短線指標評估；{entry_tip}{rr_warn}"
            )

    res["raw_four_gate_score"] = raw_score
    res["total_score"] = final_score
    res["score_diff"] = round(final_score - prev_score, 1)

    if final_score >= 8.0:
        res["style_label"] = "嚴格順勢精選"
        res["style_badge"] = "badge-strict"
    elif final_score >= 5.5:
        res["style_label"] = "寬鬆機會波段"
        res["style_badge"] = "badge-opp"
    else:
        res["style_label"] = "觀察名單"
        res["style_badge"] = "badge-watch"

    old_comment = res.get("summary_comment", "")
    updated_header = f"【{res['style_label']}｜總分 {final_score}/10（{res.get('compare_unit', '較上日')} {prev_score}/10）】{market_rule_note} "
    if "】" in old_comment:
        rest_comment = old_comment.split("】", 1)[1].lstrip()
        res["summary_comment"] = updated_header + rest_comment
    else:
        res["summary_comment"] = updated_header + old_comment


def build_plotly_html_snippet(result: dict) -> str:
    """生成單隻股票嘅四合一互動 Plotly 圖表 HTML 片段 (自動適配日線 1D 或週線 1W)"""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    df = result["df"]
    dates = df.index.strftime("%Y-%m-%d")
    is_weekly = (result.get("timeframe") == "1wk")
    tf_tag = " [週線 1W]" if is_weekly else ""
    boll_title = "BOLL(20週)" if is_weekly else "BOLL(20,2)"
    title_name = f"{result['ticker']} {result['name']}{tf_tag}" if result["name"] != result["ticker"] else f"{result['ticker']}{tf_tag}"

    fig = make_subplots(
        rows=4,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.03,
        row_heights=[0.46, 0.18, 0.18, 0.18],
        subplot_titles=(
            f"{title_name} - K線 & {boll_title}｜上行壓力 {result['res1_price']} / 下行防守 {result['sup1_price']}",
            "MACD (12,26,9)",
            "KDJ (9,3,3)",
            "RSI (6,12,24)",
        ),
    )

    fig.add_trace(
        go.Candlestick(
            x=dates,
            open=df["Open"],
            high=df["High"],
            low=df["Low"],
            close=df["Close"],
            increasing_line_color="#00c853",
            decreasing_line_color="#ff5252",
            name="K線",
        ),
        row=1,
        col=1,
    )
    fig.add_trace(go.Scatter(x=dates, y=df["BOLL_UPPER"], line=dict(color="#ffd54f", width=1), name="BOLL上軌"), row=1, col=1)
    fig.add_trace(go.Scatter(x=dates, y=df["BOLL_MID"], line=dict(color="#ce93d8", width=1.3), name="BOLL中軌"), row=1, col=1)
    fig.add_trace(go.Scatter(x=dates, y=df["BOLL_LOWER"], line=dict(color="#4fc3f7", width=1), name="BOLL下軌"), row=1, col=1)

    hist_colors = ["#00c853" if v >= 0 else "#ff5252" for v in df["MACD_HIST"]]
    fig.add_trace(go.Bar(x=dates, y=df["MACD_HIST"], marker_color=hist_colors, name="MACD柱"), row=2, col=1)
    fig.add_trace(go.Scatter(x=dates, y=df["DIF"], line=dict(color="#ffb74d", width=1.2), name="DIF"), row=2, col=1)
    fig.add_trace(go.Scatter(x=dates, y=df["DEA"], line=dict(color="#4fc3f7", width=1.2), name="DEA"), row=2, col=1)

    fig.add_trace(go.Scatter(x=dates, y=df["K"], line=dict(color="#ffd54f", width=1.2), name="K"), row=3, col=1)
    fig.add_trace(go.Scatter(x=dates, y=df["D"], line=dict(color="#4fc3f7", width=1.2), name="D"), row=3, col=1)
    fig.add_trace(go.Scatter(x=dates, y=df["J"], line=dict(color="#ce93d8", width=1.2), name="J"), row=3, col=1)
    fig.add_hline(y=80, line_dash="dot", line_color="rgba(255,255,255,0.3)", row=3, col=1)
    fig.add_hline(y=20, line_dash="dot", line_color="rgba(255,255,255,0.3)", row=3, col=1)

    fig.add_trace(go.Scatter(x=dates, y=df["RSI1"], line=dict(color="#ffd54f", width=1.3), name="RSI1(6)"), row=4, col=1)
    fig.add_trace(go.Scatter(x=dates, y=df["RSI2"], line=dict(color="#4fc3f7", width=1.0), name="RSI2(12)"), row=4, col=1)
    fig.add_hline(y=70, line_dash="dot", line_color="rgba(255,82,82,0.4)", row=4, col=1)
    fig.add_hline(y=50, line_dash="dot", line_color="rgba(255,255,255,0.3)", row=4, col=1)
    fig.add_hline(y=30, line_dash="dot", line_color="rgba(0,200,83,0.4)", row=4, col=1)

    fig.update_layout(
        template="plotly_dark",
        height=640,
        margin=dict(l=40, r=20, t=35, b=25),
        showlegend=False,
        xaxis_rangeslider_visible=False,
        paper_bgcolor="#161b22",
        plot_bgcolor="#0d1117",
    )
    fig.update_xaxes(type="category", nticks=8)

    return fig.to_html(full_html=False, include_plotlyjs=False)
