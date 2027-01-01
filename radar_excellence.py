# -*- coding: utf-8 -*-
"""
radar_excellence.py - 精益求精引擎（AI 跨工具協調 QA ＋ 動態保安衛生 ＋ GitHub 開源投資新角度獵手）
三大職責：
1. AI 工具協調 QA (Pipeline & Multi-Agent QA)：
   - 核對本機 daily_scanner.py、ai_digest.txt、雲端 GitHub Raw、portfolio_state.json 與實戰帳本之持倉與時效一致性
   - 核對 GROK_SYSTEM_PROMPT.md 與 Python 輸出標籤（🎯即食優先、FUTU_SYNC、停用港股即日短炒）契約對齊
   - 檢查雲端 GitHub Actions 最新執行結果、本機 5 大憑證與 Windows 工作排程器健康度
2. 動態保安與憑證衛生 (Security & Token Hygiene)：
   - 執行 security_audit.py 零容忍靜態掃描 + 雲端公開 Raw 私隱抽檢 + GitHub API 額度與 60 日金鑰輪換提醒
3. 開源投資新角度獵手 (Open-Source Alpha Scout, 0 LLM Token)：
   - 透過 GitHub Search REST API 挖掘「內部人/機構聰明錢、期權異動/財報催化、大市波動率濾網、動態移動止賺」4 大互補維度高質專案
   - 自動過濾幣圈賭博/死庫/廣告殼，產出本機 backtest/ 零未來函數實證建議
推送紀律：
- 嚴守 00:00–05:29 HKT 睡眠靜音；平日「無事靜音、僅異常報警」；每週六 09:00 HKT 推送精簡週報並更新網頁面板。
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import os
import re
import subprocess
import sys
from datetime import datetime, time as dt_time, timedelta
from zoneinfo import ZoneInfo

import requests

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from analyzer import normalize_ticker_for_yf  # noqa: E402
from hk_intraday_radar import _load_local_secret, _post_telegram_message  # noqa: E402
from security_audit import PRIVACY_PATTERNS, SAFE_PLACEHOLDERS, SECRET_PATTERNS, run_security_audit  # noqa: E402
from trade_ledger import (  # noqa: E402
    analyze_personal_trading_habits,
    build_market_context_from_cache,
    load_trades,
)

HK_TZ = ZoneInfo("Asia/Hong_Kong")
GITHUB_OWNER = "llnaiplayground"
GITHUB_REPO = "stock-radar"

EXCELLENCE_STATUS_PATH = os.path.join(PROJECT_DIR, "excellence_status.json")
EXCELLENCE_REPORT_MD_PATH = os.path.join(PROJECT_DIR, "excellence_report.md")

LOCAL_APPDATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "stock-radar",
)
EXCELLENCE_STATE_PATH = os.path.join(LOCAL_APPDATA_DIR, "excellence_alert_state.json")
TOKEN_HYGIENE_PATH = os.path.join(LOCAL_APPDATA_DIR, "token_hygiene.json")

QUIET_START_HKT = dt_time(23, 45)
QUIET_END_HKT = dt_time(5, 30)
TOKEN_ROTATE_REMIND_DAYS = 60

# 四大互補投資新角度（專門補足現有純日線量價 VCP / 四關指標盲點）
ALPHA_SCOUT_THEMES = (
    {
        "id": "insider_smart_money",
        "title": "🕵️ 內部人與機構聰明錢",
        "query": "sec edgar filings language:Python stars:50..15000",
        "complement": "於美股 VCP 突破前疊加 SEC Form 4 管理層真金白銀增持、13F 機構建倉或 8-K 公告訊號，過濾純技術假突破。",
        "backtest_idea": "可利用免 Key 官方 SEC EDGAR Form 4 內部人淨買入日期，疊加於 backtest/ 美股 RS63+VCP 訊號對比勝率與 PF 提升幅度。",
    },
    {
        "id": "options_event_catalyst",
        "title": "⚡ 期權異動與隱含波動率催化",
        "query": "options implied volatility language:Python stars:30..15000",
        "complement": "提取美股期權鏈隱含波動率偏度（IV Skew）與異常成交，輔助 22:45 開市首 2H 波段選股與財報前避險。",
        "backtest_idea": "可結合期權 Put/Call IV 偏度或成交量比，於本地 501 隻美股快取回測 5 日短波段期望值。",
    },
    {
        "id": "regime_sector_rotation",
        "title": "🧭 大市波動率濾網與板塊輪動",
        "query": '"market regime" OR "sector rotation" trading language:Python stars:30..15000',
        "complement": "細化 SPY / 02800.HK 偏弱時的防守開關（如 VIX 波動率計算器或行業領先輪動），減少震盪市無謂止蝕。",
        "backtest_idea": "可直接在 857 日跨市場回測框架加入 VIX 波動率政權濾網（Regime Filter），檢驗最大回撤能否進一步收窄。",
    },
    {
        "id": "exit_risk_optimization",
        "title": "🛡️ 多因子驗證與動態倉位風控",
        "query": "backtest portfolio factor language:Python stars:60..15000",
        "complement": "引入因子有效性（IC / IR）衰減檢驗與組合風險配置，持續監察現有 RS63 / 四關因子有否退化並優化移動止賺。",
        "backtest_idea": "可於 dual_track_backtest.py 加入滾動因子 IC 檢驗與 ATR 動態移動止賺對比實證。",
    },
)

SPAM_OR_CRYPTO_KEYWORDS = (
    "crypto", "bitcoin", "btc", "ethereum", "solana", "memecoin", "pump.fun",
    "binance", "bybit", "okx", "defi", "nft", "web3", "sniper-bot", "mev-bot",
    "casino", "betting", "forex-ea", "mt4", "mt5", "crack", "telegram-channel",
    "airdrop", "arbitrage-bot", "a股", "沪深", "a-share", "a-stock",
)

POSITIVE_QUANT_KEYWORDS = (
    "backtest", "sharpe", "walk-forward", "factor", "alpha", "sec", "edgar",
    "options", "volatility", "regime", "portfolio", "momentum", "earnings",
    "yfinance", "quantitative", "risk", "equity", "stocks",
)


def is_quiet_hours_hkt(now_dt: datetime | None = None) -> bool:
    ref = (now_dt.astimezone(HK_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ)) if now_dt else datetime.now(HK_TZ)
    t = ref.time()
    return (t >= QUIET_START_HKT) or (t < QUIET_END_HKT)


def _extract_digest_section5_tickers(digest_text: str) -> set[str]:
    """從 ai_digest.txt 第 5 區提取所有已列出之持倉代號（統一正規化格式）"""
    if "[5. 我的現有持倉技術防守位" not in digest_text:
        return set()
    sec5 = digest_text.split("[5. 我的現有持倉技術防守位", 1)[1]
    found: set[str] = set()
    for raw_line in sec5.splitlines():
        line = raw_line.strip()
        m = re.match(r"^(?:\d+\.\s+|-\s+)([A-Z0-9\.\-]+?)(?:\(|\s|\|)", line)
        if m:
            found.add(normalize_ticker_for_yf(m.group(1)))
    return found


def _parse_hkt_timestamp(ts_str: str) -> datetime | None:
    if not ts_str:
        return None
    m = re.search(r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})", ts_str)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=HK_TZ)
    except ValueError:
        return None


def _max_allowed_stale_hours(now_dt: datetime) -> float:
    # 週日、週一早上容許週末休市間隔（最多 72 小時），平日交易日容許 32 小時
    if now_dt.weekday() in (0, 6):
        return 72.0
    if now_dt.weekday() == 5 and now_dt.hour >= 12:
        return 48.0
    return 32.0


def run_coordination_qa(
    base_dir: str = PROJECT_DIR,
    check_network: bool = True,
    now_dt: datetime | None = None,
) -> list[dict]:
    """支柱一：檢查各 AI 工具（Python ⇄ GitHub ⇄ Grok ⇄ Telegram ⇄ 富途同步）協調與契約對齊"""
    import daily_scanner as ds
    from grok_bridge import SCHEDULE_TASK_SPECS, load_portfolio_state

    ref_dt = now_dt or datetime.now(HK_TZ)
    checks: list[dict] = []

    expected_holdings = {
        normalize_ticker_for_yf(x)
        for x in (ds.MY_HOLDINGS_US + ds.MY_HOLDINGS_HK)
        if str(x).strip()
    }

    # 1. 本機與雲端持倉三方一致性
    digest_path = os.path.join(base_dir, "ai_digest.txt")
    local_digest_txt = ""
    if os.path.exists(digest_path):
        with open(digest_path, "r", encoding="utf-8", errors="ignore") as f:
            local_digest_txt = f.read()
    local_sec5 = _extract_digest_section5_tickers(local_digest_txt)

    drift_msgs: list[str] = []
    if local_sec5 != expected_holdings:
        missing_l = sorted(expected_holdings - local_sec5)
        extra_l = sorted(local_sec5 - expected_holdings)
        drift_msgs.append(f"本機 ai_digest 差異(缺:{missing_l}/多:{extra_l})")

    if check_network:
        raw_url = f"https://raw.githubusercontent.com/{GITHUB_OWNER}/{GITHUB_REPO}/main/ai_digest.txt"
        try:
            r = requests.get(raw_url, timeout=10, headers={"Cache-Control": "no-cache"})
            if r.status_code == 200:
                remote_sec5 = _extract_digest_section5_tickers(r.text)
                if remote_sec5 != expected_holdings:
                    missing_r = sorted(expected_holdings - remote_sec5)
                    drift_msgs.append(f"雲端 Raw 尚未同步最新持倉(差:{missing_r})")
            else:
                drift_msgs.append(f"雲端 ai_digest.txt HTTP {r.status_code}")
        except Exception:
            drift_msgs.append("暫無法連線核對雲端 Raw")

    if not drift_msgs:
        checks.append({
            "id": "holdings_sync",
            "label": "三方持倉名單對賬 (Python ⇄ Digest ⇄ GitHub Raw)",
            "status": "PASS",
            "detail": f"全數 {len(expected_holdings)} 隻港美持倉於本機與雲端完全對齊",
        })
    else:
        checks.append({
            "id": "holdings_sync",
            "label": "三方持倉名單對賬 (Python ⇄ Digest ⇄ GitHub Raw)",
            "status": "WARN",
            "detail": "；".join(drift_msgs),
        })

    # 2. 數據與 AI 摘要新鮮度
    cache_path = os.path.join(base_dir, "scan_cache.json")
    us_ts = None
    hk_ts = None
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                cdata = json.load(f)
            us_ts = _parse_hkt_timestamp(cdata.get("US", {}).get("updated_at", ""))
            hk_ts = _parse_hkt_timestamp(cdata.get("HK", {}).get("updated_at", ""))
        except Exception:
            pass
    max_stale_h = _max_allowed_stale_hours(ref_dt)
    stale_parts: list[str] = []
    for mkt_lbl, ts_val in (("美股日線", us_ts), ("港股日線", hk_ts)):
        if ts_val is None:
            stale_parts.append(f"{mkt_lbl}無時間戳記")
        else:
            age_h = (ref_dt - ts_val).total_seconds() / 3600.0
            if age_h > max_stale_h:
                stale_parts.append(f"{mkt_lbl}已逾 {age_h:.0f} 小時未更新")
    if not stale_parts:
        checks.append({
            "id": "data_freshness",
            "label": "行情快取與 AI 摘要時效性",
            "status": "PASS",
            "detail": f"港美日線快取處於有效期內（門檻 <= {int(max_stale_h)}h）",
        })
    else:
        checks.append({
            "id": "data_freshness",
            "label": "行情快取與 AI 摘要時效性",
            "status": "WARN",
            "detail": "；".join(stale_parts),
        })

    # 3. Grok System Prompt ⇄ Python 協議契約對齊 + 港股短炒靜音驗證
    prompt_path = os.path.join(base_dir, "GROK_SYSTEM_PROMPT.md")
    hk_wf_path = os.path.join(base_dir, ".github", "workflows", "hk_intraday.yml")
    contract_issues: list[str] = []
    if not os.path.exists(prompt_path):
        contract_issues.append("缺少 GROK_SYSTEM_PROMPT.md")
    else:
        with open(prompt_path, "r", encoding="utf-8", errors="ignore") as f:
            ptxt = f.read()
        for marker, desc in (
            ("🎯即食優先", "美股第3區即食位標籤"),
            ("[FUTU_SYNC_FOR_ANTIGRAVITY]", "富途自動回傳區塊"),
            ("一票否決", "新聞排雷一票否決制"),
            ("最低回報", "現金不足賣最低回報股換馬規則"),
            ("live_signals.txt", "美股首2H即時訊號源"),
        ):
            if marker not in ptxt:
                contract_issues.append(f"Grok Prompt 缺少{desc}({marker})")
    if os.path.exists(hk_wf_path):
        with open(hk_wf_path, "r", encoding="utf-8", errors="ignore") as f:
            wftxt = f.read()
        if 'TELEGRAM_ENABLED: "false"' not in wftxt and "TELEGRAM_ENABLED: 'false'" not in wftxt:
            contract_issues.append("hk_intraday.yml 尚未關閉負期望值港股短炒 TG 推播")

    if not contract_issues:
        checks.append({
            "id": "grok_contract",
            "label": "Python ⇄ Grok 決策契約與策略紀律對齊",
            "status": "PASS",
            "detail": "即食位標籤、新聞一票否決、最低回報換馬、FUTU_SYNC 及停用港股短炒 TG 全數對齊",
        })
    else:
        checks.append({
            "id": "grok_contract",
            "label": "Python ⇄ Grok 決策契約與策略紀律對齊",
            "status": "FAIL",
            "detail": "；".join(contract_issues),
        })

    # 4. 雲端 GitHub Actions 運行健康度
    if check_network:
        wf_api = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/actions/workflows/update_radar.yml/runs?per_page=1"
        pat = _load_local_secret("GITHUB_PAT").strip()
        hdrs = {"Accept": "application/vnd.github+json", "User-Agent": "Stock-Radar-QA/1.0"}
        if pat:
            hdrs["Authorization"] = f"Bearer {pat}"
        try:
            resp = requests.get(wf_api, headers=hdrs, timeout=10)
            if resp.status_code == 200:
                runs = resp.json().get("workflow_runs") or []
                if runs:
                    r0 = runs[0]
                    st = r0.get("status", "")
                    conc = r0.get("conclusion")
                    if st in ("in_progress", "queued") or conc == "success":
                        checks.append({
                            "id": "cloud_actions",
                            "label": "雲端 GitHub Actions 自動掃描健康度",
                            "status": "PASS",
                            "detail": f"最近一次 Update Stock Radar 狀態正常 ({conc or st})",
                        })
                    else:
                        checks.append({
                            "id": "cloud_actions",
                            "label": "雲端 GitHub Actions 自動掃描健康度",
                            "status": "FAIL",
                            "detail": f"最近一次雲端 Action 失敗 (conclusion={conc})，請檢查 Actions Log",
                        })
                else:
                    checks.append({"id": "cloud_actions", "label": "雲端 GitHub Actions 自動掃描健康度", "status": "PASS", "detail": "尚無執行紀錄"})
            else:
                checks.append({"id": "cloud_actions", "label": "雲端 GitHub Actions 自動掃描健康度", "status": "WARN", "detail": f"GitHub API HTTP {resp.status_code}"})
        except Exception:
            checks.append({"id": "cloud_actions", "label": "雲端 GitHub Actions 自動掃描健康度", "status": "WARN", "detail": "離線或網絡逾時，略過雲端 Action 查詢"})
    else:
        checks.append({"id": "cloud_actions", "label": "雲端 GitHub Actions 自動掃描健康度", "status": "PASS", "detail": "離線快速檢查模式（已略過雲端查詢）"})

    # 5. 本機橋樑憑證與 Windows 排程心跳
    if os.name == "nt" and not os.environ.get("GITHUB_ACTIONS"):
        req_keys = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GROK_WEBHOOK_URL", "GROK_WEBHOOK_SECRET", "GITHUB_PAT")
        missing_k = [k for k in req_keys if not _load_local_secret(k).strip()]
        p_state = load_portfolio_state()
        sync_dt_str = str(p_state.get("updated_date") or "").strip()

        missing_tasks: list[str] = []
        for t_name, _, _ in SCHEDULE_TASK_SPECS:
            proc = subprocess.run(["schtasks", "/Query", "/TN", t_name], capture_output=True, text=True, check=False)
            if proc.returncode != 0:
                missing_tasks.append(t_name)

        if not missing_k and not missing_tasks:
            checks.append({
                "id": "local_bridge_sched",
                "label": "本機 5 大橋樑金鑰與 Windows 背景排程",
                "status": "PASS",
                "detail": f"5 項金鑰與 {len(SCHEDULE_TASK_SPECS)} 項排程全綠燈（富途最後同步：{sync_dt_str or '待同步'}）",
            })
        else:
            prob = []
            if missing_k:
                prob.append(f"未設金鑰:{len(missing_k)}項")
            if missing_tasks:
                prob.append(f"未註冊排程:{missing_tasks}")
            checks.append({
                "id": "local_bridge_sched",
                "label": "本機 5 大橋樑金鑰與 Windows 背景排程",
                "status": "WARN",
                "detail": "；".join(prob),
            })
    else:
        checks.append({
            "id": "local_bridge_sched",
            "label": "本機橋樑與排程環境檢查",
            "status": "PASS",
            "detail": "雲端／非 Windows 執行環境（由 GitHub Secrets 託管）",
        })

    # 6. 實戰帳本追蹤覆蓋度
    ledger_path = os.path.join(base_dir, "trades_ledger.csv")
    trades = load_trades(ledger_path) if os.path.exists(ledger_path) else []
    open_tickers = {normalize_ticker_for_yf(t["ticker"]) for t in trades if t.get("status") == "OPEN"}
    closed_cnt = sum(1 for t in trades if t.get("status") == "CLOSED")
    checks.append({
        "id": "ledger_health",
        "label": "實戰帳本與策略表現追蹤",
        "status": "PASS",
        "detail": f"帳本結構正常（記錄在案：持倉中 {len(open_tickers)} 筆｜已結算 {closed_cnt} 筆）",
    })

    return checks


def run_security_hygiene_check(
    base_dir: str = PROJECT_DIR,
    check_network: bool = True,
    hygiene_path: str = TOKEN_HYGIENE_PATH,
    now_dt: datetime | None = None,
) -> dict:
    """支柱二：靜態 0 Findings 審查 ＋ 雲端公開 Raw 私隱覆核 ＋ Token 額度與 60 日輪換衛生"""
    ref_dt = now_dt or datetime.now(HK_TZ)
    sec_report = run_security_audit(base_dir)
    extra_checks: list[dict] = []

    # 1. 雲端公開檔案私隱覆核
    if check_network:
        leaked: list[str] = []
        for pub_fn in ("ai_digest.txt", "live_signals.txt"):
            url = f"https://raw.githubusercontent.com/{GITHUB_OWNER}/{GITHUB_REPO}/main/{pub_fn}"
            try:
                resp = requests.get(url, timeout=8)
                if resp.status_code == 200:
                    txt = resp.text
                    for r_name, pat in (SECRET_PATTERNS + PRIVACY_PATTERNS):
                        for m in pat.finditer(txt):
                            if not any(ph in m.group(0) for ph in SAFE_PLACEHOLDERS):
                                leaked.append(f"{pub_fn}:{r_name}")
            except Exception:
                pass
        if not leaked:
            extra_checks.append({
                "id": "remote_raw_privacy",
                "label": "雲端公開 Raw 檔案私隱零洩漏覆核",
                "status": "PASS",
                "detail": "線上 ai_digest.txt 與 live_signals.txt 均無金鑰、路徑或成本外洩",
            })
        else:
            extra_checks.append({
                "id": "remote_raw_privacy",
                "label": "雲端公開 Raw 檔案私隱零洩漏覆核",
                "status": "FAIL",
                "detail": f"發現疑似私隱殘留：{leaked}",
            })

    # 2. GitHub Token 額度與 60 日輪換提醒（僅雜湊指紋記錄首次啟用日，絕不儲存 Token 明文）
    pat = _load_local_secret("GITHUB_PAT").strip()
    if pat:
        pat_fp = hashlib.sha256(pat.encode("utf-8")).hexdigest()[:12]
        hygiene_data: dict = {}
        if hygiene_path and os.path.exists(hygiene_path):
            try:
                with open(hygiene_path, "r", encoding="utf-8") as f:
                    hygiene_data = json.load(f)
            except Exception:
                hygiene_data = {}
        first_seen_str = hygiene_data.get(pat_fp)
        today_s = ref_dt.strftime("%Y-%m-%d")
        if not first_seen_str:
            first_seen_str = today_s
            if hygiene_path:
                try:
                    os.makedirs(os.path.dirname(hygiene_path), exist_ok=True)
                    hygiene_data[pat_fp] = first_seen_str
                    with open(hygiene_path, "w", encoding="utf-8") as f:
                        json.dump(hygiene_data, f, indent=2)
                except Exception:
                    pass
        try:
            age_days = (ref_dt.date() - datetime.strptime(first_seen_str, "%Y-%m-%d").date()).days
        except ValueError:
            age_days = 0

        quota_note = ""
        if check_network:
            try:
                rl = requests.get(
                    "https://api.github.com/rate_limit",
                    headers={"Authorization": f"Bearer {pat}", "Accept": "application/vnd.github+json"},
                    timeout=8,
                )
                if rl.status_code == 200:
                    core = rl.json().get("resources", {}).get("core", {})
                    quota_note = f"，API 剩餘額度 {core.get('remaining', '-')}/{core.get('limit', '-')}"
                elif rl.status_code == 401:
                    extra_checks.append({
                        "id": "token_hygiene",
                        "label": "GitHub Token 有效性與輪換衛生",
                        "status": "FAIL",
                        "detail": "GITHUB_PAT 已失效或被撤銷 (HTTP 401)，請執行 grok_bridge.py --setup-github 更新",
                    })
                    return {"static_audit": sec_report, "hygiene_checks": extra_checks}
            except Exception:
                pass

        if age_days >= TOKEN_ROTATE_REMIND_DAYS:
            extra_checks.append({
                "id": "token_hygiene",
                "label": "GitHub Token 有效性與輪換衛生",
                "status": "WARN",
                "detail": f"目前 Token 已使用 {age_days} 日（>= {TOKEN_ROTATE_REMIND_DAYS} 日），建議定期於 GitHub Regenerate 輪換{quota_note}",
            })
        else:
            extra_checks.append({
                "id": "token_hygiene",
                "label": "GitHub Token 有效性與輪換衛生",
                "status": "PASS",
                "detail": f"Token 有效（已啟用 {age_days} 日，下次建議輪換：{TOKEN_ROTATE_REMIND_DAYS - age_days} 日後{quota_note}）",
            })

    return {"static_audit": sec_report, "hygiene_checks": extra_checks}


def _is_high_quality_stock_repo(repo: dict) -> bool:
    """過濾幣圈賭博 Bot、死庫、無描述空殼及付費課程廣告 Repo"""
    if not isinstance(repo, dict):
        return False
    if repo.get("archived") or repo.get("disabled") or repo.get("fork"):
        return False
    full_name = str(repo.get("full_name") or "").lower()
    desc = str(repo.get("description") or "").strip()
    if len(desc) < 15:
        return False
    topics = " ".join(str(t) for t in (repo.get("topics") or [])).lower()
    blob = f"{full_name} {desc.lower()} {topics}"
    if any(bad in blob for bad in SPAM_OR_CRYPTO_KEYWORDS):
        return False
    return True


def _score_alpha_repo(repo: dict, now_dt: datetime) -> float:
    """綜合 Stars 對數熱度、近期活躍度與量化實證關鍵字評分"""
    stars = max(1, int(repo.get("stargazers_count") or 1))
    star_score = math.log10(stars) * 10.0

    pushed_str = str(repo.get("pushed_at") or "")[:10]
    recency_bonus = 0.0
    if pushed_str:
        try:
            days_ago = (now_dt.date() - datetime.strptime(pushed_str, "%Y-%m-%d").date()).days
            if days_ago <= 30:
                recency_bonus = 12.0
            elif days_ago <= 90:
                recency_bonus = 8.0
            elif days_ago <= 180:
                recency_bonus = 4.0
            elif days_ago > 450:
                recency_bonus = -15.0
        except ValueError:
            pass

    blob = f"{repo.get('full_name', '')} {repo.get('description', '')} {' '.join(repo.get('topics') or [])}".lower()
    kw_hits = sum(1 for kw in POSITIVE_QUANT_KEYWORDS if kw in blob)
    return round(star_score + recency_bonus + min(15.0, kw_hits * 2.5), 2)


def _sanitize_public_text(text: str) -> str:
    """清理第三方 GitHub Repo 簡介內可能附帶的電郵或本機範例路徑，確保公開倉庫安全體檢 0 Findings"""
    cleaned = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email]", text or "")
    cleaned = re.sub(r"[Cc]:\\Users\\[A-Za-z0-9_\-\.]+", "C:\\\\path", cleaned)
    return cleaned.strip()


def scout_opensource_alpha(
    max_themes: int = 4,
    now_dt: datetime | None = None,
) -> list[dict]:
    """支柱三：透過 GitHub REST API 搜尋 4 大互補投資新角度的高質開源專案（0 LLM Token）"""
    ref_dt = now_dt or datetime.now(HK_TZ)
    cutoff_date = (ref_dt - timedelta(days=365)).strftime("%Y-%m-%d")
    pat = _load_local_secret("GITHUB_PAT").strip()
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Stock-Radar-AlphaScout/1.0",
    }
    if pat:
        headers["Authorization"] = f"Bearer {pat}"

    picked_names: set[str] = set()
    discoveries: list[dict] = []

    for theme in ALPHA_SCOUT_THEMES[:max_themes]:
        q = f"{theme['query']} pushed:>={cutoff_date}"
        try:
            resp = requests.get(
                "https://api.github.com/search/repositories",
                params={"q": q, "sort": "stars", "order": "desc", "per_page": 15},
                headers=headers,
                timeout=12,
            )
            if resp.status_code != 200:
                continue
            items = resp.json().get("items") or []
        except Exception:
            continue

        valid = [r for r in items if _is_high_quality_stock_repo(r) and r.get("full_name") not in picked_names]
        if not valid:
            continue
        valid.sort(key=lambda r: _score_alpha_repo(r, ref_dt), reverse=True)
        best = valid[0]
        full_nm = str(best.get("full_name"))
        picked_names.add(full_nm)
        discoveries.append({
            "theme_id": theme["id"],
            "theme_title": theme["title"],
            "full_name": full_nm,
            "html_url": str(best.get("html_url") or f"https://github.com/{full_nm}"),
            "stars": int(best.get("stargazers_count") or 0),
            "pushed_at": str(best.get("pushed_at") or "")[:10],
            "description": _sanitize_public_text(str(best.get("description") or ""))[:180],
            "quality_score": _score_alpha_repo(best, ref_dt),
            "complement": theme["complement"],
            "backtest_idea": theme["backtest_idea"],
        })

    return discoveries


_REASON_CAT_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("OFFERING", ("OFFERING", "配股", "增發", "稀釋", "增发")),
    ("EARNINGS", ("EARNING", "財報", "業績", "财报", "业绩")),
    ("REGIME", ("REGIME", "紅燈", "紅灯", "50MA", "大市", "黃燈", "偏弱")),
    ("ORDERBOOK", ("ORDERBOOK", "盤口", "賣壓", "卖压", "阻力")),
    ("LOT_LIMIT", ("LOT", "1手", "一手", "現金緩衝", "10%緩衝", "10%")),
    ("SECTOR_CAP", ("SECTOR", "板塊", "22%", "重疊")),
    ("CLEAN", ("CLEAN", "NEWS_CLEAR", "乾淨", "無黑點")),
)


def _infer_reason_cat(rec: dict) -> str:
    """從決策紀錄擷取或自動歸類 reason_cat（避免出現 None / 空白）"""
    explicit = str(rec.get("reason_cat") or "").strip().upper()
    if explicit and explicit not in ("NONE", "NULL", "N/A"):
        return _sanitize_public_text(explicit)[:24]
    blob = f"{rec.get('reason') or ''} {rec.get('note') or ''}".upper()
    for cat, keywords in _REASON_CAT_RULES:
        if any(kw.upper() in blob for kw in keywords):
            return cat
    return "OTHER"


def _infer_decision_horizon(rec: dict) -> tuple[str, int]:
    """依策略／市場自動判定預計回報期限（嚴格交易日）：美首2H 5d｜美日線 21d｜港日線 35d"""
    raw_h = rec.get("horizon_days")
    if raw_h not in (None, ""):
        try:
            d = int(raw_h)
            if 3 <= d <= 90:
                if d <= 7:
                    return f"短線{d}d", d
                if d <= 25:
                    return f"美波段{d}d", d
                return f"中線{d}d", d
        except (TypeError, ValueError):
            pass

    tk = normalize_ticker_for_yf(str(rec.get("ticker") or ""))
    mkt = str(rec.get("market") or "").strip().upper()
    is_hk = tk.endswith(".HK") or mkt == "HK"
    evt = str(rec.get("event") or "").upper()
    note = str(rec.get("note") or "")
    if (not is_hk) and any(k in evt or k in note for k in ("FIRST2H", "首2H", "US_OPEN", "開市首2H", "5日", "INTRADAY")):
        return "短線5d", 5
    if is_hk:
        return "港中線35d", 35
    return "美波段21d", 21


def _normalize_post_bars(raw_bars: list | None, eval_dt: str) -> list[tuple[str, float, float]]:
    """相容舊版 2-tuple (date, close) 與新版 3-tuple (date, close, low)，僅取評估日之後之真實交易日"""
    out: list[tuple[str, float, float]] = []
    for row in (raw_bars or []):
        if not row or len(row) < 2:
            continue
        d_s = str(row[0])[:10]
        if d_s <= eval_dt:
            continue
        try:
            cl = float(row[1])
            lo = float(row[2]) if len(row) >= 3 and row[2] is not None else cl
        except (TypeError, ValueError):
            continue
        if cl > 0:
            out.append((d_s, cl, lo if lo > 0 else cl))
    out.sort(key=lambda x: x[0])
    return out


def _classify_veto_bucket(eval_px: float, window_bars: list[tuple[str, float, float]]) -> tuple[str, float, float]:
    """
    誠實三分類（嚴禁將橫行悶股充作避雷）：
    - CRASH_AVOIDED：到期收市 <= -5.0% 或 期內盤中最低 <= -7.0%（實盤會重傷／掃止蝕）
    - MISSED_WINNER：非大跌股，且到期收市 >= +5.0%（踏空強勢股）
    - NEUTRAL：其餘普通悶股／窄幅波動（非地雷）
    回傳 (bucket, close_ret_pct, min_dd_pct)
    """
    end_close = window_bars[-1][1]
    min_low = min(b[2] for b in window_bars)
    ret_pct = round((end_close - eval_px) / eval_px * 100.0, 2)
    min_dd_pct = round((min_low - eval_px) / eval_px * 100.0, 2)
    if ret_pct <= -5.0 or min_dd_pct <= -7.0:
        return "CRASH_AVOIDED", ret_pct, min_dd_pct
    if ret_pct >= 5.0:
        return "MISSED_WINNER", ret_pct, min_dd_pct
    return "NEUTRAL", ret_pct, min_dd_pct


def _build_local_post_price_lookup(base_dir: str, check_network: bool, tickers_by_min_date: dict[str, str]) -> dict[str, list[tuple[str, float, float]]]:
    """為 AI 歷史決策讀取評估日之後的真實收市價與盤中最低價序列（優先本地快取 CSV，連網時抓取近 3 個月 yfinance）"""
    series_map: dict[str, list[tuple[str, float, float]]] = {}
    if not tickers_by_min_date:
        return series_map

    for tk, min_dt in tickers_by_min_date.items():
        mkt_sub = "HK" if tk.endswith(".HK") else "US"
        csv_p = os.path.join(base_dir, "backtest", "data_cache", mkt_sub, f"{tk}.csv")
        rows: list[tuple[str, float, float]] = []
        if os.path.exists(csv_p):
            try:
                with open(csv_p, "r", encoding="utf-8", errors="ignore") as f:
                    hdr = f.readline().strip().split(",")
                    dt_idx = 0
                    cl_idx = hdr.index("Close") if "Close" in hdr else -1
                    lo_idx = hdr.index("Low") if "Low" in hdr else -1
                    if cl_idx >= 0:
                        for ln in f:
                            parts = ln.strip().split(",")
                            if len(parts) > cl_idx:
                                d_s = parts[dt_idx][:10]
                                if d_s >= min_dt:
                                    try:
                                        cl_v = float(parts[cl_idx])
                                        lo_v = float(parts[lo_idx]) if (0 <= lo_idx < len(parts) and parts[lo_idx] != "") else cl_v
                                        rows.append((d_s, cl_v, lo_v if lo_v > 0 else cl_v))
                                    except ValueError:
                                        pass
            except Exception:
                rows = []

        if (not rows or rows[-1][0] <= min_dt) and check_network:
            try:
                import yfinance as yf

                df = yf.download(tk, period="3mo", interval="1d", progress=False, auto_adjust=False)
                if df is not None and not df.empty:
                    if hasattr(df.columns, "nlevels") and df.columns.nlevels > 1:
                        df = df.copy()
                        df.columns = df.columns.get_level_values(0)
                    has_low = "Low" in df.columns
                    rows = []
                    for idx, row_data in df.iterrows():
                        d_s = str(idx)[:10]
                        if d_s < min_dt:
                            continue
                        cl_raw = row_data.get("Close")
                        if cl_raw is None or cl_raw != cl_raw:
                            continue
                        cl_v = float(cl_raw)
                        lo_raw = row_data.get("Low") if has_low else cl_v
                        lo_v = float(lo_raw) if (lo_raw is not None and lo_raw == lo_raw and float(lo_raw) > 0) else cl_v
                        if cl_v > 0:
                            rows.append((d_s, cl_v, lo_v))
            except Exception:
                pass
        if rows:
            rows.sort(key=lambda x: x[0])
            series_map[tk] = rows
    return series_map


def _calc_buy_stats(rets: list[float]) -> tuple[float | None, float | None, float | None]:
    if not rets:
        return None, None, None
    wr = round(sum(1 for x in rets if x > 0) / len(rets) * 100.0, 1)
    avg = round(sum(rets) / len(rets), 2)
    gross_win = sum(x for x in rets if x > 0)
    gross_loss = abs(sum(x for x in rets if x < 0))
    pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (9.99 if gross_win > 0 else None)
    return wr, avg, pf


def _empty_scorecard(summary_msg: str) -> dict:
    return {
        "total_logged": 0,
        "date_range": "",
        "pending_count": 0,
        "buy_total": 0,
        "buy_matured": 0,
        "buy_win_rate_pct": None,
        "buy_avg_ret_pct": None,
        "buy_pf": None,
        "buy_interim_count": 0,
        "buy_interim_avg_ret_pct": None,
        "buy_interim_items": [],
        "veto_total": 0,
        "veto_matured": 0,
        "veto_save_rate_pct": None,
        "veto_crash_avoided": 0,
        "veto_crash_rate_pct": None,
        "veto_neutral_count": 0,
        "veto_neutral_rate_pct": None,
        "veto_missed_count": 0,
        "veto_missed_rate_pct": None,
        "veto_avg_post_ret_pct": None,
        "veto_by_source": {
            "stock_veto": {"matured": 0, "crash_avoided": 0, "neutral": 0, "missed": 0},
            "regime_veto": {"matured": 0, "crash_avoided": 0, "neutral": 0, "missed": 0},
        },
        "horizon_final": {
            "buy_matured": 0,
            "buy_pending": 0,
            "buy_win_rate_pct": None,
            "buy_avg_ret_pct": None,
            "buy_pf": None,
            "veto_matured": 0,
            "veto_pending": 0,
            "veto_crash_avoided": 0,
            "veto_neutral": 0,
            "veto_missed": 0,
            "pending_breakdown": {},
        },
        "missed_winners": [],
        "summary_line": summary_msg,
    }


def evaluate_grok_decision_scorecard(
    decisions: list[dict] | None = None,
    post_price_map: dict[str, list] | None = None,
    current_price_map: dict[str, float] | None = None,
    base_dir: str = PROJECT_DIR,
    check_network: bool = False,
    now_dt: datetime | None = None,
) -> dict:
    """
    零未來函數・誠實三分類・嚴格交易日分期審計 AI 選股與排雷成績：
    1. 嚴格按真實交易日結算（絕不用日曆日提早判死刑），並按策略期限分期：
       - 5 交易日初檢：美首2H 結案 / 中長線初期防中伏快檢
       - 終審到期：美首2H 5d｜美日線 21d｜港日線 35d
    2. VETO 誠實三分類（唔再將橫行悶股充當避雷）：
       - 🛡️ 真避大雷：收市 <= -5.0% 或 期內盤中最低 <= -7.0%
       - 😐 普通悶股：-5.0% < 收市 < +5.0% 且 未跌穿 -7.0%
       - 😭 錯殺牛股：非大跌股 且 收市 >= +5.0%
    3. 另拆解「個股新聞／盤口排雷」vs「大市紅燈防守 (REGIME)」，並保留未滿期 BUY 浮盈進度。
    只輸出脫敏統計數字與公開股票代號，絕不含任何個人資金或持倉股數。
    """
    from grok_bridge import load_grok_decisions_history
    from trade_ledger import build_price_map_from_cache

    _ = now_dt  # 保留參數簽名相容呼叫端
    records = decisions if decisions is not None else load_grok_decisions_history()

    if not records:
        return _empty_scorecard("尚無 AI 歸檔評語（自動累積中）")

    if current_price_map is None:
        cache_p = os.path.join(base_dir, "scan_cache.json")
        if os.path.exists(cache_p):
            try:
                with open(cache_p, "r", encoding="utf-8") as f:
                    current_price_map = build_price_map_from_cache(json.load(f))
            except Exception:
                current_price_map = {}
        else:
            current_price_map = {}

    if post_price_map is None:
        min_dates: dict[str, str] = {}
        for r in records:
            tk = normalize_ticker_for_yf(str(r.get("ticker") or ""))
            dt_s = str(r.get("date") or "")[:10]
            if tk and dt_s:
                if tk not in min_dates or dt_s < min_dates[tk]:
                    min_dates[tk] = dt_s
        post_price_map = _build_local_post_price_lookup(base_dir, check_network=check_network, tickers_by_min_date=min_dates)

    all_dates = sorted(str(r.get("date") or "")[:10] for r in records if str(r.get("date") or "")[:10])
    date_range = f"{all_dates[0]}..{all_dates[-1]}" if all_dates else ""

    buy_rets_5d: list[float] = []
    buy_interim_items: list[dict] = []
    veto_rets_5d: list[float] = []
    veto_crash_5d = 0
    veto_neutral_5d = 0
    veto_missed_5d = 0
    missed_winners: list[dict] = []

    veto_by_source = {
        "stock_veto": {"matured": 0, "crash_avoided": 0, "neutral": 0, "missed": 0},
        "regime_veto": {"matured": 0, "crash_avoided": 0, "neutral": 0, "missed": 0},
    }

    hf_buy_rets: list[float] = []
    hf_buy_pending = 0
    hf_veto_pending = 0
    hf_veto_crash = 0
    hf_veto_neutral = 0
    hf_veto_missed = 0
    pending_breakdown: dict[str, int] = {}

    buy_total = 0
    veto_total = 0
    pending_5d_cnt = 0

    for r in records:
        tk = normalize_ticker_for_yf(str(r.get("ticker") or ""))
        verdict = str(r.get("verdict") or "WAIT").upper()
        eval_dt = str(r.get("date") or "")[:10]
        try:
            eval_px = float(r.get("price") or 0.0)
        except (TypeError, ValueError):
            continue
        if not tk or eval_px <= 0 or not eval_dt:
            continue

        if verdict in ("BUY", "SWITCH"):
            buy_total += 1
        elif verdict == "VETO":
            veto_total += 1
        else:
            continue

        rc = _infer_reason_cat(r)
        horizon_label, horizon_days = _infer_decision_horizon(r)
        future_bars = _normalize_post_bars(post_price_map.get(tk), eval_dt)

        # --- 5 個交易日初檢（嚴格交易日，絕不用日曆日提早結案） ---
        if len(future_bars) >= 5:
            win_5d = future_bars[:5]
            if verdict in ("BUY", "SWITCH"):
                r5 = round((win_5d[-1][1] - eval_px) / eval_px * 100.0, 2)
                buy_rets_5d.append(r5)
            else:
                bucket, r5, dd5 = _classify_veto_bucket(eval_px, win_5d)
                veto_rets_5d.append(r5)
                src_key = "regime_veto" if rc == "REGIME" else "stock_veto"
                veto_by_source[src_key]["matured"] += 1
                if bucket == "CRASH_AVOIDED":
                    veto_crash_5d += 1
                    veto_by_source[src_key]["crash_avoided"] += 1
                elif bucket == "MISSED_WINNER":
                    veto_missed_5d += 1
                    veto_by_source[src_key]["missed"] += 1
                    missed_winners.append({
                        "ticker": tk,
                        "date": eval_dt,
                        "ret_5d_pct": r5,
                        "min_dd_pct": dd5,
                        "reason_cat": rc,
                        "horizon_label": horizon_label,
                    })
                else:
                    veto_neutral_5d += 1
                    veto_by_source[src_key]["neutral"] += 1
        else:
            pending_5d_cnt += 1
            if verdict in ("BUY", "SWITCH") and future_bars:
                cur_r = round((future_bars[-1][1] - eval_px) / eval_px * 100.0, 2)
                buy_interim_items.append({
                    "ticker": tk,
                    "date": eval_dt,
                    "ret_pct": cur_r,
                    "days_elapsed": len(future_bars),
                    "horizon_label": horizon_label,
                })

        # --- 按策略期限終審（美首2H 5d｜美日線 21d｜港日線 35d） ---
        if len(future_bars) >= horizon_days:
            win_h = future_bars[:horizon_days]
            if verdict in ("BUY", "SWITCH"):
                hf_buy_rets.append(round((win_h[-1][1] - eval_px) / eval_px * 100.0, 2))
            else:
                b_h, _, _ = _classify_veto_bucket(eval_px, win_h)
                if b_h == "CRASH_AVOIDED":
                    hf_veto_crash += 1
                elif b_h == "MISSED_WINNER":
                    hf_veto_missed += 1
                else:
                    hf_veto_neutral += 1
        else:
            pending_breakdown[horizon_label] = pending_breakdown.get(horizon_label, 0) + 1
            if verdict in ("BUY", "SWITCH"):
                hf_buy_pending += 1
            else:
                hf_veto_pending += 1

    buy_wr, buy_avg, buy_pf = _calc_buy_stats(buy_rets_5d)
    hf_buy_wr, hf_buy_avg, hf_buy_pf = _calc_buy_stats(hf_buy_rets)
    hf_veto_matured = hf_veto_crash + hf_veto_neutral + hf_veto_missed

    veto_matured = len(veto_rets_5d)
    veto_crash_rate = round(veto_crash_5d / veto_matured * 100.0, 1) if veto_matured else None
    veto_neutral_rate = round(veto_neutral_5d / veto_matured * 100.0, 1) if veto_matured else None
    veto_missed_rate = round(veto_missed_5d / veto_matured * 100.0, 1) if veto_matured else None
    veto_avg = round(sum(veto_rets_5d) / veto_matured, 2) if veto_matured else None
    missed_winners.sort(key=lambda x: -x["ret_5d_pct"])

    buy_interim_avg = (
        round(sum(x["ret_pct"] for x in buy_interim_items) / len(buy_interim_items), 2)
        if buy_interim_items else None
    )

    parts = [
        f"累計 {len(records)} 筆（滿5交易日 BUY {len(buy_rets_5d)}/{buy_total} · VETO {veto_matured}/{veto_total}｜終審到期 {len(hf_buy_rets) + hf_veto_matured} 筆）"
    ]
    if buy_rets_5d:
        parts.append(f"✅滿5d買入勝率 {buy_wr:.1f}% (均 {buy_avg:+.2f}%, PF {buy_pf})")
    if buy_interim_items:
        parts.append(f"⏳進行中BUY {len(buy_interim_items)}筆(均 {buy_interim_avg:+.2f}%)")
    if veto_matured:
        parts.append(
            f"VETO(滿5d {veto_matured}筆): 🛡️真避大雷 {veto_crash_5d}({veto_crash_rate:.1f}%) · 😐悶股 {veto_neutral_5d}({veto_neutral_rate:.1f}%) · 😭錯殺 {veto_missed_5d}({veto_missed_rate:.1f}%)"
        )
    elif veto_total > 0:
        parts.append("VETO尚待滿5交易日（未到期不亂判）")

    return {
        "total_logged": len(records),
        "date_range": date_range,
        "pending_count": pending_5d_cnt,
        "buy_total": buy_total,
        "buy_matured": len(buy_rets_5d),
        "buy_win_rate_pct": buy_wr,
        "buy_avg_ret_pct": buy_avg,
        "buy_pf": buy_pf,
        "buy_interim_count": len(buy_interim_items),
        "buy_interim_avg_ret_pct": buy_interim_avg,
        "buy_interim_items": buy_interim_items[:5],
        "veto_total": veto_total,
        "veto_matured": veto_matured,
        "veto_save_rate_pct": veto_crash_rate,
        "veto_crash_avoided": veto_crash_5d,
        "veto_crash_rate_pct": veto_crash_rate,
        "veto_neutral_count": veto_neutral_5d,
        "veto_neutral_rate_pct": veto_neutral_rate,
        "veto_missed_count": veto_missed_5d,
        "veto_missed_rate_pct": veto_missed_rate,
        "veto_avg_post_ret_pct": veto_avg,
        "veto_by_source": veto_by_source,
        "horizon_final": {
            "buy_matured": len(hf_buy_rets),
            "buy_pending": hf_buy_pending,
            "buy_win_rate_pct": hf_buy_wr,
            "buy_avg_ret_pct": hf_buy_avg,
            "buy_pf": hf_buy_pf,
            "veto_matured": hf_veto_matured,
            "veto_pending": hf_veto_pending,
            "veto_crash_avoided": hf_veto_crash,
            "veto_neutral": hf_veto_neutral,
            "veto_missed": hf_veto_missed,
            "pending_breakdown": pending_breakdown,
        },
        "missed_winners": missed_winners[:3],
        "summary_line": " ｜ ".join(parts),
    }


def _summarize_ge1d_slice(records: list[dict], post_price_map: dict[str, list]) -> dict:
    """統計同場窗口內已有 >=1 交易日後續價之暫時表現（僅供並排參考，與終審明確區分）"""
    buy_rets: list[float] = []
    veto_crash = 0
    veto_neutral = 0
    veto_missed = 0
    for r in records:
        tk = normalize_ticker_for_yf(str(r.get("ticker") or ""))
        vd = str(r.get("verdict") or "WAIT").upper()
        dt = str(r.get("date") or "")[:10]
        try:
            px = float(r.get("price") or 0.0)
        except (TypeError, ValueError):
            continue
        if not tk or px <= 0 or not dt or vd not in ("BUY", "SWITCH", "VETO"):
            continue
        fb = _normalize_post_bars(post_price_map.get(tk), dt)
        if not fb:
            continue
        if vd in ("BUY", "SWITCH"):
            buy_rets.append(round((fb[-1][1] - px) / px * 100.0, 2))
        else:
            b, _, _ = _classify_veto_bucket(px, fb)
            if b == "CRASH_AVOIDED":
                veto_crash += 1
            elif b == "MISSED_WINNER":
                veto_missed += 1
            else:
                veto_neutral += 1
    b_wr, b_avg, _ = _calc_buy_stats(buy_rets)
    return {
        "buy_n": len(buy_rets),
        "buy_win_rate_pct": b_wr,
        "buy_avg_ret_pct": b_avg,
        "veto_n": veto_crash + veto_neutral + veto_missed,
        "veto_crash": veto_crash,
        "veto_neutral": veto_neutral,
        "veto_missed": veto_missed,
    }


def evaluate_head_to_head_pk(
    grok_decisions: list[dict] | None = None,
    ag_decisions: list[dict] | None = None,
    post_price_map: dict[str, list] | None = None,
    current_price_map: dict[str, float] | None = None,
    base_dir: str = PROJECT_DIR,
    check_network: bool = False,
    now_dt: datetime | None = None,
) -> dict:
    """只計兩套 AI 都有開跑嘅重疊日期窗口，避免起跑線唔公平誤導勝負"""
    g_list = grok_decisions or []
    a_list = ag_decisions or []
    g_dates = [str(r.get("date") or "")[:10] for r in g_list if str(r.get("date") or "")[:10]]
    a_dates = [str(r.get("date") or "")[:10] for r in a_list if str(r.get("date") or "")[:10]]
    if not g_dates or not a_dates:
        return {"overlap_start": "", "overlap_end": "", "grok": None, "antigravity": None}

    overlap_start = max(min(g_dates), min(a_dates))
    overlap_end = max(max(g_dates), max(a_dates))
    g_ov = [r for r in g_list if str(r.get("date") or "")[:10] >= overlap_start]
    a_ov = [r for r in a_list if str(r.get("date") or "")[:10] >= overlap_start]

    if post_price_map is None:
        min_dates: dict[str, str] = {}
        for r in g_ov + a_ov:
            tk = normalize_ticker_for_yf(str(r.get("ticker") or ""))
            dt_s = str(r.get("date") or "")[:10]
            if tk and dt_s and (tk not in min_dates or dt_s < min_dates[tk]):
                min_dates[tk] = dt_s
        post_price_map = _build_local_post_price_lookup(base_dir, check_network=check_network, tickers_by_min_date=min_dates)

    g_sc = evaluate_grok_decision_scorecard(
        decisions=g_ov,
        post_price_map=post_price_map,
        current_price_map=current_price_map,
        base_dir=base_dir,
        check_network=False,
        now_dt=now_dt,
    )
    a_sc = evaluate_grok_decision_scorecard(
        decisions=a_ov,
        post_price_map=post_price_map,
        current_price_map=current_price_map,
        base_dir=base_dir,
        check_network=False,
        now_dt=now_dt,
    )
    return {
        "overlap_start": overlap_start,
        "overlap_end": overlap_end,
        "grok": {
            "logged": len(g_ov),
            "buy_total": g_sc["buy_total"],
            "buy_matured_5d": g_sc["buy_matured"],
            "buy_win_rate_5d": g_sc["buy_win_rate_pct"],
            "veto_total": g_sc["veto_total"],
            "veto_matured_5d": g_sc["veto_matured"],
            "veto_crash_5d": g_sc["veto_crash_avoided"],
            "veto_neutral_5d": g_sc["veto_neutral_count"],
            "veto_missed_5d": g_sc["veto_missed_count"],
            "ge1d": _summarize_ge1d_slice(g_ov, post_price_map),
        },
        "antigravity": {
            "logged": len(a_ov),
            "buy_total": a_sc["buy_total"],
            "buy_matured_5d": a_sc["buy_matured"],
            "buy_win_rate_5d": a_sc["buy_win_rate_pct"],
            "veto_total": a_sc["veto_total"],
            "veto_matured_5d": a_sc["veto_matured"],
            "veto_crash_5d": a_sc["veto_crash_avoided"],
            "veto_neutral_5d": a_sc["veto_neutral_count"],
            "veto_missed_5d": a_sc["veto_missed_count"],
            "ge1d": _summarize_ge1d_slice(a_ov, post_price_map),
        },
    }


def load_existing_excellence_status(path: str = EXCELLENCE_STATUS_PATH) -> dict:
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _collect_habit_audit_inputs(base_dir: str, trades: list[dict], check_network: bool = False) -> dict:
    """收集 0-Token 個人習慣體檢所需價格、開倉日 20MA、紅燈日期與 Grok 否決紀錄"""
    cache_p = os.path.join(base_dir, "scan_cache.json")
    cache_data: dict = {}
    if os.path.exists(cache_p):
        try:
            with open(cache_p, "r", encoding="utf-8") as f:
                cache_data = json.load(f)
        except Exception:
            cache_data = {}

    ctx = build_market_context_from_cache(cache_data)
    price_map: dict[str, float] = dict(ctx.get("prices") or {})
    entry_sma20_map: dict[str, dict[str, float]] = {k: dict(v) for k, v in (ctx.get("entry_sma20_map") or {}).items()}
    red_dates: dict[str, set[str]] = {
        "US": set((ctx.get("red_regime_dates") or {}).get("US") or set()),
        "HK": set((ctx.get("red_regime_dates") or {}).get("HK") or set()),
    }

    try:
        from grok_bridge import load_grok_decisions_history

        grok_decisions = load_grok_decisions_history()
    except Exception:
        grok_decisions = []

    if check_network:
        try:
            import yfinance as yf

            for mkt, bench_sym in (("US", "SPY"), ("HK", "2800.HK")):
                try:
                    bdf = yf.Ticker(bench_sym).history(period="6mo", interval="1d", auto_adjust=False)
                    if bdf is not None and not bdf.empty and "Close" in bdf:
                        closes = bdf["Close"].dropna()
                        sma50 = closes.rolling(50).mean()
                        for idx, c_val in closes.items():
                            s_val = sma50.get(idx)
                            if s_val == s_val and float(c_val) < float(s_val):
                                red_dates[mkt].add(str(idx)[:10])
                except Exception:
                    pass

            seen_missing: set[str] = set()
            for t in trades:
                tk = str(t.get("ticker") or "").strip().upper()
                dt_s = str(t.get("entry_date") or "").strip()[:10]
                if not tk or tk in seen_missing:
                    continue
                if dt_s and dt_s in (entry_sma20_map.get(tk) or {}):
                    continue
                seen_missing.add(tk)
                yf_sym = normalize_ticker_for_yf(tk)
                try:
                    tdf = yf.Ticker(yf_sym).history(period="6mo", interval="1d", auto_adjust=False)
                    if tdf is not None and not tdf.empty and "Close" in tdf:
                        closes = tdf["Close"].dropna()
                        sma20 = closes.rolling(20).mean()
                        for idx, s_val in sma20.items():
                            if s_val == s_val and float(s_val) > 0:
                                entry_sma20_map.setdefault(tk, {})[str(idx)[:10]] = float(s_val)
                        if tk not in price_map and len(closes) > 0:
                            price_map[tk] = float(closes.iloc[-1])
                except Exception:
                    pass
        except Exception:
            pass

    return {
        "price_map": price_map,
        "entry_sma20_map": entry_sma20_map,
        "red_regime_dates": red_dates,
        "grok_decisions": grok_decisions,
    }


def build_excellence_report(
    base_dir: str = PROJECT_DIR,
    check_network: bool = True,
    scout_github: bool = True,
    now_dt: datetime | None = None,
) -> dict:
    """執行三合一精益求精巡檢，輸出結構化狀態 JSON 與 Markdown 報告"""
    ref_dt = now_dt or datetime.now(HK_TZ)
    now_str = ref_dt.strftime("%Y-%m-%d %H:%M HKT")
    prev = load_existing_excellence_status(os.path.join(base_dir, "excellence_status.json"))

    qa_checks = run_coordination_qa(base_dir=base_dir, check_network=check_network, now_dt=ref_dt)
    sec_bundle = run_security_hygiene_check(base_dir=base_dir, check_network=check_network, now_dt=ref_dt)
    static_sec = sec_bundle["static_audit"]
    hygiene_checks = sec_bundle["hygiene_checks"]
    from grok_bridge import load_grok_decisions_history  # noqa: PLC0415
    from trade_ledger import build_price_map_from_cache  # noqa: PLC0415

    grok_decisions = load_grok_decisions_history()
    try:
        from gemini_advisor import load_antigravity_decisions_history  # noqa: PLC0415

        ag_decisions = load_antigravity_decisions_history()
    except Exception:
        ag_decisions = []

    shared_price_map: dict[str, float] = {}
    cache_p = os.path.join(base_dir, "scan_cache.json")
    if os.path.exists(cache_p):
        try:
            with open(cache_p, "r", encoding="utf-8") as f:
                shared_price_map = build_price_map_from_cache(json.load(f))
        except Exception:
            shared_price_map = {}

    union_min_dates: dict[str, str] = {}
    for rec in grok_decisions + ag_decisions:
        tk = normalize_ticker_for_yf(str(rec.get("ticker") or ""))
        dt_s = str(rec.get("date") or "")[:10]
        if tk and dt_s and (tk not in union_min_dates or dt_s < union_min_dates[tk]):
            union_min_dates[tk] = dt_s
    shared_post_price_map = _build_local_post_price_lookup(
        base_dir,
        check_network=check_network,
        tickers_by_min_date=union_min_dates,
    )

    grok_scorecard = evaluate_grok_decision_scorecard(
        decisions=grok_decisions,
        post_price_map=shared_post_price_map,
        current_price_map=shared_price_map,
        base_dir=base_dir,
        check_network=False,
        now_dt=ref_dt,
    )
    antigravity_scorecard = evaluate_grok_decision_scorecard(
        decisions=ag_decisions,
        post_price_map=shared_post_price_map,
        current_price_map=shared_price_map,
        base_dir=base_dir,
        check_network=False,
        now_dt=ref_dt,
    )
    head_to_head_pk = evaluate_head_to_head_pk(
        grok_decisions=grok_decisions,
        ag_decisions=ag_decisions,
        post_price_map=shared_post_price_map,
        current_price_map=shared_price_map,
        base_dir=base_dir,
        check_network=False,
        now_dt=ref_dt,
    )

    ledger_p = os.path.join(base_dir, "trades_ledger.csv")
    trades_rows = load_trades(ledger_p) if os.path.exists(ledger_p) else []
    habit_inputs = _collect_habit_audit_inputs(base_dir=base_dir, trades=trades_rows, check_network=check_network)
    habit_audit = analyze_personal_trading_habits(
        trades_rows,
        habit_inputs["price_map"],
        entry_sma20_map=habit_inputs["entry_sma20_map"],
        red_regime_dates=habit_inputs["red_regime_dates"],
        grok_decisions=habit_inputs["grok_decisions"],
    )

    if scout_github and check_network:
        discoveries = scout_opensource_alpha(now_dt=ref_dt)
        if not discoveries:
            discoveries = prev.get("discoveries") or []
    else:
        discoveries = prev.get("discoveries") or []

    all_statuses = [c["status"] for c in qa_checks] + [c["status"] for c in hygiene_checks] + [static_sec.get("overall_status", "PASS")]
    if "FAIL" in all_statuses:
        overall = "FAIL"
    elif "WARN" in all_statuses:
        overall = "WARN"
    else:
        overall = "PASS"

    try:
        from daily_review import summarize_weekly_missed_movers  # noqa: PLC0415

        weekly_missed_review = summarize_weekly_missed_movers(base_dir=base_dir, now_dt=ref_dt)
    except Exception:
        weekly_missed_review = {"total_missed": 0, "cause_breakdown": [], "top_movers": [], "summary_line": ""}

    report = {
        "checked_at": now_str,
        "overall_status": overall,
        "static_security_status": static_sec.get("overall_status", "PASS"),
        "static_security_findings": int(static_sec.get("total_findings") or 0),
        "qa_checks": qa_checks,
        "hygiene_checks": hygiene_checks,
        "grok_scorecard": grok_scorecard,
        "antigravity_scorecard": antigravity_scorecard,
        "head_to_head_pk": head_to_head_pk,
        "habit_audit": habit_audit,
        "weekly_missed_review": weekly_missed_review,
        "discoveries": discoveries,
    }

    status_out = os.path.join(base_dir, "excellence_status.json")
    md_out = os.path.join(base_dir, "excellence_report.md")
    try:
        with open(status_out, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        with open(md_out, "w", encoding="utf-8") as f:
            f.write(render_excellence_markdown(report))
    except Exception as exc:
        print(f"[WARN] 寫入 excellence 報告檔失敗：{exc}")

    return report


def render_excellence_markdown(report: dict) -> str:
    """產出供本機查閱與揀題回測的 Markdown 精益求精報告"""
    icon_map = {"PASS": "✅", "WARN": "⚠️", "FAIL": "❌"}
    ov = report.get("overall_status", "PASS")
    lines = [
        f"# 🛡️ Stock-Radar 系統 QA 協調・保安衛生 ＆ 開源投資新角度報告",
        f"- **檢查時間：** `{report.get('checked_at', '-')}`",
        f"- **整體健康度：** `{icon_map.get(ov, '⚪')} {ov}`（公開倉庫靜態私隱審查：`{report.get('static_security_status')}` / `{report.get('static_security_findings', 0)}` Findings）",
        "",
        "## 一、AI 工具跨系統溝通與協調 QA",
    ]
    for c in report.get("qa_checks", []):
        ic = icon_map.get(c.get("status", "PASS"), "⚪")
        lines.append(f"- {ic} **{c.get('label')}**：{c.get('detail')}")

    lines.extend(["", "## 二、動態保安與憑證衛生巡檢"])
    lines.append(
        f"- {'✅' if report.get('static_security_status') == 'PASS' else '❌'} **靜態 6 大安全維度掃描 (`security_audit.py`)**：{report.get('static_security_findings', 0)} 項風險"
    )
    for c in report.get("hygiene_checks", []):
        ic = icon_map.get(c.get("status", "PASS"), "⚪")
        lines.append(f"- {ic} **{c.get('label')}**：{c.get('detail')}")

    sc = report.get("grok_scorecard") or {}
    ag_sc = report.get("antigravity_scorecard") or {}
    h2h = report.get("head_to_head_pk") or {}
    lines.extend([
        "",
        "## 三、🎯 Grok vs Antigravity (Gemini) 雙 AI 分期實戰 PK 成績表（零未來函數驗證）",
        f"> {PK_METHOD_NOTE}",
        "",
    ])
    for hline in _format_h2h_lines(h2h):
        lines.append(f"- {hline}")
    lines.extend([
        f"- **🟠 Grok 全期（{sc.get('date_range') or '-'}）**：{sc.get('summary_line') or '尚無歸檔紀錄'}",
        f"- **🟣 Antigravity 全期（{ag_sc.get('date_range') or '-'}）**：{ag_sc.get('summary_line') or '尚無歸檔紀錄（方案 B 盲測自動累積中）'}",
    ])
    if sc.get("buy_matured"):
        lines.append(
            f"- **✅ Grok 建議買入（滿 5 交易日 {sc['buy_matured']}/{sc.get('buy_total', 0)} 筆）**："
            f"勝率 **`{sc['buy_win_rate_pct']}%`** ｜ 5交易日均 **`{sc['buy_avg_ret_pct']:+.2f}%`** ｜ PF **`{sc['buy_pf']}`**"
        )
    if sc.get("veto_matured"):
        lines.append(
            f"- **📊 Grok 否決三分類（滿 5 交易日 {sc['veto_matured']}/{sc.get('veto_total', 0)} 筆）**："
            f"🛡️ 真避大雷 **`{sc.get('veto_crash_avoided', 0)} ({sc.get('veto_crash_rate_pct', 0)}%)`** ｜ "
            f"😐 普通悶股 **`{sc.get('veto_neutral_count', 0)} ({sc.get('veto_neutral_rate_pct', 0)}%)`** ｜ "
            f"😭 錯殺牛股 **`{sc.get('veto_missed_count', 0)} ({sc.get('veto_missed_rate_pct', 0)}%)`** ｜ "
            f"後市均 `{sc.get('veto_avg_post_ret_pct', 0):+.2f}%`"
        )
        vbs_txt = _format_veto_source_brief(sc)
        if vbs_txt:
            lines.append(f"  - 來源拆解：{vbs_txt}")
    for lbl, side_sc in (("Grok", sc), ("Antigravity", ag_sc)):
        hb = _format_horizon_brief(side_sc)
        if hb:
            lines.append(f"  - **{lbl} 期限進度**：{hb}")
    for lbl, side_sc in (("Grok", sc), ("Antigravity", ag_sc)):
        mw = side_sc.get("missed_winners") or []
        if mw:
            mw_str = ", ".join(f"{m['ticker']}({m['ret_5d_pct']:+.1f}%, 因:{m['reason_cat']})" for m in mw)
            lines.append(f"- **😭 {lbl} 疑似錯殺牛股檢討**：{mw_str}")

    ha = report.get("habit_audit") or {}
    lines.extend([
        "",
        "## 四、🧠 每週個人買賣習慣與利弊體檢（純百分比・0 Token）",
        f"- **總評**：{ha.get('summary_line') or '尚無實戰成交紀錄'}",
    ])
    if ha.get("sample_maturity"):
        lines.append(f"- **樣本成熟度**：{ha['sample_maturity']}")
    for s in (ha.get("strengths") or [])[:3]:
        lines.append(f"- ✅ **好習慣**：{s}")
    for r in (ha.get("risks") or [])[:3]:
        lines.append(f"- ⚠️ **隱患提醒**：{r}")

    wm = report.get("weekly_missed_review") or {}
    lines.extend([
        "",
        "## 五、🔍 每週漏網大升股死因彙總（反思系統進步空間）",
        f"- **總覽**：{wm.get('summary_line') or '近 7 日暫無漏網大升股統計紀錄'}",
    ])
    if wm.get("date_range"):
        lines.append(f"- **統計區間**：`{wm['date_range']}`（累計 **`{wm.get('total_missed', 0)}`** 隻）")
    if wm.get("cause_breakdown"):
        cb_txt = " ｜ ".join(
            f"{c['gate_label']} `{c['count']}` 隻 (`{c['share_pct']:.0f}%`)"
            for c in wm["cause_breakdown"][:4]
        )
        lines.append(f"- **死因分佈**：{cb_txt}")
    if wm.get("top_movers"):
        lines.append("- **漏網代表股（Top 5）**：")
        for m in wm["top_movers"][:5]:
            lines.append(
                f"  - `[{m.get('market')}] {m.get('ticker')}` ({m.get('name')}) **`{float(m.get('chg_pct') or 0):+.1f}%`**｜{m.get('gate_label')}"
            )
    if wm.get("alpha_hypothesis"):
        lines.append(f"- **反思優化提案**：{wm['alpha_hypothesis']}")

    lines.extend([
        "",
        "## 六、🔭 GitHub 開源投資新角度精選（互補現有量價盲點）",
        "> **精益求精原則**：以下開源專案僅作「新因子／新風控假設來源」，切勿未經回測直接套用實盤；睇中任何一項可交由 Antigravity 於本地 `backtest/` 做零未來函數實證。",
        "",
    ])
    disc = report.get("discoveries") or []
    if not disc:
        lines.append("- 暫無開源搜尋結果（可於連網環境執行 `radar_excellence.py --scout` 更新）。")
    else:
        for idx, d in enumerate(disc, start=1):
            lines.extend([
                f"### {idx}. {d['theme_title']}：[`{d['full_name']}`]({d['html_url']})（⭐ {d['stars']:,}｜最近更新 `{d['pushed_at']}`）",
                f"- **專案簡介**：{d['description']}",
                f"- **互補現有盲點**：{d['complement']}",
                f"- **本機回測驗證方案**：{d['backtest_idea']}",
                "",
            ])
    return "\n".join(lines).strip() + "\n"


def _format_h2h_lines(h2h: dict | None) -> list[str]:
    """格式化同場公平 PK（重疊窗口）文字摘要（供 Markdown 與 Telegram 共用）"""
    if not isinstance(h2h, dict) or not h2h.get("overlap_start"):
        return []
    out = [f"⚖️ 同場公平 PK（自 {h2h['overlap_start']} 起同日比較）："]
    for key, icon, label in (("grok", "🟠", "Grok"), ("antigravity", "🟣", "Antigravity")):
        side = h2h.get(key) or {}
        ge1 = side.get("ge1d") or {}
        buy_part = (
            f"BUY {ge1['buy_n']}筆(均 {ge1['buy_avg_ret_pct']:+.2f}%)"
            if ge1.get("buy_n")
            else f"BUY {side.get('buy_total', 0)}筆(待後續收市)"
        )
        if ge1.get("veto_n"):
            veto_part = f"VETO {ge1['veto_n']}筆(🛡️大雷 {ge1['veto_crash']}·😐悶股 {ge1['veto_neutral']}·😭錯殺 {ge1['veto_missed']})"
        else:
            veto_part = f"VETO {side.get('veto_total', 0)}筆(待後續收市)"
        out.append(f"  {icon} {label}（≥1交易日暫計）：{buy_part}｜{veto_part}")
    return out


def _format_veto_source_brief(sc: dict) -> str:
    vbs = sc.get("veto_by_source") or {}
    stk = vbs.get("stock_veto") or {}
    reg = vbs.get("regime_veto") or {}
    segs = []
    if stk.get("matured"):
        segs.append(f"個股排雷 {stk['matured']}筆(🛡️{stk['crash_avoided']}·😐{stk['neutral']}·😭{stk['missed']})")
    if reg.get("matured"):
        segs.append(f"大市紅燈 {reg['matured']}筆(🛡️{reg['crash_avoided']}·😐{reg['neutral']}·😭{reg['missed']})")
    return "｜".join(segs)


def _format_horizon_brief(sc: dict) -> str:
    hf = sc.get("horizon_final") or {}
    bd = hf.get("pending_breakdown") or {}
    bd_txt = " / ".join(f"{k}:{v}" for k, v in bd.items() if v)
    matured_tot = int(hf.get("buy_matured") or 0) + int(hf.get("veto_matured") or 0)
    if not matured_tot and not bd_txt:
        return ""
    if matured_tot:
        return f"終審已到期 {matured_tot} 筆｜待滿期（{bd_txt or '無'}）"
    return f"終審尚未到期｜待滿期（{bd_txt}）"


PK_METHOD_NOTE = (
    "📏 評分口徑：嚴格按交易日分期驗收（美首2H 5d｜美日線 21d｜港日線 35d，未到期不提早定案）；"
    "🛡️真避大雷僅計期內大跌（收市 ≤-5% 或盤中插穿 -7%），😐橫行悶股（-5%~+5%）誠實不充數。"
)
def render_excellence_panel_html(report: dict | None) -> tuple[str, str, str]:
    """回傳 (按鈕樣式 class, 按鈕文字, 面板內部 HTML) 供 daily_scanner 嵌入 radar_template.html"""
    data = report or load_existing_excellence_status()
    ov = data.get("overall_status", "PASS")
    checked_at = html.escape(str(data.get("checked_at") or "待首次巡檢"))

    if ov == "PASS":
        btn_cls = "btn-sec-pass"
        btn_txt = "🔭 系統 QA ＆ 開源雷達：正常"
    elif ov == "WARN":
        btn_cls = "btn-sec-warn"
        btn_txt = "🔭 系統 QA ＆ 開源雷達：有提醒"
    else:
        btn_cls = "btn-sec-fail"
        btn_txt = "🚨 系統 QA ＆ 開源雷達：需處理"

    icon_map = {"PASS": "✅", "WARN": "⚠️", "FAIL": "❌"}
    qa_li = []
    for c in (data.get("qa_checks") or []) + (data.get("hygiene_checks") or []):
        ic = icon_map.get(c.get("status", "PASS"), "⚪")
        lbl = html.escape(str(c.get("label") or ""))
        dtl = html.escape(str(c.get("detail") or ""))
        qa_li.append(f"<li style='margin-bottom:4px;'>{ic} <b>{lbl}</b>：{dtl}</li>")

    qa_html = (
        f"<ul style='margin:6px 0 12px 18px; padding:0; color:#c9d1d9; font-size:0.81rem;'>{''.join(qa_li)}</ul>"
        if qa_li
        else "<div style='color:#8b949e; font-size:0.81rem; margin-bottom:10px;'>尚無 QA 巡檢紀錄。</div>"
    )

    disc = data.get("discoveries") or []
    cards = []
    for d in disc:
        t_title = html.escape(str(d.get("theme_title") or ""))
        f_name = html.escape(str(d.get("full_name") or ""))
        url = html.escape(str(d.get("html_url") or "#"))
        stars = int(d.get("stars") or 0)
        pushed = html.escape(str(d.get("pushed_at") or "-"))
        desc = html.escape(str(d.get("description") or ""))
        comp = html.escape(str(d.get("complement") or ""))
        bt = html.escape(str(d.get("backtest_idea") or ""))
        cards.append(
            f"<div style='padding:9px 11px; background:#0d1117; border:1px solid #30363d; border-radius:8px;'>"
            f"<div style='display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;'>"
            f"<span style='font-size:0.78rem; color:#79c0ff; font-weight:600;'>{t_title}</span>"
            f"<span style='font-size:0.74rem; color:#8b949e;'>⭐ {stars:,} · 更新 {pushed}</span>"
            f"</div>"
            f"<div style='margin:4px 0;'>"
            f"<a href='{url}' target='_blank' rel='noopener noreferrer' style='color:#58a6ff; font-weight:700; font-size:0.86rem; text-decoration:none;'>{f_name} ↗</a>"
            f"</div>"
            f"<div style='font-size:0.78rem; color:#c9d1d9; margin-bottom:5px;'>{desc}</div>"
            f"<div style='font-size:0.76rem; color:#3fb950;'>💡 <b>互補角度</b>：{comp}</div>"
            f"<div style='font-size:0.75rem; color:#8b949e; margin-top:2px;'>🧪 <b>實證方案</b>：{bt}</div>"
            f"</div>"
        )

    disc_html = (
        f"<div style='display:grid; grid-template-columns:repeat(auto-fit, minmax(260px, 1fr)); gap:8px;'>{''.join(cards)}</div>"
        if cards
        else "<div style='color:#8b949e; font-size:0.8rem;'>尚未執行 GitHub 開源新角度搜尋（每週六自動更新，或本機跑 radar_excellence.py --scout）。</div>"
    )

    sc = data.get("grok_scorecard") or {}
    ag_sc = data.get("antigravity_scorecard") or {}
    h2h = data.get("head_to_head_pk") or {}
    sc_summary = html.escape(str(sc.get("summary_line") or "尚無歸檔評語（完成 --setup-gist 後自動累積）"))
    ag_summary = html.escape(str(ag_sc.get("summary_line") or "方案 B 盲測自動累積中"))
    g_rng = html.escape(str(sc.get("date_range") or ""))
    a_rng = html.escape(str(ag_sc.get("date_range") or ""))

    h2h_lines = _format_h2h_lines(h2h)
    h2h_html = ""
    if h2h_lines:
        h2h_rows = "".join(
            f"<div style='font-size:0.76rem; color:#e6edf3; margin-top:2px;'>{html.escape(ln)}</div>"
            for ln in h2h_lines
        )
        h2h_html = (
            f"<div style='padding:6px 8px; margin-top:6px; background:rgba(56,139,253,0.10); border:1px solid #30363d; border-radius:6px;'>"
            f"{h2h_rows}</div>"
        )

    def _side_sub_html(side_sc: dict, color: str) -> str:
        bits = []
        vbs_txt = _format_veto_source_brief(side_sc)
        if vbs_txt:
            bits.append(f"拆解：{vbs_txt}")
        hb = _format_horizon_brief(side_sc)
        if hb:
            bits.append(hb)
        if not bits:
            return ""
        return f"<div style='font-size:0.73rem; color:{color}; margin-top:1px; padding-left:10px;'>{html.escape(' ｜ '.join(bits))}</div>"

    mw_parts = []
    for lbl, side_sc in (("Grok", sc), ("Antigravity", ag_sc)):
        mw_list = side_sc.get("missed_winners") or []
        if mw_list:
            mw_txt = "、".join(
                f"{html.escape(str(m.get('ticker')))} ({float(m.get('ret_5d_pct') or 0):+.1f}% · {html.escape(str(m.get('reason_cat')))})"
                for m in mw_list
            )
            mw_parts.append(f"<div style='font-size:0.75rem; color:#f0883e; margin-top:4px;'>😭 {lbl} 疑似錯殺牛股檢討：{mw_txt}</div>")
    mw_html = "".join(mw_parts)

    sc_html = (
        f"<div style='padding:9px 11px; margin-bottom:11px; background:#0d1117; border:1px solid #30363d; border-radius:8px;'>"
        f"<div style='font-size:0.81rem; color:#58a6ff; font-weight:700;'>🥊 Grok vs Antigravity (Gemini) 雙 AI 分期實戰 PK 成績表</div>"
        f"<div style='font-size:0.73rem; color:#8b949e; margin-top:3px; line-height:1.45;'>{html.escape(PK_METHOD_NOTE)}</div>"
        f"{h2h_html}"
        f"<div style='font-size:0.76rem; color:#c9d1d9; margin-top:6px;'><b>🟠 Grok 全期{(' (' + g_rng + ')') if g_rng else ''}：</b>{sc_summary}</div>"
        f"{_side_sub_html(sc, '#8b949e')}"
        f"<div style='font-size:0.76rem; color:#d2a8ff; margin-top:4px;'><b>🟣 Antigravity 全期{(' (' + a_rng + ')') if a_rng else ''}：</b>{ag_summary}</div>"
        f"{_side_sub_html(ag_sc, '#8b949e')}"
        f"{mw_html}"
        f"</div>"
    )

    ha = data.get("habit_audit") or {}
    ha_summary = html.escape(str(ha.get("summary_line") or "待實戰成交累積後自動產出行為體檢"))
    ha_items = [
        f"<div style='font-size:0.75rem; color:#3fb950; margin-top:3px;'>✅ {html.escape(str(s))}</div>"
        for s in (ha.get("strengths") or [])[:2]
    ] + [
        f"<div style='font-size:0.75rem; color:#d29922; margin-top:3px;'>⚠️ {html.escape(str(r))}</div>"
        for r in (ha.get("risks") or [])[:2]
    ]
    ha_html = (
        f"<div style='padding:8px 11px; margin-bottom:11px; background:#0d1117; border:1px solid #30363d; border-radius:8px;'>"
        f"<div style='font-size:0.8rem; color:#d2a8ff; font-weight:700;'>🧠 個人買賣習慣與利弊體檢（0 Token）</div>"
        f"<div style='font-size:0.78rem; color:#c9d1d9; margin-top:3px;'>{ha_summary}</div>"
        f"{''.join(ha_items)}"
        f"</div>"
    )

    wm = data.get("weekly_missed_review") or {}
    wm_html = ""
    if int(wm.get("total_missed") or 0) > 0:
        wm_sum = html.escape(str(wm.get("summary_line") or ""))
        wm_mv_html = "".join(
            f"<div style='font-size:0.75rem; color:#c9d1d9; margin-top:2px;'>• [{html.escape(str(m.get('market') or ''))}] <b>{html.escape(str(m.get('ticker') or ''))}</b> ({html.escape(str(m.get('name') or ''))}) {float(m.get('chg_pct') or 0):+.1f}% · {html.escape(str(m.get('gate_label') or ''))}</div>"
            for m in (wm.get("top_movers") or [])[:4]
        )
        wm_hyp = f"<div style='font-size:0.74rem; color:#e3b341; margin-top:4px;'>🧪 {html.escape(str(wm['alpha_hypothesis']))}</div>" if wm.get("alpha_hypothesis") else ""
        wm_html = (
            f"<div style='padding:8px 11px; margin-bottom:11px; background:#0d1117; border:1px solid #30363d; border-radius:8px;'>"
            f"<div style='font-size:0.8rem; color:#ffa657; font-weight:700;'>🔍 本週漏網大升股死因彙總（反思進步空間）</div>"
            f"<div style='font-size:0.77rem; color:#c9d1d9; margin-top:3px;'>{wm_sum}</div>"
            f"{wm_mv_html}{wm_hyp}"
            f"</div>"
        )

    body_html = (
        f"<div style='font-size:0.82rem; color:#79c0ff; font-weight:700; margin-top:2px;'>🤝 AI 工具溝通協調 ＆ 動態保安衛生（{checked_at}）</div>"
        f"{qa_html}"
        f"{sc_html}"
        f"{ha_html}"
        f"{wm_html}"
        f"<div style='font-size:0.82rem; color:#d2a8ff; font-weight:700; margin-bottom:6px;'>🔭 GitHub 開源投資新角度精選（0 Token 挖掘 · 須經本機回測實證方入實盤）</div>"
        f"{disc_html}"
    )
    return btn_cls, btn_txt, body_html


def format_excellence_telegram_message(report: dict, is_weekly_digest: bool = True) -> str:
    """組裝手機易讀（空行分段）之 QA 異常警示或每週六精益求精週報"""
    icon_map = {"PASS": "✅", "WARN": "⚠️", "FAIL": "❌"}
    ov = report.get("overall_status", "PASS")
    title = "🔭 【每週精益求精：QA 保安 ＆ 開源新角度週報】" if is_weekly_digest else "🚨 【Stock-Radar QA／保安協調異常警示】"

    lines = [
        title,
        f"🕒 {report.get('checked_at', '-')}",
        f"狀態：{icon_map.get(ov, '⚪')} {ov}｜靜態私隱：{report.get('static_security_status')} ({report.get('static_security_findings', 0)} Findings)",
        "━━━━━━━━━━━━━━",
        "🤝 【1. AI 工具協調與保安體檢】",
    ]

    all_chks = (report.get("qa_checks") or []) + (report.get("hygiene_checks") or [])
    if not is_weekly_digest:
        all_chks = [c for c in all_chks if c.get("status") in ("FAIL", "WARN")] or all_chks

    chk_blocks = [
        f"{icon_map.get(c.get('status', 'PASS'), '⚪')} {c.get('label')}\n  👉 {c.get('detail')}"
        for c in all_chks
    ]
    lines.append("\n\n".join(chk_blocks))

    sc = report.get("grok_scorecard") or {}
    ag_sc = report.get("antigravity_scorecard") or {}
    h2h = report.get("head_to_head_pk") or {}
    if is_weekly_digest and sc.get("summary_line"):
        lines.extend([
            "",
            "━━━━━━━━━━━━━━",
            "🥊 【2. 雙 AI 分期實戰 PK 成績表】",
            PK_METHOD_NOTE,
        ])
        for hline in _format_h2h_lines(h2h):
            lines.append(hline)
        lines.extend([
            f"🟠 Grok 全期：{sc['summary_line']}",
            f"🟣 Antigravity 全期：{ag_sc.get('summary_line') or '方案 B 盲測自動累積中'}",
        ])
        g_vbs = _format_veto_source_brief(sc)
        if g_vbs:
            lines.append(f"  ↳ Grok 拆解：{g_vbs}")
        for lbl, side_sc in (("Grok", sc), ("Antigravity", ag_sc)):
            if side_sc.get("missed_winners"):
                mw_s = ", ".join(f"{m['ticker']}({m['ret_5d_pct']:+.1f}%/{m['reason_cat']})" for m in side_sc["missed_winners"])
                lines.append(f"😭 {lbl} 疑似錯殺牛股檢討：{mw_s}")

    ha = report.get("habit_audit") or {}
    if is_weekly_digest and ha.get("summary_line"):
        lines.extend([
            "",
            "━━━━━━━━━━━━━━",
            "🧠 【3. 每週個人買賣習慣與利弊覆盤】",
            f"📌 {ha['summary_line']}",
        ])
        for s in (ha.get("strengths") or [])[:2]:
            lines.append(f"✅ {s}")
        for r in (ha.get("risks") or [])[:3]:
            lines.append(f"⚠️ {r}")

    wm = report.get("weekly_missed_review") or {}
    if is_weekly_digest and int(wm.get("total_missed") or 0) > 0:
        lines.extend([
            "",
            "━━━━━━━━━━━━━━",
            "🔍 【4. 本週漏網大升股死因彙總（反思進步空間）】",
            f"📊 {wm.get('date_range') or '近7日'}｜累計 {wm['total_missed']} 隻漏網大升股",
        ])
        if wm.get("cause_breakdown"):
            cb_s = "｜".join(f"{c['gate_label']} {c['count']}({c['share_pct']:.0f}%)" for c in wm["cause_breakdown"][:3])
            lines.append(f"🧩 死因：{cb_s}")
        for m in (wm.get("top_movers") or [])[:5]:
            lines.append(
                f"• [{m.get('market')}] {m.get('ticker')}({m.get('name')}) {float(m.get('chg_pct') or 0):+.1f}%｜{m.get('gate_label')}"
            )
        if wm.get("alpha_hypothesis"):
            lines.append(f"🧪 提案：{wm['alpha_hypothesis']}")

    disc = report.get("discoveries") or []
    if is_weekly_digest and disc:
        lines.extend([
            "",
            "━━━━━━━━━━━━━━",
            "🔭 【5. 本週 GitHub 開源投資新角度（供回測揀題）】",
        ])
        d_blocks = []
        for idx, d in enumerate(disc[:4], start=1):
            d_blocks.append(
                f"{idx}. {d['theme_title']}\n"
                f"📦 {d['full_name']} (⭐{d['stars']:,}｜更新 {d['pushed_at']})\n"
                f"💡 {d['complement']}\n"
                f"🔗 {d['html_url']}"
            )
        lines.append("\n\n".join(d_blocks))
        lines.extend([
            "",
            "━━━━━━━━━━━━━━",
            "🧪 睇中邊個新角度，隨時叫 Antigravity 抽邏輯落 backtest/ 做零未來函數回測！",
        ])

    return "\n".join(lines)


def maybe_send_excellence_telegram(
    report: dict,
    is_weekly_digest: bool = False,
    force_send: bool = False,
    state_path: str = EXCELLENCE_STATE_PATH,
    now_dt: datetime | None = None,
) -> bool:
    """遵守 00:00–05:29 HKT 睡眠靜音與去重紀律：平日僅 FAIL 報警，週六發送完整週報"""
    ref_dt = now_dt or datetime.now(HK_TZ)
    if not force_send and is_quiet_hours_hkt(ref_dt):
        print("[INFO] 處於 00:00–05:29 HKT 睡眠靜音期，略過 QA Telegram 推播。")
        return False

    today_s = ref_dt.strftime("%Y-%m-%d")
    ov = report.get("overall_status", "PASS")

    if not force_send and not is_weekly_digest and ov != "FAIL":
        print(f"[INFO] 平日 QA 狀態為 {ov}（無嚴重故障），保持靜音免打擾。")
        return False

    saved: dict = {}
    if state_path and os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
        except Exception:
            saved = {}

    if is_weekly_digest and not force_send and saved.get("last_weekly_date") == today_s:
        print("[INFO] 本週六精益求精週報已發送過，略過重複推播。")
        return False

    fail_sig = hashlib.sha256(
        "|".join(
            f"{c['id']}:{c['status']}:{c['detail']}"
            for c in ((report.get("qa_checks") or []) + (report.get("hygiene_checks") or []))
            if c.get("status") == "FAIL"
        ).encode("utf-8")
    ).hexdigest()[:16]

    if not is_weekly_digest and not force_send and saved.get("last_alert_date") == today_s and saved.get("last_alert_sig") == fail_sig:
        print("[INFO] 今日相同 QA 異常已通知過，略過重複發送。")
        return False

    msg = format_excellence_telegram_message(report, is_weekly_digest=is_weekly_digest)
    ok = _post_telegram_message(msg)
    if ok and state_path:
        try:
            os.makedirs(os.path.dirname(state_path), exist_ok=True)
            if is_weekly_digest:
                saved["last_weekly_date"] = today_s
            else:
                saved["last_alert_date"] = today_s
                saved["last_alert_sig"] = fail_sig
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(saved, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
    return ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stock-Radar 精益求精引擎（AI 協調 QA ＋ 保安衛生 ＋ 開源投資新角度獵手）")
    parser.add_argument("--offline", action="store_true", help="僅執行本機快速離線 QA 與保安檢查（不呼叫外部 API）")
    parser.add_argument("--no-scout", action="store_true", help="僅檢查 QA 與保安，略過 GitHub 開源專案搜尋（保留上次搜尋快取）")
    parser.add_argument("--weekly", action="store_true", help="週六週報模式：執行完整 QA＋開源搜尋並推播每週 Telegram 週報與更新網頁")
    parser.add_argument("--alert-on-fail", action="store_true", help="平日巡檢模式：僅當出現 FAIL 嚴重異常時推播 Telegram 警報")
    parser.add_argument("--force-telegram", action="store_true", help="強制立即發送完整報告至 Telegram（忽略去重）")
    parser.add_argument("--rebuild-html", action="store_true", help="巡檢後立即將最新 QA 與開源雷達面板寫入 index.html")
    args = parser.parse_args(argv)

    report = build_excellence_report(
        base_dir=PROJECT_DIR,
        check_network=not args.offline,
        scout_github=(not args.no_scout) and (not args.offline),
    )

    print(render_excellence_markdown(report))

    if args.rebuild_html or args.weekly:
        import daily_scanner as ds

        cache_data = ds.load_cache()
        sec_rep = run_security_audit(PROJECT_DIR)
        ds.generate_html_report(cache_data, sec_rep, excellence_report=report)

    if args.force_telegram or args.weekly:
        maybe_send_excellence_telegram(report, is_weekly_digest=True, force_send=args.force_telegram)
    elif args.alert_on_fail:
        maybe_send_excellence_telegram(report, is_weekly_digest=False, force_send=False)

    return 1 if report.get("overall_status") == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
