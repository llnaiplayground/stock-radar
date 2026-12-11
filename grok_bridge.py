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
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from analyzer import normalize_ticker_for_yf  # noqa: E402
from hk_intraday_radar import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, _load_local_secret, _post_telegram_message  # noqa: E402
from trade_ledger import close_trade, load_trades, record_trade  # noqa: E402

HK_TZ = ZoneInfo("Asia/Hong_Kong")
LOCAL_APPDATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "stock-radar",
)
PORTFOLIO_STATE_PATH = os.path.join(LOCAL_APPDATA_DIR, "portfolio_state.json")
LIVE_SIGNALS_PATH = os.path.join(PROJECT_DIR, "live_signals.txt")

GITHUB_OWNER = "llnaiplayground"
GITHUB_REPO = "stock-radar"
DEFAULT_FUTU_SYNC_RAW_URL = f"https://raw.githubusercontent.com/{GITHUB_OWNER}/{GITHUB_REPO}/main/futu_sync.txt"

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
    """組裝餵給 Grok Bot 的結構化決策指令：依『現倉紅燈緊急審核』或『新候選排雷換馬』自動切換精準焦點"""
    if "紅燈" in event_type:
        return (
            f"【Stock-Radar 現倉緊急警報觸發：{event_type}｜{now_hk}】\n"
            f"以下現有持倉剛於盤中／巡檢觸發「🔴 紅燈警戒（跌穿防守位、逼近止蝕或結構轉弱）」，請嚴格按 3 步回覆（精簡直接）：\n"
            f"1) 【查富途實盤與止蝕單】：即時讀取富途 OpenD 核對該紅燈持倉的最新現價、盈虧回報率%及止蝕單狀態（有否漏掛或錯掛觸價市價單）。\n"
            f"2) 【查突發新聞判斷去留】：即時檢索財經新聞、公告與 X，查明下跌屬「突發基本面利空／配股／業績爆雷」抑或「隨大市正常震盪回調」。\n"
            f"3) 【明確去留結論與落單卡】：第一行直接寫明「🚨 建議即時限價沽出離場（或順勢換入 ai_digest.txt 第3/4區即食強股）」抑或「🛡️ 暫無實質利空，嚴守 Stop-Limit 止蝕位續觀望」，並附上可直接照抄的富途 Limit 沽出或 Stop-Limit 修正行動卡！\n\n"
            f"--- 以下為觸發紅燈之持倉明細 ---\n{summary_text}"
        )

    return (
        f"【Stock-Radar 自動訊號觸發：{event_type}｜{now_hk}】\n"
        f"請嚴格按 v2.2 規範審核後回覆（精簡直接、500字內）：\n"
        f"1) 【先審視富途現倉與可用現金（識破富途 OCO 實況）】：讀取富途 OpenD 核對可用現金及各持倉回報率%。⚠️注意：富途 OCO 二選一單在 OpenD 不顯示 OCO 標籤、不支援夜盤且預設觸發價==限價；凡同一持倉已有同股數止賺+止蝕雙單，一律視為「✅ OCO 已掛妥無須改單」，嚴禁要求下調 0.5% 限價或止賺補勾夜盤！\n"
        f"2) 【新聞排雷（踩雷一票否決）與 S2 三級大市開關】：核查候選股近 30 日有否公司增發抽水/配股/供股、港股大股東配售、收購鎖價、14 日財報雷區及賣盤壓頂（踩中即判 ❌ 建議唔買（一票否決）；美股高層個人例行 10b5-1/Form 4 賣股不否決；Form 4 Code P 高層真金增持優先加分；嚴禁用美股四關低分否決）。按 S2 大市政權決定力度：🟢SPY>=20MA 標準倉(1%風險)｜🟡SPY 20~50MA 黃金回踩區必須建議「半注(0.5%風險)試倉買入」勿罷買｜🔴SPY<50MA 日線暫停新開倉留現金。\n"
        f"3) 【現金不足賣最低回報股換馬】：若新股達標應買但現金不足，從非 ETF 現倉找出目前回報率%最低一隻，扣除換倉成本後新股明顯更優才建議「🔄 先沽最低回報股再換馬買入」。\n"
        f"4) 【黑白分明三段式回覆】：①【現倉現金審視＆大市定調】➔ ②【候選股排雷與明確結論】➔ ③【今日你需親手執行的富途操作】（⚠️已掛妥不變的現倉單與 ❌否決股嚴禁出卡覆述！有動作必標明【👉 需新落單買入】或【👉 需修改掛單：舊價X➔新價Y】；若無動作只寫一句「🙌 今日無須在富途執行任何買賣或改單操作。」）。\n\n"
        f"--- 以下為 Stock-Radar 候選訊號 ---\n{summary_text}"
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


def parse_and_apply_futu_sync(
    raw_text: str,
    ledger_path: str | None = None,
    state_path: str = PORTFOLIO_STATE_PATH,
    scanner_path: str | None = None,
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
                note_s = parts[9] if len(parts) > 9 else ""
                already = any(
                    r["ticker"] == tk_norm and r["entry_date"] == t_date and abs(float(r["entry_price"]) - e_px) < 1e-3
                    for r in existing_trades
                )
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
                _post_telegram_message(
                    f"✅ 【本機已自動同步 FUTU_SYNC】\n"
                    f"日期：{res.get('date') or '最新'}｜美股持倉 {len(res.get('us_holdings') or [])} 隻｜港股持倉 {len(res.get('hk_holdings') or [])} 隻\n"
                    f"新開倉記錄：{res['trades_opened']} 筆｜平倉記錄：{res['trades_closed']} 筆（無須再人手貼入 Antigravity！）"
                )

    latest_state = load_portfolio_state(state_path=state_path)
    latest_state["last_tg_update_id"] = max_uid
    save_portfolio_state(latest_state, state_path=state_path)
    return applied_result


def poll_remote_futu_sync_url(
    sync_url: str | None = None,
    state_path: str = PORTFOLIO_STATE_PATH,
    ledger_path: str | None = None,
    scanner_path: str | None = None,
    notify_telegram: bool = True,
) -> dict | None:
    """路線 B（零複製貼上）：自動讀取 Grok 收市寫入 GitHub / Secret Gist 的 futu_sync.txt 並於有變更時自動套用"""
    import hashlib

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


def print_bridge_status() -> int:
    """安全列印本機橋樑憑證就緒狀態（僅顯示已設定/未設定布林狀態，絕不輸出金鑰明文或個人金額）"""
    import daily_scanner as ds

    keys = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GROK_WEBHOOK_URL", "GROK_WEBHOOK_SECRET", "GITHUB_PAT")
    print("=== Stock-Radar 本機橋樑與排程狀態檢查 ===")
    for k in keys:
        val = _load_local_secret(k).strip()
        status = "✅ 已設定" if val else "⚠️ 未設定"
        print(f"  - {k:22s}: {status}")
    p_state = load_portfolio_state()
    has_state_file = os.path.exists(PORTFOLIO_STATE_PATH)
    print(f"  - portfolio_state.json  : {'✅ 已建立' if has_state_file else '⚠️ 使用預設值'} (最後同步日期: {p_state.get('updated_date') or '無'})")
    print(f"  - 現有美股持倉 ({len(ds.MY_HOLDINGS_US)})    : {ds.MY_HOLDINGS_US}")
    print(f"  - 現有港股持倉 ({len(ds.MY_HOLDINGS_HK)})    : {ds.MY_HOLDINGS_HK}")
    return 0


def run_scheduled_tick(now_dt: datetime | None = None) -> dict:
    """供 Windows 工作排程器每 30 分鐘背景單次執行：遵守 00:00–05:29 睡眠靜音，自動同步 FUTU_SYNC 及巡檢持倉紅黃綠燈"""
    import local_advisor as la
    from us_open_hunter import is_hk_quiet_hours

    ref_dt = now_dt or datetime.now(HK_TZ)
    quiet = is_hk_quiet_hours(ref_dt)
    if quiet:
        return {"ok": True, "mode": "quiet_hours_skip"}

    tg_sync = poll_telegram_for_futu_sync()
    remote_sync = poll_remote_futu_sync_url()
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
        "tg_synced": bool(tg_sync),
        "remote_synced": bool(remote_sync),
        "morning_sent": morning_sent,
        "traffic_sent": traffic_sent,
    }


SCHEDULE_TASK_SPECS = (
    ("StockRadar_Morning_0530", ["WEEKLY", "/D", "TUE,WED,THU,FRI,SAT", "/ST", "05:30"], "local_advisor.py --holdings-only --morning"),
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


def collect_syncable_repo_files(base_dir: str = PROJECT_DIR) -> list[tuple[str, str]]:
    """收集應同步上 GitHub 的專案追蹤檔案（自動撇除私隱草稿、本機大型快取與暫存目錄）"""
    skip_dirs = {".git", "__pycache__", ".venv", "venv", "node_modules", "data_cache", ".pytest_cache"}
    skip_rel_files = {
        "local_brief.txt",
        "scan_cache.json",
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
            return {"ok": True, "changed_count": 0, "changed_files": [], "commit_sha": head_commit_sha}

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
            "commit_sha": new_commit_sha,
        }
    except Exception as exc:
        return {"ok": False, "reason": f"GitHub API 同步異常：{exc}"}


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
    parser.add_argument("--status", action="store_true", help="檢查本機憑證設定與持倉同步就緒狀態（不顯示明文金鑰）")
    parser.add_argument("--scheduled-tick", action="store_true", help="單次排程背景巡檢（同步 FUTU_SYNC＋紅黃綠燈＋05:30 早報，遵守睡眠靜音）")
    parser.add_argument("--install-schedule", action="store_true", help="一鍵註冊 Windows 工作排程器（05:30 早報／22:00 盤前／22:45 美股獵手／30m 巡檢）")
    parser.add_argument("--uninstall-schedule", action="store_true", help="移除 Stock-Radar Windows 工作排程任務")
    parser.add_argument("--sync-file", type=str, default="", help="從指定文字檔匯入 FUTU_SYNC 區塊")
    parser.add_argument("--poll-tg", action="store_true", help="立即檢查 Telegram 轉發過來的 FUTU_SYNC 並自動同步")
    parser.add_argument("--poll-remote", action="store_true", help="立即從 Grok 雲端 futu_sync.txt 自動拉取並同步持倉與帳本")
    parser.add_argument("--push-github", action="store_true", help="透過 GitHub API 上傳最新 ai_digest.txt、live_signals.txt 與 index.html")
    parser.add_argument("--sync-repo", action="store_true", help="免安裝 Git，單次 Commit 原子化同步全專案最新程式碼與模板至 GitHub")
    parser.add_argument("--commit-msg", type=str, default="", help="--sync-repo 自訂 Commit 訊息")
    parser.add_argument("--dispatch-workflow", action="store_true", help="觸發雲端 GitHub Actions (Update Stock Radar) 立即掃描")
    parser.add_argument("--dispatch-if-changed", action="store_true", help="配合 --sync-repo：僅當偵測到有檔案變更上傳時才觸發雲端掃描（節省額度）")
    parser.add_argument("--test-grok-webhook", type=str, default="", help="發送測試訊息至 Grok Bot Webhook")
    args = parser.parse_args(argv)

    if args.setup:
        return interactive_setup_grok_webhook()
    if args.setup_github:
        return interactive_setup_github_pat()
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
    if args.poll_remote:
        res = poll_remote_futu_sync_url()
        print("[REMOTE_SYNC]", res or "遠端 futu_sync.txt 暫無新變更（或尚未建立）")
    if args.push_github:
        for fn in ("ai_digest.txt", "live_signals.txt", "index.html", "trades_ledger.csv"):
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
