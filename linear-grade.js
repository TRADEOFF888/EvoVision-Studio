/* Signed linear-sRGB working copies. Canvas is a display surface, never a float source. */
(function (global) {
  'use strict';
  const clamp = (x, lo = 0, hi = 1) => Math.max(lo, Math.min(hi, x));
  const littleEndian = new Uint8Array(new Uint32Array([0x01020304]).buffer)[0] === 4;
  const LUMA = [.2126, .7152, .0722];
  const encode = value => value <= .0031308 ? value * 12.92 : 1.055 * Math.pow(value, 1 / 2.4) - .055;
  function size(width, height) {
    if (!Number.isSafeInteger(width) || !Number.isSafeInteger(height) || width < 1 || height < 1 || !Number.isSafeInteger(width * height * 12)) throw new TypeError('线性图像尺寸无效。');
    return width * height * 3;
  }
  function check(data, width, height) {
    if (!(data instanceof Float32Array) || data.length !== size(width, height)) throw new TypeError('需要尺寸匹配的 Float32 RGB 数据。');
    return data;
  }
  function finite(data) {
    for (let i = 0; i < data.length; i++) if (!Number.isFinite(data[i])) throw new TypeError('线性图像包含非有限值。');
    return data;
  }
  function cropBounds(value, width, height) {
    if (global.StudioHostUI?.cropBounds) return global.StudioHostUI.cropBounds(value, width, height);
    // Identical integer geometry to StudioHostUI, including independently rounded right/bottom.
    let x = Number(value?.x), y = Number(value?.y), w = Number(value?.width), h = Number(value?.height);
    if (![x, y, w, h].every(Number.isFinite)) { x = y = 0; w = h = 1; }
    w = clamp(w, 1 / width, 1); h = clamp(h, 1 / height, 1); x = clamp(x, 0, 1 - w); y = clamp(y, 0, 1 - h);
    const left = clamp(Math.round(x * width), 0, width - 1), top = clamp(Math.round(y * height), 0, height - 1);
    return { x: left, y: top, width: clamp(Math.round((x + w) * width), left + 1, width) - left, height: clamp(Math.round((y + h) * height), top + 1, height) - top };
  }
  function weights(sourceSize, targetSize) {
    const result = new Array(targetSize), ratio = sourceSize / targetSize;
    for (let d = 0; d < targetSize; d++) {
      if (targetSize < sourceSize) {
        const start = d * ratio, end = (d + 1) * ratio, taps = [];
        for (let s = Math.floor(start); s < Math.ceil(end); s++) {
          const weight = (Math.min(end, s + 1) - Math.max(start, s)) / ratio;
          if (weight > 0 && s < sourceSize) taps.push([s, weight]);
        }
        result[d] = taps;
      } else {
        const at = clamp((d + .5) * ratio - .5, 0, sourceSize - 1), left = Math.floor(at), right = Math.min(left + 1, sourceSize - 1), fraction = at - left;
        result[d] = left === right ? [[left, 1]] : [[left, 1 - fraction], [right, fraction]];
      }
    }
    return result;
  }
  function resize(data, width, height, targetWidth, targetHeight) {
    check(data, width, height); size(targetWidth, targetHeight);
    if (width === targetWidth && height === targetHeight) return data;
    let horizontal = data;
    if (width !== targetWidth) {
      horizontal = new Float32Array(targetWidth * height * 3); const taps = weights(width, targetWidth);
      for (let y = 0; y < height; y++) for (let x = 0; x < targetWidth; x++) for (let channel = 0; channel < 3; channel++) {
        let value = 0; for (const [sx, weight] of taps[x]) value += data[(y * width + sx) * 3 + channel] * weight;
        horizontal[(y * targetWidth + x) * 3 + channel] = value;
      }
    }
    if (height === targetHeight) return horizontal;
    const output = new Float32Array(targetWidth * targetHeight * 3), taps = weights(height, targetHeight);
    for (let y = 0; y < targetHeight; y++) for (let x = 0; x < targetWidth; x++) for (let channel = 0; channel < 3; channel++) {
      let value = 0; for (const [sy, weight] of taps[y]) value += horizontal[(sy * targetWidth + x) * 3 + channel] * weight;
      output[(y * targetWidth + x) * 3 + channel] = value;
    }
    return output;
  }
  function stats(data, width, height) {
    check(data, width, height);
    const count = width * height, sum = [0, 0, 0], square = [0, 0, 0]; let lumaSum = 0, lumaSquare = 0;
    for (let i = 0; i < data.length; i += 3) {
      let luma = 0;
      for (let channel = 0; channel < 3; channel++) {
        const value = clamp(encode(data[i + channel])) * 255;
        sum[channel] += value; square[channel] += value * value; luma += value * LUMA[channel];
      }
      lumaSum += luma; lumaSquare += luma * luma;
    }
    const mean = sum.map(value => value / count);
    return { mean, std: square.map((value, channel) => Math.sqrt(Math.max(0, value / count - mean[channel] ** 2))),
      lumaMean: lumaSum / count, lumaStd: Math.sqrt(Math.max(0, lumaSquare / count - (lumaSum / count) ** 2)),
      pixelCount: count, width, height, domain: 'linear-sRGB encoded then clipped to 0..255; no byte quantization' };
  }
  function toCanvas(data, width, height) {
    check(data, width, height);
    const canvas = global.document ? document.createElement('canvas') : typeof OffscreenCanvas !== 'undefined' ? new OffscreenCanvas(width, height) : null;
    if (!canvas) throw new Error('当前环境无法创建显示画布。');
    canvas.width = width; canvas.height = height;
    const context = canvas.getContext('2d'), image = context.createImageData(width, height);
    for (let p = 0; p < width * height; p++) { for (let channel = 0; channel < 3; channel++) image.data[p * 4 + channel] = Math.round(clamp(encode(data[p * 3 + channel])) * 255); image.data[p * 4 + 3] = 255; }
    context.putImageData(image, 0, 0); return canvas;
  }
  function sameOriginURL(value) {
    if (typeof value !== 'string' || !value) throw new TypeError('缺少线性像素地址。');
    const url = new URL(value, global.location.href);
    if (!['http:', 'https:'].includes(url.protocol) || url.origin !== global.location.origin || url.username || url.password) throw new TypeError('线性像素必须来自当前本地服务。');
    return url.href;
  }
  async function errorResponse(response, fallback) {
    let message = fallback;
    try { const body = await response.json(); if (typeof body.error === 'string') message = body.error.slice(0, 1200); } catch (_) {}
    return new Error(`${message} (${response.status})`);
  }
  async function load(descriptor, maxEdge = 2048, options = {}) {
    const width = Number(descriptor?.width), height = Number(descriptor?.height), length = size(width, height);
    if (descriptor.pixelFormat && descriptor.pixelFormat !== 'rgb-f32-le' || descriptor.colorSpace && descriptor.colorSpace !== 'linear-srgb') throw new TypeError('需要 linear-sRGB / rgb-f32-le 描述符。');
    const response = await fetch(sameOriginURL(descriptor.pixelsUrl), { credentials: 'same-origin', signal: options.signal, cache: 'no-store' });
    if (!response.ok) throw await errorResponse(response, '读取线性图像失败');
    for (const [name, value] of [['X-Image-Width', width], ['X-Image-Height', height]]) if (response.headers.has(name) && Number(response.headers.get(name)) !== value) throw new Error('像素响应与源尺寸不一致。');
    const buffer = await response.arrayBuffer(); if (buffer.byteLength !== length * 4) throw new Error('线性像素长度与源尺寸不一致。');
    let data;
    if (littleEndian) data = new Float32Array(buffer);
    else { data = new Float32Array(length); const view = new DataView(buffer); for (let i = 0; i < length; i++) data[i] = view.getFloat32(i * 4, true); }
    finite(data);
    const sourceStats = stats(data, width, height), edge = maxEdge === Infinity ? Infinity : Math.max(1, Math.floor(Number(maxEdge) || 2048)), ratio = Math.min(1, edge / Math.max(width, height));
    const previewWidth = Math.max(1, Math.round(width * ratio)), previewHeight = Math.max(1, Math.round(height * ratio));
    data = resize(data, width, height, previewWidth, previewHeight);
    return { data, width: previewWidth, height: previewHeight, canvas: options.canvas === false ? null : toCanvas(data, previewWidth, previewHeight),
      stats: sourceStats, statsScope: 'uncropped-input', sourceWidth: width, sourceHeight: height, descriptor };
  }
  function crop(frame, normalized, options = {}) {
    const { data, width, height } = frame; check(data, width, height);
    const rect = cropBounds(normalized, width, height);
    if (!rect.x && !rect.y && rect.width === width && rect.height === height) return frame;
    const output = new Float32Array(rect.width * rect.height * 3);
    for (let y = 0; y < rect.height; y++) { const start = ((rect.y + y) * width + rect.x) * 3; output.set(data.subarray(start, start + rect.width * 3), y * rect.width * 3); }
    return { ...frame, data: output, width: rect.width, height: rect.height,
      canvas: options.canvas === false ? null : toCanvas(output, rect.width, rect.height), cropBounds: rect };
  }
  function isNeutral(state = {}, sourceStats) {
    state = state || {};
    // Prefer the renderer's normalized decision so new controls cannot diverge at export.
    if (typeof global.StudioRenderer?.isNeutral === 'function') return global.StudioRenderer.isNeutral(state, sourceStats || { mean: [0, 0, 0], std: [1, 1, 1], lumaMean: 0, lumaStd: 1 });
    // Until a renderer exposes that decision, any versioned wheel must run real grading.
    if (state.color?.refractionWheel != null) return false;
    const nonzero = value => Number.isFinite(Number(value)) && Number(value) !== 0;
    if (['exposure', 'contrast', 'saturation', 'temperature', 'tint', 'shadows', 'highlights'].some(key => nonzero(state.settings?.[key]))) return false;
    if (['grain', 'vignette', 'softness', 'sharpen', 'spotlight', 'pop', 'bias', 'halation', 'diffusion', 'fog', 'filmResolution'].some(key => nonzero(state.effects?.[key]))) return false;
    if (['hue', 'vibrance', 'fade', 'shadowR', 'shadowG', 'shadowB', 'highlightR', 'highlightG', 'highlightB', 'scatteringShadow', 'scatteringHighlight'].some(key => nonzero(state.color?.[key]))) return false;
    if (['refractionHue', 'refractionSaturation', 'refractionDensity'].some(key => Array.isArray(state.color?.[key]) && state.color[key].some(nonzero))) return false;
    const reference = state.color?.matchStats;
    if (Array.isArray(reference?.mean) && reference.mean.length === 3 && reference.mean.every(Number.isFinite) && (nonzero(state.color?.colorMatch) || nonzero(state.color?.colorMatchTone))) return false;
    const math = global.StudioCurves;
    if (!math) throw new Error('请先载入 curves.js。');
    if (!math.names.every(name => math.normalize(state.curves?.[name], name).every(([x, y]) => Math.abs(y - (name === 'contrast' ? x : .5)) < 1e-9))) return false;
    return math.rgbNames.every(name => math.normalize(state.rgbCurves?.[name], name).every(([x, y]) => Math.abs(y - x) <= 1e-9));
  }
  function littleEndianBytes(data) {
    if (littleEndian) return new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
    const bytes = new Uint8Array(data.byteLength), view = new DataView(bytes.buffer);
    for (let i = 0; i < data.length; i++) view.setFloat32(i * 4, data[i], true);
    return bytes;
  }
  global.StudioLinear = { resize, load, crop, stats, toCanvas, isNeutral, cropBounds, sameOriginURL, errorResponse, littleEndianBytes, validate: finite };
})(typeof window !== 'undefined' ? window : globalThis);
