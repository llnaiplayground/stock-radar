# -*- coding: utf-8 -*-
"""
grok_bridge.py - 零人手搬字自動化橋樑（Local Radar ⇄ Grok Bot / GitHub API / Telegram FUTU_SYNC）
功能：
1. 直推 Grok Bot Webhook（當 secrets.json 設定 GROK_WEBHOOK_URL 時，新訊號即時自動觸發 Grok 分析富途持倉與新聞）
2. 免安裝 Git 透過 GitHub REST API 自動上傳 ai_digest.txt / live_signals.txt / index.html（需設定 GITHUB_PAT）
3. 自動解析 [FUTU_SYNC_FOR_ANTIGRAVITY] 區塊（支援從 Telegram Bot 對話自動讀取轉發訊息，自動更新持倉、現金與 trades_ledger.csv）
所有金鑰與個人資產金額僅存於倉庫外 %LOCALAPPDATA%/stock-radar/ 目錄，確保公開倉庫 0 私隱洩漏。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
from datetime import datetime, time as dt_time
from zoneinfo import ZoneInfo

import requests

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from analyzer import normalize_ticker_for_yf  # noqa: E402
from hk_intraday_radar import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, _load_local_secret, _post_telegram_message  # noqa: E402
from trade_ledger import PERSONAL_SOURCE_KEYWORDS, close_trade, load_trades, normalize_trade_source, record_trade  # noqa: E402

HK_TZ = ZoneInfo("Asia/Hong_Kong")
LOCAL_APPDATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "stock-radar",
)
PORTFOLIO_STATE_PATH = os.path.join(LOCAL_APPDATA_DIR, "portfolio_state.json")
GROK_DECISIONS_HISTORY_PATH = os.path.join(LOCAL_APPDATA_DIR, "grok_decisions_history.jsonl")
HK_DAYTIME_GROK_STATE_PATH = os.path.join(LOCAL_APPDATA_DIR, "hk_daytime_grok_state.json")
MACRO_EVENTS_CACHE_PATH = os.path.join(PROJECT_DIR, "macro_events.json")
LIVE_SIGNALS_PATH = os.path.join(PROJECT_DIR, "live_signals.txt")

GITHUB_OWNER = "llnaiplayground"
GITHUB_REPO = "stock-radar"
DEFAULT_FUTU_SYNC_RAW_URL = f"https://raw.githubusercontent.com/{GITHUB_OWNER}/{GITHUB_REPO}/main/futu_sync.txt"
DEFAULT_AI_DIGEST_RAW_URL = f"https://raw.githubusercontent.com/{GITHUB_OWNER}/{GITHUB_REPO}/main/ai_digest.txt"
MAX_HK_DAYTIME_GROK_ALERTS = 2

FUTU_SYNC_BLOCK_RE = re.compile(
    r"\[FUTU_SYNC_FOR_ANTIGRAVITY\](.*?)\[/FUTU_SYNC_FOR_ANTIGRAVITY\]",
    re.DOTALL | re.IGNORECASE,
)


def load_portfolio_state(
    default_equity_hkd: float = 400_000.0,
    default_cash_hkd: float = 200_000.0,
    state_path: str = PORTFOLIO_STATE_PATH,
) -> dict:
    """從倉庫外本機狀態檔讀取最新總資產、可用現金與最後同步日期"""
    state = {
        "equity_hkd": default_equity_hkd,
        "cash_hkd": default_cash_hkd,
        "updated_date": "",
        "last_tg_update_id": 0,
    }
    if state_path and os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                state.update(saved)
        except Exception:
            pass
    return state


def save_portfolio_state(state: dict, state_path: str = PORTFOLIO_STATE_PATH) -> None:
    if not state_path:
        return
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def build_grok_decision_prompt(event_type: str, summary_text: str, now_hk: str) -> str:
    """組裝餵給 Grok Bot 的結構化決策指令：依『系統規則熱更新』、『現倉紅燈』、『動態OCO調整』或『新候選排雷換馬』自動切換精準焦點"""
    if "規則自動熱更新" in event_type:
        return f"【Stock-Radar 系統策略規則自動熱更新｜{now_hk}】\n{summary_text}"

    if "紅燈" in event_type:
        return (
            f"【Stock-Radar 現倉緊急警報觸發：{event_type}｜{now_hk}】\n"
            f"以下現有持倉剛於盤中／巡檢觸發「🔴 紅燈警戒（跌穿防守位、逼近止蝕或結構轉弱）」，請嚴格按 3 步回覆（精簡直接）：\n"
            f"1) 【查富途實盤與止蝕單】：即時讀取富途 OpenD 核對該紅燈持倉的最新現價、盈虧回報率%及止蝕單狀態（有否漏掛或錯掛觸價市價單）。\n"
            f"2) 【查突發新聞判斷去留】：即時檢索財經新聞、公告與 X，查明下跌屬「突發基本面利空／配股／業績爆雷」抑或「隨大市正常震盪回調」。\n"
            f"3) 【明確去留結論與落單卡】：第一行直接寫明「🚨 建議即時限價沽出離場（或順勢換入 ai_digest.txt 第3/4區即食強股）」抑或「🛡️ 暫無實質利空，嚴守 Stop-Limit 止蝕位續觀望」，並附上可直接照抄的富途 Limit 沽出或 Stop-Limit 修正行動卡！\n\n"
            f"--- 以下為觸發紅燈之持倉明細 ---\n{summary_text}"
        )

    if "動態OCO" in event_type:
        return (
            f"【Stock-Radar 現倉動態 OCO 止賺止損調整觸發：{event_type}｜{now_hk}】\n"
            f"以下現有持倉剛觸發 2 年回測驗證之「動態 OCO 上調捉長牛／轉弱下調快閃」條件，請嚴格按 3 步回覆（350 字內，黑白分明）：\n"
            f"1) 【核對富途 OpenD 現有 OCO 價位】：即時讀取該持倉目前掛緊嘅止賺價與止蝕價。若現有掛單已經改到接近建議新價（相差 <=3%），直接回覆「✅ 富途現有 OCO 已到位，無須再改單」即可。\n"
            f"2) 【聯網查最新新聞與催化／暗雷】：\n"
            f"   - 若屬「🚀 強勢階梯上調（+10%➔+24%+鎖利5% 或 +18%➔+38%+鎖利8%）」：查證無突發配股／減持／財報地雷後，確認上調止賺兼推高止損鎖利；萬一查出剛爆出實質不利消息，則改為建議下調止賺鎖定現有利潤！\n"
            f"   - 若屬「⚠️ 不利消息下調快閃（僅限真基本面利空）」：港美已統一停用純技術第 3 日破線／縮量下調止賺（避免破壞 ATR 2.5x 防洗盤止蝕）；僅於查獲配股／減持／盈警／大客砍單／重大政策逆風等實質利空時，才建議下調止賺趁反彈離場。\n"
            f"3) 【輸出唯一富途 OCO 修改卡（手機分行格式，先寫股票編號，止蝕、止賺、條件、理由各自獨立一行，嚴禁擠成一段）】：\n"
            f"📌 代號（X 股｜修改 OCO 掛單）\n"
            f"• 止蝕：舊價 ➔ 新價（觸價限價｜無改動寫「維持 舊價」）\n"
            f"• 止賺：舊價 ➔ 新價（限價｜無改動寫「維持 舊價」）\n"
            f"• 條件：GTC｜允許盤前盤後（港股為正規盤，勿勾夜盤）\n"
            f"• 理由：一句短話（25字內）\n\n"
            f"--- 以下為觸發動態 OCO 調整之持倉明細 ---\n{summary_text}"
        )

    return (
        f"【Stock-Radar 自動訊號觸發：{event_type}｜{now_hk}】\n"
        f"請嚴格按最新策略規則（`latest_rules.md`）極速審核後回覆（優先直讀你 20:30 預製的 `/home/box/stock-desk/cache/today_prep.md` 快取免重查舊聞，30 秒內出卡、500字內）：\n"
        f"1) 【先審視富途現倉與可用現金（識破富途 OCO 實況 ＆ 核對動態 OCO 上調 ＆ 滿 21 交易日美股／港轉美評估）】：優先採用 `today_prep.md` 預檢快照並對一下富途 OpenD 最新可用現金及各持倉回報率%。⚠️注意：富途 OCO 二選一單在 OpenD 不顯示 OCO 標籤、不支援夜盤且預設觸發價==限價；凡同一持倉已有同股數止賺+止蝕雙單，一律視為「✅ OCO 已掛妥無須改單」，嚴禁要求下調 0.5% 限價或止賺補勾夜盤！⚠️唯一例外：若下方訊號中任何持倉標註「一階上調OCO / 二階上調OCO（v3.10 已停用純技術轉弱下調）」，必須核對富途 OpenD 實際止賺止損價——已改到位（相差 <=3%）須明寫一句「✅ [代號] 富途 OCO 已到位免改」，未到位則必須出 5 行改單卡！另留意 `ai_digest.txt` 第 5 區之 `⏰滿21交易日到期評估` 非 ETF 美股（結合新聞評估落袋換馬或特強續抱）及 `[🔄港轉美候選]` 港股（僅當美股偏強且有排雷通過之即食強股時，列明 21 日達 `+15%` 機率與 `0.24%–0.54%` 轉倉成本勸轉美股；嚴禁勸沽 `[✅港股空間達標]` 強股）。\n"
        f"2) 【新聞排雷（踩雷一票否決）與 S2 三級大市＋富途盤口微調】：若候選股已在 `today_prep.md` 預查直接引用，僅補查新上榜股近 30 日有否公司增發抽水/配股/供股、港股大股東配售、收購鎖價、14 日財報雷區及當晚宏觀數據衝擊（踩中即判 ❌ 建議唔買（一票否決）；美股高層個人例行 10b5-1/Form 4 賣股不否決；Form 4 Code P 高層真金增持優先加分；嚴禁用美股四關低分否決）。按 S2 大市政權決定力度：🟢SPY>=20MA 標準倉(1%風險)｜🟡SPY 20~50MA 黃金回踩區必須建議「半注(0.5%風險)試倉買入」勿罷買｜🔴SPY<50MA 日線暫停新開倉留現金。若處正規開市時段且建議買入，順手看一眼富途 OpenD 十檔買賣盤：若上方 +0.5% 內有巨型賣盤牆頂住，自動將 Limit 買入價微調至賣牆下方或貼近 VWAP 支撐位。\n"
        f"3) 【現金緩衝(>=10%)與現金不足換馬優先序】：嚴禁自創「20%現金硬底線」否決已通過排雷之 Tier A 強股！只要可用現金買入後仍保留 >=10% 緩衝即可直接現金開倉；僅當不足 10% 緩衝時，才從非 ETF 現倉同步評估「最低回報（回報率%最低或紅燈轉弱）」、「已滿 21 交易日且動能轉平之美股非 ETF 持倉」及 `[🔄港轉美候選]` 港股作為優先換馬來源，扣除換倉成本後新股明顯更優才建議「🔄 先沽舊股再換馬買入」。\n"
        f"4) 【黑白分明三段式回覆・禁止靜默鐵律 ＋ Gist 紀錄】：①【現倉現金審視＆大市定調】➔ ②【候選股排雷與明確結論】➔ ③【今日你需親手執行的富途操作】（⚠️已掛妥不變的現倉單與 ❌否決股嚴禁出卡覆述！有動作必須採用手機分行卡：第一行先寫 `📌 代號（X股｜動作）`，接著 `• 止蝕：`、`• 止賺：`、`• 條件：`、`• 理由：` 各自獨立成行、嚴禁數字與理由擠成一段；若無動作只寫一句「🙌 今日無須在富途執行任何買賣或改單操作。」）。⚠️禁止靜默鐵律：凡收到本 Webhook（不論平日或週六），一律必須回覆明確結論報平安，絕不可靜默不覆令用戶猜測！回覆後順手將今次候選股評語 PATCH 入 Secret Gist `grok_decisions.jsonl`。\n\n"
        f"--- 以下為 Stock-Radar 候選訊號（已經本機即時真價核實）---\n{summary_text}"
    )


def _append_webhook_delivery_log(event_type: str, status_str: str, resp_preview: str = "") -> None:
    """於倉庫外 %LOCALAPPDATA%/stock-radar/webhook_delivery.log 記錄無密碼 Webhook 投遞黑盒日誌，方便追查背景排程"""
    log_path = os.path.join(LOCAL_APPDATA_DIR, "webhook_delivery.log")
    now_s = datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M:%S HKT")
    clean_prev = (resp_preview or "").replace("\n", " ").replace("\r", " ")[:180]
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"{now_s} | {event_type} | {status_str} | {clean_prev}\n")
    except Exception:
        pass


def push_to_grok_webhook(
    event_type: str,
    summary_text: str,
    candidates: list[dict] | None = None,
    webhook_url: str | None = None,
) -> bool:
    """將最新選股訊號或晨間早報直接 POST 至 Grok Bot Webhook Routine，免除人手由 TG 複製貼上"""
    url = (webhook_url if webhook_url is not None else _load_local_secret("GROK_WEBHOOK_URL")).strip()
    if not url:
        return False

    raw_secret = _load_local_secret("GROK_WEBHOOK_SECRET").strip().strip("'\"")
    if raw_secret.lower().startswith("authorization:"):
        raw_secret = raw_secret.split(":", 1)[1].strip()
    if raw_secret.lower().startswith("bearer "):
        raw_secret = raw_secret[7:].strip()

    headers = {"Content-Type": "application/json", "User-Agent": "Stock-Radar-Local/1.0"}
    if raw_secret:
        headers["Authorization"] = f"Bearer {raw_secret}"
        headers["X-Webhook-Secret"] = raw_secret

    now_hk = datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M HKT")
    prompt_for_grok = build_grok_decision_prompt(event_type, summary_text, now_hk)
    payload = {
        "event": event_type,
        "timestamp": now_hk,
        "prompt": prompt_for_grok,
        "text": prompt_for_grok,
        "message": prompt_for_grok,
        "content": prompt_for_grok,
        "candidates": candidates or [],
    }
    try:
        resp = requests.post(url, json=payload, headers=headers, timeout=15)
        if 200 <= resp.status_code < 300:
            print(f"[OK] 已自動推送訊號至 Grok Bot Webhook ({event_type})")
            _append_webhook_delivery_log(event_type, f"HTTP {resp.status_code}", resp.text)
            return True
        print(f"[WARN] Grok Webhook 回應狀態碼 HTTP {resp.status_code}：{resp.text[:160]}")
        _append_webhook_delivery_log(event_type, f"HTTP {resp.status_code}", resp.text)
    except Exception as exc:
        print(f"[WARN] 推送 Grok Webhook 失敗：{exc}")
        _append_webhook_delivery_log(event_type, "EXC", str(exc))
    return False


def upload_file_to_github_api(
    local_path: str,
    repo_rel_path: str,
    commit_msg: str = "",
    github_pat: str | None = None,
) -> bool:
    """免安裝 Git，直接透過 GitHub REST API (HTTPS 443) 更新倉庫內純文字或網頁檔供 Grok Raw URL 讀取"""
    token = (github_pat if github_pat is not None else _load_local_secret("GITHUB_PAT")).strip()
    if not token or not os.path.exists(local_path):
        return False

    api_url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/contents/{repo_rel_path.lstrip('/')}"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        with open(local_path, "rb") as f:
            raw_bytes = f.read()
        b64_content = base64.b64encode(raw_bytes).decode("ascii")

        sha = None
        get_resp = requests.get(api_url, headers=headers, timeout=12)
        if get_resp.status_code == 200:
            sha = get_resp.json().get("sha")

        body = {
            "message": commit_msg or f"chore: auto sync {repo_rel_path} [skip ci]",
            "content": b64_content,
            "branch": "main",
        }
        if sha:
            body["sha"] = sha

        put_resp = requests.put(api_url, headers=headers, json=body, timeout=20)
        if put_resp.status_code in (200, 201):
            print(f"[OK] 已透過 GitHub API 自動同步：{repo_rel_path}")
            return True
        print(f"[WARN] GitHub API 同步 {repo_rel_path} 失敗 (HTTP {put_resp.status_code})")
    except Exception as exc:
        print(f"[WARN] GitHub API 上傳異常 ({repo_rel_path})：{exc}")
    return False


def write_and_sync_live_signals(signal_title: str, signal_body: str, candidates: list[dict] | None = None) -> None:
    """寫入最新即時訊號至 live_signals.txt，先上傳至 GitHub Raw 確保雲端就緒，再觸發 Grok Webhook 避免讀到舊快取"""
    now_hk = datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M HKT")
    content = f"=== STOCK-RADAR LIVE SIGNALS ({now_hk}) ===\n[{signal_title}]\n{signal_body}\n"
    try:
        with open(LIVE_SIGNALS_PATH, "w", encoding="utf-8") as f:
            f.write(content)
    except Exception as exc:
        print(f"[WARN] 寫入 live_signals.txt 失敗：{exc}")

    upload_file_to_github_api(LIVE_SIGNALS_PATH, "live_signals.txt", f"chore: update live_signals ({signal_title}) [skip ci]")
    push_to_grok_webhook(signal_title, signal_body, candidates=candidates)
    # 方案 B 盲測雙軌 PK：背景非阻塞觸發 Antigravity (Gemini + 富途雲端 MCP) 獨立評審（不影響 Grok）
    try:
        import gemini_advisor  # noqa: PLC0415

        gemini_advisor.spawn_async_antigravity_review(signal_title, signal_body)
    except Exception as exc:
        print(f"[WARN] Antigravity 平行評審掛鉤異常（略過不影響 Grok）：{exc}")


def _parse_bracket_list(raw: str, is_hk: bool = False) -> list[str]:
    inner = raw.strip().strip("[]")
    if not inner:
        return []
    out: list[str] = []
    for part in re.split(r"[,，\s]+", inner):
        s = part.strip().strip("'\"")
        if not s:
            continue
        if is_hk:
            digits = s.upper().replace(".HK", "").lstrip("0") or "0"
            norm = f"{digits.zfill(5)}.HK" if len(digits) <= 4 else f"{digits}.HK"
        else:
            norm = normalize_ticker_for_yf(s)
        if norm and norm not in out:
            out.append(norm)
    return out


def update_daily_scanner_holdings_in_file(
    us_holdings: list[str],
    hk_holdings: list[str],
    scanner_path: str | None = None,
) -> bool:
    """自動更新 daily_scanner.py 頂部 MY_HOLDINGS_US 與 MY_HOLDINGS_HK 常數"""
    target_path = scanner_path or os.path.join(PROJECT_DIR, "daily_scanner.py")
    if not os.path.exists(target_path):
        return False
    try:
        with open(target_path, "r", encoding="utf-8") as f:
            src = f.read()
        us_repr = "[" + ", ".join(f'"{x}"' for x in us_holdings) + "]"
        hk_repr = "[" + ", ".join(f'"{x}"' for x in hk_holdings) + "]"
        new_src, n1 = re.subn(r"^MY_HOLDINGS_US\s*=\s*\[.*?\]", f"MY_HOLDINGS_US = {us_repr}", src, count=1, flags=re.MULTILINE)
        new_src, n2 = re.subn(r"^MY_HOLDINGS_HK\s*=\s*\[.*?\]", f"MY_HOLDINGS_HK = {hk_repr}", new_src, count=1, flags=re.MULTILINE)
        if (n1 or n2) and new_src != src:
            with open(target_path, "w", encoding="utf-8") as f:
                f.write(new_src)
            return True
    except Exception as exc:
        print(f"[WARN] 更新 daily_scanner.py 持倉常數失敗：{exc}")
    return False


EXPLICIT_AI_STRAT_KEYWORDS = ("US_FIRST2H", "US_RS63", "VCP", "HK_4GATE", "四關", "雷達", "GROK", "AI", "盤中")


def infer_trade_decision_source(
    ticker: str,
    strategy: str = "",
    notes: str = "",
    explicit_source: str = "",
    entry_date: str = "",
    decisions_history: list[dict] | None = None,
    digest_path: str | None = None,
    live_signals_path: str | None = None,
) -> str:
    """
    自動判定富途新成交屬於『🤖 AI 建議 (AI)』抑或『👤 私人自主決定 (PERSONAL)』：
    1. 若明確標註 PERSONAL / 私人 / 自主 ➔ PERSONAL
    2. 核對 Grok 決策歸檔（最高優先守門員）：若最新決策為 VETO（逆 Grok 一票否決自主買入，即使該股在雷達榜上或帶策略名）➔ PERSONAL；曾判 BUY/SWITCH ➔ AI
    3. 若明確標註 AI 或策略名帶明確 AI 策略代號（且未被 Grok VETO）➔ AI
    4. 核對 ai_digest.txt 第 1~4 區候選榜與 live_signals.txt 候選區：有上榜 ➔ AI；完全無上榜（如自選心水股）➔ PERSONAL
    """
    tk = normalize_ticker_for_yf(ticker)
    exp = str(explicit_source or "").strip().upper()
    if exp and any(k in exp for k in PERSONAL_SOURCE_KEYWORDS):
        return "PERSONAL"

    combined = f"{strategy} {notes}".upper()
    if any(k in combined for k in PERSONAL_SOURCE_KEYWORDS):
        return "PERSONAL"

    hist = decisions_history if decisions_history is not None else load_grok_decisions_history()
    matched_decisions = [r for r in hist if normalize_ticker_for_yf(str(r.get("ticker") or "")) == tk]
    if matched_decisions:
        last_rec = matched_decisions[-1]
        last_v = str(last_rec.get("verdict") or "").upper()
        last_d = str(last_rec.get("date") or str(last_rec.get("ts") or "")[:10]).strip()
        # 凡逆 Grok VETO 自主買入（尤其同日 VETO），一律歸入 PERSONAL，不被雷達候選榜或策略代號誤歸為 AI
        if last_v == "VETO" and (not exp or (entry_date and last_d == entry_date)):
            return "PERSONAL"
        if exp and ("AI" in exp or "RADAR" in exp or "GROK" in exp):
            return "AI"
        if last_v in ("BUY", "SWITCH"):
            return "AI"

    if exp and ("AI" in exp or "RADAR" in exp or "GROK" in exp):
        return "AI"
    if any(k in combined for k in EXPLICIT_AI_STRAT_KEYWORDS):
        return "AI"

    token_pat = re.compile(rf"(?<![A-Z0-9\.\-]){re.escape(tk)}(?![A-Z0-9])")

    d_path = digest_path or os.path.join(PROJECT_DIR, "ai_digest.txt")
    if os.path.exists(d_path):
        try:
            with open(d_path, "r", encoding="utf-8", errors="ignore") as f:
                d_txt = f.read()
            cand_part = d_txt.split("[5. 我的現有持倉", 1)[0]
            if token_pat.search(cand_part):
                return "AI"
        except Exception:
            pass

    ls_path = live_signals_path or LIVE_SIGNALS_PATH
    if os.path.exists(ls_path):
        try:
            with open(ls_path, "r", encoding="utf-8", errors="ignore") as f:
                ls_txt = f.read()
            # 排除早報第 2 區現有持倉列表，只看候選池
            if "🎯 【3. 今日港美候選池" in ls_txt:
                ls_cand = ls_txt.split("🎯 【3. 今日港美候選池", 1)[1]
            else:
                ls_cand = ls_txt
            if token_pat.search(ls_cand):
                return "AI"
        except Exception:
            pass

    return "PERSONAL"


def parse_and_apply_futu_sync(
    raw_text: str,
    ledger_path: str | None = None,
    state_path: str = PORTFOLIO_STATE_PATH,
    scanner_path: str | None = None,
    decisions_history: list[dict] | None = None,
    digest_path: str | None = None,
    live_signals_path: str | None = None,
) -> dict:
    """解析 [FUTU_SYNC_FOR_ANTIGRAVITY] 文字區塊，自動更新本機資產狀態、持倉清單與實戰成績 CSV"""
    m = FUTU_SYNC_BLOCK_RE.search(raw_text or "")
    block = m.group(1) if m else (raw_text or "")
    if "Equity_HKD" not in block and "Holdings_US" not in block and "Trades_Today" not in block:
        return {"ok": False, "reason": "未偵測到有效 FUTU_SYNC 欄位"}

    state = load_portfolio_state(state_path=state_path)
    sync_date = ""
    us_list: list[str] | None = None
    hk_list: list[str] | None = None
    trades_opened = 0
    trades_closed = 0

    csv_target = ledger_path or os.path.join(PROJECT_DIR, "trades_ledger.csv")
    existing_trades = load_trades(csv_target)

    for raw_line in block.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("Date:"):
            sync_date = line.split(":", 1)[1].strip()
            state["updated_date"] = sync_date
        elif line.startswith("Equity_HKD:"):
            try:
                state["equity_hkd"] = round(float(line.split(":", 1)[1].strip().replace(",", "")), 2)
            except ValueError:
                pass
        elif line.startswith("Cash_HKD:"):
            try:
                state["cash_hkd"] = round(float(line.split(":", 1)[1].strip().replace(",", "")), 2)
            except ValueError:
                pass
        elif line.startswith("Cash_Ratio_Pct:"):
            try:
                ratio_v = float(line.split(":", 1)[1].strip().replace("%", "")) / 100.0
                if 0.0 <= ratio_v <= 1.0:
                    eq_base = float(state.get("equity_hkd") or 400_000.0)
                    state["cash_hkd"] = round(eq_base * ratio_v, 2)
                    state["cash_ratio_pct"] = round(ratio_v * 100.0, 2)
            except ValueError:
                pass
        elif line.startswith("Holdings_US:"):
            us_list = _parse_bracket_list(line.split(":", 1)[1], is_hk=False)
        elif line.startswith("Holdings_HK:"):
            hk_list = _parse_bracket_list(line.split(":", 1)[1], is_hk=True)
        elif line.startswith("- OPEN |") or line.startswith("OPEN |"):
            parts = [p.strip() for p in line.lstrip("- ").split("|")]
            # OPEN | US/HK | TICKER | NAME | STRAT | DATE | ENTRY_PX | WEIGHT% | STOP_PX | NOTES
            if len(parts) >= 7:
                tk_norm = normalize_ticker_for_yf(parts[2])
                t_date = parts[5]
                try:
                    e_px = float(parts[6])
                except ValueError:
                    continue
                w_pct = float(parts[7].replace("%", "").strip()) if len(parts) > 7 and parts[7].replace("%", "").strip() else 10.0
                s_px = None
                if len(parts) > 8 and parts[8]:
                    try:
                        s_px = float(parts[8])
                    except ValueError:
                        s_px = None
                # 兼容 10 欄（第 10 欄為備註）與 11 欄（第 10 欄為 AI/PERSONAL，第 11 欄為備註）
                explicit_src = ""
                if len(parts) >= 11 and parts[9].upper() in ("AI", "PERSONAL", "私人", "自主"):
                    explicit_src = parts[9]
                    note_s = parts[10]
                elif len(parts) == 10 and parts[9].upper() in ("AI", "PERSONAL"):
                    explicit_src = parts[9]
                    note_s = ""
                else:
                    note_s = parts[9] if len(parts) > 9 else ""

                inferred_src = infer_trade_decision_source(
                    ticker=tk_norm,
                    strategy=parts[4] or "波段",
                    notes=note_s,
                    explicit_source=explicit_src,
                    entry_date=t_date,
                    decisions_history=decisions_history,
                    digest_path=digest_path,
                    live_signals_path=live_signals_path,
                )
                def _is_duplicate_open(row: dict) -> bool:
                    if row["ticker"] != tk_norm or abs(float(row["entry_price"]) - e_px) >= 1e-3:
                        return False
                    if row["entry_date"] == t_date:
                        return True
                    # 美股開市交易日橫跨香港午夜（例：12-21 晚成交、12-22 早再同步），同價 OPEN 紀錄兩日內視作同一筆
                    if row.get("status") == "OPEN":
                        try:
                            d_old = datetime.strptime(str(row["entry_date"])[:10], "%Y-%m-%d").date()
                            d_new = datetime.strptime(str(t_date)[:10], "%Y-%m-%d").date()
                            if abs((d_new - d_old).days) <= 2:
                                return True
                        except ValueError:
                            return False
                    return False

                already = any(_is_duplicate_open(r) for r in existing_trades)
                if not already:
                    rec = record_trade(
                        ticker=tk_norm,
                        entry_price=e_px,
                        weight_pct=w_pct,
                        stop_price=s_px,
                        strategy=parts[4] or "波段",
                        name=parts[3] or tk_norm,
                        entry_date=t_date,
                        notes=note_s,
                        source=inferred_src,
                        csv_path=csv_target,
                    )
                    existing_trades.append(rec)
                    trades_opened += 1
        elif line.startswith("- CLOSE |") or line.startswith("CLOSE |"):
            parts = [p.strip() for p in line.lstrip("- ").split("|")]
            # CLOSE | TICKER | DATE | EXIT_PX | NOTES
            if len(parts) >= 4:
                tk_norm = normalize_ticker_for_yf(parts[1])
                c_date = parts[2]
                try:
                    x_px = float(parts[3])
                except ValueError:
                    continue
                note_s = parts[4] if len(parts) > 4 else ""
                open_matches = [r for r in existing_trades if r["ticker"] == tk_norm and r["status"] == "OPEN"]
                if open_matches:
                    target_id = open_matches[-1]["trade_id"]
                    close_trade(target_id, exit_price=x_px, exit_date=c_date, notes=note_s, csv_path=csv_target)
                    open_matches[-1]["status"] = "CLOSED"
                    trades_closed += 1

    save_portfolio_state(state, state_path=state_path)
    holdings_updated = False
    if us_list is not None and hk_list is not None:
        if scanner_path is None:
            import daily_scanner as ds
            ds.MY_HOLDINGS_US = list(us_list)
            ds.MY_HOLDINGS_HK = list(hk_list)
        holdings_updated = update_daily_scanner_holdings_in_file(us_list, hk_list, scanner_path=scanner_path)

    return {
        "ok": True,
        "date": sync_date,
        "equity_hkd": state["equity_hkd"],
        "cash_hkd": state["cash_hkd"],
        "us_holdings": us_list,
        "hk_holdings": hk_list,
        "holdings_file_updated": holdings_updated,
        "trades_opened": trades_opened,
        "trades_closed": trades_closed,
    }


def poll_telegram_for_futu_sync(state_path: str = PORTFOLIO_STATE_PATH) -> dict | None:
    """從使用者專屬 Telegram Bot 檢查有否轉發過來的 [FUTU_SYNC_FOR_ANTIGRAVITY] 訊息並自動套用"""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return None
    state = load_portfolio_state(state_path=state_path)
    offset = int(state.get("last_tg_update_id") or 0) + 1
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates"
    try:
        resp = requests.get(url, params={"offset": offset, "timeout": 1}, timeout=8)
        if resp.status_code != 200:
            return None
        updates = resp.json().get("result", [])
    except Exception:
        return None

    if not updates:
        return None

    applied_result = None
    max_uid = offset - 1
    for upd in updates:
        uid = int(upd.get("update_id") or 0)
        max_uid = max(max_uid, uid)
        msg_obj = upd.get("message") or upd.get("edited_message") or {}
        chat_id = str((msg_obj.get("chat") or {}).get("id") or "")
        if chat_id != str(TELEGRAM_CHAT_ID).strip():
            continue
        txt = str(msg_obj.get("text") or "")
        if "[FUTU_SYNC_FOR_ANTIGRAVITY]" in txt:
            res = parse_and_apply_futu_sync(txt, state_path=state_path)
            if res.get("ok"):
                applied_result = res
                if state_path == PORTFOLIO_STATE_PATH and _load_local_secret("GITHUB_PAT"):
                    sync_repo_to_github_api(commit_msg=f"Auto-sync Futu holdings & trades ({res.get('date') or 'TG'})")
                    trigger_github_workflow("update_radar.yml", mode="full")
                _post_telegram_message(
                    f"✅ 【本機已自動同步 FUTU_SYNC】\n"
                    f"日期：{res.get('date') or '最新'}｜美股持倉 {len(res.get('us_holdings') or [])} 隻｜港股持倉 {len(res.get('hk_holdings') or [])} 隻\n"
                    f"新開倉記錄：{res['trades_opened']} 筆｜平倉記錄：{res['trades_closed']} 筆（無須再人手貼入 Antigravity！）"
                )

    latest_state = load_portfolio_state(state_path=state_path)
    latest_state["last_tg_update_id"] = max_uid
    save_portfolio_state(latest_state, state_path=state_path)
    return applied_result


def _fetch_secret_gist_files(gist_id: str | None = None, gist_pat: str | None = None) -> dict[str, str]:
    """透過 GitHub Gist REST API 即時讀取私人 Secret Gist 內所有檔案內容（免除 Raw URL 3~5 分鐘 CDN 快取延遲）"""
    gid = (gist_id if gist_id is not None else _load_local_secret("GIST_ID")).strip()
    if not gid:
        return {}
    token = (gist_pat if gist_pat is not None else (_load_local_secret("GIST_PAT") or _load_local_secret("GITHUB_PAT"))).strip()
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Stock-Radar-Local/1.0",
        "Cache-Control": "no-cache",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        resp = requests.get(f"https://api.github.com/gists/{gid}", headers=headers, timeout=12)
        if resp.status_code != 200:
            return {}
        files_obj = resp.json().get("files") or {}
        out: dict[str, str] = {}
        for fname, meta in files_obj.items():
            if isinstance(meta, dict) and isinstance(meta.get("content"), str):
                out[fname] = meta["content"]
        return out
    except Exception:
        return {}


def _sanitize_decision_note(raw_note: str) -> str:
    """清理評語字串，確保絕不夾帶電郵、本機路徑或戶口敏感字眼"""
    s = str(raw_note or "").replace("\r", " ").replace("\n", " ").strip()
    s = s.replace(chr(64), " at ")
    s = re.sub(r"[A-Za-z]:\\[^\s]+", "[path]", s)
    return s[:160]


def _normalize_grok_verdict(raw_v: str) -> str:
    v = str(raw_v or "").strip().upper()
    if v in ("BUY", "SWITCH", "WAIT", "VETO"):
        return v
    if any(k in v for k in ("換馬", "SWITCH", "SWAP")):
        return "SWITCH"
    if any(k in v for k in ("唔買", "不買", "否決", "VETO", "SKIP", "AVOID", "NO")):
        return "VETO"
    if any(k in v for k in ("低吸", "預埋", "觀察", "WAIT", "HOLD", "WATCH")):
        return "WAIT"
    if any(k in v for k in ("買入", "試倉", "半注", "標準倉", "BUY", "LONG")):
        return "BUY"
    return "WAIT"


def parse_grok_decisions_payload(raw_text: str) -> list[dict]:
    """容錯解析 Grok 上傳至 Secret Gist grok_decisions.jsonl 之結構化選股評語與買/否決結論"""
    txt = (raw_text or "").strip()
    if not txt:
        return []
    m = re.search(r"\[GROK_DECISIONS_LOG\](.*?)\[/GROK_DECISIONS_LOG\]", txt, re.DOTALL | re.IGNORECASE)
    if m:
        txt = m.group(1).strip()

    raw_records: list[dict] = []
    if txt.startswith("[") and txt.endswith("]"):
        try:
            parsed_arr = json.loads(txt)
            if isinstance(parsed_arr, list):
                raw_records.extend(x for x in parsed_arr if isinstance(x, dict))
        except Exception:
            pass

    if not raw_records:
        for raw_line in txt.splitlines():
            line = raw_line.strip().rstrip(",")
            if not line or line.startswith("#") or line.startswith("```"):
                continue
            if line.startswith("{") and line.endswith("}"):
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        raw_records.append(obj)
                except Exception:
                    continue

    cleaned: list[dict] = []
    for obj in raw_records:
        raw_tk = str(obj.get("ticker") or obj.get("symbol") or "").strip()
        if not raw_tk or raw_tk.upper() in ("TICKER", "EXAMPLE", "SAMPLE"):
            continue
        is_hk = raw_tk.upper().endswith(".HK") or str(obj.get("market") or "").upper() == "HK"
        if is_hk:
            digits = raw_tk.upper().replace(".HK", "").lstrip("0") or "0"
            norm_tk = f"{digits.zfill(4)}.HK" if len(digits) <= 4 else f"{digits}.HK"
            mkt = "HK"
        else:
            norm_tk = normalize_ticker_for_yf(raw_tk)
            mkt = "US"

        try:
            px = round(float(obj.get("price") or obj.get("eval_price") or 0.0), 4)
        except (TypeError, ValueError):
            px = 0.0
        if px <= 0:
            continue

        ts_raw = str(obj.get("ts") or obj.get("timestamp") or obj.get("date") or "").strip()
        dm = re.search(r"(\d{4}-\d{2}-\d{2})", ts_raw)
        eval_date = dm.group(1) if dm else datetime.now(HK_TZ).strftime("%Y-%m-%d")
        ts_clean = ts_raw if ts_raw else f"{eval_date} HKT"

        def _opt_float(val) -> float | None:
            if val in (None, "", 0, "0"):
                return None
            try:
                fv = round(float(val), 4)
                return fv if fv > 0 else None
            except (TypeError, ValueError):
                return None

        cleaned.append({
            "date": eval_date,
            "ts": ts_clean[:32],
            "event": str(obj.get("event") or "Radar_Eval").strip()[:32],
            "market": mkt,
            "ticker": norm_tk,
            "price": px,
            "regime": str(obj.get("regime") or "").strip()[:32],
            "verdict": _normalize_grok_verdict(obj.get("verdict") or obj.get("action") or ""),
            "reason_cat": str(obj.get("reason_cat") or obj.get("category") or "OTHER").strip().upper()[:24],
            "sl": _opt_float(obj.get("sl") or obj.get("stop")),
            "tp": _opt_float(obj.get("tp") or obj.get("target")),
            "note": _sanitize_decision_note(obj.get("note") or obj.get("comment") or obj.get("reason") or ""),
        })
    return cleaned


def load_grok_decisions_history(history_path: str = GROK_DECISIONS_HISTORY_PATH) -> list[dict]:
    """讀取本機永久歸檔的 Grok 候選股評估紀錄"""
    if not history_path or not os.path.exists(history_path):
        return []
    out: list[dict] = []
    try:
        with open(history_path, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                    if isinstance(obj, dict) and obj.get("ticker"):
                        out.append(obj)
                except Exception:
                    continue
    except Exception:
        pass
    return out


def ingest_grok_decisions(raw_text: str, history_path: str = GROK_DECISIONS_HISTORY_PATH) -> dict:
    """將雲端輕量滾動 grok_decisions.jsonl 去重並永久附加至本機 grok_decisions_history.jsonl"""
    incoming = parse_grok_decisions_payload(raw_text)
    existing = load_grok_decisions_history(history_path)
    seen_keys = {
        (str(r.get("date")), str(r.get("ticker")), str(r.get("verdict")), str(r.get("event")))
        for r in existing
    }
    new_items: list[dict] = []
    for item in incoming:
        k = (item["date"], item["ticker"], item["verdict"], item["event"])
        if k not in seen_keys:
            seen_keys.add(k)
            new_items.append(item)

    if new_items and history_path:
        os.makedirs(os.path.dirname(history_path), exist_ok=True)
        with open(history_path, "a", encoding="utf-8") as f:
            for item in new_items:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")

    return {"ok": True, "added": len(new_items), "total": len(existing) + len(new_items), "new_items": new_items}


def poll_remote_grok_decisions(
    gist_id: str | None = None,
    decisions_url: str | None = None,
    history_path: str = GROK_DECISIONS_HISTORY_PATH,
) -> dict | None:
    """自動從私人 Secret Gist (優先) 或 GROK_DECISIONS_URL 拉取最新選股評語並永久歸檔至本機"""
    raw_txt = ""
    if decisions_url is None:
        files = _fetch_secret_gist_files(gist_id=gist_id)
        raw_txt = files.get("grok_decisions.jsonl", "").strip()

    if not raw_txt:
        d_url = (decisions_url if decisions_url is not None else _load_local_secret("GROK_DECISIONS_URL")).strip()
        if not d_url:
            return None
        sep = "&" if "?" in d_url else "?"
        try:
            resp = requests.get(
                f"{d_url}{sep}t={int(datetime.now(HK_TZ).timestamp())}",
                headers={"Cache-Control": "no-cache", "User-Agent": "Stock-Radar-Local/1.0"},
                timeout=10,
            )
            if resp.status_code == 200:
                raw_txt = resp.text.strip()
        except Exception:
            return None

    if not raw_txt:
        return None

    res = ingest_grok_decisions(raw_txt, history_path=history_path)
    return res if res.get("added", 0) > 0 else None


def parse_macro_events_markdown(raw_text: str) -> dict:
    """解析 Grok 閒時寫入 Secret Gist macro_events.md 之未來 7 日市場宏觀大事件、今晚高波動預警及漏網牛股題材接力（全脫敏公開資訊）"""
    txt = (raw_text or "").strip()
    if not txt:
        return {"updated_at": "", "tonight_alert": "", "events": [], "missed_catalysts": []}
    m = re.search(r"\[MACRO_RADAR\](.*?)\[/MACRO_RADAR\]", txt, re.DOTALL | re.IGNORECASE)
    mc = re.search(r"\[MISSED_CATALYSTS\](.*?)\[/MISSED_CATALYSTS\]", txt, re.DOTALL | re.IGNORECASE)
    if m:
        body = m.group(1).strip()
    elif mc:
        body = txt.split("[MISSED_CATALYSTS]", 1)[0].strip()
    else:
        body = txt

    updated_at = ""
    tonight_alert = ""
    events: list[str] = []
    missed_catalysts: list[str] = []

    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("```"):
            continue
        if line.lower().startswith("updated:"):
            updated_at = _sanitize_decision_note(line.split(":", 1)[1].strip())[:40]
        elif line.lower().startswith("tonight_alert:"):
            val = _sanitize_decision_note(line.split(":", 1)[1].strip())
            if val.upper() not in ("NONE", "N/A", "NULL", "無", "暫無", "-"):
                tonight_alert = val[:120]
        elif line.startswith("- ") or line.startswith("• ") or re.match(r"^\d+\.\s+", line):
            clean_ev = re.sub(r"^(?:-\s+|•\s+|\d+\.\s+)", "", line).strip()
            clean_ev = _sanitize_decision_note(clean_ev)
            if clean_ev and not clean_ev.startswith("待 Grok"):
                events.append(clean_ev)

    if mc:
        for raw_line in mc.group(1).strip().splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or line.startswith("```"):
                continue
            if line.startswith("- ") or line.startswith("• ") or re.match(r"^\d+\.\s+", line):
                clean_c = re.sub(r"^(?:-\s+|•\s+|\d+\.\s+)", "", line).strip()
                clean_c = _sanitize_decision_note(clean_c)
                if clean_c and not clean_c.startswith("待 Grok"):
                    missed_catalysts.append(clean_c)

    return {
        "updated_at": updated_at or datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M HKT"),
        "tonight_alert": tonight_alert,
        "events": events[:8],
        "missed_catalysts": missed_catalysts[:5],
    }


def load_macro_events_cache(cache_path: str = MACRO_EVENTS_CACHE_PATH) -> dict:
    """讀取本機已同步之未來 7 日市場大事件與漏網題材接力快取"""
    default_obj = {"updated_at": "", "tonight_alert": "", "events": [], "missed_catalysts": []}
    if not cache_path or not os.path.exists(cache_path):
        return default_obj
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {
                "updated_at": str(data.get("updated_at") or ""),
                "tonight_alert": str(data.get("tonight_alert") or ""),
                "events": [str(x) for x in (data.get("events") or []) if str(x).strip()][:8],
                "missed_catalysts": [str(x) for x in (data.get("missed_catalysts") or []) if str(x).strip()][:5],
            }
    except Exception:
        pass
    return default_obj


def poll_remote_macro_events(
    gist_id: str | None = None,
    macro_url: str | None = None,
    cache_path: str = MACRO_EVENTS_CACHE_PATH,
) -> dict | None:
    """從私人 Secret Gist 拉取 Grok 閒時整理的 macro_events.md 並更新至本機 macro_events.json"""
    raw_txt = ""
    if macro_url is None:
        files = _fetch_secret_gist_files(gist_id=gist_id)
        raw_txt = files.get("macro_events.md", "").strip()

    if not raw_txt:
        m_url = (macro_url if macro_url is not None else _load_local_secret("MACRO_EVENTS_URL")).strip()
        if not m_url:
            return None
        sep = "&" if "?" in m_url else "?"
        try:
            resp = requests.get(
                f"{m_url}{sep}t={int(datetime.now(HK_TZ).timestamp())}",
                headers={"Cache-Control": "no-cache", "User-Agent": "Stock-Radar-Local/1.0"},
                timeout=10,
            )
            if resp.status_code == 200:
                raw_txt = resp.text.strip()
        except Exception:
            return None

    if not raw_txt:
        return None

    parsed = parse_macro_events_markdown(raw_txt)
    if not parsed.get("events") and not parsed.get("tonight_alert") and not parsed.get("missed_catalysts"):
        return None

    prev = load_macro_events_cache(cache_path)
    if (
        prev.get("tonight_alert") == parsed["tonight_alert"]
        and prev.get("events") == parsed["events"]
        and prev.get("missed_catalysts") == parsed["missed_catalysts"]
    ):
        return None

    if cache_path:
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(parsed, f, ensure_ascii=False, indent=2)
    # 若為標準倉庫路徑且帶最新漏網牛股題材接力，順手寫回 daily_review.json / daily_review.md
    if cache_path == MACRO_EVENTS_CACHE_PATH and parsed.get("missed_catalysts"):
        rev_json_p = os.path.join(PROJECT_DIR, "daily_review.json")
        if os.path.exists(rev_json_p):
            try:
                from daily_review import render_daily_review_markdown

                with open(rev_json_p, "r", encoding="utf-8") as rf:
                    rev_obj = json.load(rf)
                if isinstance(rev_obj, dict):
                    rev_obj["grok_missed_catalysts"] = parsed["missed_catalysts"]
                    with open(rev_json_p, "w", encoding="utf-8") as wf:
                        json.dump(rev_obj, wf, ensure_ascii=False, indent=2)
                    with open(os.path.join(PROJECT_DIR, "daily_review.md"), "w", encoding="utf-8") as mf:
                        mf.write(render_daily_review_markdown(rev_obj))
            except Exception:
                pass
    return parsed


def _expand_hk_ticker_aliases(ticker: str) -> set[str]:
    """展開港股 4 碼 / 5 碼別名（例如 2018.HK <-> 02018.HK），避免比對 AI 決策時漏網。"""
    tk = str(ticker or "").strip().upper()
    if not tk:
        return set()
    aliases = {tk}
    if tk.endswith(".HK"):
        code_part = tk[:-3]
        if code_part.isdigit():
            aliases.add(f"{(code_part.lstrip('0') or '0').zfill(4)}.HK")
            aliases.add(f"{(code_part.lstrip('0') or '0').zfill(5)}.HK")
    return aliases


def _recent_ai_buy_tickers(ref_dt: datetime | None = None, lookback_days: int = 5) -> set[str]:
    """從 Grok 與 Antigravity 近期歸檔決策彙整建議買入／換馬標的，自動判定新倉來源為 AI 抑或 PERSONAL"""
    from datetime import timedelta

    dt_now = ref_dt or datetime.now(HK_TZ)
    cutoff = (dt_now - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    found: set[str] = set()
    try:
        for r in load_grok_decisions_history():
            if str(r.get("date") or "")[:10] >= cutoff and str(r.get("verdict") or "").upper() in ("BUY", "SWITCH"):
                found.update(_expand_hk_ticker_aliases(str(r.get("ticker") or "")))
    except Exception:
        pass
    try:
        import gemini_advisor  # noqa: PLC0415

        for r in gemini_advisor.load_antigravity_decisions_history():
            if str(r.get("date") or "")[:10] >= cutoff and str(r.get("verdict") or "").upper() in ("BUY", "SWITCH"):
                found.update(_expand_hk_ticker_aliases(str(r.get("ticker") or "")))
    except Exception:
        pass
    return found


def sync_futu_from_mcp(
    state_path: str = PORTFOLIO_STATE_PATH,
    ledger_path: str | None = None,
    scanner_path: str | None = None,
    notify_telegram: bool = True,
    now_dt: datetime | None = None,
    force: bool = False,
    mcp_client=None,
) -> dict | None:
    """
    方案 A（0 Grok Token ／ 0 Gemini Token）：本機直讀富途官方雲端 MCP 同步持倉、現金比例與今日成交，
    完全取代 Grok 16:35 / 05:10 收市抄數 Routine，並順手自動續期 Refresh Token。
    """
    import futu_mcp_client  # noqa: PLC0415

    if mcp_client is None and not os.path.exists(futu_mcp_client.DEFAULT_TOKEN_PATH):
        return None

    ai_tks = _recent_ai_buy_tickers(ref_dt=now_dt)
    try:
        out = futu_mcp_client.build_futu_sync_block_from_mcp(
            client=mcp_client,
            ai_buy_tickers=ai_tks,
            now_dt=now_dt,
        )
    except Exception as exc:
        print(f"[WARN] 富途雲端 MCP 自動同步暫時異常（略過並退回後備 Gist）：{exc}")
        return None

    struct_hash = str(out.get("structural_hash") or "")
    state = load_portfolio_state(state_path=state_path)
    if (not force) and struct_hash and state.get("last_mcp_sync_hash") == struct_hash:
        return None

    res = parse_and_apply_futu_sync(
        str(out.get("block_text") or ""),
        ledger_path=ledger_path,
        state_path=state_path,
        scanner_path=scanner_path,
    )
    if res.get("ok"):
        updated_state = load_portfolio_state(state_path=state_path)
        updated_state["last_mcp_sync_hash"] = struct_hash
        save_portfolio_state(updated_state, state_path=state_path)
        if scanner_path is None and ledger_path is None and _load_local_secret("GITHUB_PAT"):
            sync_out = sync_repo_to_github_api(
                commit_msg=f"Auto-sync Futu Cloud MCP holdings & ledger ({res.get('date') or 'latest'})"
            )
            if int(sync_out.get("changed_count") or 0) > 0:
                trigger_github_workflow("update_radar.yml", mode="full")
        if notify_telegram:
            _post_telegram_message(
                f"✅ 【富途雲端 MCP 0-Token 全自動同步完成】\n"
                f"美股 {len(res.get('us_holdings') or [])} 隻／港股 {len(res.get('hk_holdings') or [])} 隻"
                f"｜新開倉 {res['trades_opened']} 筆｜平倉 {res['trades_closed']} 筆（免 Grok 抄數・零 Token！）"
            )
        return res
    return None


def poll_remote_futu_sync_url(
    sync_url: str | None = None,
    state_path: str = PORTFOLIO_STATE_PATH,
    ledger_path: str | None = None,
    scanner_path: str | None = None,
    notify_telegram: bool = True,
) -> dict | None:
    """路線 B（零複製貼上）：優先經 GitHub Gist API 即時讀取私人 Secret Gist futu_sync.txt（後備讀取 Raw URL），有變更即自動套用"""
    import hashlib

    txt = ""
    if sync_url is None:
        gist_files = _fetch_secret_gist_files()
        txt = gist_files.get("futu_sync.txt", "").strip()

    if not txt:
        base_url = (sync_url if sync_url is not None else (_load_local_secret("FUTU_SYNC_URL") or DEFAULT_FUTU_SYNC_RAW_URL)).strip()
        if not base_url:
            return None

        sep = "&" if "?" in base_url else "?"
        fetch_url = f"{base_url}{sep}t={int(datetime.now(HK_TZ).timestamp())}"
        try:
            resp = requests.get(fetch_url, headers={"Cache-Control": "no-cache", "User-Agent": "Stock-Radar-Local/1.0"}, timeout=10)
            if resp.status_code != 200:
                return None
            txt = resp.text.strip()
        except Exception:
            return None

    if "[FUTU_SYNC_FOR_ANTIGRAVITY]" not in txt:
        return None

    content_hash = hashlib.sha256(txt.encode("utf-8")).hexdigest()[:20]
    state = load_portfolio_state(state_path=state_path)
    if state.get("last_remote_sync_hash") == content_hash:
        return None

    res = parse_and_apply_futu_sync(
        txt,
        ledger_path=ledger_path,
        state_path=state_path,
        scanner_path=scanner_path,
    )
    if res.get("ok"):
        updated_state = load_portfolio_state(state_path=state_path)
        updated_state["last_remote_sync_hash"] = content_hash
        save_portfolio_state(updated_state, state_path=state_path)
        # 實盤模式（非測試暫存檔）且已設定 GITHUB_PAT 時，自動將更新後的持倉與實戰帳本推上 GitHub 並刷新雲端網頁/摘要
        if scanner_path is None and ledger_path is None and _load_local_secret("GITHUB_PAT"):
            sync_out = sync_repo_to_github_api(commit_msg=f"Auto-sync Futu Gist holdings & ledger ({res.get('date') or 'latest'})")
            if int(sync_out.get("changed_count") or 0) > 0:
                trigger_github_workflow("update_radar.yml", mode="full")
        if notify_telegram:
            _post_telegram_message(
                f"✅ 【路線B全自動同步完成】\n"
                f"已從 Grok 自動更新收市持倉（美股 {len(res.get('us_holdings') or [])} 隻／港股 {len(res.get('hk_holdings') or [])} 隻）"
                f"｜新增開倉 {res['trades_opened']} 筆｜平倉 {res['trades_closed']} 筆（全程零複製貼上！）"
            )
        return res
    return None


def interactive_setup_grok_webhook() -> int:
    """互動式設定精靈：免手改 JSON 逗號，自動保留原有 Telegram 設定並即時測試 Grok Webhook"""
    secret_path = os.path.join(LOCAL_APPDATA_DIR, "secrets.json")
    data: dict = {}
    if os.path.exists(secret_path):
        try:
            with open(secret_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data.update(loaded)
        except Exception as exc:
            print(f"[WARN] 讀取現有 secrets.json 時發生格式問題 ({exc})，將重新整理。")

    print("\n=== Stock-Radar ➔ Grok Bot 自動連線設定精靈 ===")
    print(f"設定檔位置：{secret_path}")
    print(f"現有 Telegram Token：{'已設定 ✅' if data.get('TELEGRAM_BOT_TOKEN') else '未設定 ⚠️'}")
    print("------------------------------------------------")

    raw_url = input("1) 請貼上 Grok Routine 的 Webhook URL（貼完按 Enter）：").strip().strip("'\"")
    if not raw_url.startswith("http"):
        print("[ERROR] 網址格式不正確（應以 https:// 開頭），未作更改。")
        return 1

    raw_key = input("2) 請貼上 Grok Routine 的 Secret Key（如有，貼完按 Enter；如無直接按 Enter）：").strip().strip("'\"")
    if raw_key.lower().startswith("authorization:"):
        raw_key = raw_key.split(":", 1)[1].strip()
    if raw_key.lower().startswith("bearer "):
        raw_key = raw_key[7:].strip()

    data["GROK_WEBHOOK_URL"] = raw_url
    if raw_key:
        data["GROK_WEBHOOK_SECRET"] = raw_key

    os.makedirs(os.path.dirname(secret_path), exist_ok=True)
    with open(secret_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("\n[OK] 已安全儲存至 secrets.json（原有 Telegram 設定完整保留）！")
    print("正在發送測試訊號俾你個 Grok Bot...")

    ok = push_to_grok_webhook(
        "連線測試（請只簡短回覆「Stock-Radar Webhook 已接通」並核對富途連線正常即可）",
        "此為本機 Stock-Radar 自動橋樑連線測試，無須推薦買股。",
        webhook_url=raw_url,
    )
    if ok:
        print("\n🎉 接通成功！請去 Grok Bot 睇下，佢應該已經自動開始執行並回覆你！")
        return 0
    print("\n⚠️ 發送未成功，請核對上面顯示的 HTTP 狀態碼（如 401 代表 Secret Key 未貼齊）。")
    return 1


def interactive_setup_github_pat() -> int:
    """互動式設定 GitHub Personal Access Token (GITHUB_PAT)，設定後立即原子化同步全專案並觸發雲端掃描"""
    secret_path = os.path.join(LOCAL_APPDATA_DIR, "secrets.json")
    data: dict = {}
    if os.path.exists(secret_path):
        try:
            with open(secret_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data.update(loaded)
        except Exception:
            pass

    print("\n=== Stock-Radar ➔ GitHub 免安裝 Git 自動同步設定精靈 ===")
    print(f"設定檔位置：{secret_path}")
    print("請到 GitHub Settings -> Developer settings -> Personal access tokens -> Fine-grained tokens")
    print(f"建立僅授權 {GITHUB_OWNER}/{GITHUB_REPO}（Contents: Read & Write、Actions: Read & Write）的 Token。")
    print("--------------------------------------------------------")
    raw_pat = input("請貼上 GITHUB_PAT（github_pat_... 或 ghp_...，貼完按 Enter）：").strip().strip("'\"")
    if not raw_pat or len(raw_pat) < 15:
        print("[ERROR] Token 長度不正確，未作更改。")
        return 1

    data["GITHUB_PAT"] = raw_pat
    os.makedirs(os.path.dirname(secret_path), exist_ok=True)
    with open(secret_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("[OK] 已安全儲存 GITHUB_PAT 至倉庫外 secrets.json！")

    res = sync_repo_to_github_api(github_pat=raw_pat)
    print("[SYNC_REPO]", res)
    if not res.get("ok"):
        return 1
    trigger_github_workflow("update_radar.yml", mode="full", github_pat=raw_pat)
    return 0


def create_dual_secret_gist(gist_pat: str) -> dict:
    """透過 GitHub REST API 自動建立包含 futu_sync.txt 與 grok_decisions.jsonl 之私人 Secret Gist"""
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {gist_pat.strip()}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Stock-Radar-Setup/1.0",
    }
    payload = {
        "description": "Stock-Radar Private Bridge (Futu Post-Close Sync & Grok Candidate Decision Audit Log)",
        "public": False,
        "files": {
            "futu_sync.txt": {
                "content": (
                    "# Private Futu Post-Close Sync Channel for Stock-Radar (No exact dollar amounts or share counts)\n"
                    "[FUTU_SYNC_FOR_ANTIGRAVITY]\n"
                    "Date: 2026-12-11\n"
                    "Cash_Ratio_Pct: 48.9%\n"
                    "Holdings_US: [COST, LLY, GMAB, SHAZ]\n"
                    "Holdings_HK: [00300.HK, 02800.HK, 06078.HK]\n"
                    "Trades_Today:\n"
                    "[/FUTU_SYNC_FOR_ANTIGRAVITY]\n"
                )
            },
            "grok_decisions.jsonl": {
                "content": (
                    "# Rolling latest <= 20 candidate evaluations (JSONL, 1 object per line; archived locally every 30m)\n"
                )
            },
            "macro_events.md": {
                "content": (
                    "[MACRO_RADAR]\n"
                    "Updated: 2026-12-11 09:00 HKT\n"
                    "Tonight_Alert: NONE\n"
                    "Events:\n"
                    "- 待 Grok 閒時自動掃描未來 7 日聯儲局議息 / CPI / 非農 / 重磅科技財報與政策日曆\n"
                    "[/MACRO_RADAR]\n"
                )
            },
        },
    }
    resp = requests.post("https://api.github.com/gists", headers=headers, json=payload, timeout=15)
    if resp.status_code != 201:
        return {"ok": False, "reason": f"HTTP {resp.status_code}: {resp.text[:200]}"}
    data = resp.json()
    files_meta = data.get("files") or {}
    return {
        "ok": True,
        "gist_id": str(data.get("id") or ""),
        "html_url": str(data.get("html_url") or ""),
        "futu_raw_url": str((files_meta.get("futu_sync.txt") or {}).get("raw_url") or ""),
        "decisions_raw_url": str((files_meta.get("grok_decisions.jsonl") or {}).get("raw_url") or ""),
        "macro_raw_url": str((files_meta.get("macro_events.md") or {}).get("raw_url") or ""),
    }


def interactive_setup_secret_gist() -> int:
    """方案 1 一鍵設定精靈：只需貼上勾選 gist 權限的 GitHub Classic Token，自動建好雙檔 Secret Gist 並印出 Grok 綁定指令"""
    secret_path = os.path.join(LOCAL_APPDATA_DIR, "secrets.json")
    data: dict = {}
    if os.path.exists(secret_path):
        try:
            with open(secret_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data.update(loaded)
        except Exception:
            pass

    print("\n=== Stock-Radar 方案 1：私人 Secret Gist 雙檔同步＋決策審計一鍵精靈 ===")
    print("請打開以下 GitHub 預填網址（已自動幫你填好名稱並只勾選 gist 權限，完全掂唔到程式碼倉庫）：")
    print("  https://github.com/settings/tokens/new?scopes=gist&description=StockRadar-Grok-SecretGist")
    print("拉到最底按 Generate token，複製條 ghp_... Token 貼落下面：")
    print("-----------------------------------------------------------------------")
    raw_pat = input("請貼上 Gist Token（ghp_...，貼完按 Enter）：").strip().strip("'\"")
    if not raw_pat or len(raw_pat) < 15:
        print("[ERROR] Token 長度不正確，未作更改。")
        return 1

    print("正在自動為你建立私人 Secret Gist（包含 futu_sync.txt 同 grok_decisions.jsonl）...")
    created = create_dual_secret_gist(raw_pat)
    if not created.get("ok"):
        print(f"[ERROR] 建立 Secret Gist 失敗：{created.get('reason')}")
        print("（請確認係建立 Classic Token 並已勾選 'gist' 權限）")
        return 1

    gid = created["gist_id"]
    data["GIST_PAT"] = raw_pat
    data["GIST_ID"] = gid
    if created.get("futu_raw_url"):
        data["FUTU_SYNC_URL"] = created["futu_raw_url"]
    if created.get("decisions_raw_url"):
        data["GROK_DECISIONS_URL"] = created["decisions_raw_url"]
    if created.get("macro_raw_url"):
        data["MACRO_EVENTS_URL"] = created["macro_raw_url"]

    os.makedirs(os.path.dirname(secret_path), exist_ok=True)
    with open(secret_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    print(f"\n[OK] 已建立私人 Secret Gist 三檔情報倉 (ID: {gid}) 並安全寫入本機 secrets.json！")
    print(f"Gist 私密網址：{created.get('html_url')}")
    print("\n=======================================================================")
    print("👉 最後一步：請將下面整段文字 Copy & Paste 發俾 Grok (Investment CEO)：")
    print("=======================================================================\n")
    print(
        f"請幫我儲存以下私人 Secret Gist 三檔情報倉憑證到你嘅安全設定，並一次過啟用『閒時預製提速＋宏觀大事件雷達＋現倉 X 暗雷巡邏』：\n"
        f"- GIST_ID: {gid}\n"
        f"- GIST_TOKEN: {raw_pat}\n"
        f"（寫入 API：PATCH https://api.github.com/gists/{gid} ，Header 帶 Authorization: Bearer <GIST_TOKEN>）\n\n"
        f"請幫我新增／更新以下 Routine 設定：\n"
        f"1) 【新增閒時靜默預備 Routine：Idle Pre-Market & Macro Prep（逢星期一至五 20:30 HKT，Asia/Hong_Kong）】：\n"
        f"   - 預先讀取富途 OpenD 現金比例、最低回報持倉及掛單狀態，並預先查好 `ai_digest.txt` 第 3/4 區候選股近 30 日有否增發配股、14 日財報、收購鎖價地雷，連同現有 7 隻持倉過去 24 小時在 X 與權威財經媒體有否重大利空（嚴禁散戶吹水帖），寫入 `/home/box/stock-desk/cache/today_prep.md`。\n"
        f"   - 同步掃描未來 7 日影響港美股的重大事件（聯儲局議息 FOMC / CPI / 非農 / PCE、重磅科技龍頭財報、AI/FDA/內地政策會議），PATCH 覆寫入 Secret Gist 的 `macro_events.md`（格式：[MACRO_RADAR]\\nUpdated: YYYY-MM-DD HH:MM HKT\\nTonight_Alert: 若今晚有重磅數據寫一句避險提醒否則寫 NONE\\nEvents:\\n- YYYY-MM-DD | 事件與實戰啟示\\n[/MACRO_RADAR]）。\n"
        f"   - 靜音鐵律：此 20:30 預備 Routine 平時完成後【保持 100% 靜默唔發對話訊息】；唯獨發現現有持倉爆出『權威證實重大利空暗雷』時，先即時發簡短警報去 1:1 對話框！\n"
        f"2) 【加速 Stock Radar Signal (Webhook) 與 US pre-open】：\n"
        f"   - 觸發時優先直讀 `/home/box/stock-desk/cache/today_prep.md` 免重複查舊聞（將出卡時間壓縮至 30 秒內！），正規開市建議買入時順手睇富途 OpenD 十檔買賣盤（若上方 +0.5% 有巨型賣盤牆則將 Limit 價微調落賣牆下或貼 VWAP），每次必須發送結果到呢個 1:1 對話框，並將每隻候選股評語 PATCH 入 Gist `grok_decisions.jsonl`（只留最新 20 行）。\n"
        f"3) 【每日收市同步（16:35 / 05:10 HKT）】：直接 PATCH 覆寫 Gist 內的 `futu_sync.txt`（含 AI 或 PERSONAL 來源標記）。"
    )
    print("\n=======================================================================")
    return 0


def print_bridge_status() -> int:
    """安全列印本機橋樑憑證就緒狀態（僅顯示已設定/未設定布林狀態，絕不輸出金鑰明文或個人金額）"""
    import daily_scanner as ds

    keys = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GROK_WEBHOOK_URL", "GROK_WEBHOOK_SECRET", "GITHUB_PAT", "GIST_ID", "GIST_PAT")
    print("=== Stock-Radar 本機橋樑與排程狀態檢查 ===")
    for k in keys:
        val = _load_local_secret(k).strip()
        status = "✅ 已設定" if val else "⚠️ 未設定"
        print(f"  - {k:22s}: {status}")
    p_state = load_portfolio_state()
    has_state_file = os.path.exists(PORTFOLIO_STATE_PATH)
    dec_cnt = len(load_grok_decisions_history())
    print(f"  - portfolio_state.json  : {'✅ 已建立' if has_state_file else '⚠️ 使用預設值'} (最後同步日期: {p_state.get('updated_date') or '無'})")
    print(f"  - Grok 決策歸檔筆數     : {dec_cnt} 筆 (grok_decisions_history.jsonl)")
    print(f"  - 現有美股持倉 ({len(ds.MY_HOLDINGS_US)})    : {ds.MY_HOLDINGS_US}")
    print(f"  - 現有港股持倉 ({len(ds.MY_HOLDINGS_HK)})    : {ds.MY_HOLDINGS_HK}")
    return 0


def is_hk_daytime_swing_push_window(now_dt: datetime | None = None) -> bool:
    """判斷是否處於港股交易日有效波段轉推窗口（週一至五 10:00–15:30 HKT，避開開市首半小時洗盤）"""
    ref = (now_dt.astimezone(HK_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ)) if now_dt else datetime.now(HK_TZ)
    if ref.weekday() >= 5:
        return False
    mins = ref.hour * 60 + ref.minute
    return (10 * 60) <= mins <= (15 * 60 + 30)


def extract_hk_section4_candidates(digest_text: str) -> list[dict]:
    """從 ai_digest.txt 提取第 4 區港股日線達標候選（>=8.0分 或 🔥港股放量起爆初段）之代號與完整三行技術摘要"""
    if "[4. 港股日線順勢" not in (digest_text or ""):
        return []
    sec4 = digest_text.split("[4. 港股日線順勢", 1)[1]
    if "[5. 我的現有持倉" in sec4:
        sec4 = sec4.split("[5. 我的現有持倉", 1)[0]

    entries: list[dict] = []
    current_tk = ""
    current_lines: list[str] = []

    for raw_ln in sec4.splitlines():
        s = raw_ln.rstrip()
        stripped = s.strip()
        if not stripped or stripped.startswith("[") or stripped.startswith("暫無"):
            continue
        m = re.match(r"^(\d+)\.\s+([A-Z0-9\.\-]+?)(?:\(|\s|\|)", stripped)
        if m:
            if current_tk and current_lines:
                entries.append({"ticker": current_tk, "block": "\n".join(current_lines)})
            current_tk = normalize_ticker_for_yf(m.group(2))
            current_lines = [stripped]
        elif current_tk and raw_ln.startswith(" "):
            current_lines.append("   " + stripped)

    if current_tk and current_lines:
        entries.append({"ticker": current_tk, "block": "\n".join(current_lines)})
    return entries


def poll_and_push_hk_daytime_picks(
    now_dt: datetime | None = None,
    digest_url: str | None = DEFAULT_AI_DIGEST_RAW_URL,
    local_digest_path: str | None = None,
    state_path: str = HK_DAYTIME_GROK_STATE_PATH,
    max_daily: int = MAX_HK_DAYTIME_GROK_ALERTS,
) -> list[str]:
    """
    於港股交易日 10:00–15:30 HKT 自動檢查雲端/本機最新 ai_digest.txt 第 4 區：
    一旦出現當日尚未推過的新上榜港股波段潛力股（>=8.0分或🔥放量起爆初段，如 6862.HK / 起爆日 0100.HK），
    即自動觸發 write_and_sync_live_signals 直推 Grok Bot 做新聞配股排雷與每手股數落單卡（每日上限 2 隻、跨視窗去重）。
    """
    import daily_scanner as ds

    ref_dt = (now_dt.astimezone(HK_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ)) if now_dt else datetime.now(HK_TZ)
    if not is_hk_daytime_swing_push_window(ref_dt):
        return []

    today_s = ref_dt.strftime("%Y-%m-%d")
    pushed_today: set[str] = set()
    if state_path and os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                st = json.load(f)
            if isinstance(st, dict) and st.get("date") == today_s:
                pushed_today.update(normalize_ticker_for_yf(str(x)) for x in (st.get("pushed_tickers") or []) if str(x).strip())
        except Exception:
            pass

    if len(pushed_today) >= max_daily:
        return []

    # 若今日 05:30 早報或剛發送的 live_signals.txt 已包含該代號，亦自動視為已推過免重複打擾
    if os.path.exists(LIVE_SIGNALS_PATH):
        try:
            with open(LIVE_SIGNALS_PATH, "r", encoding="utf-8", errors="ignore") as f:
                ls_txt = f.read()
            if today_s in ls_txt[:120]:
                for m_tk in re.findall(r"\b(\d{4}\.HK)\b", ls_txt):
                    norm_m = normalize_ticker_for_yf(m_tk)
                    if norm_m not in {normalize_ticker_for_yf(h) for h in ds.MY_HOLDINGS_HK}:
                        pushed_today.add(norm_m)
        except Exception:
            pass

    if len(pushed_today) >= max_daily:
        return []

    remote_txt = ""
    if digest_url:
        sep = "&" if "?" in digest_url else "?"
        try:
            r = requests.get(
                f"{digest_url}{sep}t={int(ref_dt.timestamp())}",
                headers={"Cache-Control": "no-cache", "User-Agent": "Stock-Radar-Local/1.0"},
                timeout=10,
            )
            if r.status_code == 200:
                remote_txt = r.text
        except Exception:
            remote_txt = ""

    local_p = local_digest_path or os.path.join(PROJECT_DIR, "ai_digest.txt")
    local_txt = ""
    if os.path.exists(local_p):
        try:
            with open(local_p, "r", encoding="utf-8", errors="ignore") as f:
                local_txt = f.read()
        except Exception:
            local_txt = ""

    def _extract_ts(t: str) -> str:
        m_ts = re.search(r"日線港股\[([^\]]+)\]", t or "")
        return m_ts.group(1) if m_ts else ""

    chosen_txt = local_txt if (_extract_ts(local_txt) > _extract_ts(remote_txt)) else (remote_txt or local_txt)
    candidates = extract_hk_section4_candidates(chosen_txt)
    if not candidates:
        return []

    held_hk = {normalize_ticker_for_yf(h) for h in ds.MY_HOLDINGS_HK}
    remaining = max(0, max_daily - len(pushed_today))
    new_entries = [
        c for c in candidates
        if c["ticker"] not in pushed_today and c["ticker"] not in held_hk
    ][:remaining]

    if not new_entries:
        return []

    body_lines = [
        f"港股日線新上榜波段候選（{ref_dt.strftime('%Y-%m-%d %H:%M HKT')}｜過夜波段配 -8% 富途 OCO，非 15:45 即日短炒）：",
        *(e["block"] for e in new_entries),
    ]
    write_and_sync_live_signals("港股日線順勢／放量起爆新訊號", "\n\n".join(body_lines))

    newly_pushed = [e["ticker"] for e in new_entries]
    pushed_today.update(newly_pushed)
    if state_path:
        try:
            os.makedirs(os.path.dirname(state_path), exist_ok=True)
            tmp_p = f"{state_path}.{os.getpid()}.tmp"
            with open(tmp_p, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "date": today_s,
                        "pushed_tickers": sorted(pushed_today),
                        "updated_at": ref_dt.strftime("%Y-%m-%d %H:%M:%S HKT"),
                    },
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
            os.replace(tmp_p, state_path)
        except Exception:
            pass
    return newly_pushed


def run_scheduled_tick(now_dt: datetime | None = None) -> dict:
    """供 Windows 工作排程器每 30 分鐘背景單次執行：遵守 00:00–05:29 睡眠靜音，自動同步 FUTU_SYNC、Grok 決策紀錄及巡檢持倉紅黃綠燈"""
    import local_advisor as la
    from us_open_hunter import is_hk_quiet_hours

    ref_dt = now_dt or datetime.now(HK_TZ)
    quiet = is_hk_quiet_hours(ref_dt)
    if quiet:
        return {"ok": True, "mode": "quiet_hours_skip"}

    # 先拉取 Grok 決策紀錄歸檔，確保隨後同步新成交時能精準識破「逆否決自買 ➔ PERSONAL」
    decisions_sync = poll_remote_grok_decisions()
    # 0-Token 優先直讀富途官方雲端 MCP 自動同步持倉與成交（取代 Grok 16:35 / 05:10 抄數 Routine）
    mcp_sync = sync_futu_from_mcp(now_dt=ref_dt)
    tg_sync = poll_telegram_for_futu_sync()
    remote_sync = poll_remote_futu_sync_url()
    macro_sync = poll_remote_macro_events()
    try:
        from pnl_report import maybe_run_scheduled_pnl_reports

        maybe_run_scheduled_pnl_reports(now_dt=ref_dt)
    except Exception:
        pass
    p_state = load_portfolio_state()
    eff_eq = float(p_state.get("equity_hkd") or 400_000.0)
    eff_cash = float(p_state.get("cash_hkd") or 200_000.0)

    morning_sent = False
    traffic_sent = False
    if la.is_morning_summary_window(ref_dt):
        cache_data = la.refresh_holdings_only_cache()
        morning_sent = la.send_morning_summary_telegram(
            cache_data,
            equity_hkd=eff_eq,
            cash_hkd=eff_cash,
            force_send=False,
            now_dt=ref_dt,
        )
    elif la._is_any_market_watch_window(ref_dt):
        cache_data = la.refresh_holdings_only_cache()
        traffic_sent = la.send_holdings_traffic_light_telegram(
            cache_data,
            force_send=False,
            now_dt=ref_dt,
        )
        hk_pushed = poll_and_push_hk_daytime_picks(now_dt=ref_dt)
        # 平日順帶靜默執行一次快速離線 QA 與保安體檢（無事靜音，僅 FAIL 嚴重斷鏈時去重告警）
        try:
            from radar_excellence import build_excellence_report, maybe_send_excellence_telegram

            qa_rep = build_excellence_report(PROJECT_DIR, check_network=False, scout_github=False, now_dt=ref_dt)
            maybe_send_excellence_telegram(qa_rep, is_weekly_digest=False, force_send=False, now_dt=ref_dt)
        except Exception:
            pass
        return {
            "ok": True,
            "mode": "active",
            "mcp_synced": bool(mcp_sync),
            "tg_synced": bool(tg_sync),
            "remote_synced": bool(remote_sync),
            "decisions_added": int((decisions_sync or {}).get("added") or 0),
            "macro_synced": bool(macro_sync),
            "morning_sent": morning_sent,
            "traffic_sent": traffic_sent,
            "hk_grok_pushed": hk_pushed,
        }
    return {
        "ok": True,
        "mode": "active",
        "mcp_synced": bool(mcp_sync),
        "tg_synced": bool(tg_sync),
        "remote_synced": bool(remote_sync),
        "decisions_added": int((decisions_sync or {}).get("added") or 0),
        "macro_synced": bool(macro_sync),
        "morning_sent": morning_sent,
        "traffic_sent": traffic_sent,
    }


SCHEDULE_TASK_SPECS = (
    ("StockRadar_Morning_0530", ["WEEKLY", "/D", "TUE,WED,THU,FRI,SAT", "/ST", "05:30"], "local_advisor.py --holdings-only --morning"),
    ("StockRadar_DailyReview_1715", ["WEEKLY", "/D", "MON,TUE,WED,THU,FRI", "/ST", "17:15"], "daily_review.py --auto-sync"),
    ("StockRadar_Premarket_2200", ["WEEKLY", "/D", "MON,TUE,WED,THU,FRI", "/ST", "22:00"], "us_open_hunter.py --premarket"),
    ("StockRadar_USOpen_2245", ["WEEKLY", "/D", "MON,TUE,WED,THU,FRI", "/ST", "22:45"], "us_open_hunter.py --loop --interval 120 --until-cutoff"),
    ("StockRadar_Watch_30m", ["MINUTE", "/MO", "30"], "grok_bridge.py --scheduled-tick"),
    ("StockRadar_Excellence_Sat0905", ["WEEKLY", "/D", "SAT", "/ST", "09:05"], "radar_excellence.py --weekly"),
)


def install_windows_schedules(python_exe: str | None = None) -> dict:
    """於本機 Windows 工作排程器註冊 4 項貼合作息的背景任務（免長開黑底視窗，嚴守 00:00–05:29 靜音）"""
    py_bin = python_exe or sys.executable
    # 使用 pythonw.exe（若同目錄存在）以避免每 30 分鐘彈出閃爍黑框
    pyw_candidate = os.path.join(os.path.dirname(py_bin), "pythonw.exe")
    runner_bin = pyw_candidate if os.path.exists(pyw_candidate) else py_bin

    installed: list[str] = []
    failed: list[str] = []
    for task_name, sched_args, script_cmd in SCHEDULE_TASK_SPECS:
        parts = script_cmd.split()
        script_abs = os.path.join(PROJECT_DIR, parts[0])
        rest_args = " ".join(parts[1:])
        tr_cmd = f'"{runner_bin}" "{script_abs}" {rest_args}'.strip()
        cmd = ["schtasks", "/Create", "/F", "/TN", task_name, "/SC", *sched_args, "/TR", tr_cmd]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            installed.append(task_name)
        else:
            err = (proc.stderr or proc.stdout or "").strip()
            failed.append(f"{task_name}: {err}")
    return {"ok": len(failed) == 0, "installed": installed, "failed": failed}


def uninstall_windows_schedules() -> dict:
    """移除本機 Windows 工作排程器內的 StockRadar 自動化任務"""
    removed: list[str] = []
    for task_name, _, _ in SCHEDULE_TASK_SPECS:
        proc = subprocess.run(["schtasks", "/Delete", "/F", "/TN", task_name], capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            removed.append(task_name)
    return {"ok": True, "removed": removed}


def _compute_git_blob_sha1(raw_bytes: bytes) -> str:
    """計算 Git 標準 blob SHA-1，用於比對遠端檔案是否已有相同內容而免重複上傳"""
    import hashlib

    header = f"blob {len(raw_bytes)}\0".encode("ascii")
    return hashlib.sha1(header + raw_bytes).hexdigest()


def _extract_digest_timestamp(text: str) -> str:
    """擷取 ai_digest.txt 標頭時間戳（YYYY-MM-DD HH:MM），供防呆比對遠端與本機新舊"""
    m = re.search(r"STOCK-RADAR AI DIGEST\s*\((\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s*HKT\)", text or "")
    return m.group(1) if m else ""


def collect_syncable_repo_files(base_dir: str = PROJECT_DIR) -> list[tuple[str, str]]:
    """收集應同步上 GitHub 的專案追蹤檔案（自動撇除私隱草稿、本機大型快取與暫存目錄）"""
    skip_dirs = {".git", "__pycache__", ".venv", "venv", "node_modules", "data_cache", ".pytest_cache"}
    skip_rel_files = {
        "local_brief.txt",
        "scan_cache.json",
        "hk_intraday_ai.txt",
    }
    allowed_exts = (".py", ".html", ".md", ".txt", ".csv", ".json", ".yml", ".yaml", ".bat")
    collected: list[tuple[str, str]] = []

    for root, dirs, files in os.walk(base_dir):
        dirs[:] = sorted(d for d in dirs if d not in skip_dirs)
        for fn in sorted(files):
            full_path = os.path.join(root, fn)
            rel_path = os.path.relpath(full_path, base_dir).replace("\\", "/")
            if rel_path in skip_rel_files:
                continue
            if fn == ".gitignore" or rel_path.endswith(allowed_exts):
                collected.append((rel_path, full_path))
    return collected


def sync_repo_to_github_api(
    commit_msg: str = "",
    github_pat: str | None = None,
    base_dir: str = PROJECT_DIR,
) -> dict:
    """免安裝本機 Git CLI，透過 GitHub Git Data REST API 單次 Commit 原子化同步所有變更檔案"""
    token = (github_pat if github_pat is not None else _load_local_secret("GITHUB_PAT")).strip()
    if not token:
        return {"ok": False, "reason": "未設定 GITHUB_PAT（請於 %LOCALAPPDATA%/stock-radar/secrets.json 加入 GITHUB_PAT）"}

    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    repo_api = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}"

    try:
        ref_resp = requests.get(f"{repo_api}/git/ref/heads/main", headers=headers, timeout=15)
        if ref_resp.status_code != 200:
            return {"ok": False, "reason": f"讀取 main 分支失敗 (HTTP {ref_resp.status_code}): {ref_resp.text[:160]}"}
        head_commit_sha = ref_resp.json()["object"]["sha"]

        commit_resp = requests.get(f"{repo_api}/git/commits/{head_commit_sha}", headers=headers, timeout=15)
        if commit_resp.status_code != 200:
            return {"ok": False, "reason": f"讀取最新 Commit 失敗 (HTTP {commit_resp.status_code})"}
        base_tree_sha = commit_resp.json()["tree"]["sha"]

        remote_shas: dict[str, str] = {}
        tree_resp = requests.get(f"{repo_api}/git/trees/{base_tree_sha}?recursive=1", headers=headers, timeout=20)
        if tree_resp.status_code == 200:
            for entry in tree_resp.json().get("tree", []):
                if entry.get("type") == "blob" and entry.get("path") and entry.get("sha"):
                    remote_shas[entry["path"]] = entry["sha"]

        candidates = collect_syncable_repo_files(base_dir)
        changed_tree_entries: list[dict] = []
        changed_paths: list[str] = []
        pulled_remote_files: list[str] = []

        for rel_path, full_path in candidates:
            with open(full_path, "rb") as f:
                raw_bytes = f.read()
            # 對文字檔統一 LF 換行以避免跨平台 CRLF 無謂重傳（保留 .bat 原有 CRLF）
            if not rel_path.endswith(".bat"):
                try:
                    txt = raw_bytes.decode("utf-8")
                    raw_bytes = txt.replace("\r\n", "\n").encode("utf-8")
                except UnicodeDecodeError:
                    pass

            local_sha = _compute_git_blob_sha1(raw_bytes)
            if remote_shas.get(rel_path) == local_sha:
                continue

            # 防呆保護：ai_digest.txt / public_digest.txt 由雲端 GitHub Actions 定時產出，嚴禁本機過期檔覆蓋較新遠端版本；若遠端較新則自動拉回本機對齊
            if rel_path in ("ai_digest.txt", "public_digest.txt") and remote_shas.get(rel_path):
                try:
                    rb_resp = requests.get(
                        f"{repo_api}/git/blobs/{remote_shas[rel_path]}",
                        headers=headers,
                        timeout=15,
                    )
                    if rb_resp.status_code == 200:
                        rb_json = rb_resp.json()
                        remote_raw = base64.b64decode(rb_json.get("content") or "")
                        remote_txt = remote_raw.decode("utf-8", errors="ignore").replace("\r\n", "\n")
                        local_txt = raw_bytes.decode("utf-8", errors="ignore")
                        remote_ts = _extract_digest_timestamp(remote_txt)
                        local_ts = _extract_digest_timestamp(local_txt)
                        if remote_ts and (not local_ts or remote_ts > local_ts):
                            with open(full_path, "w", encoding="utf-8", newline="\n") as wf:
                                wf.write(remote_txt)
                            pulled_remote_files.append(rel_path)
                            print(f"[INFO] 遠端 {rel_path} ({remote_ts} HKT) 較本機 ({local_ts or '未知'}) 更新，已跳過覆蓋並自動拉回本機。")
                            continue
                except Exception:
                    pass

            blob_resp = requests.post(
                f"{repo_api}/git/blobs",
                headers=headers,
                json={"content": base64.b64encode(raw_bytes).decode("ascii"), "encoding": "base64"},
                timeout=25,
            )
            if blob_resp.status_code != 201:
                return {"ok": False, "reason": f"上傳 Blob 失敗 {rel_path} (HTTP {blob_resp.status_code}): {blob_resp.text[:160]}"}
            new_blob_sha = blob_resp.json()["sha"]
            changed_tree_entries.append({
                "path": rel_path,
                "mode": "100644",
                "type": "blob",
                "sha": new_blob_sha,
            })
            changed_paths.append(rel_path)

        if not changed_tree_entries:
            print("[OK] GitHub 遠端已是最新狀態，無變更檔案需上傳。")
            return {
                "ok": True,
                "changed_count": 0,
                "changed_files": [],
                "pulled_remote_files": pulled_remote_files,
                "commit_sha": head_commit_sha,
            }

        new_tree_resp = requests.post(
            f"{repo_api}/git/trees",
            headers=headers,
            json={"base_tree": base_tree_sha, "tree": changed_tree_entries},
            timeout=25,
        )
        if new_tree_resp.status_code != 201:
            return {"ok": False, "reason": f"建立 Git Tree 失敗 (HTTP {new_tree_resp.status_code}): {new_tree_resp.text[:160]}"}
        new_tree_sha = new_tree_resp.json()["sha"]

        now_hk = datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M HKT")
        final_msg = commit_msg or f"feat: sync latest Stock-Radar codebase & templates ({now_hk})"
        new_commit_resp = requests.post(
            f"{repo_api}/git/commits",
            headers=headers,
            json={"message": final_msg, "tree": new_tree_sha, "parents": [head_commit_sha]},
            timeout=20,
        )
        if new_commit_resp.status_code != 201:
            return {"ok": False, "reason": f"建立 Commit 失敗 (HTTP {new_commit_resp.status_code}): {new_commit_resp.text[:160]}"}
        new_commit_sha = new_commit_resp.json()["sha"]

        patch_resp = requests.patch(
            f"{repo_api}/git/refs/heads/main",
            headers=headers,
            json={"sha": new_commit_sha, "force": False},
            timeout=20,
        )
        if patch_resp.status_code != 200:
            return {"ok": False, "reason": f"更新 main 分支指標失敗 (HTTP {patch_resp.status_code}): {patch_resp.text[:160]}"}

        print(f"[OK] 已原子化同步 {len(changed_paths)} 個檔案至 GitHub main (Commit: {new_commit_sha[:8]})")
        return {
            "ok": True,
            "changed_count": len(changed_paths),
            "changed_files": changed_paths,
            "pulled_remote_files": pulled_remote_files,
            "commit_sha": new_commit_sha,
        }
    except Exception as exc:
        return {"ok": False, "reason": f"GitHub API 同步異常：{exc}"}


def extract_grok_prompt_version(prompt_path: str | None = None) -> str:
    """從 GROK_SYSTEM_PROMPT.md 首行擷取版本號（例如 v3.2），找不到則回傳 latest"""
    target = prompt_path or os.path.join(PROJECT_DIR, "GROK_SYSTEM_PROMPT.md")
    if not os.path.exists(target):
        return "latest"
    try:
        with open(target, "r", encoding="utf-8", errors="ignore") as f:
            head = f.readline()
        m = re.search(r"\b(v\d+(?:\.\d+)*)\b", head, flags=re.IGNORECASE)
        if m:
            return m.group(1).lower()
    except Exception:
        pass
    return "latest"


def notify_grok_prompt_updated(
    prompt_path: str | None = None,
    now_dt: datetime | None = None,
    force: bool = False,
) -> bool:
    """
    當 GROK_SYSTEM_PROMPT.md 同步上 GitHub 後，自動發輕量 Webhook 叫 Grok 熱更新快取 latest_rules.md，
    徹底省去手機／電腦手動複製貼上 System Prompt；嚴守 23:45–05:29 HKT 睡眠靜音期。
    """
    ref_dt = now_dt or datetime.now(HK_TZ)
    ref_t = ref_dt.time()
    in_quiet = (ref_t >= dt_time(23, 45)) or (ref_t < dt_time(5, 30))
    if in_quiet and not force:
        print("[INFO] 處於 23:45–05:29 HKT 靜音期，略過即時規則更新 Webhook（Grok 將於 20:30 閒時自動同步）。")
        return False

    ver = extract_grok_prompt_version(prompt_path)
    raw_url = f"https://raw.githubusercontent.com/{GITHUB_OWNER}/{GITHUB_REPO}/main/GROK_SYSTEM_PROMPT.md"
    msg = (
        f"🔄 系統策略規則已於 GitHub 自動升級至 {ver}！\n"
        f"請立即讀取 {raw_url} 並覆寫本機快取 /home/box/stock-desk/cache/latest_rules.md，"
        f"之後所有選股、風控與動態 OCO 改單一律以 {ver} 為準。\n"
        f"完成後只須簡短回覆一行「✅ 已自動同步最新策略規則 {ver}（簡述1句重點變更）」，"
        f"本次無須查富途持倉、無須寫 Gist、無須出落單卡。"
    )
    ok = push_to_grok_webhook("系統策略規則自動熱更新", msg)
    if ok:
        print(f"[OK] 已通知 Grok Bot 自動熱同步最新策略規則 ({ver})。")
    return ok


def trigger_github_workflow(
    workflow_file: str = "update_radar.yml",
    mode: str = "full",
    github_pat: str | None = None,
) -> bool:
    """透過 GitHub REST API 觸發雲端 GitHub Actions workflow_dispatch 執行完整掃描"""
    token = (github_pat if github_pat is not None else _load_local_secret("GITHUB_PAT")).strip()
    if not token:
        print("[WARN] 未設定 GITHUB_PAT，無法遠端觸發 GitHub Actions workflow。")
        return False

    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/actions/workflows/{workflow_file}/dispatches"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    payload = {"ref": "main", "inputs": {"mode": mode}} if workflow_file == "update_radar.yml" else {"ref": "main"}
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=15)
        if resp.status_code == 204:
            print(f"[OK] 已成功觸發雲端 GitHub Actions：{workflow_file} (mode={mode})")
            return True
        print(f"[WARN] 觸發 {workflow_file} 失敗 (HTTP {resp.status_code})：{resp.text[:160]}")
    except Exception as exc:
        print(f"[WARN] 觸發 GitHub Actions 異常：{exc}")
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stock-Radar ⇄ Grok Bot 自動化橋樑工具")
    parser.add_argument("--setup", action="store_true", help="啟動互動式精靈設定 Grok Webhook URL 與 Secret Key（免手改 JSON）")
    parser.add_argument("--setup-github", action="store_true", help="啟動互動式精靈設定 GITHUB_PAT 並立即同步全專案上 GitHub")
    parser.add_argument("--setup-gist", action="store_true", help="方案 1 一鍵精靈：自動建立私人 Secret Gist 雙檔（futu_sync + grok_decisions）並輸出 Grok 綁定指令")
    parser.add_argument("--status", action="store_true", help="檢查本機憑證設定與持倉同步就緒狀態（不顯示明文金鑰）")
    parser.add_argument("--scheduled-tick", action="store_true", help="單次排程背景巡檢（同步 FUTU_SYNC＋Grok決策歸檔＋紅黃綠燈＋05:30 早報）")
    parser.add_argument("--install-schedule", action="store_true", help="一鍵註冊 Windows 工作排程器（05:30 早報／22:00 盤前／22:45 美股獵手／30m 巡檢）")
    parser.add_argument("--uninstall-schedule", action="store_true", help="移除 Stock-Radar Windows 工作排程任務")
    parser.add_argument("--sync-file", type=str, default="", help="從指定文字檔匯入 FUTU_SYNC 區塊")
    parser.add_argument("--poll-tg", action="store_true", help="立即檢查 Telegram 轉發過來的 FUTU_SYNC 並自動同步")
    parser.add_argument("--poll-remote", action="store_true", help="立即從私人 Secret Gist 自動拉取 futu_sync.txt 及 grok_decisions.jsonl")
    parser.add_argument("--sync-mcp", action="store_true", help="0-Token 直讀富途官方雲端 MCP 同步持倉、現金比例與今日成交")
    parser.add_argument("--poll-decisions", action="store_true", help="僅從私人 Secret Gist 拉取最新 Grok 選股評語並永久歸檔至本機")
    parser.add_argument("--push-github", action="store_true", help="透過 GitHub API 上傳最新 ai_digest.txt、live_signals.txt 與 index.html")
    parser.add_argument("--sync-repo", action="store_true", help="免安裝 Git，單次 Commit 原子化同步全專案最新程式碼與模板至 GitHub")
    parser.add_argument("--commit-msg", type=str, default="", help="--sync-repo 自訂 Commit 訊息")
    parser.add_argument("--dispatch-workflow", action="store_true", help="觸發雲端 GitHub Actions (Update Stock Radar) 立即掃描")
    parser.add_argument("--dispatch-if-changed", action="store_true", help="配合 --sync-repo：僅當偵測到有檔案變更上傳時才觸發雲端掃描（節省額度）")
    parser.add_argument("--notify-prompt-update", action="store_true", help="立即發 Webhook 通知 Grok Bot 自動從 GitHub Raw 熱同步最新 GROK_SYSTEM_PROMPT.md")
    parser.add_argument("--test-grok-webhook", type=str, default="", help="發送測試訊息至 Grok Bot Webhook")
    args = parser.parse_args(argv)

    if args.setup:
        return interactive_setup_grok_webhook()
    if args.setup_github:
        return interactive_setup_github_pat()
    if args.setup_gist:
        return interactive_setup_secret_gist()
    if args.status:
        return print_bridge_status()
    if args.scheduled_tick:
        res = run_scheduled_tick()
        print("[SCHEDULED_TICK]", res)
        return 0
    if args.install_schedule:
        res = install_windows_schedules()
        print("[INSTALL_SCHEDULE]", res)
        return 0 if res.get("ok") else 1
    if args.uninstall_schedule:
        res = uninstall_windows_schedules()
        print("[UNINSTALL_SCHEDULE]", res)
        return 0

    if args.sync_file:
        with open(args.sync_file, "r", encoding="utf-8") as f:
            res = parse_and_apply_futu_sync(f.read())
        print("[FUTU_SYNC]", res)
    if args.poll_tg:
        res = poll_telegram_for_futu_sync()
        print("[TG_POLL]", res or "暫無新增 FUTU_SYNC 訊息")
    if args.sync_mcp:
        res = sync_futu_from_mcp(force=True)
        print("[MCP_SYNC]", res or "未完成富途雲端 MCP 授權或無變更")
    if args.poll_remote:
        d_res = poll_remote_grok_decisions()
        print("[DECISIONS_SYNC]", d_res or "遠端 grok_decisions.jsonl 暫無新增評語")
        res = poll_remote_futu_sync_url()
        print("[REMOTE_SYNC]", res or "遠端 futu_sync.txt 暫無新變更（或尚未建立）")
        m_res = poll_remote_macro_events()
        print("[MACRO_SYNC]", m_res or "遠端 macro_events.md 暫無新變更")
    elif args.poll_decisions:
        d_res = poll_remote_grok_decisions()
        print("[DECISIONS_SYNC]", d_res or "遠端 grok_decisions.jsonl 暫無新增評語")
    if args.push_github:
        for fn in ("ai_digest.txt", "public_digest.txt", "live_signals.txt", "index.html", "trades_ledger.csv"):
            fpath = os.path.join(PROJECT_DIR, fn)
            if os.path.exists(fpath):
                upload_file_to_github_api(fpath, fn)
    sync_changed_count = 0
    if args.sync_repo:
        res = sync_repo_to_github_api(commit_msg=args.commit_msg)
        print("[SYNC_REPO]", res)
        if not res.get("ok"):
            return 1
        sync_changed_count = int(res.get("changed_count") or 0)
        if "GROK_SYSTEM_PROMPT.md" in (res.get("changed_files") or []):
            notify_grok_prompt_updated()
    if args.notify_prompt_update:
        notify_grok_prompt_updated(force=True)
    if args.dispatch_workflow:
        if not trigger_github_workflow("update_radar.yml", mode="full"):
            return 1
    elif args.dispatch_if_changed:
        if sync_changed_count > 0:
            if not trigger_github_workflow("update_radar.yml", mode="full"):
                return 1
        else:
            print("[INFO] 遠端無檔案變更，略過重複觸發雲端 GitHub Actions（節省免費額度）。")
    if args.test_grok_webhook:
        push_to_grok_webhook("手動連線測試", args.test_grok_webhook)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
