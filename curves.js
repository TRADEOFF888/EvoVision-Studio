/* Shared display-preview curve math. No physical lens/film approximation.
 * smooth uses the same PCHIP derivative rules as Camera Studio/Re-Click curves.js.
 * bezier interpolates ordered anchors with actual cubic Bezier segments and
 * automatically derived central tangents. The handles are bounded to [0,1].
 * CPU pixels, GL texture and SVG sampling share one 512-entry Float32 curve table.
 * Missing curveInterpolation state remains linear for pre-V3 history and presets.
 */
(function (global) {
  'use strict';
  const NAMES = ['exposure', 'contrast', 'density', 'chroma', 'radiance', 'saturation'];
  const RGB_NAMES = ['red', 'green', 'blue'];
  const TABLE_SIZE = 512;
  const sampledCache = new Map();
  const clamp = value => Math.max(0, Math.min(1, value));
  const finite = (value, fallback) => Number.isFinite(Number(value)) ? Number(value) : fallback;
  const interpolate = (a, b, t) => a + (b - a) * t;
  const normalizeMode = mode => mode === 'smooth' || mode === 'bezier' ? mode : 'linear';

  function neutral(name = 'contrast') {
    return name === 'contrast' || RGB_NAMES.includes(name) ? [[0, 0], [1, 1]] : [[0, .5], [1, .5]];
  }

  function normalize(value, name = 'contrast') {
    if (!Array.isArray(value) || value.length < 2 || value.length > 64) return neutral(name);
    const sorted = value.map(point => [finite(Array.isArray(point) ? point[0] : point?.x, NaN),
      finite(Array.isArray(point) ? point[1] : point?.y, NaN)])
      .filter(point => point.every(Number.isFinite))
      .map(point => point.map(clamp)).sort((a, b) => a[0] - b[0]);
    const points = [];
    sorted.forEach(point => {
      if (points.length && Math.abs(points[points.length - 1][0] - point[0]) < 1e-7) points[points.length - 1] = point;
      else points.push(point);
    });
    if (points.length < 2) return neutral(name);
    if (points[0][0] > 0) points.unshift([0, points[0][1]]);
    if (points[points.length - 1][0] < 1) points.push([1, points[points.length - 1][1]]);
    if (points.length > 64) return neutral(name);
    return points;
  }

  function modeFor(state, name) {
    return normalizeMode(state?.curveInterpolation?.[name]);
  }

  function rgbModeFor(state, name) {
    return normalizeMode(state?.rgbCurveInterpolation?.[name]);
  }

  function pchipSlopes(value) {
    const points = normalize(value, 'contrast'), count = points.length, intervals = [], secants = [];
    for (let i = 0; i < count - 1; i++) {
      const h = points[i + 1][0] - points[i][0];
      intervals.push(h); secants.push((points[i + 1][1] - points[i][1]) / h);
    }
    if (count === 2) return [secants[0], secants[0]];
    const slopes = Array(count).fill(0);
    for (let i = 1; i < count - 1; i++) {
      const previous = secants[i - 1], next = secants[i];
      if (previous && next && Math.sign(previous) === Math.sign(next)) {
        const w1 = 2 * intervals[i] + intervals[i - 1], w2 = intervals[i] + 2 * intervals[i - 1];
        slopes[i] = (w1 + w2) / (w1 / previous + w2 / next);
      }
    }
    function edge(a, b, da, db) {
      let slope = ((2 * a + b) * da - a * db) / (a + b);
      if (Math.sign(slope) !== Math.sign(da)) slope = 0;
      else if (Math.sign(da) !== Math.sign(db) && Math.abs(slope) > Math.abs(3 * da)) slope = 3 * da;
      return slope;
    }
    slopes[0] = edge(intervals[0], intervals[1], secants[0], secants[1]);
    slopes[count - 1] = edge(intervals[count - 2], intervals[count - 3], secants[count - 2], secants[count - 3]);
    return slopes;
  }

  function buildBezierSegments(points) {
    const count = points.length, slopes = [];
    for (let i = 0; i < count; i++) {
      const left = points[Math.max(0, i - 1)], right = points[Math.min(count - 1, i + 1)];
      let slope = (right[1] - left[1]) / (right[0] - left[0]);
      const y = points[i][1];
      let lower = -Infinity, upper = Infinity;
      // Limit the one shared tangent, rather than clipping each handle separately:
      // this keeps adjacent segments C1 in y(x), while their control polygons stay
      // inside the editor's normalized range. Unlike PCHIP, local overshoot is allowed.
      if (i > 0) {
        const h = points[i][0] - points[i - 1][0];
        lower = Math.max(lower, -3 * (1 - y) / h); upper = Math.min(upper, 3 * y / h);
      }
      if (i < count - 1) {
        const h = points[i + 1][0] - points[i][0];
        lower = Math.max(lower, -3 * y / h); upper = Math.min(upper, 3 * (1 - y) / h);
      }
      slope = Math.max(lower, Math.min(upper, slope)); slopes.push(slope);
    }
    const segments = [];
    for (let i = 0; i < count - 1; i++) {
      const a = points[i], b = points[i + 1], third = (b[0] - a[0]) / 3;
      segments.push({
        p0: { x: a[0], y: a[1] },
        p1: { x: a[0] + third, y: clamp(a[1] + slopes[i] * third) },
        p2: { x: b[0] - third, y: clamp(b[1] - slopes[i + 1] * third) },
        p3: { x: b[0], y: b[1] }
      });
    }
    return segments;
  }

  function bezierSegments(value, name = 'contrast') {
    return buildBezierSegments(normalize(value, name));
  }

  function evaluateBezier(segment, t) {
    t = clamp(finite(t, 0));
    const p = segment;
    // de Casteljau evaluates the cubic's actual four-point control polygon.
    const one = coordinate => {
      const a = interpolate(p.p0[coordinate], p.p1[coordinate], t);
      const b = interpolate(p.p1[coordinate], p.p2[coordinate], t);
      const c = interpolate(p.p2[coordinate], p.p3[coordinate], t);
      return interpolate(interpolate(a, b, t), interpolate(b, c, t), t);
    };
    return { x: one('x'), y: one('y') };
  }

  function bezierAt(segments, x) {
    x = clamp(finite(x, 0));
    for (const segment of segments) if (x <= segment.p3.x) {
      // X handles at one and two thirds make x(t) linear and strictly increasing.
      // Thus this is the exact inverse, without an iterative root approximation.
      const t = (x - segment.p0.x) / (segment.p3.x - segment.p0.x);
      return clamp(evaluateBezier(segment, t).y);
    }
    return segments[segments.length - 1].p3.y;
  }

  function exactAt(points, slopes, x, mode) {
    x = clamp(finite(x, 0));
    if (x <= points[0][0]) return points[0][1];
    for (let i = 1; i < points.length; i++) if (x <= points[i][0]) {
      const a = points[i - 1], b = points[i], h = b[0] - a[0], t = (x - a[0]) / h;
      if (mode !== 'smooth') return interpolate(a[1], b[1], t);
      const one = 1 - t;
      const y = (1 + 2 * t) * one * one * a[1] + t * one * one * h * slopes[i - 1] +
        t * t * (3 - 2 * t) * b[1] + t * t * (t - 1) * h * slopes[i];
      // PCHIP is shape-preserving; clamp only floating-point endpoint roundoff.
      return Math.max(Math.min(a[1], b[1]), Math.min(Math.max(a[1], b[1]), y));
    }
    return points[points.length - 1][1];
  }

  function sampleTable(table, x) {
    if (!table || table.length < 2) return .5;
    const position = clamp(finite(x, 0)) * (table.length - 1), index = Math.floor(position);
    return interpolate(table[index], table[Math.min(index + 1, table.length - 1)], position - index);
  }

  function compile(value, mode = 'linear', name = 'contrast') {
    const points = normalize(value, name), interpolation = normalizeMode(mode);
    const slopes = interpolation === 'smooth' ? pchipSlopes(points) : [];
    const segments = interpolation === 'bezier' ? buildBezierSegments(points) : [];
    const exact = interpolation === 'bezier' ? x => bezierAt(segments, x) : x => exactAt(points, slopes, x, interpolation);
    const table = Float32Array.from({ length: TABLE_SIZE }, (_, i) => exact(i / (TABLE_SIZE - 1)));
    return { points, slopes, segments, mode: interpolation, table,
      sample: x => sampleTable(table, x),
      exact };
  }

  function createSampler(points, mode = 'linear', name = 'contrast') {
    const compiled = compile(points, mode, name);
    const sampler = x => compiled.sample(x);
    sampler.table = compiled.table;
    sampler.mode = compiled.mode;
    return sampler;
  }

  function cached(points, mode, name) {
    const normalized = normalize(points, name);
    const key = JSON.stringify([normalized, normalizeMode(mode), name]);
    let compiled = sampledCache.get(key);
    if (!compiled) {
      compiled = compile(normalized, mode, name); sampledCache.set(key, compiled);
      if (sampledCache.size > 128) sampledCache.delete(sampledCache.keys().next().value);
    }
    return compiled;
  }
  function sample(points, x, mode = 'linear', name = 'contrast') { return cached(points, mode, name).sample(x); }
  function evaluate(points, x, mode = 'linear', name = 'contrast') { return compile(points, mode, name).exact(x); }
  function sampleMany(points, count = TABLE_SIZE, mode = 'linear', name = 'contrast') {
    const compiled = cached(points, mode, name), size = Math.max(2, Math.min(16384, Math.round(finite(count, TABLE_SIZE))));
    return Float32Array.from({ length: size }, (_, i) => compiled.sample(i / (size - 1)));
  }

  function path(points, width, height, mode = 'linear', name = 'contrast', padding) {
    width = Math.max(1, finite(width, 256)); height = Math.max(1, finite(height, 256));
    padding = Math.max(0, Math.min(Math.min(width, height) / 2, finite(padding, 0)));
    const values = sampleMany(points, TABLE_SIZE, mode, name);
    return Array.from(values, (value, index) => (index ? 'L ' : 'M ') +
      (padding + index / (values.length - 1) * (width - padding * 2)).toFixed(4) + ' ' +
      (height - padding - value * (height - padding * 2)).toFixed(4)).join(' ');
  }

  global.StudioCurves = Object.freeze({ names: NAMES.slice(), rgbNames: RGB_NAMES.slice(), tableSize: TABLE_SIZE,
    normalize, neutral, modeFor, rgbModeFor, pchipSlopes, bezierSegments, evaluateBezier, compile, createSampler, sample, sampleMany, sampleTable, evaluate, path,
    modes: ['linear', 'smooth', 'bezier'],
    semantics: 'linear; shape-preserving PCHIP; or cubic Bezier with central bounded auto-handles; shared Float32 display-preview table',
    missingMode: 'linear' });
})(typeof window !== 'undefined' ? window : globalThis);
