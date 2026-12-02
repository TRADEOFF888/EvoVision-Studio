/* Local, versioned transfer between the old browser profile and the desktop editor. */
(() => {
  'use strict';
  const mime = 'application/vnd.evovision.projects';
  const magic = 'EVOPRJ1\n';
  function read(req) {
    return new Promise((resolve,reject)=>{req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);});
  }
  function collect(db) {
    const tx=db.transaction(['documents','preferences'],'readonly'), prefs=tx.objectStore('preferences');
    return Promise.all([read(tx.objectStore('documents').getAll()),read(prefs.getAllKeys()),read(prefs.getAll())]);
  }
  async function pack(db) {
    const [documents,keys,values]=await collect(db), parts=[];
    let position=0;
    const index=JSON.stringify({format:1,documents,preferences:keys.map((k,i)=>[k,values[i]])},(key,item)=>{
      if(!(item instanceof Blob))return item;
      const offset=position; parts.push(item); position+=item.size;
      return {__evovisionBlob:[offset,item.size,item.type,item instanceof File?item.name:null,item instanceof File?item.lastModified:0]};
    });
    const header=new TextEncoder().encode(index);
    const length=new DataView(new ArrayBuffer(4));length.setUint32(0,header.length,true);
    return new Blob([magic,length,header,...parts],{type:mime});
  }
  async function unpack(file) {
    const prefix=await file.slice(0,12).arrayBuffer();
    if(prefix.byteLength!==12||new TextDecoder().decode(prefix.slice(0,8))!==magic)throw Error('文件不是 EvoVision 工程备份');
    const boundary=12+new DataView(prefix).getUint32(8,true);
    if(boundary>file.size||boundary>128*1024*1024)throw Error('工程索引不完整或过大');
    const data=JSON.parse(await file.slice(12,boundary).text(),(key,item)=>{
      if(!item||!Object.prototype.hasOwnProperty.call(item,'__evovisionBlob'))return item;
      const [start,len,type,name,modified]=item.__evovisionBlob;
      if(!Number.isSafeInteger(start)||start<0||!Number.isSafeInteger(len)||len<0||boundary+start+len>file.size)throw Error('原始文件数据不完整');
      const blob=file.slice(boundary+start,boundary+start+len,type);
      return name===null?blob:new File([blob],name,{type,lastModified:modified});
    });
    if(data?.format!==1||!Array.isArray(data.documents)||!Array.isArray(data.preferences))throw Error('工程索引无效');
    for(const doc of data.documents)if(typeof doc?.id!=='string'||!doc.steps?.[doc.at]?.state?.settings||(!doc.sample&&!(doc.blob instanceof Blob)))throw Error('工程记录不完整');
    return data;
  }
  function merge(db,source) {
    return new Promise((resolve,reject)=>{
      const tx=db.transaction(['documents','preferences'],'readwrite'),docs=tx.objectStore('documents'),prefs=tx.objectStore('preferences');
      let added=0,skipped=0,last=source.preferences.find(e=>e[0]==='last')?.[1];
      for(const doc of source.documents){
        const q=docs.get(doc.id); q.onsuccess=()=>{
          const old=q.result;
          if(old && !(old.sample && old.steps.length===1 && doc.sample && doc.steps.length>1)){skipped++;return;}
          docs.put(doc);added++;
        };
      }
      for(const [key,value] of source.preferences){
        const q=prefs.get(key);q.onsuccess=()=>{
          if(key==='last'){
            if((q.result==null||q.result==='demo-burano')&&source.documents.some(d=>d.id===last))prefs.put(value,key);
          }else if(q.result===undefined) prefs.put(value,key);
        };
      }
      tx.oncomplete=()=>resolve({added,skipped});tx.onerror=tx.onabort=()=>reject(tx.error||Error('恢复失败'));
    });
  }
  function show({db,modal,note,closeModal}) {
    modal('工程迁移','<p>在之前编辑照片的浏览器中导出工程备份，再到客户端导入。备份包含原片、编辑参数和撤销历史。本机已有的正式成像结果仍从原照片库读取。</p><div class="dialog-buttons"><button class="secondary" id="backup-projects">导出工程备份</button><button class="dialog-action" id="restore-projects">导入工程备份</button></div><input id="project-backup-file" type="file" accept=".evoprojects" hidden><p id="transfer-status" role="status"></p>');
    const el=id=>document.getElementById(id),status=el('transfer-status'),save=el('backup-projects'),restore=el('restore-projects'),picker=el('project-backup-file');
    save.onclick=async()=>{
      save.disabled=true;
      try{
        const bundle=await pack(db),url=URL.createObjectURL(bundle),a=document.createElement('a');
        a.download='EvoVision-'+new Date().toISOString().slice(0,10)+'.evoprojects';a.href=url;a.click();
        setTimeout(()=>URL.revokeObjectURL(url),60000);status.textContent='工程备份已生成。';
      }catch(e){status.textContent=e.message;}finally{save.disabled=false;}
    };
    restore.onclick=()=>picker.click();
    picker.onchange=async()=>{
      const file=picker.files[0];if(!file)return;restore.disabled=save.disabled=true;
      try{
        const bundle=await unpack(file),merged=await merge(db,bundle);
        status.textContent='已导入 '+merged.added+' 个工程，保留 '+merged.skipped+' 个已有工程。';
        const last=bundle.preferences.find(([key])=>key==='last')?.[1];
        const selected=bundle.documents.find(doc=>doc.id===last)||bundle.documents[0];
        restore.textContent=selected?'打开已导入的工程':'完成';
        restore.onclick=()=>{
          if(selected)history.replaceState({...history.state,openTransferredProject:selected.id},'');
          location.reload();
        };
      }catch(e){status.textContent=e.message;}finally{restore.disabled=save.disabled=false;picker.value='';}
    };
  }
  window.StudioTransfer={show};
})();
