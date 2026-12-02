/* Native pixels for the visible portion of a magnified photograph. */
self.window=self;
importScripts('curves.js','renderer.js','host-ui.js','linear-grade.js');
const sources = new Map();
async function source(descriptor) {
  const key=descriptor.pixelsUrl;
  if(!sources.has(key)) sources.set(key,StudioLinear.load(descriptor,Infinity,{canvas:false}));
  try {return await sources.get(key);} catch(error){sources.delete(key);throw error;}
}
function readRect(image,x,y,width,height) {
  const data=new Float32Array(width*height*3);
  for(let row=0;row<height;row++){
    const start=((y+row)*image.width+x)*3;
    data.set(image.data.subarray(start,start+width*3),row*width*3);
  }
  return data;
}
async function render(descriptor,geometry,rect,view,state) {
  const image=await source(descriptor);
  const crop=StudioLinear.cropBounds(geometry,image.width,image.height);
  const x=Math.min(crop.width-1,Math.round(rect.x*crop.width/view.width));
  const y=Math.min(crop.height-1,Math.round(rect.y*crop.height/view.height));
  const right=Math.min(crop.width,Math.max(x+1,Math.round((rect.x+rect.width)*crop.width/view.width)));
  const bottom=Math.min(crop.height,Math.max(y+1,Math.round((rect.y+rect.height)*crop.height/view.height)));
  const grade=state && !StudioLinear.isNeutral(state,image.stats);
  // The widest current neighbourhood operator is halation at 2 + 100 × .18 native pixels.
  const padding=grade?20:0, left=Math.max(0,x-padding), top=Math.max(0,y-padding);
  const width=Math.min(crop.width,right+padding)-left, height=Math.min(crop.height,bottom+padding)-top;
  let data=readRect(image,crop.x+left,crop.y+top,width,height);
  if(grade) data=StudioRenderer.gradeLinear(data,width,height,state,image.stats,{x:left,y:top,width:crop.width,height:crop.height});
  const pixels=grade?readRect({data,width},x-left,y-top,right-x,bottom-y):data;
  return StudioLinear.toCanvas(pixels,right-x,bottom-y).transferToImageBitmap();
}
self.onmessage=async({data})=>{
  const {id,active,original,geometry,rect,view,state}=data;
  let after,before;
  try {
    after=await render(active,geometry,rect,view,state);
    if(original)before=await render(original,geometry,rect,view,null);
    self.postMessage({id,after,before},before?[after,before]:[after]);
  }catch(error){after?.close();before?.close();self.postMessage({id,error:error.message});}
};
