/* The editor owns its live physical preview. Only Apply changes the host photograph. */
(function (global) {
  'use strict';
  const copy = value => value == null ? value : structuredClone(value);
  const wait = ms => new Promise(done => setTimeout(done, ms));
  const $ = id => document.getElementById(id);
  const NESTED_SCHEMA = 'evovision-reclick-v6.1-nested-1.1';
  const CHANNEL = 'evovision-reclick', VERSION = 1;
  async function request(url, options = {}) {
    const response = await fetch(url, { cache: 'no-store', ...options });
    let info; try { info = await response.json(); } catch (_) { throw Error('本机成像服务未返回有效数据'); }
    if (!response.ok) throw Error(info.error || '本机成像服务请求失败');
    return info;
  }
  const post = (url, body, signal) => request(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal });
  const onLens = p => !!(p?.lens?.enabled && p.optics?.effect_strength > 0);
  const usesDepth = p => onLens(p) && p.lens.focus_mode !== 'preserve' && p.engineSchema === NESTED_SCHEMA;
  const sharesDepth = (before, after) => usesDepth(before) && usesDepth(after) &&
    before.resolutionPolicy === after.resolutionPolicy && (before.device || 'auto') === (after.device || 'auto');
  const preferredDevice = () => global.StudioPrefs?.get('processingDevice', 'auto') || 'auto';
  // V6 before schemaVersion 2 has no applied flag and remains already applied.
  const applied = p => p && p.applied !== false ? p : null;
  const active = p => !!(applied(p) && (onLens(p) || p.film?.enabled));
  const automaticSize = (image, p) => onLens(p) && Math.max(image.width,image.height)>2048 ? 'working-copy' : 'native';
  function outputSize(image, p) {
    const scale = active(p) && p.resolutionPolicy==='working-copy' ? Math.min(1,2048/Math.max(image.width,image.height)) : 1;
    // Match Python's round-to-nearest-even when the shorter edge falls on a half pixel.
    const edge = size => {
      const value=size*scale, floor=Math.floor(value);
      return Math.max(1,value-floor===.5 ? floor+floor%2 : Math.round(value));
    };
    return {width:edge(image.width),height:edge(image.height)};
  }
  function visibleRecipe(edit) {
    const p=edit.recipe, visible=edit.previewVisibility;
    if ((visible.lens || !p.lens.enabled) && (visible.film || !p.film.enabled)) return p;
    return {...p, lens:{...p.lens,enabled:p.lens.enabled && visible.lens},
      film:{...p.film,enabled:p.film.enabled && visible.film}};
  }
  const lensKey = (image, p) => JSON.stringify([image.id, p.id, p.engineSchema || 'evovision-reclick-v6.1', 'full', p.resolutionPolicy, onLens(p) ? [p.lens, p.optics] : null, ...(p.device && p.device !== 'auto' ? [{ device: p.device }] : [])]);
  const recipeKey = (image, p) => JSON.stringify([lensKey(image, p), p.film?.enabled ? p.film : null]);
  const effectKey = (image, p) => active(p) ? recipeKey(image, p) : 'source:' + image.id;
  const recipe = p => p ? { id: p.id, schemaVersion: 2, engineSchema: p.engineSchema || 'evovision-reclick-v6.1', resolutionPolicy: p.resolutionPolicy || 'native', ...(p.device ? { device: p.device } : {}), lens: copy(p.lens || {}), optics: copy(p.optics || {}), film: copy(p.film || {}), ...(p.focusRegion ? {focusRegion:copy(p.focusRegion)} : {}), applied: true } : null;
  const signature = p => JSON.stringify(p ? [p.resolutionPolicy || 'native', p.device || 'auto', p.engineSchema || 'evovision-reclick-v6.1', p.lens, p.optics, p.film] : null);

  const aborted = () => new DOMException('已切换成像版本', 'AbortError');
  const validReceipt = (desc, source) => !!desc && desc.imageId === source.id && desc.width > 0 && desc.height > 0 && typeof desc.pixelsUrl === 'string' && typeof desc.previewUrl === 'string';
  const motionPhases = new Set(['preparing','depth','lens','composing','film']);
  const sceneMotionKinds = ['depth','near','far'];
  function jobMotion(job) {
    const motion=job.motion;
    const phase=motionPhases.has(motion?.phase) ? motion.phase :
      job.stage==='film' ? 'film' : job.stage==='analysis' ? 'depth' : job.stage==='saving' ? 'composing' :
      job.stage==='lens' ? 'lens' : 'preparing';
    const data={phase};
    for (const kind of [...sceneMotionKinds,'blur']) {
      const asset=motion?.[kind];
      const expected='/api/jobs/'+encodeURIComponent(job.id)+'/motion/'+kind;
      if (asset?.previewUrl===expected && [asset.width,asset.height].every(value=>Number.isInteger(value) && value>0 && value<=480)) {
        data[kind]={previewUrl:asset.previewUrl,width:asset.width,height:asset.height};
      }
    }
    if (typeof motion?.depthReused==='boolean') data.depthReused=motion.depthReused;
    return data;
  }
  const presets = {
    film: [
      { id: 'standard', name: '标准冲洗', detail: '35 mm · 正常显影', values: { film_format_mm: 36, development_gamma: 1, grain: true, grain_strength: .5 } },
      { id: 'fine', name: '细颗粒', detail: '中画幅 · 低颗粒', values: { film_format_mm: 56, development_gamma: 1, grain: true, grain_strength: .25 } },
      { id: 'dense', name: '浓郁颗粒', detail: '16 mm · 高反差', values: { film_format_mm: 16, development_gamma: 1.15, grain: true, grain_strength: .8 } }
    ]
  };
  let previous = null;
  function mount(adapter) {
    previous?.destroy();
    const session = crypto.randomUUID();
    const origin = location.origin;
    let catalog, catalogLoading, parentView, viewBinding, hostRender, hostKey, prepared, applying;
    const draftJobs=new Map();
    const adviceByImage = new WeakMap();
    const motionAssetsByImage = new WeakMap();
    let focusProposal = null, failedHost = null;
    let lastVisiblePreview = null, lensSelection = null, lensSwitch = null, viewObserver = null;
    let revision = 0, exportRevision = 0, destroyed = false, publishPending = false;
    let hostError = '', hostMessage = '', appliedNotice = '';
    const timers = new Map();
    const currentDoc = () => adapter.getDoc();
    const currentPlugin = () => adapter.getState()?.reclick;
    const busy = () => !!adapter.busy?.();
    const canCommit = () => !busy() && (!adapter.canCommit || adapter.canCommit());
    const binding = () => ({ docId: currentDoc()?.id || null, instanceId: currentPlugin()?.id || null });
    const sameBinding = b => !!b && b.docId === currentDoc()?.id && b.instanceId === currentPlugin()?.id;
    function context(b = binding()) {
      if (destroyed || busy() || !sameBinding(b)) return null;
      const doc = currentDoc(), p = currentPlugin();
      return doc?.image && p ? { doc, p, edit: record(doc, p) } : null;
    }
    function persistSoon(doc) {
      clearTimeout(timers.get(doc));
      timers.set(doc, setTimeout(() => { timers.delete(doc); adapter.persist(doc); }, 180));
    }
    function flush() {
      for (const [doc, timer] of timers) { clearTimeout(timer); adapter.persist(doc); }
      timers.clear();
    }
    function record(doc, p) {
      const records = doc.reclickDrafts ||= {};
      const base = signature(applied(p));
      // An attached, unapplied host instance has no physical output, but its editor
      // still has a real baseline recipe. Keep that baseline across undo and redo.
      const baseline = recipe(p);
      if (!applied(p)) {baseline.lens.enabled=false;baseline.film.enabled=false;}
      const settingsBase = signature(baseline);
      let value = records[p.id];
      if (!value?.recipe?.lens || value.recipe.id !== p.id) {
        value = records[p.id] = {recipe:baseline,base,settingsBase,viewVersion:3};
      }
      if (!value.viewVersion) {
        // In 6.1 a newly attached instance had both effects enabled even before its first selection.
        if (!applied(p) && !value.revision && !value.lastAttempt) {
          value.recipe.lens.enabled=false; value.recipe.film.enabled=false;
        }
        value.viewVersion=3;
      }
      // Older projects stored only their applied signature. Recover the previously
      // disabled baseline after redo using the original attachment's history step.
      if (value.settingsBase===undefined) {
        const initial=doc.steps?.find(step=>step.state?.reclick?.id===p.id && step.state.reclick.applied===false)?.state.reclick;
        if (value.base===signature(null) && initial) {
          const prior=recipe(initial);prior.lens.enabled=false;prior.film.enabled=false;
          value.settingsBase=signature(prior);
        } else value.settingsBase=value.base===base?settingsBase:value.base;
      }
      if (value.base!==base || value.settingsBase!==settingsBase) {
        if (signature(value.recipe)===value.settingsBase) value.recipe=baseline;
        value.base=base;value.settingsBase=settingsBase;
      }
      if (!['lens', 'film'].includes(value.stage)) value.stage = 'lens';
      if(onLens(value.recipe) && automaticSize(doc.image,value.recipe)==='working-copy')value.recipe.resolutionPolicy='working-copy';
      value.previewVisibility ||= {lens:true,film:true};
      value.layerSelected ||= {lens:!!value.recipe.lens.enabled,film:!!value.recipe.film.enabled};
      return value;
    }
    function catalogReady() {
      if (catalog) return Promise.resolve(catalog);
      return catalogLoading ||= request('/api/catalog').then(data => { catalog = data; publish(); return data; })
        .catch(error => { catalogLoading = null; throw error; });
    }
    function addInstance(isCurrent = () => true) {
      const doc = currentDoc(), source = doc?.image;
      if (!source || busy()) return Promise.resolve(false);
      return catalogReady().then(() => {
        if (destroyed || !isCurrent() || !canCommit() || doc !== currentDoc() || source.id !== doc.image.id) return false;
        if (!currentPlugin()) {
          const settings = recipe({ ...catalog.defaults, id: crypto.randomUUID(), engineSchema: catalog.schema, device:preferredDevice() });
          Object.assign(settings.lens, { enabled:false, style_id:'soft', focal_mm:35, aperture:2.8, focus_mode:'auto', focus_xy:null, focus_m:null });
          settings.film.enabled = false;
          settings.applied = false;
          adapter.action('载入 Re-Click', state => { state.reclick = settings; });
          record(doc,currentPlugin());
        }
        return true;
      });
    }
    function cached(doc, p) {
      if (!active(p)) return doc.image;
      const receipts = doc.receipts || {};
      const result = receipts[recipeKey(doc.image, p)] || (onLens(p) && !p.film.enabled && receipts[lensKey(doc.image, p)]);
      return validReceipt(result, doc.image) ? result : null;
    }
    async function loadLensAdvice(image, retry = false) {
      const prior = adviceByImage.get(image);
      if (prior && !(retry && prior.phase === 'error')) return;
      adviceByImage.set(image, {phase:'loading'});
      publish();
      try {
        const advice = await request('/api/images/'+encodeURIComponent(image.id)+'/lens-advice');
        if (advice.imageId !== image.id || !Number.isFinite(advice.focalLength) ||
            advice.focalLength < 8 || advice.focalLength > 300 || !Number.isFinite(advice.aperture) ||
            advice.aperture < .95 || advice.aperture > 32) throw Error('建议参数无效');
        adviceByImage.set(image, {...advice, phase:'ready'});
      } catch {
        adviceByImage.set(image, {phase:'error'});
      }
      if (currentDoc()?.image === image) publish();
    }
    function previewOperation(doc, edit, displayed) {
      if (edit.stage!=='lens' || !onLens(displayed) || cached(doc,displayed)) return null;
      const full=draftJobs.get(effectKey(doc.image,edit.recipe));
      const visible=draftJobs.get(effectKey(doc.image,displayed));
      if (full && !full.ready && !full.error && lensKey(doc.image,full.settings)===lensKey(doc.image,displayed)) return full;
      return visible && !visible.ready && !visible.error ? visible : null;
    }
    function lensCalculation({doc,p,edit}) {
      if (edit.stage!=='lens' || !onLens(edit.recipe)) return null;
      for (const settings of [edit.recipe,visibleRecipe(edit)]) {
        if (!onLens(settings) || validReceipt(doc.receipts?.[lensKey(doc.image,settings)],doc.image)) continue;
        const key=effectKey(doc.image,settings);
        const op=draftJobs.get(key) || (hostRender?.key===key ? hostRender : null);
        if (op?.doc===doc && op.instance===p.id && !op.ready && !op.finished && !op.error &&
            !op.controller.signal.aborted && op.motion?.phase!=='film') return op;
      }
      return null;
    }
    function pendingLensSwitch(c) {
      if (lensSwitch && (c?.doc!==lensSwitch.doc || c.doc.image!==lensSwitch.source || c.p.id!==lensSwitch.instance ||
          c.edit.stage!=='lens' || signature(c.edit.recipe)!==lensSwitch.recipe || lensSwitch.operation.error ||
          $('plugin-view-reclick')?.hidden)) lensSwitch=null;
      return lensSwitch;
    }
    function chooseLens(c, id) {
      if (c.edit.stage!=='lens' || !catalog?.lenses.some(item=>item.id===id && item.available!==false)) return;
      const prior=pendingLensSwitch(c), current=c.edit.recipe;
      if (prior && current.lens.style_id===id) {lensSwitch=null;publish();return;}
      const operation=prior?.operation || lensCalculation(c);
      if (operation && current.lens.style_id!==id) {
        if (prior?.prompt.toStyleId===id) return;
        const target=recipe(current);
        Object.assign(target.lens,{enabled:true,style_id:id});
        target.engineSchema=catalog.schema;target.device=preferredDevice();
        target.resolutionPolicy=automaticSize(c.doc.image,target);
        normalizeFilm(target);
        const shownTarget=visibleRecipe({...c.edit,recipe:target});
        lensSwitch={doc:c.doc,source:c.doc.image,instance:c.p.id,recipe:signature(current),operation,
          prompt:{token:crypto.randomUUID(),fromStyleId:current.lens.style_id,toStyleId:id,
            cacheHit:onLens(shownTarget) && !!cached(c.doc,shownTarget),depthReusable:sharesDepth(operation.settings,target)}};
        publish();return;
      }
      editSettings(c,'lens',{style_id:id},true);
    }
    function resolveLensSwitch(c, token, confirmed) {
      const pending=pendingLensSwitch(c);
      if (!pending || pending.prompt.token!==token) return;
      lensSwitch=null;
      if (confirmed) editSettings(c,'lens',{style_id:pending.prompt.toStyleId},true);
      else publish();
    }
    function displayedFrame(c, displayed, result, op) {
      const {doc,p,edit}=c;
      const scoped=JSON.stringify([doc.image.id,p.id,onLens(displayed),!!displayed.film.enabled,edit.previewVisibility.lens,edit.previewVisibility.film]);
      const prior=lastVisiblePreview?.doc===doc && lastVisiblePreview.scope===scoped ? lastVisiblePreview.frame : null;
      const lens=onLens(displayed) && doc.receipts?.[lensKey(doc.image,displayed)];
      const intermediate=validReceipt(lens,doc.image) ? lens : null;
      const current=result || intermediate;
      const held=!!(!current && op && prior);
      const frame=current || (held && prior) || doc.image;
      const preview={url:frame.previewUrl,width:frame.width,height:frame.height,
        styleId:held ? prior.styleId : frame!==doc.image && onLens(displayed) ? displayed.lens.style_id : null,
        held,isComplete:!!(result && !op?.error)};
      // Keep an in-memory frame for the same visible layers only. Fallbacks are never receipts.
      if (current && frame!==doc.image) lastVisiblePreview={doc,scope:scoped,frame:{
        previewUrl:preview.url,width:preview.width,height:preview.height,styleId:preview.styleId}};
      else if (!prior) lastVisiblePreview=null;
      return preview;
    }
    function motionAssets(source, settings, create=false) {
      if (!usesDepth(settings)) return null;
      const key=JSON.stringify([settings.id,settings.engineSchema,settings.resolutionPolicy,settings.device||'auto']);
      let scopes=motionAssetsByImage.get(source);
      if (!scopes && create) {scopes=new Map();motionAssetsByImage.set(source,scopes);}
      if (scopes && create && !scopes.has(key)) scopes.set(key,{scene:{},blur:new Map()});
      return scopes?.get(key) || null;
    }
    function rememberMotionAssets(op) {
      const current=op.motion;
      if (!current || ![...sceneMotionKinds,'blur'].some(kind=>current[kind])) return;
      const saved=motionAssets(op.source,op.settings,true);
      if (!saved) return;
      for (const kind of sceneMotionKinds) if (current[kind]) saved.scene[kind]=current[kind];
      if (current.blur) {
        const key=lensKey(op.source,op.settings);
        saved.blur.delete(key);saved.blur.set(key,current.blur);
        if (saved.blur.size>32) saved.blur.delete(saved.blur.keys().next().value);
      }
    }
    function visualSelection(c, displayed, motion, status) {
      const source=c.doc.image, key=effectKey(source,displayed), selection=lensSelection;
      if (!selection || selection.source!==source || selection.instance!==c.p.id || selection.effect!==key ||
          c.edit.stage!=='lens' || !onLens(displayed) || status.phase==='error') return null;
      const saved=motionAssets(source,displayed);
      const assets={...saved?.scene};
      for (const kind of sceneMotionKinds) if (motion?.[kind]) assets[kind]=motion[kind];
      const blur=motion?.blur || saved?.blur.get(lensKey(source,displayed));
      return {...assets,...(blur?{blur}:{}),key:selection.key,styleId:selection.styleId,cached:selection.cached,from:selection.from};
    }
    function taskState() {
      const c = context();
      const switchRequest=pendingLensSwitch(c);
      if (!c) return { hasInstance: !!currentPlugin(), status: { phase:'unavailable', message:busy()?'正在切换照片':'未载入' },switchLens:null };
      const {doc,p,edit} = c, settings = edit.recipe, displayed = visibleRecipe(edit);
      const result = cached(doc,displayed), targetResult = cached(doc,settings);
      const hasChanged = signature(settings) !== signature(applied(p));
      const target = draftJobs.get(effectKey(doc.image,settings)), op = draftJobs.get(effectKey(doc.image,displayed));
      let status;
      const hostFailure = (!hasChanged || !op) && hostError;
      const error = target?.error || op?.error || hostFailure;
      if (error) status = { phase:'error', message:error };
      else if (applying?.doc===doc) status = { phase:'processing',message:'正在应用到当前照片' };
      else if (op && !op.ready && !result) status = { phase:'processing', message: op.message };
      else if (target && !target.ready) status = { phase:'processing', message: target.message };
      else if (hostMessage) status = { phase:'processing', message:hostMessage };
      else if (!hasChanged && applied(p)) status = { phase:'applied', message:appliedNotice || '已应用到当前照片' };
      else if (!active(settings) && !applied(p)) status = { phase:'source', message:'选择镜头或胶片' };
      else if (!result) status={phase:'source',message:'选择镜头或胶片以预览'};
      else status = { phase:'ready', message:'预览已就绪' };
      const preview=displayedFrame(c,displayed,result,op);
      const motionOp=status.phase==='processing' && !applying && previewOperation(doc,edit,displayed);
      const saved=motionOp && motionAssets(doc.image,motionOp.settings);
      const motion=motionOp ? {phase:'preparing',...saved?.scene,...motionOp.motion,key:motionOp.key,jobId:motionOp.jobId || null,
        styleId:motionOp.settings.lens.style_id} : null;
      const lensTransition=!applying && visualSelection(c,displayed,motion,status) || null;
      if (motion && lensTransition) motion.transitionKey=lensTransition.key;
      const proposed = focusProposal && matchesFocus(c,focusProposal) ? focusProposal.state : null;
      const accepted = settings.focusRegion;
      const sameFocus = accepted && accepted.imageId===doc.image.id && accepted.focus_m===settings.lens.focus_m
        && JSON.stringify(accepted.focus_xy)===JSON.stringify(settings.lens.focus_xy);
      return { doc:{ id:doc.id, name:doc.name, image:{id:doc.image.id,width:doc.image.width,height:doc.image.height,previewUrl:doc.image.previewUrl} },
        hasInstance:true, catalog, presets, settings, stage:edit.stage, status, lensAdvice:adviceByImage.get(doc.image),
        previewVisibility:edit.previewVisibility,layerSelected:edit.layerSelected,applySize:outputSize(doc.image,settings),
        focusRegion:proposed || (sameFocus ? accepted : null),
        focusDistance:targetResult?.stages?.lens?.focus?.distanceM ?? null,
        preview,motion,lensTransition,motionRestart:motionOp?.motionRestart || null,
        switchLens:switchRequest ? {...switchRequest.prompt,phase:lensCalculation(c)?'processing':'ready'} : null,
        canApply:!applying && !proposed && !!targetResult && (!target || target.ready) && !target?.error && hasChanged &&
          (!!applied(p) || edit.layerSelected.lens || edit.layerSelected.film) && canCommit(),
        retryAvailable:!!error, canEdit:true };
    }
    function retireView() {
      viewObserver?.disconnect();viewObserver=null;
      if (parentView) global.StudioTabs?.removePlugin('reclick');
      parentView = null; viewBinding = null; lastVisiblePreview=null; lensSelection=null; lensSwitch=null;
    }
    function checkView() {
      if (parentView && !busy() && !sameBinding(viewBinding)) retireView();
    }
    function publish() {
      if (publishPending || destroyed) return;
      publishPending = true;
      queueMicrotask(() => {
        publishPending = false;
        if (destroyed) return;
        checkView();
        const data = taskState();
        global.dispatchEvent(new Event('studio-plugin-state'));
        if ($('rack-count')) $('rack-count').textContent=data.hasInstance?'1 / 5':'0 / 5';
        if ($('rack-action')) $('rack-action').textContent=data.hasInstance?'打开':'载入';
        if ($('rack-status')) $('rack-status').textContent=data.hasInstance?data.status.message:'镜头与胶片';
        if ($('rack-remove')) $('rack-remove').hidden=!data.hasInstance;
        const progress=$('plugin-progress');
        if (progress) { progress.hidden=!['processing','error'].includes(data.status.phase); progress.textContent=data.status.message; progress.classList.toggle('error',data.status.phase==='error'); }
        if (parentView) parentView.postMessage({channel:CHANNEL,version:VERSION,session,binding:binding(),type:'snapshot',payload:data},origin);
      });
    }
    function cancel(op, reason='user') {
      if (!op || op.controller.signal.aborted) return;
      op.reason = reason; op.controller.abort();
      if (op.jobId && !op.finished) post('/api/jobs/'+op.jobId+'/cancel',{reason}).catch(()=>{});
    }
    function discard() {
      clearProposal();
      for (const op of draftJobs.values()) cancel(op);
      draftJobs.clear(); applying=null;
      lastVisiblePreview=null; lensSelection=null; lensSwitch=null;
      cancel(hostRender); hostRender=null; hostKey=null; prepared=null;
      hostError=''; hostMessage=''; appliedNotice=''; failedHost=null; flush(); publish();
    }
    function params(source, p, serial, purpose, role) {
      return { imageId:source.id, instanceId:session+'/'+p.id+'/'+role, revision:serial, purpose, quality:'full',
        engineSchema:p.engineSchema===NESTED_SCHEMA?NESTED_SCHEMA:'evovision-reclick-v6.1',
        resolutionPolicy:p.resolutionPolicy||'native',workingMaxEdge:2048,device:p.device||'auto',negativePolicy:'preserve-residual',
        lens:copy(p.lens), optics:copy(p.optics), film:copy(p.film) };
    }
    function verify(job,body,id) {
      if (!job || job.imageId!==body.imageId || job.instanceId!==body.instanceId || job.revision!==body.revision || job.id!==id) throw Error('成像版本与当前照片不匹配');
      if (['failed','cancelled','interrupted','cancelling'].includes(job.status)) throw Error(job.error||job.message||'成像未完成');
    }
    function checkResolution(source,p) {
      if (onLens(p) && Math.max(source.width,source.height)>2048 && p.resolutionPolicy!=='working-copy') throw Error('此历史配方的镜头尺寸超出限制，重新打开插件并应用即可更新。');
    }
    function makeOperation(doc,p,role) {
      const op = { doc,source:doc.image,instance:p.id,key:effectKey(doc.image,p),settings:recipe(p),role,controller:new AbortController(),message:'正在准备成像' };
      op.current = () => !destroyed && !busy() && !op.controller.signal.aborted && currentDoc()===doc && doc.image.id===op.source.id && currentPlugin()?.id===p.id && (role==='host'?hostRender:draftJobs.get(op.key))===op;
      return op;
    }
    async function calculate(op) {
      const {doc,source,settings:p} = op, receipts = doc.receipts ||= {};
      const check = () => { if (!op.current()) throw aborted(); };
      async function load(descriptor) {
        check();
        if(op.role!=='host')return {descriptor};
        const frame=await global.StudioLinear.load(descriptor,2048,{signal:op.controller.signal});
        check(); return {frame,descriptor};
      }
      check();checkResolution(source,p);
      const known=cached(doc,p),key=recipeKey(source,p),upstreamKey=lensKey(source,p);
      if (known) {
        try {return await load(known);} catch(error) {
          check(); if (known===source) throw error;
          if (receipts[key]===known) delete receipts[key];
          if (receipts[upstreamKey]===known) delete receipts[upstreamKey];
        }
      }
      const serial=++revision;
      const body=params(source,p,serial,'interactive',op.role==='host'?'host':op.role+'-'+serial);
      const edit=context()?.edit, displayed=edit && visibleRecipe(edit);
      if (op.role==='editor' && parentView && edit?.stage==='lens' &&
          !global.StudioPrefs?.reducedMotion?.() && usesDepth(p) &&
          onLens(displayed) && lensKey(source,displayed)===upstreamKey) {
        const scene=motionAssets(source,p)?.scene;
        const hasScene=sceneMotionKinds.every(kind=>scene?.[kind]);
        if (!hasScene || (lensSelection?.source===source && lensSelection.effect===effectKey(source,displayed))) {
          body.previewMotion=true;
          if (hasScene) body.previewScene=false;
        }
      }
      let job=await post('/api/jobs',body);
      op.jobId=job.id;
      global.dispatchEvent(new Event('studio-activity-changed'));
      if (!op.current()) { post('/api/jobs/'+job.id+'/cancel',{reason:op.reason||'user'}).catch(()=>{}); throw aborted(); }
      while (true) {
        check(); verify(job,body,op.jobId);
        if (onLens(p) && job.upstream?.stage==='lens' && validReceipt(job.upstream,source)) receipts[upstreamKey]=job.upstream;
        if (onLens(p)) op.motion={...op.motion,...jobMotion(job)};
        if (job.status==='completed') {
          op.finished=true;
          if (!validReceipt(job.result,source)) throw Error('成像结果属于另一张照片');
          const result=await load(job.result); receipts[key]=job.result;
          if (onLens(p) && !p.film.enabled) receipts[upstreamKey]=job.result;
          rememberMotionAssets(op);
          persistSoon(doc); return result;
        }
        if (['failed','cancelled','interrupted'].includes(job.status)) throw Error(job.error || job.message || '镜头计算已停止');
        const phase=op.motion?.phase;
        if (phase==='film' || job.stage==='film') op.message=onLens(p)?'镜头就绪 · 正在冲洗胶片':'正在冲洗胶片';
        else if (phase==='depth' || job.stage==='analysis') op.message='正在分析照片深度';
        else if (phase==='composing') op.message='正在合成镜头效果';
        else if (phase==='preparing') op.message='正在准备成像';
        else op.message=onLens(p)?'正在计算镜头':'正在冲洗胶片';
        if(op.role==='host')hostMessage=op.message;
        publish(); check();
        job=await request('/api/jobs/'+op.jobId+'?wait=preview',{signal:op.controller.signal});
      }
    }
    function startDraft(doc,p,role,force,after) {
      const key=effectKey(doc.image,p),previous=draftJobs.get(key);
      if (previous && !(force && previous.error)) return previous;
      const op=makeOperation(doc,p,role);
      draftJobs.set(key,op);
      const known=cached(doc,p);
      if(known){op.ready=true;op.result={descriptor:known};return op;}
      op.calculation=Promise.resolve(after).then(()=>calculate(op)).then(result=>{
        if(op.current()){ op.result=result;op.ready=true;publish(); }
      }).catch(error=>{
        if(op.current()){op.error=error.message;publish();}
      });
      return op;
    }
    function pruneDrafts(c,source=currentDoc()?.image) {
      const wanted=c ? [c.edit.recipe,visibleRecipe(c.edit)].map(p=>effectKey(source,p)) : [];
      for(const [key,op] of draftJobs) {
        if(c && c.doc===op.doc && c.p.id===op.instance && wanted.includes(key))continue;
        cancel(op,'superseded');draftJobs.delete(key);
      }
    }
    function startPreview(c,force=false,previous) {
      if (!c) return;
      const {doc,edit}=c, displayed=visibleRecipe(edit);
      pruneDrafts(c);
      const full=startDraft(doc,edit.recipe,'editor',force);
      if (displayed!==edit.recipe)startDraft(doc,displayed,'comparison',force,full.calculation);
      if (previous) {
        const next=previewOperation(doc,edit,displayed);
        if (next && next!==previous && next.key!==previous.key) {
          next.motionRestart={key:next.key,reason:'parameters',depthReusable:sharesDepth(previous.settings,next.settings)};
        }
      }
      publish();
    }
    function sync(force=false) {
      checkView();
      const c=context(), doc=currentDoc(), p=currentPlugin(), source=doc?.image;
      if (focusProposal && !matchesFocus(c,focusProposal)) clearProposal();
      pruneDrafts(c,source);
      if (busy()||!source) {publish();return;}
      const key=effectKey(source,p);
      if (prepared?.doc===doc && prepared.key===key) {
        cancel(hostRender);hostRender=null;hostKey=key;hostError='';hostMessage='';
        if (prepared.frame) adapter.applyFrame(prepared.frame,prepared.descriptor); else adapter.restoreSource();
        prepared=null; publish();return;
      }
      if (!force && hostKey===key) { publish();return; }
      cancel(hostRender); hostRender=null; hostKey=key;hostError='';hostMessage='';
      failedHost=null;
      adapter.restoreSource();
      if (active(p)) {
        const op=hostRender=makeOperation(doc,p,'host');hostMessage='正在恢复已应用效果';
        calculate(op).then(result=>{
          if(op.current()){adapter.applyFrame(result.frame,result.descriptor);hostRender=null;hostMessage='';publish();}
        }).catch(error=>{if(op.current()){failedHost=op;hostRender=null;hostError=error.message;hostMessage='';publish();}});
      }
      publish();
    }
    function normalizeFilm(settings) {
      const film=settings.film,positive=catalog.films.find(f=>f.id===film.film_profile)?.type==='positive';
      if(positive && film.process_mode==='print')film.process_mode='auto';
      if(!positive && film.process_mode==='film_scan'){film.response_mode='stock';film.color_mode='stock';}
    }
    function clearProposal() {
      focusProposal?.controller.abort();
      focusProposal = null;
    }
    function matchesFocus(c, proposal) {
      return c?.doc===proposal.doc && c.doc.image.id===proposal.imageId && c.p.id===proposal.instance
        && c.edit.stage==='lens' && signature(c.edit.recipe)===proposal.recipe;
    }
    async function estimateFocus(c, box) {
      if (c.edit.stage!=='lens' || !Array.isArray(box) || box.length!==4 ||
          !box.every(n=>Number.isFinite(n) && n>=0 && n<=1) || box[0]>=box[2] || box[1]>=box[3]) return;
      clearProposal();
      const state = {token:crypto.randomUUID(),box:copy(box),phase:'estimating',message:'正在分析选区深度'};
      const proposal = focusProposal = {doc:c.doc,instance:c.p.id,imageId:c.doc.image.id,recipe:signature(c.edit.recipe),
        controller:new AbortController(),state};
      const current = () => focusProposal===proposal && matchesFocus(context(),proposal);
      const body = {imageId:proposal.imageId, pluginId:c.p.id, box:state.box, device:preferredDevice(),
        resolutionPolicy:Math.max(c.doc.image.width,c.doc.image.height)>2048?'working-copy':c.edit.recipe.resolutionPolicy || 'native'};
      publish();
      try {
        while (current()) {
          const reply = await post('/api/focus-region',body,proposal.controller.signal);
          if (!current()) return;
          if (reply.imageId!==body.imageId || JSON.stringify(reply.box)!==JSON.stringify(body.box)) throw Error('选区分析与当前照片不匹配');
          if (reply.status==='pending' && reply.jobId) {
            body.waitJobId=reply.jobId;await wait(350);continue;
          }
          if (reply.status==='uncertain') Object.assign(state,{phase:'uncertain',message:reply.message});
          else if (reply.status==='ok' && Number.isFinite(reply.focus_m) && reply.focus_m>=.05 && reply.focus_m<=10000 &&
              Array.isArray(reply.focus_xy) && reply.focus_xy.length===2 && reply.focus_xy.every(n=>Number.isFinite(n) && n>=0 && n<=1)) {
            Object.assign(state,{phase:'ok',message:reply.message,focus_m:reply.focus_m,focus_xy:reply.focus_xy});
          } else throw Error('本机引擎未返回有效的选区对焦距离');
          publish();return;
        }
      } catch (error) {
        if (current()) {Object.assign(state,{phase:'error',message:error.message});publish();}
      }
    }
    function confirmRegion(c,token) {
      const proposal=focusProposal;
      if (!proposal || !matchesFocus(c,proposal) || proposal.state.token!==token || proposal.state.phase!=='ok') return;
      const accepted={...proposal.state,imageId:proposal.imageId,phase:'applied',message:'已使用选区对焦'};
      if (editSettings(c,'lens',{focus_mode:'point',focus_m:accepted.focus_m,focus_xy:accepted.focus_xy},false)) {
        c.edit.recipe.focusRegion=accepted;persistSoon(c.doc);publish();
      }
    }
    function editSettings(c,group,update,enable) {
      if(!c || !catalog || !['lens','optics','film'].includes(group))return false;
      const settings=c.edit.recipe, target=settings[group];
      for(const [key,value] of Object.entries(update)) {
        if(!Object.hasOwn(target,key) && !(group==='lens' && ['focus_mode','focus_m','focus_xy'].includes(key)))return false;
        if(key==='enabled' && typeof value!=='boolean')return false;
        if(group==='lens' && key==='focus_mode' && !['auto','point','preserve'].includes(value))return false;
        if(value!==null && !['string','boolean','number'].includes(typeof value) && !(group==='lens'&&key==='focus_xy'&&Array.isArray(value)&&value.length===2&&value.every(n=>Number.isFinite(n)&&n>=0&&n<=1)))return false;
        if(typeof value==='number' && !Number.isFinite(value))return false;
      }
      const before=visibleRecipe(c.edit),source=c.doc.image;
      const styleEdit=group==='lens' && 'style_id' in update;
      const styleChanged=styleEdit && (update.style_id!==before.lens.style_id || !onLens(before));
      const from=styleChanged ? displayedFrame(c,before,cached(c.doc,before),draftJobs.get(effectKey(source,before))) : null;
      const previous=group!=='film' && !styleEdit && previewOperation(c.doc,c.edit,before);
      lensSwitch=null;
      clearProposal();
      if (group==='lens' && ('focus_mode' in update || 'focus_m' in update || 'focus_xy' in update)) delete settings.focusRegion;
      // Keep saved history on its original renderer until a lens edit is applied.
      if (group==='lens' || group==='optics') settings.engineSchema=catalog.schema;
      settings.device=preferredDevice();
      const lens=settings.lens;
      if (!lens.enabled && !lens.focus_mode && lens.focus_m==null && !lens.focus_xy &&
          ((group==='lens' && update.enabled===true) || (enable && (group==='lens'||group==='optics')))) lens.focus_mode='auto';
      Object.assign(target,copy(update));
      const layer=group==='optics'?'lens':group;
      if(enable)settings[layer].enabled=true;
      if(layer==='film'||layer==='lens')c.edit.layerSelected[layer] ||= !!settings[layer].enabled;
      settings.resolutionPolicy=automaticSize(c.doc.image,settings);
      normalizeFilm(settings);c.edit.started=true;appliedNotice='';
      const displayed=visibleRecipe(c.edit), effect=effectKey(source,displayed);
      if (styleChanged && c.edit.stage==='lens' && onLens(displayed)) {
        lensSelection={key:crypto.randomUUID(),source,instance:c.p.id,effect,styleId:displayed.lens.style_id,
          cached:!!cached(c.doc,displayed),from:{url:from.url,width:from.width,height:from.height,styleId:from.styleId}};
      } else if (lensSelection?.effect!==effect) lensSelection=null;
      persistSoon(c.doc);startPreview(c,false,previous);return true;
    }
    async function applySelection(c) {
      if (!c || !canCommit() || !taskState().canApply) return false;
      const {doc,p,edit}=c, submitted=recipe(edit.recipe), base=signature(applied(p)), key=effectKey(doc.image,submitted);
      const descriptor=cached(doc,submitted);
      if(!descriptor)return false;
      const attempt=applying={doc};
      const current=()=>applying===attempt && sameBinding({docId:doc.id,instanceId:p.id}) && canCommit() &&
        base===signature(applied(currentPlugin())) && signature(submitted)===signature(edit.recipe);
      publish();
      try {
        const frame=active(submitted)?await global.StudioLinear.load(descriptor):null;
        if(!current() || signature(submitted)===signature(applied(currentPlugin())))return false;
        prepared={doc,key,descriptor,frame};
        adapter.action('应用 Re-Click',state=>{if(state.reclick?.id===p.id)state.reclick=copy(submitted);});
        appliedNotice='已应用到当前照片';adapter.persist(doc);return true;
      } catch(error) {
        if(current() && active(submitted)) {
          const receipts=doc.receipts || {};
          for(const k of [recipeKey(doc.image,submitted),lensKey(doc.image,submitted)]){
            if(receipts[k]?.pixelsUrl===descriptor.pixelsUrl)delete receipts[k];
          }
          draftJobs.delete(key);startPreview(c);
        }
        throw error;
      } finally {
        if(applying===attempt)applying=null;
        publish();
      }
    }
    async function openWindow(isCurrent = () => true) {
      if (destroyed || busy())return false;
      const doc=currentDoc();
      if(!await addInstance(isCurrent) || !isCurrent() || currentDoc()!==doc)return false;
      const c=context();if(!c)return false;
      checkView();viewBinding=binding();
      const url=new URL('reclick-window.html',location.href);url.hash=new URLSearchParams({session}).toString();
      adapter.closeTray?.();
      parentView=global.StudioTabs.openPlugin({id:'reclick',title:'Re-Click',url:url.href});
      const frame=$('plugin-view-reclick');
      if (frame && !viewObserver) {
        viewObserver=new MutationObserver(()=>{if(frame.hidden && lensSwitch){lensSwitch=null;publish();}});
        viewObserver.observe(frame,{attributes:true,attributeFilter:['hidden']});
      }
      if (c.edit.stage === 'lens') {
        post('/api/nested/warm',{}).catch(()=>{});
        loadLensAdvice(c.doc.image, true);
      }
      const unchanged=signature(c.edit.recipe)===signature(applied(c.p));
      if(!unchanged || visibleRecipe(c.edit)!==c.edit.recipe)startPreview(c);
      publish();return true;
    }
    function clearInstance() {
      const c=context();if(!c || !canCommit())return false;
      discard();
      motionAssetsByImage.delete(c.doc.image);
      delete c.doc.reclickDrafts[c.p.id];
      const keep=new Set();
      const steps=c.doc.steps||[];
      for(const step of steps.slice(0,Number.isInteger(c.doc.at)?c.doc.at+1:steps.length)) {
        const p=step.state?.reclick;
        if(p?.id!==c.p.id || !active(p))continue;
        keep.add(recipeKey(c.doc.image,p));
        if(!p.film?.enabled)keep.add(lensKey(c.doc.image,p));
      }
      for(const key of Object.keys(c.doc.receipts||{})) {
        if(keep.has(key))continue;
        try {
          const parts=JSON.parse(key),lens=parts[0]===c.doc.image.id?parts:JSON.parse(parts[0]);
          if(lens[0]===c.doc.image.id && lens[1]===c.p.id)delete c.doc.receipts[key];
        } catch { /* Unrelated receipt format from another editor version. */ }
      }
      post('/api/images/'+encodeURIComponent(c.doc.image.id)+'/reclick-cache/clear',{pluginId:c.p.id})
        .catch(error=>adapter.notify('清理插件计算缓存失败：'+error.message));
      return true;
    }
    function remove() {
      const c=context();if(!c || !clearInstance())return;
      retireView();
      adapter.action('移除 Re-Click',state=>{if(state.reclick?.id===c.p.id)delete state.reclick;});
    }
    function captureExport(doc,p) {
      const sourceImage=copy(doc.image), accepted=applied(p);
      const result=cached(doc,accepted);
      const {width,height}=result || outputSize(sourceImage,accepted);
      return {recipe:accepted?{...recipe(accepted),sourceImage}:null,sourceImage,width,height,pending:false,dirty:false};
    }
    async function frozen(doc,p,onProgress,signal) {
      signal?.throwIfAborted();
      const source=copy(p?.sourceImage||doc.image); if(!active(p))return source;
      const settings=recipe(p);checkResolution(source,settings);
      const key=recipeKey(source,settings),receipts=doc.receipts||={};
      const found=receipts[key] || (onLens(settings)&&!settings.film.enabled&&receipts[lensKey(source,settings)]);
      if(validReceipt(found,source))return copy(found);
      const body=params(source,settings,++exportRevision,'export','export');
      let job=await post('/api/jobs',body); const id=job.id;
      const cancelExport=()=>post('/api/jobs/'+id+'/cancel',{reason:'user'}).catch(()=>{});
      signal?.addEventListener('abort',cancelExport,{once:true});
      try {
        if(signal?.aborted){cancelExport();signal.throwIfAborted();}
        global.dispatchEvent(new Event('studio-activity-changed'));
        while(true){
          signal?.throwIfAborted();
          verify(job,body,id);
          if(job.status==='completed'){
            if(!validReceipt(job.result,source))throw Error('导出的照片不匹配');
            receipts[key]=job.result;adapter.persist(doc);return copy(job.result);
          }
          onProgress?.('正在准备导出',id);await wait(350);job=await request('/api/jobs/'+id,{signal});
        }
      } finally {signal?.removeEventListener('abort',cancelExport);}
    }
    function canRetryJob(id) {
      const c=context();
      if(!c || !canCommit())return false;
      const same=op=>op?.jobId===id && op.doc===c.doc && op.instance===c.p.id;
      const canRestoreHost=(c.p.device || 'auto')===preferredDevice() || signature(c.edit.recipe)===signature(c.p);
      return !!([...draftJobs.values()].some(op=>same(op) && op.error)
        || same(failedHost) && hostError && canRestoreHost && failedHost.key===effectKey(c.doc.image,c.p));
    }
    function retryJob(id) {
      if(!canRetryJob(id))return false;
      retryCurrent(context(),failedHost?.jobId===id);
      return true;
    }
    function retryCurrent(c,host) {
      if (!c) return;
      const device=preferredDevice();
      if (host && (c.p.device || 'auto')===device) {
        sync(true);return;
      }
      // A different device produces a new editable result. Only Apply replaces the host recipe.
      if (c.edit.recipe.device!==device) {
        clearProposal();c.edit.recipe.device=device;persistSoon(c.doc);
      }
      startPreview(c,true);
    }
    function handle(message) {
      const {type,payload={}}=message;
      if(type==='ready'){publish();return;}
      const c=context(message.binding); if(!c){publish();return;}
      const stage=c.edit.stage;
      if(type==='confirm-lens-switch' || type==='cancel-lens-switch'){
        resolveLensSwitch(c,payload.token,type==='confirm-lens-switch');
      }
      else if(type==='stage' && ['lens','film'].includes(payload.stage)){
        if(stage!==payload.stage){clearProposal();lensSelection=null;lensSwitch=null;}
        c.edit.stage=payload.stage;
        if(payload.stage==='lens'){
          if(stage!=='lens')post('/api/nested/warm',{}).catch(()=>{});
          loadLensAdvice(c.doc.image);
        }
        persistSoon(c.doc);publish();
      }
      else if(type==='visibility' && ['lens','film'].includes(payload.group) && typeof payload.visible==='boolean'){
        if(c.edit.previewVisibility[payload.group]!==payload.visible){lensSelection=null;lensSwitch=null;}
        c.edit.previewVisibility[payload.group]=payload.visible;
        persistSoon(c.doc);startPreview(c);
      }
      else if(type==='choose'){
        if(stage==='lens')chooseLens(c,payload.id);
        else if(catalog?.films.some(item=>item.id===payload.id && item.available!==false))editSettings(c,'film',{film_profile:payload.id},true);
      } else if(type==='preset' && stage==='film'){
        const spec=presets.film.find(v=>v.id===payload.id);if(spec)editSettings(c,'film',spec.values,true);
      } else if(type==='retry-advice' && stage==='lens'){
        loadLensAdvice(c.doc.image,true);
      } else if(type==='adopt-advice' && stage==='lens' && payload.imageId===c.doc.image.id){
        const advice=adviceByImage.get(c.doc.image), lens=c.edit.recipe.lens;
        if(advice?.phase==='ready' && (lens.focal_mm!==advice.focalLength || lens.aperture!==advice.aperture))
          editSettings(c,'lens',{focal_mm:advice.focalLength,aperture:advice.aperture},false);
      } else if(type==='change'){
        if (payload.group==='lens' && payload.key==='style_id') {
          chooseLens(c,payload.value);
        } else if (payload.group==='lens' && payload.key==='focus_mode') {
          if (['auto','preserve'].includes(payload.value)) editSettings(c,'lens',{focus_mode:payload.value,focus_xy:null,focus_m:null},false);
        } else if (payload.group==='lens' && payload.key==='focus_m') {
          if (payload.value===null || (Number.isFinite(payload.value) && payload.value>=.05 && payload.value<=10000)) {
            editSettings(c,'lens',{focus_mode:payload.value===null?'auto':'point',focus_m:payload.value,focus_xy:null},false);
          }
        } else if(payload.group!=='plugin') {
          const layer=payload.group==='optics'?'lens':payload.group;
          const activate=payload.key==='style_id' || payload.key==='film_profile' || (payload.key!=='enabled' && !c.edit.layerSelected[layer]);
          editSettings(c,payload.group,{[payload.key]:payload.value},activate);
        }
      } else if(type==='focus'){
        if(Array.isArray(payload.xy) && payload.xy.length===2 && payload.xy.every(n=>Number.isFinite(n)&&n>=0&&n<=1)) {
          editSettings(c,'lens',{focus_mode:'point',focus_xy:payload.xy,focus_m:null},false);
        }
      }
      else if(type==='focus-region'){estimateFocus(c,payload.box);}
      else if(type==='confirm-focus-region'){confirmRegion(c,payload.token);}
      else if(type==='cancel-focus-region'){if(!payload.token || payload.token===focusProposal?.state.token)clearProposal();publish();}
      else if(type==='apply'){applySelection(c).catch(error=>adapter.notify(error.message));}
      else if(type==='retry'){retryCurrent(c,!!hostError && ![...draftJobs.values()].some(op=>op.error));}
      else if(type==='remove'){remove();}
    }
    function message(event) {
      const m=event.data;
      if(destroyed || event.origin!==origin || event.source!==parentView || !m || m.channel!==CHANNEL || m.version!==VERSION || m.session!==session)return;
      try{handle(m);}catch(error){adapter.notify(error.message);}
    }
    const rack=$('rack-open'),rackRemove=$('rack-remove');
    if(rack)rack.onclick=()=>{openWindow(()=>!rack.closest('[hidden]') && !$('dialog')?.open).catch(error=>adapter.notify('Re-Click 打开失败：'+error.message));};
    if(rackRemove)rackRemove.onclick=remove;
    global.addEventListener('message',message);global.addEventListener('pagehide',flush);
    function destroy(){if(destroyed)return;discard();retireView();destroyed=true;global.removeEventListener('message',message);global.removeEventListener('pagehide',flush);}
    const api={sync,discard,closePanel:checkView,frozen,catalogReady,captureExport,openWindow,addInstance,remove,clearInstance,getSnapshot:()=>copy(taskState()),
      canRetryJob,retryJob,getManagerState:()=>({hasPhoto:!!currentDoc()?.image,hasInstance:!!currentPlugin(),name:currentDoc()?.name||'',busy:busy()}),destroy};
    previous=api;publish();return api;
  }
  global.StudioReClick={mount,request,active,canRetryJob:id=>previous?.canRetryJob(id)||false,
    retryJob:id=>previous?.retryJob(id)||false,open:isCurrent=>previous?.openWindow(isCurrent),getManagerState:()=>previous?.getManagerState()};
})(window);
