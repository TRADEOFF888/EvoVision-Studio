(() => {
  'use strict';
  const pages = {workspace:'工作区与外观',cards:'功能卡片',preview:'操作与预览',storage:'文件与存储',output:'处理与导出'};
  const centers = {tasks:'任务与导出',plugins:'插件管理'};
  const byId = id => document.getElementById(id);
  const button = (label, fn) => {
    const el = document.createElement('button');
    el.type = 'button'; el.textContent = label; el.onclick = fn;
    return el;
  };
  let hooks, page = '', dispose;
  function leave(resetSurface = true) {
    dispose?.(); dispose = undefined;
    page = '';
    if(resetSurface) byId('dialog').classList.remove('settings-dialog','center-dialog');
  }
  function close() { hooks?.closeModal(); }
  function row(content, label, control) {
    const line = document.createElement('div');
    line.className = 'settings-row';
    const caption = document.createElement('span'); caption.textContent = label;
    line.append(caption, control); content.append(line);
  }
  function select(content, label, key, choices) {
    const input = document.createElement('select');
    input.setAttribute('aria-label',label); input.dataset.pref = key;
    for (const [value,name] of choices) input.add(new Option(name,value));
    const stored = StudioPrefs.get(key,choices[0][0]);
    input.value = choices.some(([value]) => value === stored) ? stored : choices[0][0];
    input.onchange = () => StudioPrefs.set(key,input.value);
    row(content,label,input);
  }
  function section(content,title) {
    const group = document.createElement('section');
    group.className = 'settings-section';
    if (title) { const heading=document.createElement('h3'); heading.textContent=title; group.append(heading); }
    content.append(group); return group;
  }
  function workspace(content) {
    const group = section(content);
    const appearance = document.createElement('div'); group.append(appearance);
    hooks.renderAppearance(appearance);
    select(group,'界面字号','textSize',[['standard','标准'],['large','大']]);
    select(group,'界面动效','motion',[['system','跟随系统'],['reduce','减少动效']]);
    const layout = section(content,'编辑区');
    row(layout,'功能卡片',button('自定义功能栏',() => open('cards')));
    row(layout,'面板宽度',button('恢复默认宽度',() => { hooks.resetWidth(); feedback(layout,'面板宽度已恢复'); }));
  }
  function feedback(group, text) {
    let message = group.querySelector('[role=status]');
    if (!message) { message=document.createElement('span'); message.className='settings-feedback'; message.setAttribute('role','status'); group.append(message); }
    message.textContent=text;
  }
  function preview(content) {
    const group = section(content);
    select(group,'打开照片时','initialZoom',[['auto','自适应'],['fit','完整画面'],['height','贴合高度'],['1','100%']]);
    select(group,'滚轮放大方向','wheelDirection',[['up','向上滚动'],['down','向下滚动']]);
    const keys = section(content,'快捷键');
    const shortcuts=[['导入照片','Ctrl + O'],['撤销','Ctrl + Z'],['重做','Ctrl + Shift + Z'],['原片对比','C'],['裁切','R'],['完整画面','F'],['设置','Ctrl + ,']];
    for(const [label,key] of shortcuts) {
      const kbd=document.createElement('kbd'); kbd.textContent=key; row(keys,label,kbd);
    }
  }
  function render(content,target,tab) {
    if(target === 'workspace') return workspace(content);
    if(target === 'preview') return preview(content);
    if(target === 'cards') return StudioCards.render(content,tab);
    if(target === 'output' || target === 'storage') return StudioIO.render(content,target);
    return StudioActivity.render(content,target);
  }
  function open(target='workspace',tab) {
    if(!hooks || !Object.hasOwn({...pages,...centers},target)) return;
    const dialog=byId('dialog'), menu=byId('app-menu');
    if(menu.matches(':popover-open')) menu.hidePopover();
    const settings = Object.hasOwn(pages,target);
    const existing = page && dialog.open && settings && Object.hasOwn(pages,page);
    const changed = existing && page !== target;
    if(!existing) {
      hooks.modal(settings?'设置':centers[target], '<div class="settings-shell"><nav class="settings-nav" aria-label="设置分类"></nav><div class="settings-content"></div></div>');
      dialog.classList.add('settings-dialog');
      dialog.classList.toggle('center-dialog',!settings);
      const nav=dialog.querySelector('.settings-nav');
      nav.hidden=!settings;
      if(settings) for(const [id,name] of Object.entries(pages)) {
        const item=button(name,()=>open(id)); item.dataset.page=id;
        nav.append(item);
      }
    } else { dispose?.(); dispose=undefined; }
    page=target;
    const nav=dialog.querySelector('.settings-nav');
    for(const item of nav.children) {
      if(item.dataset.page===target) item.setAttribute('aria-current','page'); else item.removeAttribute('aria-current');
    }
    const content=dialog.querySelector('.settings-content'); content.replaceChildren(); content.scrollTop=0;
    if(settings) { const title=document.createElement('h2'); title.textContent=pages[target]; content.append(title); }
    const body=document.createElement('div'); body.className='settings-page'; content.append(body);
    const cleanup=render(body,target,tab);
    dispose=typeof cleanup==='function' ? cleanup : undefined;
    if(changed) window.StudioMotion.settle(content);
  }
  function mount(bindings) {
    hooks=bindings;
    const menu=byId('app-menu'), brand=byId('app-menu-button');
    const first=menu.querySelector('[role=menuitem]');
    function place() {
      const rect=brand.getBoundingClientRect();
      menu.style.left= Math.max(8,rect.left)+'px'; menu.style.top= (rect.bottom+5)+'px';
    }
    brand.popoverTargetElement=menu;
    menu.addEventListener('beforetoggle',e=>{if(e.newState==='open')place();});
    brand.addEventListener('keydown',e=>{if(e.key==='ArrowDown'){e.preventDefault();if(!menu.matches(':popover-open'))menu.showPopover({source:brand});first.focus();}});
    menu.addEventListener('toggle',()=>{
      const visible=menu.matches(':popover-open'); brand.setAttribute('aria-expanded',String(visible));
      if(visible) first.focus({preventScroll:true});
    });
    menu.addEventListener('click', e => { const item=e.target.closest('[data-page]'); if(item)open(item.dataset.page); });
    menu.addEventListener('keydown',e=>{
      const items=[...menu.querySelectorAll('button')], index=items.indexOf(document.activeElement);
      if(e.key==='Escape'){e.preventDefault();menu.hidePopover();brand.focus();return;}
      if(['ArrowDown','ArrowUp','Home','End'].includes(e.key)){
        e.preventDefault(); const next=e.key==='Home'?0:e.key==='End'?items.length-1:(index+(e.key==='ArrowDown'?1:-1)+items.length)%items.length; items[next].focus();
      }
    });
    byId('customize-cards').onclick=()=>open('cards',document.querySelector('.panel-tabs [aria-selected=true]')?.dataset.tab);
    document.addEventListener('studio-customize-cards',e=>open('cards',e.detail?.tab));
    byId('activity-indicator').onclick=()=>open('tasks');
    window.addEventListener('studio-task-count',e=>{
      const count=Number(e.detail?.count)||0, el=byId('activity-indicator');
      el.hidden=count<1; el.querySelector('span').textContent=String(count);
      el.setAttribute('aria-label','查看后台任务，'+count+' 项进行中');
    });
    document.addEventListener('keydown',e=>{
      if((e.ctrlKey||e.metaKey) && !e.altKey && e.key===','){e.preventDefault();if(!byId('dialog').open)open();}
    });
    window.addEventListener('message',e=>{
      if(e.origin===location.origin && e.data?.type==='studio-open-settings' &&
          e.source===byId('plugin-view-reclick')?.contentWindow && !byId('dialog').open)open();
    });
    window.chrome?.webview?.addEventListener('message',e=>{if(e.data?.type==='settings' && !byId('dialog').open)open();});
    byId('dialog').addEventListener('close',()=>{if(!byId('dialog').open)leave(false);});
    window.addEventListener('studio-preference-session-only',()=>hooks.note('本次设置仅在当前窗口生效'));
  }
  window.StudioSettings={mount, open, close, leave};
})();
