// Local stand-in for the .dc.html runtime (NOT the real one), with dc-import.
(function(){
  window.DCLogic = class { constructor(p){ this.props=p; this.state={}; } setState(o){ Object.assign(this.state, typeof o==='function'?o(this.state):o); this.__render(); } forceUpdate(){ this.__render(); } };
  function get(scope, path){ path=path.trim(); if(path==='true')return true; if(path==='false')return false; if(/^-?\d+(\.\d+)?$/.test(path)) return Number(path); let v=scope; for(const k of path.split('.')){ if(v==null) return undefined; v=v[k]; } return v; }
  function interp(str, scope){ const m=str.match(/^\s*\{\{([^}]+)\}\}\s*$/); if(m) return get(scope,m[1]); return str.replace(/\{\{([^}]+)\}\}/g,(_,p)=>{const v=get(scope,p); return v==null?'':String(v);}); }
  const camel=s=>s.replace(/-([a-z])/g,(_,c)=>c.toUpperCase());
  function proc(node, scope, out){
    if(node.nodeType===3){ const v=interp(node.textContent,scope); out.appendChild(document.createTextNode(v==null?'':String(v))); return; }
    if(node.nodeType!==1) return;
    const tag=node.localName;
    if(tag==='sc-for'){ const list=interp(node.getAttribute('list'),scope)||[]; const as=node.getAttribute('as')||'item'; list.forEach((it,i)=>{ const s=Object.create(scope); s[as]=it; s.$index=i; for(const c of node.childNodes) proc(c,s,out); }); return; }
    if(tag==='sc-if'){ if(interp(node.getAttribute('value'),scope)) for(const c of node.childNodes) proc(c,scope,out); return; }
    if(tag==='helmet') return;
    if(tag==='dc-import'){ const props={}; for(const a of node.attributes){ if(a.name==='name'||a.name.startsWith('hint-')) continue; props[camel(a.name)]=interp(a.value,scope); } const box=document.createElement('div'); out.appendChild(box); mount(load(node.getAttribute('name')+'.dc.html'), box, props, false); return; }
    const el=document.createElementNS(node.namespaceURI, node.localName);
    for(const a of node.attributes){ if(/^on[A-Z]/.test(a.name)||a.name.startsWith('hint-')) continue; const v=interp(a.value,scope); if(v===false||v==null) continue; el.setAttribute(a.name, String(v)); }
    for(const c of node.childNodes) proc(c,scope,el);
    out.appendChild(el);
  }
  function load(path){ const x=new XMLHttpRequest(); x.open('GET',path,false); x.send(); return new DOMParser().parseFromString(x.responseText,'text/html'); }
  function mount(doc, host, extra, isRoot){
    const xdc=doc.querySelector('x-dc'); const tpl=document.createElement('template'); tpl.innerHTML=xdc.innerHTML;
    // Child helmet <style> is applied (fonts come from the importer); root helmet fully.
    const helm=tpl.content.querySelector('helmet'); if(helm){ for(const c of Array.from(helm.children)) if(isRoot||c.localName==='style') document.head.appendChild(c.cloneNode(true)); }
    const sc=doc.querySelector('script[data-dc-script]');
    const defs=JSON.parse(sc.getAttribute('data-props')||'{}'); const props={};
    for(const k in defs){ if(k[0]!=='$' && defs[k] && 'default' in defs[k]) props[k]=defs[k].default; }
    Object.assign(props, extra);
    const Comp=new Function('DCLogic', sc.textContent+'\nreturn Component;')(window.DCLogic);
    const inst=new Comp(props);
    inst.__render=()=>{ const vals=inst.renderVals(); host.innerHTML=''; const frag=document.createDocumentFragment(); for(const c of tpl.content.childNodes) proc(c, vals, frag); host.appendChild(frag); };
    inst.__render();
  }
  document.addEventListener('DOMContentLoaded', function(){
    const host=document.querySelector('x-dc'); host.style.display='block';
    const q=new URLSearchParams(location.search); const extra={}; for(const [k,v] of q) extra[k]=v;
    mount(document, host, extra, true);
  });
})();
