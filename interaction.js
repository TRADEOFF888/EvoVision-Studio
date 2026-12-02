(() => {
  const root = document.documentElement;
  root.dataset.navigation = 'keyboard';
  window.addEventListener('pointerdown', () => { root.dataset.navigation = 'pointer'; }, true);
  window.addEventListener('keydown', event => {
    if (event.key === 'Tab' || (event.key.startsWith('Arrow') && !(event.target instanceof Element && event.target.matches('input,textarea')))) {
      root.dataset.navigation = 'keyboard';
    }
  }, true);

  // Discrete changes of content only. On quick successive selections, finish the
  // current fade with the newest content rather than restarting it on every tap.
  const active = new Map();
  function settle(element) {
    if (!element || active.has(element) || !element.animate || window.StudioPrefs.reducedMotion()) return;
    const animation = element.animate([{opacity:.84}, {opacity:1}], {
      duration:130, easing:'cubic-bezier(.2,.78,.24,1)'
    });
    active.set(element, animation);
    animation.finished.then(() => active.delete(element), () => active.delete(element));
  }
  function syncMotion() {
    if (window.StudioPrefs.reducedMotion()) for (const animation of active.values()) animation.cancel();
  }
  matchMedia('(prefers-reduced-motion: reduce)').addEventListener('change', syncMotion);
  window.addEventListener('studio-preference-change', event => { if (event.detail.key === 'motion') syncMotion(); });
  window.StudioMotion = {settle};
})();
