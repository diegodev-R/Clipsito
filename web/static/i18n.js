// Traducción de la interfaz. Los textos del código y los datos siguen en español; esto traduce solo
// lo que se pinta en pantalla (texto, title, placeholder…) y los confirm/alert, con el diccionario
// static/i18n/<idioma>.json que el servidor deja en window.NX_DICT. Las mismas reglas están en app.py (tr).
//  · Clave exacta: "Cerrar" → "Close".
//  · Clave con {}: "¿Quitar {} de favoritos?" → "Remove {} from favorites?" (en la salida {1}, {2}… cambian el orden).
//  · Si no hay clave: se separa por " · ", se quita un número delante o un «:» / «…» / «✓» detrás y se prueba otra vez.
// Lo que va dentro de un elemento con translate="no" (títulos de cortes, nombres de canales…) no se toca.
(function(){
  const LANG = window.NX_LANG || 'es';
  if(/[?&]i18ndebug\b/.test(location.search)) window.NX_I18N_DEBUG = true;  // apunta en NX_MISS lo que queda sin traducir
  const D = window.NX_DICT || {};
  document.documentElement.lang = LANG;
  const exact = new Map(), pats = [];
  const esc = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  for(const [k, v] of Object.entries(D)){
    if(!k.includes('{}')){ exact.set(k, v); continue; }
    pats.push([new RegExp('^' + esc(k).replace(/\\\{\\\}/g, '(.+?)') + '$'), v, k.replace(/\{\}/g, '').length]);
  }
  pats.sort((a, b) => b[2] - a[2]);  // las claves más largas (más concretas) primero
  const fill = (v, g) => { let i = 0; return v.replace(/\{(\d*)\}/g, (_, n) => { const x = g[n ? +n - 1 : i++]; return x == null ? '' : x; }); };
  const cache = new Map();
  // separa en frases y traduce de cada vez el trozo más largo que tenga traducción
  function sentences(s, depth){
    const p = s.split(/(?<=[.!?…])\s+(?=[¿¡«(A-ZÁÉÍÓÚÑ0-9])/);
    if(p.length < 2) return s;
    const out = []; let i = 0, changed = false;
    while(i < p.length){
      let j = p.length, t = null;
      for(; j > i; j--){ const c = p.slice(i, j).join(' '); const x = tn(c, depth + 1, true); if(x !== c || j === i + 1){ t = x; changed = changed || x !== c; break; } }
      out.push(t); i = j;
    }
    return changed ? out.join(' ') : s;
  }
  function tn(s, depth, nosent){
    if(depth > 6) return s;
    let r = exact.get(s);
    if(r !== undefined) return r;
    for(const [re, v] of pats){
      const m = re.exec(s);
      if(m) return fill(v, m.slice(1).map(x => tn(x, depth + 1)));
    }
    if(!nosent){ const x = sentences(s, depth); if(x !== s) return x; }
    for(const sep of [' · ', ' — ']){
      if(!s.includes(sep)) continue;
      const parts = s.split(sep), t = parts.map(p => tn(p, depth + 1));
      if(t.some((x, i) => x !== parts[i])) return t.join(sep);
    }
    let m = /^([^:]{2,60}):\s+(.+)$/.exec(s);
    if(m){ const a = tn(m[1], depth + 1), b = tn(m[2], depth + 1); if(a !== m[1] || b !== m[2]) return a + ': ' + b; }
    m = /^([\d.,]+(?:\s?%)?\s+)(.+)$/.exec(s);
    if(m){ const t = tn(m[2], depth + 1); if(t !== m[2]) return m[1] + t; }
    m = /^(.+?)(\s*(?::|…|✓|\.|!|\(|\s—)\s*)$/.exec(s);
    if(m){ const t = tn(m[1], depth + 1); if(t !== m[1]) return t + m[2]; }
    m = /^(\s*(?:⭐|·|—|✓|⚠️?|\(|«|\))\s*)(.+)$/.exec(s);
    if(m){ const t = tn(m[2], depth + 1); if(t !== m[2]) return m[1] + t; }
    return s;
  }
  function T(s){
    if(LANG === 'es' || s == null) return s;
    s = String(s);
    if(!/[A-Za-zÁÉÍÓÚáéíóúñ¿¡]/.test(s)) return s;
    let r = cache.get(s);
    if(r !== undefined) return r;
    const lead = s.match(/^\s*/)[0], trail = s.slice(lead.length).match(/\s*$/)[0];
    const core = s.slice(lead.length, s.length - trail.length).replace(/\s+/g, ' ');
    const t = tn(core, 0);
    r = t === core ? s : lead + t + trail;
    if(cache.size > 5000) cache.clear();
    cache.set(s, r);
    if(window.NX_I18N_DEBUG && r === s && /[áéíóúñ¿¡]|\b(de|la|el|los|las|que|con|para|sin|una|del|tus?|ya|más|hay)\b/i.test(core)) {
      (window.NX_MISS = window.NX_MISS || new Set()).add(core);
    }
    return r;
  }
  window.T = T;
  if(LANG === 'es') return;

  const ATTRS = ['title', 'placeholder', 'aria-label', 'alt'];
  const SKIP = {SCRIPT:1, STYLE:1, TEXTAREA:1, CODE:1, PRE:1};
  const blocked = el => !el || SKIP[el.nodeName] || (el.closest && el.closest('[translate="no"]'));
  function txt(n){
    if(blocked(n.parentElement)) return;
    const v = n.data, t = T(v);
    if(t !== v) n.data = t;
  }
  function attrs(el){
    if(el.closest('[translate="no"]')) return;
    for(const a of ATTRS){
      const v = el.getAttribute(a);
      if(v){ const t = T(v); if(t !== v) el.setAttribute(a, t); }
    }
    if(el.nodeName === 'INPUT' && (el.type === 'button' || el.type === 'submit') && el.value){ const t = T(el.value); if(t !== el.value) el.value = t; }
  }
  function walk(root){
    if(root.nodeType === 3){ txt(root); return; }
    if(root.nodeType !== 1) return;
    if(SKIP[root.nodeName]){ if(root.nodeName === 'TEXTAREA') attrs(root); return; }
    if(root.getAttribute && root.getAttribute('translate') === 'no') return;
    attrs(root);
    const w = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      acceptNode: n => {
        if(n.nodeType !== 1) return NodeFilter.FILTER_ACCEPT;
        if(n.nodeName === 'TEXTAREA' && n.getAttribute('translate') !== 'no') attrs(n);  // su placeholder sí
        return SKIP[n.nodeName] || n.getAttribute('translate') === 'no' ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;
      }
    });
    let n;
    while((n = w.nextNode())){ if(n.nodeType === 3) txt(n); else attrs(n); }
  }
  new MutationObserver(list => {
    for(const m of list){
      if(m.type === 'childList') m.addedNodes.forEach(walk);
      else if(m.type === 'characterData') txt(m.target);
      else if(m.type === 'attributes' && m.target.nodeType === 1) attrs(m.target);
    }
  }).observe(document.documentElement, {childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ATTRS});
  const _c = window.confirm.bind(window), _a = window.alert.bind(window), _p = window.prompt.bind(window);
  window.confirm = m => _c(T(m));
  window.alert = m => _a(T(m));
  window.prompt = (m, d) => _p(T(m), d);
  document.addEventListener('DOMContentLoaded', () => { walk(document.body); document.title = T(document.title); });
})();
