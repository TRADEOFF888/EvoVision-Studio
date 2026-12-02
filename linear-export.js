/* Full-resolution grading and encoding run in an isolated worker, never on the UI thread. */
(function (global) {
  'use strict';
  const scriptURL = document.currentScript?.src || global.location.href;
  const workerURL = new URL('export-worker.js', scriptURL).href;
  const formats = new Set(['tiff16', 'tiff32', 'exr', 'png16', 'png8', 'npy']);
  function save(options = {}) {
    const { descriptor, state = {}, format = 'tiff16', filename = 'EvoVision', revision = 0, signal, onProgress } = options;
    if (!descriptor?.pixelsUrl || !Number.isInteger(descriptor.width) || !Number.isInteger(descriptor.height)) return Promise.reject(new TypeError('导出需要完整的线性源描述符。'));
    if (!formats.has(format)) return Promise.reject(new TypeError('不支持的导出格式。'));
    if (signal?.aborted) return Promise.reject(new DOMException('导出已取消。', 'AbortError'));
    return new Promise((resolve, reject) => {
      const worker = new Worker(workerURL); let settled = false;
      function finish(error, result) { if (settled) return; settled = true; worker.terminate(); signal?.removeEventListener('abort', abort); error ? reject(error) : resolve(result); }
      function abort() { finish(new DOMException('导出已取消。', 'AbortError')); }
      signal?.addEventListener('abort', abort, { once: true });
      worker.onmessage = ({ data }) => {
        if (data?.type === 'progress') {
          if (settled) return;
          const committing = data.phase === 'encoding';
          if (committing) signal?.removeEventListener('abort', abort);
          try { onProgress?.({...data, cancelable: !committing}); } catch (_) {}
          if (committing) worker.postMessage({type: 'encode'});
        }
        else if (data?.type === 'result') finish(null, data.result);
        else if (data?.type === 'error') finish(new Error(data.message || '完整精度导出失败。'));
      };
      worker.onerror = event => { event.preventDefault(); finish(new Error(event.message || '无法启动完整精度导出。')); };
      worker.onmessageerror = () => finish(new Error('无法读取导出工作线程结果。'));
      try { worker.postMessage({ descriptor, state, format, filename: String(filename), revision }); }
      catch (error) { finish(error); }
    });
  }
  global.StudioExport = { save, formats: Object.freeze(Array.from(formats)) };
})(window);
