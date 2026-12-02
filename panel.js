(function () {
  'use strict';

  const SVG = 'http://www.w3.org/2000/svg';
  const clone = value => JSON.parse(JSON.stringify(value));
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const modes = [
    ['exposure', '曝光', '输入亮度', '曝光变化'],
    ['contrast', '对比', '输入亮度', '输出亮度'],
    ['density', '密度', '输入亮度', '密度调整'],
    ['chroma', '彩度', '输入亮度', '彩度调整'],
    ['radiance', '辉度', '输入亮度', '明度调整'],
    ['saturation', '饱和度', '输入亮度', '色彩强度']
  ];
  const curve = key => (key === 'radiance' ? [0, 1 / 6, 1 / 3, .583, .806, 1] : [0, .25, .5, .75, 1]).map(x => ({ x, y: key === 'contrast' ? x : .5 }));
  function defaults() {
    return {
      settings: { exposure: 0, contrast: 0, saturation: 0, temperature: 0, tint: 0, shadows: 0, highlights: 0 },
      curves: Object.fromEntries(modes.map(m => [m[0], curve(m[0])])),
      curveInterpolation: Object.fromEntries(modes.map(m => [m[0], m[0] === 'radiance' ? 'bezier' : 'smooth'])),
      rgbCurves: Object.fromEntries(['red', 'green', 'blue'].map(channel => [channel, [0, .25, .5, .75, 1].map(x => ({ x, y: x }))])),
      rgbCurveInterpolation: { red: 'bezier', green: 'bezier', blue: 'bezier' },
      effects: {
        grain: 0, vignette: 0, softness: 0, sharpen: 0,
        spotlight: 0, pop: 0, bias: 0, focus: 50, centerX: 50, centerY: 50,
        halation: 0, spill: 35, halationHue: 30, halationSaturation: 55,
        diffusion: 0, fog: 0, threshold: 65, protection: 0, protectionX: 50, protectionY: 50,
        grainChroma: 0, filmResolution: 0
      },
      color: {
        hue: 0, vibrance: 0, fade: 0,
        shadowR: 0, shadowG: 0, shadowB: 0, highlightR: 0, highlightG: 0, highlightB: 0,
        shadowLinked: false, highlightLinked: false,
        scatteringShadowHue: 210, scatteringShadow: 0, scatteringHighlightHue: 35,
        scatteringHighlight: 0, separation: 50,
        refractionHue: [0, 0, 0, 0, 0, 0], refractionSaturation: [0, 0, 0, 0, 0, 0],
        refractionDensity: [0, 0, 0, 0, 0, 0], refractionWheel: null,
        colorMatch: 0, colorMatchTone: 0, matchLinked: false, matchReference: null, matchStats: null
      }
    };
  }

  let host, api, state, tab = 'adjust', activeCurve = 'radiance', selectedPoint = 2, selectedHue = 0;
  let updates = [], gesture = null, referenceRead = 0, panelDisposers = [];
  const baseline = defaults();
  const pathOf = path => typeof path === 'function' ? path() : path;
  const read = path => pathOf(path).split('.').reduce((o, k) => o == null ? undefined : o[k], state);
  const initial = path => pathOf(path).split('.').reduce((o, k) => o == null ? undefined : o[k], baseline);
  function set(object, path, value) {
    const keys = pathOf(path).split('.');
    let next = object;
    keys.slice(0, -1).forEach((k, i) => {
      if (!next[k]) next[k] = /^\d+$/.test(keys[i + 1]) ? [] : {};
      next = next[k];
    });
    next[keys[keys.length - 1]] = value;
  }
  function update(path, value) {
    api.update(draft => set(draft, path, value));
    state = api.getState();
    sync(state);
  }
  function begin(label) {
    if (gesture) return;
    gesture = label;
    api.begin();
  }
  function finish(label) {
    if (!gesture) return;
    const message = label || gesture;
    gesture = null;
    api.commit(message);
    sync(api.getState());
  }
  function action(label, fn) {
    finish();
    api.action(label, fn);
    sync(api.getState());
  }
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function button(label, cls, fn, title) {
    const node = el('button', cls, label);
    node.type = 'button';
    if (title) { node.title = title; node.setAttribute('aria-label', title); }
    node.addEventListener('click', fn);
    return node;
  }
  function note(parent, text) { parent.append(el('p', 'sp-note', text)); }
  function titleIcon(title) {
    const icon = document.createElementNS(SVG, 'svg'); icon.setAttribute('viewBox', '0 0 24 24'); icon.setAttribute('aria-hidden', 'true'); icon.classList.add('sp-section-icon');
    const shapes = {
      '明暗与对比': ['M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z', 'M12 3v18M8 6v12'],
      '色温与色调': ['M12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10z', 'M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5L19 19M5 19l1.5-1.5M17.5 6.5L19 5'],
      '曲线': ['M3 4v16h18', 'M6 16c8 0 4-10 13-11'],
      '颜色细调': ['M12 3l8 5v8l-8 5-8-5V8z', 'M12 3v18M4 8l16 8M20 8L4 16'],
      '色彩管理': ['M4 4h16v16H4z', 'M7 16l4-8 6 8M9 13h6'],
      '参考色彩匹配': ['M3 5h13v11H3zM9 9h12v11H9', 'M6 13l3-3 4 4'],
      '阴影与高光': ['M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z', 'M12 3v18M7 8l-2 4 2 4'],
      '光色散射': ['M12 3v4M12 17v4M3 12h4M17 12h4', 'M8 8l8 8M16 8l-8 8'],
      '六色色彩塑形': ['M12 3l8 5v8l-8 5-8-5V8z', 'M4 8l8 4 8-4M12 12v9'],
      '聚光塑形': ['M12 3l8 17H4z', 'M8 17h8M10 12h4'],
      '高光辉光': ['M12 2v4M12 18v4M2 12h4M18 12h4', 'M5 5l3 3M16 16l3 3M19 5l-3 3M8 16l-3 3'],
      '柔光扩散': ['M5 6h14M3 12h18M5 18h14', 'M8 3v18M16 3v18'],
      '颗粒与细节': ['M5 5h1M12 5h1M19 5h1M8 12h1M16 12h1M5 19h1M12 19h1M19 19h1'],
      '画面修饰': ['M4 7h16M4 17h16', 'M9 4v6M15 14v6']
    };
    (shapes[title] || shapes['明暗与对比']).forEach(d => { const path = document.createElementNS(SVG, 'path'); path.setAttribute('d', d); icon.append(path); });
    return icon;
  }
  function resetIcon() {
    const icon = document.createElementNS(SVG, 'svg'); icon.setAttribute('viewBox', '0 0 24 24'); icon.setAttribute('aria-hidden', 'true'); icon.classList.add('sp-reset-svg');
    ['M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8', 'M3 3v5h5'].forEach(d => { const path = document.createElementNS(SVG, 'path'); path.setAttribute('d', d); icon.append(path); }); return icon;
  }
  function section(parent, id, title, paths, open) {
    const wrap = el('details', 'sp-section');
    wrap.dataset.toolCard = id;
    wrap.open = !!open;
    const heading = el('summary', 'sp-section-heading');
    const text = el('span', 'sp-section-name', title);
    heading.append(titleIcon(title), text);
    if (paths && paths.length) {
      const reset = button('', 'sp-reset', event => {
        event.preventDefault(); event.stopPropagation();
        if (paths.includes('color.matchReference')) referenceRead++;
        action('重置' + title, draft => paths.forEach(path => set(draft, path, clone(initial(path)))));
      }, '重置' + title);
      reset.append(resetIcon());
      heading.append(reset);
    }
    const chevron = document.createElementNS(SVG, 'svg'); chevron.classList.add('sp-chevron'); chevron.setAttribute('viewBox', '0 0 24 24'); chevron.setAttribute('aria-hidden', 'true');
    const chevronPath = document.createElementNS(SVG, 'path'); chevronPath.setAttribute('d', 'M9 5l7 7-7 7'); chevron.append(chevronPath); heading.append(chevron);
    wrap.append(heading);
    const body = el('div', 'sp-section-body');
    wrap.append(body); parent.append(wrap);
    return body;
  }
  function slider(parent, label, path, min = -100, max = 100, step = 1, unit = '', kind = '', options = {}) {
    const row = el('div', 'sp-control' + (kind ? ' sp-' + kind : ''));
    const head = el('div', 'sp-control-head');
    const caption = el('label', 'sp-label', label);
    const number = el('input', 'sp-number');
    number.type = 'number'; number.min = min; number.max = max; number.step = step;
    const accessibleName = options.ariaLabel || label;
    number.setAttribute('aria-label', accessibleName + '数值');
    const id = 'sp-' + Math.random().toString(36).slice(2, 9);
    const range = el('input', 'sp-range');
    range.id = id; caption.htmlFor = id;
    range.type = 'range'; range.min = min; range.max = max; range.step = step;
    range.setAttribute('aria-label', accessibleName);
    range.dataset.setting = pathOf(path);
    row.dataset.setting = pathOf(path);
    const value = el('span', 'sp-value'); value.append(number);
    if (unit) value.append(el('span', 'sp-unit', unit));
    head.append(caption, value);
    const rail = el('div', 'sp-rail');
    const detent = el('span', 'sp-detent'); detent.setAttribute('aria-hidden', 'true');
    const neutral = Number(initial(path) ?? 0);
    detent.style.left = ((neutral - min) / (max - min) * 100) + '%';
    rail.append(detent, range); row.append(head, rail); parent.append(row);
    let pointer = null;
    function release() { pointer = null; finish(); }
    function apply(v, useDetent = false) {
      const n = Number(v);
      if (!Number.isFinite(n)) return;
      let next = Math.round(clamp(n, min, max) / step) * step;
      if (useDetent && pointer && Number.isFinite(neutral)) {
        const distance = Math.abs(next - neutral) / (max - min) * pointer.width;
        pointer.latched = distance <= (pointer.latched ? 8 : 5);
        if (pointer.latched) next = neutral;
      }
      next = Number(next.toFixed(step < 1 ? 2 : 0));
      if (pathOf(path) === 'color.colorMatch' || pathOf(path) === 'color.colorMatchTone') {
        api.update(draft => {
          set(draft, path, next);
          if (draft.color.matchLinked) {
            draft.color.colorMatch = next; draft.color.colorMatchTone = next;
          }
        });
        sync(api.getState());
      } else if (options.linkedPath && read(options.linkedPath)) {
        const current = Number(read(path) || 0), paths = options.groupPaths;
        const lower = Math.max(...paths.map(p => min - Number(read(p) || 0)));
        const upper = Math.min(...paths.map(p => max - Number(read(p) || 0)));
        const delta = clamp(next - current, lower, upper);
        api.update(draft => paths.forEach(p => set(draft, p, Number((Number(read(p) || 0) + delta).toFixed(2)))));
        sync(api.getState());
      } else update(path, next);
    }
    range.addEventListener('pointerdown', event => {
      if (!event.isPrimary || event.button !== 0) return;
      pointer = { width: Math.max(1, range.clientWidth - 12), latched: Number(read(path) || 0) === neutral };
      begin('调整' + accessibleName);
    });
    range.addEventListener('keydown', () => { pointer = null; });
    range.addEventListener('input', () => { begin('调整' + accessibleName); apply(range.value, true); });
    range.addEventListener('change', release);
    range.addEventListener('pointerup', release);
    range.addEventListener('pointercancel', release);
    range.addEventListener('lostpointercapture', release);
    range.addEventListener('blur', release);
    range.addEventListener('dblclick', () => action('复位' + accessibleName, draft => set(draft, path, clone(initial(path)))));
    number.addEventListener('change', () => {
      const n = Number(number.value);
      if (!Number.isFinite(n) || number.value.trim() === '') { sync(api.getState()); return; }
      pointer = null; begin('输入' + accessibleName); apply(n); finish();
      const actual = Number(read(path) ?? initial(path) ?? 0);
      number.value = step < 1 ? actual.toFixed(1) : Math.round(actual);
      number.blur();
    });
    number.addEventListener('keydown', event => { if (event.key === 'Enter') number.blur(); });
    updates.push(() => {
      const v = Number(read(path) ?? initial(path) ?? 0);
      range.value = v;
      range.dataset.setting = pathOf(path); row.dataset.setting = pathOf(path);
      range.style.setProperty('--fill', ((v - min) / (max - min) * 100) + '%');
      if (document.activeElement !== number) number.value = step < 1 ? v.toFixed(1) : Math.round(v);
      row.classList.toggle('sp-edited', Math.abs(v - Number(initial(path) || 0)) > .0001);
      if (pathOf(path).startsWith('color.colorMatch')) {
        range.disabled = api.hasPhoto?.() !== false && !read('color.matchStats'); number.disabled = range.disabled;
      }
    });
    return row;
  }
  function toggle(parent, label, path) {
    const wrap = el('label', 'sp-switch-row');
    wrap.append(el('span', '', label));
    const input = el('input'); input.type = 'checkbox'; input.setAttribute('aria-label', label);
    wrap.append(input, el('span', 'sp-switch'));
    input.addEventListener('change', () => action(label, draft => set(draft, path, input.checked)));
    updates.push(() => { input.checked = !!read(path); });
    parent.append(wrap);
  }
  const planes = {
    basic: {
      id: 'exposure-contrast', title: '明暗与对比', labels: ['低对比', '高对比', '暗', '亮'],
      x: 'settings.contrast', y: 'settings.exposure', xName: '对比度', yName: '曝光',
      yMin: -3, yMax: 3, yStep: .1, unit: ' EV', more: ['settings.highlights', 'settings.shadows']
    },
    'white-balance': {
      id: 'temperature-tint', title: '色温与色调', labels: ['冷', '暖', '绿', '洋红'],
      x: 'settings.temperature', y: 'settings.tint', xName: '色温', yName: '色调',
      yMin: -100, yMax: 100, yStep: 1, more: ['settings.saturation']
    },
    texture: {
      id: 'grain-detail', title: '颗粒与细节', labels: ['柔', '硬', '无颗粒', '颗粒多'],
      x: 'effects.filmResolution', y: 'effects.grain', xName: '细节软硬', yName: '颗粒强度',
      yMin: 0, yMax: 100, yStep: 1, more: ['effects.sharpen', 'effects.grainChroma']
    }
  };

  function planeCard(parent, id) {
    const def = planes[id];
    const [group, xKey] = def.x.split('.');
    const yKey = def.y.split('.')[1];
    const body = section(parent, id, def.title, [def.x, def.y, ...def.more], true);
    body.parentElement.classList.add('sp-plane-card');
    const frame = el('div', 'sp-plane-frame');
    const pad = el('div', 'sp-balance-pad sp-balance-' + def.id);
    pad.dataset.balance = def.id; pad.tabIndex = 0; pad.setAttribute('role', 'group');
    pad.setAttribute('aria-label', def.title + '二维调节');
    pad.setAttribute('aria-keyshortcuts', 'ArrowUp ArrowDown ArrowLeft ArrowRight Home Escape');
    pad.title = '方向键微调，Home 复位，Esc 取消本次拖动';
    if (id === 'texture') pad.append(el('span', 'sp-material-grain'));
    const point = el('span', 'sp-balance-point'); point.setAttribute('aria-hidden', 'true'); pad.append(point);
    const [left, right, bottom, top] = def.labels;
    frame.append(el('span', 'sp-axis-top', top), el('span', 'sp-axis-left', left), pad,
      el('span', 'sp-axis-right', right), el('span', 'sp-axis-bottom', bottom));
    const readout = el('div', 'sp-balance-readout');
    function axisReadout(name) {
      const axis = el('span'), value = el('b');
      axis.append(el('span', '', name), value);
      readout.append(axis);
      return value;
    }
    const xValue = axisReadout(def.xName), yValue = axisReadout(def.yName);
    const details = el('details', 'sp-detail-controls');
    const summary = el('summary', 'sp-detail-heading', '详细参数');
    const sliders = el('div', 'sp-detail-sliders');
    details.append(summary, sliders);
    body.append(frame, readout, details);

    let drag = null, keysActive = false;
    function write(x, y) {
      const nextX = Math.round(clamp(x, -100, 100));
      const nextY = Number((Math.round(clamp(y, def.yMin, def.yMax) / def.yStep) * def.yStep).toFixed(1));
      if (nextX === read(def.x) && nextY === read(def.y)) return;
      api.update(draft => { set(draft, def.x, nextX); set(draft, def.y, nextY); });
      sync(api.getState());
    }
    function move(event) {
      if (api.getState() !== drag.projectState) { stopDrag(true); return; }
      const rect = pad.getBoundingClientRect();
      const fx = clamp((event.clientX - rect.left - 7) / Math.max(1, rect.width - 14), 0, 1);
      const fy = clamp((event.clientY - rect.top - 7) / Math.max(1, rect.height - 14), 0, 1);
      write(event.altKey ? drag.x : fx * 200 - 100,
        event.shiftKey ? drag.y : def.yMax - fy * (def.yMax - def.yMin));
    }
    function stopDrag(cancel) {
      if (!drag) return;
      const {pointerId, prior, hadGroup, projectState} = drag;
      drag = null;
      if (cancel && gesture && api.getState() === projectState) {
        // Old documents can lack these properties. Cancel must restore their exact shape.
        api.update(draft => {
          const values = draft[group];
          if (!values) return;
          for (const key of [xKey, yKey]) {
            if (Object.hasOwn(prior, key)) values[key] = prior[key];
            else delete values[key];
          }
          if (!hadGroup && !Object.keys(values).length) delete draft[group];
        });
        sync(api.getState());
      }
      if (pad.hasPointerCapture(pointerId)) pad.releasePointerCapture(pointerId);
      finish();
    }
    pad.addEventListener('pointerdown', event => {
      if (!event.isPrimary || event.button !== 0 || drag) return;
      event.preventDefault(); pad.focus({preventScroll:true});
      begin('调整' + def.title);
      const projectState = api.getState();
      drag = { pointerId: event.pointerId, x: Number(read(def.x) ?? 0), y: Number(read(def.y) ?? 0),
        projectState, prior: {...projectState[group]}, hadGroup: Object.hasOwn(projectState, group) };
      pad.setPointerCapture(event.pointerId); move(event);
    });
    pad.addEventListener('pointermove', event => {
      if (drag?.pointerId === event.pointerId) move(event);
    });
    for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
      pad.addEventListener(type, event => {
        if (drag?.pointerId === event.pointerId) stopDrag(type !== 'pointerup');
      });
    }
    pad.addEventListener('keydown', event => {
      if (drag) {
        if (event.key === 'Escape') { event.preventDefault(); stopDrag(true); }
        return;
      }
      if (event.key === 'Home') {
        event.preventDefault();
        action('复位' + def.title, draft => { set(draft, def.x, initial(def.x)); set(draft, def.y, initial(def.y)); });
        return;
      }
      if (!['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(event.key)) return;
      event.preventDefault(); keysActive = true; begin('微调' + def.title);
      const step = event.shiftKey ? 5 : 1;
      const dx = event.key === 'ArrowRight' ? step : event.key === 'ArrowLeft' ? -step : 0;
      const dy = event.key === 'ArrowUp' ? step : event.key === 'ArrowDown' ? -step : 0;
      write(Number(read(def.x) ?? 0) + dx, Number(read(def.y) ?? 0) + dy * def.yStep);
    });
    function stopKeys() { if (keysActive) { keysActive = false; finish(); } }
    pad.addEventListener('keyup', stopKeys);
    pad.addEventListener('blur', stopKeys);
    const blur = () => { stopDrag(true); stopKeys(); };
    window.addEventListener('blur', blur);
    panelDisposers.push(() => window.removeEventListener('blur', blur));
    updates.push(() => {
      const x = Number(read(def.x) ?? 0), y = Number(read(def.y) ?? 0);
      const nx = (x + 100) / 200, ny = (def.yMax - y) / (def.yMax - def.yMin);
      point.style.left = `calc(7px + ${nx * 100}% - ${nx * 14}px)`;
      point.style.top = `calc(7px + ${ny * 100}% - ${ny * 14}px)`;
      xValue.textContent = (x > 0 ? '+' : '') + x;
      yValue.textContent = (y > 0 && def.yMin < 0 ? '+' : '') + (def.yStep < 1 ? Number(y).toFixed(1) : y) + (def.unit || '');
      pad.setAttribute('aria-description', def.xName + xValue.textContent + '，' + def.yName + yValue.textContent
        + '。左右调整' + def.xName + '，上下调整' + def.yName + '。');
    });
    return sliders;
  }
  function curveEditor(parent) {
    const card = el('details', 'sp-curve-card'); card.setAttribute('aria-label', '节点曲线编辑器');
    card.dataset.toolCard = 'tone-curves';
    const header = el('summary', 'sp-curve-card-header');
    function svg(tag, attributes) { const node = document.createElementNS(SVG, tag); Object.entries(attributes || {}).forEach(([key, value]) => node.setAttribute(key, value)); return node; }
    function icon(kind) {
      const node = svg('svg', { viewBox: '0 0 24 24', 'aria-hidden': 'true' });
      const paths = {
        bezier: ['M2 16c4 0 4-8 8-8s4 8 8 8h4', 'M2 16h2m16 0h2'],
        smooth: ['M2 17c7 0 4-10 11-10s4 8 9 8'],
        linear: ['M2 17l7-8 6 6 7-8'],
        reset: ['M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8', 'M3 3v5h5'],
        info: ['M12 11v6', 'M12 7v.2']
      };
      if (kind === 'info') node.append(svg('circle', { cx: 12, cy: 12, r: 9 }));
      (paths[kind] || paths.bezier).forEach(d => node.append(svg('path', { d })));
      return node;
    }
    header.append(titleIcon('曲线'));
    const modeWrap = el('label', 'sp-curve-mode-wrap'); modeWrap.title = '切换六种曲线';
    const modeSelect = el('select', 'sp-curve-mode'); modeSelect.setAttribute('aria-label', '曲线类型');
    modes.forEach(mode => { const option = el('option', '', mode[1] + '曲线'); option.value = mode[0]; modeSelect.append(option); });
    modeSelect.addEventListener('change', () => { finish(); activeCurve = modeSelect.value; selectedPoint = 2; sync(api.getState()); });
    modeWrap.append(modeSelect); header.append(modeWrap);
    const help = el('div', 'sp-curve-help'); help.hidden = true; help.setAttribute('role', 'note');
    const info = button('', 'sp-curve-info', () => { help.hidden = !help.hidden; info.setAttribute('aria-expanded', !help.hidden); });
    info.append(icon('info')); info.setAttribute('aria-label', '曲线使用说明'); info.setAttribute('aria-expanded', 'false'); header.append(info);
    const workbench = el('div', 'sp-reference-curve-body');
    const plot = svg('svg', { viewBox: '0 0 671 378', class: 'sp-reference-curve-plot', role: 'group', 'aria-label': '曲线节点编辑区' });
    const X = 59.5, Y = 17.5, W = 549, H = 343;
    const definitions = svg('defs'), gradientId = 'sp-spectrum-' + Math.random().toString(36).slice(2);
    const gradient = svg('linearGradient', { id: gradientId, gradientUnits: 'userSpaceOnUse', x1: X, x2: X + W, y1: 0, y2: 0 });
    definitions.append(gradient); plot.append(definitions);
    plot.append(svg('rect', { x: X, y: Y, width: W, height: H, rx: 10, class: 'sp-reference-curve-frame' }));
    for (let i = 0; i <= 16; i++) plot.append(svg('line', { x1: 16, x2: 43, y1: Y + i / 16 * H, y2: Y + i / 16 * H, class: 'sp-reference-curve-tick' }));
    for (let row = 1; row <= 9; row++) for (let column = 1; column <= 15; column++) plot.append(svg('circle', { cx: X + column / 16 * W, cy: Y + row / 10 * H, r: .95, class: 'sp-reference-curve-dot' }));
    for (let i = 1; i < 39; i++) plot.append(svg('circle', { cx: X + i / 39 * W, cy: Y + H / 2, r: .85, class: 'sp-reference-curve-dot' }));
    const marker = svg('line', { x1: 17, x2: 42, class: 'sp-reference-curve-marker' }); plot.append(marker);
    const line = svg('path', { class: 'sp-reference-curve-line' }); line.style.stroke = 'url(#' + gradientId + ')'; plot.append(line);
    const hits = [], handles = []; let drag = null;
    const interpolationMode = () => {
      const value = read('curveInterpolation.' + activeCurve);
      if (!window.StudioCurves) return 'linear';
      if (value === 'bezier' && window.StudioCurves.bezierSegments) return 'bezier';
      return value === 'smooth' ? 'smooth' : 'linear';
    };
    function getPoints() {
      let points = read('curves.' + activeCurve) || curve(activeCurve);
      if (window.StudioCurves?.normalize) points = window.StudioCurves.normalize(points, activeCurve);
      return points.map(point => Array.isArray(point) ? { x: point[0], y: point[1] } : { x: point.x, y: point.y });
    }
    function sampler(points) {
      if (window.StudioCurves?.createSampler) return window.StudioCurves.createSampler(points, interpolationMode(), activeCurve);
      return x => {
        let index = points.findIndex((point, i) => i < points.length - 1 && x <= points[i + 1].x);
        if (index < 0) index = points.length - 2;
        const a = points[index], b = points[index + 1]; return a.y + (b.y - a.y) * clamp((x - a.x) / Math.max(1e-8, b.x - a.x), 0, 1);
      };
    }
    function writePoint(index, x, y) {
      const points = getPoints(); if (!points[index]) return;
      const before = points[index - 1], after = points[index + 1];
      const gap = before && after ? Math.min(1 / 65535, (after.x - before.x) / 4) : 0;
      points[index] = { x: index === 0 ? 0 : index === points.length - 1 ? 1 : clamp(x, before.x + gap, after.x - gap), y: clamp(y, 0, 1) };
      update('curves.' + activeCurve, points);
    }
    function removePoint(index) {
      const points = getPoints(); if (points.length <= 2 || index <= 0 || index >= points.length - 1) return;
      points.splice(index, 1); selectedPoint = Math.min(index, points.length - 1);
      action('移除曲线节点', draft => set(draft, 'curves.' + activeCurve, points));
    }
    const readout = el('output', 'sp-curve-node-readout'); readout.hidden = true;
    function createHandle(index) {
      const hit = svg('circle', { r: 20, class: 'sp-reference-node-hit', 'data-hit-point': index, 'aria-hidden': 'true' });
      const node = svg('circle', { r: 7.5, tabindex: 0, role: 'slider', 'data-point': index, class: 'sp-reference-node' });
      node.addEventListener('focus', () => { selectedPoint = index; readout.hidden = false; sync(api.getState()); });
      node.addEventListener('keydown', event => {
        if (event.key === 'Delete' || event.key === 'Backspace') { event.preventDefault(); removePoint(index); return; }
        if (!['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(event.key)) return;
        event.preventDefault(); const point = getPoints()[index]; if (!point) return;
        begin('微调' + modes.find(mode => mode[0] === activeCurve)[1] + '曲线'); const step = event.shiftKey ? .025 : .002;
        writePoint(index, point.x + (event.key === 'ArrowRight' ? step : event.key === 'ArrowLeft' ? -step : 0), point.y + (event.key === 'ArrowUp' ? step : event.key === 'ArrowDown' ? -step : 0));
      });
      node.addEventListener('keyup', () => finish()); node.addEventListener('blur', () => { finish(); if (!drag) readout.hidden = true; });
      hits.push(hit); handles.push(node); plot.append(hit, node);
    }
    function position(event) {
      const cursor = plot.createSVGPoint(); cursor.x = event.clientX; cursor.y = event.clientY;
      const matrix = plot.getScreenCTM(); if (!matrix) return { x: 0, y: 0 };
      const point = cursor.matrixTransform(matrix.inverse()); return { x: clamp((point.x - X) / W, 0, 1), y: clamp(1 - (point.y - Y) / H, 0, 1) };
    }
    plot.addEventListener('pointerdown', event => {
      if (!event.isPrimary || event.button !== 0) return;
      const points = getPoints(), matrix = plot.getScreenCTM(); if (!matrix) return;
      let nearest = -1, best = Infinity;
      points.forEach((point, i) => {
        const p = plot.createSVGPoint(); p.x = X + point.x * W; p.y = Y + (1 - point.y) * H;
        const screen = p.matrixTransform(matrix), distance = Math.hypot(screen.x - event.clientX, screen.y - event.clientY);
        if (distance < best) { best = distance; nearest = i; }
      });
      if (best > (event.pointerType === 'touch' ? 26 : 18)) return;
      event.preventDefault(); selectedPoint = nearest; handles[nearest].focus({ preventScroll: true }); drag = { index: nearest, id: event.pointerId };
      readout.hidden = false; begin('调整' + modes.find(mode => mode[0] === activeCurve)[1] + '曲线');
      plot.setPointerCapture(event.pointerId); sync(api.getState());
    });
    plot.addEventListener('pointermove', event => { if (drag && event.pointerId === drag.id) { const point = position(event); writePoint(drag.index, point.x, point.y); } });
    const endDrag = () => { if (drag) { drag = null; finish(); readout.hidden = !handles.includes(document.activeElement); } };
    plot.addEventListener('pointerup', endDrag); plot.addEventListener('pointercancel', endDrag); plot.addEventListener('lostpointercapture', endDrag);
    function addPoint(at) {
      const points = getPoints(); if (points.length >= 64) return;
      let index = 0;
      if (at) { index = points.findIndex(point => point.x > at.x) - 1; if (index < 0) index = points.length - 2; }
      else { let largest = 0; for (let i = 0; i < points.length - 1; i++) if (points[i + 1].x - points[i].x > largest) { largest = points[i + 1].x - points[i].x; index = i; } }
      const a = points[index], b = points[index + 1], gap = Math.min(1 / 65535, (b.x - a.x) / 4);
      const x = at ? clamp(at.x, a.x + gap, b.x - gap) : (a.x + b.x) / 2;
      const y = at ? at.y : sampler(points)(x); points.splice(index + 1, 0, { x, y }); selectedPoint = index + 1;
      action('添加曲线节点', draft => set(draft, 'curves.' + activeCurve, points));
    }
    plot.addEventListener('dblclick', event => {
      if (event.target.hasAttribute('data-point') || event.target.hasAttribute('data-hit-point')) return;
      const bounds = plot.querySelector('.sp-reference-curve-frame').getBoundingClientRect();
      if (event.clientX <= bounds.left || event.clientX >= bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) return;
      addPoint(position(event));
    });
    const rail = el('div', 'sp-reference-curve-rail');
    const nodes = el('div', 'sp-curve-node-popover'); nodes.hidden = true; nodes.setAttribute('role', 'group'); nodes.setAttribute('aria-label', '曲线节点数量');
    const countButton = button('', 'sp-curve-rail-item sp-curve-count', () => { nodes.hidden = !nodes.hidden; countButton.setAttribute('aria-expanded', !nodes.hidden); });
    const count = el('strong'); countButton.append(count, el('span', '', '节点'));
    countButton.setAttribute('aria-label', '增减曲线节点'); countButton.setAttribute('aria-expanded', 'false');
    const remove = button('−', 'sp-icon-button', () => removePoint(clamp(selectedPoint, 1, getPoints().length - 2)), '减少曲线控制点');
    const add = button('+', 'sp-icon-button', () => addPoint(), '增加曲线控制点');
    const countLabel = el('span', 'sp-curve-popup-count'); nodes.append(remove, countLabel, add);
    const method = el('label', 'sp-curve-rail-item sp-curve-method');
    const methodIcon = el('span', 'sp-curve-method-icon'); const methodLabel = el('span');
    const interpolation = el('select', 'sp-curve-interpolation'); interpolation.setAttribute('aria-label', '曲线插值');
    [['bezier', '贝塞尔'], ['smooth', '平滑'], ['linear', '线性']].forEach(([value, label]) => { const option = el('option', '', label); option.value = value; interpolation.append(option); });
    interpolation.addEventListener('change', () => action('切换曲线插值', draft => set(draft, 'curveInterpolation.' + activeCurve, interpolation.value)));
    method.append(methodIcon, methodLabel, interpolation);
    const reset = button('', 'sp-curve-rail-item sp-curve-reset', () => action('复位' + modes.find(mode => mode[0] === activeCurve)[1] + '曲线', draft => {
      set(draft, 'curves.' + activeCurve, curve(activeCurve)); set(draft, 'curveInterpolation.' + activeCurve, baseline.curveInterpolation[activeCurve]); selectedPoint = 2;
    }), '复位当前曲线');
    reset.append(icon('reset'), el('span', '', '复位')); rail.append(countButton, method, reset);
    StudioCurveCard.attach(card,header,'adjust',()=>api.previewWithoutCurve('curves',activeCurve),()=>reset.click());
    workbench.append(plot, rail, nodes, readout); card.append(header, help, workbench); parent.append(card);
    if (window.ResizeObserver) {
      let previousWidth = 0, alive = true;
      const observer = new ResizeObserver(() => {
        const width = plot.getBoundingClientRect().width;
        if (alive && width > 0 && Math.abs(width - previousWidth) > .5) { previousWidth = width; sync(api.getState()); }
      });
      observer.observe(plot); panelDisposers.push(() => { alive = false; observer.disconnect(); });
    }
    card.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || nodes.hidden && help.hidden) return;
      event.preventDefault(); event.stopPropagation(); const wasNodes = !nodes.hidden;
      nodes.hidden = true; help.hidden = true; countButton.setAttribute('aria-expanded', 'false'); info.setAttribute('aria-expanded', 'false');
      if (wasNodes) countButton.focus(); else info.focus();
    });
    const colors = {
      radiance: ['#fa392a', '#d98c01', '#78c212', '#00c691', '#00b8cc', '#0fa0fa', '#b45eda', '#f70070'],
      exposure: ['#66798d', '#7a96af', '#89a9c9', '#a2c1df', '#bbd1e5', '#d0dfed', '#e1eaf3', '#f0f5fa'],
      contrast: ['#7f8995', '#8d9caf', '#a0b0c3', '#b4c2d3', '#c6d2e0', '#d6e0ec', '#e4eaf3', '#f1f5fb'],
      density: ['#6a7b8e', '#78959f', '#8ba8ad', '#9ab8af', '#adbfac', '#c0ccaf', '#d3d7b7', '#e0dfc8'],
      chroma: ['#7f7f7f', '#81807a', '#798379', '#6b8785', '#58909a', '#339c92', '#34a86f', '#73ac41', '#b6a12a', '#e77332', '#e52f7b', '#9907cb'],
      saturation: ['#6d879b', '#7898b3', '#8aa8c7', '#9ab8d3', '#afbddb', '#c0bbdb', '#cab4d9', '#cfa8ca']
    };
    updates.push(() => {
      const mode = modes.find(item => item[0] === activeCurve), points = getPoints(), sample = sampler(points), interpolationValue = interpolationMode();
      card.dataset.activeCurve = activeCurve; modeSelect.value = activeCurve; modeSelect.style.width = 'calc(' + (mode[1].length + 2) + 'em + 18px)'; selectedPoint = Math.min(selectedPoint, points.length - 1);
      plot.setAttribute('aria-label', mode[1] + '曲线节点编辑区');
      help.textContent = mode[1] + '曲线：横轴为' + mode[2] + '，纵轴为' + mode[3] + '。拖动即时预览；方向键微调，Shift加大步长，Delete移除中间节点。双击空白处可加点。';
      info.title = help.textContent;
      if (gradient.dataset.mode !== activeCurve) {
        gradient.dataset.mode = activeCurve;
        const palette = colors[activeCurve];
        gradient.replaceChildren(...palette.map((color, i) => svg('stop', { offset: i / (palette.length - 1), 'stop-color': color })));
      }
      line.setAttribute('d', Array.from({ length: 257 }, (_, i) => { const x = i / 256; return (i ? 'L' : 'M') + (X + x * W).toFixed(3) + ' ' + (Y + (1 - sample(x)) * H).toFixed(3); }).join(''));
      while (handles.length < points.length) createHandle(handles.length);
      const scale = Math.max(.2, plot.getBoundingClientRect().width / 671);
      handles.forEach((node, i) => {
        const point = points[i], hit = hits[i]; node.style.display = hit.style.display = point ? '' : 'none'; node.tabIndex = point ? 0 : -1; if (!point) return;
        const x = X + point.x * W, y = Y + (1 - point.y) * H;
        [node, hit].forEach(n => { n.setAttribute('cx', x); n.setAttribute('cy', y); });
        node.setAttribute('r', Math.max(7.25, 4.5 / scale)); hit.setAttribute('r', Math.max(20, 17 / scale));
        node.classList.toggle('is-selected', i === selectedPoint);
        node.setAttribute('aria-label', mode[1] + '曲线控制点' + (i + 1)); node.setAttribute('aria-valuemin', 0); node.setAttribute('aria-valuemax', 100); node.setAttribute('aria-valuenow', (point.y * 100).toFixed(1));
        node.setAttribute('aria-valuetext', '输入' + (point.x * 100).toFixed(2) + '，输出' + (point.y * 100).toFixed(2));
      });
      const point = points[selectedPoint], y = Y + (1 - point.y) * H; marker.setAttribute('y1', y); marker.setAttribute('y2', y);
      readout.textContent = '输入 ' + (point.x * 100).toFixed(2) + '  /  输出 ' + (point.y * 100).toFixed(2);
      count.textContent = points.length; countLabel.textContent = points.length + ' 节点'; add.disabled = points.length >= 64; remove.disabled = points.length <= 2;
      interpolation.value = interpolationValue; interpolation.disabled = !window.StudioCurves;
      interpolation.querySelector('[value="bezier"]').disabled = !window.StudioCurves?.bezierSegments;
      const label = { bezier: '贝塞尔', smooth: '平滑', linear: '线性' }[interpolationValue];
      methodLabel.textContent = label; method.title = '插值方式：' + label; methodIcon.replaceChildren(icon(interpolationValue));
    });
  }
  function centerPad(parent, label, xPath, yPath) {
    parent.closest('.sp-section')?.classList.add('sp-position-section');
    const row = el('div', 'sp-position-row');
    const text = el('div', 'sp-position-label'); const value = el('span');
    text.append(el('span', '', label), value);
    if (typeof api.pickCenter === 'function') {
      const pick = button('在画面定位', 'sp-pick-center', () => {
        finish();
        const onEnd = () => { pick.classList.remove('is-picking'); pick.setAttribute('aria-pressed', 'false'); };
        pick.classList.add('is-picking'); pick.setAttribute('aria-pressed', 'true');
        try {
          api.pickCenter({
            xKey: pathOf(xPath).split('.').pop(),
            yKey: pathOf(yPath).split('.').pop(),
            label,
            onEnd
          });
        } catch (error) { onEnd(); throw error; }
      });
      pick.setAttribute('aria-label', '在画面定位' + label);
      pick.setAttribute('aria-pressed', 'false');
      pick.title = '点击画面设置' + label + '，按 Esc 退出';
      updates.push(() => { pick.disabled = api.hasPhoto?.() === false; });
      text.append(pick);
    }
    const pad = el('div', 'sp-position-pad'); pad.tabIndex = 0; pad.setAttribute('role', 'group');
    pad.setAttribute('aria-label', label + '，拖动位置或用方向键移动');
    const point = el('span', 'sp-position-point'); pad.append(point); row.append(text, pad); parent.append(row);
    let dragging = false;
    function move(event) {
      const rect = pad.getBoundingClientRect();
      api.update(draft => { set(draft, xPath, clamp((event.clientX - rect.left) / rect.width * 100, 0, 100)); set(draft, yPath, clamp((event.clientY - rect.top) / rect.height * 100, 0, 100)); });
      sync(api.getState());
    }
    pad.addEventListener('pointerdown', event => { event.preventDefault(); begin('移动' + label); dragging = true; pad.setPointerCapture(event.pointerId); move(event); });
    pad.addEventListener('pointermove', event => { if (dragging) move(event); });
    const stop = () => { if (dragging) { dragging = false; finish(); } };
    pad.addEventListener('pointerup', stop); pad.addEventListener('pointercancel', stop); pad.addEventListener('lostpointercapture', stop);
    pad.addEventListener('keydown', event => {
      if (!event.key.startsWith('Arrow')) return; event.preventDefault();
      const step = event.shiftKey ? 10 : 1;
      action('移动' + label, draft => {
        if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') set(draft, xPath, clamp(Number(read(xPath) ?? 50) + (event.key === 'ArrowRight' ? step : -step), 0, 100));
        else set(draft, yPath, clamp(Number(read(yPath) ?? 50) + (event.key === 'ArrowDown' ? step : -step), 0, 100));
      });
    });
    updates.push(() => { const x = read(xPath) ?? 50, y = read(yPath) ?? 50; point.style.left = x + '%'; point.style.top = y + '%'; value.textContent = Math.round(x) + ' / ' + Math.round(y); });
  }
  function colorWheel(parent, label, huePath, amountPath) {
    const wrap = el('div', 'sp-wheel-control');
    const wheel = el('div', 'sp-wheel'); wheel.tabIndex = 0; wheel.setAttribute('role', 'slider');
    wheel.setAttribute('aria-label', label + '光色'); wheel.setAttribute('aria-valuemin', '0'); wheel.setAttribute('aria-valuemax', '100');
    const marker = el('span', 'sp-wheel-point'); wheel.append(marker);
    const labelNode = el('span', 'sp-wheel-label', label); const readout = el('small');
    wrap.append(wheel, labelNode, readout); parent.append(wrap);
    let dragging = false;
    function move(event) {
      const box = wheel.getBoundingClientRect(); const x = (event.clientX - box.left - box.width / 2) / (box.width / 2 - 7), y = (event.clientY - box.top - box.height / 2) / (box.height / 2 - 7);
      const hue = (Math.atan2(y, x) / Math.PI * 180 + 360) % 360;
      api.update(draft => { set(draft, huePath, hue); set(draft, amountPath, clamp(Math.hypot(x, y) * 100, 0, 100)); }); sync(api.getState());
    }
    wheel.addEventListener('pointerdown', event => { event.preventDefault(); begin('调整' + label + '光色'); dragging = true; wheel.setPointerCapture(event.pointerId); move(event); });
    wheel.addEventListener('pointermove', event => { if (dragging) move(event); });
    const stop = () => { if (dragging) { dragging = false; finish(); } };
    wheel.addEventListener('pointerup', stop); wheel.addEventListener('pointercancel', stop); wheel.addEventListener('lostpointercapture', stop);
    wheel.addEventListener('keydown', event => {
      if (!event.key.startsWith('Arrow')) return; event.preventDefault();
      action('调整' + label + '光色', draft => {
        if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') set(draft, huePath, ((read(huePath) || 0) + (event.key === 'ArrowRight' ? 5 : -5) + 360) % 360);
        else set(draft, amountPath, clamp((read(amountPath) || 0) + (event.key === 'ArrowUp' ? 5 : -5), 0, 100));
      });
    });
    updates.push(() => { const h = Number(read(huePath) || 0), a = Number(read(amountPath) || 0); const rad = h / 180 * Math.PI;
      const nx = Math.cos(rad) * a / 100, ny = Math.sin(rad) * a / 100;
      marker.style.left = `calc(${50 + nx * 50}% - ${nx * 3}px)`; marker.style.top = `calc(${50 + ny * 50}% - ${ny * 3}px)`;
      readout.textContent = Math.round(h) + '° · ' + Math.round(a) + '%'; wheel.setAttribute('aria-valuenow', Math.round(a));
    });
  }
  function referencePanel(parent) {
    const paths = ['color.colorMatch', 'color.colorMatchTone', 'color.matchLinked', 'color.matchReference', 'color.matchStats'];
    const body = section(parent, 'reference', '参考色彩匹配', paths, false);
    const box = el('div', 'sp-reference'); const image = el('img'); image.alt = '本地参考图';
    const empty = el('span', 'sp-reference-empty', '+');
    const text = el('div', 'sp-reference-copy'); text.append(el('strong', '', '参考照片'));
    const choose = button('选择参考图', 'sp-text-button', () => input.click()); text.append(choose);
    const clear = button('×', 'sp-reference-clear', () => {
      referenceRead++;
      action('清除参考照片', draft => { draft.color.matchReference = null; draft.color.matchStats = null; draft.color.colorMatch = 0; draft.color.colorMatchTone = 0; });
      status.textContent = '';
    }, '清除参考照片');
    const input = el('input'); input.type = 'file'; input.accept = 'image/*'; input.hidden = true;
    const status = el('p', 'sp-note sp-reference-status'); status.setAttribute('aria-live', 'polite');
    input.addEventListener('change', async () => {
      const file = input.files && input.files[0]; if (!file) return;
      const revision = ++referenceRead; const photoId = api.getState().photoId ?? api.getState().photo_id;
      status.textContent = '正在读取本地参考图…';
      let url;
      try {
        url = URL.createObjectURL(file);
        const picture = new Image(); picture.src = url; await picture.decode();
        if (revision !== referenceRead || photoId !== (api.getState().photoId ?? api.getState().photo_id)) return;
        const canvas = document.createElement('canvas');
        const scale = Math.min(1, 160 / Math.max(picture.naturalWidth, picture.naturalHeight));
        canvas.width = Math.max(1, Math.round(picture.naturalWidth * scale)); canvas.height = Math.max(1, Math.round(picture.naturalHeight * scale));
        const ctx = canvas.getContext('2d', { willReadFrequently: true }); ctx.drawImage(picture, 0, 0, canvas.width, canvas.height);
        const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
        let count = 0, luma = 0, lumaSquare = 0; const sum = [0, 0, 0], square = [0, 0, 0];
        for (let i = 0; i < data.length; i += 4) {
          if (data[i + 3] < 128) continue; count++;
          for (let c = 0; c < 3; c++) { sum[c] += data[i + c]; square[c] += data[i + c] * data[i + c]; }
          const y = .2126 * data[i] + .7152 * data[i + 1] + .0722 * data[i + 2]; luma += y; lumaSquare += y * y;
        }
        if (!count) throw new Error('参考图没有可用像素');
        const mean = sum.map(v => v / count), std = square.map((v, c) => Math.sqrt(Math.max(0, v / count - mean[c] * mean[c])));
        const stats = { mean, std, lumaMean: luma / count, lumaStd: Math.sqrt(Math.max(0, lumaSquare / count - (luma / count) ** 2)) };
        const thumbnail = canvas.toDataURL('image/jpeg', .75);
        action('选择参考照片', draft => { draft.color.matchReference = thumbnail; draft.color.matchStats = stats; draft.color.colorMatch = 55; draft.color.colorMatchTone = 40; });
        status.textContent = '本地颜色统计已就绪';
      } catch (_) { if (revision === referenceRead) status.textContent = '无法读取这张照片，请选择其他图片。'; }
      finally { if (url) URL.revokeObjectURL(url); input.value = ''; }
    });
    box.append(image, empty, text, clear, input); body.append(box);
    slider(body, '颜色匹配', 'color.colorMatch', 0, 100, 1, '%');
    slider(body, '明暗匹配', 'color.colorMatchTone', 0, 100, 1, '%');
    toggle(body, '联动颜色与明暗', 'color.matchLinked'); body.append(status);
    updates.push(() => { const value = read('color.matchReference'); image.hidden = !value; empty.hidden = !!value; clear.hidden = !value;
      if (value && image.getAttribute('src') !== value) image.src = value;
      choose.disabled = api.hasPhoto?.() === false;
      choose.textContent = value ? '更换参考图' : '选择参考图';
    });
  }
  function buildAdjust(parent) {
    const basic = planeCard(parent, 'basic');
    slider(basic, '曝光', 'settings.exposure', -3, 3, .1, 'EV');
    slider(basic, '对比度', 'settings.contrast'); slider(basic, '高光', 'settings.highlights'); slider(basic, '阴影', 'settings.shadows');
    curveEditor(parent);
    const color = section(parent, 'color-finish', '颜色细调', ['color.vibrance', 'color.hue', 'color.fade'], false);
    slider(color, '自然饱和度', 'color.vibrance'); slider(color, '整体色相', 'color.hue', -180, 180, 1, '°'); slider(color, '褪色', 'color.fade', 0, 100);
    const output = section(parent, 'color-info', '色彩管理', null, false);
    const facts = el('div', 'sp-color-facts');
    const input = el('strong');
    const inputRow = el('div'); inputRow.append(el('span', '', '输入编码'), input); facts.append(inputRow);
    updates.push(() => { input.textContent = api.getImageInfo?.()?.sourceEncoding || '—'; });
    [['工作空间', '线性 sRGB · Float32'], ['屏幕预览', 'sRGB · SDR']].forEach(([a, b]) => { const row = el('div'); row.append(el('span', '', a), el('strong', '', b)); facts.append(row); });
    output.append(facts);
  }
  function buildColor(parent) {
    const balance = planeCard(parent, 'white-balance');
    slider(balance, '色温', 'settings.temperature');
    slider(balance, '色调', 'settings.tint');
    slider(balance, '饱和度', 'settings.saturation');
    const rgbHost = el('div', 'sp-rgb-module'); rgbHost.dataset.toolCard = 'rgb-curves'; parent.append(rgbHost);
    if (window.StudioRGBPanel) {
      const instance = window.StudioRGBPanel.mount(rgbHost, api);
      updates.push(() => instance.sync(api.getState()));
      panelDisposers.push(() => instance.destroy());
    } else note(rgbHost, 'RGB 曲线组件未加载。');
    referencePanel(parent);
    const rgbPaths = ['shadowR', 'shadowG', 'shadowB', 'highlightR', 'highlightG', 'highlightB'].map(k => 'color.' + k);
    const rgb = section(parent, 'split-rgb', '阴影与高光', [...rgbPaths, 'color.shadowLinked', 'color.highlightLinked'], false);
    const columns = el('div', 'sp-rgb-columns');
    [['shadow', '阴影'], ['highlight', '高光']].forEach(([key, name]) => {
      const group = el('div', 'sp-rgb-group'); group.dataset.rgbGroup = key;
      const header = el('div', 'sp-rgb-header'); header.append(el('span', '', name));
      const linkedPath = 'color.' + key + 'Linked';
      const linked = button('独立', 'sp-rgb-link', () => action(name + '通道联动', draft => set(draft, linkedPath, !read(linkedPath))));
      linked.setAttribute('aria-label', '联动' + name + 'RGB');
      header.append(linked); group.append(header);
      const groupPaths = ['R', 'G', 'B'].map(channel => 'color.' + key + channel);
      ['R', 'G', 'B'].forEach((channel, i) => slider(group, channel, groupPaths[i], -100, 100, 1, '', 'rgb-' + channel.toLowerCase(), { ariaLabel: name + ['红色', '绿色', '蓝色'][i], linkedPath, groupPaths }));
      updates.push(() => { const active = !!read(linkedPath); linked.textContent = active ? '联动' : '独立'; linked.setAttribute('aria-pressed', active); linked.classList.toggle('is-linked', active); });
      columns.append(group);
    });
    rgb.append(columns);
    const scatter = section(parent, 'scatter', '光色散射', ['color.scatteringShadowHue', 'color.scatteringShadow', 'color.scatteringHighlightHue', 'color.scatteringHighlight', 'color.separation'], false);
    const wheels = el('div', 'sp-wheels'); colorWheel(wheels, '阴影', 'color.scatteringShadowHue', 'color.scatteringShadow'); colorWheel(wheels, '高光', 'color.scatteringHighlightHue', 'color.scatteringHighlight'); scatter.append(wheels);
    slider(scatter, '明暗分界', 'color.separation', 0, 100);
    const refract = section(parent, 'refraction', '六色色彩塑形', ['color.refractionHue', 'color.refractionSaturation', 'color.refractionDensity', 'color.refractionWheel'], false);
    if (window.StudioRefraction) {
      const instance = window.StudioRefraction.mount(refract, api);
      updates.push(() => instance?.sync ? instance.sync(api.getState()) : window.StudioRefraction.sync?.(api.getState()));
      if (instance?.destroy) panelDisposers.push(() => instance.destroy());
    } else note(refract, '六色色彩塑形组件未加载。');
  }
  function buildEffects(parent) {
    const texture = planeCard(parent, 'texture');
    slider(texture, '细节软硬', 'effects.filmResolution');
    slider(texture, '颗粒强度', 'effects.grain', 0, 100);
    slider(texture, '边缘对比', 'effects.sharpen', 0, 100);
    slider(texture, '颗粒彩色度', 'effects.grainChroma', 0, 100);
    const spot = section(parent, 'spotlight', '聚光塑形', ['effects.spotlight', 'effects.pop', 'effects.bias', 'effects.focus', 'effects.centerX', 'effects.centerY'], false);
    slider(spot, '聚光强度', 'effects.spotlight', 0, 100); slider(spot, '立体感', 'effects.pop', 0, 100); slider(spot, '内外偏置', 'effects.bias'); slider(spot, '聚光范围', 'effects.focus', 0, 100);
    centerPad(spot, '聚光中心', 'effects.centerX', 'effects.centerY');
    const halo = section(parent, 'halation', '高光辉光', ['effects.halation', 'effects.spill', 'effects.halationHue', 'effects.halationSaturation'], false);
    slider(halo, '辉光强度', 'effects.halation', 0, 100); slider(halo, '光线溢出', 'effects.spill', 0, 100); slider(halo, '辉光色相', 'effects.halationHue', 0, 360, 1, '°', 'hue'); slider(halo, '辉光饱和度', 'effects.halationSaturation', 0, 100);
    const diffusion = section(parent, 'diffusion', '柔光扩散', ['effects.diffusion', 'effects.fog', 'effects.threshold', 'effects.protection', 'effects.protectionX', 'effects.protectionY'], false);
    slider(diffusion, '柔光强度', 'effects.diffusion', 0, 100); slider(diffusion, '雾感', 'effects.fog', 0, 100); slider(diffusion, '高光阈值', 'effects.threshold', 0, 100); slider(diffusion, '中心保护', 'effects.protection', 0, 100);
    centerPad(diffusion, '保护中心', 'effects.protectionX', 'effects.protectionY');
    const extra = section(parent, 'finish', '画面修饰', ['effects.vignette', 'effects.softness'], false);
    slider(extra, '暗角', 'effects.vignette', 0, 100); slider(extra, '柔化', 'effects.softness', 0, 100);
  }
  const disclosureState = new Map();
  function visitDisclosures(root, visit) {
    for (const card of root.querySelectorAll('[data-tool-card]')) {
      const outer = card.matches('details') ? card : card.querySelector('details');
      if (outer) visit(card.dataset.toolCard, outer);
      const inner = card.querySelector('.sp-detail-controls');
      if (inner) visit(card.dataset.toolCard + '.details', inner);
    }
  }
  function build() {
    if (!host) return;
    visitDisclosures(host, (key, node) => disclosureState.set(key, node.open));
    panelDisposers.forEach(dispose => dispose()); panelDisposers = [];
    updates = []; host.replaceChildren(); host.classList.add('sp-editor');
    host.dataset.panelTab = tab;
    const contents = el('div', 'sp-panel-content');
    if (tab === 'color') buildColor(contents); else if (tab === 'effects') buildEffects(contents); else buildAdjust(contents);
    visitDisclosures(contents, (key, node) => { if (disclosureState.has(key)) node.open = disclosureState.get(key); });
    host.append(contents); window.StudioCards?.attach(contents, tab); sync(api.getState());
  }
  function sync(next) { state = next || (api && api.getState()) || baseline; updates.forEach(fn => fn()); window.StudioCards?.sync(state); }
  function mount(element, adapter) {
    if (!element || !adapter || !['getState', 'update', 'begin', 'commit', 'action'].every(k => typeof adapter[k] === 'function')) throw new Error('StudioPanel requires a container and transaction API');
    finish(); referenceRead++; host = element; api = adapter; state = api.getState(); tab = 'adjust'; build();
    return window.StudioPanel;
  }
  function setTab(next) {
    if (!['adjust', 'color', 'effects'].includes(next)) return;
    finish(); referenceRead++; tab = next; build();
  }
  function cancelReferenceLoad(){
    referenceRead++;
    const status=host?.querySelector('.sp-reference-status');
    if(status)status.textContent='';
  }
  window.StudioPanel = { mount, sync, setTab, defaults, cancelReferenceLoad };
})();
