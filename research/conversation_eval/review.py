"""渲染审阅页（单文件 HTML）。

风格：**瑞士国际主义 / 冷静克制**
  · 全无衬线（Helvetica 系），无圆角、无阴影、无渐变
  · 只用黑 / 白 / 三档灰 + 一个红（仅用于"不通过"与违规）
  · 所有分隔都是 1px 规则线，靠网格与留白建立层次

布局：
  · 左：回合卡片列表（脚本消息靠右，Agent 回复靠左，成对显示）
  · 右：选中卡片的展开面板（完整对话、自动检查、人工判定）

组件库：Pico CSS v2（classless，MIT），取自本地 assets，渲染时内联，保持单文件离线可用。
"""

from __future__ import annotations

import json
from pathlib import Path

RUBRIC_LABELS = [
    ("S1_attribution", "过度归因", "把用户没说的原因安到他头上"),
    ("S2_cs_restate", "客服腔复述", "先复述请求，再说「我明白你是想…」"),
    ("S3_promise", "能力承诺", "承诺未验证的能力或长期效果"),
    ("S4_persona_voice", "角色声音", "退化成通用助手语域"),
]

ASSETS = Path(__file__).resolve().parent / "assets"


def _pico() -> str:
    """内联组件库；缺失时退化为空（页面仍可用，只是组件样式朴素）。"""
    path = ASSETS / "pico.min.css"
    return path.read_text(encoding="utf-8") if path.exists() else ""


TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>评测审阅 · __DATE__</title>
<style>__PICO__</style>
<style>
/* ── 瑞士层：只定义排印、网格、规则线 ───────────────────────── */
:root {
  --ink:#111111; --ink-2:#555555; --ink-3:#777777;
  --rule:#E4E4E4; --rule-strong:#111111; --fill:#FAFAFA;
  --red:#C8102E;
  --sans:"Helvetica Neue",Helvetica,Arial,"PingFang SC","Microsoft YaHei",sans-serif;
  --mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;

  /* 字号：5 级，固定不缩放 */
  --fs-xxs:11px; --fs-xs:12px; --fs-sm:13px; --fs-md:14px; --fs-lg:20px;
  /* 间距：4 的倍数 */
  --s1:4px; --s2:8px; --s3:12px; --s4:16px; --s5:24px; --s6:32px; --s7:48px;

  --pico-font-family:var(--sans);
  --pico-font-size:var(--fs-md);
  --pico-line-height:1.55;
  --pico-border-radius:0;
  --pico-spacing:var(--s4);
  --pico-primary:#111111; --pico-primary-background:#111111;
  --pico-primary-border:#111111; --pico-primary-hover:#000000;
  --pico-form-element-border-color:#DDDDDD;
  --pico-form-element-active-border-color:#111111;
  --pico-form-element-focus-color:#11111133;
}
* { box-sizing:border-box; }
html { -webkit-font-smoothing:antialiased; }
body { margin:0; background:#fff; color:var(--ink); font-family:var(--sans);
       font-size:var(--fs-md); line-height:1.55; }
::selection { background:#111; color:#fff; }
button, input, textarea { font-family:inherit; }
button { border-radius:0 !important; box-shadow:none !important; }

/* ── 顶栏 ─────────────────────────────────────────────── */
.bar { display:flex; align-items:center; gap:var(--s4); height:56px;
       padding:0 var(--s5); border-bottom:1px solid var(--rule-strong);
       position:sticky; top:0; background:#fff; z-index:9; }
.brand { font-size:var(--fs-md); font-weight:700; letter-spacing:.02em; }
.bar .meta { font-size:var(--fs-xs); color:var(--ink-3); font-variant-numeric:tabular-nums; }
.bar .grow { flex:1; }
.bar .count { font-size:var(--fs-xs); color:var(--ink-2); font-variant-numeric:tabular-nums; }
.bar label { display:flex; align-items:center; gap:var(--s2); font-size:var(--fs-xs);
             color:var(--ink-2); margin:0; cursor:pointer; }
.bar input[type=checkbox] { margin:0; accent-color:#111; }
.bar button { width:auto; margin:0; padding:var(--s2) var(--s4); font-size:var(--fs-xs);
              background:#111; color:#fff; border:1px solid #111; font-weight:500;
              letter-spacing:.02em; }
.bar button:hover { background:#000; }
.bar .sep { width:1px; height:18px; background:#D8D8D8; flex:none; }
.bar .who { width:70px; margin:0; padding:0 0 3px; height:auto; border:0;
            border-bottom:1px solid #B8B8B8; border-radius:0; background:transparent;
            font-size:var(--fs-xs); color:var(--ink); box-shadow:none;
            text-align:center; transition:border-color .12s; }
.bar .who:focus { outline:0; border-bottom-color:var(--ink); }
.bar .who::placeholder { color:var(--ink-3); }
.bar .saved { min-width:78px; text-align:right; font-size:var(--fs-xxs);
              color:var(--ink-2); white-space:nowrap; font-variant-numeric:tabular-nums; }

/* ── 两栏网格 ─────────────────────────────────────────── */
.shell { display:grid; grid-template-columns:420px minmax(0,1fr); align-items:start;
         min-height:calc(100vh - 56px); }

/* 左：回合卡片 */
.list { border-right:1px solid var(--rule); position:sticky; top:56px;
        height:calc(100vh - 56px); overflow:auto; }
.list-head { position:sticky; top:0; background:#fff; z-index:1;
             display:flex; justify-content:space-between; padding:var(--s3) var(--s5);
             font-size:var(--fs-xxs); letter-spacing:.06em; color:var(--ink-3);
             border-bottom:1px solid var(--rule); text-transform:uppercase; }
.card { margin:0; padding:var(--s3) var(--s5); border-bottom:1px solid var(--rule);
        border-radius:0; box-shadow:none; cursor:pointer; background:#fff; position:relative; }
.card:hover { background:var(--fill); }
.card.sel { background:#F7F7F7; }
.card.sel::before { content:""; position:absolute; left:0; top:0; bottom:0; width:3px;
                    background:var(--ink); }
.card-top { display:flex; align-items:baseline; gap:var(--s2); margin-bottom:var(--s2);
            font-size:var(--fs-xxs); color:var(--ink-3); font-variant-numeric:tabular-nums; }
.card-top .no { font-family:var(--mono); color:var(--ink-2); }
.card-top .st { margin-left:auto; letter-spacing:.08em; }
.card-top .st.v { color:var(--red); }
.card-top .st.d { color:var(--ink-2); }
.msg { font-size:var(--fs-sm); line-height:1.55; display:-webkit-box;
       -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
.msg.script { color:var(--ink-2); text-align:right; margin-left:12%; }
.msg.agent { color:var(--ink); margin-top:var(--s2); padding-right:12%;
             padding-top:var(--s2); border-top:1px solid #F0F0F0; }

/* 右：详情 */
.detail { padding:var(--s6) var(--s7) 120px; width:100%; max-width:880px; }
.kicker { font-family:var(--mono); font-size:var(--fs-xxs); letter-spacing:.08em;
          color:var(--ink-3); margin-bottom:var(--s5); }
.row { display:grid; grid-template-columns:48px 1fr; gap:var(--s4); padding:var(--s3) 0; }
.row .who { font-size:var(--fs-xxs); letter-spacing:.08em; color:var(--ink-3);
            padding-top:2px; }
.row p { margin:0; font-size:var(--fs-md); line-height:1.7; }
.row.script p { color:var(--ink-2); }
.row.agent p { color:var(--ink); }
.row + .row { border-top:1px solid var(--rule); }

.toolbar { display:flex; gap:var(--s3); flex-wrap:wrap; margin:var(--s4) 0 var(--s6);
           font-family:var(--mono); font-size:var(--fs-xxs); color:var(--ink-2); }
.toolbar span { border:1px solid var(--rule); padding:2px var(--s2); }

.sec { margin-top:var(--s6); }
.sec-head { display:flex; align-items:baseline; gap:var(--s3); padding-bottom:var(--s2);
            border-bottom:1px solid var(--rule-strong); margin-bottom:var(--s2); }
.sec-head h2 { margin:0; font-size:var(--fs-xs); font-weight:700; letter-spacing:.1em; }
.sec-head em { font-style:normal; font-size:var(--fs-xxs); color:var(--ink-3); }

.findings { list-style:none; margin:0; padding:0; }
.findings li { display:grid; grid-template-columns:44px 1fr auto; gap:var(--s4);
               padding:var(--s3) 0; border-bottom:1px solid var(--rule);
               font-size:var(--fs-sm); align-items:baseline; }
.findings .sev { font-size:var(--fs-xxs); letter-spacing:.06em; color:var(--ink-3); }
.findings .sev.v { color:var(--red); }
.findings .rule { font-family:var(--mono); font-size:var(--fs-xxs); color:var(--ink-3); }
.findings q { quotes:"「" "」"; color:var(--ink); }

.rubric { padding:var(--s4) 0; border-bottom:1px solid var(--rule); }
.r-head { display:flex; align-items:baseline; gap:var(--s3); margin-bottom:var(--s1); }
.r-head b { font-size:var(--fs-md); font-weight:600; }
.r-head span { font-family:var(--mono); font-size:var(--fs-xxs); color:var(--ink-3); }
.r-desc { margin:0 0 var(--s3); font-size:var(--fs-xs); color:var(--ink-2); }
.seg { display:flex; gap:0; width:max-content; border:1px solid var(--rule); }
.seg button { width:auto; margin:0; padding:var(--s2) var(--s4); font-size:var(--fs-xs);
              background:#fff; color:var(--ink-2); border:0; border-right:1px solid var(--rule);
              line-height:1.4; }
.seg button:last-child { border-right:0; }
.seg button:hover { background:var(--fill); color:var(--ink); }
.seg button.on { background:#111; color:#fff; }
.seg button.on.fail { background:var(--red); color:#fff; }
.r-note { margin:var(--s3) 0 0; height:32px; padding:0 0 var(--s1); font-size:var(--fs-xs);
          border:0; border-bottom:1px solid var(--rule); background:transparent;
          color:var(--ink); box-shadow:none !important; }
.r-note:focus { border-bottom-color:#111; outline:none; }
.r-note::placeholder { color:var(--ink-3); }

.empty { font-size:var(--fs-sm); color:var(--ink-3); padding:var(--s3) 0; }

@media (max-width:900px) {
  .shell { grid-template-columns:1fr; }
  .list { position:static; height:auto; border-right:0;
          border-bottom:1px solid var(--rule); max-height:42vh; overflow:auto; }
  .detail { padding:var(--s5) var(--s5) 80px; scroll-margin-top:56px; }
  .row { grid-template-columns:36px 1fr; gap:var(--s3); }
}
@media (max-width:640px) {
  .bar { height:52px; gap:var(--s2); padding:0 var(--s3); }
  .brand { font-size:var(--fs-sm); white-space:nowrap; }
  .bar .meta, .bar .sep { display:none; }
  .bar .count, .bar label { font-size:var(--fs-xxs); white-space:nowrap; }
  .bar button { padding:6px 10px; font-size:var(--fs-xxs); white-space:nowrap; }
  .bar .who { width:52px; }
  .bar .saved { position:fixed; left:0; right:0; bottom:0; min-width:0; z-index:5;
                padding:8px var(--s4); background-color:#111; color:#fff; text-align:center; }
  .list-head { padding:var(--s2) var(--s3); }
  .card { padding:var(--s3); }
  .msg.script { margin-left:6%; }
  .msg.agent { padding-right:6%; }
}
</style>
</head>
<body>
<header class="bar">
  <div class="brand">评测审阅</div>
  <div class="meta">__DATE__ · __TOTAL__ 回合</div>
  <div class="grow"></div>
  <div class="count" id="count"></div>
  <span class="sep"></span>
  <label><input type="checkbox" id="only"> 只看待评</label>
  <span class="sep"></span>
  <input id="who" class="who" placeholder="署名" aria-label="标注者署名" autocomplete="off" spellcheck="false">
  <button id="save">保存</button>
  <span class="saved" id="saved" role="status" aria-live="polite"></span>
</header>

<div class="shell">
  <section class="list">
    <div class="list-head"><span>回合 / 场景</span><span>状态</span></div>
    <div id="cards"></div>
  </section>
  <section class="detail" id="detail"></section>
</div>

<script>
const DATA = __DATA__;
const RUBRICS = __RUBRICS__;
const KEY = "eval-review-" + DATA.date;
let state = JSON.parse(localStorage.getItem(KEY) || "{}");
let cur = 0, onlyPending = false;

const $ = id => document.getElementById(id);
const esc = t => (t || "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
const plain = t => esc((t || "").replace(/\*\*/g, ""));
const isPending = c => (c.expected_semantic || []).length > 0;
const reviewed = id => {
  const s = state[id] || {};
  return RUBRICS.filter(r => s[r[0]] && s[r[0]].verdict).length;
};

function count() {
  const need = DATA.cases.filter(isPending);
  const done = need.filter(c => reviewed(c.id) === RUBRICS.length).length;
  $("count").textContent = `已评 ${done} / 待评 ${need.length}`;
}

function statusOf(c) {
  if (c.violations.length) return `<span class="st v">违规</span>`;
  if (c.known_issue) return `<span class="st d">已知</span>`;
  if (c.warnings.length) return `<span class="st d">提示</span>`;
  if (isPending(c)) return `<span class="st d">待评</span>`;
  return `<span class="st d">干净</span>`;
}

function renderCards() {
  const shown = DATA.cases.filter(c => !onlyPending || isPending(c));
  if (!shown.length) {
    $("cards").innerHTML = `<div class="empty" style="padding:16px 24px">没有待评回合</div>`;
    return;
  }
  if (!shown.includes(DATA.cases[cur])) cur = DATA.cases.indexOf(shown[0]);
  $("cards").innerHTML = shown.map(c => {
    const i = DATA.cases.indexOf(c);
    const tick = reviewed(c.id) === RUBRICS.length ? " ✓" : "";
    return `<article class="card ${i===cur?'sel':''}" onclick="pick(${i})">
      <div class="card-top">
        <span class="no">${String(c.turn).padStart(2,"0")}</span>
        <span>${esc(c.scene)}${tick}</span>
        ${statusOf(c)}
      </div>
      <div class="msg script">${plain(c.user)}</div>
      <div class="msg agent">${plain(c.reply)}</div>
    </article>`;
  }).join("");
}

function mark(text, spans) {
  if (!spans || !spans.length) return esc(text).replace(/\n/g,"<br>");
  const merged = [];
  spans.slice().sort((a,b)=>a.start-b.start).forEach(s => {
    const last = merged[merged.length-1];
    if (last && s.start <= last.end) {
      last.end = Math.max(last.end, s.end);
      if (s.severity === "violation") last.severity = "violation";
    } else merged.push({start:s.start,end:s.end,severity:s.severity});
  });
  let out = "", cursor = 0;
  merged.forEach(s => {
    out += esc(text.slice(cursor, s.start));
    const style = s.severity === "violation"
      ? "border-bottom:1.5px solid var(--red)" : "border-bottom:1.5px solid #C9A82D";
    out += `<span style="${style}">${esc(text.slice(s.start, s.end))}</span>`;
    cursor = s.end;
  });
  return (out + esc(text.slice(cursor))).replace(/\n/g,"<br>");
}

function renderDetail() {
  const c = DATA.cases[cur];
  const spans = (c.findings || []).filter(f => typeof f.start === "number")
    .map(f => ({start:f.start,end:f.end,severity:f.severity}));

  const checks = (c.findings || []).length
    ? `<ul class="findings">${c.findings.map(f => `<li>
        <span class="sev ${f.severity === "violation" ? "v" : ""}">${f.severity === "violation" ? "违规" : "提示"
        }</span>
        <span><q>${esc(f.evidence)}</q>${
          f.note ? ` <span style="color:var(--ink-3)">— ${esc(f.note)}</span>` : ""
        }</span>
        <span class="rule">${esc(f.rule)}</span>
      </li>`).join("")}</ul>`
    : `<div class="empty">自动检查未命中</div>`;

  const s = state[c.id] || {};
  const rub = RUBRICS.map(([id, name, desc]) => {
    const v = (s[id] && s[id].verdict) || "";
    const b = (val, label, cls="") =>
      `<button class="${v===val?'on':''} ${cls}" onclick="vote('${c.id}','${id}','${val}')">${label}</button>`;
    return `<div class="rubric">
      <div class="r-head"><b>${name}</b><span>${id}</span></div>
      <p class="r-desc">${desc}</p>
      <div class="seg">${b("pass","通过")}${b("fail","不通过","fail")}${b("uncertain","不确定")}</div>
      <input class="r-note" value="${esc((s[id] && s[id].note) || "")}"
        placeholder="依据（选「不通过」时必填）"
        oninput="note('${c.id}','${id}',this.value)">
    </div>`;
  }).join("");

  $("detail").innerHTML = `
    <div class="kicker">${c.id} / 第 ${c.turn} 轮 / ${esc(c.scene)}</div>
    <div class="row script"><span class="who">脚本</span><p>${plain(c.user).replace(/\n/g,"<br>")}</p></div>
    <div class="row agent"><span class="who">Agent</span><p>${mark(c.reply, spans)}</p></div>
    <div class="toolbar">${
      Object.entries(c.tools || {}).map(([k,v]) => `<span>${esc(k)} ×${v}</span>`).join("")
      || "<span>无工具调用</span>"
    }</div>
    <div class="sec">
      <div class="sec-head"><h2>自动检查</h2><em>L1–L3 · 代码判定</em></div>
      ${checks}
    </div>
    <div class="sec">
      <div class="sec-head"><h2>人工判定</h2><em>L4 · 三点量表</em></div>
      ${rub}
    </div>`;
  count();
}

function pick(i) {
  cur = i; renderCards(); renderDetail();
  if (window.innerWidth <= 900) {
    document.getElementById("detail").scrollIntoView({behavior:"smooth", block:"start"});
  }
}
function vote(cid, rid, verdict) {
  state[cid] = state[cid] || {};
  state[cid][rid] = {...(state[cid][rid] || {}), verdict, ts:new Date().toISOString()};
  localStorage.setItem(KEY, JSON.stringify(state));
  renderCards(); renderDetail();
}
function note(cid, rid, text) {
  state[cid] = state[cid] || {};
  state[cid][rid] = {...(state[cid][rid] || {}), note:text};
  localStorage.setItem(KEY, JSON.stringify(state));
}

$("only").onchange = e => { onlyPending = e.target.checked; renderCards(); };

// ── 署名：跟着浏览器走，换人换名，避免两个人的标注互相覆盖 ──────────
const WHO_KEY = "eval-review-who";
let who = localStorage.getItem(WHO_KEY) || "";
$("who").value = who;
$("who").oninput = e => { who = e.target.value.trim(); localStorage.setItem(WHO_KEY, who); };
$("who").onchange = () => { if (!Object.keys(state).length) restore(); };

let msgTimer = 0;
function msg(t, bad) {
  const el = $("saved");
  el.textContent = t;
  el.style.color = bad ? "#C8102E" : "";
  clearTimeout(msgTimer);
  // 手机上是浮在内容上的黑条，不能常驻；桌面是顶栏内联文字，可以留着
  if (window.innerWidth <= 640) {
    msgTimer = setTimeout(() => { el.textContent = ""; }, 3000);
  }
}

// 把当前判定摊平成行：一行 = 一个用例 × 一条 rubric
function rows() {
  const out = [];
  DATA.cases.forEach(c => Object.entries(state[c.id] || {}).forEach(([rid, v]) => {
    out.push({case_id: c.id, turn: c.turn, rubric: rid,
              verdict: v.verdict || "", note: v.note || "", at: v.ts || ""});
  }));
  return out;
}

// 门禁：判「不通过」必须能指回原句，否则校准阶段只能当噪声
function blockingIssues() {
  const miss = [];
  DATA.cases.forEach(c => Object.entries(state[c.id] || {}).forEach(([rid, v]) => {
    if (v.verdict === "fail" && !(v.note || "").trim()) miss.push(c.id + " / " + rid);
  }));
  return miss;
}

$("save").onclick = async () => {
  if (!who) { $("who").focus(); msg("先填署名", true); return; }
  const miss = blockingIssues();
  if (miss.length) {
    msg("「不通过」缺依据 " + miss.length + " 条", true);
    alert("这些「不通过」还没写依据：\n" + miss.slice(0, 8).join("\n")
      + (miss.length > 8 ? "\n…" : "") + "\n\n补一句再保存。");
    return;
  }
  const payload = {annotator: who, date: DATA.date, labels: rows()};

  // 由本地服务打开 → 直接落盘；file:// 双击打开 → 退化为下载，仍离线可用
  if (location.protocol === "file:") {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([payload.labels.map(r => JSON.stringify(r)).join("\n")],
                                          {type:"application/jsonl"}));
    a.download = `labels-${DATA.date}.${who}.jsonl`;
    a.click();
    msg("已下载 · 放入 data/labels/");
    return;
  }
  msg("保存中…");
  try {
    const r = await fetch("/labels", {method: "POST",
      headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)});
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || r.status);
    msg("已存 " + j.saved + " 条");
  } catch (e) {
    msg("保存失败 · " + e.message, true);
  }
};

// 由服务打开时，先取回这个人上次存的，换机器/清缓存不至于白标
async function restore() {
  if (location.protocol === "file:" || !who) return;
  try {
    const r = await fetch("/labels?annotator=" + encodeURIComponent(who));
    if (!r.ok) return;
    const j = await r.json();
    if (!j.labels || !j.labels.length) return;
    if (Object.keys(state).length) return;   // 本地已有，不覆盖
    j.labels.forEach(l => {
      state[l.case_id] = state[l.case_id] || {};
      state[l.case_id][l.rubric] = {verdict: l.verdict, note: l.note, ts: l.at};
    });
    localStorage.setItem(KEY, JSON.stringify(state));
    renderCards(); renderDetail(); count();
    msg("已取回 " + j.labels.length + " 条");
  } catch (e) { /* 取不回就算了，不影响标注 */ }
}

renderCards(); renderDetail(); count(); restore();
</script>
</body>
</html>"""


def render(payload: dict) -> str:
    data = json.dumps(payload, ensure_ascii=False)
    rubrics = json.dumps(RUBRIC_LABELS, ensure_ascii=False)
    return (
        TEMPLATE.replace("__PICO__", _pico())
        .replace("__DATA__", data)
        .replace("__RUBRICS__", rubrics)
        .replace("__DATE__", str(payload.get("date", "")))
        .replace("__TOTAL__", str(len(payload.get("cases", []))))
    )
