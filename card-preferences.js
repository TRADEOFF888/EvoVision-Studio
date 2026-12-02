(() => {
  'use strict';
  const tabs = {adjust:'调整', color:'色彩', effects:'质感'};
  const ids = {
    adjust:['basic','tone-curves','color-finish','color-info'],
    color:['white-balance','rgb-curves','reference','split-rgb','scatter','refraction'],
    effects:['texture','diffusion','halation','spotlight','finish']
  };
  const labels = {
    basic:'明暗与对比', 'white-balance':'色温与色调', 'tone-curves':'节点曲线', 'color-finish':'颜色细调', 'color-info':'色彩管理',
    'rgb-curves':'RGB 曲线', reference:'参考色彩匹配', 'split-rgb':'阴影与高光', scatter:'光色散射', refraction:'六色色彩塑形',
    spotlight:'聚光塑形', halation:'高光辉光', diffusion:'柔光扩散', texture:'颗粒与细节', finish:'画面修饰'
  };
  const prefKey = tab => 'cards.' + tab;
  const layouts = new Map();
  let panel = null, manager = null, menu = null, toast = null, toastTimer = 0;

  function load(tab) {
    const known = ids[tab];
    const raw = window.StudioPrefs.get(prefKey(tab), null);
    const valid = list => (Array.isArray(list) ? list : []).filter(id => known.includes(id));
    const order = valid(raw?.order);
    // Insert the new primary card ahead of a legacy layout without reordering existing cards.
    if (tab === 'color' && !order.includes('white-balance')) order.unshift('white-balance');
    return {order:[...new Set([...order, ...known])], hidden:[...new Set(valid(raw?.hidden))]};
  }
  function layout(tab) {
    if (!layouts.has(tab)) layouts.set(tab, load(tab));
    return layouts.get(tab);
  }
  function setVisible(tab, id, visible) {
    const current = layout(tab);
    const hidden = current.hidden.filter(other => other !== id);
    if (!visible) hidden.push(id);
    window.StudioPrefs.set(prefKey(tab), {order:current.order, hidden});
  }
  function move(tab, source, target) {
    const current = layout(tab), order = current.order.slice();
    const from = order.indexOf(source), to = order.indexOf(target);
    if (from < 0 || to < 0 || from === to) return;
    order.splice(from, 1); order.splice(to, 0, source);
    window.StudioPrefs.set(prefKey(tab), {order, hidden:current.hidden});
  }
  function reset(tab) { window.StudioPrefs.set(prefKey(tab), {order:ids[tab].slice(), hidden:[]}); }

  const nonzero = value => Number.isFinite(Number(value)) && Math.abs(Number(value)) > 1e-9;
  const changed = (group, keys) => keys.some(key => nonzero(group?.[key]));
  function curveChanged(curves, rgb) {
    const math = window.StudioCurves;
    return (rgb ? math.rgbNames : math.names).some(key => math.normalize(curves?.[key], key)
      .some(([x,y]) => Math.abs(y - (rgb || key === 'contrast' ? x : .5)) > 1e-9));
  }
  function contributes(id, state) {
    const c = state.color || {}, e = state.effects || {};
    switch (id) {
      case 'basic': return changed(state.settings, ['exposure','contrast','highlights','shadows']);
      case 'white-balance': return changed(state.settings, ['temperature','tint','saturation']);
      case 'tone-curves': return curveChanged(state.curves, false);
      case 'rgb-curves': return curveChanged(state.rgbCurves, true);
      case 'color-finish': return changed(c, ['vibrance','hue','fade']);
      case 'reference': return c.matchStats?.mean?.length === 3 && c.matchStats.mean.every(Number.isFinite) && changed(c, ['colorMatch','colorMatchTone']);
      case 'split-rgb': return changed(c, ['shadowR','shadowG','shadowB','highlightR','highlightG','highlightB']);
      case 'scatter': return changed(c, ['scatteringShadow','scatteringHighlight']) ||
        (nonzero((c.separation ?? 50) - 50) && changed(c, ['shadowR','shadowG','shadowB','highlightR','highlightG','highlightB']));
      case 'refraction': {
        const wheel = c.refractionWheel;
        return ['refractionHue','refractionSaturation','refractionDensity'].some(key => Array.isArray(c[key]) && c[key].some(nonzero)) ||
          (['low','high'].every(side => wheel?.[side]?.length === 6) && ['low','high'].some(side => wheel[side].some((p,i) => nonzero((p?.h ?? 60*i) - 60*i) || nonzero((p?.s ?? 1) - 1))));
      }
      case 'spotlight': return changed(e, ['spotlight','pop','bias']);
      case 'halation': return nonzero(e.halation);
      case 'diffusion': return changed(e, ['diffusion','fog']) ||
        (nonzero(e.halation) && nonzero((e.threshold ?? 65) - 65)) ||
        (nonzero(e.protection) && changed(e, ['softness','filmResolution','sharpen','pop','spotlight','bias','halation']));
      case 'texture': return changed(e, ['grain','sharpen','filmResolution']);
      case 'finish': return changed(e, ['vignette','softness']);
      default: return false;
    }
  }

  function element(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function button(text, fn, cls) {
    const node = element('button', cls, text); node.type = 'button';
    node.addEventListener('click', fn); return node;
  }
  function openSettings(tab) {
    document.dispatchEvent(new CustomEvent('studio-customize-cards', {detail:{tab}}));
  }
  function notifyHidden(tab, id) {
    clearTimeout(toastTimer); toast?.remove();
    toast = element('div', 'cp-toast'); toast.setAttribute('role', 'status');
    const undo = button('撤回', () => { setVisible(tab,id,true); toast.remove(); clearTimeout(toastTimer); });
    toast.append(element('span', '', '已隐藏「' + labels[id] + '」'), undo);
    document.body.append(toast);
    toastTimer = setTimeout(() => toast.remove(), 5000);
  }
  function closeMenu(returnFocus = false) {
    if (!menu) return;
    const {node, source} = menu; menu = null; node.remove();
    if (returnFocus && source.isConnected && source.closest('[data-tool-card]')?.hidden === false) source.focus({preventScroll:true});
  }
  function showMenu(event, source, tab, id) {
    event.preventDefault(); closeMenu();
    const node = element('div', 'cp-context'); node.setAttribute('role','menu');
    const hidden = layout(tab).hidden.includes(id);
    function item(title, action) {
      const control = button(title, () => { closeMenu(); action(); });
      control.setAttribute('role','menuitem'); node.append(control);
    }
    item(hidden ? '重新显示此卡片' : '隐藏此卡片', () => {
      setVisible(tab,id,hidden);
      if (!hidden) notifyHidden(tab,id);
      if (source.closest('[data-tool-card]')?.hidden) {
        (panel?.root.querySelector('[data-tool-card]:not([hidden]) summary') || panel?.add).focus({preventScroll:true});
      } else source.focus({preventScroll:true});
    });
    item('自定义功能栏', () => openSettings(tab));
    document.body.append(node); menu = {node,source};
    const box = source.getBoundingClientRect(), size = node.getBoundingClientRect();
    const x = event.clientX || box.left + 6, y = event.clientY || box.bottom;
    node.style.left = Math.max(4,Math.min(x,innerWidth - size.width - 4)) + 'px';
    node.style.top = Math.max(4,Math.min(y,innerHeight - size.height - 4)) + 'px';
    node.firstElementChild.focus({preventScroll:true});
    node.onkeydown = e => {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeMenu(true); }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); (document.activeElement === node.firstElementChild ? node.lastElementChild : node.firstElementChild).focus(); }
    };
  }
  for (const type of ['pointerdown','focusin']) document.addEventListener(type, event => {
    if (menu && !menu.node.contains(event.target)) closeMenu();
  }, true);
  window.addEventListener('blur', () => closeMenu());
  window.addEventListener('resize', () => closeMenu());

  function applyLayout() {
    if (!panel) return;
    const {root, cards, tab, temporary, empty} = panel;
    const prefs = layout(tab);
    // Move only when order changes; normal editing must retain pointer capture and focus.
    const currentOrder = Array.from(root.children).filter(node => node.dataset.toolCard);
    const targetOrder = prefs.order.map(id => cards.get(id)).filter(Boolean);
    if (targetOrder.some((node,i) => node !== currentOrder[i])) root.append(...targetOrder);
    for (const [id, card] of cards) {
      const hidden = prefs.hidden.includes(id);
      if (!hidden) temporary.delete(id);
      card.hidden = hidden && !temporary.has(id);
      const pin = card.querySelector('.cp-pin');
      if (pin) pin.hidden = !temporary.has(id);
    }
    empty.hidden = Array.from(cards.values()).some(card => !card.hidden);
    sync(panel.state);
  }
  function sync(state) {
    if (!panel || !state) return;
    panel.state = state;
    const {tab, temporary, label, notice, peek} = panel;
    const active = layout(tab).hidden.filter(id => contributes(id,state));
    panel.active = active;
    const count = temporary.size || active.length;
    const text = temporary.size ? '临时显示 ' + count + ' 项' : count + ' 项已隐藏调整正在生效';
    notice.hidden = count === 0;
    if (count && label.textContent !== text) label.textContent = text;
    const action = temporary.size ? '收起' : '查看';
    if (peek.textContent !== action) peek.textContent = action;
    peek.setAttribute('aria-expanded', String(temporary.size > 0));
  }
  function attach(root, tab) {
    closeMenu();
    const notice = element('div','cp-hidden-notice'), label = element('span');
    const peek = button('查看', () => {
      if (panel.temporary.size) panel.temporary.clear();
      else for (const id of panel.active) panel.temporary.add(id);
      applyLayout();
    });
    notice.hidden = true; notice.append(label, peek);
    const empty = element('div','cp-empty');
    const add = button('添加功能卡片', () => openSettings(tab)); empty.append(add); empty.hidden = true;
    root.prepend(notice, empty);
    const cards = new Map();
    for (const card of root.querySelectorAll(':scope > [data-tool-card]')) {
      const id = card.dataset.toolCard; cards.set(id,card);
      const summary = card.querySelector('summary');
      if (!summary) continue;
      summary.addEventListener('contextmenu', e => { if (!e.target.closest('button,input,select,label')) showMenu(e,summary,tab,id); });
      summary.addEventListener('keydown', e => { if (e.target === summary && (e.key === 'ContextMenu' || e.key === 'F10' && e.shiftKey)) showMenu(e,summary,tab,id); });
      const pin = button('重新显示', e => { e.preventDefault(); e.stopPropagation(); setVisible(tab,id,true); summary.focus({preventScroll:true}); }, 'cp-pin');
      pin.hidden = true; summary.insertBefore(pin, summary.querySelector('.sp-reset, .curve-header-action') || summary.lastElementChild);
    }
    panel = {root,tab,cards,notice,label,peek,empty,add,temporary:new Set(),active:[],state:null};
    applyLayout();
  }

  function render(host, tab) {
    const root = element('section','cp-manager'); root.setAttribute('aria-label','自定义功能栏');
    manager = {root,tab:ids[tab] ? tab : (panel?.tab || 'adjust'),hiddenOnly:false};
    host.replaceChildren(root); drawManager();
  }
  function drawManager() {
    if (!manager?.root.isConnected) return;
    const {root,tab,hiddenOnly} = manager;
    const key = root.contains(document.activeElement) && document.activeElement.dataset.control;
    const controls = element('div','cp-tools');
    const group = element('div','cp-group'); group.setAttribute('role','group'); group.setAttribute('aria-label','功能分类');
    for (const [id,name] of Object.entries(tabs)) {
      const choose = button(name, () => { manager.tab = id; drawManager(); });
      choose.setAttribute('aria-pressed', String(tab === id)); choose.dataset.control = 'tab-' + id; group.append(choose);
    }
    const filter = element('select','cp-filter'); filter.setAttribute('aria-label','筛选功能卡片'); filter.dataset.control = 'filter';
    filter.append(new Option('全部卡片','all'),new Option('已隐藏','hidden')); filter.value = hiddenOnly ? 'hidden' : 'all';
    filter.onchange = () => { manager.hiddenOnly = filter.value === 'hidden'; drawManager(); };
    controls.append(group,filter);
    const list = element('ol','cp-card-list');
    const prefs = layout(tab);
    let dragging = null;
    for (const id of prefs.order) {
      const visible = !prefs.hidden.includes(id);
      if (hiddenOnly && visible) continue;
      const row = element('li','cp-card-row'); row.dataset.id = id;
      const handle = element('span','cp-grip'); handle.setAttribute('aria-hidden','true');
      handle.title = '拖动排序'; handle.draggable = true;
      handle.ondragstart = e => { dragging = id; row.classList.add('cp-dragging'); e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain',id); e.dataTransfer.setDragImage(row,12,15); };
      handle.ondragend = () => { dragging = null; row.classList.remove('cp-dragging'); list.querySelector('.cp-target')?.classList.remove('cp-target'); };
      const subset = prefs.order.filter(key => !hiddenOnly || prefs.hidden.includes(key));
      const index = subset.indexOf(id);
      row.ondragover = e => { if (!dragging || dragging === id) return; e.preventDefault(); e.dataTransfer.dropEffect = 'move'; list.querySelector('.cp-target')?.classList.remove('cp-target'); row.classList.add('cp-target'); };
      row.ondrop = e => { if (dragging) { e.preventDefault(); move(tab, dragging, id); } };
      const label = element('label','cp-card-name'), check = element('input'); check.type = 'checkbox'; check.checked = visible;
      check.setAttribute('aria-label', '显示' + labels[id]); check.dataset.control = id + '-visible';
      check.onchange = () => setVisible(tab,id,check.checked);
      label.append(check,element('span','',labels[id]));
      const arrows = element('div','cp-arrows');
      for (const [delta, mark, name] of [[-1,'↑','上移'],[1,'↓','下移']]) {
        const peer = subset[index + delta];
        const arrow = button(mark, () => move(tab,id,peer)); arrow.disabled = !peer;
        arrow.dataset.control = id + (delta < 0 ? '-up' : '-down'); arrow.title = name + labels[id]; arrow.setAttribute('aria-label',arrow.title); arrows.append(arrow);
      }
      row.append(handle,label,arrows); list.append(row);
    }
    if (!list.childElementCount) list.append(element('li','cp-list-empty','没有隐藏的卡片'));
    const restore = button('恢复本组默认布局', () => reset(tab), 'cp-restore'); restore.dataset.control = 'restore';
    restore.disabled = !prefs.hidden.length && prefs.order.every((id,i) => id === ids[tab][i]);
    root.replaceChildren(controls,list,restore);
    if (key) {
      const next = root.querySelector('[data-control="'+key+'"]');
      (next && !next.disabled ? next : filter).focus({preventScroll:true});
    }
  }
  window.addEventListener('studio-preference-change', event => {
    const tab = Object.keys(tabs).find(tab => event.detail?.key === prefKey(tab));
    if (!tab) return;
    layouts.set(tab, load(tab));
    if (panel?.tab === tab) applyLayout();
    if (manager?.tab === tab) drawManager();
  });
  window.StudioCards = {render, attach, sync};
})();
