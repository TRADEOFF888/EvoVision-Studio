/* Both shells place their tabs in the host toolbar. Hidden plugin views keep running. */
(() => {
  'use strict';
  const native = window.chrome?.webview;
  const strip = document.getElementById('studio-tabs');
  const room = document.getElementById('plugin-views');
  const plugins = new Map();
  let current = 'editor';
  let ready = false;
  let lastLayout = '';
  function positionNativeTabs() {
    if (!native) return;
    const bounds = strip.getBoundingClientRect();
    const layout = {type:'tab-layout', x:bounds.x, y:bounds.y, width:bounds.width,
      height:bounds.height, viewport:window.innerWidth, visible:!document.querySelector('dialog[open]')};
    const key = JSON.stringify(layout);
    if (lastLayout !== key) { lastLayout = key; native.postMessage(layout); }
  }
  function select(id) {
    if (id !== 'editor' && !plugins.get(id)?.open) return;
    current = id;
    for (const item of plugins.values()) item.frame.hidden = item.id !== id;
    room.hidden = id === 'editor';
    document.body.classList.toggle('viewing-plugin', id !== 'editor');
    notify();
    if (id === 'editor') window.focus();
    else plugins.get(id).frame.focus();
  }
  function closePlugin(id) {
    const item = plugins.get(id);
    if (!item) return;
    item.open = false;
    if (current === id) select('editor'); else notify();
  }
  function removePlugin(id) {
    const item = plugins.get(id);
    if (!item) return;
    plugins.delete(id);
    item.frame.remove();
    if (current === id) select('editor'); else notify();
  }
  function openPlugin({id, title, url}) {
    const href = new URL(url, location.href);
    if (!id || id === 'editor' || href.origin !== location.origin) throw Error('插件地址无效');
    let item = plugins.get(id);
    if (item && item.url !== href.href) { removePlugin(id); item = null; }
    if (!item) {
      const frame = document.createElement('iframe');
      frame.title = title;
      frame.id = 'plugin-view-' + id;
      frame.src = href.href;
      room.appendChild(frame);
      plugins.set(id, item = {id, title, frame, url:href.href, open:false});
    }
    item.open = true;
    select(id);
    return item.frame.contentWindow;
  }
  function notify() {
    const tabs = [...plugins.values()].filter(x=>x.open).map(x=>({id:x.id,title:x.title}));
    if (native) {
      native.postMessage({type:'tabs',tabs,active:current,ready});
      positionNativeTabs();
      return;
    }
    strip.replaceChildren();
    strip.hidden = false;
    for (const tab of [{id:'editor',title:'图像编辑'}, ...tabs]) {
      const row = document.createElement('div');
      const button = document.createElement('button');
      button.type = 'button'; button.textContent = tab.title; button.dataset.tab = tab.id;
      button.setAttribute('aria-pressed', String(tab.id === current));
      button.onclick = () => select(tab.id);
      row.appendChild(button);
      if (tab.id !== 'editor') {
        const close = document.createElement('button');
        close.type = 'button'; close.textContent = '×'; close.dataset.closeTab = tab.id;
        close.setAttribute('aria-label','关闭 ' + tab.title + ' 标签'); close.onclick = () => closePlugin(tab.id);
        row.appendChild(close);
      }
      strip.appendChild(row);
    }
  }
  document.body.classList.add(native ? 'desktop-client' : 'web-compat');
  if (native) {
    const layoutObserver = new ResizeObserver(positionNativeTabs);
    for (const el of [strip, strip.parentElement, document.querySelector('.brand')]) layoutObserver.observe(el);
    new MutationObserver(positionNativeTabs).observe(document.getElementById('dialog'), {attributes:true,attributeFilter:['open']});
    window.addEventListener('resize',positionNativeTabs);
  }
  window.StudioTabs = { openPlugin, closePlugin, removePlugin, select, ready() { ready = true; notify(); } };
  native?.addEventListener('message', e => {
    const msg = e.data;
    if (msg.type === 'select') select(msg.id);
    if (msg.type === 'close') closePlugin(msg.id);
    if (msg.type === 'library') { select('editor'); window.dispatchEvent(new Event('studio-library')); }
  });
  notify();
})();
