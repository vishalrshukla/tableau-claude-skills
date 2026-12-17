#!/usr/bin/env python3
"""
Write the two artifact pages for a data-source-only run:

  KPI_Dashboard.html            every KPI with its value, monthly trend and breakdowns
                                (from kpi_snapshot.json), its BRD definition and SQL
  Semantic_Layer_Explorer.html  the semantic layer: diagram, datasets and fields (searchable),
                                KPI metrics with SQL, relationships, data sources, open items

Both are single self-contained HTML files (data embedded, no network needed except Google
Fonts), so they can be published as Claude artifacts or opened from disk.

Usage:
    python render_artifact_pages.py --snapshot artifacts/kpi_snapshot.json --plan semantic/semantic_plan.json \
        --model semantic/<name>.ossie.yaml [--diagram semantic/Semantic_Layer.png] [--title "..."] --out-dir artifacts/
"""
import argparse
import base64
import html
import json
import os

import yaml

FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" '
         'href="https://fonts.gstatic.com" crossorigin><link href="https://fonts.googleapis.com/css2?'
         'family=Inter:wght@400;500;600&family=Space+Grotesk:wght@500;600;700&display=swap" rel="stylesheet">')

BASE_CSS = """
:root{color-scheme:light dark;--bg:light-dark(#dff1f7,#06222e);--card:light-dark(#ffffff,#0c3242);--ink:light-dark(#06222e,#e6f4f9);
--soft:light-dark(#3d5a66,#9fc2cf);--line:light-dark(#b9dbe7,#1d4a5c);--hot:#ff2e7e;--good:light-dark(#0b7a5a,#4fd1a5)}
:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 Inter,system-ui,sans-serif;overflow-x:clip}
h1,h2,h3{font-family:'Space Grotesk',Inter,sans-serif;line-height:1.05;margin:0}
h1{font-size:clamp(30px,4.4vw,50px);font-weight:700}h2{font-size:24px;font-weight:600;margin-bottom:14px}
.band{padding-block:clamp(24px,4vw,56px);padding-inline:max(5vw,16px)}
.wrap{max-width:1240px;margin:0 auto}
.sub{color:var(--soft);margin-top:10px;max-width:70ch}
code,pre{font:13px/1.5 ui-monospace,Consolas,monospace}pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:0}
pre,.scroll{overflow-x:auto}code{overflow-wrap:anywhere}
button{font:inherit;color:inherit;cursor:pointer}
button:focus-visible,input:focus-visible,summary:focus-visible{outline:3px solid var(--hot);outline-offset:2px}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-weight:600;color:var(--soft)}
details{background:var(--card);border-radius:10px;padding:12px 16px;margin-top:12px}summary{cursor:pointer;font-weight:600;min-height:28px}
@media(max-width:600px){table{font-size:13px}.stack thead{display:none}.stack tr{display:grid;padding-block:10px}.stack td{display:flow-root;border:0;padding:3px 0;padding-inline-start:8em;text-align:start}.stack td::before{content:attr(data-l);float:inline-start;width:7.5em;margin-inline-start:-8em;white-space:normal;color:var(--soft)}.stack td:empty{display:none}}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}
"""
STACK_JS = ("<script>new MutationObserver(()=>{for(const c of document.querySelectorAll('.stack td:not([data-l])')){let i=0,p=c;"
            "while(p=p.previousElementSibling)i+=p.colSpan;c.dataset.l=c.closest('table').rows[0].cells[i]?.textContent||''}})"
            ".observe(document,{childList:true,subtree:true})</script>")


def page(title, search, css, body, data, script):
    payload = json.dumps(data, default=str).replace("</", "<\\/")
    return (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
            f"<meta name='claude:search' content=\"{html.escape(search)}\">"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"{FONTS}<style>{BASE_CSS}{css}</style>{STACK_JS}</head><body>{body}"
            f"<script id='data' type='application/json'>{payload}</script><script>{{{script}}}</script></body></html>")


DASH_CSS = """
.top{background:var(--ink);color:var(--bg)}.top .sub{color:light-dark(#b9dbe7,#3d5a66)}
.hero{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(0,1fr);gap:24px;align-items:start}
@media(max-width:860px){.hero{grid-template-columns:minmax(0,1fr)}}
.focus{background:var(--card);border-radius:14px;padding:22px}
.big{font:700 clamp(40px,6vw,68px)/1 'Space Grotesk',sans-serif;margin:8px 0 4px}
.meta{color:var(--soft);font-size:14px}.chg{font-weight:600}.chg.bad{color:var(--hot)}.chg.good{color:var(--good)}
svg{display:block;width:100%;overflow:visible}
.list{display:grid;gap:18px}.grp h3{font-size:15px;color:var(--soft);font-weight:600;margin:0 0 8px;font-family:Inter,sans-serif}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px}
.tile{background:var(--card);border:2px solid transparent;border-radius:10px;padding:10px 12px;text-align:left;min-height:44px}
.tile[aria-pressed=true]{border-color:var(--hot)}.tile b{display:block;font:600 20px/1.1 'Space Grotesk',sans-serif;margin-top:4px}
.tile span{font-size:13px;color:var(--soft);display:block}
.tabs{display:flex;flex-wrap:wrap;gap:6px;margin:18px 0 10px}.tabs button{border:1px solid var(--line);background:none;border-radius:999px;padding:8px 14px;min-height:44px}
.tabs button[aria-pressed=true]{background:var(--ink);color:var(--bg);border-color:var(--ink)}
.bar{display:grid;grid-template-columns:minmax(0,11em) minmax(0,1fr) auto;gap:10px;align-items:center;font-size:14px;margin:5px 0}
.bar i{display:block;height:14px;background:var(--ink);border-radius:3px}.bar i.neg{background:var(--hot)}
.tip{position:absolute;pointer-events:none;background:var(--ink);color:var(--bg);padding:4px 8px;border-radius:6px;font-size:13px;display:none}
.miss li{margin:4px 0}
"""

DASH_JS = r"""
const D=JSON.parse(document.getElementById('data').textContent);
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const compact=v=>{const a=Math.abs(v);return a>=1e9?(v/1e9).toFixed(2)+'B':a>=1e6?(v/1e6).toFixed(1)+'M':a>=1e4?(v/1e3).toFixed(1)+'K':v.toLocaleString(undefined,{maximumFractionDigits:2})};
const fmt=(k,v)=>{if(v==null||isNaN(v))return'—';const f=k.format;
 if(f==='percent'){const p=Math.abs(v)<=1.5?v*100:v;return p.toFixed(1)+'%'}
 if(f==='days')return Math.round(v).toLocaleString()+' days';
 if(f==='ratio')return v.toFixed(2)+'x';
 if(f==='count')return Math.round(v).toLocaleString();
 return compact(v)};
let cur=D.kpis[0]?.metric, dim=0;
const groups={};D.kpis.forEach(k=>(groups[k.group||'KPIs']??=[]).push(k));
function change(k){const t=k.trend;if(!t||t.length<2)return'';const a=t[t.length-2].value,b=t[t.length-1].value;
 if(a==null||b==null||a===0)return'';const pct=(b-a)/Math.abs(a)*100;const up=pct>=0;
 const dir=(k.direction||'').toLowerCase();const good=dir.includes('higher')?up:dir.includes('lower')?!up:null;
 const cls=good==null?'':good?'good':'bad';
 return `<span class="chg ${cls}">${up?'▲':'▼'} ${Math.abs(pct).toFixed(1)}%</span> vs ${esc(t[t.length-2].period.slice(0,7))}`}
function tiles(){ $('list').innerHTML=Object.entries(groups).map(([g,ks])=>`<div class="grp"><h3>${esc(g)}</h3><div class="tiles">${
  ks.map(k=>`<button class="tile" id="t-${esc(k.metric)}" data-m="${esc(k.metric)}" aria-pressed="${k.metric===cur}"><span>${esc(k.id||'')} ${esc(k.name)}</span><b>${fmt(k,k.value)}</b></button>`).join('')}</div></div>`).join('')}
function draw(){const k=D.kpis.find(x=>x.metric===cur);if(!k)return;
 $('fname').textContent=(k.id?k.id+' · ':'')+k.name;$('fval').textContent=fmt(k,k.value);
 $('fmeta').innerHTML=`${k.snapshot?'At the latest snapshot':'All data'}${k.as_of?' · data as of '+esc(k.as_of):''} · ${change(k)}`;
 $('fdef').textContent=k.definition||'';$('fsql').textContent=k.sql;
 $('fnote').textContent=[k.target?'Target: '+k.target:'',k.note||''].filter(Boolean).join(' · ');
 line(k);bars(k)}
function line(k){const svg=$('trend'),w=svg.clientWidth||600,h=220,p={l:56,r:12,t:12,b:28},t=k.trend.filter(d=>d.value!=null);
 if(t.length<2){svg.setAttribute('viewBox',`0 0 ${w} 40`);svg.innerHTML=`<text x="0" y="24" fill="var(--soft)" font-size="14">No monthly trend for this KPI.</text>`;return}
 const vs=t.map(d=>d.value),mn=Math.min(0,...vs),mx=Math.max(...vs)||1,x=i=>p.l+i*(w-p.l-p.r)/(t.length-1),y=v=>p.t+(1-(v-mn)/(mx-mn||1))*(h-p.t-p.b);
 const path=t.map((d,i)=>`${i?'L':'M'}${x(i).toFixed(1)},${y(d.value).toFixed(1)}`).join('');
 const ticks=[mn,(mn+mx)/2,mx];const step=Math.ceil(t.length/Math.max(2,Math.floor(w/80)));
 svg.setAttribute('viewBox',`0 0 ${w} ${h}`);
 svg.innerHTML=ticks.map(v=>`<line x1="${p.l}" x2="${w-p.r}" y1="${y(v)}" y2="${y(v)}" stroke="var(--line)"/><text x="${p.l-8}" y="${y(v)+4}" text-anchor="end" font-size="12" fill="var(--soft)">${esc(fmt(k,v))}</text>`).join('')
  +t.map((d,i)=>i%step?'':`<text x="${x(i)}" y="${h-8}" text-anchor="middle" font-size="12" fill="var(--soft)">${esc(d.period.slice(0,7))}</text>`).join('')
  +`<path d="${path}" fill="none" stroke="var(--ink)" stroke-width="2.5"/>`
  +t.map((d,i)=>`<circle cx="${x(i)}" cy="${y(d.value)}" r="${i===t.length-1?5:3}" fill="${i===t.length-1?'var(--hot)':'var(--ink)'}" data-i="${i}"/>`).join('');
 svg.onmousemove=e=>{const r=svg.getBoundingClientRect(),i=Math.max(0,Math.min(t.length-1,Math.round((e.clientX-r.left-p.l)/((w-p.l-p.r)/(t.length-1)))));
  const tip=$('tip');tip.style.display='block';tip.textContent=`${t[i].period.slice(0,7)}: ${fmt(k,t[i].value)}`;
  tip.style.left=Math.min(r.width-120,x(i))+'px';tip.style.top=(y(t[i].value)-34)+'px'};
 svg.onmouseleave=()=>$('tip').style.display='none'}
function bars(k){const b=k.breakdowns||[];if(dim>=b.length)dim=0;
 $('tabs').innerHTML=b.map((x,i)=>`<button data-d="${i}" aria-pressed="${i===dim}">By ${esc(x.label)}</button>`).join('');
 if(!b.length){$('bars').innerHTML='<p class="meta">No breakdown for this KPI (cross-dataset KPIs are shown as totals).</p>';return}
 const rows=b[dim].rows.slice(0,15),mx=Math.max(...rows.map(r=>Math.abs(r.value||0)))||1;
 $('bars').innerHTML=rows.map(r=>`<div class="bar"><span>${esc(r.member)}</span><i class="${(r.value||0)<0?'neg':''}" style="width:${(Math.abs(r.value||0)/mx*100).toFixed(1)}%"></i><b>${esc(fmt(k,r.value))}</b></div>`).join('')
  +(b[dim].rows.length>15?`<p class="meta">Top 15 of ${b[dim].rows.length}.</p>`:'')}
$('list').addEventListener('click',e=>{const t=e.target.closest('.tile');if(!t)return;cur=t.dataset.m;dim=0;tiles();draw();$('focus').scrollIntoView({block:'nearest'})});
$('tabs').addEventListener('click',e=>{const t=e.target.closest('button');if(!t)return;dim=+t.dataset.d;bars(D.kpis.find(x=>x.metric===cur))});
$('miss').innerHTML=D.not_in_model.map(m=>`<li><b>${esc(m.id||'')} ${esc(m.name)}</b>: ${esc(m.why)}</li>`).join('')||'<li>None.</li>';
tiles();draw();const ro=new ResizeObserver(()=>line(D.kpis.find(x=>x.metric===cur)));ro.observe($('trend'));
"""


def dashboard(snap, title):
    body = f"""
<header class="band top"><div class="wrap"><h1>{html.escape(title)}</h1>
<p class="sub">{len(snap['kpis'])} KPIs from the semantic model <b>{html.escape(snap['model'])}</b>, data as of
{html.escape(str(snap.get('as_of') or 'n/a'))}. Values were computed on {html.escape(snap['generated'][:10])}; stock
(snapshot) KPIs are read at the latest snapshot, flow KPIs over all data.</p></div></header>
<main class="band"><div class="wrap hero">
<section class="focus" id="focus"><div class="meta" id="fname"></div><div class="big" id="fval"></div>
<div class="meta" id="fmeta"></div><div style="position:relative;margin-top:16px"><svg id="trend" height="220" role="img" aria-label="Monthly trend"></svg><div class="tip" id="tip"></div></div>
<div class="tabs" id="tabs"></div><div id="bars"></div>
<details><summary>Definition and SQL</summary><p id="fdef"></p><p class="meta" id="fnote"></p><pre id="fsql"></pre></details></section>
<section class="list" id="list" aria-label="KPIs"></section></div>
<div class="wrap"><details><summary>KPIs not in the model yet</summary><ul class="miss" id="miss"></ul></details>
<p class="meta">A snapshot of the data at generation time, computed by build_kpi_snapshot.py; every query is in kpi_queries.sql.</p></div></main>"""
    search = ("A KPI dashboard: pick a KPI tile to see its value, its monthly trend line and bar breakdowns by "
              "dimension, with its business definition and SQL. Like a scorecard or metrics page.")
    return page(title, search, DASH_CSS, body, snap, DASH_JS)


EXP_CSS = """
.top{background:var(--ink);color:var(--bg)}.top .sub{color:light-dark(#b9dbe7,#3d5a66)}
.nums{display:flex;flex-wrap:wrap;gap:28px;margin-top:22px}.nums b{display:block;font:700 34px/1 'Space Grotesk',sans-serif}.nums span{color:light-dark(#b9dbe7,#3d5a66);font-size:14px}
.pic{background:#fff;border-radius:14px;padding:10px;overflow-x:auto}.pic img{display:block;width:100%;min-width:720px;height:auto}
nav.scroll{display:flex;gap:8px;margin-bottom:8px}nav a{flex:none;color:var(--ink);background:var(--card);border-radius:999px;padding:10px 14px;text-decoration:none;min-height:44px}
input[type=search]{font:16px Inter,sans-serif;width:100%;max-width:420px;padding:12px 14px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--ink);min-height:44px}
.ds{background:var(--card);border-radius:12px;padding:16px 18px;margin-top:12px}
.ds h3{font-size:20px}.tag{display:inline-block;font-size:13px;border-radius:999px;padding:2px 10px;margin-left:8px;background:var(--bg)}
.tag.f{background:var(--ink);color:var(--bg)}.meta{color:var(--soft);font-size:14px}
section{margin-top:36px}
"""

EXP_JS = r"""
const D=JSON.parse(document.getElementById('data').textContent);
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function ds(q){q=q.trim().toLowerCase();
 $('dss').innerHTML=D.model.datasets.map(d=>{const p=D.plan.datasets.find(x=>x.name===d.name)||{};
  const fs=d.fields.filter(f=>!q||[d.name,f.name,f.display_name,f.description].join(' ').toLowerCase().includes(q));
  const ms=(d.metrics||[]).filter(m=>!q||[d.name,m.name,m.display_name,m.description].join(' ').toLowerCase().includes(q));
  if(q&&!fs.length&&!ms.length)return'';
  return `<div class="ds" id="ds-${esc(d.name)}"><h3>${esc(d.name)}<span class="tag ${D.plan.facts.includes(d.name)?'f':''}">${D.plan.facts.includes(d.name)?'fact':'dimension'}</span></h3>
  <p class="meta">${esc(d.description||'')} · view <code>${esc(D.plan.views_schema)}.${esc(p.view||'')}</code>${p.time_field?' · time field '+esc(p.time_field)+(p.snapshot?' (snapshot)':''):''}</p>
  <details ${q?'open':''}><summary>${fs.length} field${fs.length>1?'s':''}</summary><div class="scroll"><table class="stack"><thead><tr><th>Field</th><th>Name</th><th>Type</th><th>Description</th></tr></thead><tbody>${
   fs.map(f=>`<tr><td><code>${esc(f.name)}</code></td><td>${esc(f.display_name||'')}</td><td>${esc(f.datatype||'')}</td><td>${esc(f.description||'')}</td></tr>`).join('')}</tbody></table></div></details>
  ${ms.length?`<details ${q?'open':''}><summary>${ms.length} metric${ms.length>1?'s':''}</summary><table class="stack"><thead><tr><th>Metric</th><th>Description</th><th>SQL</th></tr></thead><tbody>${
   ms.map(m=>`<tr><td><b>${esc(m.display_name||m.name)}</b><br><code>${esc(m.name)}</code></td><td>${esc(m.description||'')}</td><td><code>${esc(m.expression.sql)}</code></td></tr>`).join('')}</tbody></table></details>`:''}</div>`}).join('')||'<p class="meta">Nothing matches.</p>'}
$('q').addEventListener('input',e=>ds(e.target.value));ds('');
$('mm').innerHTML=(D.model.metrics||[]).map(m=>`<tr><td><b>${esc(m.display_name||m.name)}</b></td><td>${esc(m.description||'')}</td><td><code>${esc(m.expression.sql)}</code></td></tr>`).join('')||'<tr><td colspan="3">None.</td></tr>';
$('rel').innerHTML=(D.model.relationships||[]).map(r=>`<tr><td>${esc(r.from)}</td><td>${esc(r.to)}</td><td><code>${r.from_columns.map((c,i)=>esc(c)+' = '+esc(r.to_columns[i])).join(', ')}</code></td><td>${esc(r.cardinality||'ManyToOne')}</td></tr>`).join('');
$('left').textContent=D.plan.relationships_left_out.length?'Left out so each table is reached by one path: '+D.plan.relationships_left_out.map(r=>r.from+' → '+r.to).join('; ')+'.':'';
$('stars').innerHTML=Object.entries(D.plan.stars).map(([f,m])=>`<tr><td><b>${esc(f)}</b></td><td>${m.slice(1).map(esc).join(', ')||'—'}</td></tr>`).join('');
$('open').innerHTML=D.plan.metrics.filter(m=>m.status!=='ok').map(m=>`<tr><td>${esc(m.id||'')} ${esc(m.kpi_name)}</td><td>${esc(m.errors.join('; '))}</td></tr>`).join('')||'<tr><td colspan="2">None: every KPI is in the model.</td></tr>';
"""


def explorer(plan, model, diagram_b64, title):
    nf = sum(len(d.get("fields", [])) for d in model["datasets"])
    nm = sum(1 for m in plan["metrics"] if m["status"] == "ok")
    img = (f"<div class='pic'><img alt='Semantic layer diagram: datasets and the joins between them' "
           f"src='data:image/png;base64,{diagram_b64}'></div>") if diagram_b64 else ""
    body = f"""
<header class="band top"><div class="wrap"><h1>{html.escape(title)}</h1>
<p class="sub">{html.escape(model.get('description', ''))} Apache Ossie {html.escape(str(model.get('version')))} model
<b>{html.escape(model['name'])}</b>, {html.escape(plan['dialect'])} views in <code>{html.escape(plan['views_schema'])}</code>.</p>
<div class="nums"><div><b>{len(model['datasets'])}</b><span>datasets</span></div><div><b>{nf}</b><span>fields</span></div>
<div><b>{nm}</b><span>KPI metrics</span></div><div><b>{len(model.get('relationships', []))}</b><span>relationships</span></div>
<div><b>{len(plan.get('stars', {}))}</b><span>data sources</span></div></div></div></header>
<main class="band"><div class="wrap">{img}
<nav class="scroll" style="margin-top:24px"><a href="#datasets">Datasets</a><a href="#cross">Cross-dataset KPIs</a><a href="#joins">Relationships</a><a href="#sources">Data sources</a><a href="#open">Open items</a></nav>
<section id="datasets"><h2>Datasets and fields</h2><input type="search" id="q" placeholder="Search fields and metrics" aria-label="Search fields and metrics"><div id="dss"></div></section>
<section id="cross"><h2>Cross-dataset KPIs</h2><div class="scroll"><table class="stack"><thead><tr><th>KPI</th><th>Description</th><th>SQL</th></tr></thead><tbody id="mm"></tbody></table></div></section>
<section id="joins"><h2>Relationships</h2><div class="scroll"><table class="stack"><thead><tr><th>From (many)</th><th>To (one)</th><th>Columns</th><th>Cardinality</th></tr></thead><tbody id="rel"></tbody></table></div><p class="meta" id="left"></p></section>
<section id="sources"><h2>Tableau data sources</h2><p class="meta">One per fact table, joined to the dimensions it looks up, so totals never repeat across facts.</p>
<table class="stack"><thead><tr><th>Fact</th><th>Lookups</th></tr></thead><tbody id="stars"></tbody></table></section>
<section id="open"><h2>Open items</h2><table class="stack"><thead><tr><th>KPI</th><th>Why it is not in the model</th></tr></thead><tbody id="open"></tbody></table></section>
</div></main>"""
    search = ("An explorer for a semantic layer: a diagram of datasets and joins, searchable field and metric lists "
              "with SQL, relationships and data sources. Like a data catalog or data dictionary.")
    return page(title, search, EXP_CSS, body, {"plan": plan, "model": model}, EXP_JS)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--diagram")
    ap.add_argument("--title", help="dashboard title (default from the model name)")
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    with open(args.snapshot, encoding="utf-8") as f:
        snap = json.load(f)
    with open(args.plan, encoding="utf-8") as f:
        plan = json.load(f)
    with open(args.model, encoding="utf-8") as f:
        model = yaml.safe_load(f)
    for k in ("select_sql",):
        for d in plan["datasets"]:
            d.pop(k, None)
    nice = model["name"].replace("_", " ").capitalize()
    b64 = None
    diagram = args.diagram or os.path.join(os.path.dirname(os.path.abspath(args.plan)), "Semantic_Layer.png")
    if os.path.exists(diagram):
        with open(diagram, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
    os.makedirs(args.out_dir, exist_ok=True)
    p1 = os.path.join(args.out_dir, "KPI_Dashboard.html")
    p2 = os.path.join(args.out_dir, "Semantic_Layer_Explorer.html")
    with open(p1, "w", encoding="utf-8") as f:
        f.write(dashboard(snap, args.title or f"{nice} KPIs"))
    with open(p2, "w", encoding="utf-8") as f:
        f.write(explorer(plan, model, b64, f"{nice} semantic layer"))
    print(f"Written {p1}\nWritten {p2}")


if __name__ == "__main__":
    main()
