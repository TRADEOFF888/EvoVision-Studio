(() => {
  'use strict';
  const ns = 'http://www.w3.org/2000/svg', radius = 99;
  const bands = ['红','黄','绿','青','蓝','紫'];
  const colors = ['#e55b58','#dec05a','#4ead59','#54c0c5','#387fd5','#8064ef'];
  const sides = ['low','high'];
  const maxGain = 10/3;
  const clamp = (x,a,b)=>Math.max(a,Math.min(b,x));
  const wrap = x => ((x%360)+360)%360;
  // Readouts in the reference clip: centre 0%, home 100% at half radius, rim 333%.
  function gainAt(r){const n=clamp(r,0,1);return (8*n*n+2*n)/3;}
  const radiusAt = s => (Math.sqrt(4+96*clamp(s,0,maxGain))-2)/16;
  function home(){return bands.map((_,i)=>({h:60*i,s:1}));}
  function model(state) {
    const stored=state.color?.refractionWheel;
    const result={linked:stored?.linked!==false,split:Number.isFinite(stored?.split)?clamp(stored.split,0,1):.5};
    for(const side of sides) {
      const points=stored?.[side];
      result[side]=Array.isArray(points)&&points.length===6&&points.every(p=>Number.isFinite(p?.h)&&Number.isFinite(p?.s)) ? points : home();
    }
    return result;
  }
  function bounds(points,i) {
    const prev=points[(i+5)%6].h-(i===0?360:0);
    const next=points[(i+1)%6].h+(i===5?360:0);
    return [prev,next];
  }
  function constrainAngle(points,i,angle) {
    const [lo,hi]=bounds(points,i),mid=(lo+hi)/2;
    return clamp(mid+wrap(angle-mid+180)-180,lo,hi);
  }
  function position(p) {
    const radians=p.h*Math.PI/180,r=radiusAt(p.s)*radius;
    return {x:110+r*Math.sin(radians),y:110-r*Math.cos(radians)};
  }
  function dragValue(points,i,x,y) {
    if(x===0 && y===0)return {h:points[i].h,s:0};
    const h=constrainAngle(points,i,Math.atan2(x,y)*180/Math.PI);
    // Outside the sector the closest valid point lies on a boundary ray (or its origin).
    // Keeping the pointer's full radius here makes the node slide up a ray when crossing the centre.
    const radians=h*Math.PI/180;
    const distance=clamp(x*Math.sin(radians)+y*Math.cos(radians),0,radius);
    return {h:distance>0?h:points[i].h,s:gainAt(distance/radius)};
  }
  function svg(tag,attrs) {
    const node=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))node.setAttribute(k,v);return node;
  }
  function el(tag,cls,text) {
    const node=document.createElement(tag);if(cls)node.className=cls;if(text)node.textContent=text;return node;
  }
  function mount(parent,api){
    const root=el('div','rf-workbench'),wheels=[];
    let selected=0,activeSide='low',gesture=null;
    const controls=el('div','rf-controls');
    const link=el('button','rf-link');link.type='button';link.title='联动两盘；关闭后可分别调节阴影和高光';
    const split=el('input','rf-split');split.type='number';split.min='0';split.max='1';split.step='.001';
    split.setAttribute('aria-label','六色轮盘明暗分界');split.title='明暗分界（0–1）；解除联动后可调整';
    split.addEventListener('change',()=>{
      const v=split.valueAsNumber;if(!Number.isFinite(v)){split.value=model(api.getState()).split.toFixed(3);return;}
      end();api.action('调整六色轮盘明暗分界',state=>{const m=model(state);m.split=clamp(v,0,1);state.color.refractionWheel=m;});
      split.value=model(api.getState()).split.toFixed(3);
    });
    split.addEventListener('keydown',e=>{if(e.key==='Enter')split.blur();});
    const icon=svg('svg',{viewBox:'0 0 24 24','aria-hidden':'true'});icon.append(svg('path',{d:'M10 14l4-4m-5 5-1 1a3.5 3.5 0 0 1-5-5l4-4a3.5 3.5 0 0 1 5 0m0 10a3.5 3.5 0 0 0 5 0l4-4a3.5 3.5 0 0 0-5-5l-1 1'}));link.append(icon);
    link.addEventListener('click',()=>{
      end();
      api.action('切换六色轮盘联动',state=>{
        const m=model(state);m.linked=!m.linked;
        if(m.linked)m[activeSide==='low'?'high':'low']=m[activeSide].map(p=>({...p}));
        state.color.refractionWheel=m;
      });
      sync(api.getState());
    });
    function end(){
      if(!gesture)return;
      const {owner,label}=gesture;gesture=null;
      if(owner===api.getState())api.commit(label);
    }
    function start(wheel,i,id){
      end();selected=i;activeSide=wheel.side;api.begin();
      gesture={owner:api.getState(),wheel,i,id,origin:model(api.getState())[wheel.side][i],label:'调整'+bands[i]+'色轮盘'};
      sync(api.getState());
    }
    function set(p){
      const g=gesture;if(!g||g.owner!==api.getState())return;
      const m=model(g.owner),old=m[g.wheel.side][g.i];
      if(Math.abs(old.h-p.h)<1e-8&&Math.abs(old.s-p.s)<1e-8)return;
      api.update(state=>{
        const updated=model(state);
        for(const side of sides)if(updated.linked||side===g.wheel.side){
          const nodes=updated[side].slice();nodes[g.i]={...p};updated[side]=nodes;
        }
        state.color.refractionWheel=updated;
      });
      sync(api.getState());
    }
    function sync(state){
      if(gesture&&gesture.owner!==state){
        const {wheel,id}=gesture;gesture=null;
        if(id!==null&&wheel.plot.hasPointerCapture(id))wheel.plot.releasePointerCapture(id);
      }
      const m=model(state);
      link.setAttribute('aria-pressed',String(m.linked));
      link.setAttribute('aria-label',m.linked?'解除双盘联动':'联动两盘');
      split.disabled=m.linked;
      if(document.activeElement!==split)split.value=m.split.toFixed(3);
      for(const w of wheels){
        const points=m[w.side];
        const positions=points.map((p,i)=>{
          const pos=position(p),node=w.nodes[i],line=w.spokes[i];
          node.setAttribute('cx',pos.x);node.setAttribute('cy',pos.y);
          line.setAttribute('x2',pos.x);line.setAttribute('y2',pos.y);
          node.classList.toggle('rf-selected',selected===i);
          node.setAttribute('aria-valuenow',Math.round(100*p.s));
          node.setAttribute('aria-valuetext','H '+Math.round(wrap(p.h))%360+'°，S '+Math.round(100*p.s)+'%');
          return pos.x+','+pos.y;
        });
        w.polygon.setAttribute('points',positions.join(' '));
        const p=points[selected];w.select.value=String(selected);
        w.out.textContent='H '+(Math.round(wrap(p.h))%360)+'°  ·  S '+Math.round(100*p.s)+'%';
      }
    }
    function addWheel(side){
      const title=side==='low'?'阴影':'高光';
      const slot=el('div','rf-wheel');slot.dataset.wheel=side;
      const header=el('div','rf-head'),label=el('span','rf-kind',title),read=el('div','rf-values'),select=el('select','rf-band-select');
      select.setAttribute('aria-label',title+'的选中颜色');
      bands.forEach((b,i)=>{const op=el('option','',b);op.value=i;select.append(op);});
      select.addEventListener('change',()=>{end();selected=Number(select.value);activeSide=side;sync(api.getState());});
      const out=el('span','rf-readout');
      read.append(select,out);header.append(label,read);
      const dial=el('div','rf-dial'),plot=svg('svg',{viewBox:'0 0 220 220',role:'group','aria-label':title+'六色轮盘'});
      const polygon=svg('polygon',{class:'rf-links'});
      const spokes=bands.map(()=>svg('line',{x1:110,y1:110,class:'rf-links'}));
      const nodes=bands.map((b,i)=>svg('circle',{r:7.2,fill:colors[i],class:'rf-node',tabindex:0,role:'slider','aria-label':title+b+'色节点','aria-valuemin':0,'aria-valuemax':333,'data-band':i}));
      plot.append(...spokes,polygon,...nodes);dial.append(plot);slot.append(header,dial);root.append(slot);
      const wheel={side,select,plot,polygon,spokes,nodes,out};wheels.push(wheel);
      function hit(e) {
        const rectangles=nodes.map(n=>n.getBoundingClientRect());
        const distances=rectangles.map(r=>Math.hypot(e.clientX-r.left-r.width/2,e.clientY-r.top-r.height/2));
        const nearest=Math.min(...distances);if(nearest>(e.pointerType==='touch'?26:18))return null;
        const i=distances[selected]<=nearest+1?selected:distances.indexOf(nearest);
        return i;
      }
      plot.addEventListener('pointerdown',e=>{
        if(!e.isPrimary||e.button!==0||gesture?.id!=null)return;
        const i=hit(e);if(i===null)return;
        e.preventDefault();nodes[i].focus({preventScroll:true});start(wheel,i,e.pointerId);
        plot.setPointerCapture(e.pointerId);
      });
      plot.addEventListener('pointermove',e=>{
        const g=gesture;if(g?.wheel!==wheel||g.id!==e.pointerId||g.owner!==api.getState())return;
        const mat=plot.getScreenCTM();if(!mat)return;
        const centre=new DOMPoint(110,110).matrixTransform(mat);
        const p=new DOMPoint(e.clientX,e.clientY).matrixTransform(mat.inverse());
        // Resolve the centre coordinate to the pointer's physical pixel, including fractional layouts.
        const halfPixel=.5/(window.devicePixelRatio||1);
        const atCentre=Math.abs(e.clientX-centre.x)<=halfPixel && Math.abs(e.clientY-centre.y)<=halfPixel;
        const x=atCentre?0:p.x-110, y=atCentre?0:110-p.y;
        const next=dragValue(model(g.owner)[side],g.i,x,y);
        if(e.ctrlKey||e.metaKey){next.h=g.origin.h;next.s=gainAt(Math.hypot(x,y)/radius);}
        if(e.shiftKey)next.s=g.origin.s;
        set(next);
      });
      for(const type of ['pointerup','pointercancel','lostpointercapture'])plot.addEventListener(type,e=>{if(gesture?.wheel===wheel&&gesture.id===e.pointerId)end();});
      plot.addEventListener('dblclick',e=>{
        const i=hit(e);if(i===null)return;
        e.preventDefault();start(wheel,i,null);set({h:constrainAngle(model(api.getState())[side],i,i*60),s:1});end();
      });
      nodes.forEach((node,i)=>{
        node.addEventListener('focus',()=>{selected=i;activeSide=side;sync(api.getState());});
        node.addEventListener('keydown',e=>{
          if(!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End'].includes(e.key)||gesture?.id!=null)return;
          e.preventDefault();if(!gesture)start(wheel,i,null);
          const nodes=model(api.getState())[side],p=nodes[i],step=e.shiftKey?10:1;
          let h=p.h,r=radiusAt(p.s);
          if(e.key==='ArrowLeft'||e.key==='ArrowRight')h=constrainAngle(nodes,i,h+(e.key==='ArrowRight'?step:-step));
          else if(e.key==='Home')r=0;
          else if(e.key==='End')r=1;
          else r=clamp(r+(e.key==='ArrowUp'?step:-step)/100,0,1);
          set({h,s:gainAt(r)});
        });
        const keyEnd=()=>{if(gesture?.wheel===wheel&&gesture.id===null)end();};
        node.addEventListener('keyup',keyEnd);node.addEventListener('blur',keyEnd);
      });
    }
    controls.append(link,split);sides.forEach(addWheel);root.append(controls);parent.append(root);sync(api.getState());
    return {sync,destroy(){end();root.remove();}};
  }
  window.StudioRefraction={mount};
})();
