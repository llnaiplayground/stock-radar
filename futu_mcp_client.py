# -*- coding: utf-8 -*-
"""
futu_mcp_client.py - 富途官方雲端 MCP (https://mcp.futunn.com/mcp) 純 Python OAuth 2.1 + PKCE 唯讀客戶端
功能：
1. 透過 RFC 7591 動態客戶端註冊 + OAuth 2.1 (PKCE S256) 開啟瀏覽器完成一次性富途授權（預設僅申請唯讀 quote:read trade:read，免裝本機 OpenD）
2. 自動儲存並於過期前自動續期 Access / Refresh Token（嚴格存放於倉庫外 %LOCALAPPDATA%/stock-radar/futu_mcp_tokens.json）
3. 支援 MCP Streamable HTTP (JSON / SSE) 會話管理（initialize ➔ Mcp-Session-Id ➔ notifications/initialized ➔ tools/list & tools/call）
零額外 pip 套件依賴，僅使用 Python 標準庫與 requests。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import os
import secrets
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import requests

HK_TZ = ZoneInfo("Asia/Hong_Kong")
KNOWN_ETFS = {"02800.HK", "2800.HK", "SGOV", "SPY", "QQQ", "VOO", "BIL", "SHV"}
INACTIVE_ORDER_STATUSES = {
    "FILLED_ALL",
    "CANCELLED_ALL",
    "CANCELLED_PART",
    "FAILED",
    "DELETED",
    "DISABLED",
    "UNKNOWN",
}


def _is_active_order_status(raw_status: Any) -> bool:
    """過濾已全數成交／已撤單／失敗等非有效掛單（防止富途 account_orders_active 夾帶 FILLED_ALL）"""
    st = str(raw_status or "").strip().upper()
    if not st:
        return True
    if st in INACTIVE_ORDER_STATUSES:
        return False
    if st.startswith(("FILLED_ALL", "CANCEL", "FAIL", "DELET")):
        return False
    return True

FUTU_MCP_URL = "https://mcp.futunn.com/mcp"
FUTU_OAUTH_META_URL = "https://mcp.futunn.com/.well-known/oauth-authorization-server"
DEFAULT_SCOPES = "quote:read trade:read"
DEFAULT_AUTH_ENDPOINT = "https://webapi.futunn.com/oauth2/authorize/confirm"
DEFAULT_TOKEN_ENDPOINT = "https://webapi.futunn.com/oauth2/token"
DEFAULT_REGISTRATION_ENDPOINT = "https://webapi.futunn.com/oauth2/register"
LOCAL_APPDATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "stock-radar",
)
DEFAULT_TOKEN_PATH = os.path.join(LOCAL_APPDATA_DIR, "futu_mcp_tokens.json")
MCP_PROTOCOL_VERSION = "2025-03-26"


def generate_pkce_pair() -> tuple[str, str]:
    """產生符合 OAuth 2.1 PKCE (S256) 的 (code_verifier, code_challenge)"""
    code_verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return code_verifier, code_challenge


def discover_oauth_metadata(timeout: int = 15) -> dict[str, Any]:
    """探測富途雲端 MCP OAuth 2.1 中繼資料，失敗時退回已核實官方預設端點"""
    defaults: dict[str, Any] = {
        "issuer": "https://mcp.futunn.com",
        "authorization_endpoint": DEFAULT_AUTH_ENDPOINT,
        "token_endpoint": DEFAULT_TOKEN_ENDPOINT,
        "registration_endpoint": DEFAULT_REGISTRATION_ENDPOINT,
        "code_challenge_methods_supported": ["S256"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "response_types_supported": ["code"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": ["quote:read", "quote:write", "trade:read", "trade:write", "accid:*"],
    }
    try:
        resp = requests.get(FUTU_OAUTH_META_URL, timeout=timeout)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict):
                merged = dict(defaults)
                merged.update(data)
                return merged
    except Exception:
        pass
    return defaults


def register_dynamic_client(
    registration_endpoint: str,
    redirect_uri: str,
    client_name: str = "Stock-Radar Local ReadOnly",
    timeout: int = 15,
) -> dict[str, Any]:
    """依 RFC 7591 向富途 OAuth 伺服器動態註冊公開客戶端（無需 client_secret）"""
    payload = {
        "client_name": client_name,
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    resp = requests.post(registration_endpoint, json=payload, timeout=timeout)
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"富途動態客戶端註冊失敗 (HTTP {resp.status_code})：{resp.text[:240]}")
    data = resp.json()
    if not isinstance(data, dict) or not data.get("client_id"):
        raise RuntimeError(f"富途動態註冊回應缺少 client_id：{str(data)[:240]}")
    return data


def load_tokens(token_path: str = DEFAULT_TOKEN_PATH) -> dict[str, Any]:
    """從倉庫外本機檔案讀取已授權的富途 MCP Token 與客戶端資訊"""
    if not token_path or not os.path.exists(token_path):
        return {}
    try:
        with open(token_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_tokens(data: dict[str, Any], token_path: str = DEFAULT_TOKEN_PATH) -> None:
    """安全儲存富途 MCP Token 至倉庫外本機目錄"""
    if not token_path:
        return
    os.makedirs(os.path.dirname(token_path), exist_ok=True)
    with open(token_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def refresh_access_token(
    tokens: dict[str, Any],
    token_path: str = DEFAULT_TOKEN_PATH,
    timeout: int = 15,
) -> dict[str, Any]:
    """使用 refresh_token 自動續期富途 MCP access_token"""
    refresh_tok = str(tokens.get("refresh_token") or "").strip()
    client_id = str(tokens.get("client_id") or "").strip()
    token_endpoint = str(tokens.get("token_endpoint") or DEFAULT_TOKEN_ENDPOINT).strip()
    if not refresh_tok or not client_id:
        raise RuntimeError("缺少 refresh_token 或 client_id，請重新執行 futu_mcp_client.py --auth")

    form = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_tok,
        "client_id": client_id,
    }
    client_secret = str(tokens.get("client_secret") or "").strip()
    if client_secret:
        form["client_secret"] = client_secret

    resp = requests.post(token_endpoint, data=form, timeout=timeout)
    if resp.status_code != 200:
        raise RuntimeError(
            f"富途 MCP Token 續期失敗 (HTTP {resp.status_code})，請重新執行 futu_mcp_client.py --auth"
        )
    body = resp.json()
    if not isinstance(body, dict) or not body.get("access_token"):
        raise RuntimeError("富途 MCP Token 續期回應缺少 access_token，請重新執行 --auth")

    expires_in = int(body.get("expires_in") or 7200)
    updated = dict(tokens)
    updated["access_token"] = str(body["access_token"])
    if body.get("refresh_token"):
        updated["refresh_token"] = str(body["refresh_token"])
    if body.get("scope"):
        updated["scope"] = str(body["scope"])
    updated["expires_at"] = time.time() + max(expires_in, 60)
    updated["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_tokens(updated, token_path=token_path)
    return updated


def get_valid_access_token(
    token_path: str = DEFAULT_TOKEN_PATH,
    timeout: int = 15,
) -> str:
    """回傳有效的 Bearer access_token；如剩餘不足 120 秒則自動續期"""
    tokens = load_tokens(token_path)
    access_tok = str(tokens.get("access_token") or "").strip()
    if not access_tok:
        raise RuntimeError("尚未完成富途雲端 MCP 授權，請先執行：python futu_mcp_client.py --auth")

    expires_at = float(tokens.get("expires_at") or 0.0)
    if expires_at - 120.0 <= time.time():
        tokens = refresh_access_token(tokens, token_path=token_path, timeout=timeout)
        access_tok = str(tokens.get("access_token") or "").strip()
    return access_tok


def parse_mcp_response(resp_text: str, content_type: str = "") -> dict[str, Any]:
    """解析 MCP Streamable HTTP 回應（支援純 JSON 及 text/event-stream SSE 格式）"""
    text = (resp_text or "").strip()
    if not text:
        return {}

    ct = (content_type or "").lower()
    if "text/event-stream" in ct or text.startswith("event:") or "\ndata:" in text or text.startswith("data:"):
        candidates: list[dict[str, Any]] = []
        data_lines: list[str] = []
        for raw_line in text.splitlines() + [""]:
            line = raw_line.strip()
            if line.startswith("data:"):
                chunk = line[5:].strip()
                if chunk and chunk != "[DONE]":
                    data_lines.append(chunk)
            elif line == "" and data_lines:
                joined = "\n".join(data_lines)
                data_lines = []
                try:
                    obj = json.loads(joined)
                    if isinstance(obj, dict):
                        candidates.append(obj)
                except json.JSONDecodeError:
                    continue
        if candidates:
            for obj in reversed(candidates):
                if "result" in obj or "error" in obj:
                    return obj
            return candidates[-1]
        raise RuntimeError(f"無法從 SSE 回應解析 MCP JSON：{text[:240]}")

    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"無法解析 MCP JSON 回應：{text[:240]}") from exc
    if not isinstance(obj, dict):
        raise RuntimeError(f"預期 MCP JSON 物件，實得：{type(obj).__name__}")
    return obj


class FutuMcpClient:
    """富途官方雲端 MCP Streamable HTTP 客戶端"""

    def __init__(
        self,
        mcp_url: str = FUTU_MCP_URL,
        token_path: str = DEFAULT_TOKEN_PATH,
        access_token: str | None = None,
        timeout: int = 25,
    ) -> None:
        self.mcp_url = mcp_url
        self.token_path = token_path
        self._explicit_token = access_token
        self.timeout = timeout
        self.session_id: str | None = None
        self._initialized = False
        self._req_id = 0

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    def _headers(self, include_session: bool = True) -> dict[str, str]:
        token = (
            self._explicit_token
            if self._explicit_token
            else get_valid_access_token(token_path=self.token_path, timeout=self.timeout)
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if include_session and self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def _rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        is_notification: bool = False,
        _retried: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not is_notification:
            payload["id"] = self._next_id()
        if params is not None:
            payload["params"] = params

        try:
            resp = requests.post(
                self.mcp_url,
                headers=self._headers(include_session=(method != "initialize")),
                json=payload,
                timeout=self.timeout,
            )
        except requests.exceptions.ConnectionError:
            if _retried:
                raise
            # 會話閒置斷線（如 RemoteDisconnected）時自動重置 session 並重試一次
            self.session_id = None
            self._initialized = False
            if method != "initialize":
                self.initialize()
            return self._rpc(method, params, is_notification=is_notification, _retried=True)

        new_sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if new_sid:
            self.session_id = new_sid.strip()

        if is_notification and resp.status_code in (200, 202, 204):
            return {}
        if resp.status_code >= 400:
            raise RuntimeError(f"MCP {method} 失敗 (HTTP {resp.status_code})：{resp.text[:240]}")
        parsed = parse_mcp_response(resp.text, resp.headers.get("Content-Type", ""))
        if "error" in parsed and parsed["error"]:
            raise RuntimeError(f"MCP {method} 錯誤：{str(parsed['error'])[:240]}")
        return parsed

    def initialize(self) -> dict[str, Any]:
        res = self._rpc(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "stock-radar", "version": "1.0.0"},
            },
        )
        self._rpc("notifications/initialized", {}, is_notification=True)
        self._initialized = True
        return res.get("result") or {}

    def ensure_initialized(self) -> None:
        if not self._initialized:
            self.initialize()

    def list_tools(self) -> list[dict[str, Any]]:
        self.ensure_initialized()
        res = self._rpc("tools/list", {})
        result = res.get("result") or {}
        tools = result.get("tools") or []
        return tools if isinstance(tools, list) else []

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        self.ensure_initialized()
        res = self._rpc("tools/call", {"name": name, "arguments": arguments or {}})
        return res.get("result") or {}


def authorize_interactive(
    scopes: str = DEFAULT_SCOPES,
    port: int = 18765,
    token_path: str = DEFAULT_TOKEN_PATH,
    wait_seconds: int = 180,
) -> int:
    """開啟本機臨時回調伺服器與瀏覽器，一鍵完成富途雲端 MCP OAuth 2.1 (PKCE) 唯讀授權"""
    if "trade:write" in scopes:
        print("[WARN] 偵測到包含 trade:write 權限；日常看盤建議僅授權唯讀 quote:read trade:read。")

    captured: dict[str, str] = {}
    done_event = threading.Event()
    expected_state = secrets.token_urlsafe(24)

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            code = (qs.get("code") or [""])[0]
            state = (qs.get("state") or [""])[0]
            err = (qs.get("error") or [""])[0]
            err_desc = (qs.get("error_description") or [""])[0]

            if err:
                captured["error"] = f"{err}: {err_desc}".strip(": ")
                html = "<h2>富途授權未完成</h2><p>可關閉此分頁並返回終端機查看原因。</p>"
                status = 400
            elif not code or state != expected_state:
                captured["error"] = "missing code or state mismatch"
                html = "<h2>授權校驗失敗</h2><p>State 不符或缺少授權碼，請重新執行 --auth。</p>"
                status = 400
            else:
                captured["code"] = code
                html = (
                    "<h2>✅ 富途雲端 MCP 唯讀授權成功！</h2>"
                    "<p>Token 已安全儲存於本機倉庫外目錄，你可以關閉此瀏覽器分頁並返回 Antigravity。</p>"
                )
                status = 200

            body = f"<!doctype html><html><meta charset='utf-8'><body style='font-family:sans-serif;padding:24px'>{html}</body></html>".encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            done_event.set()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    try:
        server = http.server.HTTPServer(("127.0.0.1", port), CallbackHandler)
    except OSError:
        server = http.server.HTTPServer(("127.0.0.1", 0), CallbackHandler)
    actual_port = int(server.server_address[1])
    redirect_uri = f"http://127.0.0.1:{actual_port}/callback"

    meta = discover_oauth_metadata()
    auth_endpoint = str(meta["authorization_endpoint"])
    token_endpoint = str(meta["token_endpoint"])
    reg_endpoint = str(meta["registration_endpoint"])

    print(f"[1/4] 正在向富途 OAuth 動態註冊唯讀客戶端 ({redirect_uri})...")
    client_info = register_dynamic_client(reg_endpoint, redirect_uri)
    client_id = str(client_info["client_id"])

    code_verifier, code_challenge = generate_pkce_pair()
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scopes,
        "state": expected_state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "resource": "https://mcp.futunn.com",
    }
    auth_url = f"{auth_endpoint}?{urllib.parse.urlencode(params)}"

    serve_thread = threading.Thread(target=server.serve_forever, daemon=True)
    serve_thread.start()
    try:
        print(f"\n[2/4] 正在開啟瀏覽器進行富途登入與授權（建議只勾選唯讀權限：{scopes}）...")
        print(f"若瀏覽器未自動彈出，請手動複製此網址開啟：\n{auth_url}\n")
        try:
            webbrowser.open(auth_url)
        except Exception:
            pass
        finished = done_event.wait(timeout=wait_seconds)
    finally:
        server.shutdown()
        server.server_close()

    if not finished:
        print(f"[ERR] 等待瀏覽器回調逾時（{wait_seconds} 秒），請重新執行 --auth。")
        return 1
    if "error" in captured:
        print(f"[ERR] 富途授權失敗：{captured['error']}")
        return 1

    print("[3/4] 正在交換 Access / Refresh Token...")
    form = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": captured["code"],
        "redirect_uri": redirect_uri,
        "code_verifier": code_verifier,
        "resource": "https://mcp.futunn.com",
    }
    resp = requests.post(token_endpoint, data=form, timeout=15)
    if resp.status_code != 200:
        print(f"[ERR] 交換 Token 失敗 (HTTP {resp.status_code})：{resp.text[:240]}")
        return 1
    tok_body = resp.json()
    if not isinstance(tok_body, dict) or not tok_body.get("access_token"):
        print(f"[ERR] Token 回應異常：{str(tok_body)[:240]}")
        return 1

    expires_in = int(tok_body.get("expires_in") or 7200)
    saved = {
        "client_id": client_id,
        "client_secret": tok_body.get("client_secret") or client_info.get("client_secret") or "",
        "token_endpoint": token_endpoint,
        "authorization_endpoint": auth_endpoint,
        "mcp_url": FUTU_MCP_URL,
        "scope": tok_body.get("scope") or scopes,
        "access_token": str(tok_body["access_token"]),
        "refresh_token": str(tok_body.get("refresh_token") or ""),
        "expires_at": time.time() + max(expires_in, 60),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    save_tokens(saved, token_path=token_path)
    print(f"[OK] Token 已安全儲存至倉庫外：{token_path}（授權範圍：{saved['scope']}）")

    print("[4/4] 正在測試連線並列出富途雲端 MCP 可用工具...")
    try:
        tools = FutuMcpClient(token_path=token_path).list_tools()
        names = [str(t.get("name") or "") for t in tools if isinstance(t, dict)]
        print(f"[OK] 成功連通富途雲端 MCP！共偵測到 {len(names)} 個工具。")
        preview = ", ".join(names[:25])
        if preview:
            print(f"前 25 個工具：{preview}")
        if len(names) > 25:
            print(f"…其餘 {len(names) - 25} 個可用 `python futu_mcp_client.py --list-tools` 查看。")
    except Exception as exc:
        print(f"[WARN] Token 已儲存，但列出工具時發生提示：{exc}")
        return 1
    return 0


def _extract_mcp_data(tool_result: dict[str, Any]) -> Any:
    """從富途雲端 MCP tools/call 回傳的 content 陣列解包內層 JSON 並取出 d 欄位"""
    if not isinstance(tool_result, dict):
        return {}
    for item in tool_result.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "text":
            raw_txt = str(item.get("text") or "").strip()
            if not raw_txt:
                return {}
            try:
                obj = json.loads(raw_txt)
            except json.JSONDecodeError:
                return {}
            if isinstance(obj, dict) and "d" in obj:
                return obj["d"]
            return obj
    return {}


def _normalize_futu_code(raw_code: str) -> tuple[str, str]:
    """將富途代碼轉換為專案標準格式，例如 US.SMCI -> ('SMCI', 'US')、HK.00293 -> ('00293.HK', 'HK')"""
    code = str(raw_code or "").strip().upper()
    if "." in code:
        prefix, sym = code.split(".", 1)
        if prefix == "US":
            return sym, "US"
        if prefix == "HK":
            padded = sym.zfill(5) if sym.isdigit() and len(sym) < 5 else sym
            return f"{padded}.HK", "HK"
        return sym, prefix
    if code.isdigit():
        padded = code.zfill(5) if len(code) < 5 else code
        return f"{padded}.HK", "HK"
    return code, "US"


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "":
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _is_sell_side(raw_side: Any) -> bool:
    s = str(raw_side or "").strip().upper()
    return s in ("SELL", "2", "SHORT", "SELL_SHORT") or "SELL" in s


def _classify_order_role(order: dict[str, Any], current_price: float) -> tuple[bool, bool]:
    """判斷賣出掛單屬於止蝕 (SL) 抑或止賺 (TP)"""
    if not _is_sell_side(order.get("side")):
        return False, False
    otype = str(order.get("order_type") or "").strip().upper()
    price = _to_float(order.get("price"), 0.0)
    aux_price = _to_float(order.get("aux_price"), 0.0)
    ref_px = aux_price if aux_price > 0 else price

    is_sl = False
    is_tp = False
    if "STOP" in otype or "IF_TOUCHED" in otype or "MIT" in otype or "LIT" in otype:
        if current_price > 0 and ref_px > 0:
            if ref_px < current_price * 1.005:
                is_sl = True
            else:
                is_tp = True
        else:
            is_sl = True
    elif aux_price > 0 and current_price > 0:
        if aux_price < current_price:
            is_sl = True
        elif aux_price > current_price:
            is_tp = True
    elif price > 0 and current_price > 0:
        if price >= current_price * 1.005:
            is_tp = True
        elif price < current_price * 0.995:
            is_sl = True
    return is_sl, is_tp


def fetch_sanitized_portfolio_snapshot(client: FutuMcpClient | None = None) -> dict[str, Any]:
    """
    透過富途雲端 MCP 唯讀讀取帳戶持倉、資金比例與有效掛單，
    並徹底脫敏：嚴格排除總資產金額、現金金額、股數、市值、戶口 ID 與卡號！
    僅保留百分比 (%)、成本價/現價、止賺止蝕價位狀態與 ETF/非ETF 識別供雲端排雷使用。
    """
    mcp = client or FutuMcpClient()
    accs_d = _extract_mcp_data(mcp.call_tool("account_authorized_trd_accs", {}))
    acc_list = accs_d.get("accounts") if isinstance(accs_d, dict) else (accs_d if isinstance(accs_d, list) else [])

    holdings_raw: list[dict[str, Any]] = []
    orders_by_ticker: dict[str, list[dict[str, Any]]] = {}
    agg_total_assets = 0.0
    agg_cash_avail = 0.0

    for acc in acc_list or []:
        if not isinstance(acc, dict):
            continue
        aid = str(acc.get("account_id_str") or acc.get("account_id") or "").strip()
        if not aid:
            continue
        try:
            pos_d = _extract_mcp_data(mcp.call_tool("account_positions", {"acc_id": aid}))
        except Exception:
            continue
        pos_list = pos_d if isinstance(pos_d, list) else (pos_d.get("positions") or pos_d.get("position_list") or [] if isinstance(pos_d, dict) else [])
        valid_pos = [p for p in pos_list if isinstance(p, dict) and abs(_to_float(p.get("qty"), 0.0)) > 0]
        if not valid_pos:
            continue

        holdings_raw.extend(valid_pos)
        try:
            funds_d = _extract_mcp_data(mcp.call_tool("account_funds", {"acc_id": aid, "currency": "HKD"}))
            if isinstance(funds_d, dict):
                tot = _to_float(funds_d.get("total_assets"), 0.0)
                avail = _to_float(funds_d.get("max_withdrawal"), 0.0)
                if avail <= 0:
                    avail = _to_float(funds_d.get("cash"), 0.0)
                if tot > 0:
                    agg_total_assets += tot
                    agg_cash_avail += max(avail, 0.0)
        except Exception:
            pass

        for mkt in ("US", "HK"):
            try:
                ords_d = _extract_mcp_data(mcp.call_tool("account_orders_active", {"acc_id": aid, "trd_market": mkt}))
                olist = ords_d.get("orders") if isinstance(ords_d, dict) else (ords_d if isinstance(ords_d, list) else [])
                for od in olist or []:
                    if not isinstance(od, dict):
                        continue
                    if not _is_active_order_status(od.get("order_status")):
                        continue
                    tk, _ = _normalize_futu_code(str(od.get("code") or ""))
                    if tk:
                        orders_by_ticker.setdefault(tk, []).append(od)
            except Exception:
                continue

    # 若資金 API 暫未回傳，以持倉總市值作權重分母參考（仍不輸出任何金額）
    sum_mv = sum(abs(_to_float(p.get("market_val"), 0.0)) for p in holdings_raw)
    weight_denom = agg_total_assets if agg_total_assets > 0 else sum_mv
    cash_ratio_pct = round((agg_cash_avail / agg_total_assets) * 100.0, 1) if agg_total_assets > 0 else None

    sanitized_holdings: list[dict[str, Any]] = []
    missing_sl_tickers: list[str] = []
    non_etf_returns: list[dict[str, Any]] = []

    for pos in holdings_raw:
        ticker, market = _normalize_futu_code(str(pos.get("code") or ""))
        name = str(pos.get("stock_name") or "").strip()
        cost_px = _to_float(pos.get("cost_price"), 0.0)
        curr_px = _to_float(pos.get("nominal_price"), 0.0)
        sec_type = str(pos.get("security_type") or "").strip().upper()
        pos_mv = abs(_to_float(pos.get("market_val"), 0.0))
        is_hk = market == "HK"
        # 港股與美股市值幣別不同時，單股權重僅於同一基準 total_assets 下計算；此處保守估算並標示
        pos_currency = str(pos.get("currency") or "").strip().upper()
        mv_hkd = pos_mv * 7.78 if (pos_currency == "USD" or (not pos_currency and not is_hk)) else pos_mv
        weight_pct = round((mv_hkd / weight_denom) * 100.0, 1) if weight_denom > 0 and mv_hkd > 0 else None

        if cost_px > 0 and curr_px > 0:
            pl_ratio_pct = round((curr_px / cost_px - 1.0) * 100.0, 2)
        else:
            raw_pl = _to_float(pos.get("pl_ratio"), 0.0)
            pl_ratio_pct = round(raw_pl * 100.0 if abs(raw_pl) <= 1.5 else raw_pl, 2)

        raw_ords = orders_by_ticker.get(ticker) or []
        has_sl = False
        has_tp = False
        clean_ords: list[dict[str, Any]] = []
        for od in raw_ords:
            sl_flag, tp_flag = _classify_order_role(od, curr_px)
            if sl_flag:
                has_sl = True
            if tp_flag:
                has_tp = True
            clean_ords.append(
                {
                    "side": str(od.get("side") or ""),
                    "order_type": str(od.get("order_type") or ""),
                    "price": round(_to_float(od.get("price"), 0.0), 4) if od.get("price") not in (None, "") else None,
                    "aux_price": round(_to_float(od.get("aux_price"), 0.0), 4) if od.get("aux_price") not in (None, "") else None,
                    "time_in_force": str(od.get("time_in_force") or ""),
                    "session": str(od.get("session") or ""),
                    "order_status": str(od.get("order_status") or ""),
                }
            )

        if not has_sl:
            missing_sl_tickers.append(ticker)

        is_etf = ("ETF" in sec_type) or (ticker in KNOWN_ETFS)
        if not is_etf:
            non_etf_returns.append({"ticker": ticker, "pl_ratio_pct": pl_ratio_pct})

        sanitized_holdings.append(
            {
                "ticker": ticker,
                "name": name,
                "market": market,
                "cost_price": round(cost_px, 4) if cost_px > 0 else None,
                "current_price": round(curr_px, 4) if curr_px > 0 else None,
                "pl_ratio_pct": pl_ratio_pct,
                "weight_pct": weight_pct,
                "has_sl_order": has_sl,
                "has_tp_order": has_tp,
                "active_orders": clean_ords,
            }
        )

    sanitized_holdings.sort(key=lambda x: (x["market"], x["ticker"]))
    lowest_non_etf = min(non_etf_returns, key=lambda x: x["pl_ratio_pct"]) if non_etf_returns else None

    return {
        "updated_at_hk": datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M HKT"),
        "cash_ratio_pct": cash_ratio_pct,
        "holdings_count": len(sanitized_holdings),
        "holdings": sanitized_holdings,
        "lowest_non_etf": lowest_non_etf,
        "sl_coverage_ok": len(missing_sl_tickers) == 0,
        "missing_sl_tickers": missing_sl_tickers,
    }


def show_status(token_path: str = DEFAULT_TOKEN_PATH) -> int:
    tokens = load_tokens(token_path)
    if not tokens.get("access_token"):
        print(f"[STATUS] 尚未授權（找不到有效 Token：{token_path}）")
        print("請執行：python futu_mcp_client.py --auth")
        return 1
    exp = float(tokens.get("expires_at") or 0.0)
    rem_min = int((exp - time.time()) // 60)
    has_refresh = bool(tokens.get("refresh_token"))
    print(f"[STATUS] 富途雲端 MCP 已授權 ✅")
    print(f"  Scope        : {tokens.get('scope') or 'unknown'}")
    print(f"  Access TTL   : {'已過期（將自動續期）' if rem_min <= 0 else f'約剩餘 {rem_min} 分鐘'}")
    print(f"  Refresh Token: {'有（可自動續期）' if has_refresh else '無'}")
    print(f"  Updated At   : {tokens.get('updated_at') or 'unknown'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="富途官方雲端 MCP OAuth 2.1 (PKCE) 唯讀客戶端")
    parser.add_argument("--auth", action="store_true", help="開啟瀏覽器進行一次性唯讀 OAuth 授權")
    parser.add_argument("--scopes", default=DEFAULT_SCOPES, help="授權範圍（預設僅唯讀：quote:read trade:read）")
    parser.add_argument("--port", type=int, default=18765, help="本機 OAuth 回調埠號（預設 18765）")
    parser.add_argument("--status", action="store_true", help="檢查目前富途雲端 MCP 授權與 Token 狀態")
    parser.add_argument("--list-tools", action="store_true", help="列出富途雲端 MCP 所有可用工具名稱")
    parser.add_argument("--snapshot", action="store_true", help="輸出脫敏後之富途持倉／現金%%／止蝕狀態 JSON（無金額股數）")
    args = parser.parse_args(argv)

    if args.auth:
        return authorize_interactive(scopes=args.scopes, port=args.port)
    if args.status:
        return show_status()
    if args.snapshot:
        snap = fetch_sanitized_portfolio_snapshot()
        print(json.dumps(snap, ensure_ascii=False, indent=2))
        return 0
    if args.list_tools:
        tools = FutuMcpClient().list_tools()
        print(f"共 {len(tools)} 個工具：")
        for t in tools:
            name = str(t.get("name") or "")
            desc = str(t.get("description") or "").replace("\n", " ")[:90]
            print(f"  - {name}: {desc}")
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
