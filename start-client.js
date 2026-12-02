(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const pages = {home:'最近编辑',projects:'全部工程',tasks:'任务与导出',plugins:'插件',learn:'快捷键'};
  const paths = {
    clock:'M22 12A10 10 0 1 1 2 12a10 10 0 0 1 20 0ZM12 6v6l4 2',
    folder:'M3 7V5h6l2 2h10v12H3Z',
    activity:'M3 6h18M3 12h9m-9 6h7m4-3 3 3 5-6',
    plugins:'M4 6h6a2.5 2.5 0 1 1 5 0h4v5a2.5 2.5 0 1 0 0 5v4h-6a2.5 2.5 0 1 0-5 0H4Z',
    keyboard:'M2 5h20v14H2Zm3 4h1m2 0h1m2 0h1m2 0h1m2 0h1M5 12h1m2 0h1m2 0h1m2 0h1m2 0h1m-10 4h9',
    info:'M22 12A10 10 0 1 1 2 12a10 10 0 0 1 20 0ZM12 11v6m0-10v.1',
    workspace:'M3 4h18v16H3Zm13 0v16',
    grid:'M3 3h7v7H3Zm11 0h7v7h-7ZM3 14h7v7H3Zm11 0h7v7h-7Z',
    list:'M4 5h3v3H4Zm6 1.5h11M4 11h3v3H4Zm6 1.5h11M4 17h3v3H4Zm6 1.5h11',
    search:'M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0Zm-2 4 6 6',
    photo:'M3 4h18v16H3Zm0 13 6-6 4 4 3-3 5 5M15 8h.1',close:'m6 6 12 12M6 18 18 6'
  };
  function icon(name) {
    const node = document.createElement('i');
    node.dataset.icon = name;
    drawIcon(node);
    return node;
  }
  function drawIcon(node) {
    node.setAttribute('aria-hidden', 'true');
    node.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="'+paths[node.dataset.icon]+'"/></svg>';
  }
  document.querySelectorAll('i[data-icon]').forEach(drawIcon);
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function button(label, cls, dataKey, value) {
    const node = el('button', cls, label);
    node.dataset[dataKey] = value;
    return node;
  }
  function message(label,action) {
    const node = el('div','list-state');
    node.append(el('span','',label));
    node.setAttribute('role','status');
    if (action) node.append(action);
    return node;
  }
  function readJSON(path) {
    return fetch(path, {cache:'no-store', signal:AbortSignal.timeout(20000)}).then(response => {
      if (!response.ok) throw Error('本机服务暂时无法读取记录');
      return response.json();
    });
  }
  let page = 'home', recent = [], projectState = 'loading', projectSequence = 0, activitySequence = 0;
  let activitySignature = '', catalogState = 'idle', dispatching = false;
  let toastTimer;
  function toast(message) {
    clearTimeout(toastTimer);
    const node = byId('notice');
    node.textContent = message;
    node.hidden = false;
    toastTimer = setTimeout(() => { node.hidden = true; }, 6500);
  }
  const dates = new Intl.DateTimeFormat('zh-CN', {year:'numeric', month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit', hour12:false});
  const shortDate = new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'numeric',day:'numeric'});
  function dateLabel(timestamp) {
    const date = new Date(timestamp);
    return typeof timestamp === 'number' && Number.isFinite(date.getTime()) && timestamp > 0 ? dates.format(date) : '';
  }
  function projectCard(project) {
    const node = button('', 'project', 'open', 'project');
    node.dataset.documentId = project.id;
    const thumb = el('span', 'thumb'), caption = el('span', 'caption');
    thumb.append(icon('photo'));
    if (typeof project.thumbnailUrl === 'string') {
      let url;
      try { url = new URL(project.thumbnailUrl, location.href); } catch { /* Fall back to the photo icon. */ }
      if (url && url.origin === location.origin && ['http:', 'https:', 'blob:'].includes(url.protocol)) {
        const img = el('img');
        img.alt = ''; img.loading = 'lazy';
        img.onerror = () => thumb.replaceChildren(icon('photo'));
        img.src = url.href;
        thumb.replaceChildren(img);
      }
    }
    const name = project.name || '未命名工程';
    caption.append(el('b','',name));
    const stamp = project.lastEditedAt || project.lastOpenedAt || project.createdAt;
    if (dateLabel(stamp)) {
      const time = el('time','',shortDate.format(stamp));
      time.dateTime = new Date(stamp).toISOString();
      time.title = (project.lastEditedAt ? '编辑于 ' : project.lastOpenedAt ? '打开于 ' : '创建于 ')+dateLabel(stamp);
      caption.append(time);
    }
    node.setAttribute('aria-label',name);
    node.title = '继续编辑 · '+name;
    node.append(thumb, caption);
    node.disabled = dispatching;
    return node;
  }
  let layout = window.StudioPrefs.get('clientLayout','grid') === 'list' ? 'list' : 'grid';
  const inLibrary = () => page === 'home' || page === 'projects';
  function renderProjects() {
    const list = byId('project-list');
    document.querySelectorAll('[data-layout]').forEach(btn => btn.setAttribute('aria-pressed',String(btn.dataset.layout === layout)));
    if (projectState !== 'ready') {
      list.replaceChildren(projectState === 'error' ? message('工程读取失败',button('重试','text-button','retry','projects')) : message('正在读取工程…'));
      return;
    }
    const query = byId('project-search').value.trim().toLocaleLowerCase();
    const matches = recent.filter(row => (page === 'home' || !row.recentOnly) && row.name.toLocaleLowerCase().includes(query));
    const rows = page === 'home' && !query ? matches.slice(0,12) : matches;
    if (!rows.length) {
      list.replaceChildren(query ? message('没有匹配的工程',button('清除搜索','text-button','retry','search')) : message('暂无工程'));
      return;
    }
    const gallery = el('div',layout === 'list' ? 'project-list' : 'project-grid');
    rows.forEach(row => gallery.append(projectCard(row)));
    list.replaceChildren(gallery);
  }
  async function loadProjects() {
    const revision = ++projectSequence;
    try {
      const rows = await window.StudioHome.listProjects();
      if (revision !== projectSequence) return;
      const changed = projectState !== 'ready' || JSON.stringify(rows) !== JSON.stringify(recent);
      recent = rows; projectState = 'ready';
      if (changed && inLibrary()) renderProjects();
    } catch {
      if (revision !== projectSequence) return;
      projectState = 'error';
      if (inLibrary()) renderProjects();
    }
  }
  const jobLabels = {queued:'排队中', running:'处理中', cancelling:'正在取消', cancelled:'已取消', failed:'失败', interrupted:'已中断', completed:'已完成'};
  function activityGroup(title, records, isExport) {
    const group = el('section','activity-block');
    group.append(el('h2','',title));
    if (!records.length) {
      group.append(message(isExport ? '暂无导出记录' : '暂无处理任务'));
      return group;
    }
    const panel = el('div','activity-panel');
    records.forEach(item => {
      const row = el('div','activity-row'), copy = el('div');
      const detail = [dateLabel((item.finished || item.created)*1000)];
      const size = Number(item.width) > 0 && Number(item.height) > 0;
      if (isExport && size) detail.push(item.width+' × '+item.height);
      if (isExport && item.format) detail.push(String(item.format).toUpperCase());
      if (!isExport && item.status === 'running' && Number.isFinite(item.progress)) detail.push(Math.round(Math.max(0,Math.min(item.progress,100)))+'%');
      copy.append(el('b','', isExport ? (item.filename || '导出成片') : (item.name || '照片')), el('small','',detail.filter(Boolean).join(' · ')));
      if (!isExport && item.error) copy.append(el('small','',String(item.error)));
      const state = isExport ? (item.saved ? '已保存' : '已生成') : (jobLabels[item.status] || '状态未知');
      row.append(copy, el('span',item.status === 'failed' || item.status === 'interrupted' ? 'state failed' : 'state',state));
      panel.append(row);
    });
    group.append(panel);
    return group;
  }
  async function loadActivity() {
    const revision = ++activitySequence;
    const list = byId('activity-list');
    if (!list.childElementCount) list.append(message('正在读取活动…'));
    try {
      const data = await readJSON('/api/activity');
      if (page !== 'tasks' || revision !== activitySequence) return;
      const signature = JSON.stringify([data.jobs, data.exports]);
      if (signature !== activitySignature) {
        list.replaceChildren(activityGroup('处理任务',data.jobs,false),activityGroup('导出成片',data.exports,true));
        activitySignature = signature;
      }
    } catch {
      if (page !== 'tasks' || revision !== activitySequence) return;
      activitySignature = '';
      if (!list.querySelector('[data-retry]')) list.replaceChildren(message('活动记录读取失败',button('重试','text-button','retry','tasks')));
    }
  }
  async function loadCatalog() {
    if (catalogState === 'loading' || catalogState === 'ready') return;
    catalogState = 'loading';
    const node = byId('catalog-info');
    node.textContent = '正在读取本机镜头与胶片目录…';
    try {
      const data = await readJSON('/api/catalog');
      node.textContent = data.lenses.length+' 个镜头  ·  '+data.films.length+' 种胶片';
      catalogState = 'ready';
    } catch {
      node.replaceChildren(document.createTextNode('本机目录暂时无法读取。 '), button('重新读取','text-button','retry','plugins'));
      catalogState = 'error';
    }
  }
  function navigate(next, moveFocus = false) {
    if (!Object.hasOwn(pages,next)) next = 'home';
    const changed = page !== next;
    page = next;
    const section = inLibrary() ? 'library' : page;
    document.querySelectorAll('.client-page').forEach(node => {node.hidden = node.id !== section;});
    document.querySelectorAll('[data-page]').forEach(btn => {
      if (btn.dataset.page === next) btn.setAttribute('aria-current','page');
      else btn.removeAttribute('aria-current');
    });
    document.title = pages[next]+' · EvoVision Studio';
    if (inLibrary()) {
      byId('library-title').textContent = pages[next];
      byId('project-search').value = '';
      renderProjects(); loadProjects();
    }
    if (next === 'tasks') loadActivity();
    if (next === 'plugins') loadCatalog();
    byId('main-pane').scrollTop = 0;
    if (changed) window.StudioMotion.settle(byId(section));
    if (moveFocus) byId(section).querySelector('h1').focus({preventScroll:true});
  }
  async function openEditor(action, id) {
    if (dispatching) return;
    dispatching = true;
    document.querySelectorAll('[data-open]').forEach(node => { node.disabled = true; });
    clearTimeout(toastTimer); byId('notice').hidden = true;
    try {
      const api = window.StudioHome;
      if (!api) throw Error('无法连接到编辑器，请重新打开工作台。');
      if (action === 'project') await api.openProject(id);
      else if (action === 'new') await api.open({action:'new'});
      else throw Error('无法识别工作台操作');
      if (inLibrary()) await loadProjects();
    } catch (error) {
      toast(error?.message || '无法打开编辑器，请重试。');
    } finally {
      dispatching = false;
      document.querySelectorAll('[data-open]').forEach(node => { node.disabled = false; });
    }
  }
  document.addEventListener('click', event => {
    const node = event.target.closest('button');
    if (!node || node.disabled) return;
    const {page:next, layout:targetLayout, dialog, open, documentId, retry} = node.dataset;
    if (next) navigate(next,true);
    else if (targetLayout) {
      if (layout === targetLayout) return;
      layout = targetLayout; window.StudioPrefs.set('clientLayout',layout); renderProjects();
      window.StudioMotion.settle(byId('project-list'));
    } else if (dialog === 'about') byId('about').showModal();
    else if (open) openEditor(open,documentId);
    else if (retry === 'projects') loadProjects();
    else if (retry === 'tasks') loadActivity();
    else if (retry === 'plugins') loadCatalog();
    else if (retry === 'search') { byId('project-search').value = ''; renderProjects(); byId('project-search').focus(); }
    else if (node.id === 'close-dialog') byId('about').close();
  });
  byId('project-search').addEventListener('input',renderProjects);
  function refresh() {
    if (document.hidden) return;
    if (inLibrary()) loadProjects();
    if (page === 'tasks') loadActivity();
  }
  let fontKey = '', appearanceSequence = 0;
  const localFonts = window.StudioFont.detectSystem();
  async function syncAppearance() {
    const revision = ++appearanceSequence;
    try {
      const {theme,files} = await window.StudioHome.appearance();
      await localFonts;
      if (revision !== appearanceSequence) return;
      document.documentElement.dataset.theme = ['midnight','steel','coffee'].includes(theme) ? theme : 'midnight';
      if (!files?.length) return;
      const key = JSON.stringify(files.map(file => [file.name,file.size,file.lastModified]));
      if (key !== fontKey) { await window.StudioFont.loadFiles(files); fontKey = key; }
    } catch { /* Native and system fonts remain available when preferences are unreadable. */ }
  }
  window.addEventListener('focus',() => { refresh(); syncAppearance(); });
  syncAppearance();
  document.addEventListener('visibilitychange',refresh);
  let indexTimer;
  window.addEventListener('studio-home-projects-changed',() => {
    clearTimeout(indexTimer);
    indexTimer = setTimeout(() => {
      if (!document.hidden && inLibrary()) loadProjects();
    },250);
  });
  setInterval(() => { if (!document.hidden && page === 'tasks') loadActivity(); },5000);
  readJSON('/api/health').then(data => {
    byId('studio-version').textContent = data.version || '—';
    byId('client-version').textContent = data.workspaceVersion || '—';
  }).catch(() => {});
  navigate('home');
})();
