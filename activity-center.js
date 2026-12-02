/* Local task activity, frozen export attempts and installed plugin entry points. */
(function (global) {
  'use strict';
  const liveStatuses = new Set(['queued', 'running', 'cancelling']);
  const labels = {queued:'排队中', running:'处理中', cancelling:'正在取消', cancelled:'已取消',
    failed:'处理失败', interrupted:'已中断', completed:'已完成'};
  const phases = {queued:'等待处理', starting:'准备成像', analysis:'分析深度', lens:'镜头成像',
    film:'胶片冲洗', completed:'已完成', loading:'读取照片', grading:'应用编辑', encoding:'编码文件'};
  const exports = new Map();
  const listeners = new Set();
  let snapshot = {running:[], jobs:[], exports:[]};
  let failure = '', timer, fetching = false, lastCount = -1;

  async function request(url, body) {
    const response = await fetch(url, body === undefined ? {cache:'no-store'} : {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
    });
    const value = await response.json();
    if (!response.ok) throw Error(value.error || '无法读取本机任务');
    return value;
  }

  function changed() {
    const physical = new Set(snapshot.running);
    let count = 0;
    for (const task of exports.values()) {
      if (task.jobId) physical.delete(task.jobId);
      if (liveStatuses.has(task.status)) count++;
    }
    count += physical.size;
    if (count !== lastCount) {
      lastCount = count;
      global.dispatchEvent(new CustomEvent('studio-task-count', {detail:{count}}));
    }
    for (const notify of listeners) notify();
  }

  async function refresh() {
    clearTimeout(timer);
    if (fetching) return;
    fetching = true;
    try {
      const value = await request('/api/activity' + (listeners.size ? '' : '?summary=1'));
      snapshot = {...snapshot, ...value};
      failure = '';
    } catch (_) {
      failure = '本机服务暂不可用';
    } finally {
      fetching = false;
      changed();
      timer = setTimeout(refresh, listeners.size || lastCount > 0 ? 1000 : 4500);
    }
  }

  async function attempt(task) {
    if (task.running) return task.running;
    task.status = 'running'; task.message = '准备导出'; task.cancelable = true;
    task.controller = new AbortController(); task.error = ''; task.jobId = null;
    changed();
    task.running = Promise.resolve().then(async () => {
      try {
        const result = await task.execute({signal:task.controller.signal,
          stage(text, cancelable = true) {task.message = text; task.cancelable = cancelable; changed();},
          trackJob(id) {task.jobId = id; changed();},
          encoded(result) {task.result = result; changed();}
        });
        task.result = result;
        task.status = result?.cancelled ? 'cancelled' : 'completed';
        task.message = result?.cancelled ? '已取消保存' : result?.saved ? '已保存' : '已生成';
        return result;
      } catch (error) {
        task.status = error.name === 'AbortError' ? 'cancelled' : 'failed';
        task.message = task.status === 'cancelled' ? '已取消导出' : '导出失败';
        task.error = task.status === 'failed' ? error.message : '';
        throw error;
      } finally {
        task.finished = Date.now() / 1000;
        task.running = null; task.cancelable = false;
        if(task.status==='completed')task.execute=null;
        const completed=[...exports.values()].filter(item=>!liveStatuses.has(item.status));
        for(const older of completed.slice(0,Math.max(0,completed.length-30)))exports.delete(older.id);
        changed(); refresh();
      }
    });
    return task.running;
  }

  function runExport(info, execute) {
    const task = {id:'export-' + crypto.randomUUID(), name:info.name || '照片', format:info.format,
      created:Date.now()/1000, execute, kind:'export', status:'queued'};
    exports.set(task.id, task);
    return attempt(task);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function button(label, action, className = 'activity-action') {
    const node = el('button', className, label);
    node.type = 'button'; node.onclick = action;
    return node;
  }

  function renderTasks(container) {
    const root = el('section', 'activity-center');
    const filters = el('div', 'activity-filters');
    filters.setAttribute('aria-label', '筛选任务');
    const list = el('div', 'activity-list');
    const notice = el('p', 'activity-notice'); notice.setAttribute('role', 'status');
    const detail = el('section', 'activity-detail'); detail.hidden = true;
    const detailTitle = el('h3');
    const image = el('img', 'activity-result'); image.alt = '任务成像结果';
    detail.append(button('返回任务', () => {detail.hidden = true; list.hidden = false; filters.hidden = false;}), detailTitle, image);
    root.append(filters, notice, list, detail); container.replaceChildren(root);
    let filter = 'all', disposed = false, actionError = '';
    const rows = new Map();
    for (const [key, title] of [['all','全部'], ['running','进行中'], ['exports','导出']]) {
      const choice = button(title, () => {
        if(filter===key) return;
        filter=key; draw(); window.StudioMotion.settle(list);
      }, 'activity-filter');
      choice.dataset.filter = key; filters.append(choice);
    }
    function showError(error) {actionError=error.message; notice.textContent=actionError; notice.hidden=false;}
    function openResult(item) {
      if (!item.previewUrl) return;
      image.src = item.previewUrl; detailTitle.textContent = item.name;
      detail.hidden = false; list.hidden = true; filters.hidden = true;
    }
    function makeRow(item) {
      const row = el('article', 'activity-row'); row.dataset.taskId = item.id;
      const mark = el('span', 'activity-mark', item.kind === 'physical' ? 'R' : '↓'); mark.setAttribute('aria-hidden','true');
      const body = el('div', 'activity-body'), name = el('strong', 'activity-name');
      const meta = el('div', 'activity-meta'), status = el('span'), clock = el('time');
      meta.append(status, clock);
      const progress = el('progress', 'activity-progress'); progress.max = 100;
      const errors = el('details', 'activity-errors');
      const summary = el('summary', '', '查看原因'), errorText = el('p'); errors.append(summary,errorText);
      body.append(name,meta,progress,errors);
      const actions = el('div', 'activity-actions'); row.append(mark,body,actions);
      const control = {row,name,status,clock,progress,actions,errors,errorText,signature:''};
      rows.set(item.id, control); list.append(row);
      return control;
    }
    async function act(control, operation) {
      actionError='';
      for (const controlButton of control.actions.querySelectorAll('button')) controlButton.disabled = true;
      try {await operation();}
      catch (error) {showError(error);}
      finally {control.signature=''; refresh(); draw();}
    }
    function draw() {
      if (disposed) return;
      for (const choice of filters.children) choice.setAttribute('aria-pressed', String(choice.dataset.filter === filter));
      notice.textContent = failure || actionError;
      notice.hidden = !notice.textContent;
      const linkedJobs = new Set([...exports.values()].map(item=>item.jobId).filter(Boolean));
      const linkedResults = new Set([...exports.values()].map(item=>item.result?.id).filter(Boolean));
      const items = [
        ...snapshot.jobs.filter(item=>!linkedJobs.has(item.id)),
        ...snapshot.exports.filter(item=>!linkedResults.has(item.id)).map(item=>({...item, id:'saved-'+item.id,
          exportId:item.id, kind:'export', name:item.filename, status:'completed', message:item.saved?'已保存':'已生成'})),
        ...exports.values()
      ].filter(item=>filter === 'all' || (filter === 'exports' ? item.kind === 'export' : liveStatuses.has(item.status)))
        .sort((a,b)=>Number(liveStatuses.has(b.status))-Number(liveStatuses.has(a.status)) || b.created-a.created);
      const current = new Set(items.map(item=>item.id));
      for (const [id, control] of rows) if (!current.has(id)) {control.row.remove(); rows.delete(id);}
      list.querySelector('.activity-empty')?.remove();
      if (!items.length) list.append(el('p', 'activity-empty', failure ? '等待连接本机服务' : filter === 'running' ? '当前没有进行中的任务' : filter === 'exports' ? '还没有导出文件' : '还没有任务'));
      for (const [position, item] of items.entries()) {
        const control = rows.get(item.id) || makeRow(item);
        if (list.children[position] !== control.row) list.insertBefore(control.row, list.children[position] || null);
        const running = liveStatuses.has(item.status);
        const percent = Math.max(0, Math.min(100, Number(item.progress) || 0));
        control.name.textContent = item.result?.filename || item.name;
        control.name.title = control.name.textContent;
        let status = item.message || (running ? phases[item.stage] || labels[item.status] : labels[item.status]);
        if (item.purpose === 'focus-analysis') status = running ? '分析对焦深度' : '对焦深度 · ' + labels[item.status];
        else if (item.kind === 'physical') status = 'Re-Click · ' + status;
        if (running && item.kind === 'physical') status += ' · ' + Math.round(percent) + '%';
        if (item.kind === 'export' && item.format) status += ' · ' + item.format.toUpperCase();
        control.status.textContent = status;
        const timestamp = new Date((item.finished || item.created) * 1000);
        control.clock.dateTime = timestamp.toISOString();
        control.clock.textContent = new Intl.DateTimeFormat('zh-CN', {month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}).format(timestamp);
        control.clock.hidden = running;
        control.progress.hidden = !running;
        if (item.kind === 'physical') control.progress.value = percent; else control.progress.removeAttribute('value');
        control.errors.hidden = !item.error;
        control.errorText.textContent = item.error || '';
        const sameEditor = global.StudioReClick?.canRetryJob(item.id);
        const signature = [item.status,item.cancelable,item.canRetry,item.result?.id,item.exportId,item.previewUrl,sameEditor].join('|');
        if (control.signature === signature) continue;
        control.signature=signature; control.actions.replaceChildren();
        if (running && item.status !== 'cancelling') {
          const cancel = button('取消', () => act(control, async () => {
            if (item.controller) {item.controller.abort(); item.status='cancelling'; changed();}
            else await request('/api/jobs/'+item.id+'/cancel', {reason:'user'});
          }));
          cancel.disabled = item.kind === 'export' && !item.cancelable;
          control.actions.append(cancel);
        }
        if (!running && item.execute && ['failed','cancelled'].includes(item.status)) {
          control.actions.append(button('重试', () => act(control, () => attempt(item))));
        } else if (item.canRetry) {
          control.actions.append(button('重试', () => act(control, async () => {
            if (!global.StudioReClick?.retryJob(item.id)) await request('/api/activity/retry', {jobId:item.id});
          })));
        }
        if (item.previewUrl) control.actions.append(button(item.resultLabel||'查看结果', () => openResult(item)));
        const exportId=item.result?.id || item.exportId;
        if (exportId) control.actions.append(button(global.StudioIO.native?'打开文件夹':'下载文件', () => act(control, () => global.StudioIO.openExport(exportId))));
      }
    }
    const pluginChanged=()=>draw();
    global.addEventListener('studio-plugin-state',pluginChanged);
    listeners.add(draw); draw(); refresh();
    return () => {disposed=true; listeners.delete(draw); global.removeEventListener('studio-plugin-state',pluginChanged);};
  }

  function renderPlugins(container) {
    let disposed = false;
    const root = el('section', 'activity-plugins');
    const row = el('article', 'activity-plugin');
    const mark = el('span', 'activity-plugin-mark', 'R'); mark.setAttribute('aria-hidden','true');
    const body = el('div', 'activity-plugin-copy');
    const name = el('h3', '', 'Re-Click'), meta = el('p', '', '镜头与胶片');
    body.append(name,meta);
    const available = el('span', 'activity-plugin-state', '正在检查');
    row.append(mark,body,available);
    const details = el('dl', 'activity-plugin-details');
    const version = el('dd'), component = el('dd'), current = el('dd');
    details.append(el('dt','','版本'),version,el('dt','','镜头 / 胶片'),component,el('dt','','当前照片'),current);
    const notice = el('p', 'activity-notice'); notice.setAttribute('role','status'); notice.hidden=true;
    let opening=false;
    const ownsDialog = () => !disposed && root.isConnected && !!root.closest('dialog')?.open;
    const open = button('打开 Re-Click', async () => {
      if (opening) return;
      opening=true; open.disabled=true;
      try {
        const opened=await global.StudioReClick.open(ownsDialog);
        if (!ownsDialog()) return;
        if (opened) global.StudioSettings?.close();
        else {notice.textContent='请先载入照片'; notice.hidden=false;}
      } catch(error) {if(ownsDialog()){notice.textContent=error.message;notice.hidden=false;}}
      finally {opening=false;sync();}
    }, 'activity-open-plugin');
    let ready=false;
    function sync() {
      if(disposed)return;
      const state=global.StudioReClick?.getManagerState();
      current.textContent=state?.hasPhoto ? state.name : '未载入照片';
      current.title=current.textContent;
      open.disabled=opening || !ready || !state?.hasPhoto || state.busy;
      open.textContent=state?.hasInstance?'打开 Re-Click':'载入到当前照片';
    }
    root.append(row,details,notice,open);container.replaceChildren(root);
    async function check() {
      try {
        const [health,catalog]=await Promise.all([request('/api/health'),request('/api/catalog')]);
        if(disposed)return;
        ready=health.engineAvailable && health.mainRuntimeAvailable && health.filmRuntimeAvailable && health.modelAvailable !== false;
        version.textContent=health.version + ' · 内置';
        component.textContent=catalog.lenses.length+' / '+catalog.films.length;
        available.textContent=ready?'可用':'组件缺失';
        if(!ready){notice.textContent='请重新运行完整安装包';notice.hidden=false;}
      } catch(error) {
        if(disposed)return;
        available.textContent='未连接';notice.textContent=error.message;notice.hidden=false;
        notice.append(button('重新检查',()=>{notice.replaceChildren();notice.hidden=true;check();}));
      } finally {sync();}
    }
    global.addEventListener('studio-plugin-state',sync);sync();check();
    return ()=>{disposed=true;global.removeEventListener('studio-plugin-state',sync);};
  }

  global.StudioActivity={runExport,refresh,getRunningCount:()=>Math.max(0,lastCount),render:(container,section)=>section==='plugins'?renderPlugins(container):renderTasks(container)};
  global.addEventListener('studio-activity-changed',refresh);
  global.addEventListener('pagehide',()=>clearTimeout(timer));
  timer=setTimeout(refresh,500);
})(window);
