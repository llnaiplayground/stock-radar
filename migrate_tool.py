# -*- coding: utf-8 -*-
"""
migrate_tool.py - Stock-Radar PBKDF2 + HMAC-SHA256 跨電腦加密遷移 ＆ CONFIRM 鎖定離場清理工具
功能（0 外部加密套件依賴，原生 Python 3.14 直接運行）：
1. --export        : 將倉庫外 %LOCALAPPDATA%/stock-radar/ 私密憑證、資產狀態與歷史歸檔以 PBKDF2+HMAC-SHA256 (EtM) 加密打包成單一 .enc 檔。
2. --import-file   : 於新電腦驗簽解密還原私密設定與歸檔，並自動註冊 Windows 背景排程（StockRadar_*）。
3. --offboard      : 徹底清除公司電腦本機私密檔案、移除 6 項 StockRadar 背景排程與監控視窗（必須手動輸入 CONFIRM 先會執行，支援 --dry-run 預覽）。
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import shutil
import struct
import subprocess
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from grok_bridge import (  # noqa: E402
    LOCAL_APPDATA_DIR,
    install_windows_schedules,
    print_bridge_status,
    uninstall_windows_schedules,
)

HK_TZ = ZoneInfo("Asia/Hong_Kong")
BACKUP_KDF_ITERATIONS = 200_000
MIN_BACKUP_PASSWORD_LEN = 8
ALLOWED_BACKUP_EXTS = (".json", ".jsonl")

REMOTE_REVOCATION_CHECKLIST = [
    "1. GitHub Fine-grained PAT (Contents & Actions): 到 GitHub Settings -> Developer settings -> Personal access tokens -> Fine-grained tokens 吊銷舊公司機 Token（私人電腦另發新 Token）。",
    "2. GitHub Classic Gist PAT (gist 權限): 到 Personal access tokens (classic) 吊銷或重新生成，私人電腦跑一次 grok_bridge.py --setup-gist 或填入新 Token。",
    "3. Grok Bot Webhook Secret: 如需徹底更換，於 Grok Routine 設定重新生成 Webhook Secret 並更新私人電腦 secrets.json。",
    "4. Telegram Bot Token (選填): 如有需要可於 Telegram 搵 BotFather 執行 /revoke 更換 Bot Token。",
]


def derive_backup_keys(password: str, salt: bytes, iterations: int = BACKUP_KDF_ITERATIONS) -> tuple[bytes, bytes]:
    """透過 PBKDF2-HMAC-SHA256 由用戶密碼推導獨立的 256-bit 加密金鑰 (enc_key) 與驗簽金鑰 (mac_key)"""
    master = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, dklen=64)
    return master[:32], master[32:]


def _xor_keystream(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    """以 HMAC-SHA256(enc_key, nonce || counter) 產生密鑰流並進行 CTR 異或加解密"""
    out = bytearray(len(data))
    offset = 0
    counter = 0
    total = len(data)
    while offset < total:
        block = hmac.new(enc_key, nonce + struct.pack(">Q", counter), hashlib.sha256).digest()
        take = min(32, total - offset)
        for i in range(take):
            out[offset + i] = data[offset + i] ^ block[i]
        offset += take
        counter += 1
    return bytes(out)


def _compute_auth_tag(mac_key: bytes, salt: bytes, nonce: bytes, ciphertext: bytes) -> bytes:
    """計算 Encrypt-then-MAC 認證標籤，防止任何竄改或錯密碼解密"""
    return hmac.new(mac_key, b"SR_BACKUP_V1" + salt + nonce + ciphertext, hashlib.sha256).digest()


def _default_backup_out_path(appdata_dir: str = LOCAL_APPDATA_DIR) -> str:
    parent = os.path.dirname(os.path.abspath(appdata_dir))
    return os.path.join(parent, "stock_radar_backup.enc")


def export_encrypted_bundle(
    password: str,
    out_path: str | None = None,
    appdata_dir: str = LOCAL_APPDATA_DIR,
) -> dict:
    """將本機倉庫外私密目錄內的 .json / .jsonl 打包並以 PBKDF2 + HMAC-SHA256 (EtM) 認證加密輸出"""
    if len(password or "") < MIN_BACKUP_PASSWORD_LEN:
        raise ValueError(f"加密密碼長度最少需 {MIN_BACKUP_PASSWORD_LEN} 個字元。")
    if not appdata_dir or not os.path.isdir(appdata_dir):
        raise FileNotFoundError(f"找不到本機私密資料夾：{appdata_dir}")

    files_payload: dict[str, str] = {}
    for fn in sorted(os.listdir(appdata_dir)):
        if not fn.endswith(ALLOWED_BACKUP_EXTS):
            continue
        full_p = os.path.join(appdata_dir, fn)
        if os.path.isfile(full_p):
            with open(full_p, "r", encoding="utf-8") as f:
                files_payload[fn] = f.read()

    if not files_payload:
        raise ValueError("本機私密資料夾內無可打包的設定或歸檔檔案。")

    raw_bytes = json.dumps(
        {
            "created_at": datetime.now(HK_TZ).strftime("%Y-%m-%d %H:%M:%S HKT"),
            "files": files_payload,
        },
        ensure_ascii=False,
    ).encode("utf-8")

    salt = os.urandom(16)
    nonce = os.urandom(16)
    enc_key, mac_key = derive_backup_keys(password, salt)
    ct = _xor_keystream(enc_key, nonce, raw_bytes)
    tag = _compute_auth_tag(mac_key, salt, nonce, ct)

    envelope = {
        "v": 1,
        "alg": f"PBKDF2-HMAC-SHA256-{BACKUP_KDF_ITERATIONS // 1000}k+EtM",
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "tag": base64.b64encode(tag).decode("ascii"),
        "ct": base64.b64encode(ct).decode("ascii"),
    }

    target_path = out_path or _default_backup_out_path(appdata_dir)
    os.makedirs(os.path.dirname(os.path.abspath(target_path)), exist_ok=True)
    with open(target_path, "w", encoding="utf-8") as f:
        json.dump(envelope, f, ensure_ascii=False, indent=2)

    return {
        "ok": True,
        "out_path": target_path,
        "file_count": len(files_payload),
        "files": sorted(files_payload.keys()),
    }


def _is_safe_single_filename(name: str) -> bool:
    return (
        bool(name)
        and os.path.basename(name) == name
        and ".." not in name
        and "/" not in name
        and "\\" not in name
        and name.endswith(ALLOWED_BACKUP_EXTS)
    )


def import_encrypted_bundle(
    in_path: str,
    password: str,
    appdata_dir: str = LOCAL_APPDATA_DIR,
    install_schedules: bool = True,
    python_exe: str | None = None,
) -> dict:
    """解密 .enc 遷移包並還原至 %LOCALAPPDATA%/stock-radar/，選擇性自動註冊 Windows 排程"""
    if not in_path or not os.path.isfile(in_path):
        raise FileNotFoundError(f"找不到加密遷移包：{in_path}")

    with open(in_path, "r", encoding="utf-8") as f:
        envelope = json.load(f)

    salt = base64.b64decode(envelope["salt"])
    nonce = base64.b64decode(envelope["nonce"])
    actual_tag = base64.b64decode(envelope["tag"])
    ct = base64.b64decode(envelope["ct"])
    enc_key, mac_key = derive_backup_keys(password or "", salt)
    expected_tag = _compute_auth_tag(mac_key, salt, nonce, ct)
    if not hmac.compare_digest(expected_tag, actual_tag):
        raise ValueError("密碼錯誤或加密遷移包已損毀")
    plain = _xor_keystream(enc_key, nonce, ct)
    payload = json.loads(plain.decode("utf-8"))

    files_map = payload.get("files")
    if not isinstance(files_map, dict) or not files_map:
        raise ValueError("遷移包格式異常：缺少 files 內容。")

    os.makedirs(appdata_dir, exist_ok=True)
    restored: list[str] = []
    for fn, content in sorted(files_map.items()):
        if not _is_safe_single_filename(str(fn)) or not isinstance(content, str):
            raise ValueError(f"遷移包內含不安全檔名：{fn}")
        dest = os.path.join(appdata_dir, fn)
        with open(dest, "w", encoding="utf-8") as wf:
            wf.write(content)
        restored.append(fn)

    sched_res = install_windows_schedules(python_exe=python_exe) if install_schedules else {"ok": True, "skipped": True}
    return {
        "ok": True,
        "created_at": payload.get("created_at", ""),
        "appdata_dir": appdata_dir,
        "restored_files": restored,
        "schedules": sched_res,
    }


def secure_wipe_file(path: str) -> bool:
    """先以隨機位元組及零位元組覆寫檔案內容，再永久刪除（不經資源回收桶）"""
    if not path or not os.path.isfile(path):
        return False
    size = os.path.getsize(path)
    write_len = max(size, 1)
    try:
        with open(path, "r+b") as f:
            f.seek(0)
            f.write(os.urandom(write_len))
            f.flush()
            os.fsync(f.fileno())
            f.seek(0)
            f.write(b"\x00" * write_len)
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        pass
    os.remove(path)
    return True


def _close_stock_radar_monitor_windows() -> list[str]:
    """安全關閉本機背景監控視窗（使用參數陣列呼叫 taskkill，絕不使用 shell=True）"""
    closed: list[str] = []
    if os.name != "nt":
        return closed
    for title_pat in ("Stock-Radar Holdings Monitor*", "Stock-Radar US Open Hunter*"):
        proc = subprocess.run(
            ["taskkill", "/FI", f"WINDOWTITLE eq {title_pat}", "/F"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            closed.append(title_pat)
    return closed


def offboard_this_pc(
    appdata_dir: str = LOCAL_APPDATA_DIR,
    workspace_dir: str = PROJECT_DIR,
    desktop_launcher_paths: list[str] | None = None,
    dry_run: bool = False,
    skip_system_calls: bool = False,
) -> dict:
    """
    安全離場清理（嚴格限縮於 Stock-Radar 本機私密資料與專屬排程）：
    1. 移除 6 項 StockRadar_* Windows 背景排程並關閉監控視窗
    2. 覆寫並永久刪除 %LOCALAPPDATA%/stock-radar/ 內所有金鑰、持倉狀態及歷史歸檔
    3. 清除專案目錄內未追蹤本機暫存（local_brief.txt、scan_cache.json）與桌面捷徑
    """
    appdata_targets: list[str] = []
    if appdata_dir and os.path.isdir(appdata_dir):
        for root, _, files in os.walk(appdata_dir):
            for fn in sorted(files):
                appdata_targets.append(os.path.join(root, fn))

    cache_targets = [
        p for p in (
            os.path.join(workspace_dir, "local_brief.txt"),
            os.path.join(workspace_dir, "scan_cache.json"),
        )
        if workspace_dir and os.path.isfile(p)
    ]

    if desktop_launcher_paths is None:
        default_desktop_bat = os.path.join(os.path.expanduser("~"), "Desktop", "start_stock_radar.bat")
        launcher_targets = [default_desktop_bat] if os.path.isfile(default_desktop_bat) else []
    else:
        launcher_targets = [p for p in desktop_launcher_paths if p and os.path.isfile(p)]

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "appdata_files": [os.path.basename(p) for p in appdata_targets],
            "workspace_cache_files": [os.path.basename(p) for p in cache_targets],
            "desktop_launchers": launcher_targets,
            "revocation_checklist": list(REMOTE_REVOCATION_CHECKLIST),
        }

    closed_windows: list[str] = []
    sched_res: dict = {"ok": True, "removed": []}
    if not skip_system_calls:
        closed_windows = _close_stock_radar_monitor_windows()
        sched_res = uninstall_windows_schedules()

    wiped_appdata: list[str] = []
    for fp in appdata_targets:
        if secure_wipe_file(fp):
            wiped_appdata.append(os.path.basename(fp))
    if appdata_dir and os.path.isdir(appdata_dir):
        shutil.rmtree(appdata_dir, ignore_errors=True)

    wiped_cache: list[str] = []
    for cp in cache_targets:
        if secure_wipe_file(cp):
            wiped_cache.append(os.path.basename(cp))

    removed_launchers: list[str] = []
    for lp in launcher_targets:
        if secure_wipe_file(lp):
            removed_launchers.append(lp)

    return {
        "ok": True,
        "dry_run": False,
        "closed_windows": closed_windows,
        "removed_schedules": sched_res.get("removed", []),
        "wiped_appdata_files": wiped_appdata,
        "wiped_cache_files": wiped_cache,
        "removed_launchers": removed_launchers,
        "revocation_checklist": list(REMOTE_REVOCATION_CHECKLIST),
    }


def _prompt_export_password(cli_password: str | None) -> str:
    if cli_password is not None:
        return cli_password
    p1 = getpass.getpass("請輸入自設遷移包加密密碼（最少 8 位）：")
    p2 = getpass.getpass("請再次輸入同一密碼以確認：")
    if p1 != p2:
        raise ValueError("兩次輸入的密碼不一致，已取消打包。")
    return p1


def _print_revocation_checklist() -> None:
    print("\n=== 30 秒遠端斷開舊電腦權限核對表（請於私人電腦或手機執行） ===")
    for item in REMOTE_REVOCATION_CHECKLIST:
        print(f"  {item}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stock-Radar 跨電腦加密遷移 ＆ 安全離場清理工具")
    parser.add_argument("--export", action="store_true", help="加密匯出本機私密設定與歷史歸檔為 .enc 檔案")
    parser.add_argument("--out", type=str, default="", help="指定匯出 .enc 檔案路徑（預設存於專案倉庫外的 %%LOCALAPPDATA%%）")
    parser.add_argument("--import-file", type=str, default="", help="從 .enc 加密遷移包還原至新電腦")
    parser.add_argument("--no-schedule", action="store_true", help="配合 --import-file：僅還原檔案，暫不註冊 Windows 排程")
    parser.add_argument("--password", type=str, default=None, help="命令列密碼（僅供自動化測試使用，日常請互動輸入）")
    parser.add_argument("--offboard", action="store_true", help="安全離場模式：清除公司機本機金鑰、歸檔及 StockRadar 排程")
    parser.add_argument("--dry-run", action="store_true", help="配合 --offboard：僅預覽將會清除的項目，不作任何刪除")
    args = parser.parse_args(argv)

    if args.export:
        try:
            pwd = _prompt_export_password(args.password)
            res = export_encrypted_bundle(pwd, out_path=args.out or None)
            print(f"[OK] 已透過 PBKDF2+HMAC-SHA256 (0外部套件依賴) 加密匯出 {res['file_count']} 個檔案至：{res['out_path']}")
            print(f"包含檔案：{', '.join(res['files'])}")
            return 0
        except Exception as exc:
            print(f"[ERROR] 加密匯出失敗：{exc}")
            return 1

    if args.import_file:
        try:
            pwd = args.password if args.password is not None else getpass.getpass("請輸入遷移包解密密碼：")
            res = import_encrypted_bundle(
                args.import_file,
                pwd,
                install_schedules=not args.no_schedule,
            )
            print(f"[OK] 已成功還原 {len(res['restored_files'])} 個私密檔案（備份於 {res['created_at']}）")
            if not args.no_schedule:
                print(f"[OK] Windows 背景排程註冊狀態：{res['schedules']}")
            print_bridge_status()
            return 0
        except Exception as exc:
            print(f"[ERROR] 解密還原失敗：{exc}")
            return 1

    if args.offboard:
        if args.dry_run:
            preview = offboard_this_pc(dry_run=True)
            print("[DRY-RUN] 以下項目將於正式離場清理時移除（本次預覽未刪除任何檔案）：")
            print(f"  - 私密憑證與歸檔 ({len(preview['appdata_files'])} 個)：{preview['appdata_files']}")
            print(f"  - 本機行情暫存 ({len(preview['workspace_cache_files'])} 個)：{preview['workspace_cache_files']}")
            print(f"  - 桌面捷徑：{preview['desktop_launchers'] or '無'}")
            print("  - Windows 排程：6 項 StockRadar_* 背景任務")
            return 0

        print("\n[WARNING] 即將永久覆寫並刪除本機 %LOCALAPPDATA%\\stock-radar\\ 所有憑證與歷史歸檔，並移除 6 項 StockRadar 背景排程！")
        print("（GitHub 公開倉庫程式碼與 trades_ledger.csv 不會被刪除；請確認已完成遷移或準備好改用新電腦。）")
        confirm = input("如確定執行永久清理，請親手輸入全大寫 CONFIRM 並按 Enter（輸入其他任何字元即取消）：").strip()
        if confirm != "CONFIRM":
            print("[ABORT] 未輸入 CONFIRM，已取消清理，所有檔案與排程維持不變。")
            return 1

        res = offboard_this_pc(dry_run=False)
        print(f"[OK] 已移除背景排程：{res['removed_schedules']}")
        print(f"[OK] 已覆寫並永久刪除私密檔案：{res['wiped_appdata_files']}")
        if res["wiped_cache_files"]:
            print(f"[OK] 已清除本機暫存：{res['wiped_cache_files']}")
        if res["removed_launchers"]:
            print(f"[OK] 已移除桌面捷徑：{res['removed_launchers']}")
        _print_revocation_checklist()
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
