/* Shared by the workbench and the editor on the same loopback origin. */
(() => {
  'use strict';
  const native=window.chrome?.webview;
  const names=[6,5,4,3,2].map(version=>'EvoVision-Editor-Preview-'+version);
  const requests=new Map(), objectURLs=new Map();
  const channel=typeof BroadcastChannel==='function'?new BroadcastChannel('evovision-project-list'):null;
  const timestamp=value=>Number.isFinite(value)&&value>0?value:null;
  channel?.addEventListener('message',()=>window.dispatchEvent(new Event('studio-home-projects-changed')));
  function openExisting(name){
    return new Promise((resolve,reject)=>{
      const req=indexedDB.open(name);
      let missing=false;
      req.onupgradeneeded=()=>{missing=true;req.transaction.abort();};
      req.onerror=()=>missing?resolve(null):reject(req.error);
      req.onsuccess=()=>resolve(req.result);
    });
  }
  function thumbnail(doc){
    const image=doc.image;
    if(/^[a-f0-9]{32}$/.test(image?.id))return '/api/images/'+image.id+'/preview';
    if(!(doc.blob instanceof Blob) || !/^image\/(jpeg|png|webp|bmp)$/i.test(doc.blob.type))return null;
    if(!objectURLs.has(doc.id))objectURLs.set(doc.id,URL.createObjectURL(doc.blob));
    return objectURLs.get(doc.id);
  }
  function summaries(db){
    if(!db.objectStoreNames.contains('documents')||!db.objectStoreNames.contains('preferences'))return Promise.resolve({rows:[],hasDocuments:false});
    return new Promise((resolve,reject)=>{
      const tx=db.transaction(['documents','preferences'],'readonly'), rows=[];
      const last=tx.objectStore('preferences').get('last'), scan=tx.objectStore('documents').openCursor();
      let hasDocuments=false;
      scan.onsuccess=()=>{
        const cursor=scan.result;if(!cursor)return;
        hasDocuments=true;
        const d=cursor.value;
        if(typeof d?.id==='string' && d.steps?.[d.at]?.state?.settings && (d.sample||d.blob instanceof Blob)){
          rows.push({id:d.id,name:String(d.name||'本地照片'),sample:!!d.sample,thumbnailUrl:thumbnail(d),
            lastEditedAt:timestamp(d.lastEditedAt),lastOpenedAt:timestamp(d.lastOpenedAt),createdAt:timestamp(d.createdAt)});
        }
        cursor.continue();
      };
      tx.oncomplete=()=>{
        for(const row of rows)row.isLast=row.id===last.result;
        const activity=row=>Math.max(row.lastOpenedAt||0,row.lastEditedAt||0,row.createdAt||0);
        rows.sort((a,b)=>Number(b.isLast)-Number(a.isLast)||activity(b)-activity(a)||a.name.localeCompare(b.name,'zh-CN')||a.id.localeCompare(b.id));
        resolve({rows,hasDocuments});
      };
      tx.onabort=tx.onerror=()=>reject(tx.error||Error('无法读取本机工程'));
    });
  }
  async function listProjects(){
    if(!window.indexedDB)throw Error('当前窗口无法访问本机工程库');
    const existing=indexedDB.databases?new Set((await indexedDB.databases()).map(item=>item.name)):null;
    let rows=[];
    for(const name of names){
      if(existing&&!existing.has(name))continue;
      const db=await openExisting(name);if(!db)continue;
      let library;
      try{library=await summaries(db);}finally{db.close();}
      rows=library.rows;
      // Match the editor's migration choice, which uses the newest previous database.
      if(library.hasDocuments || name!==names[0])break;
    }
    const retained=new Set(rows.map(row=>row.thumbnailUrl));
    for(const [id,url] of objectURLs)if(!retained.has(url)){URL.revokeObjectURL(url);objectURLs.delete(id);}
    if(!rows.some(row=>row.id==='demo-burano')){
      rows.push({id:'demo-burano',name:'布拉诺运河.jpg',thumbnailUrl:'/reclick-assets/lens-source.webp',
        lastEditedAt:null,lastOpenedAt:null,createdAt:null,isLast:false,recentOnly:true});
    }
    return rows;
  }
  async function appearance(){
    if(indexedDB.databases && !(await indexedDB.databases()).some(item=>item.name===names[0]))return {};
    const db=await openExisting(names[0]);if(!db)return {};
    try{
      if(!db.objectStoreNames.contains('preferences'))return {};
      return await new Promise((resolve,reject)=>{
        const tx=db.transaction('preferences','readonly'),prefs=tx.objectStore('preferences');
        const theme=prefs.get('theme'),files=prefs.get('typefaces');
        tx.oncomplete=()=>resolve({theme:theme.result,files:files.result});
        tx.onerror=tx.onabort=()=>reject(tx.error);
      });
    }finally{db.close();}
  }
  function settle(reply){
    const pending=requests.get(reply.requestId);if(!pending)return;
    requests.delete(reply.requestId);pending.cleanup?.();
    if(reply.ok)pending.resolve({ok:true,cancelled:!!reply.cancelled});
    else pending.reject(Error(reply.message||'编辑器未能完成操作'));
  }
  native?.addEventListener('message',({data})=>{if(data?.type==='workspace-open-result')settle(data);});
  function sendBrowser(command,pending){
    const editor=window.open('','EvoVisionStudioEditor');
    if(!editor)throw Error('请允许工作台打开编辑器窗口');
    if(editor.location.href==='about:blank')editor.location.replace(new URL('index.html',location.href).href);
    let sent=false;
    const receive=event=>{
      if(event.origin!==location.origin || event.source!==editor || event.data?.requestId!==command.requestId)return;
      if(event.data.type==='workspace-editor-ready'&&!sent){
        sent=true;editor.postMessage({...command,type:'workspace-command'},location.origin);
      }else if(event.data.type==='workspace-command-result'){
        if(event.data.ok)editor.focus();
        else window.focus();
        settle(event.data);
      }
    };
    window.addEventListener('message',receive);
    const started=Date.now(), poll=setInterval(()=>{
      if(editor.closed || !sent && Date.now()-started>90000){
        settle({requestId:command.requestId,ok:false,message:editor.closed?'编辑器窗口已关闭':'编辑器启动超时，请重试'});return;
      }
      if(!sent)editor.postMessage({type:'workspace-editor-probe',requestId:command.requestId},location.origin);
    },200);
    pending.cleanup=()=>{clearInterval(poll);window.removeEventListener('message',receive);};
  }
  function open({action,documentId}){
    if(!['new','project','resume'].includes(action) || action==='project'&&(typeof documentId!=='string'||!documentId))return Promise.reject(Error('请选择有效的工程'));
    const command={type:'workspace-open',requestId:crypto.randomUUID(),action};
    if(action==='project')command.documentId=documentId;
    return new Promise((resolve,reject)=>{
      const pending={resolve,reject};requests.set(command.requestId,pending);
      try {if(native)native.postMessage(command);else sendBrowser(command,pending);}
      catch(error){requests.delete(command.requestId);pending.cleanup?.();reject(error);}
    });
  }
  function bindEditor(ready,perform){
    let active=false;
    async function handle(message,post){
      if(message?.type!=='workspace-command' || typeof message.requestId!=='string')return;
      const reply={type:'workspace-command-result',requestId:message.requestId};
      if(active){post({...reply,ok:false,message:'编辑器正在处理上一次操作'});return;}
      active=true;
      try{
        const status=await ready;
        if(status?.ok===false)throw Error(status.message);
        const result=await perform(message);
        post({...reply,ok:true,cancelled:!!result?.cancelled});
      }catch(error){post({...reply,ok:false,message:error.message||'无法打开工程'});}
      finally{active=false;}
    }
    native?.addEventListener('message',({data})=>handle(data,reply=>native.postMessage(reply)));
    if(!native)window.addEventListener('message',event=>{
      if(event.origin!==location.origin || !event.source || event.source===window || !event.data)return;
      const post=reply=>event.source.postMessage(reply,location.origin);
      if(event.data.type==='workspace-editor-probe')post({type:'workspace-editor-ready',requestId:event.data.requestId});
      else handle(event.data,post);
    });
  }
  window.StudioHome={listProjects,appearance,open,openProject:id=>open({action:'project',documentId:id}),resume:()=>open({action:'resume'}),
    bindEditor,projectsChanged:()=>channel?.postMessage('changed')};
})();
