(() => {
  'use strict';
  const prefix = 'evovision.workspace.v1.';
  const memory = new Map();
  function get(key, fallback) {
    if (memory.has(key)) return memory.get(key);
    try {
      const raw = localStorage.getItem(prefix + key);
      return raw === null ? fallback : JSON.parse(raw);
    } catch { return fallback; }
  }
  function changed(key, value) {
    if (key === 'textSize') document.documentElement.dataset.textSize = value === 'large' ? 'large' : 'standard';
    if (key === 'motion') document.documentElement.dataset.motion = value === 'reduce' ? 'reduce' : 'system';
    window.dispatchEvent(new CustomEvent('studio-preference-change', {detail:{key, value}}));
  }
  function set(key, value) {
    const raw = JSON.stringify(value);
    let saved = true;
    try { localStorage.setItem(prefix + key, raw); }
    catch { saved = false; }
    memory.set(key, value);
    changed(key, value);
    if (!saved) window.dispatchEvent(new Event('studio-preference-session-only'));
    return saved;
  }
  window.addEventListener('storage', event => {
    if (!event.key?.startsWith(prefix)) return;
    const key = event.key.slice(prefix.length);
    memory.delete(key);
    changed(key, get(key, null));
  });
  window.StudioPrefs = {get, set, reducedMotion:() => get('motion', 'system') === 'reduce' || matchMedia('(prefers-reduced-motion:reduce)').matches};
  changed('textSize', get('textSize', 'standard'));
  changed('motion', get('motion', 'system'));
  if (parent !== window) {
    document.addEventListener('keydown', event => {
      if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key === ',') {
        event.preventDefault();
        parent.postMessage({type:'studio-open-settings'}, location.origin);
      }
    });
  }
})();
