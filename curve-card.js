(() => {
  const openState=new Map();
  const symbol=(path,extra='')=>'<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="'+path+'"/>'+extra+'</svg>';
  function action(label,icon){
    const b=document.createElement('button');b.type='button';b.className='curve-header-action';
    b.title=label;b.setAttribute('aria-label',label);b.innerHTML=icon;return b;
  }
  function attach(card,heading,key,preview,reset) {
    card.open=openState.get(key)??false;
    card.addEventListener('toggle',()=>{if(card.isConnected)openState.set(key,card.open);});
    const hold=action('按住对比当前曲线效果',symbol('M2 12s3.7-6 10-6 10 6 10 6-3.7 6-10 6S2 12 2 12Z','<circle cx="12" cy="12" r="2.6"/>'));
    let restore=null;
    function start(){
      if(restore)return;
      restore=preview();hold.dataset.held='true';
      window.addEventListener('blur',end);
      window.addEventListener('pagehide',end);
    }
    function end(){
      restore?.();restore=null;delete hold.dataset.held;
      window.removeEventListener('blur',end);
      window.removeEventListener('pagehide',end);
    }
    hold.addEventListener('pointerdown',e=>{if(!e.isPrimary||e.button!==0)return;e.preventDefault();hold.setPointerCapture(e.pointerId);start();});
    for(const name of ['pointerup','pointercancel','lostpointercapture','blur'])hold.addEventListener(name,end);
    hold.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();start();}if(e.key==='Escape')end();});
    hold.addEventListener('keyup',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();end();}});
    hold.addEventListener('click',e=>e.stopPropagation());
    const clear=action('复位当前曲线',symbol('M4 10a8 8 0 1 1 1 7M4 4v6h6'));
    clear.addEventListener('click',e=>{e.preventDefault();e.stopPropagation();reset();});
    const arrow=document.createElement('span');arrow.className='curve-card-arrow';arrow.setAttribute('aria-hidden','true');
    arrow.innerHTML=symbol('m8 5 7 7-7 7');
    heading.append(hold,clear,arrow);
  }
  window.StudioCurveCard={attach};
})();
