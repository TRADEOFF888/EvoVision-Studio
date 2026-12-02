(() => {
  'use strict';
  const family = 'EvoVision Imported PingFang';
  const nativeFamily = 'EvoVision Local PingFang';
  const decoder = new TextDecoder('utf-16be');
  const ascii = new TextDecoder('latin1');
  const latin = (view, offset, length) => ascii.decode(new Uint8Array(view.buffer, offset, length));
  const systemFaces = [
    [300, ['PingFangSC-Light', 'PingFang SC Light', '苹方-简 细体']],
    [400, ['PingFangSC-Regular','PingFang SC Regular','PingFang SC','苹方-简 常规体','苹方-简']],
    [500, ['PingFangSC-Medium','PingFang SC Medium','苹方-简 中黑体']],
    [600, ['PingFangSC-Semibold','PingFang SC Semibold','苹方-简 中粗体']]
  ];
  let systemReady = false, legacyFont = '', importedFaces = [], importedName = '';
  async function detectSystem() {
    const loaded = await Promise.all(systemFaces.map(async ([weight, names]) => {
      const src = names.map(name => 'local("' + name + '")').join(',');
      const face = new FontFace(nativeFamily, src, {weight:String(weight)});
      try { await face.load(); document.fonts.add(face); return true; }
      catch { return false; }
    }));
    systemReady = loaded.some(Boolean);
    if (!systemReady) {
      for (const name of ['PingFang TC', 'MiSans']) {
        try {
          await new FontFace('ReClick Font Check', 'local("' + name + '")').load();
          legacyFont = name;
          break;
        } catch { /* The next family follows the original Re-Click order. */ }
      }
    }
  }
  function directory(view, offset) {
    if(offset>view.byteLength-12)throw Error('字体目录不完整');
    const format=view.getUint32(offset);
    if(format!==0x00010000 && format!==0x4f54544f && format!==0x74727565)throw Error('不是有效的 OpenType 字体');
    const count = view.getUint16(offset+4);
    if(!count||offset+12+count*16>view.byteLength)throw Error('字体目录不完整');
    const records = new Map();
    for (let i=0; i<count; i++) {
      const p=offset+12+16*i, tag=latin(view,p,4), pos=view.getUint32(p+8), length=view.getUint32(p+12);
      if(pos+length>view.byteLength)throw Error('字体表不完整');
      records.set(tag,{tag,pos,length,checksum:view.getUint32(p+4)});
    }
    return records;
  }
  function namesOf(view, table, ids = [1,2,4,6,16,17]) {
    if(!table||table.length<6)return [];
    const names=[],base=table.pos, count=view.getUint16(base+2),strings=base+view.getUint16(base+4);
    if(6+count*12>table.length)return [];
    for(let i=0;i<count;i++){
      const p=base+6+12*i, platform=view.getUint16(p), id=view.getUint16(p+6);
      if(!ids.includes(id))continue;
      const length=view.getUint16(p+8), start=strings+view.getUint16(p+10);
      if(start+length>base+table.length)continue;
      const bytes=new Uint8Array(view.buffer,start,length);
      names.push((platform===0||platform===3?decoder:ascii).decode(bytes));
    }
    return names;
  }
  function checksum(bytes) {
    const view=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
    let sum=0;
    for(let i=0;i<bytes.length;i+=4)sum=(sum+view.getUint32(i))>>>0;
    return sum;
  }
  // Collection tables may be shared. Rebuild a standalone SFNT for the chosen SC face
  // so the browser cannot silently pick the TC or HK face at collection index zero.
  function unpackFace(view, offset, records) {
    const tables=[...records.values()].filter(t=>t.tag!=='DSIG');
    const count=tables.length, power=Math.floor(Math.log2(count));
    const header=12+16*count, aligned=n=>Math.ceil(n/4)*4;
    const bytes=new Uint8Array(header+tables.reduce((sum,t)=>sum+aligned(t.length),0));
    const dest=new DataView(bytes.buffer);
    dest.setUint32(0,view.getUint32(offset));dest.setUint16(4,count);
    dest.setUint16(6,16*(2**power));dest.setUint16(8,power);dest.setUint16(10,16*count-16*(2**power));
    let output=header, head=null;
    tables.forEach((t,i)=>{
      const p=12+i*16;
      for(let j=0;j<4;j++)bytes[p+j]=t.tag.charCodeAt(j);
      bytes.set(new Uint8Array(view.buffer,t.pos,t.length),output);
      if(t.tag==='head'){head=output;dest.setUint32(head+8,0);}
      dest.setUint32(p+4,checksum(bytes.subarray(output,output+aligned(t.length))));
      dest.setUint32(p+8,output);dest.setUint32(p+12,t.length);output+=aligned(t.length);
    });
    if(head!==null)dest.setUint32(head+8,(0xb1b0afba-checksum(bytes))>>>0);
    return bytes.buffer;
  }
  async function loadFiles(files) {
    const parsed=new Map();
    let selectedFamily='';
    for(const file of files){
      const buffer=await file.arrayBuffer(),view=new DataView(buffer);
      if(buffer.byteLength<12)throw Error('字体文件不完整');
      const collection=latin(view,0,4)==='ttcf';
      const count=collection?view.getUint32(8):1;
      if(collection&&(!count||12+4*count>buffer.byteLength))throw Error('字体集合目录不完整');
      const offsets=collection?Array.from({length:count},(_,i)=>view.getUint32(12+4*i)):[0];
      const faces=offsets.map(offset=>{
        const records=directory(view,offset);
        const table=records.get('name');
        const pingfang=/PingFang[\s_-]*SC|苹方[\s_-]*(?:简|簡)|蘋方[\s_-]*(?:简|簡)/i.test(namesOf(view,table).join(' '));
        const name=pingfang?'苹方 SC':namesOf(view,table,[16])[0] || namesOf(view,table,[1])[0] || file.name;
        return {offset,records,name,pingfang};
      });
      if(!selectedFamily)selectedFamily=(faces.find(face=>face.pingfang)||faces[0]).name;
      const matching=faces.filter(face=>face.name===selectedFamily);
      if(!matching.length)throw Error('请选择同一字体家族的字重文件。');
      for(const {offset,records} of matching){
        const os=records.get('OS/2');
        let weight=os&&os.length>=6?view.getUint16(os.pos+4):400;
        weight=Math.max(1,Math.min(1000,weight||400));
        const range=records.has('fvar')?'100 900':String(weight);
        if(parsed.has(range))continue;
        const face=new FontFace(family,collection?unpackFace(view,offset,records):buffer,{weight:range});
        await face.load();parsed.set(range,face);
      }
    }
    if(!parsed.size)throw Error('没有可用的字体字重');
    for(const previous of importedFaces)document.fonts.delete(previous);
    importedFaces=[...parsed.values()];importedName=selectedFamily;
    for(const face of importedFaces)document.fonts.add(face);
    return importedFaces.length;
  }
  function status(){
    if(importedFaces.length)return importedName+' · 本地文件';
    if(systemReady)return 'Re-Click 默认字体 · 苹方 SC';
    if(legacyFont)return 'Re-Click 默认字体 · '+(legacyFont==='PingFang TC'?'苹方 TC':legacyFont);
    return 'Re-Click 默认字体 · 系统后备字体';
  }
  window.StudioFont={detectSystem,loadFiles,status};
})();
