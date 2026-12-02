(function () {
  'use strict';
  const NS = 'http://www.w3.org/2000/svg';
  const channels = ['red', 'green', 'blue'];
  const names = { red: '红色', green: '绿色', blue: '蓝色' };
  const colors = { red: '#ee8b91', green: '#89d4ab', blue: '#8bb9f2' };
  let lastChannel = 'red';
  const clamp = (v, a = 0, b = 1) => Math.max(a, Math.min(b, v));
  const identity = () => [0, .25, .5, .75, 1].map(x => ({ x, y: x }));
  const clone = value => JSON.parse(JSON.stringify(value));
  function defaults() { return { rgbCurves: Object.fromEntries(channels.map(c => [c, identity()])), rgbCurveInterpolation: Object.fromEntries(channels.map(c => [c, 'bezier'])) }; }
  function el(tag, cls, text) { const node = document.createElement(tag); if (cls) node.className = cls; if (text != null) node.textContent = text; return node; }
  function svg(tag, attrs) { const node = document.createElementNS(NS, tag); Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, v)); return node; }
  function icon(kind) {
    const node = svg('svg', { viewBox: '0 0 24 24', 'aria-hidden': 'true' });
    const paths = { curve: ['M3 4v16h18', 'M6 14c5 0 5-9 13-10M6 17c8 0 7-6 13-7'], reset: ['M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8', 'M3 3v5h5'], bezier: ['M2 16c4 0 4-8 8-8s4 8 8 8h4'], smooth: ['M2 17c7 0 4-10 11-10s4 8 9 8'], linear: ['M2 17l7-8 6 6 7-8'] };
    (paths[kind] || paths.curve).forEach(d => node.append(svg('path', { d }))); return node;
  }
  function button(label, cls, fn, title) { const node = el('button', cls, label); node.type = 'button'; node.addEventListener('click', fn); if (title) { node.title = title; node.setAttribute('aria-label', title); } return node; }
  function mount(element, api) {
    if (!element || !api || !['getState', 'begin', 'update', 'commit', 'action'].every(k => typeof api[k] === 'function')) throw new TypeError('StudioRGBPanel requires a container and transaction API');
    let state = api.getState(), channel = lastChannel, selected = 2, gesture = null, drag = null, destroyed = false, distributionKey = '', distribution = null;
    const X = 59.5, Y = 17.5, W = 549, H = 343;
    const card = el('details', 'srgb-card'); card.setAttribute('aria-label', 'RGB三通道曲线');
    const header = el('summary', 'srgb-header');
    const curveIcon = icon('curve');
    curveIcon.classList.add('sp-section-icon');
    header.append(curveIcon, el('h3', '', 'RGB 曲线'));
    const channelBar = el('div', 'srgb-channel-bar'); channelBar.setAttribute('role', 'tablist'); channelBar.setAttribute('aria-label', 'RGB曲线通道');
    const tabs = channels.map((name, i) => {
      const b = button(name[0].toUpperCase(), 'srgb-channel', () => choose(name)); b.dataset.rgbChannel = name; b.setAttribute('role', 'tab'); b.setAttribute('aria-label', names[name] + '通道'); b.style.setProperty('--channel', colors[name]);
      b.addEventListener('keydown', event => { const next = { ArrowRight: (i + 1) % 3, ArrowLeft: (i + 2) % 3, Home: 0, End: 2 }[event.key]; if (next === undefined) return; event.preventDefault(); choose(channels[next]); tabs[next].focus(); });
      channelBar.append(b); return b;
    });
    header.append(channelBar);
    const body = el('div', 'srgb-body');
    const plot = svg('svg', { viewBox: '0 0 671 378', class: 'srgb-plot', role: 'group', 'aria-label': 'RGB曲线节点编辑区' });
    plot.append(svg('rect', { x: X, y: Y, width: W, height: H, rx: 10, class: 'srgb-frame' }));
    for (let i = 0; i <= 16; i++) plot.append(svg('line', { x1: 16, x2: 43, y1: Y + i / 16 * H, y2: Y + i / 16 * H, class: 'srgb-tick' }));
    for (let r = 1; r <= 9; r++) for (let c = 1; c <= 15; c++) plot.append(svg('circle', { cx: X + c / 16 * W, cy: Y + r / 10 * H, r: .95, class: 'srgb-dot' }));
    const neutral = svg('path', { d: `M${X} ${Y + H}L${X + W} ${Y}`, class: 'srgb-neutral' }); plot.append(neutral);
    const marker = svg('line', { x1: 17, x2: 42, class: 'srgb-marker' }); plot.append(marker);
    const lines = Object.fromEntries(channels.map(c => { const line = svg('path', { class: 'srgb-line', 'data-rgb-curve': c, stroke: colors[c] }); plot.append(line); return [c, line]; }));
    const nodes = [], hits = [];
    const rail = el('div', 'srgb-rail');
    const popup = el('div', 'srgb-node-popup'); popup.hidden = true; popup.setAttribute('role', 'group'); popup.setAttribute('aria-label', 'RGB曲线节点数量');
    const count = button('', 'srgb-tool srgb-count', () => { popup.hidden = !popup.hidden; count.setAttribute('aria-expanded', !popup.hidden); }, '增减RGB曲线节点'); const countValue = el('strong'); count.append(countValue, el('span', '', '节点')); count.setAttribute('aria-expanded', 'false');
    const remove = button('−', 'srgb-small-button', () => removePoint(clamp(selected, 1, points().length - 2)), '减少RGB曲线节点');
    const add = button('+', 'srgb-small-button', () => addPoint(), '增加RGB曲线节点'); const popupCount = el('span'); popup.append(remove, popupCount, add);
    const method = el('label', 'srgb-tool srgb-method'), methodIcon = el('span'), methodName = el('span');
    const interpolation = el('select', 'srgb-interpolation'); interpolation.setAttribute('aria-label', 'RGB曲线插值');
    [['bezier', '贝塞尔'], ['smooth', '平滑'], ['linear', '线性']].forEach(([value, label]) => { const option = el('option', '', label); option.value = value; interpolation.append(option); });
    interpolation.addEventListener('change', () => action('切换' + names[channel] + '通道插值', draft => { draft.rgbCurveInterpolation ||= {}; draft.rgbCurveInterpolation[channel] = interpolation.value; }));
    method.append(methodIcon, methodName, interpolation);
    const reset = button('', 'srgb-tool srgb-reset', () => action('复位' + names[channel] + '通道曲线', draft => { draft.rgbCurves ||= {}; draft.rgbCurves[channel] = identity(); draft.rgbCurveInterpolation ||= {}; draft.rgbCurveInterpolation[channel] = 'bezier'; selected = 2; }));
    reset.append(icon('reset'), el('span', '', '复位')); rail.append(count, method, reset);
    const readout = el('output', 'srgb-readout'); readout.hidden = true;
    body.append(plot, rail, popup, readout);
    const definitions = svg('defs'), clipId = 'srgb-input-clip-' + Math.random().toString(36).slice(2);
    const clip = svg('clipPath', { id: clipId }); clip.append(svg('rect', { x: X, y: Y, width: W, height: H, rx: 10 })); definitions.append(clip); plot.prepend(definitions);
    const analysis = svg('g', { class: 'srgb-distribution', role: 'img', 'aria-label': '输入RGB分布，三色共用峰值与0到255横轴', 'clip-path': 'url(#' + clipId + ')' });
    const distributionTitle = svg('title'); analysis.append(distributionTitle);
    const histPaths = Object.fromEntries(channels.map(c => { const p = svg('path', { 'data-rgb-distribution': c, fill: colors[c], stroke: colors[c] }); analysis.append(p); return [c, p]; }));
    const distributionLabel = svg('text', { x: X + 13, y: Y + 23, class: 'srgb-distribution-label' }); distributionLabel.textContent = '输入 RGB 分布'; analysis.append(distributionLabel);
    plot.insertBefore(analysis, plot.querySelector('.srgb-tick'));
    StudioCurveCard.attach(card,header,'rgb',()=>api.previewWithoutCurve('rgbCurves',channel),()=>reset.click());
    card.append(header, body); element.replaceChildren(card);
    function points(c = channel) { const value = state?.rgbCurves?.[c] || [{ x: 0, y: 0 }, { x: 1, y: 1 }]; const normalized = window.StudioCurves?.normalize ? window.StudioCurves.normalize(value, c) : value; return normalized.map(p => Array.isArray(p) ? { x: p[0], y: p[1] } : { x: p.x, y: p.y }); }
    function mode(c = channel) { const m = state?.rgbCurveInterpolation?.[c]; if (m === 'bezier' && window.StudioCurves?.bezierSegments) return 'bezier'; return m === 'smooth' && window.StudioCurves ? 'smooth' : 'linear'; }
    function sampler(p, c = channel) { if (window.StudioCurves?.createSampler) return window.StudioCurves.createSampler(p, mode(c), c); return x => { let i = p.findIndex((a, j) => j < p.length - 1 && x <= p[j + 1].x); if (i < 0) i = p.length - 2; const a = p[i], b = p[i + 1]; return a.y + (b.y - a.y) * clamp((x - a.x) / Math.max(1e-8, b.x - a.x)); }; }
    function begin(label) { if (gesture) return; gesture = label; api.begin(); }
    function finish() { if (!gesture) return; const label = gesture; gesture = null; api.commit(label); sync(api.getState()); }
    function update(fn) { if (destroyed) return; api.update(fn); sync(api.getState()); }
    function action(label, fn) { if (destroyed) return; finish(); api.action(label, fn); sync(api.getState()); }
    function write(p) { update(draft => { draft.rgbCurves ||= {}; draft.rgbCurves[channel] = p; }); }
    function choose(c) { finish(); channel = lastChannel = c; selected = Math.min(2, points(c).length - 1); sync(api.getState()); }
    function writePoint(i, x, y) { const p = points(); if (!p[i]) return; const before = p[i - 1], after = p[i + 1], gap = before && after ? Math.min(1 / 65535, (after.x - before.x) / 4) : 0; p[i] = { x: i === 0 ? 0 : i === p.length - 1 ? 1 : clamp(x, before.x + gap, after.x - gap), y: clamp(y) }; write(p); }
    function removePoint(i) { const p = points(); if (p.length <= 2 || i <= 0 || i >= p.length - 1) return; p.splice(i, 1); selected = Math.min(i, p.length - 1); action('移除' + names[channel] + '通道节点', draft => { draft.rgbCurves ||= {}; draft.rgbCurves[channel] = p; }); }
    function addPoint(at) { const p = points(); if (p.length >= 64) return; let i = 0; if (at) { i = p.findIndex(a => a.x > at.x) - 1; if (i < 0) i = p.length - 2; } else { let widest = 0; for (let j = 0; j < p.length - 1; j++) if (p[j + 1].x - p[j].x > widest) { widest = p[j + 1].x - p[j].x; i = j; } } const a = p[i], b = p[i + 1], gap = Math.min(1 / 65535, (b.x - a.x) / 4), x = at ? clamp(at.x, a.x + gap, b.x - gap) : (a.x + b.x) / 2, y = at ? at.y : sampler(p)(x); p.splice(i + 1, 0, { x, y }); selected = i + 1; action('添加' + names[channel] + '通道节点', draft => { draft.rgbCurves ||= {}; draft.rgbCurves[channel] = p; }); }
    function position(event) { const p = plot.createSVGPoint(); p.x = event.clientX; p.y = event.clientY; const m = plot.getScreenCTM(); if (!m) return { x: 0, y: 0 }; const q = p.matrixTransform(m.inverse()); return { x: clamp((q.x - X) / W), y: clamp(1 - (q.y - Y) / H) }; }
    function createNode(i) {
      const hit = svg('circle', { class: 'srgb-node-hit', 'data-rgb-hit': i, 'aria-hidden': 'true' });
      const node = svg('circle', { class: 'srgb-node', 'data-rgb-point': i, tabindex: 0, role: 'slider' });
      node.addEventListener('focus', () => { selected = i; readout.hidden = false; sync(api.getState()); });
      node.addEventListener('keydown', event => { if (['Delete', 'Backspace'].includes(event.key)) { event.preventDefault(); removePoint(i); return; } if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) return; event.preventDefault(); const p = points()[i]; if (!p) return; begin('微调' + names[channel] + '通道曲线'); const d = event.shiftKey ? .025 : .002; writePoint(i, p.x + (event.key === 'ArrowRight' ? d : event.key === 'ArrowLeft' ? -d : 0), p.y + (event.key === 'ArrowUp' ? d : event.key === 'ArrowDown' ? -d : 0)); });
      node.addEventListener('keyup', finish); node.addEventListener('blur', () => { finish(); if (!drag) readout.hidden = true; }); hits.push(hit); nodes.push(node); plot.append(hit, node);
    }
    plot.addEventListener('pointerdown', event => { if (!event.isPrimary || event.button !== 0) return; const p = points(), m = plot.getScreenCTM(); if (!m) return; let nearest = -1, best = Infinity; p.forEach((v, i) => { const q = plot.createSVGPoint(); q.x = X + v.x * W; q.y = Y + (1 - v.y) * H; const s = q.matrixTransform(m), d = Math.hypot(s.x - event.clientX, s.y - event.clientY); if (d < best) { best = d; nearest = i; } }); if (best > (event.pointerType === 'touch' ? 26 : 18)) return; event.preventDefault(); selected = nearest; drag = { i: nearest, id: event.pointerId }; begin('调整' + names[channel] + '通道曲线'); readout.hidden = false; plot.setPointerCapture(event.pointerId); sync(api.getState()); });
    plot.addEventListener('pointermove', event => { if (drag && drag.id === event.pointerId) { const p = position(event); writePoint(drag.i, p.x, p.y); } });
    const stop = () => { if (!drag) return; drag = null; finish(); readout.hidden = !nodes.includes(document.activeElement); }; plot.addEventListener('pointerup', stop); plot.addEventListener('pointercancel', stop); plot.addEventListener('lostpointercapture', stop);
    plot.addEventListener('dblclick', event => {
      if (event.target.hasAttribute('data-rgb-point') || event.target.hasAttribute('data-rgb-hit')) return;
      const bounds = plot.querySelector('.srgb-frame').getBoundingClientRect();
      if (event.clientX > bounds.left && event.clientX < bounds.right && event.clientY >= bounds.top && event.clientY <= bounds.bottom) addPoint(position(event));
    });
    card.addEventListener('keydown', event => { if (event.key === 'Escape' && !popup.hidden) { event.preventDefault(); event.stopPropagation(); popup.hidden = true; count.setAttribute('aria-expanded', 'false'); count.focus(); } });
    let previousWidth = 0; const observer = window.ResizeObserver ? new ResizeObserver(() => { const width = plot.getBoundingClientRect().width; if (!destroyed && width > 0 && Math.abs(width - previousWidth) > .5) { previousWidth = width; sync(api.getState()); } }) : null; observer?.observe(plot);
    function sync(next) {
      if (destroyed) return; state = next || api.getState(); card.dataset.activeChannel = channel;
      const p = points(), samplePaths = Object.fromEntries(channels.map(c => { const sample = sampler(points(c), c); return [c, Array.from({ length: 257 }, (_, i) => { const x = i / 256; return (i ? 'L' : 'M') + (X + x * W).toFixed(3) + ' ' + (Y + (1 - sample(x)) * H).toFixed(3); }).join('')]; }));
      channels.forEach((c, i) => { const peers = channels.filter(n => samplePaths[n] === samplePaths[c]), dash = peers.length > 1; lines[c].setAttribute('d', samplePaths[c]); lines[c].setAttribute('stroke-dasharray', dash ? `5 ${6 * peers.length - 5}` : 'none'); lines[c].setAttribute('stroke-dashoffset', dash ? -6 * peers.indexOf(c) : 0); lines[c].classList.toggle('is-active', c === channel); lines[c].classList.toggle('is-coincident', dash); tabs[i].setAttribute('aria-selected', c === channel); tabs[i].tabIndex = c === channel ? 0 : -1; histPaths[c].style.opacity = c === channel ? '.8' : '.5'; });
      selected = Math.min(selected, p.length - 1); while (nodes.length < p.length) createNode(nodes.length); const scale = Math.max(.2, plot.getBoundingClientRect().width / 671);
      nodes.forEach((node, i) => { const v = p[i], hit = hits[i]; node.style.display = hit.style.display = v ? '' : 'none'; node.tabIndex = v ? 0 : -1; if (!v) return; [node, hit].forEach(n => { n.setAttribute('cx', X + v.x * W); n.setAttribute('cy', Y + (1 - v.y) * H); }); node.setAttribute('r', Math.max(7.25, 4.5 / scale)); hit.setAttribute('r', Math.max(20, 17 / scale)); node.classList.toggle('is-selected', i === selected); node.setAttribute('aria-label', names[channel] + '曲线控制点' + (i + 1)); node.setAttribute('aria-valuemin', 0); node.setAttribute('aria-valuemax', 255); node.setAttribute('aria-valuenow', (v.y * 255).toFixed(2)); node.setAttribute('aria-valuetext', '输入' + (v.x * 255).toFixed(2) + '，输出' + (v.y * 255).toFixed(2)); });
      const current = p[selected], y = Y + (1 - current.y) * H; marker.setAttribute('y1', y); marker.setAttribute('y2', y); readout.textContent = '输入 ' + (current.x * 255).toFixed(2) + ' / 输出 ' + (current.y * 255).toFixed(2);
      countValue.textContent = p.length; popupCount.textContent = p.length + ' 节点'; add.disabled = p.length >= 64; remove.disabled = p.length <= 2;
      const interpolationValue = mode(); interpolation.value = interpolationValue; interpolation.disabled = !window.StudioCurves; interpolation.querySelector('[value="bezier"]').disabled = !window.StudioCurves?.bezierSegments; methodIcon.replaceChildren(icon(interpolationValue)); methodName.textContent = { bezier: '贝塞尔', smooth: '平滑', linear: '线性' }[interpolationValue];
      reset.title = '复位' + names[channel] + '通道曲线'; reset.setAttribute('aria-label', reset.title);
      let nextDistribution = null; try { nextDistribution = api.getRGBDistribution?.({ bins: 256 }) || null; } catch (_) {}
      const key = nextDistribution ? [nextDistribution.sourceRevision, nextDistribution.bins, nextDistribution.width, nextDistribution.height, nextDistribution.pixelCount].join(':') : '';
      if (key !== distributionKey) {
        if (distribution && nextDistribution && distribution.sourceRevision !== nextDistribution.sourceRevision) { drag = null; gesture = null; readout.hidden = true; }
        distributionKey = key; distribution = nextDistribution;
        channels.forEach(c => { const bins = nextDistribution?.normalized?.[c]; histPaths[c].setAttribute('d', bins?.length > 1 ? `M${X} ${Y + H}` + Array.from(bins, (v, i) => 'L' + (X + i / (bins.length - 1) * W).toFixed(2) + ' ' + (Y + H - clamp(Number(v) || 0) * H).toFixed(2)).join('') + `L${X + W} ${Y + H}Z` : ''); });
        analysis.dataset.sourceRevision = nextDistribution?.sourceRevision ?? ''; analysis.dataset.scope = nextDistribution?.scope || '';
      }
      const explanation = nextDistribution ? `当前输入RGB分布：${nextDistribution.width} × ${nextDistribution.height}，${nextDistribution.sampled ? '采样统计' : '完整输入统计'}。三色共用峰值和0到255横轴；前置插件后的输入，未含面板调色。` : '选择照片后显示真实输入RGB分布；三色共用峰值和0到255横轴。';
      distributionTitle.textContent = explanation; analysis.setAttribute('aria-label', explanation);
    }
    function destroy() { if (destroyed) return; destroyed = true; drag = null; observer?.disconnect(); if (gesture) { const label = gesture; gesture = null; api.commit(label); } element.replaceChildren(); }
    sync(state); return { sync, destroy, getDistribution: () => distribution };
  }
  window.StudioRGBPanel = { defaults, mount };
})();
