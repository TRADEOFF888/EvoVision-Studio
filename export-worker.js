/* Classic dedicated worker. Imports actual shared curve/grade/crop code, no DOM or preview decode. */
'use strict';
self.window = self;
importScripts('curves.js', 'renderer.js', 'host-ui.js', 'linear-grade.js');
self.onmessage = async ({ data: request }) => {
  try {
    const { descriptor, state = {}, format, filename, revision } = request;
    const progress = phase => self.postMessage({ type: 'progress', phase });
    progress('loading');
    const source = await StudioLinear.load(descriptor, Infinity, { canvas: false });
    const frame = StudioLinear.crop(source, state.geometry?.crop, { canvas: false });
    progress('grading');
    // Source and rectangular slicing stay byte-exact when all photometric edits are neutral.
    const neutral = StudioLinear.isNeutral(state, source.stats);
    const pixels = neutral ? frame.data : StudioRenderer.gradeLinear(frame.data, frame.width, frame.height, state, source.stats);
    StudioLinear.validate(pixels);
    // The host must close cancellation before any pixels can reach the encoder.
    await new Promise(resolve => {
      self.onmessage = ({data}) => {
        if (data?.type === 'encode') { self.onmessage = null; resolve(); }
      };
      progress('encoding');
    });
    const params = new URLSearchParams({ width: String(frame.width), height: String(frame.height), format, filename,
      sourceId: String(descriptor.id || descriptor.imageId || ''), revision: String(revision ?? 0) });
    const response = await fetch('/api/exports/pixels?' + params, { method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/octet-stream' }, body: StudioLinear.littleEndianBytes(pixels) });
    if (!response.ok) throw await StudioLinear.errorResponse(response, '编码导出失败');
    const result = await response.json();
    if (!result || typeof result.downloadUrl !== 'string') throw new Error('本地服务未返回有效的导出文件。');
    StudioLinear.sameOriginURL(result.downloadUrl);
    self.postMessage({ type: 'result', result: { ...result, sourceRevision: revision, hostNeutral: neutral, sourceWidth: descriptor.width, sourceHeight: descriptor.height, matchingStatsScope: source.statsScope } });
  } catch (error) { self.postMessage({ type: 'error', message: String(error?.message || error).slice(0, 1600) }); }
};
