(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const one = selector => document.querySelector(selector);
  const session = new URLSearchParams(location.hash.slice(1)).get('session');
  const host = window.parent !== window ? window.parent : null;
  const channel = 'evovision-reclick';
  const icons = {
    iris:'<circle cx="12" cy="12" r="9.4"/><path d="m7.5 3.8 4.3 7.4m7.6-5-8.5 0m10.3 8-4.1-7.3m-.9 14.1 4.3-7.4M5 18l8.6.1m-11-8.4 4.3 7.4"/>',
    photo:'<rect x="3.2" y="4.5" width="17.6" height="15" rx="2"/><circle cx="8.5" cy="9" r="1"/><path d="m5 17 5.7-5.5 3.1 3 2-1.9 3.1 3.3"/>',
    lens:'<circle cx="12" cy="12" r="8.7"/><circle cx="12" cy="12" r="4.5"/><path d="m14.8 6.7 2 1.8"/>',
    film:'<rect x="3" y="4.5" width="18" height="15" rx="2"/><path d="M7 5v14m10-14v14M4 9h3m-3 6h3m10-6h3m-3 6h3"/>',
    remove:'<path d="M5 7h14m-10 0V4.5h6V7M7 7l.9 13h8.2L17 7m-6.5 3v6m3-6v6"/>',
    reset:'<path d="M4.5 10a7.8 7.8 0 1 1 .6 5.9M4.4 4.5v5.7h5.7"/>',
    compare:'<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M12 4v16"/>',
    region:'<path d="M3 8V4h5m8 0h5v4m0 8v4h-5m-8 0H3v-4m5-4h8m-4-4v8"/>',
    apply:'<path d="M4 12h14m-5-5 5 5-5 5"/>',
    left:'<path d="m14.5 6-6 6 6 6"/>',right:'<path d="m9.5 6 6 6-6 6"/>',
    eye:'<path d="M1.8 12S5.5 5.5 12 5.5 22.2 12 22.2 12 18.5 18.5 12 18.5 1.8 12 1.8 12Z"/><circle cx="12" cy="12" r="2.8"/>',
    blind:'<path d="m3 3 18 18M2 12s1.7-3.1 5-5m3.5-1.3L12 5.5c6.5 0 10.2 6.5 10.2 6.5a16 16 0 0 1-3.3 4M16 18c-1.2.4-2.6.5-4 .5C5.5 18.5 1.8 12 1.8 12"/>',
    check:'<path d="m4.5 12 4.5 4.5L20 6.5"/>'
  };
  function icon(name) {
    const i=document.createElement('i');i.dataset.icon=name;i.setAttribute('aria-hidden','true');
    i.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true">'+icons[name]+'</svg>';return i;
  }
  document.querySelectorAll('i[data-icon]').forEach(i=>i.replaceWith(icon(i.dataset.icon)));
  const labels = {
    micro_contrast:'微反差',edge_softness:'边缘柔化',distortion:'畸变',vignette:'暗角',chromatic_aberration:'色差',flare:'眩光',effect_strength:'镜头强度',
    response_mode:'响应',color_mode:'片种颜色',grain_model:'颗粒模型',auto:'自动',stock:'片种原生',photo_balanced:'照片适配',preserve:'保留输入色',
    print:'印放',film_scan:'直接扫描',structure_preserving:'保留细节',upstream:'物理颗粒'
  };
  let data, binding, manifest, panelKey='', galleryKey='', presetKey='', previewUrl='', switchToken='';
  let fields=new Map(), mode='view', focusPoint=[.5,.5], selection=null, drag=null;
  let comparing=false, splitPosition=50, originalUrl='', queryToken='', confirmedToken='', boxSubmitted=false;
  let previewScope='', previewRequest=0, previewFailure=false, lensDeck=null, seenTransition='', scenePlates=null;
  const plateNames={depth:'照片深度',near:'近景深度',far:'远景深度',blur:'虚化强度'};
  const opened={lens:new Set(),film:new Set()};
  const scrollTop={lens:0,film:0};
  function send(type,payload={}) {
    if(!session||!host)return;
    host.postMessage({channel,version:1,session,type,binding,payload},location.origin);
  }
  function element(tag,cls,text) {
    const el=document.createElement(tag);if(cls)el.className=cls;
    if(text!==undefined)el.textContent=text;return el;
  }
  function localUrl(value) {
    if(!value)return '';
    try {const url=new URL(value,location.href);return url.origin===location.origin?url.href:'';} catch {return '';}
  }
  const stageName=stage=>stage==='film'?'胶片':'镜头';
  const stageNow=()=>data?.stage==='film'?'film':'lens';
  const profiles=stage=>stage==='film'?(data?.catalog?.films||[]).filter(f=>f.available!==false):data?.catalog?.lenses||[];
  const chosen=stage=>stage==='film'?data?.settings?.film?.film_profile:data?.settings?.lens?.style_id;
  const lensName=id=>manifest?.lens?.items?.[id]?.name || profiles('lens').find(item=>item.id===id)?.name || '镜头';
  const layerSelected=stage=>data?.layerSelected?.[stage] ?? !!data?.settings?.[stage]?.enabled;
  const someStage=()=>!!(data?.hasInstance&&data?.settings&&data?.catalog);
  const savedFocus = lens => lens.focus_mode || (lens.focus_m!=null || lens.focus_xy ? 'point' : 'legacy');
  function field(type,group,key,label,options={}) {
    const tag=element('label',type==='checkbox'?'check':type==='range'?'range':'field');
    const text=element('span','',label);tag.append(text);
    const input=element(type==='select'?'select':'input');
    if(type!=='select')input.type=type;
    input.dataset.group=group;input.dataset.key=key;
    for(const prop of ['min','max','step','placeholder'])if(options[prop]!=null)input[prop]=options[prop];
    if(options.list)for(const it of options.list){
      const row=Array.isArray(it)?it:[it,labels[it]||it];
      input.add(new Option(row[1],row[0]));
    }
    input.disabled=!!options.disabled;
    const out=type==='range'?element('output'):null;
    if(out)tag.append(out);tag.append(input);
    fields.set(group+'.'+key,{input,out,tag});
    return tag;
  }
  const select=(group,key,label,list,disabled=false)=>field('select',group,key,label,{list,disabled});
  const number=(group,key,label,min,max,step,placeholder)=>field('number',group,key,label,{min,max,step,placeholder});
  const range=(group,spec)=>field('range',group,spec.id,spec.label||labels[spec.id]||spec.id,{min:spec.min,max:spec.max,step:spec.step||1});
  function details(stage,title,...content) {
    const box=element('details');box.append(element('summary','',title),...content);box.open=opened[stage].has(title);
    box.addEventListener('toggle',()=>{if(!box.isConnected)return;if(box.open)opened[stage].add(title);else opened[stage].delete(title);});
    return box;
  }
  function renderFields() {
    const stage=stageNow(),c=data?.catalog,p=data?.settings,enabled=someStage();
    byId('settings-title').textContent=stageName(stage)+'参数';
    document.querySelectorAll('button[data-stage]').forEach(b=>{b.setAttribute('aria-pressed',b.dataset.stage===stage);b.disabled=!enabled;});
    document.querySelectorAll('[data-enable]').forEach(b=>{
      const group=b.dataset.enable,on=!!p?.[group]?.enabled;
      b.disabled=!enabled;
      b.setAttribute('aria-checked',String(on));
      b.title=(on?'停用':'启用')+stageName(group)+'层';
    });
    document.querySelectorAll('[data-eye]').forEach(b=>{
      const group=b.dataset.eye,visible=data?.previewVisibility?.[group]!==false;
      b.disabled=!enabled||!p?.[group]?.enabled;
      b.setAttribute('aria-pressed',String(visible));
      b.title=(visible?'在插件预览中隐藏':'在插件预览中显示')+stageName(group)+'效果';
      if(b.dataset.on!==String(visible)){b.replaceChildren(icon(visible?'eye':'blind'));b.dataset.on=String(visible);}
    });
    if(!enabled){fields.clear();panelKey='';byId('fields').replaceChildren();return;}
    const positive=c.films.find(f=>f.id===p.film.film_profile)?.type==='positive';
    const scan=p.film.process_mode==='film_scan';
    const key=JSON.stringify([binding,stage,stage==='lens'&&!!manifest?.lens,stage==='film'&&positive,stage==='film'&&scan]);
    if(key!==panelKey){
      const body=document.createDocumentFragment();fields=new Map();panelKey=key;
      if(stage==='lens'){
        const pair=element('div','pair');
        pair.append(number('lens','focal_mm','焦距 · mm',8,300,1),number('lens','aperture','光圈 · f/',.95,32,.01));
        const focus=select('lens','focus_mode','对焦',[['auto','自动'],['point','点选对焦'],['preserve','保留原有景深']]);
        const controls=element('div','focus-options');controls.id='manual-focus-tools';
        const pick=element('button','secondary','重新选点'),regional=element('button','secondary','框选对焦');
        pick.dataset.focus='';regional.dataset.region='';controls.append(pick,regional);
        body.append(select('lens','style_id','当前镜头',profiles('lens').map(v=>[v.id,manifest?.lens?.items?.[v.id]?.name||v.name])),focus,controls,pair);
        const optical=c.opticsControls||[],strength=optical.find(s=>s.id==='effect_strength');if(strength)body.append(range('optics',strength));
        body.append(details(stage,'光学特征',...optical.filter(s=>s!==strength).map(s=>range('optics',s))));
        body.append(details(stage,'距离与画幅',number('lens','focus_m','对焦距离 · m',.05,10000,.01,'自动'),
          number('lens','sensor_long_mm','画幅长边 · mm',3,70,.1),select('lens','samples','采样',[512,1024])));
      }else{
        body.append(select('film','film_profile','片种',profiles('film').map(f=>[f.id,f.name])),
          select('film','process_mode','冲印方式',c.filmEnums.process_mode.filter(v=>!positive||v!=='print')),
          select('film','print_profile','印片材料',c.prints.filter(v=>v.available!==false).map(v=>[v.id,v.name]),positive||scan),
          field('checkbox','film','grain','颗粒'),field('checkbox','film','halation','光晕'));
        const groups=new Map();
        for(const spec of c.filmControls){if(!groups.has(spec.group))groups.set(spec.group,[]);groups.get(spec.group).push(range('film',spec));}
        for(const [group,items] of groups)body.append(details(stage,group,...items));
        body.append(details(stage,'响应与随机状态',...['response_mode','color_mode','grain_model'].map(k=>select('film',k,labels[k],c.filmEnums[k],!positive&&scan&&k!=='grain_model')),
          field('checkbox','film','scan_white_correction','扫描白点校正'),field('checkbox','film','scan_black_correction','扫描黑点校正'),
          number('film','seed','随机种子',0,2147483647,1)));
      }
      byId('fields').replaceChildren(body);byId('fields-scroll').scrollTop=scrollTop[stage];
    }
    for(const {input,out} of fields.values()){
      const {group,key}=input.dataset;
      let val=group==='plugin'?p[key]:p[group][key];
      if(group==='lens'&&key==='focus_mode'){
        const saved=savedFocus(p.lens);
        let legacy=input.querySelector('option[value="legacy"]');
        if(saved==='legacy' && !legacy){
          legacy=new Option('原工程焦点','legacy');legacy.disabled=true;input.add(legacy);
        }else if(saved!=='legacy' && legacy)legacy.remove();
        val=mode==='view'?saved:'point';
        byId('manual-focus-tools').hidden=val!=='point';
      }
      if(group==='lens' && key==='focus_m'){
        input.disabled=savedFocus(p.lens)==='preserve' && mode==='view';
        input.placeholder=input.disabled?'—':Number.isFinite(data.focusDistance)?'约 '+Number(data.focusDistance.toFixed(2)):'自动';
      }
      if(input.type==='checkbox'){input.checked=!!val;continue;}
      if(input===document.activeElement && input.dataset.editing==='1')continue;
      if(input.value!==String(val??''))input.value=val??'';
      if(out)updateReadout(input,out);
    }
  }
  function updateReadout(input,out){
    out.value=input.value;const frac=(Number(input.value)-Number(input.min))/(Number(input.max)-Number(input.min));
    input.style.setProperty('--fraction',100*frac+'%');
  }
  function showCredit(photo) {
    const holder=byId('photo-credit');holder.hidden=!photo;
    if(!photo||holder.dataset.source===photo.sourceUrl)return;
    const creditLink=(title,url)=>{
      const a=element('a','',title);a.href=url;a.target='_blank';a.rel='noopener noreferrer';return a;
    };
    holder.dataset.source=photo.sourceUrl;
    const author=creditLink(photo.author,photo.sourceUrl);author.title=photo.title;
    holder.replaceChildren('样片摄影 · ',author,' / ',creditLink(photo.license,photo.licenseUrl));
  }
  function lensCredits(items) {
    const holder=byId('photo-credit');
    const photos=Object.values(items||{}).filter(item=>item.photo);
    holder.hidden=photos.length===0;
    if(!photos.length||holder.dataset.source==='lens-credits')return;
    holder.dataset.source='lens-credits';
    const details=element('details','lens-credits'),list=element('ul');
    details.append(element('summary','','镜身摄影与许可'),list);
    for(const item of photos){
      const row=element('li'),author=element('a','',item.photo.author),license=element('a','',item.photo.license);
      author.href=item.photo.sourceUrl;license.href=item.photo.licenseUrl;
      for(const link of [author,license]){link.target='_blank';link.rel='noopener noreferrer';}
      row.append(item.name+' · '+item.photo.title+' · ',author,' / ',license);list.append(row);
    }
    if(manifest.lens.attribution)details.append(element('p','',manifest.lens.attribution));
    holder.replaceChildren(details);
  }

  function buildGallery(stage) {
    const items=manifest?.[stage]?.items, p=data?.settings;
    let list=profiles(stage);
    if(stage==='lens'&&items){
      const order=manifest.lens.order||Object.keys(items), stock=new Map(list.map(row=>[row.id,row]));
      list=order.map(id=>stock.get(id)).filter(Boolean).concat(list.filter(row=>!order.includes(row.id)));
    }
    const selected=layerSelected(stage)?chosen(stage):null;
    const key=JSON.stringify([stage,list.map(item=>item.id),!!items]);
    if(key!==galleryKey){
      galleryKey=key;
      const row=document.createDocumentFragment();
      for(const item of list){
        const tile=element('button','sample');
        const media=items?.[item.id],name=stage==='lens'?(media?.name||item.name):item.name;
        tile.dataset.sampleId=item.id;tile.title=name+(media?.description?' · '+media.description:'');
        tile.setAttribute('aria-label','使用'+stageName(stage)+' · '+name);
        const box=element('span','sample-image'),url=localUrl(items?.[item.id]?.url);
        if(url){const img=element('img');img.alt='';img.loading='lazy';img.src=url;box.append(img);}
        const tick=icon('check');tick.classList.add('picked');box.append(tick);
        tile.append(box,element('span','sample-name',name));
        if(stage==='lens'&&media?.description)tile.append(element('small','sample-description',media.description));
        row.append(tile);
      }
      byId('samples').replaceChildren(row);byId('samples').scrollLeft=0;
    }
    const image=byId('preview');
    const shownLens=stage==='lens' && mode==='view' && !image.hidden && image.dataset.lensId;
    [...byId('samples').children].forEach((tile,index)=>{
      const active=tile.dataset.sampleId===selected;
      tile.setAttribute('aria-pressed',active);tile.tabIndex=(active||!selected&&index===0)?0:-1;
      tile.querySelector('.picked').hidden=stage==='lens' ? tile.dataset.sampleId!==shownLens : !active;
      tile.dataset.pending=String(stage==='lens' && tile.dataset.sampleId===data?.motion?.styleId);
    });
    document.body.dataset.activeStage=stage;
    byId('gallery-label').textContent=stage==='lens'?'镜头':'胶片样片';
    byId('gallery-position').textContent=list.length+' 款';
    if(stage==='lens')lensCredits(items);else showCredit(manifest?.film?.photo);
    const showAdvice=stage==='lens' && someStage();
    byId('lens-advice').hidden=!showAdvice;
    byId('film-presets').hidden=stage!=='film' || !someStage();
    if(showAdvice){
      const advice=data.lensAdvice, ready=advice?.phase==='ready', failed=advice?.phase==='error';
      const values=one('[data-advice-values]'), adopt=one('[data-adopt-advice]');
      const display=ready?advice.focalLength+' mm · f/'+advice.aperture:(failed?'暂时无法读取建议':'正在分析…');
      if(values.textContent!==display)values.textContent=display;
      values.title=ready?advice.reason:'';
      const matches=ready && p.lens.focal_mm===advice.focalLength && p.lens.aperture===advice.aperture;
      adopt.disabled=!ready || matches;
      adopt.hidden=failed;
      adopt.textContent=matches?'已匹配':'采用建议';
      adopt.setAttribute('aria-label', matches?'当前焦距和光圈与建议一致':'采用建议焦距和光圈');
      one('[data-retry-advice]').hidden=!failed;
    }
    const panel=byId('presets'), rules=data?.presets?.[stage]||[];
    if(presetKey!==stage||panel.children.length!==rules.length){
      presetKey=stage;
      const buttons=rules.map(rule=>{
        const btn=element('button','preset');
        btn.dataset.preset=rule.id;btn.title=rule.detail;
        btn.append(element('strong','',rule.name),element('small','',rule.detail));return btn;
      });
      panel.replaceChildren(...buttons);
    }
    rules.forEach((rule,i)=>{
      const matches=layerSelected(stage)&&Object.entries(rule.values).every(([key,value])=>p[stage][key]===value);
      panel.children[i].setAttribute('aria-pressed',matches);
    });
    updateScroll();
  }
  function updateScroll() {
    const rail=byId('samples');
    byId('prev').disabled=rail.scrollLeft<1;
    byId('next').disabled=rail.scrollLeft+rail.clientWidth>=rail.scrollWidth-1;
  }
  const prettyMeters = n => Number.isFinite(n) ? Number(n.toFixed(2))+' m' : '—';
  const unit = value => Math.max(0,Math.min(1,value));
  function setMode(next) {
    drag=null; selection=null; boxSubmitted=false; queryToken=''; confirmedToken='';
    mode=next;
    focusPoint=(data?.settings?.lens?.focus_xy||[.5,.5]).slice();
  }
  function drawSplit() {
    byId('before-image').style.clipPath='inset(0 '+(100-splitPosition)+'% 0 0)';
    const divider=byId('split');
    divider.style.left=splitPosition+'%';
    divider.setAttribute('aria-valuenow',String(Math.round(splitPosition)));
  }
  function clearLensDeck() {
    const deck=byId('lens-progress-deck');
    if(lensDeck){clearTimeout(lensDeck.finishTimer);cancelAnimationFrame(lensDeck.layoutFrame);}
    lensDeck=null;
    delete deck.dataset.closing;delete deck.dataset.quick;
    if(deck.hidden)return;
    deck.getAnimations().forEach(animation=>animation.cancel());
    deck.hidden=true;deck.replaceChildren();
  }
  function sizeLensDeck() {
    const deck=byId('lens-progress-deck'),mat=byId('mat'),source=data?.doc?.image;
    if(!source || !deck.childElementCount)return;
    const ratio=source.width/source.height;
    const count=deck.childElementCount,columns=mat.clientWidth>=700?count:Math.min(3,count);
    const rows=Math.ceil(count/columns),gap=parseFloat(getComputedStyle(deck).columnGap)||8;
    const width=Math.min(310,(mat.clientWidth-28-(columns-1)*gap)/columns,(mat.clientHeight-82-(rows-1)*gap)*ratio/rows);
    deck.style.setProperty('--motion-width',Math.max(1,width)+'px');
    deck.style.setProperty('--motion-ratio',String(ratio));
  }
  function animateLensDeckOut() {
    const deck=byId('lens-progress-deck'),state=lensDeck;
    if(deck.hidden || window.StudioPrefs.reducedMotion()){clearLensDeck();return;}
    if(!state || state.closing)return;
    state.closing=true;deck.dataset.closing='true';
    const bounds=deck.getBoundingClientRect();
    const animations=Array.from(deck.children,plate=>{
      const rect=plate.getBoundingClientRect();
      const dx=(bounds.left+bounds.width/2)-(rect.left+rect.width/2);
      const dy=(bounds.top+(bounds.height-57)/2)-(rect.top+rect.height/2);
      plate.getAnimations().forEach(animation=>animation.cancel());
      return plate.animate([{opacity:.64,transform:'none'},{opacity:0,transform:`translate(${dx}px,${dy}px) scale(.92)`}],
        {duration:190,easing:'cubic-bezier(.2,.68,.25,1)',fill:'forwards'}).finished.catch(()=>{});
    });
    Promise.all(animations).then(()=>{if(lensDeck===state){clearLensDeck();updateLensProgress();}});
  }
  function freezeLensPlate(image,label){
    if(!image?.currentSrc || !image.complete || !image.naturalWidth)return null;
    const copy=image.cloneNode();copy.removeAttribute('id');copy.removeAttribute('style');copy.alt='';copy.hidden=false;
    return {image:copy,label};
  }
  function drawLensPlates(state) {
    if(lensDeck!==state || state.closing || state.plates.size<2 || !state.plates.has('source'))return;
    const deck=byId('lens-progress-deck'),first=deck.hidden;
    const middle=rect=>[rect.left+rect.width/2,rect.top+rect.height/2];
    const before=new Map(Array.from(deck.children,plate=>[plate,middle(plate.getBoundingClientRect())]));
    for(const [kind,entry] of state.plates){
      if(entry.node)continue;
      const plate=element('div','motion-plate');plate.dataset.kind=kind;
      plate.append(entry.image,element('span','',entry.label));entry.node=plate;
    }
    if(state.plates.has('blur'))state.plates.delete('result');
    const order=['source',...Object.keys(plateNames),'result'];
    deck.replaceChildren(...order.flatMap(kind=>state.plates.has(kind)?[state.plates.get(kind).node]:[]));
    deck.hidden=false;seenTransition=state.key;sizeLensDeck();
    const bounds=deck.getBoundingClientRect(),center=[bounds.left+bounds.width/2,bounds.top+(bounds.height-57)/2];
    Array.from(deck.children).forEach((plate,index)=>{
      const to=middle(plate.getBoundingClientRect()),from=before.get(plate)||center;
      plate.getAnimations().forEach(animation=>animation.cancel());
      const dx=from[0]-to[0],dy=from[1]-to[1],existing=before.has(plate);
      plate.animate([{opacity:existing?1:.24,transform:`translate(${dx}px,${dy}px) scale(${existing?1:1.07})`},
        {opacity:1,transform:'none'}],{duration:existing?160:250,delay:existing?0:index*16,
        easing:'cubic-bezier(.2,.76,.22,1)',fill:'backwards'});
    });
    if(first)deck.animate([{opacity:.32},{opacity:1}],{duration:200,easing:'ease-out'});
  }
  function scheduleLensLayout(state){
    if(state.layoutFrame)return;
    state.layoutFrame=requestAnimationFrame(()=>{state.layoutFrame=0;drawLensPlates(state);});
  }
  function updateLensDeck(transition,motion,image,finished){
    if(!transition || previewFailure || data.status.phase==='error'){clearLensDeck();return;}
    const settings=data.settings;
    const sceneScope=settings?.lens?.focus_mode!=='preserve' ? JSON.stringify([
      data.doc.image.id,binding.instanceId,settings.engineSchema,settings.resolutionPolicy,settings.device||'auto',data.applySize]) : '';
    if(scenePlates?.scope!==sceneScope)scenePlates=sceneScope?{scope:sceneScope,plates:new Map(),blurs:new Map()}:null;
    if(lensDeck?.key!==transition.key){
      if(seenTransition===transition.key)return;
      clearLensDeck();
      const shown=image.hidden?byId('before-image'):image;
      const source=freezeLensPlate(shown,shown.dataset.lensId?lensName(shown.dataset.lensId):shown.currentSrc===originalUrl?'原片':'上一版');
      const plates=new Map(source?[['source',source]]:[]);
      for(const [kind,entry] of scenePlates?.plates||[])plates.set(kind,{...entry});
      lensDeck={key:transition.key,plates,requests:new Map()};scheduleLensLayout(lensDeck);
    }
    const state=lensDeck;
    if(!state || state.closing)return;
    if(!state.plates.has('source')){
      const source=freezeLensPlate(byId('before-image'),'原片');
      if(source){state.plates.set('source',source);scheduleLensLayout(state);}
    }
    for(const [kind,label] of Object.entries(plateNames)){
      const fromJob=motion?.transitionKey===transition.key ? motion[kind] : null;
      const url=localUrl((transition[kind]||fromJob)?.previewUrl);
      if(!url || state.requests.get(kind)===url || state.plates.has(kind))continue;
      const decoded=kind==='blur' && scenePlates?.blurs.get(url);
      if(decoded){state.plates.set(kind,{...decoded});scheduleLensLayout(state);continue;}
      state.requests.set(kind,url);
      const candidate=new Image();candidate.alt='';candidate.decoding='async';candidate.src=url;
      candidate.decode().then(()=>{
        if(lensDeck!==state || state.closing || state.requests.get(kind)!==url)return;
        const entry={image:candidate,label};
        state.plates.set(kind,entry);
        if(scenePlates?.scope===sceneScope){
          if(kind==='blur'){
            scenePlates.blurs.set(url,{...entry});
            if(scenePlates.blurs.size>4)scenePlates.blurs.delete(scenePlates.blurs.keys().next().value);
          }else scenePlates.plates.set(kind,{...entry});
        }
        scheduleLensLayout(state);
      }).catch(()=>{});
    }
    const deck=byId('lens-progress-deck');
    if(transition.cached){
      deck.dataset.quick='true';
      if(deck.hidden && state.plates.size>1)drawLensPlates(state);
    }
    if(!finished || state.finishTimer)return;
    // The result has already been painted. Start timing the closing beat only
    // after the available plates are visible, including immediate cache hits.
    const quick=transition.cached || deck.hidden || !state.plates.has('blur');
    if(quick && !state.plates.has('blur')){
      const result=freezeLensPlate(image,'成片');
      if(result)state.plates.set('result',result);
    }
    if(state.layoutFrame){cancelAnimationFrame(state.layoutFrame);state.layoutFrame=0;}
    if(Array.from(state.plates.values()).some(entry=>!entry.node))drawLensPlates(state);
    if(deck.hidden){
      seenTransition=transition.key;clearLensDeck();
      image.animate([{opacity:.74},{opacity:1}],{duration:175,easing:'ease-out'});
      return;
    }
    deck.dataset.quick='true';
    state.finishTimer=setTimeout(animateLensDeckOut,quick?340:0);
  }
  function updateLensProgress() {
    const motion=data?.motion, image=byId('preview'),deck=byId('lens-progress-deck');
    const progress=byId('lens-progress'),label=byId('lens-progress-label'),warning=byId('lens-restart-note');
    const view=mode==='view' && stageNow()==='lens';
    const allowDeck=view && byId('compare').getAttribute('aria-pressed')!=='true' && !window.StudioPrefs.reducedMotion();
    const loading=!deck.hidden && data?.preview?.isComplete && image.currentSrc!==previewUrl;
    const show=view && !!(motion || loading);
    progress.hidden=!show;
    const transition=data?.lensTransition;
    byId('photo-surface').toggleAttribute('data-scan',allowDeck && !!transition && motion?.phase==='depth' && !image.hidden);
    if(allowDeck){
      const full=data?.preview?.isComplete, upstream=motion?.phase==='film' && !data.preview.held && data.preview.styleId===transition?.styleId;
      updateLensDeck(transition,motion,image,!!((full || upstream) && !image.hidden && image.currentSrc===previewUrl));
    }else{if(transition)seenTransition=transition.key;clearLensDeck();}
    if(!show){
      warning.hidden=true;return;
    }
    const stages={preparing:'正在准备',depth:'正在分析深度',lens:'正在计算虚化',composing:'正在合成镜头效果',film:'正在冲洗胶片'};
    const stage=motion ? stages[motion.phase] || stages.lens : '正在加载成片';
    const name=lensName(motion?.styleId || data?.preview?.styleId);
    const shown=!image.hidden && image.dataset.lensId;
    const currentTitle=image.hidden ? '' : image.currentSrc===originalUrl ? '原片' :
      shown && shown!==motion?.styleId ? lensName(shown) : data.preview.held || image.currentSrc!==previewUrl ? '上一版' : '';
    const existing=currentTitle && motion?.phase!=='film' ? ' · 当前显示 '+currentTitle : '';
    const title=stage+' · '+name+existing;
    if(label.textContent!==title)label.textContent=title;
    progress.dataset.phase=motion?.phase||'loading';
    const restart=data?.motionRestart;
    const note=motion && restart?.key===motion.key ?
      (restart.reason==='lens'?'切换镜头需要重算效果。':'修改参数需要重算相关效果。')+
      (restart.depthReusable?'深度可复用。':'')+'建议等当前预览完成。' : '';
    warning.hidden=!note;
    if(warning.textContent!==note)warning.textContent=note;
  }
  function updateOverlays() {
    const image=byId('preview'),original=byId('before-image'),docImage=data?.doc?.image;
    const mat=byId('mat'),surface=byId('photo-surface');
    const w=docImage?.width||image.naturalWidth,h=docImage?.height||image.naturalHeight;
    if(w>0&&h>0){
      const scale=Math.min(mat.clientWidth/w,mat.clientHeight/h);
      surface.style.width=w*scale+'px';surface.style.height=h*scale+'px';
    }
    const loaded=!image.hidden&&image.complete&&image.naturalWidth>0;
    const originalReady=!!originalUrl&&original.currentSrc===originalUrl&&original.complete&&original.naturalWidth>0;
    const fullResult=data?.preview?.isComplete??(['ready','applied'].includes(data?.status?.phase)&&data?.preview?.url!==docImage?.previewUrl);
    const comparable=!!(originalReady&&loaded&&fullResult&&image.currentSrc===previewUrl&&previewUrl!==originalUrl&&mode==='view');
    const comparingNow=comparing&&comparable;
    byId('compare').disabled=!comparable;
    byId('compare').setAttribute('aria-pressed',String(comparingNow));
    for(const el of [original,byId('split'),byId('compare-tags')])el.hidden=!comparingNow;
    drawSplit();

    const regional=mode==='region',editing=mode!=='view',plane=byId('focus-plane');
    plane.hidden=!editing||!loaded;
    byId('region-tool').hidden=stageNow()!=='lens'||!someStage();
    byId('region-tool').setAttribute('aria-pressed',String(regional));
    byId('region-tool').disabled=!docImage||!loaded;
    const point=byId('crosshair');
    point.hidden=!editing||!loaded||(regional&&!!selection);
    point.style.left=focusPoint[0]*100+'%';point.style.top=focusPoint[1]*100+'%';
    const rect=byId('focus-rectangle');
    rect.hidden=!regional||!selection||!loaded;
    if(!rect.hidden){
      const [l,t,r,b]=selection;
      Object.assign(rect.style,{left:l*100+'%',top:t*100+'%',width:(r-l)*100+'%',height:(b-t)*100+'%'});
    }
    const response=regional&&boxSubmitted&&selection&&data?.focusRegion?.box?.every((v,i)=>Math.abs(v-selection[i])<1e-6)?data.focusRegion:null;
    const confirm=byId('confirm-focus');
    queryToken=response?.phase==='ok'?response.token:'';
    if(response?.phase==='error'||response?.phase==='uncertain')confirmedToken='';
    confirm.hidden=!regional||!queryToken;confirm.disabled=!!confirmedToken;
    byId('focus-bar').hidden=!editing;
    const prompt=byId('focus-prompt');
    const hint=!regional?'点选焦点，或用方向键移动、回车确认':response?
      (response.phase==='ok'?'估计距离 '+prettyMeters(response.focus_m):response.message):
      boxSubmitted?'正在估算区域深度…':drag?'拖到主体边缘，松开估距':selection?'当前焦点 · '+prettyMeters(data.focusRegion?.focus_m)+'，拖框可重选':'拖框选中主体，或用方向键和回车选择两个角';
    if(editing&&prompt.textContent!==hint)prompt.textContent=hint;
    plane.setAttribute('aria-label',regional?'框选对焦区域，方向键移动，回车依次确定两个角，Esc 取消':'选择照片焦点，方向键移动，回车确认，Esc 取消');
    updateLensProgress();
  }
  function renderViewer(){
    const image=byId('preview'),before=byId('before-image'),notice=byId('image-notice');
    const src=localUrl(data?.doc?.image?.previewUrl);
    if(src!==originalUrl){originalUrl=src;if(src)before.src=src;else before.removeAttribute('src');}
    const url=mode==='view'?localUrl(data?.preview?.url):src;
    const scope=JSON.stringify([binding?.docId,binding?.instanceId,data?.doc?.image?.id,mode,
      data?.settings?.lens?.enabled,data?.settings?.film?.enabled,data?.previewVisibility]);
    if(scope!==previewScope){previewScope=scope;image.hidden=true;clearLensDeck();}
    if(previewUrl!==url || (image.hidden && image.currentSrc===url)){
      previewUrl=url;previewFailure=false;
      const ticket=++previewRequest;
      notice.hidden=!image.hidden;notice.textContent='正在读取照片…';
      if(url){
        const candidate=new Image();candidate.id='preview';candidate.draggable=false;candidate.decoding='async';candidate.src=url;
        candidate.decode().then(()=>{
          if(ticket!==previewRequest)return;
          candidate.alt=data?.doc?.name||'';
          candidate.dataset.lensId=mode==='view'?data?.preview?.styleId||'':'';
          byId('preview').replaceWith(candidate);notice.hidden=true;buildGallery(stageNow());updateOverlays();renderActions();
          if(mode!=='view'&&document.activeElement!==byId('confirm-focus'))byId('focus-plane').focus({preventScroll:true});
        }).catch(()=>{
          if(ticket!==previewRequest)return;
          previewFailure=true;
          if(byId('preview').hidden){notice.textContent='照片预览未能读取';notice.hidden=false;}
          clearLensDeck();renderActions();
        });
      }else{image.removeAttribute('src');image.hidden=true;}
    }
    if(image.currentSrc===url && !image.hidden)image.dataset.lensId=mode==='view'?data?.preview?.styleId||'':'';
    if(!url){notice.hidden=false;notice.textContent='请先在编辑页导入照片';}
    image.alt=data?.doc?.name||'';
    buildGallery(stageNow());updateOverlays();renderActions();
  }
  byId('before-image').onload=updateOverlays;
  byId('before-image').onerror=updateOverlays;
  const switchDialog=byId('lens-switch-dialog');
  const keepLens=byId('keep-lens'),confirmLens=byId('confirm-lens-switch');
  function renderLensSwitch(){
    const prompt=data?.switchLens;
    if(!prompt){switchToken='';if(switchDialog.open)switchDialog.close();return;}
    const previous=lensName(prompt.fromStyleId),next=lensName(prompt.toStyleId);
    const busy=prompt.phase==='processing';
    const status=busy?previous+' 正在计算。':previous+' 已完成。';
    const nextStep=prompt.cacheHit?next+' 已有预览，确认后直接显示。':'确认后开始计算 '+next+'。';
    const reuse=!prompt.cacheHit&&prompt.depthReusable?'同一张照片的深度可以复用。':'';
    const title='切换到 '+next+'？',body=status+nextStep+reuse;
    const heading=byId('lens-switch-title'),description=byId('lens-switch-description');
    if(heading.textContent!==title)heading.textContent=title;
    if(description.textContent!==body)description.textContent=body;
    keepLens.textContent=busy?'继续计算':'留在当前镜头';
    if(prompt.token!==switchToken){switchToken=prompt.token;keepLens.disabled=false;confirmLens.disabled=false;}
    if(!switchDialog.open)switchDialog.showModal();
  }
  function answerLensSwitch(allow){
    if(!switchToken||confirmLens.disabled)return;
    keepLens.disabled=true;confirmLens.disabled=true;
    send(allow?'confirm-lens-switch':'cancel-lens-switch',{token:switchToken});
  }
  keepLens.addEventListener('click',()=>answerLensSwitch(false));
  confirmLens.addEventListener('click',()=>answerLensSwitch(true));
  switchDialog.addEventListener('cancel',event=>{event.preventDefault();answerLensSwitch(false);});
  function sync(msg) {
    const switched=binding?.docId!==msg.binding.docId||binding?.instanceId!==msg.binding.instanceId;
    const lastStage=stageNow();
    const newSelection=msg.payload.lensTransition?.key;
    if(newSelection && newSelection!==data?.lensTransition?.key)comparing=false;
    if(switched){setMode('view');comparing=false;splitPosition=50;panelKey='';galleryKey='';seenTransition='';scenePlates=null;opened.lens.clear();opened.film.clear();scrollTop.lens=scrollTop.film=0;}
    binding=msg.binding;data=msg.payload;
    if(!switched && lastStage!==stageNow()){scrollTop[lastStage]=byId('fields-scroll').scrollTop;setMode('view');}
    if(confirmedToken && data.focusRegion?.phase==='applied' && data.focusRegion.token===confirmedToken)setMode('view');
    document.title='Re-Click · '+(data.doc?.name||'EvoVision Studio');
    const size=data.applySize,source=data.doc?.image;
    const reduced=size && source && (size.width!==source.width || size.height!==source.height);
    byId('apply-size').hidden=!reduced;
    if(reduced){
      byId('apply-dimensions').textContent=size.width+' × '+size.height+' px';
      byId('apply-size').title='原始尺寸 '+source.width+' × '+source.height+' px';
    }
    renderFields();renderViewer();renderLensSwitch();
    if(!switched && lastStage!==stageNow()) window.StudioMotion.settle(byId('fields'));
  }
  function renderActions(){
    document.body.dataset.phase=previewFailure?'error':data.status.phase;
    const statusText=previewFailure?'照片预览未能读取':data.motion ? data.status.message+' · '+lensName(data.motion.styleId) : data.status.message;
    if(byId('status').textContent!==statusText)byId('status').textContent=statusText;
    one('[data-retry]').hidden=!previewFailure&&!data.retryAvailable;
    one('[data-apply]').disabled=previewFailure||!data.canApply;
  }
  window.addEventListener('message',event=>{
    if(!session || event.origin!==location.origin || event.source!==host)return;
    const msg=event.data;if(msg?.channel!==channel || msg.version!==1 || msg.session!==session || msg.type!=='snapshot' || !msg.binding)return;
    if(binding&&(binding.docId!==msg.binding.docId||binding.instanceId!==msg.binding.instanceId))return;
    sync(msg);
  });
  document.addEventListener('input',event=>{
    const target=event.target;if(!target.dataset.key)return;
    if(target.type==='number'||target.type==='range')target.dataset.editing='1';
    if(target.type==='range')updateReadout(target,fields.get(target.dataset.group+'.'+target.dataset.key).out);
  });
  document.addEventListener('focusout',e=>{if(e.target.dataset?.editing)delete e.target.dataset.editing;});
  document.addEventListener('change',event=>{
    const t=event.target;if(!t.dataset.key || !t.isConnected || !someStage())return;
    delete t.dataset.editing;if(!t.checkValidity()){t.reportValidity();return;}
    const {group,key}=t.dataset;
    const value=t.type==='checkbox'?t.checked:t.type==='range'||t.type==='number'||key==='samples'?(t.value===''?null:Number(t.value)):t.value;
    if(value===null && key!=='focus_m'){t.value=data.settings[group][key];return;}
    if(group==='lens' && key==='focus_mode' && value==='point'){startFocus('point');return;}
    if(mode!=='view')stopFocus();
    send('change',{group,key,value});
  });
  function stopFocus(notify=true) {
    if(mode==='region'&&notify)send('cancel-focus-region');
    const trigger=mode==='region'?byId('region-tool'):one('[data-key="focus_mode"]');
    setMode('view');renderFields();renderViewer();trigger?.focus({preventScroll:true});
  }
  function startFocus(next) {
    if(mode===next){stopFocus();return;}
    if(mode==='region')send('cancel-focus-region');
    setMode(next);
    if(next==='region'&&data.focusRegion?.phase==='applied')selection=data.focusRegion.box.slice();
    renderFields();renderViewer();
    if(!byId('focus-plane').hidden)byId('focus-plane').focus({preventScroll:true});
  }
  function finishFocus(xy){send('focus',{xy});stopFocus(false);}
  const sortedBox=(a,b)=>[Math.min(a[0],b[0]),Math.min(a[1],b[1]),Math.max(a[0],b[0]),Math.max(a[1],b[1])];
  function photoPoint(e) {
    const bounds=byId('photo-surface').getBoundingClientRect();
    return [unit((e.clientX-bounds.left)/bounds.width),unit((e.clientY-bounds.top)/bounds.height)];
  }
  function estimateBox(start,end) {
    selection=sortedBox(start,end);
    const bounds=byId('photo-surface').getBoundingClientRect();
    if((selection[2]-selection[0])*bounds.width<3 || (selection[3]-selection[1])*bounds.height<3){
      selection=null;boxSubmitted=false;updateOverlays();byId('focus-prompt').textContent='请拖出一个包含主体的区域';return;
    }
    boxSubmitted=true;confirmedToken='';
    send('focus-region',{box:selection.slice()});updateOverlays();
  }
  function confirmRegion(){
    if(!queryToken||confirmedToken)return;
    confirmedToken=queryToken;send('confirm-focus-region',{token:queryToken});
    updateOverlays();
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('button');if(!b||b.disabled||!data)return;
    const d=b.dataset;
    if(mode!=='view'&&(d.sampleId||d.preset||d.eye||d.enable||'adoptAdvice' in d||'apply' in d))stopFocus();
    if(d.stage){if(d.stage!==stageNow()&&mode!=='view')stopFocus();send('stage',{stage:d.stage});}
    else if(d.enable)send('change',{group:d.enable,key:'enabled',value:!data.settings[d.enable].enabled});
    else if(d.eye)send('visibility',{group:d.eye,visible:data.previewVisibility?.[d.eye]===false});
    else if(d.sampleId)send('choose',{id:d.sampleId});
    else if(d.preset)send('preset',{id:d.preset});
    else if('adoptAdvice' in d)send('adopt-advice',{imageId:data.doc.image.id});
    else if('retryAdvice' in d)send('retry-advice');
    else if('apply' in d)send('apply');
    else if('retry' in d){if(previewFailure){previewUrl='';renderViewer();}else send('retry');}
    else if('focus' in d)startFocus('point');
    else if('region' in d || b.id==='region-tool')startFocus('region');
    else if(b.id==='cancel-focus')stopFocus();
    else if(b.id==='confirm-focus')confirmRegion();
    else if(b.id==='compare'){comparing=!comparing;updateOverlays();if(comparing)byId('split').focus({preventScroll:true});}
    else if(b.id==='prev'||b.id==='next'){
      const rail=byId('samples');rail.scrollBy({left:(b.id==='next'?1:-1)*rail.clientWidth*.82,behavior:StudioPrefs.reducedMotion()?'instant':'smooth'});
    }
  });
  document.addEventListener('keydown',e=>{
    if(!e.defaultPrevented&&e.key==='Escape'&&mode!=='view'){e.preventDefault();stopFocus();}
  });
  const plane=byId('focus-plane');
  plane.addEventListener('pointerdown',e=>{
    if(e.button!==0||!e.isPrimary||mode==='view')return;
    e.preventDefault();plane.focus({preventScroll:true});
    if(mode==='region'&&boxSubmitted)send('cancel-focus-region');
    focusPoint=photoPoint(e);drag={id:e.pointerId,start:focusPoint.slice()};
    selection=null;boxSubmitted=false;confirmedToken='';
    plane.setPointerCapture(e.pointerId);updateOverlays();
  });
  plane.addEventListener('pointermove',e=>{
    if(drag?.id!==e.pointerId)return;
    focusPoint=photoPoint(e);
    if(mode==='region')selection=sortedBox(drag.start,focusPoint);
    updateOverlays();
  });
  plane.addEventListener('pointerup',e=>{
    if(drag?.id!==e.pointerId)return;
    const start=drag.start;drag=null;focusPoint=photoPoint(e);plane.releasePointerCapture(e.pointerId);
    if(mode==='region')estimateBox(start,focusPoint);else if(mode==='point')finishFocus(focusPoint.slice());
  });
  plane.addEventListener('lostpointercapture',e=>{
    if(drag?.id!==e.pointerId)return;drag=null;selection=null;updateOverlays();
  });
  plane.addEventListener('keydown',event=>{
    if(mode==='view')return;
    if(event.key==='Enter'||event.key===' '){
      event.preventDefault();
      if(mode==='point')finishFocus(focusPoint.slice());
      else if(queryToken)confirmRegion();
      else if(drag?.id==='keyboard'){const start=drag.start;drag=null;estimateBox(start,focusPoint);}
      else if(!boxSubmitted){drag={id:'keyboard',start:focusPoint.slice()};selection=sortedBox(focusPoint,focusPoint);updateOverlays();}
      return;
    }
    if(event.key==='Escape'){event.preventDefault();byId('cancel-focus').click();return;}
    const delta={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[event.key];
    if(!delta)return;event.preventDefault();
    const gain=event.shiftKey ? .05 : .01;
    if(boxSubmitted){send('cancel-focus-region');boxSubmitted=false;selection=null;confirmedToken='';}
    focusPoint=focusPoint.map((v,i)=>unit(v+delta[i]*gain));
    if(mode==='region'&&drag?.id==='keyboard')selection=sortedBox(drag.start,focusPoint);
    updateOverlays();
  });
  const split=byId('split');
  function dragSplit(e){splitPosition=100*photoPoint(e)[0];drawSplit();}
  split.addEventListener('pointerdown',e=>{
    if(!e.isPrimary||e.button!==0)return;e.preventDefault();split.focus({preventScroll:true});split.setPointerCapture(e.pointerId);dragSplit(e);
  });
  split.addEventListener('pointermove',e=>{if(split.hasPointerCapture(e.pointerId))dragSplit(e);});
  split.addEventListener('pointerup',e=>{if(split.hasPointerCapture(e.pointerId)){dragSplit(e);split.releasePointerCapture(e.pointerId);}});
  split.addEventListener('keydown',e=>{
    if(!['ArrowLeft','ArrowRight','Home','End','Escape'].includes(e.key))return;
    e.preventDefault();if(e.key==='Escape'){comparing=false;updateOverlays();byId('compare').focus();return;}
    splitPosition=e.key==='Home'?0:e.key==='End'?100:Math.max(0,Math.min(100,splitPosition+(e.key==='ArrowRight'?1:-1)*(e.shiftKey?10:1)));drawSplit();
  });
  const rail=byId('samples');
  rail.addEventListener('scroll',updateScroll);
  rail.addEventListener('keydown',event=>{
    const btn=event.target.closest('[data-sample-id]');if(!btn)return;
    const i=[...rail.children].indexOf(btn),n=rail.children.length;
    const moves={ArrowLeft:Math.max(0,i-1),ArrowRight:Math.min(n-1,i+1),Home:0,End:n-1};
    if(!(event.key in moves))return;
    event.preventDefault();const next=rail.children[moves[event.key]];
    btn.tabIndex=-1;next.tabIndex=0;next.focus(); // Enter/Space selects the focused lens or stock.
  });
  new ResizeObserver(()=>{updateOverlays();updateScroll();sizeLensDeck();}).observe(byId('mat'));
  window.addEventListener('studio-preference-change',event=>{if(event.detail.key==='motion')updateLensProgress();});
  matchMedia('(prefers-reduced-motion:reduce)').addEventListener('change',updateLensProgress);
  send('ready');
  fetch('/reclick-assets/manifest.json').then(r=>{if(!r.ok)throw Error();return r.json();}).then(value=>{
    manifest=value;if(data){renderFields();renderViewer();}
  }).catch(()=>{});
  async function loadAppearance(){
    await window.StudioFont?.detectSystem();
    if(!window.indexedDB||!window.StudioFont)return;
    const req=indexedDB.open('EvoVision-Editor-Preview-6');
    req.onupgradeneeded=()=>req.transaction.abort();
    req.onsuccess=()=>{
      const db=req.result;if(!db.objectStoreNames.contains('preferences')){db.close();return;}
      const get=db.transaction('preferences').objectStore('preferences').get('typefaces');
      get.onsuccess=()=>{db.close();if(get.result?.length)window.StudioFont.loadFiles(get.result).catch(()=>{});};
      get.onerror=()=>db.close();
    };
  }
  loadAppearance().catch(()=>{});
})();
