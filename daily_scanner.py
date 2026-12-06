import py_compile

with open("radar_template.html", "r", encoding="utf-8") as f:
    tpl = f.read()

with open("daily_scanner.py", "r", encoding="utf-8") as f:
    py_src = f.read()

# --- 1. Update radar_template.html ---
# Add CSS for interactive R:R calculator box
rr_css = """        .lvl-rr { display: inline-block; margin-top: 3px; padding: 1px 6px; border-radius: 4px; font-size: 0.74rem; cursor: help; }
        .rr-good { background: rgba(63,185,80,0.14); color: #3fb950; }
        .rr-mid { background: #21262d; color: #c9d1d9; }
        .rr-warn { background: rgba(248,81,73,0.16); color: #ff7b72; }
        .rr-calc-box { background: #0d1117; border: 1px solid #30363d; border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; font-size: 0.83rem; }
        .rr-calc-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; color: #79c0ff; font-weight: 600; }
        .rr-calc-grid { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
        .rr-field { display: flex; align-items: center; gap: 5px; background: #161b22; border: 1px solid #30363d; border-radius: 6px; padding: 4px 8px; }
        .rr-field span { font-size: 0.76rem; color: #8b949e; white-space: nowrap; }
        .rr-field input { width: 78px; background: transparent; border: none; color: #f0f6fc; font-size: 0.85rem; font-weight: 600; outline: none; }
        .rr-result-pill { display: inline-block; padding: 4px 9px; border-radius: 6px; font-size: 0.8rem; font-weight: 600; }
        .btn-rr-reset { background: #21262d; color: #8b949e; border: 1px solid #30363d; border-radius: 5px; padding: 3px 8px; font-size: 0.74rem; cursor: pointer; }
        .btn-rr-reset:hover { color: #f0f6fc; border-color: #8b949e; }"""

old_rr_css = """        .lvl-rr { display: inline-block; margin-top: 3px; padding: 1px 6px; border-radius: 4px; font-size: 0.74rem; cursor: help; }
        .rr-good { background: rgba(63,185,80,0.14); color: #3fb950; }
        .rr-mid { background: #21262d; color: #c9d1d9; }
        .rr-warn { background: rgba(248,81,73,0.16); color: #ff7b72; }"""

assert old_rr_css in tpl, "old_rr_css not found"
tpl = tpl.replace(old_rr_css, rr_css, 1)

# Update banner text in radar_template.html so it explains using the interactive calculator inside detail cards / custom query
old_banner_str = 'const volAndRrRule = "<b>量比與賺蝕比把關：</b>🟢 <b>綠色量比（≥ 1.25x）</b>代表真實資金放量配合；🔴 <b>紅色量比（升幅 &gt; 1% 但量比 &lt; 0.80x）</b>代表「價升量縮」假突破陷阱。此外，進場前留意<b>⚖️ 賺蝕比</b>，若低於 <b>1 : 1.5</b> 代表現價貼近阻力位撞頂風險高，宜等回落靠近 20 日線再買。";'
new_banner_str = 'const volAndRrRule = "<b>量比與賺蝕比把關：</b>🟢 <b>綠色量比（≥ 1.25x）</b>代表真實資金放量配合；🔴 <b>紅色量比（升幅 &gt; 1% 但量比 &lt; 0.80x）</b>代表「價升量縮」假突破陷阱。另外，點開任何股票嘅「查看詳解」或「🔎 查詢其他股票」，都可以用內置<b>⚖️ 賺蝕比試算器</b>輸入自己嘅預期入市價同止損價，確保潛在回報至少達止損空間嘅 <b>1.5 倍以上</b>先出手。";'
assert old_banner_str in tpl, "old_banner_str not found"
tpl = tpl.replace(old_banner_str, new_banner_str, 1)

# Add JS functions for interactive R:R calculator (both per-card and standalone in CUSTOM tab)
rr_js = """
function evaluateRrText(entry, stop, target) {
    if (!(entry > 0) || !(stop > 0) || !(target > 0)) {
        return { cls: "rr-mid", text: "請輸入有效正數價位" };
    }
    if (stop >= entry) {
        return { cls: "rr-warn", text: "⚠️ 止損價必須低於入市價" };
    }
    if (target <= entry) {
        return { cls: "rr-warn", text: "⚠️ 目標價必須高於入市價" };
    }
    const risk = entry - stop;
    const reward = target - entry;
    const riskPct = (risk / entry) * 100;
    const rewardPct = (reward / entry) * 100;
    const ratio = reward / risk;

    if (ratio >= 2.0) {
        return {
            cls: "rr-good",
            text: `🟢 賺蝕比 1 : ${ratio.toFixed(1)}（潛在 +${rewardPct.toFixed(1)}% / 風險 -${riskPct.toFixed(1)}%｜值博率理想）`
        };
    } else if (ratio >= 1.5) {
        return {
            cls: "rr-mid",
            text: `🟡 賺蝕比 1 : ${ratio.toFixed(1)}（潛在 +${rewardPct.toFixed(1)}% / 風險 -${riskPct.toFixed(1)}%｜空間尚可，宜分注）`
        };
    } else {
        return {
            cls: "rr-warn",
            text: `🔴 賺蝕比 1 : ${ratio.toFixed(1)}（潛在 +${rewardPct.toFixed(1)}% / 風險 -${riskPct.toFixed(1)}%｜空間偏窄，慎防撞頂）`
        };
    }
}

function updateCardRrCalc(boxEl) {
    if (!boxEl) return;
    const entry = parseFloat(boxEl.querySelector(".rr-in-entry").value);
    const stop = parseFloat(boxEl.querySelector(".rr-in-stop").value);
    const target = parseFloat(boxEl.querySelector(".rr-in-target").value);
    const outEl = boxEl.querySelector(".rr-result-pill");
    if (!outEl) return;
    const res = evaluateRrText(entry, stop, target);
    outEl.className = "rr-result-pill " + res.cls;
    outEl.textContent = res.text;
}

function resetCardRrCalc(btnEl) {
    const boxEl = btnEl.closest(".rr-calc-box");
    if (!boxEl) return;
    boxEl.querySelector(".rr-in-entry").value = boxEl.getAttribute("data-def-entry") || "";
    boxEl.querySelector(".rr-in-stop").value = boxEl.getAttribute("data-def-stop") || "";
    boxEl.querySelector(".rr-in-target").value = boxEl.getAttribute("data-def-target") || "";
    updateCardRrCalc(boxEl);
}

function updateStandaloneRrCalc() {
    const entry = parseFloat(document.getElementById("sa-rr-entry")?.value);
    const stop = parseFloat(document.getElementById("sa-rr-stop")?.value);
    const target = parseFloat(document.getElementById("sa-rr-target")?.value);
    const outEl = document.getElementById("sa-rr-output");
    if (!outEl) return;
    if (!entry && !stop && !target) {
        outEl.className = "rr-result-pill rr-mid";
        outEl.textContent = "公式：(目標價 − 入市價) ÷ (入市價 − 止損價)｜建議至少 ≥ 1 : 1.5";
        return;
    }
    const res = evaluateRrText(entry, stop, target);
    outEl.className = "rr-result-pill " + res.cls;
    outEl.textContent = res.text;
}
"""

anchor_js = 'window.addEventListener("DOMContentLoaded", async () => {'
assert anchor_js in tpl, "anchor_js not found"
tpl = tpl.replace(anchor_js, rr_js + "\n" + anchor_js, 1)

with open("radar_template.html", "w", encoding="utf-8") as f:
    f.write(tpl)


# --- 2. Update daily_scanner.py ---
# Remove static rr_badge_html from main table rows, replace static rr_card_text with interactive R:R calculator in cards,
# and add standalone R:R calculator in section-MY-CUSTOM.
old_rr_render_block = """    rr_ratio = _get_item_rr_ratio(item, mkt_key, source_tag)
    if rr_ratio > 0:
        if rr_ratio < 1.5:
            rr_badge_html = (
                f'<div class="lvl-rr rr-warn" title="距離第一阻力位較近，潛在賺蝕比例低於 1.5，現價高追易撞頂">'
                f'⚖️ 賺蝕比 <b>1 : {rr_ratio:.1f}</b> <small>(空間偏窄)</small></div>'
            )
            rr_card_text = f" ｜ ⚖️ 賺蝕比 <b>1 : {rr_ratio:.1f}</b>（空間偏窄，慎防高追）"
        elif rr_ratio >= 2.0:
            rr_badge_html = (
                f'<div class="lvl-rr rr-good" title="上方第一阻力空間至少為下方防守風險的 2 倍，值博率較理想">'
                f'⚖️ 賺蝕比 <b>1 : {rr_ratio:.1f}</b> <small>(空間充裕)</small></div>'
            )
            rr_card_text = f" ｜ ⚖️ 賺蝕比 <b>1 : {rr_ratio:.1f}</b>（空間充裕）"
        else:
            rr_badge_html = (
                f'<div class="lvl-rr rr-mid" title="潛在賺蝕比例處於 1.5 至 2.0 之間，宜靠近防守位分注部署">'
                f'⚖️ 賺蝕比 <b>1 : {rr_ratio:.1f}</b></div>'
            )
            rr_card_text = f" ｜ ⚖️ 賺蝕比 <b>1 : {rr_ratio:.1f}</b>"
    else:
        rr_badge_html = ""
        rr_card_text = "" """.rstrip()

new_rr_render_block = """    rr_ratio = _get_item_rr_ratio(item, mkt_key, source_tag)
    def_entry = item["close"]
    def_stop = sup1_p
    if mkt_key == "HK" and source_tag != "週線 1W" and def_entry > 0:
        stop_8pct = round(def_entry * 0.92, 2)
        if def_stop <= 0 or def_stop < stop_8pct:
            def_stop = stop_8pct
    def_target = res1_p

    if def_entry > 0 and 0 < def_stop < def_entry < def_target:
        init_ratio = (def_target - def_entry) / (def_entry - def_stop)
        init_rew_pct = ((def_target - def_entry) / def_entry) * 100
        init_rsk_pct = ((def_entry - def_stop) / def_entry) * 100
        if init_ratio >= 2.0:
            init_rr_cls = "rr-good"
            init_rr_txt = f"🟢 賺蝕比 1 : {init_ratio:.1f}（潛在 +{init_rew_pct:.1f}% / 風險 -{init_rsk_pct:.1f}%｜值博率理想）"
        elif init_ratio >= 1.5:
            init_rr_cls = "rr-mid"
            init_rr_txt = f"🟡 賺蝕比 1 : {init_ratio:.1f}（潛在 +{init_rew_pct:.1f}% / 風險 -{init_rsk_pct:.1f}%｜空間尚可，宜分注）"
        else:
            init_rr_cls = "rr-warn"
            init_rr_txt = f"🔴 賺蝕比 1 : {init_ratio:.1f}（潛在 +{init_rew_pct:.1f}% / 風險 -{init_rsk_pct:.1f}%｜空間偏窄，慎防撞頂）"
    else:
        init_rr_cls = "rr-mid"
        init_rr_txt = "請輸入有效入市價、止損價及目標價試算賺蝕比" """.rstrip()

assert old_rr_render_block in py_src, "old_rr_render_block not found"
py_src = py_src.replace(old_rr_render_block, new_rr_render_block, 1)

# Remove {rr_badge_html} from table row
old_levels_td = """        <td class="levels-cell">
            <div class="lvl-res">▲ 壓力: <b>{res1_p}</b> <small>({res1_l} +{res1_pct}%)</small> / 前頂 <b>{res2_p}</b> <small>(+{res2_pct}%)</small></div>
            <div class="lvl-sup">▼ 防守: <b>{sup1_p}</b> <small>({sup1_l} {sup1_pct}%)</small> / 心理底 <b>{sup2_p}</b> <small>({sup2_pct}%)</small></div>
            {rr_badge_html}
        </td>"""

new_levels_td = """        <td class="levels-cell">
            <div class="lvl-res">▲ 壓力: <b>{res1_p}</b> <small>({res1_l} +{res1_pct}%)</small> / 前頂 <b>{res2_p}</b> <small>(+{res2_pct}%)</small></div>
            <div class="lvl-sup">▼ 防守: <b>{sup1_p}</b> <small>({sup1_l} {sup1_pct}%)</small> / 心理底 <b>{sup2_p}</b> <small>({sup2_pct}%)</small></div>
        </td>"""

assert old_levels_td in py_src, "old_levels_td not found"
py_src = py_src.replace(old_levels_td, new_levels_td, 1)

# Update card HTML to include interactive R:R calculator instead of static {rr_card_text}
old_card_levels = """            <div class="levels-banner">
                <div class="lvl-box res-box">
                    <span>📈 持倉上行壓力位</span>
                    <b>第一關 {res1_p}</b> ({res1_l}, +{res1_pct}%) ｜ <b>前頂心理位 {res2_p}</b> (+{res2_pct}%)
                </div>
                <div class="lvl-box sup-box">
                    <span>🛡️ 持倉下行心理防守位與空間</span>
                    <b>強弱分界 {sup1_p}</b> ({sup1_l}, {sup1_pct}%) ｜ <b>近期心理底 {sup2_p}</b> ({sup2_pct}%){rr_card_text}
                </div>
            </div>"""

new_card_levels = """            <div class="levels-banner">
                <div class="lvl-box res-box">
                    <span>📈 持倉上行壓力位</span>
                    <b>第一關 {res1_p}</b> ({res1_l}, +{res1_pct}%) ｜ <b>前頂心理位 {res2_p}</b> (+{res2_pct}%)
                </div>
                <div class="lvl-box sup-box">
                    <span>🛡️ 持倉下行心理防守位</span>
                    <b>強弱分界 {sup1_p}</b> ({sup1_l}, {sup1_pct}%) ｜ <b>近期心理底 {sup2_p}</b> ({sup2_pct}%)
                </div>
            </div>
            <div class="rr-calc-box" data-def-entry="{def_entry}" data-def-stop="{def_stop}" data-def-target="{def_target}">
                <div class="rr-calc-head">
                    <span>⚖️ 入市價／止損價賺蝕比 (R:R) 互動試算器 <small style="color:#8b949e; font-weight:400;">（可自由修改計劃入市價與止損價）</small></span>
                    <button type="button" class="btn-rr-reset" onclick="resetCardRrCalc(this)">↺ 重設為現價與參考位</button>
                </div>
                <div class="rr-calc-grid">
                    <label class="rr-field"><span>入市價</span><input type="number" step="any" class="rr-in-entry" value="{def_entry}" oninput="updateCardRrCalc(this.closest('.rr-calc-box'))"></label>
                    <label class="rr-field"><span>止損價</span><input type="number" step="any" class="rr-in-stop" value="{def_stop}" oninput="updateCardRrCalc(this.closest('.rr-calc-box'))"></label>
                    <label class="rr-field"><span>目標價</span><input type="number" step="any" class="rr-in-target" value="{def_target}" oninput="updateCardRrCalc(this.closest('.rr-calc-box'))"></label>
                    <span class="rr-result-pill {init_rr_cls}">{init_rr_txt}</span>
                </div>
            </div>"""

assert old_card_levels in py_src, "old_card_levels not found"
py_src = py_src.replace(old_card_levels, new_card_levels, 1)

# Add standalone R:R calculator in section-MY-CUSTOM right below custom-query-input-wrap
old_custom_bar = """        <div id="custom-query-input-wrap" class="friend-query-bar">
            <label>🔎 輸入股票代號：</label>
            <input type="text" id="friend-tickers-input" class="fq-input" style="flex:1; min-width:220px;" placeholder="輸入港股或美股代號，例如：3988, 5, NVDA (逗號分隔)" onkeydown="if(event.key==='Enter') submitFriendQuery()">
            <button type="button" class="btn-bookmark-query" onclick="bookmarkInputTickers()">☆ 加入監測清單</button>
            <button type="button" class="btn-query" onclick="submitFriendQuery()">🚀 立即計算四關評分</button>
        </div>"""

new_custom_bar = """        <div id="custom-query-input-wrap" class="friend-query-bar">
            <label>🔎 輸入股票代號：</label>
            <input type="text" id="friend-tickers-input" class="fq-input" style="flex:1; min-width:220px;" placeholder="輸入港股或美股代號，例如：3988, 5, NVDA (逗號分隔)" onkeydown="if(event.key==='Enter') submitFriendQuery()">
            <button type="button" class="btn-bookmark-query" onclick="bookmarkInputTickers()">☆ 加入監測清單</button>
            <button type="button" class="btn-query" onclick="submitFriendQuery()">🚀 立即計算四關評分</button>
        </div>

        <div class="rr-calc-box" style="margin-bottom:16px;">
            <div class="rr-calc-head">
                <span>⚖️ 落單前賺蝕比 (R:R) 快速練習試算器 <small style="color:#8b949e; font-weight:400;">（無需等待掃描，隨時輸入任何價位學習計數）</small></span>
            </div>
            <div class="rr-calc-grid">
                <label class="rr-field"><span>計劃入市價</span><input type="number" step="any" id="sa-rr-entry" placeholder="如 100" oninput="updateStandaloneRrCalc()"></label>
                <label class="rr-field"><span>止損價</span><input type="number" step="any" id="sa-rr-stop" placeholder="如 95" oninput="updateStandaloneRrCalc()"></label>
                <label class="rr-field"><span>目標阻力價</span><input type="number" step="any" id="sa-rr-target" placeholder="如 112" oninput="updateStandaloneRrCalc()"></label>
                <span id="sa-rr-output" class="rr-result-pill rr-mid">公式：(目標價 − 入市價) ÷ (入市價 − 止損價)｜建議至少 ≥ 1 : 1.5</span>
            </div>
        </div>"""

assert old_custom_bar in py_src, "old_custom_bar not found"
py_src = py_src.replace(old_custom_bar, new_custom_bar, 1)

with open("daily_scanner.py", "w", encoding="utf-8") as f:
    f.write(py_src)

py_compile.compile("daily_scanner.py", doraise=True)
print("Both radar_template.html and daily_scanner.py updated and verified!")
