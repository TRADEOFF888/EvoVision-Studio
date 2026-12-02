(function (global) {
  'use strict';
  const clamp = (value, low, high) => Math.max(low, Math.min(high, value));
  const clone = value => JSON.parse(JSON.stringify(value));
  const dimensions = image => ({ width: Number(image?.naturalWidth || image?.videoWidth || image?.width || 0), height: Number(image?.naturalHeight || image?.videoHeight || image?.height || 0) });
  function normalizedCrop(value, width, height) {
    const minW = 1 / Math.max(1, width), minH = 1 / Math.max(1, height);
    let x = Number(value?.x), y = Number(value?.y), w = Number(value?.width), h = Number(value?.height);
    if (![x, y, w, h].every(Number.isFinite)) return { x: 0, y: 0, width: 1, height: 1 };
    w = clamp(w, minW, 1); h = clamp(h, minH, 1); x = clamp(x, 0, 1 - w); y = clamp(y, 0, 1 - h);
    return { x, y, width: w, height: h };
  }
  function cropBounds(value, width, height) {
    width = Math.max(1, Math.round(width)); height = Math.max(1, Math.round(height));
    const crop = normalizedCrop(value, width, height);
    const x = clamp(Math.round(crop.x * width), 0, width - 1), y = clamp(Math.round(crop.y * height), 0, height - 1);
    const right = clamp(Math.round((crop.x + crop.width) * width), x + 1, width), bottom = clamp(Math.round((crop.y + crop.height) * height), y + 1, height);
    return { x, y, width: right - x, height: bottom - y };
  }
  function applyCrop(source, value) {
    const size = dimensions(source); if (!size.width || !size.height) throw new TypeError('Crop requires a decoded image or canvas.');
    const rect = cropBounds(value, size.width, size.height);
    if (!rect.x && !rect.y && rect.width === size.width && rect.height === size.height) return source;
    const output = document.createElement('canvas'); output.width = rect.width; output.height = rect.height;
    output.getContext('2d').drawImage(source, rect.x, rect.y, rect.width, rect.height, 0, 0, rect.width, rect.height); return output;
  }
  let previous = null;
  function mount(adapter = {}) {
    previous?.destroy();
    const $ = id => document.getElementById(id);
    const board = $('board'), aperture = $('view-aperture'), frame = $('photo-frame'), picture = $('picture'), before = $('before'), zoomSelect = $('zoom');
    if (!board || !aperture || !frame || !picture) throw new Error('StudioHostUI requires the V6 preview elements.');
    const listeners = [], notify = message => adapter.notify?.(message);
    function on(target, type, fn, options) { if (!target) return; target.addEventListener(type, fn, options); listeners.push(() => target.removeEventListener(type, fn, options)); }
    let image = null, documentId = null, scale = 1, mode = 'fit', pan = { x: 0, y: 0 }, panGesture = null, spaceDown = false;
    let comparing = false, division = 50, cropping = false, applying = false, draft = null, cropSource = null, cropGesture = null, cropSnapshot = null, cropVersion = 0, inspectorInert = false;
    let histRAF = 0, latestHistogram = null, histValues = null, histogramDraws = 0, destroyed = false;
    const reduceMotion = () => window.StudioPrefs?.reducedMotion() ?? matchMedia('(prefers-reduced-motion: reduce)').matches;
    const sample = document.createElement('canvas'), sampleContext = sample.getContext('2d', { willReadFrequently: true });
    const getState = () => adapter.getState?.() || {};
    let nativeSize = null, nativeCropSize = null;
    function cropSize() { return nativeCropSize || dimensions(cropSource || adapter.getCropSource?.() || image); }
    function currentSize() { return cropping ? cropSize() : nativeSize || dimensions(image || adapter.getSource?.()); }
    function viewport() { return aperture.getBoundingClientRect(); }
    function fitScale() { const size = currentSize(), view = viewport(), margin = cropping ? 24 : 0; return size.width && size.height ? Math.min(Math.max(1, view.width - margin) / size.width, Math.max(1, view.height - margin) / size.height) : 1; }
    function boundsPan() {
      const size = currentSize(), view = viewport(), width = size.width * scale, height = size.height * scale;
      const minVisible = 24;
      pan.x = clamp(pan.x, -(view.width + width) / 2 + Math.min(minVisible, width / 2), (view.width + width) / 2 - Math.min(minVisible, width / 2));
      pan.y = clamp(pan.y, -(view.height + height) / 2 + Math.min(minVisible, height / 2), (view.height + height) / 2 - Math.min(minVisible, height / 2));
    }
    function updateZoomLabel() {
      if (!zoomSelect) return;
      if (mode === 'custom') {
        let option = zoomSelect.querySelector('[data-host-zoom]');
        if (!option) { option = document.createElement('option'); option.value = 'custom'; option.dataset.hostZoom = 'true'; zoomSelect.append(option); }
        option.textContent = Math.round(scale * (devicePixelRatio || 1) * 100) + '%'; zoomSelect.value = 'custom';
      } else zoomSelect.value = mode;
    }
    function layout() {
      if (destroyed) return;
      const size = currentSize(), view = viewport(); if (!size.width || !size.height || !view.width || !view.height) return;
      if (mode === 'fit' || mode === 'auto') {
        scale = fitScale();
        if (mode === 'auto' && !cropping && size.width > size.height && size.width / size.height < 2.15 && !matchMedia('(max-width:859px)').matches) {
          const byHeight = view.height / size.height, visible = view.width / (size.width * byHeight);
          const blend = clamp((visible - .50) / .15, 0, 1);
          scale += (byHeight - scale) * blend * blend * (3 - 2 * blend);
        }
      }
      else if (mode === 'height') scale = view.height / size.height;
      else if (mode !== 'custom') scale = Math.max(.001, Number(mode) / (devicePixelRatio || 1));
      boundsPan();
      frame.style.width = (size.width * scale) + 'px'; frame.style.height = (size.height * scale) + 'px';
      frame.style.left = (view.width / 2 + pan.x) + 'px'; frame.style.top = (view.height / 2 + pan.y) + 'px';
      frame.dataset.pannable = 'true'; frame.style.cursor = panGesture ? 'grabbing' : 'grab';
      updateZoomLabel(); if (comparing) splitAt(division); if (cropping) drawCrop();
      if ($('view-status')) $('view-status').textContent = `${size.width} × ${size.height} · ${Math.round(scale * (devicePixelRatio || 1) * 100)}%`;
      adapter.onViewChange?.(getViewInfo());
    }
    function resetView(next = 'fit') { mode = next; pan = { x: 0, y: 0 }; layout(); }
    function zoomAt(clientX, clientY, nextScale) {
      const size = currentSize(), view = viewport(); if (!size.width || !size.height) return;
      const point = { x: clientX - view.left - view.width / 2, y: clientY - view.top - view.height / 2 };
      const ratio = clamp(nextScale, Math.max(.005, fitScale() * .08), Math.max(16 / (devicePixelRatio || 1), fitScale() * 4)) / scale;
      pan = { x: point.x - (point.x - pan.x) * ratio, y: point.y - (point.y - pan.y) * ratio };
      scale *= ratio; mode = 'custom'; layout();
    }
    function imagePoint(clientX, clientY, options = {}) {
      const rect = frame.getBoundingClientRect(); let x = (clientX - rect.left) / Math.max(1, rect.width), y = (clientY - rect.top) / Math.max(1, rect.height);
      if (options.clamp !== false) { x = clamp(x, 0, 1); y = clamp(y, 0, 1); }
      if (options.full && !cropping) { const size = cropSize(); const crop = normalizedCrop(getState().geometry?.crop, size.width, size.height); x = crop.x + x * crop.width; y = crop.y + y * crop.height; }
      return { x, y };
    }
    function screenPoint(x, y, options = {}) {
      if (options.full && !cropping) { const size = cropSize(), crop = normalizedCrop(getState().geometry?.crop, size.width, size.height); x = (x - crop.x) / crop.width; y = (y - crop.y) / crop.height; }
      const rect = frame.getBoundingClientRect(); return { x: rect.left + x * rect.width, y: rect.top + y * rect.height, visible: x >= 0 && x <= 1 && y >= 0 && y <= 1 };
    }
    function visiblePhoto() { const rect = frame.getBoundingClientRect(), view = viewport(); return { image: rect, left: Math.max(rect.left, view.left), right: Math.min(rect.right, view.right) }; }
    function splitAt(value) {
      division = clamp(Number(value) || 0, 0, 100); const { image: rect, left, right } = visiblePhoto(); if (!rect.width || right <= left) return;
      const percent = clamp(((left - rect.left) + (right - left) * division / 100) / rect.width * 100, 0, 100);
      $('before-wrap').style.clipPath = `inset(0 ${100 - percent}% 0 0)`; $('split').style.left = percent + '%'; $('split').setAttribute('aria-valuenow', Math.round(division));
      $('compare-tags').style.left = (left - rect.left + 10) + 'px'; $('compare-tags').style.right = (rect.right - right + 10) + 'px';
    }
    function setCompare(show) {
      if (show && cropping) return false;
      comparing = !!show && !!(image || adapter.getSource?.());
      $('compare').setAttribute('aria-pressed', comparing); ['before-wrap', 'split', 'compare-tags'].forEach(id => { $(id).hidden = !comparing; }); if (comparing) splitAt(division); adapter.onViewChange?.(getViewInfo()); return comparing;
    }
    function setImage(record = {}) {
      const incoming = record.source || adapter.getSource?.() || null, nextId = Object.hasOwn(record,'documentId') ? record.documentId : documentId;
      if (cropping && nextId !== documentId) { cropVersion++; applying = false; exitCrop(false); ['crop-apply', 'crop-cancel', 'crop-reset', 'crop-ratio'].forEach(key => { $(key).disabled = false; }); }
      else if (cropping && record.resetView && !applying) cancelCrop(false);
      const changed = nextId !== documentId; documentId = nextId; image = incoming;
      nativeSize = record.nativeSize || null; nativeCropSize = record.nativeCropSize || null;
      const size = dimensions(image);
      if (record.before && size.width && size.height) { before.width = size.width; before.height = size.height; before.getContext('2d').drawImage(record.before, 0, 0, size.width, size.height); }
      ['compare', 'crop', 'view-fit'].forEach(id => { if ($(id)) $(id).disabled = !size.width; });
      if (changed) { histValues = null; latestHistogram = null; if (histRAF) { cancelAnimationFrame(histRAF); histRAF = 0; } }
      if (changed || record.resetView) {
        const preferred = window.StudioPrefs?.get('initialZoom','auto');
        setCompare(false); resetView(['fit','height','1'].includes(preferred) ? preferred : 'auto');
      } else layout();
      if (!size.width) {
        before.width = before.height = 1;
        const plot = $('histogram');
        plot.getContext('2d').clearRect(0,0,plot.width,plot.height);
        $('view-status').textContent='';
        updateZoomLabel();
      }
    }
    function sync() { if (!cropping) image = adapter.getSource?.() || image; layout(); }
    function ratioValue() { const value = $('crop-ratio').value, size = cropSize(); return value === 'free' ? null : value === 'original' ? size.width / size.height : Number(value); }
    function drawCrop() {
      if (!cropping || !draft) return;
      const box = $('crop-box'); box.style.left = draft.x * 100 + '%'; box.style.top = draft.y * 100 + '%'; box.style.width = draft.width * 100 + '%'; box.style.height = draft.height * 100 + '%';
      const x = draft.x * 1000, y = draft.y * 1000, right = (draft.x + draft.width) * 1000, bottom = (draft.y + draft.height) * 1000;
      $('crop-mask').firstElementChild.setAttribute('d', `M0 0H1000V1000H0Z M${x} ${y}H${right}V${bottom}H${x}Z`);
      const size = cropSize(), rect = cropBounds(draft, size.width, size.height); $('crop-size').textContent = rect.width + ' × ' + rect.height;
      box.setAttribute('aria-description', `整图坐标，左${Math.round(draft.x * size.width)}、上${Math.round(draft.y * size.height)}，宽${rect.width}、高${rect.height}像素。`);
      adapter.scheduleCropPreview?.(draft);
    }
    function startCrop() {
      if (cropping || applying) return; const source = adapter.getCropSource?.() || adapter.getSource?.() || image, size = dimensions(source);
      if (!size.width || !size.height) return;
      if (typeof adapter.commitCrop !== 'function') { notify('裁切保存接口尚未接入'); return; }
      adapter.endPick?.(); adapter.onCropStart?.(); cropVersion++; cropSource = source;
      cropSnapshot = { mode, scale, pan: { ...pan }, comparing, documentId };
      const native = cropSize();
      draft = normalizedCrop(getState().geometry?.crop, native.width, native.height); cropping = true; setCompare(false); board.dataset.cropping = 'true';
      const preview = $('crop-preview'); preview.width = size.width; preview.height = size.height;
      if (adapter.renderCropPreview) adapter.renderCropPreview(preview,draft);
      else preview.getContext('2d').drawImage(source, 0, 0);
      ['crop-preview', 'crop-overlay', 'crop-actions'].forEach(id => { $(id).hidden = false; }); $('crop').setAttribute('aria-pressed', 'true');
      inspectorInert = $('inspector')?.inert || false; if ($('inspector')) { $('inspector').inert = true; $('inspector').dataset.cropInert = 'true'; }
      $('crop-ratio').value = 'free'; resetView('fit'); $('crop-box').focus({ preventScroll: true });
    }
    function exitCrop(restore) {
      cropping = false; cropGesture = null; adapter.endCropPreview?.(); board.dataset.cropping = 'false'; ['crop-preview', 'crop-overlay', 'crop-actions'].forEach(id => { $(id).hidden = true; }); $('crop').setAttribute('aria-pressed', 'false');
      if ($('inspector')) { $('inspector').inert = inspectorInert; delete $('inspector').dataset.cropInert; }
      const snapshot = cropSnapshot; cropSnapshot = null; draft = null; cropSource = null;
      if (restore && snapshot && snapshot.documentId === documentId) { mode = snapshot.mode; scale = snapshot.scale; pan = snapshot.pan; layout(); setCompare(snapshot.comparing); } else resetView('fit');
    }
    function cancelCrop(restore = true) { if (!cropping || applying) return; cropVersion++; exitCrop(restore); }
    async function applyCropSelection() {
      if (!cropping || applying || !draft) return;
      const version = cropVersion, id = documentId, size = cropSize(), rect = cropBounds(draft, size.width, size.height);
      const crop = rect.x === 0 && rect.y === 0 && rect.width === size.width && rect.height === size.height ? null : { x: rect.x / size.width, y: rect.y / size.height, width: rect.width / size.width, height: rect.height / size.height };
      applying = true; ['crop-apply', 'crop-cancel', 'crop-reset', 'crop-ratio'].forEach(key => { $(key).disabled = true; });
      try {
        await adapter.commitCrop(crop, { documentId: id, sourceWidth: size.width, sourceHeight: size.height });
        if (version !== cropVersion || id !== documentId) return;
        image = adapter.getSource?.() || image; exitCrop(false); $('photo-frame').focus({ preventScroll: true });
      } catch (error) { if (id === documentId) notify(error.message || '未能应用裁切，请重试。'); }
      finally { if (version === cropVersion && !destroyed) { applying = false; ['crop-apply', 'crop-cancel', 'crop-reset', 'crop-ratio'].forEach(key => { $(key).disabled = false; }); } }
    }
    function constrainRatio() {
      const ratio = ratioValue(), size = cropSize(); if (!ratio || !draft) return;
      const normalized = ratio * size.height / size.width, cx = draft.x + draft.width / 2, cy = draft.y + draft.height / 2;
      let width = Math.min(draft.width, draft.height * normalized), height = width / normalized;
      if (width < 1 / size.width || height < 1 / size.height) { width = Math.min(1, normalized); height = width / normalized; }
      draft = normalizedCrop({ x: cx - width / 2, y: cy - height / 2, width, height }, size.width, size.height); drawCrop();
    }
    function resizeCrop(original, handle, dx, dy) {
      const size = cropSize(), minW = 1 / size.width, minH = 1 / size.height;
      let left = original.x, top = original.y, right = left + original.width, bottom = top + original.height;
      if (handle === 'move') { draft = { ...original, x: clamp(original.x + dx, 0, 1 - original.width), y: clamp(original.y + dy, 0, 1 - original.height) }; drawCrop(); return; }
      const west = handle.includes('w'), east = handle.includes('e'), north = handle.includes('n'), south = handle.includes('s');
      if (west) left = clamp(left + dx, 0, right - minW); if (east) right = clamp(right + dx, left + minW, 1);
      if (north) top = clamp(top + dy, 0, bottom - minH); if (south) bottom = clamp(bottom + dy, top + minH, 1);
      const ratio = ratioValue();
      if (ratio) {
        const r = ratio * size.height / size.width, horizontal = west || east, vertical = north || south;
        const anchorX = west ? original.x + original.width : east ? original.x : original.x + original.width / 2;
        const anchorY = north ? original.y + original.height : south ? original.y : original.y + original.height / 2;
        let width = right - left, height = bottom - top;
        if (!vertical || horizontal && Math.abs(dx) * size.width >= Math.abs(dy) * size.height) height = width / r; else width = height * r;
        const maxW = west ? anchorX : east ? 1 - anchorX : 2 * Math.min(anchorX, 1 - anchorX), maxH = north ? anchorY : south ? 1 - anchorY : 2 * Math.min(anchorY, 1 - anchorY);
        const factor = Math.min(1, maxW / width, maxH / height); width = Math.max(minW, width * factor); height = Math.max(minH, height * factor);
        left = west ? anchorX - width : east ? anchorX : anchorX - width / 2; top = north ? anchorY - height : south ? anchorY : anchorY - height / 2;
        right = left + width; bottom = top + height;
      }
      draft = normalizedCrop({ x: left, y: top, width: right - left, height: bottom - top }, size.width, size.height); drawCrop();
    }
    function cropKey(event) {
      if (!cropping || applying || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) return;
      event.preventDefault(); event.stopPropagation(); const size = cropSize(), step = event.shiftKey ? 10 : 1;
      resizeCrop(clone(draft), event.target.dataset.cropHandle || 'move', (event.key === 'ArrowRight' ? step : event.key === 'ArrowLeft' ? -step : 0) / size.width, (event.key === 'ArrowDown' ? step : event.key === 'ArrowUp' ? -step : 0) / size.height);
    }
    on(aperture, 'wheel', event => {
      if (!currentSize().width) return;
      event.preventDefault();
      const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? aperture.clientHeight : 1;
      const direction = window.StudioPrefs?.get('wheelDirection','up') === 'down' ? 1 : -1;
      zoomAt(event.clientX, event.clientY, scale * Math.exp(direction * clamp(event.deltaY * unit, -240, 240) * .0018));
    }, { passive: false });
    on(aperture, 'pointerdown', event => {
      if (!event.isPrimary || ![0, 1].includes(event.button) || !$('picker').hidden || event.target.closest('#split') || cropping && !spaceDown && event.button === 0) return;
      if (!currentSize().width) return; event.preventDefault(); event.stopPropagation();
      panGesture = { id: event.pointerId, x: event.clientX, y: event.clientY, pan: { ...pan } }; aperture.setPointerCapture(event.pointerId); frame.dataset.panning = 'true';
    }, true);
    on(aperture, 'pointermove', event => { if (!panGesture || panGesture.id !== event.pointerId) return; event.preventDefault(); pan = { x: panGesture.pan.x + event.clientX - panGesture.x, y: panGesture.pan.y + event.clientY - panGesture.y }; layout(); }, true);
    const stopPan = () => { panGesture = null; delete frame.dataset.panning; frame.style.cursor = 'grab'; };
    on(aperture, 'pointerup', stopPan); on(aperture, 'pointercancel', stopPan); on(aperture, 'lostpointercapture', stopPan);
    on(zoomSelect, 'change', event => { event.stopImmediatePropagation(); if (zoomSelect.value !== 'custom') resetView(zoomSelect.value); }, true);
    on($('view-fit'), 'click', () => resetView('fit'));
    on($('compare'), 'click', event => { event.preventDefault(); event.stopImmediatePropagation(); adapter.endPick?.(); setCompare(!comparing); }, true);
    on($('crop'), 'click', () => cropping ? cancelCrop() : startCrop());
    on($('crop-cancel'), 'click', () => cancelCrop()); on($('crop-apply'), 'click', applyCropSelection);
    on($('crop-reset'), 'click', () => { draft = { x: 0, y: 0, width: 1, height: 1 }; constrainRatio(); drawCrop(); });
    on($('crop-ratio'), 'change', constrainRatio);
    on($('crop-box'), 'keydown', cropKey);
    on($('crop-box'), 'pointerdown', event => { if (!cropping || applying || !event.isPrimary || event.button !== 0 || spaceDown) return; event.preventDefault(); event.stopPropagation(); const point = imagePoint(event.clientX, event.clientY, { clamp: false }); cropGesture = { id: event.pointerId, handle: event.target.dataset.cropHandle || 'move', start: point, original: clone(draft) }; $('crop-box').setPointerCapture(event.pointerId); });
    on($('crop-box'), 'pointermove', event => { if (!cropGesture || cropGesture.id !== event.pointerId) return; const point = imagePoint(event.clientX, event.clientY, { clamp: false }); resizeCrop(cropGesture.original, cropGesture.handle, point.x - cropGesture.start.x, point.y - cropGesture.start.y); });
    const stopCropGesture = () => { cropGesture = null; }; on($('crop-box'), 'pointerup', stopCropGesture); on($('crop-box'), 'pointercancel', stopCropGesture); on($('crop-box'), 'lostpointercapture', stopCropGesture);
    on($('split'), 'pointerdown', event => { event.preventDefault(); event.stopImmediatePropagation(); $('split').setPointerCapture(event.pointerId); }, true);
    on($('split'), 'pointermove', event => { if (!$('split').hasPointerCapture(event.pointerId)) return; event.stopImmediatePropagation(); const { left, right } = visiblePhoto(); splitAt((event.clientX - left) / Math.max(1, right - left) * 100); }, true);
    on($('split'), 'keydown', event => { if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return; event.preventDefault(); event.stopImmediatePropagation(); splitAt(event.key === 'Home' ? 0 : event.key === 'End' ? 100 : division + (event.key === 'ArrowRight' ? 1 : -1) * (event.shiftKey ? 10 : 1)); }, true);
    on($('export'), 'click', event => { if (!cropping) return; event.preventDefault(); event.stopImmediatePropagation(); notify('请先应用或取消裁切'); $('crop-apply').focus(); }, true);
    function viewerKeyTarget(event) { const target = event.target; if ($('dialog')?.open || target.closest?.('input,textarea,select,[contenteditable=true],#inspector,[role=dialog],dialog')) return false; return target === document.body || target === document.documentElement || target === frame || !!target.closest?.('#board'); }
    on(document, 'keydown', event => {
      if (event.defaultPrevented || !viewerKeyTarget(event)) return;
      if (event.key === 'Escape' && cropping) { event.preventDefault(); event.stopImmediatePropagation(); cancelCrop(); return; }
      if (event.key === 'Enter' && cropping && !event.target.closest('button,select')) { event.preventDefault(); event.stopImmediatePropagation(); applyCropSelection(); return; }
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.code === 'Space') { if (!event.target.closest('button')) { event.preventDefault(); spaceDown = true; } return; }
      const key = event.key.toLowerCase();
      if (key === 'c' && !cropping) { event.preventDefault(); event.stopImmediatePropagation(); adapter.endPick?.(); setCompare(!comparing); }
      else if (key === 'r') { event.preventDefault(); event.stopImmediatePropagation(); cropping ? cancelCrop() : startCrop(); }
      else if (key === 'f' || key === '0') { event.preventDefault(); resetView('fit'); }
      else if (key === '+' || key === '=' || key === '-') { const view = viewport(); event.preventDefault(); zoomAt(view.left + view.width / 2, view.top + view.height / 2, scale * (key === '-' ? 1 / 1.2 : 1.2)); }
      else if (event.target === frame && event.key.startsWith('Arrow') && !cropping) { event.preventDefault(); const d = event.shiftKey ? 60 : 20; pan.x += event.key === 'ArrowRight' ? d : event.key === 'ArrowLeft' ? -d : 0; pan.y += event.key === 'ArrowDown' ? d : event.key === 'ArrowUp' ? -d : 0; layout(); }
    }, true);
    on(document, 'keyup', event => { if (event.code === 'Space') spaceDown = false; }); on(global, 'blur', () => { spaceDown = false; stopPan(); });
    const observer = new ResizeObserver(layout); observer.observe(aperture);
    function drawHistogram(source = picture, channel = 'rgb') {
      if (destroyed || !source?.width || !source?.height) return; latestHistogram = { source, channel };
      if (histRAF) return; histRAF = requestAnimationFrame(updateHistogram);
    }
    function updateHistogram() {
      histRAF = 0; if (!latestHistogram || destroyed || $('hist-room')?.hidden) return;
      const { source, channel } = latestHistogram; latestHistogram = null;
      const factor = Math.min(1, 256 / Math.max(source.width, source.height)); sample.width = Math.max(1, Math.round(source.width * factor)); sample.height = Math.max(1, Math.round(source.height * factor));
      sampleContext.drawImage(source, 0, 0, sample.width, sample.height); const data = sampleContext.getImageData(0, 0, sample.width, sample.height).data;
      const bins = Array.from({ length: 3 }, () => new Float32Array(128));
      for (let i = 0; i < data.length; i += 4) if (data[i + 3]) for (let c = 0; c < 3; c++) bins[c][data[i + c] >> 1]++;
      let peak = 1; bins.forEach(row => row.forEach(v => { peak = Math.max(peak, v); }));
      const target = bins.map(row => Float32Array.from(row, (v, i) => Math.sqrt((row[Math.max(0, i - 1)] + 2 * v + row[Math.min(127, i + 1)]) / (4 * peak))));
      const quiet = reduceMotion();
      if (!histValues || quiet) histValues = target.map(row => row.slice());
      const started = performance.now();
      function paint() {
        if (destroyed) return; const output = $('histogram'), ctx = output.getContext('2d'); let difference = 0;
        target.forEach((row, c) => row.forEach((v, i) => { difference = Math.max(difference, Math.abs(v - histValues[c][i])); histValues[c][i] += (v - histValues[c][i]) * (quiet ? 1 : .5); }));
        ctx.clearRect(0, 0, output.width, output.height); ctx.globalCompositeOperation = 'screen';
        ['230,132,139', '133,200,164', '136,174,231'].forEach((color, c) => { if (channel !== 'rgb' && channel !== ['r', 'g', 'b'][c]) return; ctx.beginPath(); ctx.moveTo(0, output.height); histValues[c].forEach((v, i) => ctx.lineTo(i / 127 * output.width, (1 - v * .94) * output.height)); ctx.lineTo(output.width, output.height); ctx.closePath(); ctx.fillStyle = `rgba(${color},.26)`; ctx.strokeStyle = `rgba(${color},.8)`; ctx.lineWidth = 1.25; ctx.fill(); ctx.stroke(); });
        ctx.globalCompositeOperation = 'source-over'; histogramDraws++; output.title = '当前编辑画面的采样RGB分布，三色共用纵轴';
        if (latestHistogram) histRAF = requestAnimationFrame(updateHistogram);
        else if (!quiet && difference > .003 && performance.now() - started < 130) histRAF = requestAnimationFrame(() => { histRAF = 0; paint(); });
      }
      paint();
    }
    function getViewInfo() { const size = currentSize(); return { scale, zoom: scale * (devicePixelRatio || 1), mode, pan: { ...pan }, width: size.width, height: size.height, comparing, division, cropping, applying, crop: draft && clone(draft), documentId, histogramDraws }; }
    function destroy() { if (destroyed) return; cropVersion++; if (cropping) exitCrop(false); destroyed = true; observer.disconnect(); if (histRAF) cancelAnimationFrame(histRAF); listeners.forEach(remove => remove()); }
    const api = { setImage, sync, layout, resetView, zoomAt, imagePoint, screenPoint, getViewInfo, setCompare, splitAt, visiblePhoto, startCrop, cancelCrop, applyCropSelection, drawHistogram, destroy };
    previous = api; ['compare', 'crop', 'view-fit'].forEach(id => { if ($(id)) $(id).disabled = !dimensions(adapter.getSource?.()).width; }); return api;
  }
  global.StudioHostUI = { mount, normalizedCrop, cropBounds, applyCrop };
})(window);
