#!/usr/bin/env python3
"""Arena 工作台 - one local workbench, no build step, no framework, no CDN.

    python3 arena-desk/workbench.py               # http://127.0.0.1:17865
    python3 arena-desk/workbench.py --port 19000 --open
    python3 arena-desk/workbench.py --refresh     # rebuild the git ledger first

Design rules that keep this usable on a machine without internet
----------------------------------------------------------------
* stdlib only (http.server); the UI is one HTML string, so a fresh clone runs.
* every number on screen is read from a JSON file that came from git or from the
  Drive connector - the workbench never invents data, it renders ``data/*.json``.
* read-only by default.  The only POST endpoints are the ones that shell out to
  ``tools/desk.py`` (dispatch / wait), and they need ``--allow-dispatch``.
* binds 0.0.0.0 when asked (``--host 0.0.0.0``) so the Arena preview / a phone
  on the same Wi-Fi can open it; ``127.0.0.1`` is the default because this box
  holds job payloads and local paths.

Tabs: 总览 / 对话 / 提示词 / 台式机 / 硬盘 / 尺寸规矩 / 空间 / Skills
"""

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
DATA = os.path.join(HERE, "data")
VERSION = "1.0.0"


# --------------------------------------------------------------------- data
def load(name, default=None):
    path = os.path.join(DATA, name)
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError:
        return default


def read_text(rel):
    path = os.path.join(HERE, rel)
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as fh:
        return fh.read()


SKILL_CACHE = {}


def skills():
    """Every skills/<name>/SKILL.md in this repo, parsed from its front matter."""
    found = []
    base = os.path.join(HERE, "skills")
    if not os.path.isdir(base):
        return found
    for name in sorted(os.listdir(base)):
        path = os.path.join(base, name, "SKILL.md")
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        meta = {"name": name, "description": "", "when": "", "scripts": [], "refs": []}
        m = re.search(r"^---\n(.*?)\n---", text, re.S)
        if m:
            for line in m.group(1).splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    if k.strip() in ("name", "description"):
                        meta[k.strip()] = v.strip()
        meta["title"] = meta["description"].split("。")[0][:110] or name
        for sub in ("scripts", "references"):
            folder = os.path.join(base, name, sub)
            if os.path.isdir(folder):
                meta["scripts" if sub == "scripts" else "refs"] = sorted(
                    f for f in os.listdir(folder) if not f.startswith("."))
        meta["body"] = text
        found.append(meta)
    return found


def repo_facts():
    """git is the source of truth; never guess a branch or a sha."""
    def git(*args):
        try:
            out = subprocess.run(("git",) + args, cwd=ROOT, capture_output=True,
                                 text=True, timeout=20)
            return out.stdout.strip() if out.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""
    return {
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "head": git("rev-parse", "--short", "HEAD"),
        "subject": git("log", "-1", "--pretty=%s"),
        "remote": git("config", "--get", "remote.origin.url"),
        "dirty": bool(git("status", "--porcelain")),
        "root": ROOT,
    }


def doctor():
    """Live desk state, via the one client that already speaks the protocol."""
    script = os.path.join(ROOT, "tools", "desk.py")
    if not os.path.exists(script):
        return {"ok": False, "error": "tools/desk.py not in this checkout"}
    try:
        out = subprocess.run([sys.executable, script, "doctor"], cwd=ROOT,
                             capture_output=True, text=True, timeout=120)
        text = out.stdout
        start = text.find("{")
        if start < 0:
            return {"ok": False, "error": (out.stderr or "doctor printed no JSON")[:400]}
        data = json.loads(text[start:])
        data["ok"] = True
        return data
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": str(exc)[:400]}


# --------------------------------------------------------------------- API
def api_state():
    conv = load("conversations.json", {"summary": {}, "sessions": []})
    return {
        "version": VERSION,
        "repo": repo_facts(),
        "conversations": conv,
        "prompts": load("prompt-ledger.json", {"items": []}),
        "drive": load("drive-plan.json", {"targets": [], "moves": []}),
        "drive_source": load("drive-root-20261208.json", {"items": []}),
        "repos": load("repos.json", {"items": []}),
        "disk": load("disk-reclaim.json", {"items": []}),
        "skills": [{k: v for k, v in s.items() if k != "body"} for s in skills()],
        "spec_md": read_text("docs/SIZE-RULES-zh.md"),
        "sheet": _sheet_url(),
    }


def _sheet_url():
    for rel in ("media/demo/out/preview.jpg", "media/preview.jpg"):
        if os.path.exists(os.path.join(HERE, rel)):
            return "/files/" + rel
    return ""


def dispatch(kind, note, extra=None):
    script = os.path.join(ROOT, "tools", "desk.py")
    args = [sys.executable, script, "run", kind, "--timeout", "300",
            "--no-wait", "--note", note or ("workbench " + VERSION)]
    if extra:
        args += ["--json", json.dumps(extra)]
    out = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=180)
    try:
        payload = json.loads(out.stdout[out.stdout.find("{"):])
    except ValueError:
        payload = {"status": "error", "raw": (out.stdout + out.stderr)[-600:]}
    return payload


# ---------------------------------------------------------------------- HTML
def html():
    return """<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Arena 工作台</title>
<style>
:root{
  --bg:#0b0e14; --bg2:#121722; --card:#151b27; --line:#232b3a; --ink:#e6ebf5;
  --dim:#8b97ad; --accent:#63b3ed; --ok:#48bb78; --warn:#ecc94b; --bad:#fc8181;
  --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;
}
html[data-theme="light"]{
  --bg:#f6f7fb; --bg2:#ffffff; --card:#ffffff; --line:#e2e8f0; --ink:#1a202c;
  --dim:#64748b; --accent:#2b6cb0; --ok:#2f855a; --warn:#b7791f; --bad:#c53030;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC","Microsoft YaHei",sans-serif}
header{position:sticky;top:0;z-index:9;background:color-mix(in srgb,var(--bg) 88%,transparent);
  backdrop-filter:blur(12px);border-bottom:1px solid var(--line)}
.bar{display:flex;gap:14px;align-items:center;padding:12px 20px;flex-wrap:wrap}
.brand{font-weight:700;letter-spacing:.3px}
.brand small{color:var(--dim);font-weight:400;margin-left:6px}
nav{display:flex;gap:4px;flex-wrap:wrap;padding:0 14px 10px}
nav button{background:transparent;border:1px solid transparent;color:var(--dim);
  padding:6px 12px;border-radius:999px;cursor:pointer;font-size:13px}
nav button:hover{color:var(--ink);border-color:var(--line)}
nav button.on{background:var(--accent);color:#fff;border-color:var(--accent)}
main{padding:20px;max-width:1280px;margin:0 auto}
.grid{display:grid;gap:14px;grid-template-columns:repeat(auto-fill,minmax(240px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px}
.kpi{font-size:30px;font-weight:700;line-height:1.2}
.lbl{color:var(--dim);font-size:12px;text-transform:uppercase;letter-spacing:.6px}
h2{font-size:16px;margin:22px 0 10px}
h3{font-size:14px;margin:0 0 8px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--dim);font-weight:600;font-size:12px}
code,.mono{font-family:var(--mono);font-size:12px}
pre{background:var(--bg2);border:1px solid var(--line);border-radius:10px;padding:12px;
  overflow:auto;font-family:var(--mono);font-size:12px;margin:0}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;
  border:1px solid var(--line);color:var(--dim)}
.ok{color:var(--ok);border-color:color-mix(in srgb,var(--ok) 45%,transparent)}
.warn{color:var(--warn);border-color:color-mix(in srgb,var(--warn) 45%,transparent)}
.bad{color:var(--bad);border-color:color-mix(in srgb,var(--bad) 45%,transparent)}
button.act{background:var(--accent);color:#fff;border:0;padding:7px 13px;border-radius:9px;
  cursor:pointer;font-size:13px}
button.ghost{background:transparent;color:var(--ink);border:1px solid var(--line);
  padding:6px 12px;border-radius:9px;cursor:pointer;font-size:13px}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.tree{list-style:none;padding-left:0;margin:0}
.tree li{border-bottom:1px dashed var(--line);padding:6px 0}
.muted{color:var(--dim)}
img.sheet{width:100%;border-radius:12px;border:1px solid var(--line)}
.hide{display:none}
.split{display:grid;gap:14px;grid-template-columns:1.05fr .95fr}
@media(max-width:900px){.split{grid-template-columns:1fr}}
.tag{font-family:var(--mono);font-size:11px;color:var(--dim)}
footer{color:var(--dim);font-size:12px;padding:26px 20px;text-align:center}
</style></head><body>
<header>
  <div class="bar">
    <div class="brand">Arena 工作台 <small id="ver"></small></div>
    <span class="pill" id="repo"></span>
    <span class="pill" id="deskpill">desk …</span>
    <span style="flex:1"></span>
    <button class="ghost" id="theme">主题</button>
    <button class="ghost" id="reload">刷新</button>
  </div>
  <nav id="nav"></nav>
</header>
<main id="main"></main>
<footer>数据全部来自 git 信箱回执与 Google Drive 连接器；未知的数字一律标「未验证」，不猜。</footer>
<script>
const S = {state:null, tab:'overview'};
const TABS = [
  ['overview','总览'],['conv','对话台账'],['prompt','提示词'],
  ['desk','台式机 · Muse'],['drive','硬盘整理'],['spec','尺寸规矩'],
  ['disk','台式机空间'],['skill','Skills']
];
const el=(t,c,h)=>{const e=document.createElement(t);if(c)e.className=c;if(h!=null)e.innerHTML=h;return e;};
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const num=n=>(n==null?'—':Number(n).toLocaleString());

async function boot(){
  document.getElementById('theme').onclick=()=>{
    const r=document.documentElement;
    const next = r.dataset.theme==='light'?'dark':'light';
    r.dataset.theme=next; localStorage.setItem('arena-theme',next);
  };
  if(localStorage.getItem('arena-theme')) document.documentElement.dataset.theme=localStorage.getItem('arena-theme');
  document.getElementById('reload').onclick=()=>load(true);
  const nav=document.getElementById('nav');
  TABS.forEach(([k,label])=>{
    const b=el('button',k===S.tab?'on':'',label);
    b.onclick=()=>{S.tab=k;[...nav.children].forEach(c=>c.className='');b.className='on';render();};
    nav.appendChild(b);
  });
  await load();
}
async function load(live){
  const r=await fetch('/api/state'+(live?'?doctor=1':''));
  S.state=await r.json();
  const rep=S.state.repo||{};
  document.getElementById('ver').textContent='v'+S.state.version;
  document.getElementById('repo').textContent=(rep.branch||'?')+' @ '+(rep.head||'?')+(rep.dirty?' · dirty':'');
  document.getElementById('repo').className='pill '+(rep.dirty?'warn':'ok');
  if(live||!S.desk){ S.desk='loading…'; }
  document.getElementById('deskpill').textContent='desk '+(S.desk==='loading…'?'…':S.desk);
  render();
  if(live || !window.__doctorLoaded){
    window.__doctorLoaded=true;
    const d=await (await fetch('/api/doctor')).json();
    S.desk = d.ok ? ((d.desk||'?')+' '+(d.alive?'alive':'DOWN')) : '未连接';
    document.getElementById('deskpill').textContent='desk '+S.desk;
    document.getElementById('deskpill').className='pill '+(d.ok&&d.alive?'ok':'bad');
    if(S.tab==='desk') renderDesk(d);
    S.doctor=d;
  }
}
function render(){
  const m=document.getElementById('main'); m.innerHTML='';
  const fn={overview:renderOverview,conv:renderConv,prompt:renderPrompt,desk:renderDeskTab,
    drive:renderDrive,spec:renderSpec,disk:renderDisk,skill:renderSkill}[S.tab];
  fn(m);
}
/* ---------------- overview ---------------- */
function renderOverview(m){
  const s=S.state, c=s.conversations.summary||{};
  m.appendChild(el('h2',null,'一句话状态'));
  const g=el('div','grid');
  const kpi=(label,val,cls)=>g.appendChild(el('div','card',
    '<div class="lbl">'+esc(label)+'</div><div class="kpi '+(cls||'')+'">'+val+'</div>'));
  kpi('会话（arena 分支）',num(c.sessions));
  kpi('派给台式机的任务',num(c.jobs));
  kpi('台式机回执总数',num(c.receipts_in_mailbox));
  kpi('失败 / 不支持',num((c.by_status||{}).fail||0)+' / '+num((c.by_status||{}).unsupported||0),'bad');
  kpi('待归档 Drive 项',num((s.drive.counts||{}).items));
  kpi('Skills',num((s.skills||[]).length));
  m.appendChild(g);

  m.appendChild(el('h2',null,'任务类型分布（真实回执）'));
  const kinds=Object.entries(c.by_kind||{});
  const t=el('table','','<tr><th>kind</th><th>次数</th><th>说明</th></tr>');
  const zh={ping:'探活',selfcheck:'18 项自检',smoke:'GROMACS 烟测',sync:'同步/重部署',
    gmx:'gmx 子命令',deskdiag:'桌面诊断',deskfix:'修复触发器',pipeline:'Martini 3 全链路',
    files:'F 盘迁移',comic:'漫画',video:'文生视频',douyin:'抖音取原片',
    browser:'无头浏览器',comfy:'ComfyUI 出图',shell:'受控 shell'};
  kinds.forEach(([k,v])=>t.appendChild(el('tr',null,
    '<td><code>'+esc(k)+'</code></td><td>'+v+'</td><td class="muted">'+esc(zh[k]||'')+'</td>')));
  m.appendChild(t);

  m.appendChild(el('h2',null,'这台机器怎么接进来的（三条命令）'));
  m.appendChild(el('pre',null,
    'python3 tools/desk.py doctor                        # 活着吗\\n'+
    'python3 tools/desk.py run ping --timeout 300        # 派一单，收回执\\n'+
    'cat arena-desk/README.md                            # 工作台自己的说明书'));
  m.appendChild(el('h2',null,'总预览图（尺寸规矩的产物）'));
  if(s.sheet) m.appendChild(el('img','sheet','')).src=s.sheet;
  else m.appendChild(el('p','muted','还没有生成预览图：跑一次 imagespec.py demo。'));
}
/* ---------------- conversations ---------------- */
function renderConv(m){
  const conv=S.state.conversations, s=conv.summary||{};
  m.appendChild(el('h2',null,'按天 × 类型（谁在什么时候派了什么）'));
  const days=Object.entries(s.by_day||{});
  const t=el('table','','<tr><th>日期</th><th>分布</th></tr>');
  days.forEach(([d,c])=>t.appendChild(el('tr',null,'<td class="mono">'+esc(d)+'</td><td>'+
    Object.entries(c).map(([k,v])=>'<span class="pill">'+esc(k)+' ×'+v+'</span>').join(' ')+'</td>')));
  m.appendChild(t);

  m.appendChild(el('h2',null,'会话台账（每条 job id 都能在 git 里查到）'));
  (conv.sessions||[]).filter(x=>x.job_count>0).forEach(sess=>{
    const box=el('div','card','<h3><code>arena/'+esc(sess.session)+'</code> <span class="pill">'+
      sess.job_count+' 单</span> <span class="pill ok">答 '+sess.answered+'</span>'+
      (sess.failed?' <span class="pill bad">失败 '+sess.failed+'</span>':'')+'</h3>');
    const inner=el('table','','<tr><th>job id</th><th>kind</th><th>状态</th><th>回执摘要</th></tr>');
    sess.jobs.forEach(j=>{
      const cls=j.status==='ok'?'ok':(j.status==='queued'?'warn':'bad');
      inner.appendChild(el('tr',null,'<td class="mono">'+esc(j.id)+'</td><td><code>'+esc(j.kind)+
        '</code><div class="muted">'+esc(j.kind_zh)+'</div></td><td><span class="pill '+cls+'">'+
        esc(j.status)+'</span></td><td class="muted">'+esc(j.summary||j.note||'—')+'</td>'));
    });
    box.appendChild(inner); m.appendChild(box);
  });
}
/* ---------------- prompts ---------------- */
function renderPrompt(m){
  const items=(S.state.prompts||{}).items||[];
  m.appendChild(el('h2',null,'这轮对话的提示词台账（第 5 条要求的「记录提示词」）'));
  m.appendChild(el('p','muted','每条都含：原话 → 我的解读 → 状态 → 证据 → 复刻命令。新对话直接照 repro 跑。'));
  items.forEach(p=>{
    const c=el('div','card');
    c.innerHTML='<div class="row"><span class="tag">'+esc(p.id)+'</span><h3 style="margin:0">'+
      esc(p.ask)+'</h3><span class="pill '+(p.status.startsWith('已完成')?'ok':'warn')+'">'+
      esc(p.status)+'</span></div>'+
      '<p class="muted" style="margin:8px 0 6px">意图：'+esc(p.intent)+'</p>'+
      '<p style="margin:0 0 6px"><b>证据</b>：'+esc(p.evidence)+'</p>'+
      '<pre>'+esc(p.repro)+'</pre>'+(p.skill?'<p class="tag">skill: '+esc(p.skill)+'</p>':'');
    m.appendChild(c);
  });
}
/* ---------------- desk / muse ---------------- */
function renderDeskTab(m){ renderDesk(S.doctor||{},m); }
function renderDesk(d,m){
  m=m||document.getElementById('main');
  if(m.dataset.done==='1'){ return; }
  m.innerHTML=''; m.dataset.done='1';
  m.appendChild(el('h2',null,'台式机 DESKTOP-IEUDGS5（git 信箱通道）'));
  const g=el('div','grid');
  const card=(l,v,cls)=>g.appendChild(el('div','card','<div class="lbl">'+l+'</div><div class="kpi '+
    (cls||'')+'">'+v+'</div>'));
  if(!d.ok){
    card('状态','未连接','bad');
    g.appendChild(el('div','card','<div class="lbl">原因</div><pre>'+esc(d.error||'')+'</pre>'));
  }else{
    card('存活',d.alive?'alive':'DOWN',d.alive?'ok':'bad');
    card('心跳',(d.heartbeat_age_minutes??'—')+' 分钟');
    card('worker 报告',(d.worker_report_age_minutes??'—')+' 分钟');
    card('机器自己的提交',(d.desk_commit_age_minutes??'—')+' 分钟');
    card('它轮询的分支','<code>'+esc(d.desk_branch||'?')+'</code>');
    card('支持的 kind',((d.worker_caps||{}).kinds||[]).length);
  }
  m.appendChild(g);
  if(d.ok){
    m.appendChild(el('h2',null,'它能干的活（读自 worker 源码，不是猜的）'));
    m.appendChild(el('p','mono',((d.worker_caps||{}).kinds||[]).join(' · ')));
  }

  m.appendChild(el('h2',null,'派单（可选，需要 --allow-dispatch 启动）'));
  const row=el('div','row');
  const sel=el('select'); sel.style.cssText='padding:7px;border-radius:9px;background:var(--bg2);color:var(--ink);border:1px solid var(--line)';
  ['ping','deskdiag','selfcheck','files','sync'].forEach(k=>sel.appendChild(el('option',null,k)));
  const note=el('input'); note.placeholder='note（会写进工单，方便以后查）';
  note.style.cssText='padding:7px 10px;border-radius:9px;border:1px solid var(--line);background:var(--bg2);color:var(--ink);min-width:260px';
  const btn=el('button','act','派单');
  const out=el('pre',null,'');
  btn.onclick=async()=>{
    btn.disabled=true; out.textContent='派单中…';
    const r=await fetch('/api/dispatch',{method:'POST',headers:{'content-type':'application/json'},
      body:JSON.stringify({kind:sel.value,note:note.value})});
    out.textContent=JSON.stringify(await r.json(),null,2); btn.disabled=false;
  };
  row.append(sel,note,btn); m.appendChild(row); m.appendChild(out);

  m.appendChild(el('h2',null,'Muse · Tailscale 快速通道'));
  m.appendChild(el('div','card',
    '<p style="margin:0 0 8px">Muse 与台式机在同一个 tailnet 里（Muse 现在登录在手机上）。'+
    'git 信箱是队列本体，Tailscale 只是低延迟 poke：<b>传的只有「该拉取了」这一个比特</b>，'+
    '任务内容永远在仓库里。</p>'+
    '<pre>powershell -File arena-desk\\\\scripts\\\\muse_bridge.ps1 -Action status\\n'+
    'powershell -File arena-desk\\\\scripts\\\\muse_bridge.ps1 -Action poke -Target muse\\n'+
    'bash arena-desk/scripts/muse_bridge.sh poke muse     # 笔记本 / WSL / 手机 Termux</pre>'+
    '<p class="muted" style="margin:8px 0 0">云端沙箱出网只放行 github/pypi/npm，'+
    '所以这个通道必须在台式机 / 笔记本本机跑，不能从这个网页里打。</p>'));

  m.appendChild(el('h2',null,'断联/重启后一键唤醒笔记本'));
  m.appendChild(el('div','card',
    '<pre>powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\\\\scripts\\\\wake_laptop.ps1 -Status\\n'+
    'powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\\\\scripts\\\\wake_laptop.ps1\\n'+
    'powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\\\\scripts\\\\wake_laptop.ps1 -DisableOldAutostart</pre>'+
    '<p class="muted" style="margin:8px 0 0">第三条关掉旧 Arena Desk 的开机自启（注册表 Run、启动文件夹、'+
    'ArenaDesk 计划任务三处都清）；新工作台<b>故意不注册自启</b>，需要时再开。</p>'));
}
/* ---------------- drive ---------------- */
function renderDrive(m){
  const p=S.state.drive||{}, c=p.counts||{};
  m.appendChild(el('h2',null,'Google Drive 根目录 → 按月份归档（方案，未搬动）'));
  m.appendChild(el('div','grid',
    '<div class="card"><div class="lbl">根目录平铺</div><div class="kpi">'+num(c.items)+'</div></div>'+
    '<div class="card"><div class="lbl">将变成</div><div class="kpi">'+num(c.targets)+' 个文件夹</div></div>'+
    '<div class="card"><div class="lbl">月份</div><div class="kpi">'+(p.months||[]).join(' · ')+'</div></div>'));
  (p.warnings||[]).forEach(w=>m.appendChild(el('div','card',
    '<span class="pill bad">必须先处理</span> <code>'+esc(w.name)+'</code><p class="muted" style="margin:6px 0 0">'+esc(w.why)+'</p>')));
  m.appendChild(el('h2',null,'拟建文件夹与归入项'));
  const t=el('table','','<tr><th>目标路径</th><th>数量</th><th>归入</th></tr>');
  (p.targets||[]).forEach(x=>{
    t.appendChild(el('tr',null,'<td><code>'+esc(x.path)+'</code></td><td>'+x.count+'</td><td class="muted">'+
      x.items.map(i=>esc(i.name)).join('、')+'</td>'));
  });
  m.appendChild(t);
  m.appendChild(el('p','muted','规则：<code>YYYY-MM/&lt;桶&gt;/原名</code>；月份取文件名里的 YYYY-MM-DD，'+
    '否则用 modifiedTime；日期不详单列。执行时只 move 不删除。'));
}
/* ---------------- specs ---------------- */
function renderSpec(m){
  m.appendChild(el('h2',null,'尺寸规矩（壁纸 / 表情包 / 手机壁纸）'));
  const s=S.state.sheet;
  if(s) m.appendChild(el('img','sheet','')).src=s;
  const md=S.state.spec_md||'';
  const t=el('table','','<tr><th>产物</th><th>尺寸</th><th>规则</th></tr>');
  [['桌面壁纸','3840×2160 (16:9)','4K 超清；非 16:9 先居中裁切，绝不拉伸'],
   ['手机壁纸','1290×2796 (9:19.5)','微信/抖音聊天背景同款比例'],
   ['表情包','1080×1080 (1:1)','方形、无 UI、无文字；裁切保留人脸（垂直偏上 42%）'],
   ['总预览图','每批 1 张','4 列拼版 + 每张文件名，随批次一起上传'],
   ['清单','manifest.json','sha256 + 尺寸 + 缩放倍数，上传前必须存在']]
   .forEach(r=>t.appendChild(el('tr',null,r.map((c,i)=>'<td'+(i===1?' class="mono"':'')+'>'+esc(c)+'</td>').join(''))));
  m.appendChild(t);
  m.appendChild(el('h2',null,'一条命令复刻'));
  m.appendChild(el('pre',null,
    'python3 arena-desk/scripts/imagespec.py demo  --in 素材/ --out 成品/ --kind wallpaper\\n'+
    'python3 arena-desk/scripts/imagespec.py apply --in 素材/ --out 成品/ --kind sticker\\n'+
    'python3 arena-desk/scripts/imagespec.py sheet --in 成品/ --out 总预览图.jpg --cols 4\\n'+
    'python3 arena-desk/scripts/imagespec.py verify --in 成品/ --kind wallpaper'));
  if(md) m.appendChild(el('details',null,'<summary class="muted">完整文字版规矩（docs/SIZE-RULES-zh.md）</summary><pre>'+esc(md)+'</pre>'));
}
/* ---------------- disk ---------------- */
function renderDisk(m){
  const items=(S.state.disk||{}).items||[];
  m.appendChild(el('h2',null,'台式机空间：可安全回收清单'));
  if(!items.length){
    m.appendChild(el('div','card','<p style="margin:0">还没有实跑数据。台式机在线时执行：</p>'+
      '<pre>python3 tools/desk.py run files --timeout 600 --json \\'{"action":"survey"}\\'</pre>'+
      '<p class="muted" style="margin:8px 0 0">分级规则见 docs/DISK-RECLAIM-zh.md：'+
      '<b>安全删</b>（可重建缓存）/ <b>先归档再删</b>（权重、轨迹）/ <b>别碰</b>（结果、凭据）。</p>'));
    return;
  }
  const t=el('table','','<tr><th>路径</th><th>大小</th><th>分级</th><th>理由</th></tr>');
  items.forEach(i=>t.appendChild(el('tr',null,'<td class="mono">'+esc(i.path)+'</td><td>'+esc(i.size)+
    '</td><td><span class="pill '+(i.level==='safe'?'ok':(i.level==='archive'?'warn':'bad'))+'">'+
    esc(i.level)+'</span></td><td class="muted">'+esc(i.why)+'</td>')));
  m.appendChild(t);
}
/* ---------------- skills ---------------- */
function renderSkill(m){
  m.appendChild(el('h2',null,'Skills 库（新对话复制即用）'));
  m.appendChild(el('p','muted','每个 skill 是一份 SKILL.md：何时用、怎么跑、硬边界。放在 arena-desk/skills/。'));
  (S.state.skills||[]).forEach(sk=>{
    const c=el('div','card');
    c.innerHTML='<h3>'+esc(sk.name)+'</h3><p style="margin:0 0 8px">'+esc(sk.description)+'</p>'+
      (sk.scripts.length?'<p class="tag">scripts: '+sk.scripts.map(esc).join(', ')+'</p>':'')+
      (sk.refs.length?'<p class="tag">references: '+sk.refs.map(esc).join(', ')+'</p>':'')+
      '<button class="ghost" data-skill="'+esc(sk.name)+'">查看全文</button><pre class="hide"></pre>';
    c.querySelector('button').onclick=async()=>{
      const pre=c.querySelector('pre');
      if(pre.textContent){pre.classList.toggle('hide');return;}
      const r=await (await fetch('/api/skill?name='+encodeURIComponent(sk.name))).json();
      pre.textContent=r.body||'(空)'; pre.classList.remove('hide');
    };
    m.appendChild(c);
  });
  m.appendChild(el('h2',null,'推荐的开源仓库（星数为 2026-12-08 实测）'));
  const t=el('table','','<tr><th>仓库</th><th>星</th><th>用途</th></tr>');
  ((S.state.repos||{}).items||[]).forEach(r=>t.appendChild(el('tr',null,
    '<td><a href="'+esc(r.url)+'" target="_blank" rel="noreferrer"><code>'+esc(r.repo)+'</code></a></td>'+
    '<td>'+num(r.stars)+'</td><td class="muted">'+esc(r.use)+'</td>')));
  m.appendChild(t);
}
boot();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "ArenaWorkbench/" + VERSION
    allow_dispatch = False

    def log_message(self, fmt, *args):        # keep the console readable
        sys.stderr.write("workbench %s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.send_header("cache-control", "no-store")
        # the Arena preview embeds this page in an iframe of another origin
        self.send_header("x-frame-options", "ALLOWALL")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        query = self.path.split("?")[1] if "?" in self.path else ""
        if path in ("/", "/index.html"):
            return self._send(200, html(), "text/html; charset=utf-8")
        if path == "/api/state":
            return self._send(200, json.dumps(api_state(), ensure_ascii=False, default=str))
        if path == "/api/doctor":
            return self._send(200, json.dumps(doctor(), ensure_ascii=False))
        if path == "/api/skill":
            name = ""
            for part in query.split("&"):
                if part.startswith("name="):
                    name = part[5:]
            for sk in skills():
                if sk["name"] == name:
                    return self._send(200, json.dumps({"name": name, "body": sk["body"]},
                                                      ensure_ascii=False))
            return self._send(404, json.dumps({"error": "no such skill"}))
        if path.startswith("/files/"):
            rel = path[len("/files/"):]
            full = os.path.abspath(os.path.join(HERE, rel))
            if not full.startswith(HERE + os.sep) or not os.path.exists(full):
                return self._send(404, json.dumps({"error": "not found"}))
            ctype = "image/jpeg" if full.lower().endswith((".jpg", ".jpeg")) else \
                    "image/png" if full.lower().endswith(".png") else "application/octet-stream"
            with open(full, "rb") as fh:
                return self._send(200, fh.read(), ctype)
        return self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if self.path.split("?")[0] != "/api/dispatch":
            return self._send(404, json.dumps({"error": "not found"}))
        if not self.allow_dispatch:
            return self._send(403, json.dumps({
                "error": "read-only mode: restart with --allow-dispatch to queue real jobs"}))
        length = int(self.headers.get("content-length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._send(400, json.dumps({"error": "bad json"}))
        kind = str(body.get("kind") or "ping")
        if not re.match(r"^[a-z]{2,12}$", kind):
            return self._send(400, json.dumps({"error": "bad kind"}))
        return self._send(200, json.dumps(dispatch(kind, str(body.get("note") or "")),
                                          ensure_ascii=False))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Arena workbench (local, stdlib only)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=17865)
    ap.add_argument("--open", action="store_true", help="open a browser tab")
    ap.add_argument("--allow-dispatch", action="store_true",
                    help="enable POST /api/dispatch (queues real mailbox jobs)")
    ap.add_argument("--refresh", action="store_true", help="rebuild the git ledger first")
    args = ap.parse_args(argv)

    if args.refresh:
        script = os.path.join(HERE, "scripts", "build_ledger.py")
        subprocess.run([sys.executable, script], cwd=ROOT, check=False)

    Handler.allow_dispatch = args.allow_dispatch
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    url = "http://%s:%d/" % ("127.0.0.1" if args.host in ("0.0.0.0", "") else args.host,
                             args.port)
    print("arena-desk workbench %s" % VERSION)
    print("  serving %s  (repo %s)" % (url, ROOT))
    if args.allow_dispatch:
        print("  dispatch ENABLED - POST /api/dispatch queues real jobs")
    else:
        print("  read-only (pass --allow-dispatch to let the UI queue jobs)")
    if args.open:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
