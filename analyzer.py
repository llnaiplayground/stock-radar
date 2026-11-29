# -*- coding: utf-8 -*-
"""
analyzer.py - 核心技術指標計算、10分制評分、粵語白話評語及互動圖表生成引擎
（此模組可同時供每日自動掃描器 daily_scanner.py 及未來互動網頁 app.py 共用）
"""

import time
import numpy as np
import pandas as pd
import yfinance as yf
import plotly.graph_objects as go
from plotly.subplots import make_subplots

# ==========================================
# 頂部設定常數 (User Configurable Constants)
# ==========================================
HISTORY_PERIOD = "6mo"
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


def normalize_ticker_for_yf(ticker: str) -> str:
    """將 TradingView 或簡寫代號轉換為 yfinance 格式 (例如 HKEX:700 -> 0700.HK)"""
    t = ticker.strip().upper()
    if ":" in t:
        exchange, sym = t.split(":", 1)
        if exchange == "HKEX":
            return f"{sym.zfill(4)}.HK"
        return sym.replace(".", "-")
    if t.endswith(".HK"):
        code = t.replace(".HK", "")
        return f"{code.zfill(4)}.HK"
    if t.isdigit():
        return f"{t.zfill(4)}.HK"
    return t.replace(".", "-")


def fetch_ohlcv(yf_ticker: str, period: str = HISTORY_PERIOD) -> pd.DataFrame:
    """帶重試機制下載歷史日線數據"""
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            df = yf.download(yf_ticker, period=period, interval="1d", progress=False, auto_adjust=False)
            if df is not None and not df.empty:
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)
                df = df.dropna(subset=["Close", "High", "Low"]).copy()
                if len(df) >= 40:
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

    # 3. KDJ (9, 3, 3) - 採用標準 SMA(1/3) 遞推算法對齊富途牛牛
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

    # 4. RSI (6, 12, 24) - Wilder's Smoothing
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    for idx, p in enumerate(RSI_PERIODS, start=1):
        avg_gain = gain.ewm(alpha=1.0 / p, adjust=False).mean()
        avg_loss = loss.ewm(alpha=1.0 / p, adjust=False).mean()
        rs = avg_gain / avg_loss.replace(0, np.nan)
        data[f"RSI{idx}"] = (100 - (100 / (1 + rs))).fillna(50.0)

    return data


def detect_rsi_divergence(df: pd.DataFrame, lookback: int = 25) -> str:
    """檢測近 25 個交易日內有否出現 RSI1 頂背離或底背離"""
    if len(df) < lookback + 5:
        return "無明顯背離"
    sub = df.tail(lookback)
    half = lookback // 2
    first_half = sub.iloc[:half]
    second_half = sub.iloc[half:]

    # 頂背離檢查：後半段股價創更高高點，但 RSI1 高點反而降低
    p_high1, p_high2 = first_half["High"].max(), second_half["High"].max()
    r_high1, r_high2 = first_half["RSI1"].max(), second_half["RSI1"].max()
    if p_high2 > p_high1 * 1.01 and r_high2 < r_high1 - 3.0 and r_high1 > 62:
        return "頂背離警告"

    # 底背離檢查：後半段股價創更低低點，但 RSI1 低點反而抬高
    p_low1, p_low2 = first_half["Low"].min(), second_half["Low"].min()
    r_low1, r_low2 = first_half["RSI1"].min(), second_half["RSI1"].min()
    if p_low2 < p_low1 * 0.99 and r_low2 > r_low1 + 3.0 and r_low1 < 38:
        return "底背離支持"

    return "無明顯背離"


def evaluate_stock(yf_ticker: str, display_name: str = "", market: str = "US") -> dict:
    """執行完整流水線評分 (10分制) 與粵語教學評語生成"""
    df_raw = fetch_ohlcv(yf_ticker)
    if df_raw.empty:
        return {}

    df = calculate_indicators(df_raw)
    if len(df) < 30 or pd.isna(df["BOLL_MID"].iloc[-1]):
        return {}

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
    hist = float(curr["MACD_HIST"])
    prev_dif = float(prev["DIF"])
    prev_dea = float(prev["DEA"])

    k = float(curr["K"])
    d = float(curr["D"])
    j = float(curr["J"])
    prev_k = float(prev["K"])
    prev_d = float(prev["D"])

    rsi1 = float(curr["RSI1"])
    rsi2 = float(curr["RSI2"])
    rsi3 = float(curr["RSI3"])
    divergence = detect_rsi_divergence(df)

    # ==========================================
    # 10 分制流水線評分邏輯
    # ==========================================
    # 1. BOLL 賽道 (滿分 2.0 分)
    if close >= boll_mid and close <= boll_up * 1.01:
        boll_score = 2.0
        boll_tag = "企穩中軌強勢區"
        boll_note = f"現價 {close:.2f} 企穩喺布林中軌 ({boll_mid:.2f}) 之上，處於強勢賽道，上方阻力留意上軌 {boll_up:.2f}。"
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

    # 2. MACD 大方向 - 第一關 (滿分 3.0 分)
    macd_golden_cross = (prev_dif <= prev_dea) and (dif > dea)
    if dif > 0 and dea > 0 and dif > dea:
        macd_score = 3.0
        macd_tag = "零軸上多頭確認"
        macd_note = f"DIF ({dif:.2f}) 與 DEA ({dea:.2f}) 穩企 0 軸以上且多頭排列，大方向明確向上（第一關完全過關）。"
    elif dif > 0 and dea > 0 and dif <= dea and hist > float(prev["MACD_HIST"]):
        macd_score = 2.0
        macd_tag = "零軸上回調靠攏"
        macd_note = f"兩線仍企穩 0 軸以上強勢區，紅柱收窄準備再次金叉（典型強勢股空中加油）。"
    elif dif <= 0 and (macd_golden_cross or (dif > dea and hist > 0)):
        macd_score = 1.0
        macd_tag = "零軸下超賣反彈"
        macd_note = f"DIF ({dif:.2f}) 仍處 0 軸以下負數區，目前金叉僅屬跌深技術反彈，大趨勢尚未完全轉牛。"
    else:
        macd_score = 0.0
        macd_tag = "空頭或弱勢整理"
        macd_note = f"DIF ({dif:.2f}) 低於 DEA ({dea:.2f}) 且動能未轉強，大方向仍需時間修復。"

    # 3. KDJ 買入時機 - 第二關 (滿分 3.0 分)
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

    # 4. RSI 氣力與背離 - 第三關 (滿分 2.0 分)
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

    total_score = round(boll_score + macd_score + kdj_score + rsi_score, 1)

    if total_score >= 8.0:
        style_label = "嚴格順勢精選"
        style_badge = "badge-strict"
    elif total_score >= 5.5:
        style_label = "寬鬆機會波段"
        style_badge = "badge-opp"
    else:
        style_label = "觀察名單"
        style_badge = "badge-watch"

    summary_comment = (
        f"【{style_label}｜總分 {total_score}/10】"
        f"1. BOLL：{boll_note} "
        f"2. MACD：{macd_note} "
        f"3. KDJ：{kdj_note} "
        f"4. RSI：{rsi_note}"
    )

    return {
        "ticker": yf_ticker,
        "name": display_name or yf_ticker,
        "market": market,
        "close": round(close, 3),
        "chg_pct": round(chg_pct, 2),
        "total_score": total_score,
        "style_label": style_label,
        "style_badge": style_badge,
        "boll_score": boll_score,
        "macd_score": macd_score,
        "kdj_score": kdj_score,
        "rsi_score": rsi_score,
        "boll_tag": boll_tag,
        "macd_tag": macd_tag,
        "kdj_tag": kdj_tag,
        "rsi_tag": rsi_tag,
        "boll_mid": round(boll_mid, 2),
        "boll_up": round(boll_up, 2),
        "boll_low": round(boll_low, 2),
        "dif": round(dif, 3),
        "dea": round(dea, 3),
        "k": round(k, 1),
        "d": round(d, 1),
        "j": round(j, 1),
        "rsi1": round(rsi1, 1),
        "divergence": divergence,
        "summary_comment": summary_comment,
        "df": df.tail(65),  # 保留最近 65 個交易日供畫圖
    }


def build_plotly_html_snippet(result: dict) -> str:
    """生成單隻股票嘅四合一互動 Plotly 圖表 HTML 片段"""
    df = result["df"]
    dates = df.index.strftime("%Y-%m-%d")

    fig = make_subplots(
        rows=4,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.03,
        row_heights=[0.46, 0.18, 0.18, 0.18],
        subplot_titles=(
            f"{result['ticker']} {result['name']} - K線 & BOLL(20,2)",
            "MACD (12,26,9)",
            "KDJ (9,3,3)",
            "RSI (6,12,24)",
        ),
    )

    # Row 1: Candlestick + BOLL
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

    # Row 2: MACD
    hist_colors = ["#00c853" if v >= 0 else "#ff5252" for v in df["MACD_HIST"]]
    fig.add_trace(go.Bar(x=dates, y=df["MACD_HIST"], marker_color=hist_colors, name="MACD柱"), row=2, col=1)
    fig.add_trace(go.Scatter(x=dates, y=df["DIF"], line=dict(color="#ffb74d", width=1.2), name="DIF"), row=2, col=1)
    fig.add_trace(go.Scatter(x=dates, y=df["DEA"], line=dict(color="#4fc3f7", width=1.2), name="DEA"), row=2, col=1)

    # Row 3: KDJ
    fig.add_trace(go.Scatter(x=dates, y=df["K"], line=dict(color="#ffd54f", width=1.2), name="K"), row=3, col=1)
    fig.add_trace(go.Scatter(x=dates, y=df["D"], line=dict(color="#4fc3f7", width=1.2), name="D"), row=3, col=1)
    fig.add_trace(go.Scatter(x=dates, y=df["J"], line=dict(color="#ce93d8", width=1.2), name="J"), row=3, col=1)
    fig.add_hline(y=80, line_dash="dot", line_color="rgba(255,255,255,0.3)", row=3, col=1)
    fig.add_hline(y=20, line_dash="dot", line_color="rgba(255,255,255,0.3)", row=3, col=1)

    # Row 4: RSI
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
