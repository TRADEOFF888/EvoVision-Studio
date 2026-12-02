(() => {
  'use strict';
  function mount(picture,before,notify) {
    function overlay(anchor) {
      const canvas=document.createElement('canvas');
      canvas.className='native-detail';canvas.hidden=true;canvas.setAttribute('aria-hidden','true');
      anchor.after(canvas);return canvas;
    }
    const afterLayer=overlay(picture), beforeLayer=overlay(before);
    let worker=null,sourceKey='',lastKey='',latest=null,running=null,sequence=0;
    function stop() {
      worker?.terminate();worker=null;sourceKey='';lastKey='';latest=null;running=null;
      for(const canvas of [afterLayer,beforeLayer]){
        if(canvas.width!==1){canvas.width=1;canvas.height=1;}
        canvas.hidden=true;
      }
    }
    function show(canvas,bitmap,request) {
      const {rect,view}=request;
      canvas.width=bitmap.width;canvas.height=bitmap.height;
      canvas.getContext('2d').drawImage(bitmap,0,0);
      Object.assign(canvas.style,{left:100*rect.x/view.width+'%',top:100*rect.y/view.height+'%',
        width:100*rect.width/view.width+'%',height:100*rect.height/view.height+'%'});
      canvas.hidden=false;
    }
    function launch() {
      if(running || !latest)return;
      running=latest;worker.postMessage(running);
    }
    function startWorker() {
      const instance=worker=new Worker('detail-worker.js');
      instance.onmessage=({data})=>{
        if(instance!==worker){data.after?.close();data.before?.close();return;}
        const request=running;running=null;
        if(request && latest?.id===data.id){
          if(data.error)notify('读取原尺寸预览失败：'+data.error);
          else{show(afterLayer,data.after,request);if(data.before)show(beforeLayer,data.before,request);}
          latest=null;
        }
        data.after?.close();data.before?.close();launch();
      };
      instance.onerror=event=>{if(instance===worker){stop();notify('无法读取原尺寸预览：'+event.message);}};
    }
    function sync(view,frame,original,proxy,state) {
      const active=frame?.descriptor, geometry=state?.geometry?.crop||null;
      const beforeDescriptor=view?.comparing?original?.descriptor:null;
      if(!active || !view || !proxy || view.cropping){if(worker)stop();return;}
      const originalCrop=beforeDescriptor && StudioLinear.cropBounds(geometry,original.width,original.height);
      const nativeBefore=beforeDescriptor && StudioLinear.cropBounds(geometry,beforeDescriptor.width,beforeDescriptor.height);
      const needsAfter=proxy.width<view.width || proxy.height<view.height;
      const needsBefore=originalCrop && (originalCrop.width<nativeBefore.width || originalCrop.height<nativeBefore.height);
      const density=Math.min(needsAfter?Math.min(proxy.width/view.width,proxy.height/view.height):Infinity,
        needsBefore?Math.min(originalCrop.width/view.width,originalCrop.height/view.height):Infinity);
      if(view.zoom<=density*1.01){if(worker)stop();return;}
      const image=picture.parentElement.getBoundingClientRect(),screen=document.getElementById('view-aperture').getBoundingClientRect();
      const bounds=(a,b,start,extent,size)=>[
        Math.max(0,Math.min(size,Math.floor((a-start)*size/extent))),
        Math.max(0,Math.min(size,Math.ceil((b-start)*size/extent)))];
      const [x,right]=bounds(screen.left,screen.right,image.left,image.width,view.width);
      const [y,bottom]=bounds(screen.top,screen.bottom,image.top,image.height,view.height);
      if(right<=x||bottom<=y){if(worker)stop();return;}
      const key=active.pixelsUrl+'|'+(original?.descriptor?.pixelsUrl||'');
      if(key!==sourceKey){stop();sourceKey=key;startWorker();}
      const rect={x,y,width:right-x,height:bottom-y};
      const {matchReference,...color}=state.color||{};
      const snapshot={settings:state.settings,effects:state.effects,curves:state.curves,curveInterpolation:state.curveInterpolation,
        rgbCurves:state.rgbCurves,rgbCurveInterpolation:state.rgbCurveInterpolation,color};
      const signature=JSON.stringify([geometry,rect,view.width,view.height,!!beforeDescriptor,snapshot]);
      if(signature===lastKey)return;
      lastKey=signature;afterLayer.hidden=true;beforeLayer.hidden=true;
      latest={id:++sequence,active,original:beforeDescriptor,geometry,rect,view:{width:view.width,height:view.height},state:structuredClone(snapshot)};
      launch();
    }
    return {sync,stop};
  }
  window.StudioDetail={mount};
})();
