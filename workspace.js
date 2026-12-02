(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const clone = (value) => JSON.parse(JSON.stringify(value));
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, x => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]));
  const glyphs = {
    info:'<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5m0-9v.15"/>',
    reset:'<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8M3 3v5h5"/>',
    plugin:'<path d="M8 3v4m8-4v4M6 7h12v3a6 6 0 0 1-12 0zM12 16v5"/>',
    image:'<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="9" r="1.5"/><path d="m4 17 5-5 3 3 3-4 5 6"/>',
    down:'<path d="m6 9 6 6 6-6"/>',undo:'<path d="M9 5 4 10l5 5M4 10h9a6 6 0 0 1 6 6v2"/>',redo:'<path d="m15 5 5 5-5 5m5-5h-9a6 6 0 0 0-6 6v2"/>',
    history:'<path d="M3 5v5h5M3.5 10a9 9 0 1 1 .7 6"/><path d="M12 7v5l3.5 2"/>',
    folder:'<path d="M3 8V5h6l2 2h9v3M2 10h20l-3 9H4z"/>',
    export:'<path d="M12 3v11m-4-4 4 4 4-4M4 15v5h16v-5"/>',
    frame:'<path d="M9 3H3v6m12-6h6v6M3 15v6h6m12-6v6h-6"/><rect x="7" y="7" width="10" height="10" rx="1"/>',
    zoom:'<circle cx="10" cy="10" r="6.5"/><path d="m15 15 5 5"/>',
    compare:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M12 4v16m-7-2 5-5m-5 1 5-5" />',
    layers:'<path d="m12 3 9 5-9 5-9-5zM3 12l9 5 9-5M3 16l9 5 9-5"/>',
    swatch:'<rect x="3" y="5" width="6" height="15" rx="2"/><path d="m10 7 4-3 4 4-8 9m4-5h6v7H9"/><path d="M6 17h.01"/>',
    hist:'<path d="M3 19h18M5 17v-3l2-2v3l3-8 3 6 2-9 3 11 2 1"/>',
    sliders:'<path d="M4 7h5m4 0h7M4 16h9m4 0h3"/><circle cx="11" cy="7" r="2"/><circle cx="15" cy="16" r="2"/>',
    wheel:'<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3"/><path d="M12 3v6m8 8-5-3M4 17l5-3"/>',
    spark:'<path d="m11 3 2.1 6.2L19 11l-5.9 2-2.1 6-2-6-6-2 6-1.8zM19 2v4m-2-2h4"/>',
    close:'<path d="m6 6 12 12M18 6 6 18"/>',plus:'<path d="M12 5v14M5 12h14"/>',
    check:'<path d="m4 12 5 5L20 6"/>', clock:'<circle cx="12" cy="12" r="9"/><path d="M12 6v6l3 2"/>'
  };
  function icons(root=document) {
    for (const node of root.querySelectorAll('i[data-icon]:empty')) node.innerHTML='<svg aria-hidden="true" viewBox="0 0 24 24">'+(glyphs[node.dataset.icon] || '')+'</svg>';
  }
  const ico = k => '<i data-icon="'+k+'"></i>';
  const blades=Array.from({length:6},(_,i)=>'<path d="M23.4 5.2 16 9.5l5.63 3.25" transform="rotate('+i*60+' 16 16)"/>').join('');
  document.querySelector('.brand-mark').innerHTML='<svg viewBox="0 0 32 32" aria-hidden="true"><g fill="none" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round"><circle cx="16" cy="16" r="13.1"/>'+blades+'</g></svg>';
  icons();
  const pluginDock=$('plugin-dock'), pluginToggle=$('plugin-toggle'), pluginTray=$('plugin-tray');
  function showPlugins(open,restoreFocus=false){
    pluginTray.hidden=!open;
    pluginToggle.setAttribute('aria-expanded',String(open));
    pluginToggle.setAttribute('aria-label',open?'收起插件':'展开插件');
    if(open)$('plugin-close').focus({preventScroll:true});
    else if(restoreFocus)pluginToggle.focus({preventScroll:true});
  }
  pluginToggle.onclick=()=>showPlugins(pluginTray.hidden);
  $('plugin-close').onclick=()=>showPlugins(false,true);
  document.addEventListener('pointerdown',e=>{if(!pluginTray.hidden&&!pluginDock.contains(e.target))showPlugins(false);});
  document.addEventListener('focusin',e=>{if(!pluginTray.hidden&&!pluginDock.contains(e.target))showPlugins(false);});
  document.addEventListener('keydown',e=>{
    if(e.key==='Escape'&&!pluginTray.hidden){e.preventDefault();showPlugins(false,true);}
  });
  const docMap = new Map();
  let current = null, sources = null, state = window.StudioPanel.defaults(), transaction = null, raf = 0;
  let trialCard = null;
  let activeFrame=null, renderedFrame=null, renderedCropKey='', focusPick=null;
  let switchSeq=0, busy=false, db=null;
  let flashTimer=0, dialogEpoch=0, exportOpenRequest=0;
  let picker = null, picking = false, fastGesture=false;
  const pic=$('picture'), frame=$('photo-frame');
  function setPhotoAvailable(available){
    frame.hidden=!available;
    for(const id of ['zoom','history','export','compare','crop','color-info','presets','rack-open'])$(id).disabled=!available;
  }
  setPhotoAvailable(false);
  const ctx2=(c,read=false)=>c.getContext('2d', {willReadFrequently:read,colorSpace:'srgb'});
  const canvas=(w,h)=>{const c=document.createElement('canvas');c.width=w;c.height=h;return c;};
  const clamp=(x,min,max)=>Math.max(min,Math.min(max,x));
  function note(msg) {
    $('flash').textContent=msg;$('flash').hidden=false;
    clearTimeout(flashTimer);flashTimer=setTimeout(()=>$('flash').hidden=true,2700);
  }
  function modal(title,html) {
    endPick();
    dialogEpoch++;
    window.StudioSettings?.leave();
    $('dialog-title').textContent=title;$('dialog-body').innerHTML=html;icons($('dialog-body'));
    if(!$('dialog').open)$('dialog').showModal();
  }
  function closeModal(){dialogEpoch++;if($('dialog').open)$('dialog').close();}
  $('dialog').addEventListener('cancel',()=>{dialogEpoch++;});
  $('dialog').querySelector('[data-close]').onclick=closeModal;
  $('dialog').addEventListener('click',ev=>{if(ev.target===$('dialog')){const r=$('dialog').getBoundingClientRect();if(ev.clientX<r.left||ev.clientX>r.right||ev.clientY<r.top||ev.clientY>r.bottom)closeModal();}});
  function row(icon,title,detail,attrs='',tail='') {
    return '<button class="dialog-row" '+attrs+'>'+ico(icon)+'<span><strong>'+esc(title)+'</strong>'+(detail?'<small>'+esc(detail)+'</small>':'')+'</span>'+(tail?'<span class="tail">'+esc(tail)+'</span>':'')+'</button>';
  }
  function rows(html){return '<div class="dialog-list">'+html+'</div>';}
  const themes=[
    {id:'midnight',name:'午夜深蓝',colors:['#162e49','#304f73','#a5c4e3']},
    {id:'coffee',name:'蓝调咖啡',colors:['#47382f','#263f5a','#dab596']},
    {id:'steel',name:'海军钢青',colors:['#18394a','#305968','#a0d1d0']}
  ];
  function setTheme(id){
    const theme=themes.find(t=>t.id===id)||themes[0];
    document.documentElement.dataset.theme=theme.id;
    for(const b of document.querySelectorAll('[data-theme-id]'))b.setAttribute('aria-pressed',String(b.dataset.themeId===theme.id));
  }
  async function writePreference(key,value){
    if(!db)throw Error('仅本次会话');
    return new Promise((resolve,reject)=>{
      const tx=db.transaction('preferences','readwrite');
      tx.objectStore('preferences').put(value,key);
      tx.oncomplete=resolve;tx.onabort=tx.onerror=()=>reject(tx.error);
    });
  }
  function renderAppearance(container){
    container.innerHTML='<div class="settings-row"><span>界面配色</span><select id="theme-picker" aria-label="界面配色">'+themes.map(t=>'<option value="'+t.id+'">'+t.name+'</option>').join('')+'</select></div>'+
      '<div class="settings-row"><span>界面字体</span><span class="settings-font"><span id="font-status" role="status"></span><button class="secondary" id="pick-font">载入字体</button></span></div><input id="font-input" type="file" hidden multiple accept=".ttc,.ttf,.otf">';
    const status=$('font-status'),input=$('font-input'),pick=$('pick-font');
    status.textContent=window.StudioFont.status().replace('Re-Click 默认字体 · ','');
    status.title=window.StudioFont.status();
    const themePicker=$('theme-picker');
    themePicker.value=document.documentElement.dataset.theme||themes[0].id;
    themePicker.onchange=()=>{
      setTheme(themePicker.value);writePreference('theme',themePicker.value).catch(()=>note('配色已用于本次会话'));
    };
    pick.onclick=()=>input.click();
    input.onchange=async()=>{
      const files=[...input.files];if(!files.length)return;
      pick.disabled=true;status.textContent='正在读取字体…';
      try{
        await window.StudioFont.loadFiles(files);
        status.textContent=window.StudioFont.status().replace('Re-Click 默认字体 · ','');
        status.title=window.StudioFont.status();
        try{await writePreference('typefaces',files);}catch{status.textContent+=' · 仅本次会话';}
      }catch(error){status.textContent='未能载入字体。'+(error.message==='请选择同一字体家族的字重文件。'?error.message:'请选择有效的 TTC、TTF 或 OTF 文件。');}
      finally{pick.disabled=false;input.value='';}
    };
  };
  for(const b of document.querySelectorAll('[data-overview]'))b.onclick=()=>{
    const hist=b.dataset.overview==='hist';
    const openingLooks=!hist && $('look-room').hidden;
    $('hist-room').hidden=!hist;$('look-room').hidden=hist;$('channel-picker').hidden=!hist;
    for(const other of document.querySelectorAll('[data-overview]'))other.setAttribute('aria-pressed',String(b===other));
    if(hist&&sources)drawHistogram();else if(sources)overview.sync(state);
    if(openingLooks)window.StudioMotion?.settle($('look-room'));
  };
  function markRow(selector){const n=$('dialog-body').querySelector(selector);if(n)n.classList.add('active');}
  let saveStatus='本地文档';
  function savedMessage(text){
    if(saveStatus!==text&&text==='仅本次会话')note('当前照片仅保存在本次会话');
    saveStatus=text;
    $('color-info').title='照片与色彩信息 · '+text;
    const field=$('document-save-state');if(field)field.textContent=text;
  }
  async function openDB() {
    if(!window.indexedDB)return null;
    return new Promise(resolve=>{
      const req=indexedDB.open('EvoVision-Editor-Preview-6',1);
      req.onupgradeneeded=()=>{req.result.createObjectStore('documents',{keyPath:'id'});req.result.createObjectStore('preferences');};
      req.onsuccess=()=>resolve(req.result);req.onerror=()=>resolve(null);req.onblocked=()=>resolve(null);
    });
  }
  async function dbRequest(store,method,...args) {
    if(!db)return null;
    return new Promise((resolve,reject)=>{const req=db.transaction(store).objectStore(store)[method](...args);req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);});
  }
  function dbRead(store,method,...args) {
    return dbRequest(store,method,...args).catch(()=>null);
  }
  function persist(doc) {
    if(!db){savedMessage('仅本次会话');return;}
    try{
      const tx=db.transaction(['documents','preferences'],'readwrite');
      tx.objectStore('documents').put(doc);tx.objectStore('preferences').put(doc.id,'last');
      savedMessage('保存中');
      tx.oncomplete=()=>{if(doc===current)savedMessage('已存本机');window.StudioHome?.projectsChanged();};
      tx.onerror=tx.onabort=()=>{if(doc===current)savedMessage('仅本次会话');};
    }catch{savedMessage('仅本次会话');}
  }
  async function importPreviousLibrary(){
    if(!db || !indexedDB.databases || await dbRead('documents','count'))return;
    const databases=await indexedDB.databases();
    const oldName=['EvoVision-Editor-Preview-5','EvoVision-Editor-Preview-4','EvoVision-Editor-Preview-3','EvoVision-Editor-Preview-2'].find(name=>databases.some(d=>d.name===name));
    if(!oldName)return;
    const old=await new Promise((resolve,reject)=>{
      const req=indexedDB.open(oldName);
      req.onupgradeneeded=()=>req.transaction.abort();
      req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);
    });
    try{
      const snapshot=old.transaction(['documents','preferences'],'readonly');
      const read=(store,method,...args)=>new Promise((resolve,reject)=>{
        const req=snapshot.objectStore(store)[method](...args);
        req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);
      });
      const [documents,keys,values]=await Promise.all([read('documents','getAll'),read('preferences','getAllKeys'),read('preferences','getAll')]);
      await new Promise((resolve,reject)=>{
        const tx=db.transaction(['documents','preferences'],'readwrite');
        const docs=tx.objectStore('documents'),prefs=tx.objectStore('preferences');
        const check=docs.count();check.onsuccess=()=>{
          if(check.result)return;
          for(const doc of documents)docs.add(doc);
          keys.forEach((key,i)=>prefs.put(values[i],key));
        };
        tx.oncomplete=resolve;tx.onabort=tx.onerror=()=>reject(tx.error);
      });
    }finally{old.close();}
  }
  function newDoc(id,name,sample,blob=null) {
    const initial=window.StudioPanel.defaults();initial.photoId=id;
    return {id,name,blob,sample,createdAt:Date.now(),at:0,steps:[{label:'打开照片',state:initial}]};
  }
  function begin(fast=true){
    if(!current||busy||transaction)return;
    transaction=clone(state);fastGesture=fast;
    if(fast)window.StudioRenderer.setInteractive?.(true);
  }
  function stopFast(){
    if(fastGesture){fastGesture=false;window.StudioRenderer.setInteractive?.(false);}
  }
  function update(mutator){
    if(busy)return;
    mutator(state);
    if(current)schedule();
  }
  function commit(label) {
    if(!current||!transaction)return;
    const changed=JSON.stringify(transaction)!==JSON.stringify(state);transaction=null;stopFast();
    if(!changed)return;
    current.steps.splice(current.at+1);current.steps.push({label,state:clone(state)});current.at=current.steps.length-1;
    current.lastEditedAt=Date.now();
    window.StudioPanel.sync(state);syncChrome();persist(current);
  }
  function action(label,mutator){if(busy)return;begin(false);update(mutator);commit(label);}
  function jump(at){
    if(busy||!current||at<0||at>=current.steps.length)return;
    if(at!==current.at)current.lastEditedAt=Date.now();
    window.StudioPanel.cancelReferenceLoad();
    endPick();transaction=null;stopFast();current.at=at;state=clone(current.steps[at].state);window.StudioPanel.sync(state);
    schedule();syncChrome();persist(current);
  }
  let curvePreview=null;
  function endCurvePreview(){
    if(curvePreview){curvePreview=null;schedule();}
  }
  function previewWithoutCurve(group,key){
    const neutral=window.StudioPanel.defaults()[group]?.[key];
    if(!current || busy || !['curves','rgbCurves'].includes(group) || !Array.isArray(neutral)) return ()=>{};
    const session={doc:current,group,key,neutral};
    curvePreview=session;schedule();
    return ()=>{if(curvePreview===session)endCurvePreview();};
  }
  window.addEventListener('blur',endCurvePreview);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)endCurvePreview();});
  const api={getState:()=>state,hasPhoto:()=>!!current,getImageInfo:()=>current?.image,begin,update,commit,action,pickCenter,previewWithoutCurve,getRGBDistribution:options=>window.StudioRenderer.getRGBDistribution(options)};
  // Before a photo is opened each card owns a disposable set of controls.
  // Real documents continue to share one edit state across all cards.
  function enterTrialCard(next){
    if(current || trialCard===next)return;
    if(trialCard){
      const field=document.activeElement;
      if(field?.matches('input[type=number]') && trialCard.contains(field))field.blur();
      StudioPanel.cancelReferenceLoad();
      state=StudioPanel.defaults();
      StudioPanel.sync(state);
    }
    trialCard=next;
  }
  const editPanel=$('edit-panel');
  for(const type of ['pointerdown','focusin','click']){
    editPanel.addEventListener(type,event=>{
      const card=event.target.closest('[data-tool-card]');
      if(card)enterTrialCard(card);
    },true);
  }
  function schedule(){if(!raf)raf=requestAnimationFrame(()=>{raf=0;renderNow();});}
  function renderNow(){
    if(!sources||!current||busy)return;
    let displayed=state;
    if(curvePreview?.doc===current){
      const {group,key,neutral}=curvePreview;
      displayed={...state,[group]:{...state[group],[key]:neutral}};
    }
    window.StudioRenderer.render(displayed);
    const view=host.getViewInfo();
    if(view.cropping)renderCropPreview($('crop-preview'),view.crop);
    detail.sync(view,activeFrame,sources.original,renderedFrame,displayed);
    drawHistogram();
  }
  function drawHistogram(){
    if(!$('hist-room').hidden)host.drawHistogram(pic,histChannel);
  }
  let histChannel='rgb';
  for(const item of document.querySelectorAll('[data-channel]')){
    item.onclick=()=>{
      histChannel=item.dataset.channel;
      for(const peer of document.querySelectorAll('[data-channel]')) peer.setAttribute('aria-pressed',peer===item);
      if(sources)drawHistogram();
    };
  }
  let cropPreview=null,cropPaintTimer=0;
  function endCropPreview(){
    clearTimeout(cropPaintTimer);cropPreview?.renderer?.destroy();cropPreview=null;
  }
  function gradeCropFrame(input){
    if(!cropPreview.renderer){
      cropPreview.scratch=canvas(1,1);cropPreview.renderer=StudioRenderer.create();cropPreview.renderer.init(cropPreview.scratch);
    }
    cropPreview.renderer.setSource(input.canvas,input.data,input.stats);cropPreview.renderer.render(state);
    return cropPreview.scratch;
  }
  function renderCropPreview(target,draft){
    if(!state || !activeFrame || !draft)return;
    const input=activeFrame, rect=StudioLinear.cropBounds(draft,input.width,input.height);
    if(!cropPreview || cropPreview.input!==input || cropPreview.state!==state){
      endCropPreview();
      const full=canvas(input.width,input.height);
      cropPreview={input,state,full,renderer:null,lastKey:''};
      if(!state.geometry?.crop){StudioRenderer.render(state);full.getContext('2d').drawImage(pic,0,0);}
      else full.getContext('2d').drawImage(gradeCropFrame(input),0,0);
    }
    const key=[rect.x,rect.y,rect.width,rect.height].join('/');
    if(cropPreview.lastKey===key)return;
    cropPreview.lastKey=key;
    const context=target.getContext('2d');context.drawImage(cropPreview.full,0,0);
    if(rect.width===input.width && rect.height===input.height)return;
    const applied=StudioLinear.cropBounds(state.geometry?.crop,input.width,input.height);
    if(rect.x===applied.x && rect.y===applied.y && rect.width===applied.width && rect.height===applied.height){
      StudioRenderer.render(state);context.drawImage(pic,rect.x,rect.y,rect.width,rect.height);return;
    }
    context.drawImage(gradeCropFrame(StudioLinear.crop(input,draft)),rect.x,rect.y);
  }
  const detail=StudioDetail.mount(pic,$('before'),note);
  const host=StudioHostUI.mount({
    getState:()=>state,getSource:()=>renderedFrame?.canvas,getCropSource:()=>activeFrame?.canvas,
    renderCropPreview,endCropPreview,scheduleCropPreview:draft=>{
      clearTimeout(cropPaintTimer);
      cropPaintTimer=setTimeout(()=>renderCropPreview($('crop-preview'),draft),75);
    },onViewChange:view=>detail.sync(view,activeFrame,sources?.original,renderedFrame,state),
    commitCrop:(crop,from)=>{
      if(busy||!current||current.id!==from.documentId)throw Error('照片已切换');
      action('裁切照片',s=>{s.geometry={...s.geometry,crop};});
    },endPick,notify:note
  });
  function refreshInput(reset=false){
    if(!current||!sources||!state||!activeFrame)return;
    const crop=state.geometry?.crop||null, key=JSON.stringify(crop);
    if(!reset && activeFrame===renderedFrame?.parent && key===renderedCropKey)return;
    const cropped=StudioLinear.crop(activeFrame,crop);
    renderedFrame={...cropped,parent:activeFrame};renderedCropKey=key;
    StudioRenderer.setSource(cropped.canvas,cropped.data,cropped.stats);
    const original=StudioHostUI.applyCrop(sources.original.canvas,crop);
    const nativeCropSize={width:activeFrame.sourceWidth || activeFrame.width,height:activeFrame.sourceHeight || activeFrame.height};
    const nativeSize=StudioHostUI.cropBounds(crop,nativeCropSize.width,nativeCropSize.height);
    host.setImage({source:cropped.canvas,before:original,nativeSize,nativeCropSize,documentId:current.id,resetView:reset});
    overview.setImage(cropped.canvas);
    if(!$('look-room').hidden)overview.sync(state);
    StudioPanel.sync(state);renderNow();
  }
  const plugin=StudioReClick.mount({
    getDoc:()=>current,getState:()=>state,busy:()=>busy,canCommit:()=>!busy&&!transaction,action,notify:note,
    persist:doc=>{if(doc===current)persist(doc);else if(db)db.transaction('documents','readwrite').objectStore('documents').put(doc);},
    closeTray:()=>showPlugins(false),
    restoreSource:()=>{if(sources){activeFrame=sources.original;refreshInput();}},
    applyFrame:frame=>{activeFrame=frame;refreshInput();},
    pickFocus:callback=>{
      endPick();host.setCompare(false);focusPick=callback;
      $('pick-label').textContent='点选照片中的镜头焦点';$('pick-bar').hidden=false;
      $('picker-cross').hidden=true;$('picker').hidden=false;
      if(matchMedia('(max-width:859px)').matches)compactInspector(false);
    }
  });
  async function sourceFor(doc){
    const req=StudioReClick.request;
    if(doc.sample)await import('./demo.js');
    if(doc.image?.id){
      const res=await fetch('/api/images/'+doc.image.id,{cache:'no-store'});
      if(res.ok){const descriptor=await res.json();return {original:await StudioLinear.load(descriptor),descriptor};}
      if(![404,422].includes(res.status))throw Error('无法读取照片，请检查本机服务');
    }
    const file=doc.sample?await (await fetch(window.StudioDemo.image)).blob():doc.blob;
    const descriptor=await req('/api/images?'+new URLSearchParams({filename:doc.name}),{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:file});
    return {original:await StudioLinear.load(descriptor),descriptor};
  }
  async function activate(doc,{prepared=null}={}){
    endCurvePreview();
    StudioPanel.cancelReferenceLoad();endPick();stopFast();plugin.discard();host.cancelCrop();
    const seq=++switchSeq;busy=true;closeModal();
    try{
      const incoming=prepared || await sourceFor(doc);if(seq!==switchSeq)return false;
      if(!current){
        StudioRenderer.init(pic);
        // Detach controls holding a pointer, uncommitted input or a keyboard gesture
        // before exposing the first real document to their callbacks.
        StudioPanel.setTab($('tool-card').dataset.owner);
        trialCard=null;
      }
      doc.image=incoming.descriptor;doc.originalSize=[doc.image.width,doc.image.height];
      current=doc;sources=incoming;activeFrame=incoming.original;state=clone(doc.steps[doc.at].state);transaction=null;busy=false;
      docMap.set(doc.id,doc);plugin.closePanel();
      setPhotoAvailable(true);
      refreshInput(true);syncChrome();doc.lastOpenedAt=Date.now();persist(doc);return true;
    }catch(e){if(seq!==switchSeq)return false;busy=false;if(current)plugin.sync(true);note(e.message||'图片打开失败');if(prepared)throw e;return false;}
  }
  const setCompare=value=>host.setCompare(value);
  function endPick(){
    if(focusPick){focusPick=null;$('picker').hidden=true;$('picker-cross').hidden=false;$('pick-bar').hidden=true;}
    if(!picker)return;
    if(picking){picking=false;commit(picker.label);}
    const old=picker;picker=null;$('picker').hidden=true;$('pick-bar').hidden=true;old.onEnd?.();
  }
  function pickCenter(config){
    if(!current||busy){config.onEnd?.();return;}
    const same=picker?.xKey===config.xKey;endPick();if(same){config.onEnd?.();return;}
    if(window.matchMedia('(max-width:859px)').matches)compactInspector(false);
    setCompare(false);picker=config;
    $('pick-label').textContent=config.label;$('pick-bar').hidden=false;$('picker').hidden=false;
    showPoint();$('picker-cross').focus({preventScroll:true});
  }
  function showPoint(){
    if(!picker)return;
    $('picker-cross').style.left=state.effects[picker.xKey]+'%';$('picker-cross').style.top=state.effects[picker.yKey]+'%';
  }
  function pickPoint(e){
    const r=frame.getBoundingClientRect(),x=clamp((e.clientX-r.left)/r.width*100,0,100),y=clamp((e.clientY-r.top)/r.height*100,0,100);
    update(s=>{s.effects[picker.xKey]=x;s.effects[picker.yKey]=y;});window.StudioPanel.sync(state);showPoint();
  }
  $('picker').onpointerdown=e=>{
    if(focusPick&&e.button===0){e.preventDefault();e.stopPropagation();const point=host.imagePoint(e.clientX,e.clientY,{full:true});const cb=focusPick;endPick();cb([point.x,point.y]);return;}
    if(picker&&e.button===0){e.preventDefault();begin();picking=true;$('picker').setPointerCapture(e.pointerId);pickPoint(e);}};
  $('picker').onpointermove=e=>{if(picking)pickPoint(e);};
  $('picker').onlostpointercapture=()=>{if(picking&&picker){picking=false;commit(picker.label);}};
  $('picker-cross').onkeydown=e=>{
    if(!picker||!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key))return;e.preventDefault();
    const dir=['ArrowLeft','ArrowUp'].includes(e.key)?-1:1,key=['ArrowLeft','ArrowRight'].includes(e.key)?picker.xKey:picker.yKey;
    action(picker.label,s=>{s.effects[key]=clamp(s.effects[key]+dir*(e.shiftKey?10:1),0,100);});showPoint();
  };
  $('pick-done').onclick=endPick;
  function syncChrome(){
    if(!current)return;$('doc-name').textContent=current.name;
    $('undo').disabled=current.at===0;$('redo').disabled=current.at===current.steps.length-1;
    const original=current.steps[0].state;
    $('reset-all').disabled=![...editKeys,'reclick','geometry'].some(key=>JSON.stringify(state[key])!==JSON.stringify(original[key]));
    plugin.sync();refreshInput();
    if(!$('look-room').hidden)overview.sync(state);
  }
  function setupToolCard(selectPanel) {
    const card=$('tool-card'), tabs=[...card.querySelectorAll('[role=tab]')];
    function select(tab) {
      if(card.dataset.owner===tab.dataset.tab)return;
      card.dataset.owner=tab.dataset.tab;
      for(const item of tabs){
        item.setAttribute('aria-selected',String(item===tab));
        item.tabIndex=item===tab?0:-1;
      }
      $('panel-scroll').setAttribute('aria-labelledby',tab.id);
      selectPanel(tab.dataset.tab);
      window.StudioMotion?.settle($('edit-panel'));
    }
    tabs.forEach((tab,i)=>{
      tab.onclick=()=>select(tab);
      tab.onkeydown=event=>{
        const targets={ArrowRight:(i+1)%tabs.length,ArrowLeft:(i+tabs.length-1)%tabs.length,Home:0,End:tabs.length-1};
        if(!Object.hasOwn(targets,event.key))return;
        event.preventDefault();
        const target=tabs[targets[event.key]];
        select(target);target.focus();
      };
    });
  }
  function compactInspector(open){
    if(open)showPlugins(false);
    document.querySelector('.workspace').classList.toggle('show-inspector',open);$('compact-edit').setAttribute('aria-expanded',open);
  }
  const workspace=document.querySelector('.workspace'), divider=$('panel-divider'), rail=$('inspector');
  let railShare=null, railDrag=null;
  function restoreRail(share){
    railShare=Number.isFinite(share)&&share>0&&share<1?share:null;
    if(railShare===null)workspace.style.removeProperty('--rail-choice');
    else workspace.style.setProperty('--rail-choice',(railShare*100)+'%');
  }
  function railBounds(){
    const width=workspace.clientWidth;
    return {width,min:340,max:Math.min(690,width*.47)};
  }
  function setRailWidth(px){
    const {min,max,width}=railBounds();
    restoreRail(clamp(px,min,max)/width);
  }
  function saveRail(){writePreference('railShare',railShare).catch(()=>{});}
  function syncDivider(){
    if(!divider.getClientRects().length)return;
    const {min,max,width}=railBounds(), preview=Math.round(100*(width-rail.offsetWidth)/width);
    divider.setAttribute('aria-valuemin',Math.round(100*(width-max)/width));
    divider.setAttribute('aria-valuemax',Math.round(100*(width-min)/width));
    divider.setAttribute('aria-valuenow',preview);
    divider.setAttribute('aria-valuetext','照片预览占 '+preview+'%');
  }
  const railObserver=new ResizeObserver(syncDivider);
  railObserver.observe(rail);railObserver.observe(workspace);
  divider.onpointerdown=e=>{
    if(e.button!==0||railDrag)return;
    railDrag={x:e.clientX,width:rail.offsetWidth,id:e.pointerId,previous:railShare};
    divider.setPointerCapture(e.pointerId);
    workspace.classList.add('resizing');
  };
  divider.onpointermove=e=>{
    if(railDrag?.id!==e.pointerId)return;
    if(e.clientX===railDrag.x)restoreRail(railDrag.previous);
    else setRailWidth(railDrag.width+railDrag.x-e.clientX);
  };
  divider.onpointercancel=e=>{
    if(railDrag?.id===e.pointerId){restoreRail(railDrag.previous);railDrag=null;workspace.classList.remove('resizing');}
  };
  divider.onlostpointercapture=()=>{
    if(railDrag){railDrag=null;workspace.classList.remove('resizing');saveRail();}
  };
  divider.ondblclick=()=>{restoreRail(null);saveRail();};
  divider.onkeydown=e=>{
    const {min,max}=railBounds(),step=e.shiftKey?32:8;
    const sizes={ArrowLeft:rail.offsetWidth+step,ArrowRight:rail.offsetWidth-step,Home:max,End:min};
    if(Object.hasOwn(sizes,e.key))setRailWidth(sizes[e.key]);
    else if(e.key==='Enter')restoreRail(null);
    else return;
    e.preventDefault();saveRail();
  };
  $('compact-edit').onclick=()=>compactInspector($('compact-edit').getAttribute('aria-expanded')!=='true');
  $('compact-close').onclick=()=>{compactInspector(false);$('compact-edit').focus();};
  $('undo').onclick=()=>jump(current.at-1);$('redo').onclick=()=>jump(current.at+1);
  $('history').onclick=()=>{
    if(!current)return;
    modal('历史记录',rows(current.steps.map((step,i)=>row(i===current.at?'check':'clock',step.label,'','data-step="'+i+'"',i===current.at?'当前':'')).reverse().join('')));
    markRow('[data-step="'+current.at+'"]');
    for(const el of $('dialog-body').querySelectorAll('[data-step]'))el.onclick=()=>{jump(Number(el.dataset.step));closeModal();};
  };
  setupToolCard(tab=>{
    enterTrialCard(null);
    endCurvePreview();endPick();window.StudioPanel.setTab(tab);$('panel-scroll').scrollTop=0;
  });
  const editKeys=['settings','curves','color','effects','curveInterpolation','rgbCurves','rgbCurveInterpolation'];
  $('reset-all').onclick=()=>{
    if(!current||busy)return;
    endPick();
    if(transaction)return;
    window.StudioPanel.cancelReferenceLoad();
    const original=current.steps[0].state;
    if(state.reclick && state.reclick.id!==original.reclick?.id)plugin.clearInstance();
    action('重置全部编辑',draft=>{
      for(const key of [...editKeys,'reclick','geometry']){
        if(Object.hasOwn(original,key))draft[key]=clone(original[key]);
        else delete draft[key];
      }
    });
    note('已重置当前照片的全部编辑，可撤销');
  };
  const overview = setupOverview({
    getState:()=>state,
    apply:(look)=>action('应用预设 · '+look.name, draft=>applyLook(draft,look)),
    readStored:()=>dbRead('preferences','get','looks'),
    saveStored:looks=>new Promise((resolve,reject)=>{
      if(!db){reject(Error('浏览器未启用本地保存'));return;}
      const tx=db.transaction('preferences','readwrite');
      tx.objectStore('preferences').put(looks,'looks');
      tx.oncomplete=resolve;tx.onerror=tx.onabort=()=>reject(tx.error||Error('保存失败'));
    }),
    modal,closeModal,note
  });
  function applyLook(draft,look){
    for(const key of editKeys){
      if(look.recipe[key])draft[key]=clone(look.recipe[key]);
    }
    if(look.recipe.curves&&!look.recipe.curveInterpolation)draft.curveInterpolation={};
    if(look.recipe.curves&&!look.recipe.rgbCurves)delete draft.rgbCurves;
    if((look.recipe.curves||look.recipe.rgbCurves)&&!look.recipe.rgbCurveInterpolation)delete draft.rgbCurveInterpolation;
  }
  function setupOverview(api){
    const base=window.StudioPanel.defaults().settings;
    const builtIn=(id,name,adjustments={})=>({id,name,recipe:{settings:{...base,...adjustments}}});
    const factoryLooks=[
      builtIn('neutral','自然'),
      builtIn('warm','暖调街景',{contrast:12,saturation:-8,temperature:19,tint:4,highlights:-18,shadows:4}),
      builtIn('cool','冷调暮色',{exposure:-.2,contrast:-10,saturation:-10,temperature:-22,tint:5,highlights:-12,shadows:15}),
      builtIn('mono','高反差黑白',{exposure:.1,contrast:25,saturation:-100,highlights:-6,shadows:-4})
    ];
    const thumbnail=canvas(150,90), thumbRenderer=window.StudioRenderer.create();
    thumbRenderer.init(thumbnail,{forceCPU:true});
    let custom=[], previewKey='', revision=0, preferred='', entries=[];
    function setImage(source){
      if(!source){
        revision=0;previewKey='';preferred='';entries=[];$('looks').replaceChildren();
        thumbRenderer.init(thumbnail,{forceCPU:true});return;
      }
      const factor=Math.min(1,180/Math.max(source.width,source.height));
      const scaled=canvas(Math.max(1,Math.round(source.width*factor)),Math.max(1,Math.round(source.height*factor)));
      const cx=ctx2(scaled);cx.imageSmoothingQuality='high';cx.drawImage(source,0,0,scaled.width,scaled.height);
      thumbRenderer.setSource(scaled);
      revision++;
    }
    function drawPreviews(state){
      const looks=[...factoryLooks,...custom];
      const key=JSON.stringify([revision,state.curves,state.curveInterpolation,state.rgbCurves,state.rgbCurveInterpolation,state.color,state.effects,custom.map(l=>l.id)]);
      if(key===previewKey)return;
      previewKey=key;
      const strip=$('looks'), scroll=strip.scrollLeft;
      strip.replaceChildren();
      entries=looks.map(look=>{
        const adjusted={...state};applyLook(adjusted,look);
        thumbRenderer.render(adjusted);
        const img=document.createElement('img');img.alt='';img.width=thumbnail.width;img.height=thumbnail.height;img.src=thumbnail.toDataURL('image/jpeg',.87);
        const label=document.createElement('span');label.textContent=look.name;
        const button=document.createElement('button');button.className='look';button.dataset.look=look.id;
        button.title=look.name+(look.recipe.curves?' · 已保存的编辑参数':' · 应用基础调整');button.append(img,label);
        button.onclick=()=>{preferred=look.id;api.apply(look);sync(api.getState());};
        strip.append(button);
        return {look,button};
      });
      strip.scrollLeft=scroll;
    }
    function sync(state){
      if(!state||!revision)return;
      drawPreviews(state);
      const matches=entries.filter(({look})=>{
        if(look.recipe.curves&&!look.recipe.rgbCurves&&Object.values(state.rgbCurves||{}).some(points=>
          Array.isArray(points)&&points.some(p=>Array.isArray(p)?p[0]!==p[1]:p.x!==p.y)))return false;
        return Object.keys(look.recipe).every(k=>JSON.stringify(state[k])===JSON.stringify(look.recipe[k]));
      });
      const selected=matches.find(({look})=>look.id===preferred)||matches.find(({look})=>look.recipe.curves)||matches[0];
      for(const entry of entries)entry.button.setAttribute('aria-pressed',String(entry===selected));
    }
    $('presets').onclick=()=>{
      const state=api.getState();if(!state)return;
      api.modal('存为预设','<form id="preset-form"><label for="preset-name">预设名称</label><input id="preset-name" class="preset-input" maxlength="32" required autocomplete="off" placeholder="输入名称"><p class="dialog-minor">保存当前的调整、色彩和质感，可应用到其他照片。</p><div class="dialog-buttons"><button class="secondary" type="button" id="cancel-preset">取消</button><button class="dialog-action" id="save-preset" type="submit">保存预设</button></div></form>');
      $('preset-name').focus();
      $('cancel-preset').onclick=api.closeModal;
      $('preset-form').onsubmit=async event=>{
        event.preventDefault();
        const input=$('preset-name'),save=$('save-preset'),name=input.value.trim();
        if(!name){input.setCustomValidity('请输入预设名称');input.reportValidity();input.oninput=()=>input.setCustomValidity('');return;}
        if(save.disabled)return;
        const look={id:'look-'+crypto.randomUUID(),name,recipe:Object.fromEntries(editKeys.filter(key=>state[key]!=null).map(key=>[key,clone(state[key])]))};
        save.disabled=true;
        try{
          const next=[...custom,look];await api.saveStored(next);
          custom=next;preferred=look.id;sync(api.getState());$('looks').scrollLeft=$('looks').scrollWidth;
          if(save.isConnected)api.closeModal();api.note('预设已保存');
        }catch{
          save.disabled=false;
          if(save.isConnected){const p=$('preset-form').querySelector('.dialog-minor');p.textContent='浏览器未能保存，请检查本地存储后重试。';}
        }
      };
    };
    async function restore(){
      const saved=await api.readStored();
      custom=Array.isArray(saved)?saved.filter(look=>look?.recipe?.settings&&typeof look.id==='string'&&typeof look.name==='string'):[];
    }
    return {restore,setImage,sync};
  }
  async function documentList(){
    if(!(await ready).ok)return;
    const epoch=dialogEpoch;
    const stored=await dbRead('documents','getAll')||[];
    if(epoch!==dialogEpoch)return;
    for(const doc of stored){
      if(!docMap.has(doc?.id) && doc?.steps?.[doc.at]?.state?.settings && (doc.sample||doc.blob instanceof Blob))docMap.set(doc.id,doc);
    }
    const documents=Array.from(docMap.values());
    modal('照片',rows(documents.map((d,i)=>row('image',d.name,'','data-doc="'+i+'"',d===current?'当前':'')).join(''))+
      '<div class="dialog-buttons"><button class="secondary" id="transfer-projects">工程迁移</button><button class="dialog-action" id="choose-file">打开本地照片</button></div>');
    for(const el of $('dialog-body').querySelectorAll('[data-doc]'))el.onclick=()=>{const doc=documents[Number(el.dataset.doc)];if(doc===current)closeModal();else activate(doc);};
    $('choose-file').onclick=()=>{closeModal();$('image-input').click();};
    $('transfer-projects').onclick=()=>StudioTransfer.show({db,modal,note,closeModal});
  }
  $('import-menu').onclick=documentList;$('open-file').onclick=()=>$('image-input').click();
  window.addEventListener('studio-library',documentList);
  function documentForFile(file){
    const id='local-'+(crypto.randomUUID?crypto.randomUUID():Date.now().toString(36)+Math.random().toString(36).slice(2));
    return newDoc(id,file.name,false,file);
  }
  async function importFile(file){
    if(file && (await ready).ok)await activate(documentForFile(file));
  }
  $('image-input').onchange=e=>{const f=e.target.files[0];e.target.value='';importFile(f);};
  $('board').ondragover=e=>{e.preventDefault();e.dataTransfer.dropEffect='copy';};
  $('board').ondrop=e=>{e.preventDefault();importFile(e.dataTransfer.files[0]);};
  function sizeText(size){return (Array.isArray(size)?size.join(' × '):size||'—');}
  function infoLine(label,value){return '<dt>'+esc(label)+'</dt><dd>'+esc(value)+'</dd>';}
  $('color-info').onclick=()=>{
    if(!current?.image)return;
    const im=current.image, device=StudioRenderer.getInfo(), demo=window.StudioDemo;
    const lines=[['原片',im.filename+' · '+sizeText([im.width,im.height])],['输入精度',String(im.bitDepth)+' 位 · '+im.sourceEncoding],
      ['成像数据','线性 sRGB · Float32'],['源数据范围',Number(im.min).toPrecision(4)+' ～ '+Number(im.max).toPrecision(4)],
      ['屏幕预览','sRGB · SDR'],['显示渲染',device.engine],['保存状态',saveStatus]];
    modal('照片与色彩信息','<dl class="io-grid">'+lines.map(([a,b])=>infoLine(a,b)).join('')+'</dl>'+
      (im.notes?.length?'<p class="dialog-minor">'+esc(im.notes.join(' · '))+'</p>':'')+
      (current.sample?'<p class="dialog-minor">'+esc(demo.author)+' · <a target="_blank" rel="noopener noreferrer" href="'+esc(demo.sourceUrl)+'">'+esc(demo.title)+'</a> · <a target="_blank" rel="noopener noreferrer" href="'+esc(demo.licenseUrl)+'">'+esc(demo.license)+'</a></p>':''));
  };
  let exportsRunning=0;
  function exportCount(change){
    exportsRunning+=change;
    const btn=$('export');
    btn.lastChild.textContent=exportsRunning?'导出中'+(exportsRunning>1?' · '+exportsRunning:''):'导出';
    btn.title=exportsRunning?'正在生成已锁定版本的文件':'导出当前照片';
  }
  $('export').onclick=async()=>{
    if(!current?.image||busy)return;
    const request=++exportOpenRequest, epoch=dialogEpoch, photoVersion=switchSeq;
    const doc=current, snap=clone(state), revision=current.at;
    const capture=plugin.captureExport(doc,snap.reclick), p=capture.recipe, im=capture.sourceImage;
    const rect=StudioHostUI.cropBounds(snap.geometry?.crop,capture.width,capture.height);
    const filename=doc.name.replace(/\.[^./]+$/,'')+'-ReClick';
    const pluginLine=p?'Re-Click · 已应用到当前照片':'';
    let destination='ask';
    try { destination=(await StudioIO.preferences()).exportFolder || 'ask'; }
    catch(error) {note(error.message);return;}
    if(request!==exportOpenRequest || epoch!==dialogEpoch || current!==doc || switchSeq!==photoVersion || document.body.classList.contains('viewing-plugin'))return;
    modal('导出照片','<dl class="io-grid">'+infoLine('照片',doc.name)+infoLine('导出尺寸',sizeText([rect.width,rect.height]))+infoLine('编辑版本',String(revision))+(pluginLine?infoLine('插件版本',pluginLine):'')+'</dl>'+
      '<label class="rc-field"><span>文件格式</span><select id="export-format"><option value="tiff32">TIFF · 32 位浮点 · 线性</option><option value="exr">OpenEXR · 32 位浮点 · 线性</option><option value="tiff16">TIFF · 16 位 · sRGB</option><option value="png16">PNG · 16 位 · sRGB</option><option value="png8">PNG · 8 位 · sRGB</option></select></label>'+
      (StudioIO.native?'<label class="rc-field"><span>保存位置</span><select id="export-location"><option value="ask">每次选择</option>'+(destination!=='ask'?'<option value="default">'+esc(destination)+'</option>':'')+'</select></label>':'')+
      '<p class="dialog-minor" id="export-info"></p><div class="dialog-buttons"><button class="secondary" data-cancel>取消</button><button class="dialog-action" id="save-export">保存文件</button></div>');
    $('export-format').onchange=e=>{$('export-info').textContent=['tiff32','exr'].includes(e.target.value)?'浮点格式保留高光余量。':'整数 sRGB 文件会将超出显示范围的数值裁到黑白点。';};
    const preferredFormat=window.StudioPrefs?.get('exportFormat','tiff32')||'tiff32';
    $('export-format').value=StudioExport.formats.includes(preferredFormat)?preferredFormat:'tiff32';
    $('export-format').dispatchEvent(new Event('change'));
    if($('export-location'))$('export-location').value=destination==='ask'?'ask':'default';
    $('dialog-body').querySelector('[data-cancel]').onclick=closeModal;
    $('save-export').onclick=async()=>{
      const format=$('export-format').value;
      const folder=$('export-location')?.value==='default'?destination:'ask';
      closeModal();
      let generated;
      try{
        const result=await StudioActivity.runExport({name:doc.name,format},async({signal,stage,trackJob,encoded})=>{
          exportCount(1);
          try{
            if(!generated){
              const descriptor=p?await plugin.frozen(doc,p,(message,id)=>{stage(message);if(id)trackJob(id);},signal):im;
              generated=await StudioExport.save({descriptor,state:snap,format,filename,revision,signal,onProgress:e=>stage({loading:'读取像素',grading:'应用调整',encoding:'正在编码'}[e.phase]||'正在生成文件',e.cancelable)});
            }
            encoded(generated);
            stage('正在保存文件',false);
            return await StudioIO.deliver(generated,folder);
          }finally{exportCount(-1);}
        });
        note(result.cancelled?'已取消保存':(result.saved?'已保存 ':'已生成 ')+result.filename);
      }catch(e){note(e.name==='AbortError'?'已取消导出':'导出失败：'+e.message);}
    };
  };
  document.addEventListener('keydown',e=>{
    if($('dialog').open||e.defaultPrevented)return;
    const t=e.target;if((t instanceof HTMLInputElement&&!['range','checkbox','button'].includes(t.type))||t instanceof HTMLTextAreaElement||t instanceof HTMLSelectElement||t.isContentEditable)return;
    const mod=e.ctrlKey||e.metaKey,k=e.key.toLowerCase();
    if(mod&&k==='o'){e.preventDefault();$('image-input').click();return;}
    if(!current)return;
    if(mod&&k==='z'){e.preventDefault();jump(current.at+(e.shiftKey?1:-1));}
    else if(mod&&k==='y'){e.preventDefault();jump(current.at+1);}
    else if(!mod&&!e.altKey&&k==='c'){endPick();setCompare(!host.getViewInfo().comparing);}
    else if(k==='escape'&&(picker||focusPick))endPick();
    else if(k==='escape'&&workspace.classList.contains('show-inspector')){compactInspector(false);$('compact-edit').focus();}
  });
  StudioSettings.mount({modal, closeModal, note, renderAppearance, resetWidth:()=>{restoreRail(null);saveRail();}});
  async function boot(){
    try{
      if(location.protocol==='file:')throw Error('请使用同目录的启动脚本打开本机工作台');
      // The transfer dialog explicitly reloads preferences before opening the chosen backup project.
      const transferred=history.state?.openTransferredProject;
      if(transferred){const remaining={...history.state};delete remaining.openTransferredProject;history.replaceState(remaining,'');}
      db=await openDB();
      try{await importPreviousLibrary();}catch{note('上版的本地记录仍可从原工作台打开');}
      restoreRail(await dbRead('preferences','get','railShare'));
      setTheme(await dbRead('preferences','get','theme'));
      const fontFiles=await dbRead('preferences','get','typefaces');
      await window.StudioFont.detectSystem();
      if(fontFiles?.length)try{await window.StudioFont.loadFiles(fontFiles);}catch{note('请在界面外观中重新载入字体');}
      await overview.restore();
      StudioPanel.mount($('edit-panel'),api);
      const requestedTab=$('tool-card').dataset.owner;
      if(requestedTab!=='adjust')StudioPanel.setTab(requestedTab);
      if(typeof transferred==='string' && performance.getEntriesByType('navigation')[0]?.type==='reload'){
        const doc=await dbRequest('documents','get',transferred);
        if(doc?.steps?.[doc.at]?.state?.settings && (doc.sample||doc.blob instanceof Blob))await activate(doc);
      }
      StudioTabs.ready();
      return {ok:true};
    }catch(e){const message='编辑器启动失败：'+e.message;note(message);StudioTabs.ready();return {ok:false,message};}
  }
  function checkHomeSwitch(){
    if(busy)throw Error('正在载入照片，请稍后重试');
    if(transaction||picker||focusPick||host.getViewInfo().cropping)throw Error('请先在编辑器中完成或取消当前调整，再打开其他照片');
    if($('dialog').open)throw Error('请先关闭编辑器中的对话框');
    if(!current)return;
    const input=document.activeElement;
    if(input?.matches('input[type=number]')){
      const path=input.closest('[data-setting]')?.dataset.setting;
      const value=path?.split('.').reduce((branch,key)=>branch?.[key],state);
      if(input.validity.badInput || !input.value || (value!=null && Number(value)!==input.valueAsNumber))throw Error('请先确认当前输入的数值');
    }
  }
  async function activateFromHome(doc){
    checkHomeSwitch();
    const before=current,sequence=switchSeq;
    // Read and validate the requested photo before changing the live editor or its plugin work.
    const prepared=await sourceFor(doc);
    if(sequence!==switchSeq || current!==before)throw Error('编辑器已切换照片，请重新选择工程');
    checkHomeSwitch();
    if(!await activate(doc,{prepared}))throw Error('编辑器已切换照片，请重试');
    StudioTabs.select('editor');
  }
  async function homeCommand({action,documentId:id}){
    if(action==='resume')return;
    if(action==='new'){
      checkHomeSwitch();
      ++switchSeq;
      endCurvePreview();StudioPanel.cancelReferenceLoad();plugin.discard();detail.stop();
      current=null;sources=null;activeFrame=null;renderedFrame=null;renderedCropKey='';
      state=StudioPanel.defaults();trialCard=null;
      StudioRenderer.destroy();pic.width=pic.height=1;
      host.setImage({documentId:null,resetView:true});overview.setImage(null);
      StudioPanel.setTab($('tool-card').dataset.owner);StudioPanel.sync(state);
      setPhotoAvailable(false);
      for(const key of ['undo','redo','reset-all'])$(key).disabled=true;
      $('doc-name').textContent='';savedMessage('本地文档');
      showPlugins(false);plugin.closePanel();plugin.sync();StudioTabs.select('editor');return;
    }
    if(action!=='project')throw Error('无法识别工作台操作');
    if(typeof id!=='string'||!id)throw Error('请选择有效的工程');
    if(!busy && current?.id===id){StudioTabs.select('editor');return;}
    checkHomeSwitch();
    const sequence=switchSeq;
    let doc=docMap.get(id) || await dbRequest('documents','get',id);
    if(sequence!==switchSeq)throw Error('编辑器已切换照片，请重新选择工程');
    if(!doc && id==='demo-burano')doc=newDoc(id,'布拉诺运河.jpg',true);
    if(!doc?.steps?.[doc.at]?.state?.settings || !(doc.sample||doc.blob instanceof Blob))throw Error('此工程已不在当前照片库中');
    await activateFromHome(doc);
  }
  const ready=boot();
  window.StudioHome?.bindEditor(ready,homeCommand);
})();
