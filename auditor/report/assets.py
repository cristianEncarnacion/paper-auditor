"""
Inline fonts, CSS and JavaScript for the self-contained HTML viewer (no CDNs, no external requests).

Design notes
- Subject: a referee's report on a scientific paper. The page reads like an annotated manuscript:
  serif reading text (Source Serif 4), a sober UI face for controls and numbers (Public Sans),
  verdicts written as margin marks, and evidence shown the way a reviewer marks a PDF, with a
  highlighter stroke. The highlighter is the one bold element; everything else stays quiet.
- Palette: cool lab-paper ground, blue-black ink, viridian for Verified, editor's red for
  Contradicted, ochre for Cannot be assessed, marker yellow for quoted evidence.
- Fonts are SIL OFL 1.1 (licences in ./fonts) and are embedded as base64 so the file works offline.
- Motion: one page-load moment (the verdict bar fills) and motion that answers an action (the source
  drawer slides in and the highlighter sweeps across the quoted words; filtering cross-fades).
  Everything is disabled under prefers-reduced-motion.
- Accessibility: WCAG 2.1 AA contrast in both themes, skip link, landmarks, a modal dialog with
  focus handling, keyboard-reachable scroll areas, forced-colors support, print styles.

@author Cristian Encarnacion
"""
from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path

FONT_DIR = Path(__file__).with_name("fonts")
FONT_FACES = [
    ("Source Serif 4", "normal", 400, "source-serif-4-latin-400-normal.woff2"),
    ("Source Serif 4", "italic", 400, "source-serif-4-latin-400-italic.woff2"),
    ("Source Serif 4", "normal", 600, "source-serif-4-latin-600-normal.woff2"),
    ("Public Sans", "normal", 400, "public-sans-latin-400-normal.woff2"),
    ("Public Sans", "normal", 600, "public-sans-latin-600-normal.woff2"),
]


@lru_cache(maxsize=1)
def font_css() -> str:
    """@font-face rules with the fonts inlined; empty if the font files are missing."""
    rules = []
    for family, style, weight, name in FONT_FACES:
        path = FONT_DIR / name
        if not path.exists():
            continue
        data = base64.b64encode(path.read_bytes()).decode("ascii")
        rules.append(f"@font-face{{font-family:'{family}';font-style:{style};font-weight:{weight};"
                     f"font-display:swap;src:url(data:font/woff2;base64,{data}) format('woff2')}}")
    return "".join(rules)


CSS = r"""
:root{color-scheme:light dark;
 --paper:#f3f5f4;--sheet:#fbfcfb;--ink:#1b2a3a;--ink-2:#465564;--rule:#cfd7d4;--rule-2:#e4e9e7;
 --link:#27477a;--ok:#1a6048;--bad:#9c2018;--na:#735509;--mark:#f7e36a;--mark-ink:#2e2600;
 --ok-wash:#e0ede6;--bad-wash:#f6e3e1;--na-wash:#f1e9d2;
 --serif:'Source Serif 4',Charter,'Iowan Old Style',Georgia,serif;
 --sans:'Public Sans',system-ui,-apple-system,'Segoe UI',Roboto,Arial,sans-serif;
 --measure:70ch;--ease:cubic-bezier(.2,.7,.2,1);
}
@media (prefers-color-scheme:dark){:root{
 --paper:#141b22;--sheet:#18212a;--ink:#e6ebef;--ink-2:#a9b5c0;--rule:#33414f;--rule-2:#222e39;
 --link:#a3c2f2;--ok:#74cba8;--bad:#f39389;--na:#e4c36d;--mark:#5a5014;--mark-ink:#fff4b8;
 --ok-wash:#1a2f28;--bad-wash:#39211f;--na-wash:#322a17;}}
*{box-sizing:border-box}
html{scroll-behavior:smooth;-webkit-text-size-adjust:100%;scrollbar-color:var(--rule) var(--paper)}
body{margin:0;background:var(--paper);color:var(--ink);font:17px/1.6 var(--serif);text-rendering:optimizeLegibility}
a{color:var(--link);text-underline-offset:2px}
a,button{transition:background-color .12s,color .12s,text-decoration-color .12s,box-shadow .12s}
:focus-visible{outline:2px solid var(--link);outline-offset:2px;border-radius:3px}
.sr-only{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}
a.skip{position:fixed;left:12px;top:-60px;z-index:30;background:var(--ink);color:var(--paper);padding:10px 14px;
 border-radius:6px;font:600 14px var(--sans);text-decoration:none;transition:top .15s}
a.skip:focus{top:12px}

/* layout: fixed rail + reading column */
.shell{display:grid;grid-template-columns:minmax(280px,340px) minmax(0,1fr);min-height:100vh}
.shell>*{min-width:0}
.rail{position:sticky;top:0;align-self:start;height:100vh;height:100dvh;overflow-y:auto;overscroll-behavior:contain;
 padding:28px 28px 20px;border-right:1px solid var(--rule);font-family:var(--sans);font-size:14px;line-height:1.5;
 scrollbar-width:thin;scrollbar-color:transparent transparent}
.rail:hover,.rail:focus-within{scrollbar-color:var(--rule) transparent}
.read{padding:40px clamp(20px,5vw,72px) 120px;max-width:calc(var(--measure) + 160px)}
.read.wide{max-width:1180px}
.read>section{margin:0 0 64px;scroll-margin-top:24px}

/* rail */
a.back{display:inline-flex;align-items:center;gap:4px;margin:0 0 14px -4px;padding:4px 10px 4px 6px;border-radius:6px;
 font-weight:600;font-size:13px;color:var(--ink);text-decoration:none;border:1px solid var(--rule)}
a.back:hover{background:var(--rule-2)}
.pid{color:var(--ink-2);font-size:13px;overflow-wrap:anywhere}
.rail h1{font:600 21px/1.24 var(--serif);margin:6px 0 18px;letter-spacing:-.005em;
 display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:5;overflow:hidden}
.decision{border-top:1px solid var(--rule);padding:14px 0}
.decision .what{font:600 21px/1.2 var(--serif)}
.decision .why{color:var(--ink-2);margin-top:2px}
.decision.r-Accept .what{color:var(--ok)}.decision.r-Minor .what{color:var(--link)}
.decision.r-Major .what{color:var(--na)}.decision.r-Reject .what{color:var(--bad)}
.ledger{border-top:1px solid var(--rule);padding:14px 0}
.ledger .total{font-weight:600}
.bar{height:10px;border-radius:5px;overflow:hidden;background:var(--rule-2);margin:10px 0}
.bar .fill{display:flex;height:100%;animation:reveal .9s .15s var(--ease) backwards}
.bar .fill span{display:block;height:100%}
.bar .v-ok,.minibar .v-ok,.tally .v-ok::before{background:var(--ok)}
.bar .v-bad,.minibar .v-bad,.tally .v-bad::before{background:var(--bad)}
.bar .v-na,.minibar .v-na,.tally .v-na::before{background:var(--na)}
@keyframes reveal{from{clip-path:inset(0 100% 0 0)}}
.tally{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:2px 16px;color:var(--ink-2)}
.tally li{display:flex;align-items:center;gap:6px;white-space:nowrap}
.tally li::before{content:"";width:8px;height:8px;border-radius:50%}
.tally b{color:var(--ink);font-variant-numeric:tabular-nums}
.facts{border-top:1px solid var(--rule);padding:12px 0;color:var(--ink-2)}
.facts p{margin:0 0 4px}
.facts .integrity{color:var(--ok);font-weight:600}.facts .integrity.warn{color:var(--bad)}
nav.toc{border-top:1px solid var(--rule);padding:10px 0 0}
nav.toc ol{list-style:none;margin:0;padding:0}
nav.toc a{display:flex;gap:10px;padding:4px 10px;margin:1px -10px;border-radius:6px;color:var(--ink);text-decoration:none}
nav.toc a span{color:var(--ink-2);min-width:1.2em;font-variant-numeric:tabular-nums}
nav.toc a:hover{background:var(--rule-2)}
nav.toc a[aria-current]{font-weight:600;box-shadow:inset 2px 0 0 var(--ink);background:var(--rule-2)}
@media (max-height:760px) and (min-width:981px){
 .rail{padding-top:14px;padding-bottom:8px}a.back{margin-bottom:6px}.bar{margin:6px 0}nav.toc{padding-top:6px}.facts p{margin:0 0 2px}.rail h1{font-size:19px;-webkit-line-clamp:3;margin-bottom:12px}
 .decision,.ledger,.facts{padding:9px 0}.decision .what{font-size:19px}nav.toc a{padding:2px 10px}}

/* reading column */
section>h2{font:600 15px/1.3 var(--sans);color:var(--ink-2);margin:0 0 18px;padding-bottom:10px;
 border-bottom:1px solid var(--rule);display:flex;gap:10px;align-items:baseline}
section>h2 .num{font-variant-numeric:tabular-nums}
section>h2 .count{margin-left:auto;font-weight:400}
h3{font:600 15px/1.3 var(--sans);margin:30px 0 12px}
.summary p{font-size:20px;line-height:1.55;max-width:var(--measure);margin:0}
.muted{color:var(--ink-2)}
.empty{color:var(--ink-2);font-style:italic}
.read>section p{max-width:var(--measure)}
.read>section>ul{max-width:var(--measure);padding-left:1.1em}.read>section>ul>li{margin:0 0 12px}

/* claims: the paper's own statements, in order */
ol.claims{margin:0;padding:0;list-style:none;max-width:var(--measure)}
ol.claims>li{display:grid;grid-template-columns:3.2em 1fr;gap:0 6px;padding:14px 0;border-bottom:1px solid var(--rule-2)}
ol.claims .cid{font:600 14px/1.9 var(--sans);color:var(--ink-2);font-variant-numeric:tabular-nums}
ol.claims .meta{grid-column:2;font:13px/1.4 var(--sans);color:var(--ink-2);margin-top:4px}
ol.claims .stated{grid-column:2;margin-top:8px}
ol.claims .tablewrap{grid-column:2;margin-top:8px}

/* evidence ledger: verdicts as margin marks */
.filters{display:inline-flex;flex-wrap:wrap;border:1px solid var(--rule);border-radius:8px;padding:3px;gap:2px;margin:0 0 22px;
 font-family:var(--sans);background:var(--sheet)}
.filters button{border:0;background:none;font:inherit;font-size:13.5px;padding:6px 12px;border-radius:6px;cursor:pointer;color:var(--ink-2)}
.filters button:hover{color:var(--ink);background:var(--rule-2)}
.filters button.on{background:var(--ink);color:var(--paper)}
.entry{display:grid;grid-template-columns:44px minmax(0,1fr);gap:0 14px;padding:20px 0 22px;
 border-bottom:1px solid var(--rule);max-width:calc(var(--measure) + 60px)}
.entry .mark{text-align:center;padding-top:2px}
.v-ok>.mark{color:var(--ok)}.v-bad>.mark{color:var(--bad)}.v-na>.mark{color:var(--na)}
.entry .head{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:center;font:14px/1.4 var(--sans)}
.entry .head .cid{font-weight:600}
.entry .claim{font:600 18px/1.45 var(--serif);margin:8px 0 10px}
.entry .rationale{margin:0 0 14px}
.conf{display:inline-flex;align-items:center;gap:6px;color:var(--ink-2)}
.conf i{display:inline-block;width:46px;height:4px;border-radius:2px;background:var(--rule);position:relative;overflow:hidden}
.conf i b{position:absolute;inset:0 auto 0 0;background:var(--ink-2)}
.badge{font:600 13px/1 var(--sans);padding:5px 8px;border-radius:4px;white-space:nowrap}
.badge.v-ok,.badge.r-Accept{color:var(--ok);background:var(--ok-wash)}
.badge.v-bad,.badge.r-Reject{color:var(--bad);background:var(--bad-wash)}
.badge.v-na,.badge.r-Major{color:var(--na);background:var(--na-wash)}
.badge.r-Minor{color:var(--link);background:var(--rule-2)}
.related{font:13px/1.4 var(--sans);color:var(--ink-2);margin:0 0 10px}

/* evidence: the highlighter is the signature element */
ul.cites{list-style:none;margin:0;padding:0}
ul.cites li{margin:0 0 12px;padding-left:14px;border-left:2px solid var(--rule)}
q.quote{quotes:none;font-style:normal;display:inline;color:var(--mark-ink);padding:0 2px;overflow-wrap:anywhere;
 background:linear-gradient(transparent 14%,var(--mark) 14%,var(--mark) 90%,transparent 90%);
 -webkit-box-decoration-break:clone;box-decoration-break:clone}
button.cite{display:block;margin:4px 0 0;border:0;background:none;padding:2px 0;font:13px/1.4 var(--sans);
 color:var(--link);cursor:pointer;text-align:left;text-decoration:underline;text-decoration-color:var(--rule);
 text-underline-offset:3px;overflow-wrap:anywhere}
button.cite:hover{text-decoration-color:currentColor}
button.cite.missing{color:var(--bad)}
ol.claims .stated ul.cites li{border-left:0;padding-left:0}

/* findings */
.finding{display:grid;grid-template-columns:44px minmax(0,1fr);gap:0 14px;padding:16px 0;border-bottom:1px solid var(--rule-2);
 max-width:calc(var(--measure) + 60px);scroll-margin-top:24px}
.finding:target{background:var(--sheet);box-shadow:-12px 0 0 var(--sheet),12px 0 0 var(--sheet)}
.finding .mark{text-align:center}.finding .mark svg{width:22px;height:22px}
.finding .src{font:13px/1.4 var(--sans);color:var(--ink-2);display:flex;gap:6px 12px;flex-wrap:wrap;align-items:center}
.finding .src b{color:var(--ink)}
.finding p{margin:6px 0 8px}
.compare{display:grid;grid-template-columns:auto 1fr;gap:2px 12px;font:14px/1.45 var(--sans);margin:0 0 10px}
.compare dt{color:var(--ink-2)}.compare dd{margin:0;font-variant-numeric:tabular-nums}
.artifact{font:13px var(--sans);margin:0 0 8px}

/* tables */
.tablewrap{overflow-x:auto;max-width:100%;scrollbar-width:thin;scrollbar-color:var(--rule) transparent}
table{border-collapse:collapse;width:100%;font:14px/1.45 var(--sans);font-variant-numeric:tabular-nums}
th,td{text-align:left;vertical-align:top;padding:8px 10px;border-bottom:1px solid var(--rule-2)}
thead th{font-weight:600;color:var(--ink-2);border-bottom:1px solid var(--rule)}
tbody th{font-weight:600;color:var(--ink-2);width:40%}
td.nowrap,th.nowrap{white-space:nowrap}
.minibar{display:flex;height:6px;width:120px;border-radius:3px;overflow:hidden;background:var(--rule-2);margin:6px 0 4px}
.minibar span{display:block;height:100%}

/* gaps, questions, decision */
.gaps{display:grid;grid-template-columns:1fr 1fr;gap:0 40px}
.gaps ul{padding-left:1.1em;margin:0}.gaps li{margin:0 0 16px}
.gaps li ul.cites{margin-top:8px}
ol.questions{max-width:var(--measure);padding-left:1.4em;margin:0}
ol.questions li{margin:0 0 12px;padding-left:4px}
.rec{display:flex;gap:14px;align-items:center;flex-wrap:wrap;margin:0 0 12px;font-family:var(--sans)}
.rec .badge{font-size:15px;padding:7px 12px}
ul.notrun{max-width:var(--measure);padding-left:1.1em}ul.notrun li{margin:0 0 8px}

/* source drawer (modal dialog) */
#scrim{position:fixed;inset:0;background:rgba(10,18,28,.36);opacity:0;pointer-events:none;transition:opacity .18s ease;z-index:15}
#scrim.open{opacity:1;pointer-events:auto}
#panel{position:fixed;top:0;right:0;height:100vh;height:100dvh;width:min(600px,100%);background:var(--sheet);z-index:20;
 border-left:1px solid var(--rule);box-shadow:-24px 0 48px rgba(10,18,28,.18);transform:translateX(102%);visibility:hidden;
 transition:transform .22s var(--ease),visibility 0s .22s;display:flex;flex-direction:column;font-family:var(--sans)}
#panel.open{transform:none;visibility:visible;transition:transform .22s var(--ease),visibility 0s 0s}
#panel .ph{display:flex;gap:12px;align-items:flex-start;padding:18px 22px;border-bottom:1px solid var(--rule)}
#panel .ph h2{margin:0;flex:1;min-width:0;font:600 15px/1.4 var(--sans);overflow-wrap:anywhere}
#panel .ph button{border:1px solid var(--rule);background:var(--paper);color:var(--ink);border-radius:6px;
 font:inherit;font-size:13px;padding:6px 12px;cursor:pointer}
#panel .ph button:hover{background:var(--rule-2)}
#panel .pm{padding:12px 22px;font-size:13px;color:var(--ink-2);border-bottom:1px solid var(--rule-2);display:grid;gap:4px}
#panel .pb{padding:20px 22px 40px;overflow:auto;flex:1;white-space:pre-wrap;overflow-wrap:anywhere;
 font:16px/1.7 var(--serif);color:var(--ink);scrollbar-width:thin;scrollbar-color:var(--rule) transparent}
#panel mark{background:linear-gradient(var(--mark),var(--mark)) no-repeat 0 0/100% 100%;color:var(--mark-ink);padding:1px 0}
#panel.open mark{animation:sweep .6s .22s var(--ease) backwards}
@keyframes sweep{from{background-size:0% 100%}}
#panel .warn{color:var(--bad);font:14px var(--sans);margin-bottom:10px}
footer{font:13px var(--sans);color:var(--ink-2);padding:0 0 40px}
::view-transition-old(root),::view-transition-new(root){animation-duration:.18s}

/* responsive */
@media (max-width:980px){
 .shell{grid-template-columns:minmax(0,1fr)}
 .rail{position:static;height:auto;border-right:0;border-bottom:1px solid var(--rule);padding:24px 20px 10px}
 .rail h1{-webkit-line-clamp:unset;display:block}
 nav.toc ol{display:flex;gap:2px 6px;overflow-x:auto;padding-bottom:6px;scrollbar-width:thin}
 nav.toc a{white-space:nowrap;margin:0}
 nav.toc a[aria-current]{box-shadow:inset 0 -2px 0 var(--ink)}
 .read{padding:28px 20px 80px}
 .gaps{grid-template-columns:1fr}
}
@media (max-width:560px){.entry,.finding{grid-template-columns:28px minmax(0,1fr);gap:0 10px}.entry .mark svg{width:22px;height:22px}}

/* user preferences */
@media (prefers-reduced-motion:reduce){
 html{scroll-behavior:auto}
 *,*::before,*::after{animation:none!important;transition:none!important}
 ::view-transition-group(*),::view-transition-old(*),::view-transition-new(*){animation:none!important}
}
@media (forced-colors:active){
 .bar span,.minibar span,.tally li::before{forced-color-adjust:none}
 q.quote,#panel mark{text-decoration:underline;text-decoration-thickness:2px}
 .filters button.on{outline:2px solid CanvasText}
}
@media print{
 body{background:#fff;color:#000;font-size:10.5pt}
 a.skip,a.back,nav.toc,.filters,#panel,#scrim{display:none!important}
 .shell{display:block}.rail{position:static;height:auto;border:0;padding:0 0 12pt}
 .rail h1{-webkit-line-clamp:unset;display:block}
 .read{padding:0;max-width:none}.read>section{margin:0 0 18pt}
 .entry,.finding{page-break-inside:avoid}.entry[hidden]{display:grid!important}
 q.quote{background:none;text-decoration:underline;text-decoration-color:#c9b200;text-decoration-thickness:3px}
 button.cite{color:#000;text-decoration:none}
 a{color:#000;text-decoration:none}
}
"""

JS = r"""
(function(){
 var data=JSON.parse(document.getElementById('cite-data').textContent);
 var panel=document.getElementById('panel'),scrim=document.getElementById('scrim'),shell=document.querySelector('.shell');
 var title=document.getElementById('panel-title'),pm=panel.querySelector('.pm'),pb=panel.querySelector('.pb');
 var closeBtn=panel.querySelector('.ph button'),status=document.getElementById('filter-status'),opener=null;
 var calm=window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches;
 function el(tag,cls,text){var e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e;}
 function safeHref(h){return !!h&&h.indexOf('//')!==0&&(!/^\s*[a-z][a-z0-9+.\-]*:/i.test(h)||/^file:/i.test(h));}
 function open(i,src){
  var c=data[i];if(!c)return;opener=src||null;
  title.textContent='Source: '+c.label;
  pm.textContent='';pm.appendChild(el('div',null,'Evidence id '+c.id));
  if(safeHref(c.href)){var a=el('a',null,c.page?'Open the source at page '+c.page:'Open the source file');
   a.href=c.href;a.target='_blank';a.rel='noopener noreferrer';pm.appendChild(a);}
  pb.textContent='';
  if(!c.found){pb.appendChild(el('div','warn','This evidence id is not in the evidence store.'));pb.appendChild(el('q','quote',c.quote));}
  else{
   if(!c.match){pb.appendChild(el('div','warn','The quote was not found word for word in this passage.'));
    pb.appendChild(el('q','quote',c.quote));pb.appendChild(el('hr'));}
   pb.appendChild(document.createTextNode(c.before));
   if(c.match)pb.appendChild(el('mark',null,c.match));
   pb.appendChild(document.createTextNode(c.after));
  }
  panel.removeAttribute('inert');panel.classList.add('open');scrim.classList.add('open');shell.setAttribute('inert','');
  closeBtn.focus({preventScroll:true});
  var mk=pb.querySelector('mark');if(mk)requestAnimationFrame(function(){pb.scrollTop=Math.max(0,mk.offsetTop-pb.clientHeight/3);});
 }
 function close(){
  if(!panel.classList.contains('open'))return;
  panel.classList.remove('open');scrim.classList.remove('open');panel.setAttribute('inert','');shell.removeAttribute('inert');
  if(opener&&document.contains(opener))opener.focus({preventScroll:true});
 }
 function applyFilter(f){
  var v=f.dataset.filter,shown=0,all=document.querySelectorAll('.entry[data-verdict]');
  document.querySelectorAll('.filters button').forEach(function(x){var on=x===f;x.classList.toggle('on',on);x.setAttribute('aria-pressed',on?'true':'false');});
  all.forEach(function(card){var keep=v==='all'||card.dataset.verdict===v;card.hidden=!keep;if(keep)shown++;});
  if(status)status.textContent='Showing '+shown+' of '+all.length+' claims'+(v==='all'?'':' with verdict '+v);
 }
 document.addEventListener('click',function(e){
  var b=e.target.closest('button.cite');if(b){open(+b.dataset.cite,b);return;}
  var f=e.target.closest('.filters button');
  if(f){if(document.startViewTransition&&!calm)document.startViewTransition(function(){applyFilter(f);});else applyFilter(f);}
 });
 closeBtn.addEventListener('click',close);
 scrim.addEventListener('click',close);
 document.addEventListener('keydown',function(e){if(e.key==='Escape')close();});

 var links=[],sections=[];
 document.querySelectorAll('nav.toc a').forEach(function(a){var s=document.getElementById(a.getAttribute('href').slice(1));
  if(s){links.push(a);sections.push(s);}});
 var ticking=false;
 function spy(){
  ticking=false;var line=window.innerHeight*0.3,cur=0;
  for(var i=0;i<sections.length;i++){if(sections[i].getBoundingClientRect().top<=line)cur=i;}
  if(window.innerHeight+window.scrollY>=document.documentElement.scrollHeight-4)cur=sections.length-1;
  links.forEach(function(a,i){if(i===cur)a.setAttribute('aria-current','true');else a.removeAttribute('aria-current');});
 }
 if(links.length){window.addEventListener('scroll',function(){if(!ticking){ticking=true;requestAnimationFrame(spy);}},{passive:true});
  window.addEventListener('resize',spy);spy();}

 function reachable(){document.querySelectorAll('.tablewrap').forEach(function(w,n){
  if(w.scrollWidth>w.clientWidth+1){w.tabIndex=0;w.setAttribute('role','group');w.setAttribute('aria-label','Scrollable table '+(n+1));}
  else{w.removeAttribute('tabindex');w.removeAttribute('role');w.removeAttribute('aria-label');}});}
 reachable();window.addEventListener('resize',reachable);
})();
"""
