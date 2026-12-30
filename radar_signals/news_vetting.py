# -*- coding: utf-8 -*-
"""
radar_signals/news_vetting.py
公開網頁開市前 Top 16（美股前 10 ＋ 港股前 6）Gemini 聯網新聞排雷 ＋ 免費 0 成本 SEC 官方配股檔案保險層

設計重點：
1. 第一層（HK$0 永久免費保險）：檢查美股近 21 日有否提交實質公開增發／配股檔案（SEC 424B5 / 424B4 / 424B1 / 424B3），
   剔除純債券發行（notes / debentures），命中即強制標註 RED「🚨 排雷紅牌(配股)」。
2. 第二層（低成本防刷爆）：每日開市前將未命中 6 小時快取之 Top 16 熱門候選（美股前 10 ＋ 港股前 6，自動跳過橫線鎖價／低 ATR 併購股與港股妖股急插／極端高波幅股）
   合併為「單一 1 次」Gemini 聯網搜尋請求（直扣 Google AI Studio Prepay 額度，0 Grok Token），
   輸出精簡中文結論（CLEAR / WARN / RED）並將快取隨 scan_cache.json 跨執行持久化。
3. 安全降級：任何網路錯誤、無 Key、香港 IP 400 或 429 均安全靜默降級（SEC 層仍獨立運作），
   絕不中斷主掃描流程，亦絕不於日誌或公開網頁洩漏任何金鑰。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import requests

from analyzer import estimate_atr14_pct_from_chart_bars
from radar_signals.sec_form4 import _sec_headers

HK_TZ = ZoneInfo("Asia/Hong_Kong")
US_TZ = ZoneInfo("America/New_York")

OFFERING_FORMS = frozenset({"424B5", "424B4", "424B1", "424B3"})
BOND_SKIP_KEYWORDS = ("notes", "debentures", "subordinated debt", "senior debt", "medium-term note")
SEC_LOOKBACK_DAYS = 21
SEC_CACHE_TTL_SECONDS = 18 * 3600
GEMINI_CACHE_TTL_SECONDS = 18 * 3600
ITEM_ATTACH_MAX_AGE_SECONDS = 24 * 3600
DEFAULT_WEB_VET_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-4-hydrogen",
)


def _default_sec_offering_cache_path() -> str:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return os.path.join(base, "stock-radar", "sec_offering_cache.json")


def _norm_ticker(sym: str) -> str:
    s = str(sym or "").strip().upper()
    if s.endswith(".HK"):
        core = s[:-3].lstrip("0") or "0"
        return f"{core.zfill(4)}.HK"
    return s


def is_news_red_minefield(item: dict[str, Any]) -> bool:
    """判斷個股是否命中新聞排雷紅牌（配股／破發／重大利空）"""
    nv = item.get("news_vetting")
    return isinstance(nv, dict) and str(nv.get("status") or "").upper() == "RED"


def make_news_badge(status: str, reason_tag: str = "") -> str:
    st = str(status or "").upper()
    tag = str(reason_tag or "").upper()
    if st == "RED":
        if "OFFERING" in tag or "DILUT" in tag or "配股" in tag:
            return "🚨 排雷紅牌(配股)"
        if "BUYOUT" in tag or "ACQUIS" in tag or "收購" in tag:
            return "🚨 排雷紅牌(收購鎖價)"
        return "🚨 排雷紅牌(勿買)"
    if st == "WARN":
        if "INSIDER" in tag or "減持" in tag:
            return "⚠️ 須留意(減持)"
        if "EARN" in tag or "財報" in tag:
            return "⚠️ 須留意(財報)"
        return "⚠️ 新聞須留意"
    return "✅ 新聞乾淨"


def format_news_vetting_digest_note(item: dict[str, Any]) -> str:
    """供 ai_digest.txt 第 3 / 4 區附註新聞排雷短句"""
    nv = item.get("news_vetting")
    if not isinstance(nv, dict) or not nv.get("status"):
        return ""
    badge = str(nv.get("badge") or make_news_badge(str(nv.get("status") or ""), str(nv.get("reason_tag") or "")))
    summary = str(nv.get("summary") or "").strip()
    if summary:
        return f"\n   [新聞排雷] {badge}：{summary}"
    return f"\n   [新聞排雷] {badge}"


def detect_recent_equity_offering(
    recent_filings: dict[str, Any],
    cutoff_str: str,
) -> dict[str, Any] | None:
    """從 SEC submissions filings.recent 檢查近 N 日是否有實質公開增發／配股申報"""
    if not isinstance(recent_filings, dict):
        return None
    forms = recent_filings.get("form") or []
    f_dates = recent_filings.get("filingDate") or []
    descs = recent_filings.get("primaryDocDescription") or []
    docs = recent_filings.get("primaryDocument") or []

    for idx, form_raw in enumerate(forms):
        f_date = str(f_dates[idx] if idx < len(f_dates) else "").strip()
        if f_date and f_date < cutoff_str:
            break
        form_u = str(form_raw or "").strip().upper()
        if form_u not in OFFERING_FORMS:
            continue
        desc_txt = str(descs[idx] if idx < len(descs) else "").strip()
        doc_txt = str(docs[idx] if idx < len(docs) else "").strip()
        combined_low = f"{desc_txt} {doc_txt}".lower()
        if any(kw in combined_low for kw in BOND_SKIP_KEYWORDS):
            continue
        return {"form": form_u, "filing_date": f_date, "description": desc_txt or form_u}
    return None


def fetch_us_sec_offering_flags(
    tickers: list[str],
    lookback_days: int = SEC_LOOKBACK_DAYS,
    cache_path: str | None = None,
    now_dt: datetime | None = None,
) -> dict[str, dict[str, Any] | None]:
    """免 API Key 檢查美股近 21 日是否有 SEC 424B5 等配股增發檔案（內建 18h 快取與節流）"""
    clean_tks: list[str] = []
    for t in tickers:
        s = _norm_ticker(t)
        if s and not s.endswith(".HK") and s not in clean_tks:
            clean_tks.append(s)
    if not clean_tks:
        return {}

    c_path = cache_path if cache_path is not None else _default_sec_offering_cache_path()
    cache: dict[str, Any] = {"cik_map": {}, "cik_updated_ts": 0, "items": {}}
    if c_path and os.path.exists(c_path):
        try:
            with open(c_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                cache.update(loaded)
        except Exception:
            pass

    now_ts = time.time()
    ref_dt = now_dt or datetime.now(US_TZ)
    cutoff_str = (ref_dt - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    today_str = ref_dt.strftime("%Y-%m-%d")

    session = requests.Session()
    session.headers.update(_sec_headers())

    cik_map: dict[str, int] = {}
    for k, v in (cache.get("cik_map") or {}).items():
        try:
            cik_map[str(k).upper()] = int(v)
        except (TypeError, ValueError):
            continue

    if not cik_map or (now_ts - float(cache.get("cik_updated_ts") or 0)) > 7 * 86400:
        try:
            r = session.get("https://www.sec.gov/files/company_tickers.json", timeout=12)
            if r.status_code == 200:
                for entry in r.json().values():
                    tk_s = str(entry.get("ticker") or "").upper().strip()
                    if tk_s:
                        cik_map[tk_s] = int(entry["cik_str"])
                cache["cik_map"] = cik_map
                cache["cik_updated_ts"] = now_ts
        except Exception:
            pass

    def _get_cik(sym: str) -> int | None:
        return cik_map.get(sym) or cik_map.get(sym.replace("-", ".")) or cik_map.get(sym.replace(".", "-"))

    items_cache: dict[str, Any] = cache.setdefault("items", {})
    results: dict[str, dict[str, Any] | None] = {}
    cache_dirty = False

    for sym in clean_tks:
        cached_entry = items_cache.get(sym)
        if (
            isinstance(cached_entry, dict)
            and cached_entry.get("as_of") == today_str
            and (now_ts - float(cached_entry.get("ts") or 0)) < SEC_CACHE_TTL_SECONDS
        ):
            results[sym] = cached_entry.get("flag")
            continue

        cik = _get_cik(sym)
        if not cik:
            results[sym] = None
            continue

        flag: dict[str, Any] | None = None
        try:
            time.sleep(0.14)
            sub_r = session.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", timeout=12)
            if sub_r.status_code == 200:
                rec = sub_r.json().get("filings", {}).get("recent", {})
                flag = detect_recent_equity_offering(rec, cutoff_str)
            items_cache[sym] = {"as_of": today_str, "ts": now_ts, "flag": flag}
            cache_dirty = True
        except Exception:
            flag = None
        results[sym] = flag

    if cache_dirty and c_path:
        try:
            os.makedirs(os.path.dirname(c_path), exist_ok=True)
            with open(c_path, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
        except Exception:
            pass
    return results


def parse_gemini_news_vetting_json(raw_text: str) -> list[dict[str, str]]:
    """從 Gemini 回覆中穩健解析 JSON 陣列（相容 ```json 圍欄與前後雜訊文字）"""
    txt = str(raw_text or "").strip()
    if not txt:
        return []
    m_fence = re.search(r"```(?:json)?\s*(\[.*?\])\s*```", txt, flags=re.DOTALL | re.IGNORECASE)
    json_str = m_fence.group(1).strip() if m_fence else ""
    if not json_str:
        m_arr = re.search(r"(\[\s*\{.*\}\s*\])", txt, flags=re.DOTALL)
        json_str = m_arr.group(1).strip() if m_arr else txt
    try:
        parsed = json.loads(json_str)
    except Exception:
        return []
    if not isinstance(parsed, list):
        return []

    out: list[dict[str, str]] = []
    for row in parsed:
        if not isinstance(row, dict):
            continue
        tk = _norm_ticker(str(row.get("ticker") or ""))
        if not tk:
            continue
        st = str(row.get("status") or "CLEAR").strip().upper()
        if st not in ("CLEAR", "WARN", "RED"):
            if any(k in st for k in ("RED", "VETO", "OFFERING", "紅牌")):
                st = "RED"
            elif any(k in st for k in ("WARN", "CAUTION", "黃牌", "留意")):
                st = "WARN"
            else:
                st = "CLEAR"
        tag = str(row.get("reason_tag") or "").strip().upper()[:24]
        summary = str(row.get("summary") or "").strip().replace("\n", " ")[:75]
        out.append({"ticker": tk, "status": st, "reason_tag": tag, "summary": summary})
    return out


def fetch_gemini_news_vetting_batch(
    candidates: list[dict[str, str]],
    now_dt: datetime | None = None,
    api_key: str | None = None,
    timeout: int = 90,
) -> dict[str, dict[str, Any]]:
    """
    將最多 6 隻熱門候選合併成單一 1 次 Gemini Google Search 聯網排雷請求。
    失敗／無金鑰／IP 受限／429 均安全回傳 {} 降級，絕不拋出例外。
    """
    if not candidates:
        return {}

    try:
        import gemini_advisor as ga  # noqa: PLC0415
        from hk_intraday_radar import _load_local_secret  # noqa: PLC0415
    except Exception:
        return {}

    key = (api_key if api_key is not None else _load_local_secret("GEMINI_API_KEY")).strip()
    if not key:
        return {}

    ref_dt = now_dt or datetime.now(HK_TZ)
    checked_hk = ref_dt.strftime("%Y-%m-%d %H:%M HKT")
    today_s = ref_dt.strftime("%Y-%m-%d")

    lines = [
        f"你係 Stock-Radar 公開網頁新聞排雷員（今日日期：{today_s}）。",
        "請用 Google Search 逐一核查以下股票近 21 日有否重大利空或需要注意之消息：",
        "- RED（紅牌勿買）：公開配股增發／折讓抽水／配股破發、已宣布現金收購／私有化鎖價（上方空間封死）、盈警／大幅下調指引、監管立案／詐欺、臨床嚴重失敗、重大訴訟或剛發布大幅不如預期財報。",
        "- WARN（黃牌留意）：CEO／高層近期巨額減持、臨近高風險催化劑、大行下調評級、關稅或成本逆風、高位解禁。",
        "- CLEAR（新聞乾淨）：無上述明顯地雷（可簡述大行上調目標、納入指數或基本面中性偏正面）。",
        "請嚴格只回傳 JSON 陣列（繁體中文、每隻 summary <= 40 字、客觀陳述事實、絕不編造金額）：",
        '[{"ticker":"SYM","status":"CLEAR|WARN|RED","reason_tag":"OFFERING|BUYOUT|INSIDER_SELL|EARNINGS|DOWNGRADE|LEGAL|NEWS_CLEAR","summary":"一句重點事實"}]',
        "",
        "待排雷股票：",
    ]
    for c in candidates:
        tk = _norm_ticker(c.get("ticker", ""))
        nm = str(c.get("name") or tk).strip()[:30]
        mkt = "港股" if tk.endswith(".HK") else "美股"
        lines.append(f"- {tk} ({nm}, {mkt})")
    prompt = "\n".join(lines)

    primary_mdl = (_load_local_secret("GEMINI_WEB_VET_MODEL") or DEFAULT_WEB_VET_MODELS[0]).strip()
    ordered_models = list(dict.fromkeys([primary_mdl, *DEFAULT_WEB_VET_MODELS]))

    last_res: dict[str, Any] = {}
    for mdl in ordered_models:
        res = ga.generate_with_gemini(
            prompt=prompt,
            system_instruction="嚴格按要求輸出合法 JSON 陣列，客觀簡潔，切勿加入投資回報保證。",
            enable_search=True,
            model=mdl,
            endpoint_type="genai_dev",
            api_key=key,
            temperature=0.1,
            thinking_budget=0 if "flash-lite" in mdl else 1024,
            timeout=timeout,
        )
        last_res = res
        if res.get("ok"):
            try:
                ga.record_gemini_usage_cost(
                    model=mdl,
                    usage=res.get("usage") or {},
                    search_queries=len(res.get("search_queries") or []),
                    caller="news_vet",
                    now_dt=ref_dt,
                )
            except Exception:
                pass
            break
        if res.get("status_code") == 402:
            try:
                ga.notify_gemini_402_if_needed(
                    source="網頁新聞排雷",
                    error_msg=str(res.get("error") or ""),
                    now_dt=ref_dt,
                )
            except Exception:
                pass
            break
        if res.get("status_code") != 404:
            break

    if not last_res.get("ok"):
        status_c = last_res.get("status_code", 0)
        print(f"[INFO] 網頁新聞排雷 Gemini 暫未啟用／降級 (HTTP {status_c})，保留 SEC 免費層運作。")
        return {}

    parsed_rows = parse_gemini_news_vetting_json(str(last_res.get("text") or ""))
    out: dict[str, dict[str, Any]] = {}
    for row in parsed_rows:
        tk = row["ticker"]
        st = row["status"]
        tag = row["reason_tag"]
        out[tk] = {
            "status": st,
            "badge": make_news_badge(st, tag),
            "summary": row["summary"],
            "reason_tag": tag,
            "source": "GEMINI_SEARCH",
            "checked_at_hk": checked_hk,
        }
    return out


def merge_sec_and_gemini_vetting(
    ticker: str,
    sec_flag: dict[str, Any] | None,
    gemini_entry: dict[str, Any] | None,
    checked_at_hk: str,
) -> dict[str, Any] | None:
    """合併 SEC 官方配股保險與 Gemini 聯網結論（SEC 命中近 21 日配股強制覆寫為 RED）"""
    if sec_flag:
        f_date = str(sec_flag.get("filing_date") or "").strip()
        form = str(sec_flag.get("form") or "424B5").strip()
        sec_msg = f"SEC 近 21 日有 {form} 公開增發／配股申報（{f_date}）"
        if gemini_entry:
            g_sum = str(gemini_entry.get("summary") or "").strip()
            summary = f"{sec_msg}；{g_sum}"[:90] if (g_sum and "配股" not in g_sum and "增發" not in g_sum and "offering" not in g_sum.lower()) else (g_sum or sec_msg)
            return {
                "status": "RED",
                "badge": make_news_badge("RED", "OFFERING"),
                "summary": summary,
                "reason_tag": "OFFERING",
                "source": "SEC+GEMINI",
                "checked_at_hk": str(gemini_entry.get("checked_at_hk") or checked_at_hk),
            }
        return {
            "status": "RED",
            "badge": make_news_badge("RED", "OFFERING"),
            "summary": sec_msg,
            "reason_tag": "OFFERING",
            "source": "SEC_OFFERING",
            "checked_at_hk": checked_at_hk,
        }
    if gemini_entry:
        return dict(gemini_entry)
    return None


def _is_buyout_flatline(it: dict[str, Any]) -> bool:
    b_mid = float(it.get("boll_mid") or 0.0)
    b_up = float(it.get("boll_up") or 0.0)
    b_low = float(it.get("boll_low") or 0.0)
    if b_mid > 0 and b_up > b_low > 0:
        if ((b_up - b_low) / b_mid * 100.0) < 3.0:
            return True
    atr_pct = it.get("atr14_pct")
    if atr_pct is None:
        atr_pct = estimate_atr14_pct_from_chart_bars(it.get("chart_bars"))
    try:
        if atr_pct is not None and 0.0 < float(atr_pct) < 0.8:
            return True
    except (TypeError, ValueError):
        pass
    return False


def _is_hk_extreme_crash_or_volatile(it: dict[str, Any]) -> bool:
    """港股妖股急插／極端波幅硬防線（ATR14>=10% 或 5日高位回撤<=-25% 或近2日單日急插<=-15%），免浪費 AI 排雷名額。"""
    atr_pct = it.get("atr14_pct")
    if atr_pct is None:
        atr_pct = estimate_atr14_pct_from_chart_bars(it.get("chart_bars"))
    try:
        if atr_pct is not None and float(atr_pct) >= 10.0:
            return True
    except (TypeError, ValueError):
        pass
    close_v = float(it.get("close") or 0.0)
    bars = it.get("chart_bars") or []
    if close_v > 0 and isinstance(bars, list) and bars:
        highs = []
        for b in bars[-5:]:
            if isinstance(b, (list, tuple)) and len(b) >= 5:
                try:
                    hv = float(b[2])
                    if hv > 0:
                        highs.append(hv)
                except (TypeError, ValueError):
                    pass
        if highs and ((close_v - max(highs)) / max(highs) * 100.0) <= -25.0:
            return True
    try:
        if it.get("chg_pct") is not None and float(it["chg_pct"]) <= -15.0:
            return True
    except (TypeError, ValueError):
        pass
    if isinstance(bars, list) and len(bars) >= 3:
        for idx in (-1, -2):
            try:
                c_prev = float(bars[idx - 1][4])
                c_cur = float(bars[idx][4])
                if c_prev > 0 and c_cur > 0 and ((c_cur - c_prev) / c_prev * 100.0) <= -15.0:
                    return True
            except (TypeError, ValueError, IndexError):
                pass
    return False


def _pick_vetting_targets(
    cache_data: dict[str, Any],
    max_gemini_tickers: int = 16,
    max_sec_tickers: int = 15,
) -> tuple[list[dict[str, str]], list[str]]:
    """挑選需排雷之 Top 候選（美股貼線前 10＋港股前 6，自動跳過併購鎖價股與港股妖股急插高波股，與公開網頁榜單排序對齊，總數 <= max_gemini_tickers）"""
    us_items = (cache_data.get("US") or {}).get("all_items") or (cache_data.get("US") or {}).get("items") or []
    hk_items = (cache_data.get("HK") or {}).get("all_items") or (cache_data.get("HK") or {}).get("items") or []

    def _dist_mid(it: dict[str, Any]) -> float:
        c = float(it.get("close") or 0.0)
        m = float(it.get("boll_mid") or 0.0)
        return ((c - m) / m * 100.0) if (c > 0 and m > 0) else 999.0

    us_leaders = [
        it for it in us_items
        if it.get("trend_ok") is True and it.get("rs_value") is not None and float(it["rs_value"]) > 0.0
        and not _is_buyout_flatline(it)
    ]
    us_leaders.sort(
        key=lambda it: (
            1 if (-1.5 <= _dist_mid(it) <= 5.0) else 0,
            float(it.get("rs_value") or 0.0) + (15.0 if it.get("rs_line_near_high") else 0.0) + (5.0 if it.get("vcp_tight") else 0.0),
        ),
        reverse=True,
    )

    hk_leaders = [
        it for it in hk_items
        if (not _is_buyout_flatline(it))
        and (not _is_hk_extreme_crash_or_volatile(it))
        and (float(it.get("total_score") or 0.0) >= 5.5 or bool(it.get("hk_early_breakout")))
    ]

    def _hk_vet_rank(it: dict[str, Any]) -> tuple:
        sc = float(it.get("total_score") or 0.0)
        outperf = bool(it.get("trend_ok")) and float(it.get("rs_value") or -99.0) > 0.0
        is_brk = bool(it.get("hk_early_breakout"))
        r1 = float(it.get("res1_pct") or 0.0)
        r2 = float(it.get("res2_pct") or r1)
        space_ok = (r1 >= 5.0) and (max(r1, r2) >= 10.0)
        tier = 3 if ((sc >= 8.0 and outperf) or is_brk) else (2 if sc >= 8.0 else 1)
        return (tier, 1 if space_ok else 0, sc, float(it.get("rs_value") or -99.0))

    hk_leaders.sort(key=_hk_vet_rank, reverse=True)

    sec_syms: list[str] = []
    for it in us_leaders[:max_sec_tickers]:
        sym = _norm_ticker(str(it.get("ticker") or ""))
        if sym and sym not in sec_syms:
            sec_syms.append(sym)

    hk_pick = hk_leaders[:6]
    us_quota = max(1, max_gemini_tickers - len(hk_pick))
    gemini_targets: list[dict[str, str]] = []
    seen: set[str] = set()
    for it in us_leaders[:us_quota] + hk_pick:
        sym = _norm_ticker(str(it.get("ticker") or ""))
        if sym and sym not in seen:
            seen.add(sym)
            gemini_targets.append({"ticker": sym, "name": str(it.get("name") or sym)})
    return gemini_targets[:max_gemini_tickers], sec_syms


def attach_news_vetting_to_cache(
    cache_data: dict[str, Any],
    now_dt: datetime | None = None,
    max_gemini_tickers: int = 16,
    force_refresh: bool = False,
    enable_sec: bool = True,
    enable_gemini: bool = True,
    sec_cache_path: str | None = None,
) -> dict[str, Any]:
    """
    為 cache_data['US'] 與 cache_data['HK'] Top 候選附加新聞排雷徽章（含 6h 快取防重複扣費）。
    僅傳入公開股票代號與公司名稱，100% 零個人持倉或金額資訊。
    """
    ref_dt = now_dt or datetime.now(HK_TZ)
    checked_hk = ref_dt.strftime("%Y-%m-%d %H:%M HKT")
    now_ts = time.time()

    nv_cache = cache_data.setdefault("news_vetting_cache", {})
    if not isinstance(nv_cache, dict):
        nv_cache = {}
        cache_data["news_vetting_cache"] = nv_cache

    gemini_targets, sec_syms = _pick_vetting_targets(cache_data, max_gemini_tickers=max_gemini_tickers)
    if not gemini_targets and not sec_syms:
        return {"sec_flagged": 0, "gemini_fetched": 0, "attached": 0}

    sec_flags: dict[str, dict[str, Any] | None] = {}
    if enable_sec and sec_syms:
        try:
            sec_flags = fetch_us_sec_offering_flags(sec_syms, cache_path=sec_cache_path, now_dt=ref_dt)
        except Exception as exc:
            print(f"[WARN] SEC 配股保險層查詢略過：{exc}")

    need_gemini: list[dict[str, str]] = []
    for c in gemini_targets:
        tk = c["ticker"]
        cached = nv_cache.get(tk)
        is_fresh = (
            not force_refresh
            and isinstance(cached, dict)
            and isinstance(cached.get("data"), dict)
            and cached["data"].get("source") in ("GEMINI_SEARCH", "SEC+GEMINI")
            and (now_ts - float(cached.get("ts") or 0)) < GEMINI_CACHE_TTL_SECONDS
        )
        if not is_fresh:
            need_gemini.append(c)

    fresh_gemini: dict[str, dict[str, Any]] = {}
    if enable_gemini and need_gemini:
        fresh_gemini = fetch_gemini_news_vetting_batch(need_gemini, now_dt=ref_dt)
        if fresh_gemini:
            print(f"[NEWS_VET] 已合併完成 {len(fresh_gemini)}/{len(need_gemini)} 隻 Top 候選聯網新聞排雷")

    # 合併寫入快取（<24h 保留舊資料，過期自動清理防膨脹）
    all_touched = set(sec_syms) | {c["ticker"] for c in gemini_targets}
    for tk in all_touched:
        cached = nv_cache.get(tk)
        prev_data = cached.get("data") if (isinstance(cached, dict) and isinstance(cached.get("data"), dict)) else None
        g_entry = fresh_gemini.get(tk) or (
            prev_data if (prev_data and prev_data.get("source") in ("GEMINI_SEARCH", "SEC+GEMINI") and (now_ts - float(cached.get("ts") or 0)) < ITEM_ATTACH_MAX_AGE_SECONDS) else None
        )
        merged = merge_sec_and_gemini_vetting(tk, sec_flags.get(tk), g_entry, checked_hk)
        if merged:
            # 僅於本次真正查獲 Gemini 或新 SEC 配股時刷新 ts，避免無限延長舊快取
            ts_val = now_ts if (tk in fresh_gemini or sec_flags.get(tk)) else float((cached or {}).get("ts") or now_ts)
            nv_cache[tk] = {"ts": ts_val, "data": merged}

    # 清理過期項目 (>24h)
    stale_keys = [
        k for k, v in list(nv_cache.items())
        if not isinstance(v, dict) or (now_ts - float(v.get("ts") or 0)) >= ITEM_ATTACH_MAX_AGE_SECONDS
    ]
    for k in stale_keys:
        nv_cache.pop(k, None)

    # 將有效 news_vetting 寫回 US / HK 日線 items 與 all_items
    attached = 0
    for mkt_key in ("US", "HK"):
        bucket = cache_data.get(mkt_key)
        if not isinstance(bucket, dict):
            continue
        for list_key in ("all_items", "items"):
            for it in bucket.get(list_key) or []:
                if not isinstance(it, dict) or not it.get("ticker"):
                    continue
                tk = _norm_ticker(str(it["ticker"]))
                cached = nv_cache.get(tk)
                if isinstance(cached, dict) and isinstance(cached.get("data"), dict):
                    it["news_vetting"] = dict(cached["data"])
                    if list_key == "all_items":
                        attached += 1
                else:
                    it.pop("news_vetting", None)

    sec_flagged = sum(1 for v in sec_flags.values() if v)
    return {"sec_flagged": sec_flagged, "gemini_fetched": len(fresh_gemini), "attached": attached}
