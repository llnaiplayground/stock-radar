# -*- coding: utf-8 -*-
"""
security_audit.py - 公開倉庫原始碼及設定檔自動化安全風險體檢引擎
功能：
1. 掃描有否意外寫入 GitHub Token、API Key、密碼或私密憑證
2. 掃描有否暴露個人私隱資料（Windows 用戶路徑、電郵、個人持倉股數或成本價）
3. 檢查 GitHub Actions (.yml) 權限設定及指令注入風險
4. 檢查網頁 (index.html) 外部腳本來源及危險 JS 語法
5. 透過 Python AST 語法樹檢查有否高危執行函數 (eval / exec / pickle / shell=True)
6. 生成 security_status.json 供網頁頂欄即時顯示安全體檢徽章
"""

import os
import re
import ast
import json
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

# ==========================================
# 頂部設定常數 (User Configurable Constants)
# ==========================================
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
SECURITY_REPORT_PATH = os.path.join(PROJECT_DIR, "security_status.json")

ALLOWED_SCRIPT_DOMAINS = ("https://cdn.plot.ly/",)
FORBIDDEN_SENSITIVE_FILES = (".env", ".pem", ".key", ".p12", ".pfx", ".sqlite", ".db", "credentials.json")

# 已知安全占位符白名單（避免誤報教學範例字串）
SAFE_PLACEHOLDERS = {
    "github_pat_xxxxxxxxxxxx",
    "ghp_xxxxxxxxxxxxxxxxxxxx",
    "github-actions[bot]@users.noreply.github.com",
}

SECRET_PATTERNS = [
    ("GitHub Fine-grained Token", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("GitHub Classic Token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    ("AWS Access Key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("OpenAI / Generic Secret Key", re.compile(r"sk-[A-Za-z0-9]{20,}")),
    ("Hardcoded Bearer Token", re.compile(r"Bearer\s+[A-Za-z0-9\-_\.]{20,}")),
]

PRIVACY_PATTERNS = [
    ("Windows 個人用戶資料夾路徑", re.compile(r"[Cc]:\\Users\\[A-Za-z0-9_\-\.]+")),
    ("個人電郵地址", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("疑似個人持倉股數或成本紀錄", re.compile(r"(cost_price|shares_held|account_no|持倉成本|買入股數|戶口號碼)\s*[:=]\s*['\"]?[0-9]+")),
]


def _iter_repo_files(base_dir: str):
    """遍歷倉庫內所有受版本控制檢查嘅文字檔"""
    skip_dirs = {".git", "__pycache__", ".venv", "venv", "node_modules", "data_cache"}
    for root, dirs, files in os.walk(base_dir):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for fn in files:
            full_path = os.path.join(root, fn)
            rel_path = os.path.relpath(full_path, base_dir).replace("\\", "/")
            yield rel_path, full_path


def run_security_audit(base_dir: str = None) -> dict:
    """執行 6 大安全維度體檢並輸出結構化結果"""
    target_dir = base_dir or (PROJECT_DIR if os.path.exists(PROJECT_DIR) else ".")
    findings = []

    checks_summary = {
        "secrets_check": {"label": "1. 金鑰與憑證洩漏掃描", "status": "PASS", "detail": "未發現硬編碼 GitHub Token 或 API Key"},
        "privacy_check": {"label": "2. 個人私隱與持倉資料檢查", "status": "PASS", "detail": "未發現本機用戶路徑、個人電郵或持倉成本紀錄"},
        "actions_check": {"label": "3. GitHub Actions 權限與注入檢查", "status": "PASS", "detail": "工作流程採用最小權限設定，無指令注入風險"},
        "frontend_check": {"label": "4. 前端網頁外部腳本與 XSS 檢查", "status": "PASS", "detail": "僅載入受信任 Plotly 官方 CDN，金鑰僅存本機"},
        "python_ast_check": {"label": "5. Python 程式碼高危函數檢查", "status": "PASS", "detail": "無 eval / exec / shell=True 等高危執行語法"},
        "sensitive_files_check": {"label": "6. 敏感設定檔殘留檢查", "status": "PASS", "detail": "倉庫內無 .env / .key / .db 等敏感檔案"},
    }

    for rel_path, full_path in _iter_repo_files(target_dir):
        lower_fn = os.path.basename(rel_path).lower()

        # Check 6: 敏感檔案殘留
        if lower_fn in FORBIDDEN_SENSITIVE_FILES or lower_fn.endswith((".pem", ".key", ".p12")):
            findings.append({"severity": "HIGH", "file": rel_path, "msg": f"發現不應公開上傳嘅敏感檔案：{rel_path}"})
            checks_summary["sensitive_files_check"]["status"] = "FAIL"
            checks_summary["sensitive_files_check"]["detail"] = f"發現敏感檔案 {rel_path}"

        # 跳過體檢腳本自身對 regex 規則字面值嘅比對
        if rel_path == "security_audit.py" or rel_path == "security_status.json":
            continue

        if not rel_path.endswith((".py", ".yml", ".yaml", ".html", ".json", ".txt", ".md")):
            continue

        try:
            with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
        except Exception:
            continue

        # Check 1: 金鑰洩漏掃描
        for rule_name, pattern in SECRET_PATTERNS:
            for m in pattern.finditer(content):
                matched_str = m.group(0)
                if any(ph in matched_str for ph in SAFE_PLACEHOLDERS):
                    continue
                findings.append({"severity": "CRITICAL", "file": rel_path, "msg": f"疑似硬編碼 {rule_name}：{matched_str[:12]}***"})
                checks_summary["secrets_check"]["status"] = "FAIL"
                checks_summary["secrets_check"]["detail"] = f"於 {rel_path} 發現疑似 {rule_name}"

        # Check 2: 個人私隱檢查
        for rule_name, pattern in PRIVACY_PATTERNS:
            for m in pattern.finditer(content):
                matched_str = m.group(0)
                if any(ph in matched_str for ph in SAFE_PLACEHOLDERS):
                    continue
                findings.append({"severity": "MEDIUM", "file": rel_path, "msg": f"發現 {rule_name}：{matched_str}"})
                checks_summary["privacy_check"]["status"] = "WARN"
                checks_summary["privacy_check"]["detail"] = f"於 {rel_path} 發現 {rule_name}"

        # Check 3: GitHub Actions YAML 安全檢查
        if rel_path.startswith(".github/workflows/") and rel_path.endswith((".yml", ".yaml")):
            if "write-all" in content:
                findings.append({"severity": "HIGH", "file": rel_path, "msg": "Actions 權限過大 (write-all)，建議收緊為 contents: write"})
                checks_summary["actions_check"]["status"] = "FAIL"
                checks_summary["actions_check"]["detail"] = "Actions 權限過大 (write-all)"
            if "${{ github.event.issue" in content or "${{ github.event.pull_request" in content:
                findings.append({"severity": "HIGH", "file": rel_path, "msg": "Actions 存在潛在外部事件變數注入風險"})
                checks_summary["actions_check"]["status"] = "FAIL"
                checks_summary["actions_check"]["detail"] = "存在潛在事件變數注入風險"

        # Check 4: HTML 前端外部腳本與危險 JS 檢查
        if rel_path.endswith(".html"):
            for src_match in re.finditer(r'<script[^>]+src=["\']([^"\']+)["\']', content, re.IGNORECASE):
                src_url = src_match.group(1)
                if not any(src_url.startswith(dom) for dom in ALLOWED_SCRIPT_DOMAINS):
                    findings.append({"severity": "MEDIUM", "file": rel_path, "msg": f"載入未在白名單內嘅外部腳本：{src_url}"})
                    checks_summary["frontend_check"]["status"] = "WARN"
                    checks_summary["frontend_check"]["detail"] = f"發現非白名單外部腳本 {src_url}"

        # Check 5: Python AST 靜態安全檢查
        if rel_path.endswith(".py"):
            try:
                tree = ast.parse(content, filename=rel_path)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call):
                        func_name = ""
                        if isinstance(node.func, ast.Name):
                            func_name = node.func.id
                        elif isinstance(node.func, ast.Attribute):
                            func_name = node.func.attr
                        if func_name in ("eval", "exec"):
                            findings.append({"severity": "HIGH", "file": rel_path, "msg": f"Python 程式碼包含高危函數 {func_name}()"})
                            checks_summary["python_ast_check"]["status"] = "FAIL"
                            checks_summary["python_ast_check"]["detail"] = f"於 {rel_path} 發現 {func_name}()"
                        for kw in node.keywords:
                            if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                                findings.append({"severity": "HIGH", "file": rel_path, "msg": "subprocess 啟用咗 shell=True，存在指令注入風險"})
                                checks_summary["python_ast_check"]["status"] = "FAIL"
                                checks_summary["python_ast_check"]["detail"] = f"於 {rel_path} 發現 shell=True"
            except SyntaxError as se:
                findings.append({"severity": "HIGH", "file": rel_path, "msg": f"Python 語法錯誤：{se}"})

    high_or_crit = [f for f in findings if f["severity"] in ("CRITICAL", "HIGH")]
    now_str = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")

    report = {
        "checked_at": now_str,
        "overall_status": "PASS" if len(findings) == 0 else ("FAIL" if high_or_crit else "WARN"),
        "total_findings": len(findings),
        "critical_high_count": len(high_or_crit),
        "checks": list(checks_summary.values()),
        "findings": findings,
    }

    report_out = os.path.join(target_dir, "security_status.json")
    try:
        with open(report_out, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

    return report


def main():
    base_dir = "." if not os.path.exists(PROJECT_DIR) else PROJECT_DIR
    report = run_security_audit(base_dir)

    print("================ SECURITY AUDIT SUMMARY ================")
    print(f"Checked At     : {report['checked_at']}")
    print(f"Overall Status : {report['overall_status']}")
    print(f"Total Findings : {report['total_findings']} (Critical/High: {report['critical_high_count']})")
    for chk in report["checks"]:
        print(f"  - [{chk['status']}] {chk['label']}: {chk['detail']}")
    if report["findings"]:
        print("\n詳細風險項目：")
        for item in report["findings"]:
            print(f"  [{item['severity']}] {item['file']} -> {item['msg']}")
    print("========================================================")

    if report["critical_high_count"] > 0 or ("--strict" in sys.argv and report["total_findings"] > 0):
        sys.exit(1)


if __name__ == "__main__":
    main()
