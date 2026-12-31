"""Offline form inspector. Only the fixed, hashed script may execute."""

import base64
import hashlib
from html import escape
import json

from .drawing import draw
from .layout import form_size

CSS = """
*{box-sizing:border-box}
body{margin:0;color:#1c3441;font:14px 'Segoe UI',sans-serif;background:#f8fafb}
header,.toolbar,.stats,.pane-head,.group{display:flex;align-items:center;gap:12px}
header{height:56px;background:#112f3e;color:white;padding:0 20px}
.logo{background:#ffcf56;color:#153547;font:bold 16px Arial;border-radius:6px;padding:5px 7px}
header strong{font-size:17px}header span:last-child{margin-left:auto;color:#b8d5dc;font-size:12px}
.toolbar{padding:10px 18px;flex-wrap:wrap;background:white;border-bottom:1px solid #d6dfe3}
.group{gap:6px}.toggles{margin-left:auto;display:flex;align-items:center;gap:12px;flex-wrap:wrap}
label,button,select{cursor:pointer}label{display:flex;align-items:center;gap:4px;font-size:13px}
button,input,select{font:inherit;color:inherit;accent-color:#097669}
button,select,input[type=number]{background:white;border:1px solid #c9d6db;border-radius:6px;padding:6px 10px}
button:hover{background:#edf5f5}input[type=number]{width:76px;font-variant-numeric:tabular-nums}
.stats{padding:9px 20px;color:#49616d;font-size:12px;border-bottom:1px solid #d6dfe3;flex-wrap:wrap}
#accuracy{margin-left:auto;color:#09675b;font-weight:600}
main{display:grid;grid-template-columns:minmax(0,1fr) 292px;min-height:calc(100vh - 146px)}
#canvas{overflow:auto;padding:22px 18px 36px;background:radial-gradient(#d2dde1 .8px,transparent 1px) 0 0/15px 15px,#edf2f4}
.panes{display:flex;gap:20px;align-items:flex-start;width:max-content;min-width:100%;justify-content:center}
.pane{width:min-content;min-width:170px}.pane-head{margin-bottom:10px;font-weight:600}
.pane-head strong{font-size:11px;letter-spacing:1px;color:#49616d}
.pane-head span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;flex:1;min-width:0}
.pane-head button{background:#087567;color:white;white-space:nowrap;font-size:12px;border-color:#087567}
.holder{position:relative;background:white;box-shadow:0 5px 16px #2746541f,0 0 0 1px #abbaC4}
.holder>svg{display:block;transform-origin:top left}
svg[data-node],[data-tab]{cursor:pointer}
svg[data-node]:hover>rect:first-of-type{stroke:#168978;stroke-width:2}
.grip{position:absolute;right:-7px;bottom:-7px;width:15px;height:15px;border:2px solid white;
border-radius:4px;background:#087567;cursor:nwse-resize;touch-action:none}
aside{background:white;border-left:1px solid #d6dfe3;padding:16px;overflow:auto;max-height:calc(100vh - 140px)}
aside select{width:100%;margin-bottom:18px}
h2{font-size:17px;margin:4px 0}h3,.eyebrow{font-size:11px;letter-spacing:1px;text-transform:uppercase;color:#526b78}
h3{margin:19px 0 8px}#detail,#list{overflow-wrap:anywhere}
#detail{border-bottom:1px solid #dce5e8;padding-bottom:15px}
.muted,.anchor,.diff{color:#5d7180;font-size:12px;line-height:1.55}.anchor{color:#6741bf}
dl{font-size:12px}dt{margin-top:9px;color:#637a87}dd{margin:1px 0;font-weight:600}
#list button{display:block;width:100%;text-align:left;border:0;border-bottom:1px solid #edf1f3;border-radius:0;font-size:12px;padding:8px 0}
.Added{color:#078458}.Removed{color:#b52f45}.Changed,.warn{color:#985400}
@media(max-width:800px){main{grid-template-columns:100%}aside{max-height:none}.toggles{margin:0}.panes{justify-content:flex-start}}
"""

SCRIPT = r"""
const models = JSON.parse(document.querySelector('#models').textContent);
const $ = id => document.getElementById(id);
const query = (el, selector) => Array.from(el.querySelectorAll(selector));
const ns = 'http://www.w3.org/2000/svg';
const attr = (el, props) => {for (const [k,v] of Object.entries(props)) el.setAttribute(k,v); return el};
const shape = (parent, tag, props) => parent.appendChild(attr(document.createElementNS(ns,tag),props));
const make = (parent, tag, label, cls='') => {
  const el=document.createElement(tag); el.textContent=label; el.className=cls; return parent.appendChild(el);
};
let selected, zoom=1, dims, follow=true;
const panes=query(document,'.pane');
const all=[];
const colors={Added:'#078458', Removed:'#c03955', Changed:'#a65b00'};
const compare=models.length===2;
const boxString=([x,y,r,b])=>x+', '+y+' · '+(r-x)+' × '+(b-y);
function selectTab(sheet,sync=true){
  const group=sheet.parentElement;
  for(const s of query(group,':scope > [data-page]')) s.setAttribute('display',s===sheet?'inline':'none');
  for(const t of query(group,':scope > [data-tab]')){
    const active=t.dataset.tab===sheet.dataset.page;
    t.firstElementChild.setAttribute('fill',active?'#fff':'#e1e4df');
    t.lastElementChild.setAttribute('fill',active?'#dc981a':'transparent');
  }
  if(sync&&compare){
    const model=models.find(m=>m.svg.contains(sheet)),other=models.find(m=>m!==model);
    const parent=group===model.svg?other.svg:model.nodes[group.dataset.node].peer?.el;
    if(parent){
      const tab=query(group,':scope > [data-tab]')[+sheet.dataset.page];
      const same=query(parent,':scope > [data-tab]').find(t=>t.textContent===tab?.textContent);
      const dest=parent.querySelector(':scope > [data-page="'+(same?.dataset.tab??sheet.dataset.page)+'"]');
      if(dest)selectTab(dest,false);
    }
  }
}
models.forEach((m,i)=>{
  m.svg=panes[i].querySelector('svg');
  const elements=query(m.svg,'[data-node]');
  m.nodes.forEach((n,j)=>{
    n.el=elements[j];
    n.sheet=n.el.parentElement;
    n.model=m;
    n.el.onclick=e=>{e.stopPropagation();choose(n)};
    n.el.setAttribute('tabindex','0');
    n.el.onkeydown=e=>{if(e.key==='Enter'){e.stopPropagation();choose(n)}};
    n.badge=shape(n.el,'rect',{width:'100%',height:'100%',fill:'none','pointer-events':'none'});
    n.label=shape(n.el,'text',{x:3,y:12,'font-size':11,fill:'#14345d',stroke:'white','stroke-width':3,'paint-order':'stroke','pointer-events':'none'});
    n.label.textContent=n.name;
    all.push(n);
  });
  m.byId=new Map();
  for(const n of m.nodes)if(n.props.ID)m.byId.set(n.props.ID,m.byId.has(n.props.ID)?null:n);
  for(const tab of query(m.svg,'[data-tab]')){
    tab.onclick=e=>{e.stopPropagation();selectTab(tab.parentElement.querySelector(':scope > [data-page="'+tab.dataset.tab+'"]'));refresh()};
  }
});
function differences(a,b){
  const keys=['name','kind','path','box','links'];
  const changed=keys.filter(k=>JSON.stringify(a[k])!==JSON.stringify(b[k]));
  for(const k of new Set([...Object.keys(a.props),...Object.keys(b.props)]))
    if((k!=='ID'||(a.props.ID&&b.props.ID))&&a.props[k]!==b.props[k])changed.push(k);
  return changed;
}
if(compare){
  const [before,after]=models;
  const byKey=new Map(before.nodes.map(n=>[n.key,n]));
  for(const n of after.nodes){
    const old=byKey.get(n.key);
    if(!old||old.peer){n.change='Added';continue}
    n.peer=old;old.peer=n;
    n.diff=old.diff=differences(n,old);
    if(n.diff.length)n.change=old.change='Changed';
  }
  before.nodes.filter(n=>!n.peer).forEach(n=>n.change='Removed');
}
function choose(n){
  selected=n;
  $('choose').value=String(all.indexOf(n));
  if(n.hidden)$('hidden').checked=true;
  for(let el=n.el;el;el=el.parentElement){
    if(el.hasAttribute('data-node')&&n.model.nodes[el.dataset.node].hidden)$('hidden').checked=true;
    if(el.hasAttribute('data-page'))selectTab(el);
  }
  refresh();
  n.el.scrollIntoView({block:'nearest',inline:'nearest'});
  $('detail').parentElement.scrollTop=0;
}
function inspect(){
  const n=selected, detail=$('detail');detail.replaceChildren();
  if(!n){
    make(detail,'div','Inspection','eyebrow');
    make(detail,'p','Select a control to inspect its properties and anchors.','muted');
    for(const name of Object.keys(colors))if(compare)make(detail,'span','● '+name+'  ',name);
    return;
  }
  make(detail,'div',n.kind,'eyebrow');make(detail,'h2',n.name);
  make(detail,'div',n.path.join(' / '),'muted');
  if(n.approx)make(detail,'p','Estimated or unresolved geometry','warn');
  if(n.change){
    make(detail,'p',n.change+(n.diff?.length?' · '+n.diff.join(', '):''),'status '+n.change);
    if(n.peer&&n.diff.length){
      const old=n.model===models[0]?n:n.peer, next=old.peer;
      for(const key of n.diff){
        const value=item=>key==='box'?boxString(item.box):key==='links'?item.links.map(x=>x.join(' ')).join(', '):
          key==='path'?item.path.join(' / '):['name','kind'].includes(key)?item[key]:item.props[key]??'—';
        make(detail,'div',value(old)+' → '+value(next),'diff');
      }
    }
  }
  const dl=make(detail,'dl','');
  for(const [k,v] of Object.entries({Bounds:boxString(n.current),...n.props})){
    make(dl,'dt',k);make(dl,'dd',v);
  }
  if(n.links.length)make(detail,'h3','Anchors');
  for(const [edge,id,side] of n.links){
    const target=n.model.byId.get(id);
    make(detail,'div',edge+' → '+(target?.name||id)+'.'+side,'anchor');
  }
}
function drawLinks(n){
  if(!$('links').checked||!n||!n.el.getBoundingClientRect().width)return;
  const sheet=n.sheet, m=n.model;
  const [l,t,r,b]=n.current;
  for(const [edge,id,side] of n.links){
    const other=m.byId.get(id);
    if(id!=='parent'&&id!=='self'&&(!other||other.sheet!==sheet||other.el.getAttribute('display')==='none'))continue;
    const rect=id==='parent'?[0,0,sheet.parentElement.width.baseVal.value,sheet.parentElement.height.baseVal.value-20*Number(sheet.dataset.tabs)]:
               id==='self'?n.current:other.current;
    const x=edge==='left'?l:edge==='right'?r:(l+r)/2;
    const y=edge==='top'?t:edge==='bottom'?b:(t+b)/2;
    const h=edge==='left'||edge==='right';
    const end={left:rect[0],right:rect[2],top:rect[1],bottom:rect[3],height:(rect[0]+rect[2])/2,width:(rect[1]+rect[3])/2}[side];
    if(end===undefined)continue;
    const ex=h?end:(id==='parent'?x:(rect[0]+rect[2])/2);
    const ey=h?(id==='parent'?y:(rect[1]+rect[3])/2):end;
    const layer=shape(sheet,'g',{'data-overlay':'anchor','pointer-events':'none'});
    shape(layer,'path',{d:'M'+x+' '+y+' L'+ex+' '+ey,stroke:'#6741bf','stroke-width':1.5,'stroke-dasharray':'4 2'});
    shape(layer,'circle',{cx:x,cy:y,r:3,fill:'#6741bf'});
    shape(layer,'circle',{cx:ex,cy:ey,r:3,fill:'#fff',stroke:'#6741bf'});
  }
}
function fit(){
  const available=Math.max(200,$('canvas').clientWidth-48-20*(models.length-1));
  zoom=follow?Math.min(1,available/models.length/dims[0]):1;
  $('fit').textContent=follow?'Fit · '+Math.round(zoom*100)+'%':'100%';
  models.forEach((m,i)=>{
    const holder=panes[i].querySelector('.holder');
    holder.style.width=dims[0]*zoom+'px';holder.style.height=dims[1]*zoom+'px';
    m.svg.style.transform='scale('+zoom+')';
  });
}
function refresh(){
  dims=['width','height'].map(id=>Math.round(Number($(id).value)));
  if(dims.some(v=>!Number.isFinite(v)||v<1||v>32768))return;
  const [width,height]=dims;
  const shown=[],issues=[];
  let estimateCount=0;
  models.forEach((m,i)=>{
    attr(m.svg,{width,height});
    const design=dims.every((v,k)=>v===m.size[k]);
    const initial=dims.every((v,k)=>v===m.initialSize[k]);
    query(m.svg,'[data-overlay]').forEach(x=>x.remove());
    const sheets=new Map();
    for(const n of m.nodes){
      n.current=design?n.box:initial?n.initial:n.box.map((v,k)=>v+Math.round(n.delta[k]*(dims[k%2]-m.size[k%2])/m.probe));
      const [x,y,r,b]=n.current;
      attr(n.el,{x,y,width:Math.max(1,r-x),height:Math.max(1,b-y),display:n.hidden&&!$('hidden').checked?'none':'inline',opacity:n.hidden?0.5:1});
      n.label.setAttribute('display',$('names').checked?'inline':'none');
      n.problem=false;
      const parent=n.sheet.parentElement;
      n.invisible=n.hidden||(parent!==m.svg&&m.nodes[parent.dataset.node].invisible);
      if(n.invisible)continue;
      if(n.approx&&!design)estimateCount++;
      if(x<0||y<0||r>parent.width.baseVal.value||b>parent.height.baseVal.value-20*Number(n.sheet.dataset.tabs)||r<=x||b<=y){
        n.problem=true;issues.push([n,'Outside bounds · '+n.name]);
      }
      if(n.kind==='GroupBox'||n.kind==='Splitter')continue;
      if(!sheets.has(n.sheet))sheets.set(n.sheet,[]);
      const others=sheets.get(n.sheet);
      for(const other of others){
        const [u,v,s,t]=other.current;
        const left=Math.max(x,u),top=Math.max(y,v),w=Math.min(r,s)-left,h=Math.min(b,t)-top;
        if(w<=0||h<=0)continue;
        n.problem=other.problem=true;
        issues.push([n,n.name+' × '+other.name]);
        if($('issues').checked)shape(n.sheet,'rect',{x:left,y:top,width:w,height:h,fill:'#dc213b','fill-opacity':0.36,'data-overlay':'collision','pointer-events':'none'});
      }
      others.push(n);
    }
    for(const line of query(m.svg,'[data-guide]')){
      const axis=Number(line.dataset.guide), pos=Number(line.dataset.pos), far=Number(line.dataset.far);
      const delta=m.size[axis]+m.probe-m.initialSize[axis];
      const coord=pos+(delta?Math.round((far-pos)*(dims[axis]-m.initialSize[axis])/delta):0);
      attr(line,{display:$('guides').checked?'inline':'none','pointer-events':'none',...(axis?{x1:0,x2:'100%',y1:coord,y2:coord}:{y1:0,y2:'100%',x1:coord,x2:coord})});
    }
    if(initial)for(const note of m.notes)shown.push(note);
  });
  for(const n of all){
    const focus=selected&&(n===selected||n.peer===selected);
    const stroke=focus?'#1762cd':n.problem&&$('issues').checked?'#cf334d':n.change&&$('changes').checked?colors[n.change]:
      n.hidden?'#476582':n.approx?'#c37800':'none';
    attr(n.badge,{stroke,'stroke-width':focus?5:3,'stroke-dasharray':n.approx||n.hidden?'4 2':'none'});
  }
  drawLinks(selected);drawLinks(selected?.peer);
  const changes=all.filter(n=>n.change&&(n.change!=='Changed'||n.model===models[1]));
  $('counts').textContent=issues.length+' layout '+(issues.length===1?'finding':'findings')+' · '+estimateCount+' uncertain'+(compare?' · '+changes.length+' changes':'');
  $('accuracy').textContent=models.every(m=>[m.size,m.initialSize].some(sz=>dims.every((v,i)=>v===sz[i])))?'Snapshot geometry':'Interpolated geometry';
  const list=$('list');list.replaceChildren();
  const add=(n,label,cls='')=>{
    const item=make(list,'button',label,cls);
    item.onclick=()=>choose(n);
  };
  if(compare){
    make(list,'h3','Changes · '+changes.length);
    for(const n of changes)add(n,n.change+' · '+n.name,n.change);
  }
  make(list,'h3','Layout findings · '+issues.length);
  for(const [n,label] of issues.slice(0,100))add(n,(compare?(n.model===models[0]?'Before · ':'After · '):'')+label,'Removed');
  if(issues.length>100)make(list,'p','First 100 shown.','muted');
  if(!issues.length)make(list,'p','No overlaps or boundary violations.','muted');
  for(const msg of shown.slice(0,8))make(list,'p',msg,'muted');
  inspect();fit();
}
function resize(w,h){
  $('width').value=w;$('height').value=h;refresh();
}
for(const id of ['width','height']){
  $(id).onchange=()=>resize(...['width','height'].map((key,i)=>Math.min(32768,Math.max(1,Math.round(Number($(key).value)||dims[i])))));
  $(id).onkeydown=e=>{if(e.key==='Enter')$(id).blur()};
}
for(const el of query(document,'input[type=checkbox]'))el.onchange=refresh;
$('design').onclick=()=>resize(...models.at(-1).size);
$('target').onclick=()=>resize(...models.at(-1).initialSize);
$('fit').onclick=()=>{follow=!follow;fit()};
$('choose').onchange=()=>choose(all[Number($('choose').value)]);
all.forEach((n,i)=>{
  const label=(compare?(n.model===models[0]?'Before · ':'After · '):'')+n.name+(n.hidden?' (hidden)':'');
  make($('choose'),'option',label).value=i;
});
function download(m){
  const copy=m.svg.cloneNode(true);
  copy.removeAttribute('style');
  query(copy,'[display="none"]').forEach(el=>el.remove());
  for(const el of [copy,...query(copy,'*')]){
    for(const a of Array.from(el.attributes))if(a.name.startsWith('data-')||a.name==='tabindex')el.removeAttribute(a.name);
  }
  const link=document.createElement('a');
  link.href=URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(copy)],{type:'image/svg+xml'}));
  link.download=m===models.at(-1)?'form.svg':'before.svg';link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),1000);
}
panes.forEach((pane,i)=>{
  pane.querySelector('button').onclick=()=>download(models[i]);
  const grip=pane.querySelector('.grip');
  grip.onpointerdown=e=>{
    const x=e.clientX,y=e.clientY,[w,h]=dims,scale=zoom;
    grip.setPointerCapture(e.pointerId);
    grip.onpointermove=ev=>{
      const limit=v=>Math.min(32768,Math.max(40,Math.round(v)));
      resize(limit(w+(ev.clientX-x)/scale),limit(h+(ev.clientY-y)/scale));
    };
    grip.onlostpointercapture=()=>{grip.onpointermove=null};
  };
});
window.addEventListener('resize',fit);
resize(...models.at(-1).initialSize);

"""


def inspector(current, size=None, before=None):
    target = size or form_size(current[0])
    models, panes = [], []
    sources = [("Before", before), ("After", current)] if before else [("Form", current)]
    for index, (label, (root, assets, records)) in enumerate(sources):
        svg, model = draw(root, target, assets, records, interactive=True)
        svg = svg.replace('id="rows"', f'id="rows{index}"').replace("url(#rows)", f"url(#rows{index})")
        model["initialSize"] = target
        models.append(model)
        panes.append(f'<section class="pane"><div class="pane-head"><strong>{label}</strong>'
                     f'<span>{escape(model["title"])}</span><button>Export SVG</button></div>'
                     f'<div class="holder">{svg}<div class="grip" title="Drag to resize"></div></div></section>')
    payload = json.dumps(models, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    digest = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
    toggles = "".join(f'<label{hidden}><input id="{key}" type="checkbox"{checked}>{title}</label>'
                      for key, title, checked, hidden in [
                          ("issues", "Overlaps", " checked", ""), ("changes", "Changes", " checked", "" if before else ' style="display:none"'),
                          ("links", "Anchors", " checked", ""), ("guides", "Guides", "", ""),
                          ("hidden", "Hidden", "", ""), ("names", "Names", "", "")])
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
<title>Ordinary forms · Inspector</title><style>{CSS}</style></head><body>
<header><span class="logo">1C</span><strong>Form inspector</strong><span>Offline · Layout estimate</span></header>
<div class="toolbar"><div class="group"><input id="width" aria-label="Width" type="number" min="1" max="32768"> ×
<input id="height" aria-label="Height" type="number" min="1" max="32768"></div>
<div class="group"><button id="design">Design</button><button id="target">Reset</button><button id="fit">Fit</button></div>
<div class="toggles">{toggles}</div></div>
<div class="stats"><b id="counts"></b><span>Drag the green corner to resize</span><span id="accuracy"></span></div>
<main><div id="canvas"><div class="panes">{''.join(panes)}</div></div>
<aside><select id="choose" aria-label="Select control"><option disabled selected>Find a control…</option></select>
<div id="detail"></div><div id="list"></div></aside></main>
<script type="application/json" id="models">{payload}</script><script>{SCRIPT}</script></body></html>"""
