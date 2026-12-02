/* Native file destinations and preferences used by the actual processing pipeline. */
(() => {
  'use strict';
  const native = window.chrome?.webview;
  const pending = new Map();
  let desktop = {exportFolder:'', dataRoot:''};
  const formats = [
    ['tiff32', 'TIFF · 32 位浮点'], ['exr', 'OpenEXR · 32 位浮点'],
    ['tiff16', 'TIFF · 16 位'], ['png16', 'PNG · 16 位'], ['png8', 'PNG · 8 位']
  ];
  native?.addEventListener('message', event => {
    if (event.data?.type !== 'io-response') return;
    const request = pending.get(event.data.requestId);
    if (!request) return;
    pending.delete(event.data.requestId);
    event.data.ok ? request.resolve(event.data.result) : request.reject(Error(event.data.error || '文件操作失败'));
  });
  function command(action, args = {}) {
    if (!native) return Promise.reject(Error('请在 EvoVision 桌面客户端中操作。'));
    return new Promise((resolve, reject) => {
      const requestId = crypto.randomUUID();
      pending.set(requestId, {resolve, reject});
      native.postMessage({type:'io-request', requestId, action, ...args});
    });
  }
  async function preferences() {
    if (native) desktop = await command('preferences');
    return {...desktop};
  }
  async function get(url, body) {
    const response = await fetch(url, body ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {cache:'no-store'});
    const data = await response.json();
    if (!response.ok) throw Error(data.error || '本机服务未响应');
    return data;
  }
  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  function row(parent, title, content) {
    const node = el('div', '', 'io-setting-row');
    node.append(el('span', title), content);
    parent.append(node);
    return node;
  }
  function button(text, action) {
    const node = el('button', text, 'io-setting-action'); node.type = 'button';
    node.onclick = action; return node;
  }
  function size(bytes) {
    if (bytes < 1024 * 1024) return Math.round(bytes / 1024) + ' KB';
    if (bytes < 1024 ** 3) return (bytes / 1024 ** 2).toFixed(1) + ' MB';
    return (bytes / 1024 ** 3).toFixed(2) + ' GB';
  }
  function select(options, value, label, changed) {
    const node = el('select'); node.setAttribute('aria-label', label);
    for (const [key, name] of options) {const option = el('option', name); option.value = key; node.append(option);}
    node.value = value; node.onchange = () => changed(node.value); return node;
  }
  async function render(parent, section) {
    parent.replaceChildren();
    const content = el('div', '', 'io-settings');
    const status = el('p', '', 'io-setting-status'); status.setAttribute('role', 'status'); status.hidden = true;
    parent.append(content, status);
    const fail = error => {status.textContent = error.message; status.hidden = false;};
    const run = async task => {status.hidden = true; try {await task();} catch (error) {fail(error);}};
    if (section === 'output') {
      content.append(el('h3', '处理设备'));
      const device = select([['auto','自动'],['cpu','仅 CPU'],['cuda','镜头使用 NVIDIA CUDA']], window.StudioPrefs.get('processingDevice','auto'), 'ReClick 处理设备', value => window.StudioPrefs.set('processingDevice',value));
      row(content, 'ReClick 计算', device);
      const capability = el('span', '检测中', 'io-setting-value'); row(content, '镜头加速能力', capability);
      const film = el('span', '检测中', 'io-setting-value'); row(content, '胶片加速能力', film);
      get('/api/processing').then(info => {
        capability.textContent = info.cudaAvailable ? info.device + ' · CUDA' : info.opticsOpenCL ? info.opticsOpenCL + ' · OpenCL' : 'CPU';
        film.textContent = info.film?.available ? info.film.device + ' · OpenCL' : 'CPU';
        device.querySelector('[value="cuda"]').disabled = !info.cudaAvailable;
      }).catch(error => {capability.textContent = film.textContent = '检测失败';fail(error);});
      content.append(el('h3', '导出默认值'));
      row(content, '文件格式', select(formats, window.StudioPrefs.get('exportFormat','tiff32'), '默认导出格式', value => window.StudioPrefs.set('exportFormat',value)));
      const location = el('div', '', 'io-folder-choice');
      const path = el('span', native ? '读取中' : '由浏览器保存', 'io-folder-path');
      const controls = el('div', '', 'io-setting-buttons'); location.append(path, controls);
      row(content, '保存位置', location);
      if (native) {
        const update = async () => {
          const prefs = await preferences(); path.textContent = prefs.exportFolder || '每次选择'; path.title = prefs.exportFolder;
          ask.disabled = open.disabled = !prefs.exportFolder;
        };
        const choose = button('选择文件夹', () => run(async () => {await command('choose-export-folder');await update();}));
        const ask = button('每次选择', () => run(async () => {await command('ask-export-folder');await update();}));
        const open = button('打开', () => run(() => command('open-export-folder')));
        controls.append(choose, ask, open); await run(update);
      }
    } else {
      content.append(el('h3', '本地照片库'));
      const location = el('div', '', 'io-folder-choice'); const path = el('span','读取中','io-folder-path');location.append(path);
      if (native) location.append(button('打开文件夹', () => run(() => command('open-library'))));
      row(content, '存储位置', location);
      const amounts = el('div', '', 'io-storage-amounts'); content.append(amounts);
      const controls = el('div', '', 'io-cache-controls'); content.append(controls);
      const refresh = async () => {
        const data = await get('/api/storage');
        if (!content.isConnected) return;
        path.textContent = data.dataRoot; path.title = data.dataRoot; amounts.replaceChildren(); controls.replaceChildren();
        const labels = {originals:'原片',working:'工作图像',history:'历史结果',previews:'预览',exports:'导出副本',cache:'缓存与深度',other:'运行文件'};
        for (const [key,label] of Object.entries(labels)) row(amounts,label,el('span',size(data.bytes[key]),'io-setting-value'));
        const clear = button('清理 '+size(data.clearableBytes)+' 缓存', () => {
          const confirm = button('确认清理', () => run(async () => {
            confirm.disabled = true;
            try {
              const reply = await get('/api/storage/clear-cache',{scope:'render-cache'});
              await refresh();status.textContent = '已清理 '+size(reply.removedBytes);status.hidden = false;
            } finally {confirm.disabled = false;}
          }));
          const cancel = button('取消', () => {controls.replaceChildren(clear);});
          controls.replaceChildren(confirm, cancel);confirm.focus();
        });
        clear.disabled = data.busy || !data.clearableBytes;
        clear.title = data.busy ? '成像任务结束后可清理' : '清理可重新计算的镜头和胶片缓存';
        controls.append(clear);
      };
      await run(refresh);
    }
  }
  async function deliver(result, destination='ask') {
    if (native) {
      const delivered = await command('save-export', {exportId:result.id, destination});
      return {...result, ...delivered};
    }
    const link = document.createElement('a');link.href=result.downloadUrl;link.download=result.filename;link.click();
    return result;
  }
  async function openExport(id) {
    if (native) return command('reveal-export', {exportId:id});
    const link = document.createElement('a');link.href='/api/exports/'+encodeURIComponent(id)+'/download';link.download='';link.click();
  }
  window.StudioIO = {render, preferences, deliver, openExport, native:!!native, formats};
})();
