# -*- coding: utf-8 -*-
"""
gemini_advisor.py - 方案 1：GitHub Actions（美國 IP）Gemini API + 本機富途雲端 MCP 脫敏快照 + 私人 Secret Gist 郵箱
功能：
1. 預設採用 genai_dev 端點 (generativelanguage.googleapis.com)，經 GitHub Actions 美國伺服器執行，
   100% 繞過香港 IP 封鎖，直扣剛開通的 Gemini API Prepay (HK$40) 與 Google AI Ultra 每月免費額度
2. 支援 Google Search Grounding 即時聯網查核配股／減持／財報／大行評級新聞
3. 透過私人 Secret Gist（gemini_request.json / gemini_reply.json）傳遞已脫敏之持倉百分比與 OCO 狀態，
   富途 Token、帳戶金額、股數與帳戶編號永遠留在本機倉庫外
4. 嚴格遮罩錯誤訊息與日誌中之金鑰（?key=... / AQ.* / AIza*），絕不外洩任何憑證
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import requests

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from hk_intraday_radar import _load_local_secret, _post_telegram_message  # noqa: E402

HK_TZ = ZoneInfo("Asia/Hong_Kong")
DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"
FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-4-hydrogen",
    "gemini-4-neon",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
)
DEFAULT_ENDPOINT_TYPE = "genai_dev"
RULES_PATH = os.path.join(PROJECT_DIR, "GROK_SYSTEM_PROMPT.md")
AI_DIGEST_PATH = os.path.join(PROJECT_DIR, "ai_digest.txt")
GIST_REQUEST_FILE = "gemini_request.json"
GIST_REPLY_FILE = "gemini_reply.json"
MAX_DIGEST_CHARS = 12000

_SECRET_PATTERNS = (
    (re.compile(r"([?&]key=)[^&\s\"']+"), r"\1***"),
    (re.compile(r"\bAQ\.[A-Za-z0-9._-]{8,}"), "AQ.***"),
    (re.compile(r"\bAIza[A-Za-z0-9._-]{8,}"), "AIza***"),
)


def scrub_secrets(text: str) -> str:
    """遮罩字串內任何 API 金鑰參數或常見 Google 金鑰前綴"""
    out = str(text or "")
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def build_gemini_endpoint_url(model: str, endpoint_type: str, api_key: str) -> str:
    """組裝 Vertex AI Express 或 Gemini Developer API 的 generateContent REST 網址"""
    clean_model = (model or DEFAULT_GEMINI_MODEL).strip()
    clean_ep = (endpoint_type or DEFAULT_ENDPOINT_TYPE).strip().lower()
    if clean_ep == "genai_dev":
        return f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent?key={api_key}"
    return f"https://aiplatform.googleapis.com/v1/publishers/google/models/{clean_model}:generateContent?key={api_key}"


def build_generate_payload(
    prompt: str,
    system_instruction: str = "",
    enable_search: bool = True,
    temperature: float = 0.2,
) -> dict[str, Any]:
    """組裝 Gemini generateContent REST JSON payload（支援系統規則與 Google Search Grounding）"""
    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": str(prompt or "")}]}],
        "generationConfig": {"temperature": float(temperature)},
    }
    sys_txt = str(system_instruction or "").strip()
    if sys_txt:
        payload["systemInstruction"] = {"parts": [{"text": sys_txt}]}
    if enable_search:
        payload["tools"] = [{"googleSearch": {}}]
    return payload


def extract_gemini_text_and_grounding(resp_json: dict[str, Any]) -> dict[str, Any]:
    """提取模型文字回覆、Google Search 查詢字眼、來源引用及 Token 用量"""
    if not isinstance(resp_json, dict):
        return {"text": "", "search_queries": [], "sources": [], "usage": {}}
    cands = resp_json.get("candidates") or []
    c0 = cands[0] if cands and isinstance(cands[0], dict) else {}
    parts = (c0.get("content") or {}).get("parts") or []
    text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()

    gm = c0.get("groundingMetadata") or {}
    queries = [str(q) for q in (gm.get("webSearchQueries") or []) if q]
    sources: list[dict[str, str]] = []
    for chunk in gm.get("groundingChunks") or []:
        if isinstance(chunk, dict) and isinstance(chunk.get("web"), dict):
            web = chunk["web"]
            uri = str(web.get("uri") or "").strip()
            title = str(web.get("title") or "").strip()
            if uri or title:
                sources.append({"title": title, "uri": uri})

    usage = resp_json.get("usageMetadata") or {}
    return {
        "text": text,
        "search_queries": queries,
        "sources": sources,
        "usage": usage if isinstance(usage, dict) else {},
    }


def _build_error_hint(status_code: int, endpoint_type: str, err_msg: str) -> str:
    low = (err_msg or "").lower()
    if status_code == 403 and ("aiplatform.googleapis.com" in low or "disabled" in low or "not been used" in low):
        return (
            "請先於 Google Cloud Console 啟用 Vertex AI API (aiplatform.googleapis.com)，"
            "並確認專案已連結 Google AI Ultra 贈送的 US$40 月度額度。"
        )
    if status_code == 400 and "location is not supported" in low:
        return "香港 IP 受 Google AI Studio (generativelanguage.googleapis.com) 地區限制，請改用 vertex_express 端點。"
    if status_code == 429 and endpoint_type == "genai_dev":
        return "AI Studio 免費配額受限或未綁定帳單，建議改用 vertex_express 端點扣取每月 US$40 額度。"
    return ""


def generate_with_gemini(
    prompt: str,
    system_instruction: str = "",
    enable_search: bool = True,
    model: str | None = None,
    endpoint_type: str | None = None,
    api_key: str | None = None,
    temperature: float = 0.2,
    timeout: int = 35,
) -> dict[str, Any]:
    """呼叫 Gemini REST API 並回傳統一結構 dict（錯誤訊息強制遮罩金鑰）"""
    key = (api_key if api_key is not None else _load_local_secret("GEMINI_API_KEY")).strip()
    mdl = (model if model is not None else (_load_local_secret("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL)).strip()
    ep = (
        endpoint_type
        if endpoint_type is not None
        else (_load_local_secret("GEMINI_ENDPOINT_TYPE") or DEFAULT_ENDPOINT_TYPE)
    ).strip().lower()

    if not key:
        return {
            "ok": False,
            "status_code": 0,
            "model": mdl,
            "endpoint_type": ep,
            "text": "",
            "search_queries": [],
            "sources": [],
            "usage": {},
            "error": "未設定 GEMINI_API_KEY（請存入 %LOCALAPPDATA%/stock-radar/secrets.json）",
            "hint": "請先把 API Key 安全存入倉庫外 secrets.json。",
        }

    url = build_gemini_endpoint_url(mdl, ep, key)
    payload = build_generate_payload(
        prompt=prompt,
        system_instruction=system_instruction,
        enable_search=enable_search,
        temperature=temperature,
    )
    try:
        resp = requests.post(url, json=payload, timeout=timeout)
    except Exception as exc:
        err = scrub_secrets(str(exc))
        return {
            "ok": False,
            "status_code": 0,
            "model": mdl,
            "endpoint_type": ep,
            "text": "",
            "search_queries": [],
            "sources": [],
            "usage": {},
            "error": err,
            "hint": "請檢查本機網絡連線是否可訪問 Google Cloud HTTPS 443。",
        }

    if resp.status_code != 200:
        raw_err = ""
        try:
            raw_err = str((resp.json().get("error") or {}).get("message") or resp.text)
        except Exception:
            raw_err = resp.text
        clean_err = scrub_secrets(raw_err[:360])
        return {
            "ok": False,
            "status_code": resp.status_code,
            "model": mdl,
            "endpoint_type": ep,
            "text": "",
            "search_queries": [],
            "sources": [],
            "usage": {},
            "error": clean_err,
            "hint": _build_error_hint(resp.status_code, ep, clean_err),
        }

    parsed = extract_gemini_text_and_grounding(resp.json())
    return {
        "ok": True,
        "status_code": 200,
        "model": mdl,
        "endpoint_type": ep,
        "text": parsed["text"],
        "search_queries": parsed["search_queries"],
        "sources": parsed["sources"],
        "usage": parsed["usage"],
        "error": "",
        "hint": "",
    }


def load_authoritative_rules(prompt_path: str | None = None) -> str:
    """讀取根目錄 GROK_SYSTEM_PROMPT.md 作為統一投資決策與風控規則"""
    path = prompt_path or RULES_PATH
    if not os.path.exists(path):
        return ""
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _gist_credentials(gist_id: str | None = None, gist_pat: str | None = None) -> tuple[str, str]:
    gid = (gist_id if gist_id is not None else _load_local_secret("GIST_ID")).strip()
    token = (
        gist_pat
        if gist_pat is not None
        else (_load_local_secret("GIST_PAT") or _load_local_secret("GITHUB_PAT"))
    ).strip()
    return gid, token


def read_gist_json(
    filename: str,
    gist_id: str | None = None,
    gist_pat: str | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """從私人 Secret Gist 讀取指定 JSON 檔案"""
    gid, token = _gist_credentials(gist_id, gist_pat)
    if not gid or not token:
        return {}
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "Cache-Control": "no-cache",
    }
    try:
        resp = requests.get(f"https://api.github.com/gists/{gid}", headers=headers, timeout=timeout)
        if resp.status_code != 200:
            return {}
        files_obj = resp.json().get("files") or {}
        meta = files_obj.get(filename) or {}
        content = meta.get("content") if isinstance(meta, dict) else None
        if not content:
            return {}
        parsed = json.loads(content)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def write_gist_json(
    filename: str,
    payload: dict[str, Any],
    gist_id: str | None = None,
    gist_pat: str | None = None,
    timeout: int = 15,
) -> bool:
    """寫入指定 JSON 檔案至私人 Secret Gist"""
    gid, token = _gist_credentials(gist_id, gist_pat)
    if not gid or not token:
        print("[WARN] 缺少 GIST_ID 或 GIST_PAT，無法寫入私人 Secret Gist。")
        return False
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    body = {
        "files": {
            filename: {
                "content": json.dumps(payload, ensure_ascii=False, indent=2),
            }
        }
    }
    try:
        resp = requests.patch(f"https://api.github.com/gists/{gid}", headers=headers, json=body, timeout=timeout)
        if resp.status_code == 200:
            return True
        print(f"[WARN] 更新 Secret Gist {filename} 失敗 (HTTP {resp.status_code})")
        return False
    except Exception as exc:
        print(f"[WARN] 更新 Secret Gist 異常：{scrub_secrets(str(exc))}")
        return False


def _load_digest_excerpt(digest_path: str | None = None, max_chars: int = MAX_DIGEST_CHARS) -> str:
    path = digest_path or AI_DIGEST_PATH
    if not os.path.exists(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8") as f:
            txt = f.read()
        return txt[:max_chars]
    except Exception:
        return ""


def _send_telegram_chunks(text: str, prefix: str = "") -> None:
    full = f"{prefix}{text}".strip()
    if not full:
        return
    limit = 3800
    for idx in range(0, len(full), limit):
        _post_telegram_message(full[idx : idx + limit])


def build_cloud_advisor_prompt(
    event_type: str,
    user_prompt: str,
    sanitized_portfolio: dict[str, Any] | None = None,
    ai_digest_text: str = "",
) -> str:
    """組裝餵給雲端 Gemini 的結構化審查指令（僅含脫敏百分比／OCO 狀態與最新雷達摘要）"""
    now_hk = datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M HKT")
    parts = [
        f"【Stock-Radar 雲端 Gemini 顧問任務：{event_type or '實盤排雷核對'}｜{now_hk}】",
        "請嚴格遵守系統指令（v3.7 最新規則），並使用 Google Search 即時核實新聞／配股／減持／財報／大行評級。",
        "重要限制：本次輸入的富途持倉快照已脫敏（不含任何金額與股數），請勿編造股數或總金額；輸出 3 區手機易讀排版（每隻修改單分 5 行）。",
        "",
        f"--- 用戶指令 ---\n{str(user_prompt or '').strip()}",
    ]
    if sanitized_portfolio:
        parts.append("\n--- 富途雲端 MCP 即時脫敏持倉快照（僅百分比與掛單價位） ---")
        parts.append(json.dumps(sanitized_portfolio, ensure_ascii=False, indent=2))
    if ai_digest_text:
        parts.append("\n--- 最新 ai_digest.txt 大市燈號與候選池 ---")
        parts.append(ai_digest_text[:MAX_DIGEST_CHARS])
    return "\n".join(parts)


def run_cloud_job_from_gist() -> int:
    """於 GitHub Actions 美國伺服器執行：讀取 Gist 請求 ➔ 呼叫 Gemini API (Google Search) ➔ 寫回 Gist 回覆"""
    req = read_gist_json(GIST_REQUEST_FILE)
    if not req:
        req = {
            "request_id": f"health-{int(time.time())}",
            "event_type": "雲端連線與大市自檢",
            "prompt": "簡短確認 Gemini API 美國伺服器聯網搜尋正常，並根據 ai_digest.txt 用 3 行精簡廣東話總結最新港美大市燈號。",
            "portfolio": {},
            "notify_telegram": False,
        }

    request_id = str(req.get("request_id") or f"run-{int(time.time())}")
    event_type = str(req.get("event_type") or "平行試跑核對")
    user_prompt = str(req.get("prompt") or "")
    portfolio = req.get("portfolio") if isinstance(req.get("portfolio"), dict) else {}
    notify_tg = bool(req.get("notify_telegram", False))

    system_rules = load_authoritative_rules()
    digest_txt = _load_digest_excerpt()
    full_prompt = build_cloud_advisor_prompt(
        event_type=event_type,
        user_prompt=user_prompt,
        sanitized_portfolio=portfolio,
        ai_digest_text=digest_txt,
    )

    primary_model = (_load_local_secret("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()
    ep_type = (_load_local_secret("GEMINI_ENDPOINT_TYPE") or DEFAULT_ENDPOINT_TYPE).strip().lower()
    ordered_models = list(dict.fromkeys([primary_model, *FALLBACK_MODELS]))

    last_res: dict[str, Any] = {}
    for mdl in ordered_models:
        res = generate_with_gemini(
            prompt=full_prompt,
            system_instruction=system_rules,
            enable_search=True,
            model=mdl,
            endpoint_type=ep_type,
            timeout=150,
        )
        last_res = res
        if res["ok"]:
            break
        if res["status_code"] != 404:
            break

    reply_payload = {
        "request_id": request_id,
        "completed_at_hk": datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M HKT"),
        "ok": bool(last_res.get("ok")),
        "model": str(last_res.get("model") or ""),
        "endpoint_type": str(last_res.get("endpoint_type") or ep_type),
        "status_code": int(last_res.get("status_code") or 0),
        "search_queries": last_res.get("search_queries") or [],
        "sources": (last_res.get("sources") or [])[:8],
        "usage": last_res.get("usage") or {},
        "text": str(last_res.get("text") or ""),
        "error": scrub_secrets(str(last_res.get("error") or "")),
    }
    write_gist_json(GIST_REPLY_FILE, reply_payload)

    # 僅輸出非私隱遙測數據至公開 GitHub Actions 日誌
    usage = reply_payload["usage"]
    print(
        f"[CLOUD_RUN] request_id={request_id} ok={reply_payload['ok']} "
        f"model={reply_payload['model']} http={reply_payload['status_code']} "
        f"search_queries={len(reply_payload['search_queries'])} "
        f"tokens={usage.get('totalTokenCount', 'n/a')}"
    )
    if not reply_payload["ok"]:
        print(f"[CLOUD_RUN_ERR] {reply_payload['error']}")
        return 1

    if notify_tg and _load_local_secret("TELEGRAM_BOT_TOKEN") and _load_local_secret("TELEGRAM_CHAT_ID"):
        _send_telegram_chunks(
            reply_payload["text"],
            prefix=f"🤖 【Gemini 雲端顧問｜{event_type}】\n",
        )
    return 0


def dispatch_cloud_review(
    event_type: str,
    prompt_text: str,
    include_futu: bool = True,
    wait_reply: bool = True,
    send_tg_locally: bool = False,
    timeout_sec: int = 210,
) -> dict[str, Any]:
    """於本機執行：抓取脫敏富途快照 ➔ 寫入 Secret Gist ➔ 觸發 GitHub Actions 美國 IP 跑 Gemini ➔ 輪詢回覆"""
    portfolio: dict[str, Any] = {}
    if include_futu:
        try:
            import futu_mcp_client  # noqa: PLC0415

            portfolio = futu_mcp_client.fetch_sanitized_portfolio_snapshot()
        except Exception as exc:
            print(f"[WARN] 暫未取得富途雲端 MCP 快照（改用無持倉模式）：{scrub_secrets(str(exc))}")

    request_id = f"req-{int(time.time())}"
    req_payload = {
        "request_id": request_id,
        "created_at_hk": datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M HKT"),
        "event_type": event_type,
        "prompt": prompt_text,
        "portfolio": portfolio,
        "notify_telegram": False if send_tg_locally else False,
    }
    if not write_gist_json(GIST_REQUEST_FILE, req_payload):
        return {"ok": False, "error": "寫入 Secret Gist gemini_request.json 失敗"}

    import grok_bridge  # noqa: PLC0415

    if not grok_bridge.trigger_github_workflow("gemini_advisor.yml"):
        return {"ok": False, "error": "觸發 gemini_advisor.yml 失敗（請確認 workflow 已上載至 main）"}

    if not wait_reply:
        return {"ok": True, "request_id": request_id, "pending": True}

    deadline = time.time() + max(timeout_sec, 15)
    while time.time() < deadline:
        time.sleep(5)
        reply = read_gist_json(GIST_REPLY_FILE)
        if reply.get("request_id") == request_id:
            if send_tg_locally and reply.get("ok"):
                _send_telegram_chunks(
                    str(reply.get("text") or ""),
                    prefix=f"🤖 【Gemini + 富途雲端 MCP｜{event_type}】\n",
                )
            return reply
    return {"ok": False, "request_id": request_id, "error": f"等待雲端回覆逾時（{timeout_sec} 秒）"}


def run_connectivity_test() -> int:
    """實測 Gemini 連線與 Google Search Grounding（遇 404 自動輪試 FALLBACK_MODELS）"""
    primary_model = (_load_local_secret("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()
    ep_type = (_load_local_secret("GEMINI_ENDPOINT_TYPE") or DEFAULT_ENDPOINT_TYPE).strip().lower()
    ordered_models = list(dict.fromkeys([primary_model, *FALLBACK_MODELS]))

    last_res: dict[str, Any] = {}
    for mdl in ordered_models:
        res = generate_with_gemini(
            "用一句精簡繁體中文回覆：Gemini API 聯網連線成功，並附今天日期。",
            enable_search=True,
            model=mdl,
            endpoint_type=ep_type,
        )
        last_res = res
        if res["ok"]:
            usage = res.get("usage") or {}
            print(
                f"[OK] {res['endpoint_type']} / {res['model']} -> HTTP 200 | "
                f"search_queries={len(res['search_queries'])} | "
                f"sources={len(res['sources'])} | "
                f"tokens={usage.get('totalTokenCount', 'n/a')}"
            )
            print(f"回覆：{res['text']}")
            return 0
        print(f"[FAIL] {res['endpoint_type']} / {res['model']} -> HTTP {res['status_code']} | {res['error']}")
        if res["status_code"] != 404:
            break

    if last_res.get("hint"):
        print(f"[HINT] {last_res['hint']}")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stock-Radar Vertex AI Express / Gemini 聯網顧問")
    parser.add_argument("--test", action="store_true", help="測試本機 GEMINI_API_KEY 連線及 Google Search Grounding")
    parser.add_argument("--ask", default="", help="發送一條即時聯網問題測試回覆與來源")
    parser.add_argument("--cloud-run", action="store_true", help="於 GitHub Actions 美國伺服器執行 Gist 請求並回寫結果")
    parser.add_argument("--shadow-check", default="", help="抓脫敏富途快照並派發雲端 Gemini 平行試跑核對")
    parser.add_argument("--cloud-test", action="store_true", help="派發輕量雲端 Gemini 美國 IP 連線測試")
    args = parser.parse_args(argv)

    if args.cloud_run:
        return run_cloud_job_from_gist()
    if args.cloud_test:
        res = dispatch_cloud_review(
            "雲端連線與大市自檢",
            "簡短確認 Gemini API 美國伺服器聯網搜尋正常，並根據 ai_digest.txt 用 3 行精簡廣東話總結最新港美大市燈號。",
            include_futu=False,
            wait_reply=True,
            send_tg_locally=False,
        )
        print(json.dumps({k: res.get(k) for k in ("ok", "model", "status_code", "search_queries", "error", "text")}, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.shadow_check.strip():
        res = dispatch_cloud_review(
            "平行試跑核對",
            args.shadow_check.strip(),
            include_futu=True,
            wait_reply=True,
            send_tg_locally=True,
        )
        print(f"[SHADOW_CHECK] ok={res.get('ok')} model={res.get('model')} err={res.get('error')}")
        if res.get("text"):
            print(res["text"])
        return 0 if res.get("ok") else 1
    if args.test:
        return run_connectivity_test()
    if args.ask.strip():
        res = generate_with_gemini(args.ask.strip(), enable_search=True)
        if not res["ok"]:
            print(f"[FAIL] HTTP {res['status_code']} | {res['error']}")
            if res.get("hint"):
                print(f"[HINT] {res['hint']}")
            return 1
        print(f"[{res['endpoint_type']} / {res['model']}] 搜尋詞：{res['search_queries']}")
        print(res["text"])
        if res["sources"]:
            print("\n參考來源：")
            for src in res["sources"][:5]:
                print(f"  - {src.get('title') or src.get('uri')}: {src.get('uri')}")
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
