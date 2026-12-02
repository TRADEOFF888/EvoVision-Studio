(function installRenderer(global) {
  function createRenderer() {
  'use strict';
  // V4 shares displayed and rendered linear/PCHIP/cubic-Bezier curve tables.
  const CurveMath = global.StudioCurves;
  if (!CurveMath?.rgbNames || typeof CurveMath.rgbModeFor !== 'function') throw Error('Load V5 curves.js before renderer.js.');
  const LUMA = [.2126, .7152, .0722];
  const CURVES = CurveMath.names;
  const RGB_CHANNELS = CurveMath.rgbNames || ['red', 'green', 'blue'];
  const SIZE = CurveMath.tableSize;
  const clamp = (x, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, x));
  const number = (x, fallback = 0) => Number.isFinite(Number(x)) ? Number(x) : fallback;
  const mix = (a, b, t) => a + (b - a) * t;
  const decode = x => x <= .04045 ? x / 12.92 : Math.pow((x + .055) / 1.055, 2.4);
  const encode = x => x <= .0031308 ? x * 12.92 : 1.055 * Math.pow(Math.max(0, x), 1 / 2.4) - .055;
  const luminance = a => a[0] * LUMA[0] + a[1] * LUMA[1] + a[2] * LUMA[2];
  const settingsDefaults = { exposure: 0, contrast: 0, saturation: 0, temperature: 0, tint: 0, shadows: 0, highlights: 0 };
  const effectDefaults = { grain: 0, grainChroma: 0, vignette: 0, softness: 0, sharpen: 0,
    spotlight: 0, pop: 0, bias: 0, focus: 50, centerX: 50, centerY: 50,
    halation: 0, spill: 35, halationHue: 30, halationSaturation: 55,
    diffusion: 0, fog: 0, threshold: 65, protection: 0, protectionX: 50, protectionY: 50, filmResolution: 0 };
  const colorDefaults = { hue: 0, vibrance: 0, fade: 0, shadowR: 0, shadowG: 0, shadowB: 0,
    highlightR: 0, highlightG: 0, highlightB: 0, scatteringShadowHue: 210, scatteringShadow: 0,
    scatteringHighlightHue: 35, scatteringHighlight: 0, separation: 50, colorMatch: 0, colorMatchTone: 0 };
  let current = null;

  const curveAt = (models, name, x) => CurveMath.sampleTable(models[name].table, x);
  function wheelBands(wheel) {
    if (!wheel) return null;
    const table = new Float32Array(24);
    let active = false;
    for (const [side, key] of ['low','high'].entries()) {
      const nodes = wheel[key];
      if (!Array.isArray(nodes) || nodes.length !== 6) return null;
      for (let i = 0; i < 6; i++) {
        const h = number(nodes[i]?.h, i * 60), s = clamp(number(nodes[i]?.s, 1), 0, 10 / 3);
        const offset = (h - i * 60) / 360, j = 4 * i + 2 * side;
        table[j] = offset; table[j + 1] = s;
        if (Math.abs(offset) > 1e-9 || Math.abs(s - 1) > 1e-9) active = true;
      }
    }
    return active ? table : null;
  }

  function normalize(state) {
    state = state || {};
    const settings = {}, effects = {}, color = {};
    for (const [key, fallback] of Object.entries(settingsDefaults)) settings[key] = clamp(number(state.settings?.[key], fallback), key === 'exposure' ? -3 : -100, key === 'exposure' ? 3 : 100);
    for (const [key, fallback] of Object.entries(effectDefaults)) effects[key] = clamp(number(state.effects?.[key], fallback), ['bias', 'filmResolution'].includes(key) ? -100 : 0, key === 'halationHue' ? 360 : 100);
    for (const [key, fallback] of Object.entries(colorDefaults)) {
      const signed = ['hue', 'vibrance', 'shadowR', 'shadowG', 'shadowB', 'highlightR', 'highlightG', 'highlightB'].includes(key);
      color[key] = clamp(number(state.color?.[key], fallback), key === 'hue' ? -180 : signed ? -100 : 0,
        key === 'hue' ? 180 : key.endsWith('Hue') ? 360 : 100);
    }
    for (const name of ['refractionHue', 'refractionSaturation', 'refractionDensity']) color[name] = Array.from({ length: 6 }, (_, i) => clamp(number(state.color?.[name]?.[i]), -100, 100));
    color.wheelBands = wheelBands(state.color?.refractionWheel);
    color.wheelSplit = clamp(number(state.color?.refractionWheel?.split,.5));
    color.matchStats = state.color?.matchStats || null;
    const curves = Object.fromEntries(CURVES.map(name => [name, CurveMath.normalize(state.curves?.[name], name)]));
    const curveInterpolation = Object.fromEntries(CURVES.map(name => [name, CurveMath.modeFor(state, name)]));
    const curveModels = Object.fromEntries(CURVES.map(name => [name, CurveMath.compile(curves[name], curveInterpolation[name], name)]));
    const rgbCurves = Object.fromEntries(RGB_CHANNELS.map(name => [name, CurveMath.normalize(state.rgbCurves?.[name], name)]));
    const rgbCurveInterpolation = Object.fromEntries(RGB_CHANNELS.map(name => [name, CurveMath.rgbModeFor(state, name)]));
    const rgbActive = RGB_CHANNELS.map(name => rgbCurves[name].some(([x, y]) => Math.abs(y - x) > 1e-9));
    const rgbCurveModels = Object.fromEntries(RGB_CHANNELS.map((name, i) => [name, rgbActive[i] ? CurveMath.compile(rgbCurves[name], rgbCurveInterpolation[name], name) : null]));
    return { settings, effects, color, curves, curveInterpolation, curveModels, rgbCurves, rgbCurveInterpolation, rgbActive, rgbCurveModels };
  }

  function hsv(rgb) {
    const hi = Math.max(...rgb), lo = Math.min(...rgb), d = hi - lo;
    let h = 0;
    if (d > 1e-9) h = hi === rgb[0] ? ((rgb[1] - rgb[2]) / d + 6) % 6 : hi === rgb[1] ? (rgb[2] - rgb[0]) / d + 2 : (rgb[0] - rgb[1]) / d + 4;
    return [h / 6, hi > 0 ? d / hi : 0, hi];
  }
  function rgbFromHSV(h, s, v) {
    h = ((h % 1) + 1) % 1;
    const a = [0, 4, 2].map(offset => clamp(Math.abs(((h * 6 + offset) % 6) - 3) - 1));
    return a.map(x => v * mix(1, x, clamp(s)));
  }
  const hueColor = degrees => rgbFromHSV(degrees / 360, 1, 1);

  function getSourceStats(c) {
    if (c.stats) return c.stats;
    const small = document.createElement('canvas'), ratio = Math.min(1, 192 / Math.max(c.width, c.height));
    small.width = Math.max(1, Math.round(c.width * ratio)); small.height = Math.max(1, Math.round(c.height * ratio));
    const ctx = small.getContext('2d', { willReadFrequently: true }); ctx.drawImage(c.source, 0, 0, small.width, small.height);
    const data = ctx.getImageData(0, 0, small.width, small.height).data, sum = [0, 0, 0], square = [0, 0, 0];
    let count = 0, ly = 0, ly2 = 0;
    for (let i = 0; i < data.length; i += 4) {
      if (!data[i + 3]) continue;
      let y = 0;
      for (let ch = 0; ch < 3; ch++) { sum[ch] += data[i + ch]; square[ch] += data[i + ch] ** 2; y += data[i + ch] * LUMA[ch]; }
      ly += y; ly2 += y * y; count++;
    }
    count = Math.max(count, 1);
    c.stats = { mean: sum.map(v => v / count), std: square.map((v, i) => Math.sqrt(Math.max(0, v / count - (sum[i] / count) ** 2))),
      lumaMean: ly / count, lumaStd: Math.sqrt(Math.max(0, ly2 / count - (ly / count) ** 2)) };
    return c.stats;
  }

  function getRGBDistribution(options) {
    const c = current;
    if (!c?.source) return null;
    options = options || {};
    const bins = clamp(Math.round(number(options.bins, 256)), 16, 512);
    const maximum = Number.isFinite(Number(options.maxSamples)) && Number(options.maxSamples) > 0 ? Math.max(1, Math.floor(Number(options.maxSamples))) : Infinity;
    const maximumEdge = Number.isFinite(Number(options.maxEdge)) && Number(options.maxEdge) > 0 ? Math.max(1, Math.floor(Number(options.maxEdge))) : Infinity;
    let step = Math.max(1, Math.ceil(Math.max(c.width, c.height) / maximumEdge), Math.ceil(Math.sqrt(c.width * c.height / maximum)));
    while (Math.ceil(c.width / step) * Math.ceil(c.height / step) > maximum) step++;
    const key = bins + ':' + step;
    if (!c.distributions) c.distributions = new Map();
    let cached = c.distributions.get(key);
    if (!cached) {
      // Read the retained input canvas, never the GPU output. Reuse it for CPU fallback.
      if (!c.sourcePixels) c.sourcePixels = c.source.getContext('2d', { willReadFrequently: true }).getImageData(0, 0, c.width, c.height);
      const pixels = c.sourcePixels.data, counts = RGB_CHANNELS.map(() => Array(bins).fill(0));
      let pixelCount = 0;
      for (let y = 0; y < c.height; y += step) for (let x = 0; x < c.width; x += step) {
        const i = (y * c.width + x) * 4;
        if (!pixels[i + 3]) continue;
        for (let channel = 0; channel < 3; channel++) counts[channel][Math.min(bins - 1, Math.floor(pixels[i + channel] * bins / 256))]++;
        pixelCount++;
      }
      const peak = Math.max(1, ...counts.flat());
      cached = { counts, peak, pixelCount, step, bins }; c.distributions.set(key, cached);
      c.distributionCalculations = (c.distributionCalculations || 0) + 1;
      if (c.distributions.size > 8) c.distributions.delete(c.distributions.keys().next().value);
    }
    const counts = Object.fromEntries(RGB_CHANNELS.map((name, i) => [name, cached.counts[i].slice()]));
    return { scope: 'setSource input', label: cached.step > 1 ? '当前输入 RGB 像素抽样分布' : '当前输入 RGB 全量分布',
      domain: 'sRGB encoded bytes, 0..255; before this renderer\'s edits', sourceRevision: c.sourceVersion,
      width: c.width, height: c.height, bins: cached.bins, counts,
      normalized: Object.fromEntries(RGB_CHANNELS.map(name => [name, counts[name].map(value => value / cached.peak)])),
      pixelCount: cached.pixelCount, peak: cached.peak, sampled: cached.step > 1, sampleStep: cached.step,
      sampleWidth: Math.ceil(c.width / cached.step), sampleHeight: Math.ceil(c.height / cached.step),
      alphaPolicy: 'Ignore fully transparent pixels; count each remaining source pixel once.',
      cacheKey: c.sourceVersion + ':' + key };
  }

  function matchParameters(c, state) {
    const reference = state.color.matchStats, valid = reference && Array.isArray(reference.mean) && reference.mean.length === 3 && reference.mean.every(Number.isFinite);
    if (!valid || !(state.color.colorMatch || state.color.colorMatchTone)) return { gain: [1, 1, 1], offset: [0, 0, 0], amounts: [0, 0], tone: [1, 0] };
    const source = getSourceStats(c), gain = [0, 1, 2].map(i => clamp(number(reference.std?.[i], source.std[i]) / Math.max(source.std[i], 4), .5, 2));
    const offset = gain.map((v, i) => clamp(reference.mean[i] / 255 - source.mean[i] / 255 * v, -.5, .5));
    const toneGain = clamp(number(reference.lumaStd, source.lumaStd) / Math.max(source.lumaStd, 4), .5, 2);
    const refY = number(reference.lumaMean, luminance(reference.mean));
    return { gain, offset, amounts: [state.color.colorMatch / 100, state.color.colorMatchTone / 100], tone: [toneGain, clamp(refY / 255 - source.lumaMean / 255 * toneGain, -.5, .5)] };
  }

  function workingFrame(c) {
    if (!c.interactive || !c.interactiveEdge) return c;
    const edge = c.interactiveEdge;
    const ratio = Math.min(1, edge / Math.max(c.width, c.height));
    if (ratio === 1) return c;
    const width = Math.max(1, Math.round(c.width * ratio)), height = Math.max(1, Math.round(c.height * ratio));
    if (!c.proxy || c.proxy.sourceVersion !== c.sourceVersion || c.proxy.width !== width || c.proxy.height !== height) {
      const source = document.createElement('canvas'); source.width = width; source.height = height;
      const ctx = source.getContext('2d', { willReadFrequently: true }); ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(c.source, 0, 0, width, height);
      c.proxy = { source, width, height, sourceVersion: c.sourceVersion, sourcePixels: null };
      if (c.linear) c.proxy.linear = global.StudioLinear.resize(c.linear, c.width, c.height, width, height);
    }
    return c.proxy;
  }

  function noiseByte(x, y, seed) {
    let h = Math.imul(x + seed, 374761393) + Math.imul(y + seed * 17, 668265263) | 0;
    h = Math.imul(h ^ h >>> 13, 1274126177);
    return (h ^ h >>> 16) >>> 24;
  }
  function ensureNoise(c, frame) {
    if (!c.noiseCanvas) {
      const noise = document.createElement('canvas'); noise.width = c.width; noise.height = c.height;
      const ctx = noise.getContext('2d'), image = ctx.createImageData(c.width, c.height);
      for (let y = 0; y < c.height; y++) for (let x = 0; x < c.width; x++) {
        const i = (y * c.width + x) * 4; image.data[i] = noiseByte(x, y, 20261111); image.data[i + 1] = noiseByte(x, y, 20261112); image.data[i + 2] = noiseByte(x, y, 20261113); image.data[i + 3] = 255;
      }
      ctx.putImageData(image, 0, 0); c.noiseCanvas = noise;
    }
    if (frame === c) return c.noiseCanvas;
    if (!frame.noiseCanvas) {
      frame.noiseCanvas = document.createElement('canvas'); frame.noiseCanvas.width = frame.width; frame.noiseCanvas.height = frame.height;
      const ctx = frame.noiseCanvas.getContext('2d', { willReadFrequently: true }); ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(c.noiseCanvas, 0, 0, frame.width, frame.height);
    }
    return frame.noiseCanvas;
  }

  function neutralLook(state, matching, ignoreExposure, ignoreSpatial = false) {
    if (state.color.wheelBands) return false;
    if (state.rgbActive.some(Boolean)) return false;
    if (Object.entries(state.settings).some(([key, value]) => value !== 0 && !(ignoreExposure && ['exposure', 'temperature', 'tint'].includes(key)))) return false;
    if (!ignoreSpatial && ['grain', 'vignette', 'softness', 'sharpen', 'spotlight', 'pop', 'bias', 'halation', 'diffusion', 'fog', 'filmResolution'].some(key => state.effects[key] !== 0)) return false;
    if (['hue', 'vibrance', 'fade', 'shadowR', 'shadowG', 'shadowB', 'highlightR', 'highlightG', 'highlightB', 'scatteringShadow', 'scatteringHighlight'].some(key => state.color[key] !== 0)) return false;
    if (['refractionHue', 'refractionSaturation', 'refractionDensity'].some(key => state.color[key].some(value => value !== 0)) || matching.amounts.some(Boolean)) return false;
    return CURVES.every(name => state.curves[name].every(([x, y]) => Math.abs(y - (name === 'contrast' ? x : .5)) < 1e-9));
  }

  const vertex = 'attribute vec2 position; varying vec2 uv; void main(){uv=position*.5+.5;gl_Position=vec4(position,0.,1.);}';
  const fragment = `precision highp float;
varying vec2 uv;
uniform sampler2D photo, curveData, grainData;
uniform vec2 imageSize,nativeSize;
uniform vec4 adjust0, adjust1, effect0, effect1, effect2, effect3, effect4, effect5;
uniform vec4 grade0, shadowGrade, highlightGrade, splitGrade;
uniform vec3 matchGain, matchOffset;
uniform vec4 matchTone;
uniform float hueBand[6], saturationBand[6], densityBand[6];
uniform vec4 wheelBand[6];
const vec3 Y=vec3(.2126,.7152,.0722);
float srgb(float x){return x<=.0031308?12.92*x:1.055*pow(max(x,0.),1./2.4)-.055;}
float linear(float x){return x<=.04045?x/12.92:pow(max((x+.055)/1.055,0.),2.4);}
vec3 dec(vec3 x){return vec3(linear(x.r),linear(x.g),linear(x.b));}
vec3 enc(vec3 x){return vec3(srgb(x.r),srgb(x.g),srgb(x.b));}
vec3 hsv2rgb(vec3 c){vec3 p=abs(fract(c.xxx+vec3(0.,2./3.,1./3.))*6.-3.);return c.z*mix(vec3(1.),clamp(p-1.,0.,1.),c.y);}
vec3 rgb2hsv(vec3 c){float hi=max(c.r,max(c.g,c.b)),lo=min(c.r,min(c.g,c.b)),d=hi-lo,h=0.;if(d>1.e-8){if(hi==c.r)h=mod((c.g-c.b)/d+6.,6.);else if(hi==c.g)h=(c.b-c.r)/d+2.;else h=(c.r-c.g)/d+4.;}return vec3(h/6.,hi>0.?d/hi:0.,hi);}
float curve(float x,int channel){float p=clamp(x,0.,1.)*${SIZE - 1}.,a=floor(p);vec2 at=vec2((a+.5)/${SIZE}.,channel<4?.25:.75);vec4 one=texture2D(curveData,at),two=texture2D(curveData,vec2((min(a+1.,${SIZE - 1}.)+.5)/${SIZE}.,at.y));vec4 v=mix(one,two,p-a);if(channel==0)return v.r;if(channel==1)return v.g;if(channel==2)return v.b;if(channel==3)return v.a;if(channel==4)return v.r;return v.g;}
vec3 sampleLinear(vec2 at){return dec(texture2D(photo,clamp(at,vec2(0.),vec2(1.))).rgb);}
vec3 blurAt(vec2 radius,float threshold){vec3 a=vec3(0.);for(int y=-1;y<=1;y++){for(int x=-1;x<=1;x++){float w=(x==0?.5:.25)*(y==0?.5:.25);vec3 v=sampleLinear(uv+vec2(float(x),float(y))*radius);if(threshold>=0.)v*=max(dot(v,Y)-threshold,0.)/max(dot(v,Y),1.e-6);a+=v*w;}}return a;}
void main(){
 vec4 source=texture2D(photo,uv);vec3 encoded=source.rgb;
 vec3 delta=encoded*matchGain+matchOffset-encoded;encoded+=matchTone.z*(delta-vec3(dot(delta,Y)));
 float ey=dot(encoded,Y);encoded+=matchTone.w*(ey*matchTone.x+matchTone.y-ey);
 vec3 exposureGain=exp2(vec3(adjust0.x+.0035*adjust0.w+.0014*adjust1.x,adjust0.x-.0014*adjust1.x,adjust0.x-.0035*adjust0.w+.0014*adjust1.x));
 vec3 signedInput=dec(encoded)*exposureGain;
 vec3 signedResidual=min(signedInput,vec3(0.)),rgb=max(signedInput,vec3(0.));
 float y=max(dot(rgb,Y),0.);float target=.184*pow(max(y,1.e-8)/.184,exp2(adjust0.y/100.));
 target*=exp2(adjust1.y/100.*exp(-y/.18)+adjust1.z/100.*y/(y+.65));rgb*=y>0.?target/y:1.;
 y=max(dot(rgb,Y),0.);float x=clamp(srgb(y),0.,1.);
 rgb*=exp2((curve(x,0)-.5)*4.-(curve(x,2)-.5)*1.5);
 y=max(dot(rgb,Y),0.);float ey2=srgb(y),cy=linear(curve(clamp(ey2,0.,1.),1)+max(ey2-1.,0.));rgb*=y>0.?cy/y:1.;
 y=max(dot(rgb,Y),0.);float sat=(1.+adjust0.z/100.)*exp2((curve(x,3)-.5)*2.+(curve(x,5)-.5)*2.);
 vec3 hc=rgb2hsv(max(rgb,0.));sat*=1.+grade0.y/100.*.8*(1.-hc.y);rgb=max(vec3(y)+(rgb-vec3(y))*sat,0.);
 hc=rgb2hsv(rgb);float dh=grade0.x/360.,ds=0.,dd=0.;for(int i=0;i<6;i++){float distance=min(abs(hc.x-float(i)/6.),1.-abs(hc.x-float(i)/6.));float weight=max(1.-distance*6.,0.);dh+=hueBand[i]/1200.*weight;ds+=saturationBand[i]/100.*weight;dd+=densityBand[i]/100.*weight;}
 hc.x=fract(hc.x+dh+1.);hc.y=clamp(hc.y*exp2(ds),0.,1.);
 if(grade0.w>.5){
  vec4 mapped=vec4(0.);for(int i=0;i<6;i++){float d=abs(hc.x-float(i)/6.);mapped+=wheelBand[i]*max(1.-min(d,1.-d)*6.,0.);}
  float tone=smoothstep(max(0.,splitGrade.z-.16),min(1.,splitGrade.z+.16),clamp(srgb(max(dot(rgb,Y),0.)),0.,1.));
  vec2 hs=mix(mapped.xy,mapped.zw,tone);hc.x=fract(hc.x+hs.x);hc.y=clamp(hc.y*hs.y,0.,1.);
 }
 rgb=hsv2rgb(hc)*exp2(-dd*.5);
 y=max(dot(rgb,Y),0.);float high=smoothstep(.15+splitGrade.w*.002,.5+splitGrade.w*.003,y),low=1.-high;
 rgb*=exp2(shadowGrade.rgb*low*.006+highlightGrade.rgb*high*.006);
 vec3 shadow=hsv2rgb(vec3(fract(shadowGrade.a/360.),1.,1.)),light=hsv2rgb(vec3(fract(highlightGrade.a/360.),1.,1.));
 shadow*=y/max(dot(shadow,Y),.01);light*=y/max(dot(light,Y),.01);rgb=mix(rgb,shadow,splitGrade.x/100.*low*.35);rgb=mix(rgb,light,splitGrade.y/100.*high*.35);
 rgb+=max(rgb-vec3(.15),0.)*(curve(x,4)-.5);
 rgb+=signedResidual;
 float longest=max(imageSize.x,imageSize.y);vec2 pixel=1./nativeSize,viewUV=vec2(uv.x,1.-uv.y);
 float blurRadius=1.+effect0.z*.05+effect2.x*.08+max(-effect4.w,0.)*.03;
 bool needsBlur=effect0.z>0.||effect2.x>0.||abs(effect4.w)>0.||effect0.w>0.||effect1.y>0.;
 vec3 blurred=needsBlur?blurAt(pixel*blurRadius,-1.)*exp2(adjust0.x):vec3(0.);
 float protect=1.-effect3.x/100.*exp(-dot((viewUV-effect3.yz/100.)*imageSize/longest*2.,(viewUV-effect3.yz/100.)*imageSize/longest*2.)/ .055);
 float soft=clamp(effect0.z/100.*.75+effect2.x/100.*.35+max(-effect4.w,0.)/100.*.45,0.,.85)*protect;
 rgb=mix(rgb,blurred,soft);rgb+= (sampleLinear(uv)*exp2(adjust0.x)-blurred)*(effect0.w/100.*1.1+effect1.y/100.*.5+max(effect4.w,0.)/100.*.6)*protect;
 if(effect1.x>0.||abs(effect1.z)>0.){vec2 d=(viewUV-effect4.xy/100.)*imageSize/longest*2.;float falloff=exp(-dot(d,d)/( .04+effect4.z/100.*.75));rgb*=exp2((effect1.x/100.*.8+effect1.z/100.)*falloff*protect);}
 vec2 centered=(uv-.5)*2.;rgb*=exp(-dot(centered,centered)*effect0.y/100.*.65);
 if(effect2.y>0.){vec3 halo=blurAt(pixel*(2.+effect2.z*.18),.04+effect5.x*.0075)*exp2(adjust0.x);vec3 tint=mix(vec3(1.),hsv2rgb(vec3(effect2.w/360.,1.,1.)),effect5.y/100.);rgb+=halo*tint*effect2.y/100.*.55*protect;}
 rgb=mix(rgb,vec3(.18)+rgb*.75,effect3.w/100.*.7*protect);rgb=mix(rgb,vec3(.06)+rgb*.88,grade0.z/100.);
 if(effect0.x>0.){vec3 cn=texture2D(grainData,uv).rgb-.5;vec3 noise=mix(vec3(cn.r),cn,effect5.z/100.);rgb+=noise*effect0.x/100.*.045*sqrt(max(dot(rgb,Y),.03));}
 gl_FragColor=vec4(clamp(enc(max(rgb,0.)),0.,1.),source.a);
}`;

  function fragmentWithRGB() {
    const hook = ' rgb+=signedResidual;';
    if (!fragment.includes(hook)) throw Error('RGB curve insertion point unavailable.');
    const helper = `uniform sampler2D rgbCurveData;
uniform vec3 rgbCurveActive;
float applyRGBChannel(float value,int channel){
 float encoded=srgb(max(value,0.)),p=clamp(encoded,0.,1.)*${SIZE - 1}.,a=floor(p);
 vec4 one=texture2D(rgbCurveData,vec2((a+.5)/${SIZE}.,.5));
 vec4 two=texture2D(rgbCurveData,vec2((min(a+1.,${SIZE - 1}.)+.5)/${SIZE}.,.5));
 vec4 sampled=mix(one,two,p-a);float mapped=channel==0?sampled.r:channel==1?sampled.g:sampled.b;
 return linear(mapped+max(encoded-1.,0.));
}
`;
    const apply = ` if(rgbCurveActive.r>.5)rgb.r=applyRGBChannel(rgb.r,0);
 if(rgbCurveActive.g>.5)rgb.g=applyRGBChannel(rgb.g,1);
 if(rgbCurveActive.b>.5)rgb.b=applyRGBChannel(rgb.b,2);
`;
    // The legacy fragment is not changed or recompiled when RGB is absent/identity.
    return fragment.replace('void main(){', helper + 'void main(){').replace(hook, apply + hook);
  }

  function createGPU(c) {
    const canvas = document.createElement('canvas');
    const attributes = { alpha: true, premultipliedAlpha: false, antialias: false, depth: false, stencil: false, preserveDrawingBuffer: true };
    let gl = canvas.getContext('webgl2', attributes), version = 2;
    if (!gl) { gl = canvas.getContext('webgl', attributes); version = 1; }
    if (!gl || version === 1 && !gl.getExtension('OES_texture_float')) return null;
    function shader(type, code) {
      if (version === 2) code = '#version 300 es\n' + code.replace(/attribute /g, 'in ').replace(/varying /g, type === gl.VERTEX_SHADER ? 'out ' : 'in ').replace(/texture2D\(/g, 'texture(').replace(/gl_FragColor/g, 'outputColor');
      if (version === 2 && type === gl.FRAGMENT_SHADER) code = code.replace('precision highp float;', 'precision highp float;\nout vec4 outputColor;');
      const part = gl.createShader(type); gl.shaderSource(part, code); gl.compileShader(part);
      if (!gl.getShaderParameter(part, gl.COMPILE_STATUS)) { const message = gl.getShaderInfoLog(part); gl.deleteShader(part); throw Error('WebGL shader: ' + message); }
      return part;
    }
    const program = gl.createProgram(), vs = shader(gl.VERTEX_SHADER, vertex), fs = shader(gl.FRAGMENT_SHADER, fragment);
    gl.attachShader(program, vs); gl.attachShader(program, fs); gl.linkProgram(program); gl.deleteShader(vs); gl.deleteShader(fs);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw Error('WebGL linking failed');
    gl.useProgram(program);
    const buffer = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]), gl.STATIC_DRAW);
    const position = gl.getAttribLocation(program, 'position'); gl.enableVertexAttribArray(position); gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
    function texture(unit) {
      const tex = gl.createTexture(); gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE); return tex;
    }
    const photo = texture(0), curves = texture(1), grain = texture(2), uniforms = {};
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([128, 128, 128, 255]));
    const names = ['photo', 'curveData', 'grainData', 'imageSize', 'nativeSize', 'adjust0', 'adjust1', 'effect0', 'effect1', 'effect2', 'effect3', 'effect4', 'effect5', 'grade0', 'shadowGrade', 'highlightGrade', 'splitGrade', 'matchGain', 'matchOffset', 'matchTone', 'hueBand[0]', 'saturationBand[0]', 'densityBand[0]'];
    names.push('wheelBand[0]');
    names.forEach(name => { uniforms[name] = gl.getUniformLocation(program, name); });
    gl.uniform1i(uniforms.photo, 0); gl.uniform1i(uniforms.curveData, 1); gl.uniform1i(uniforms.grainData, 2); gl.disable(gl.BLEND); gl.disable(gl.DITHER);
    const debug = gl.getExtension('WEBGL_debug_renderer_info'), renderer = debug ? String(gl.getParameter(debug.UNMASKED_RENDERER_WEBGL)) : '';
    const gpu = { canvas, gl, program, photo, curves, grain, buffer, uniforms, version, uploaded: null, noiseUploaded: null, curveKey: null,
      software: /swiftshader|software|llvmpipe|basic render/i.test(renderer), renderer };
    gpu.selectProgram = function (withRGB) {
      if (withRGB && !gpu.rgbProgram) {
        const extraProgram = gl.createProgram(), extraVS = shader(gl.VERTEX_SHADER, vertex), extraFS = shader(gl.FRAGMENT_SHADER, fragmentWithRGB());
        gl.attachShader(extraProgram, extraVS); gl.attachShader(extraProgram, extraFS); gl.linkProgram(extraProgram);
        gl.deleteShader(extraVS); gl.deleteShader(extraFS);
        if (!gl.getProgramParameter(extraProgram, gl.LINK_STATUS)) { gl.deleteProgram(extraProgram); throw Error('RGB WebGL linking failed'); }
        const extraUniforms = {};
        [...names, 'rgbCurveData', 'rgbCurveActive'].forEach(name => { extraUniforms[name] = gl.getUniformLocation(extraProgram, name); });
        gpu.rgbProgram = { program: extraProgram, uniforms: extraUniforms, position: gl.getAttribLocation(extraProgram, 'position') };
        gpu.rgbCurveTexture = texture(3);
      }
      const selected = withRGB ? gpu.rgbProgram : { program, uniforms, position };
      gl.useProgram(selected.program); gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.enableVertexAttribArray(selected.position); gl.vertexAttribPointer(selected.position, 2, gl.FLOAT, false, 0, 0);
      gl.uniform1i(selected.uniforms.photo, 0); gl.uniform1i(selected.uniforms.curveData, 1); gl.uniform1i(selected.uniforms.grainData, 2);
      if (withRGB) gl.uniform1i(selected.uniforms.rgbCurveData, 3);
      return selected;
    };
    canvas.addEventListener('webglcontextlost', event => { event.preventDefault(); c.gpuError = 'WebGL context lost; Canvas CPU fallback is active.'; c.gpu = null; });
    return gpu;
  }

  function drawGPU(c, state, matching, frame) {
    const g = c.gpu, gl = g.gl, s = state.settings, e = state.effects, color = state.color;
    const withRGB = state.rgbActive.some(Boolean), selected = g.selectProgram(withRGB), u = selected.uniforms;
    if (frame.width > gl.getParameter(gl.MAX_TEXTURE_SIZE) || frame.height > gl.getParameter(gl.MAX_TEXTURE_SIZE)) throw Error('Source exceeds GPU texture size; preserving pixels with CPU fallback.');
    const frameKey = c.sourceVersion + ':' + frame.width + ':' + frame.height;
    if (g.uploaded !== frameKey) {
      g.canvas.width = frame.width; g.canvas.height = frame.height; gl.viewport(0, 0, frame.width, frame.height); gl.useProgram(selected.program);
      gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, g.photo); gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
      if (frame.linear) {
        gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
        const packed = new Float32Array(frame.width * frame.height * 4);
        for (let y = 0; y < frame.height; y++) for (let x = 0; x < frame.width; x++) {
          const src = (y * frame.width + x) * 3, dst = ((frame.height - 1 - y) * frame.width + x) * 4;
          for (let k = 0; k < 3; k++) packed[dst + k] = encode(frame.linear[src + k]);
          packed[dst + 3] = 1;
        }
        gl.texImage2D(gl.TEXTURE_2D, 0, g.version === 2 ? gl.RGBA32F : gl.RGBA, frame.width, frame.height, 0, gl.RGBA, gl.FLOAT, packed);
      } else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, frame.source);
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false); g.uploaded = frameKey;
    }
    if (e.grain && g.noiseUploaded !== frameKey) {
      gl.activeTexture(gl.TEXTURE2); gl.bindTexture(gl.TEXTURE_2D, g.grain); gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, ensureNoise(c, frame)); gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false); g.noiseUploaded = frameKey;
    }
    const curveKey = JSON.stringify([state.curves, state.curveInterpolation]);
    if (curveKey !== g.curveKey) {
      const table = new Float32Array(SIZE * 2 * 4);
      CURVES.forEach((name, channel) => { for (let i = 0; i < SIZE; i++) table[((channel < 4 ? 0 : 1) * SIZE + i) * 4 + channel % 4] = state.curveModels[name].table[i]; });
      gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, g.curves);
      gl.texImage2D(gl.TEXTURE_2D, 0, g.version === 2 ? gl.RGBA32F : gl.RGBA, SIZE, 2, 0, gl.RGBA, gl.FLOAT, table); g.curveKey = curveKey;
    }
    if (withRGB) {
      const rgbKey = JSON.stringify([state.rgbCurves, state.rgbCurveInterpolation]);
      if (rgbKey !== g.rgbCurveKey) {
        const table = new Float32Array(SIZE * 4);
        RGB_CHANNELS.forEach((name, channel) => { for (let i = 0; i < SIZE; i++) table[i * 4 + channel] = state.rgbCurveModels[name]?.table[i] ?? i / (SIZE - 1); });
        gl.activeTexture(gl.TEXTURE3); gl.bindTexture(gl.TEXTURE_2D, g.rgbCurveTexture);
        gl.texImage2D(gl.TEXTURE_2D, 0, g.version === 2 ? gl.RGBA32F : gl.RGBA, SIZE, 1, 0, gl.RGBA, gl.FLOAT, table); g.rgbCurveKey = rgbKey;
      }
      gl.uniform3fv(u.rgbCurveActive, state.rgbActive.map(value => value ? 1 : 0));
    }
    const v4 = (name, values) => gl.uniform4fv(u[name], values);
    gl.uniform2f(u.imageSize, frame.width, frame.height); gl.uniform2f(u.nativeSize, c.width, c.height);
    v4('adjust0', [s.exposure, s.contrast, s.saturation, s.temperature]); v4('adjust1', [s.tint, s.shadows, s.highlights, 0]);
    v4('effect0', [e.grain, e.vignette, e.softness, e.sharpen]); v4('effect1', [e.spotlight, e.pop, e.bias, 0]);
    v4('effect2', [e.diffusion, e.halation, e.spill, e.halationHue]); v4('effect3', [e.protection, e.protectionX, e.protectionY, e.fog]);
    v4('effect4', [e.centerX, e.centerY, e.focus, e.filmResolution]); v4('effect5', [e.threshold, e.halationSaturation, e.grainChroma, 0]);
    v4('grade0', [color.hue, color.vibrance, color.fade, color.wheelBands ? 1 : 0]);
    if (color.wheelBands) gl.uniform4fv(u['wheelBand[0]'], color.wheelBands);
    v4('shadowGrade', [color.shadowR, color.shadowG, color.shadowB, color.scatteringShadowHue]);
    v4('highlightGrade', [color.highlightR, color.highlightG, color.highlightB, color.scatteringHighlightHue]);
    v4('splitGrade', [color.scatteringShadow, color.scatteringHighlight, color.wheelSplit, color.separation]);
    gl.uniform3fv(u.matchGain, matching.gain); gl.uniform3fv(u.matchOffset, matching.offset); v4('matchTone', [...matching.tone, ...matching.amounts]);
    gl.uniform1fv(u['hueBand[0]'], color.refractionHue); gl.uniform1fv(u['saturationBand[0]'], color.refractionSaturation); gl.uniform1fv(u['densityBand[0]'], color.refractionDensity);
    gl.drawArrays(gl.TRIANGLES, 0, 6);
    if (gl.getError() !== gl.NO_ERROR) throw Error('WebGL drawing failed');
    c.out.clearRect(0, 0, c.width, c.height); c.out.imageSmoothingEnabled = true; c.out.imageSmoothingQuality = 'high';
    c.out.drawImage(g.canvas, 0, 0, c.width, c.height); c.mode = 'webgl' + g.version;
  }

  function smoothstep(a, b, v) { const t = clamp((v - a) / (b - a)); return t * t * (3 - 2 * t); }
  function exposureGains(s) {
    const warmth = .0035 * s.temperature, tint = .0014 * s.tint;
    return [2 ** (s.exposure + warmth + tint), 2 ** (s.exposure - tint), 2 ** (s.exposure - warmth + tint)];
  }
  function gradePixel(encoded, state, matching, gains) {
    const s = state.settings, color = state.color, cv = state.curveModels;
    const delta = encoded.map((v, i) => v * matching.gain[i] + matching.offset[i] - v), dy = luminance(delta);
    encoded = encoded.map((v, i) => v + matching.amounts[0] * (delta[i] - dy));
    const ey = luminance(encoded); encoded = encoded.map(v => v + matching.amounts[1] * (ey * matching.tone[0] + matching.tone[1] - ey));
    const signedInput = encoded.map((v, i) => decode(v) * gains[i]);
    let rgb = signedInput.map(v => Math.max(0, v));
    let y = Math.max(luminance(rgb), 0), target = .184 * Math.pow(Math.max(y, 1e-8) / .184, 2 ** (s.contrast / 100));
    target *= 2 ** (s.shadows / 100 * Math.exp(-y / .18) + s.highlights / 100 * y / (y + .65));
    if (y > 0) rgb = rgb.map(v => v * target / y);
    y = Math.max(luminance(rgb), 0); const x = clamp(encode(y));
    const gain = 2 ** ((curveAt(cv, 'exposure', x) - .5) * 4 - (curveAt(cv, 'density', x) - .5) * 1.5); rgb = rgb.map(v => v * gain);
    y = Math.max(luminance(rgb), 0); const ey2 = encode(y), cy = decode(curveAt(cv, 'contrast', clamp(ey2)) + Math.max(ey2 - 1, 0));
    if (y > 0) rgb = rgb.map(v => v * cy / y);
    y = Math.max(luminance(rgb), 0);
    let h = hsv(rgb.map(v => Math.max(0, v))), sat = (1 + s.saturation / 100) * 2 ** ((curveAt(cv, 'chroma', x) - .5) * 2 + (curveAt(cv, 'saturation', x) - .5) * 2);
    sat *= 1 + color.vibrance / 100 * .8 * (1 - h[1]); rgb = rgb.map(v => Math.max(0, y + (v - y) * sat)); h = hsv(rgb);
    let dh = color.hue / 360, ds = 0, dd = 0;
    for (let i = 0; i < 6; i++) { const d = Math.abs(h[0] - i / 6), w = Math.max(1 - Math.min(d, 1 - d) * 6, 0); dh += color.refractionHue[i] / 1200 * w; ds += color.refractionSaturation[i] / 100 * w; dd += color.refractionDensity[i] / 100 * w; }
    let mappedHue = h[0] + dh, mappedSat = h[1] * 2 ** ds;
    if (color.wheelBands) {
      mappedHue = ((mappedHue % 1) + 1) % 1;
      mappedSat = clamp(mappedSat);
      // Input sectors are fixed. Ordered output rays allow a sector to collapse, but never fold across its neighbour.
      const band = mappedHue * 6, index = Math.floor(band), t = band - index;
      const a = 4 * index, b = 4 * ((index + 1) % 6), table = color.wheelBands;
      const at = k => mix(table[a+k], table[b+k], t);
      const tone = smoothstep(Math.max(0,color.wheelSplit-.16),Math.min(1,color.wheelSplit+.16),clamp(encode(luminance(rgb))));
      mappedHue += mix(at(0), at(2), tone);
      mappedSat = clamp(mappedSat * mix(at(1), at(3), tone));
    }
    rgb = rgbFromHSV(mappedHue, mappedSat, h[2]).map(v => v * 2 ** (-dd * .5));
    y = Math.max(luminance(rgb), 0); const high = smoothstep(.15 + color.separation * .002, .5 + color.separation * .003, y), low = 1 - high;
    const shadow = hueColor(color.scatteringShadowHue), light = hueColor(color.scatteringHighlightHue), shadowY = Math.max(luminance(shadow), .01), lightY = Math.max(luminance(light), .01);
    rgb = rgb.map((v, i) => {
      v *= 2 ** (([color.shadowR, color.shadowG, color.shadowB][i] * low + [color.highlightR, color.highlightG, color.highlightB][i] * high) * .006);
      v = mix(v, shadow[i] * y / shadowY, color.scatteringShadow / 100 * low * .35);
      v = mix(v, light[i] * y / lightY, color.scatteringHighlight / 100 * high * .35);
      return v + Math.max(v - .15, 0) * (curveAt(cv, 'radiance', x) - .5);
    });
    if (state.rgbActive.some(Boolean)) {
      rgb = rgb.map((value, channel) => {
        if (!state.rgbActive[channel]) return value;
        const encoded = encode(Math.max(value, 0));
        return decode(CurveMath.sampleTable(state.rgbCurveModels[RGB_CHANNELS[channel]].table, clamp(encoded)) + Math.max(encoded - 1, 0));
      });
    }
    // HSV and the authored curve domains describe positive light. Carry the signed
    // extension through that block once, before spatial processing and output.
    return rgb.map((value, i) => value + Math.min(signedInput[i], 0));
  }

  function drawCPU(c, state, matching, frame, linearOutput = null) {
    const width = frame.width, height = frame.height;
    if (!frame.linear && !frame.sourcePixels) frame.sourcePixels = frame.source.getContext('2d', { willReadFrequently: true }).getImageData(0, 0, width, height);
    const src = frame.sourcePixels?.data, image = linearOutput ? null : c.out.createImageData(width, height), dst = image?.data, e = state.effects, color = state.color, s = state.settings;
    function present() {
      if (linearOutput) return;
      if (frame === c) c.out.putImageData(image, 0, 0);
      else {
        if (!frame.cpuCanvas) { frame.cpuCanvas = document.createElement('canvas'); frame.cpuCanvas.width = width; frame.cpuCanvas.height = height; }
        frame.cpuCanvas.getContext('2d').putImageData(image, 0, 0); c.out.clearRect(0, 0, c.width, c.height);
        c.out.imageSmoothingEnabled = true; c.out.imageSmoothingQuality = 'high'; c.out.drawImage(frame.cpuCanvas, 0, 0, c.width, c.height);
      }
      c.mode = 'canvas2d';
    }
    const gains = exposureGains(s);
    if (neutralLook(state, matching, true)) {
      if (frame.linear) {
        for (let pixel = 0; pixel < width * height; pixel++) {
          for (let k = 0; k < 3; k++) {
            const v = frame.linear[pixel * 3 + k] * gains[k];
            if (linearOutput) linearOutput[pixel * 3 + k] = v;
            else dst[pixel * 4 + k] = Math.round(clamp(encode(v)) * 255);
          }
          if (dst) dst[pixel * 4 + 3] = 255;
        }
        present(); return;
      }
      const tables = gains.map(g => Uint8ClampedArray.from({ length: 256 }, (_, i) => Math.round(clamp(encode(decode(i / 255) * g)) * 255)));
      for (let i = 0; i < src.length; i += 4) { dst[i] = tables[0][src[i]]; dst[i + 1] = tables[1][src[i + 1]]; dst[i + 2] = tables[2][src[i + 2]]; dst[i + 3] = src[i + 3]; }
      present(); return;
    }
    const noise = e.grain && !linearOutput ? ensureNoise(c, frame).getContext('2d', { willReadFrequently: true }).getImageData(0, 0, width, height).data : null;
    // A native inspection tile shares the full cropped image's center, grain grid and blur radius.
    const region = frame.region, fullWidth = region?.width ?? c.width, fullHeight = region?.height ?? c.height;
    const originX = region?.x ?? 0, originY = region?.y ?? 0;
    const longest = Math.max(fullWidth, fullHeight), scaleX = region ? 1 : width / c.width, scaleY = region ? 1 : height / c.height;
    const blurRadius = 1 + e.softness * .05 + e.diffusion * .08 + Math.max(-e.filmResolution, 0) * .03;
    const needBlur = e.softness || e.diffusion || e.filmResolution || e.sharpen || e.pop;
    const spatialOnly = frame.linear && neutralLook(state, matching, true, true);
    function sample(x, y) {
      const p = clamp(Math.round(y), 0, height - 1) * width + clamp(Math.round(x), 0, width - 1);
      if (frame.linear) return [frame.linear[p*3], frame.linear[p*3+1], frame.linear[p*3+2]];
      return [decode(src[p*4] / 255), decode(src[p*4+1] / 255), decode(src[p*4+2] / 255)];
    }
    function blur(x, y, radius, threshold = -1) {
      const result = [0, 0, 0];
      for (let yy = -1; yy <= 1; yy++) for (let xx = -1; xx <= 1; xx++) { const w = (xx === 0 ? .5 : .25) * (yy === 0 ? .5 : .25), a = sample(x + xx * radius * scaleX, y + yy * radius * scaleY), ly = luminance(a), k = threshold < 0 ? 1 : Math.max(ly - threshold, 0) / Math.max(ly, 1e-6); for (let ch = 0; ch < 3; ch++) result[ch] += a[ch] * w * k; }
      return result;
    }
    for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
      const i = (y * width + x) * 4, u = (originX + x + .5) / (region ? fullWidth : width), v = (originY + y + .5) / (region ? fullHeight : height);
      let rgb = spatialOnly
        ? sample(x,y).map((v,ch) => v * gains[ch])
        : gradePixel(frame.linear ? sample(x,y).map(encode) : [src[i] / 255, src[i + 1] / 255, src[i + 2] / 255], state, matching, gains);
      const protect = 1 - e.protection / 100 * Math.exp(-(((u - e.protectionX / 100) * fullWidth / longest * 2) ** 2 + ((v - e.protectionY / 100) * fullHeight / longest * 2) ** 2) / .055);
      if (needBlur) {
        const blurred = blur(x, y, blurRadius).map(a => a * 2 ** s.exposure), original = sample(x, y).map(a => a * 2 ** s.exposure);
        const soft = clamp(e.softness / 100 * .75 + e.diffusion / 100 * .35 + Math.max(-e.filmResolution, 0) / 100 * .45, 0, .85) * protect;
        rgb = rgb.map((a, ch) => mix(a, blurred[ch], soft) + (original[ch] - blurred[ch]) * (e.sharpen / 100 * 1.1 + e.pop / 100 * .5 + Math.max(e.filmResolution, 0) / 100 * .6) * protect);
      }
      if (e.spotlight || e.bias) { const r2 = ((u - e.centerX / 100) * fullWidth / longest * 2) ** 2 + ((v - e.centerY / 100) * fullHeight / longest * 2) ** 2, falloff = Math.exp(-r2 / (.04 + e.focus / 100 * .75)); rgb = rgb.map(a => a * 2 ** ((e.spotlight / 100 * .8 + e.bias / 100) * falloff * protect)); }
      if (e.vignette) { const g = Math.exp(-((u - .5) ** 2 + (v - .5) ** 2) * 4 * e.vignette / 100 * .65); rgb = rgb.map(a => a * g); }
      if (e.halation) { const halo = blur(x, y, 2 + e.spill * .18, .04 + e.threshold * .0075), tint = hueColor(e.halationHue).map(a => mix(1, a, e.halationSaturation / 100)); rgb = rgb.map((a, ch) => a + halo[ch] * 2 ** s.exposure * tint[ch] * e.halation / 100 * .55 * protect); }
      rgb = rgb.map(a => { a = mix(a, .18 + a * .75, e.fog / 100 * .7 * protect); return mix(a, .06 + a * .88, color.fade / 100); });
      if (e.grain) {
        const cn = [0,1,2].map(ch => (noise ? noise[i + ch] : noiseByte(originX+x,originY+y,20261111+ch)) / 255 - .5);
        const strength = e.grain / 100 * .045 * Math.sqrt(Math.max(luminance(rgb), .03));
        rgb = rgb.map((a, ch) => a + mix(cn[0], cn[ch], e.grainChroma / 100) * strength);
      }
      if (linearOutput) linearOutput.set(rgb,(y*width+x)*3);
      else {
        for (let ch = 0; ch < 3; ch++) dst[i + ch] = Math.round(clamp(encode(rgb[ch])) * 255);
        dst[i + 3] = src ? src[i + 3] : 255;
      }
    }
    present();
  }

  function getInfo() {
    const c = current;
    return { initialized: !!c, hasSource: !!c?.source, width: c?.width || 0, height: c?.height || 0,
      engine: c?.mode || (c?.gpu ? 'webgl' + c.gpu.version : 'canvas2d'), preview: 'SDR sRGB browser preview',
      fullSourceResolution: !c || !c.renderWidth || c.renderWidth === c.width && c.renderHeight === c.height,
      interactive: !!c?.interactive, renderWidth: c?.renderWidth || 0, renderHeight: c?.renderHeight || 0,
      previewScale: c?.width ? (c.renderWidth || c.width) / c.width : 1,
      hdrDisplay: false, webGLDevice:c?.gpu?.renderer || '', softwareWebGL:c?.gpu?.software || false,
      sourceRevision: c?.sourceVersion || 0, lastRenderMilliseconds: c?.lastMs || 0,
      curveInterpolation: Object.fromEntries(CURVES.map(name => [name, CurveMath.modeFor(c?.lastState, name)])),
      rgbCurveInterpolation: Object.fromEntries(RGB_CHANNELS.map(name => [name, CurveMath.rgbModeFor(c?.lastState, name)])),
      rgbCurveDomain: 'Per-channel display-referred sRGB encoding after core tonal/color grading, before spatial/texture and finishing fog/fade; positive above-white residual retained.',
      distributionCalculations: c?.distributionCalculations || 0,
      curveTableSize: SIZE,
      timing: 'JavaScript render-call duration; not GPU-completion or end-to-end latency.',
      grainCoordinates: 'Fixed full-source pixel field, downsampled for interactive proxies.',
      fallbackReason: c?.gpuError || null, error: c?.error || null,
      referenceMatching: 'Optional reference mean/variance approximation; no AI inference.' };
  }

  function init(canvas, options) {
    if (!canvas || typeof canvas.getContext !== 'function') throw TypeError('StudioRenderer.init requires a canvas.');
    if (current) destroy();
    const out = canvas.getContext('2d', { alpha: true, willReadFrequently: false });
    if (!out) throw Error('A readable 2D presentation canvas is required.');
    const c = current = { canvas, out, source: null, width: 0, height: 0, sourceVersion: 0, lastState: {}, interactive: false, interactiveEdge: 0, proxy: null, mode: 'canvas2d', gpu: null, gpuError: null, error: null };
    if (!options?.forceCPU) try { c.gpu = createGPU(c); if (!c.gpu) c.gpuError = 'WebGL float texture support unavailable; Canvas CPU fallback is active.'; } catch (error) { c.gpuError = error.message; }
    return api;
  }

  function setSource(image, linear = null, stats = null) {
    if (!current) throw Error('Call StudioRenderer.init first.');
    const width = image?.naturalWidth || image?.videoWidth || image?.width, height = image?.naturalHeight || image?.videoHeight || image?.height;
    if (!Number.isFinite(width) || !Number.isFinite(height) || width < 1 || height < 1) throw TypeError('setSource requires a decoded image, canvas or ImageBitmap.');
    const c = current, source = document.createElement('canvas'); source.width = width; source.height = height;
    source.getContext('2d', { willReadFrequently: true }).drawImage(image, 0, 0, width, height);
    c.linear = linear; c.source = source; c.width = width; c.height = height; c.stats = stats; c.sourcePixels = null; c.proxy = null; c.noiseCanvas = null; c.distributions = new Map(); c.sourceVersion++;
    c.canvas.width = width; c.canvas.height = height; c.error = null;
    return render(c.lastState);
  }

  function setInteractive(enabled, options) {
    if (!current) throw Error('Call StudioRenderer.init first.');
    const hadProxy = current.interactive && current.interactiveEdge > 0;
    current.interactive = !!enabled;
    // The editor keeps the same pixel grid throughout a gesture. A reduced frame
    // is only appropriate for a caller that explicitly requests a proxy size.
    current.interactiveEdge = current.interactive && Number.isFinite(options?.maxEdge)
      ? clamp(Math.round(options.maxEdge), 128, 2048) : 0;
    return current.source && (hadProxy || current.interactiveEdge) ? render(current.lastState) : getInfo();
  }

  function render(state) {
    if (!current) throw Error('Call StudioRenderer.init first.');
    const c = current; c.lastState = state || {};
    if (!c.source) return getInfo();
    const start = global.performance?.now ? performance.now() : Date.now(), normalized = normalize(state);
    try {
      const matching = matchParameters(c, normalized); let frame = workingFrame(c);
      if (neutralLook(normalized, matching, false)) {
        c.out.clearRect(0, 0, c.width, c.height); c.out.imageSmoothingEnabled = true; c.out.imageSmoothingQuality = 'high'; c.out.drawImage(frame.source, 0, 0, c.width, c.height);
        c.mode = c.gpu ? 'webgl' + c.gpu.version : 'canvas2d';
      } else if (c.gpu) {
        try { drawGPU(c, normalized, matching, frame); }
        catch (error) { c.gpuError = error.message; c.gpu = null; frame = workingFrame(c); drawCPU(c, normalized, matching, frame); }
      } else drawCPU(c, normalized, matching, frame);
      c.renderWidth = frame.width; c.renderHeight = frame.height;
      c.error = null;
    } catch (error) { c.error = error.message; throw error; }
    finally { c.lastMs = (global.performance?.now ? performance.now() : Date.now()) - start; }
    return getInfo();
  }

  function destroy() {
    if (current?.gpu) {
      const g = current.gpu;
      g.gl.deleteTexture(g.photo); g.gl.deleteTexture(g.curves); g.gl.deleteTexture(g.grain); g.gl.deleteBuffer(g.buffer); g.gl.deleteProgram(g.program);
      if (g.rgbCurveTexture) g.gl.deleteTexture(g.rgbCurveTexture);
      if (g.rgbProgram) g.gl.deleteProgram(g.rgbProgram.program);
      g.gl.getExtension('WEBGL_lose_context')?.loseContext();
    }
    current = null;
  }
  function gradeLinear(data,width,height,state,stats,region=null) {
    if (data.length !== width*height*3) throw Error('线性图像尺寸不匹配');
    const frame = { width,height,linear:data,stats,region };
    const look = normalize(state), match = matchParameters(frame,look);
    const out = new Float32Array(data.length);
    drawCPU(frame,look,match,frame,out);
    return out;
  }
  const api = { init, setSource, setInteractive, render, getInfo, getRGBDistribution, destroy, gradeLinear,
    isNeutral:(state,stats)=>{const look=normalize(state);return neutralLook(look,matchParameters({stats},look),false);},
    getSourceStats: () => current?.source ? JSON.parse(JSON.stringify(getSourceStats(current))) : null,
    toBlob: (callback, type = 'image/png', quality = .95) => { if (!current?.source) throw Error('No source image.'); if (current.interactive) setInteractive(false); current.canvas.toBlob(callback, type, quality); },
    getCanvas: () => current?.canvas || null,
    contracts: Object.freeze({ exposure: [-3, 3], basicAdjustment: [-100, 100], effectStrength: [0, 100], colorHue: [-180, 180],
      curveNames: CURVES.slice(), neutralContrast: [[0, 0], [1, 1]], neutralOtherCurves: [[0, .5], [1, .5]],
      curveInterpolation: ['linear', 'smooth', 'bezier'], missingCurveInterpolation: 'linear',
      rgbCurveChannels: RGB_CHANNELS.slice(), rgbCurveNeutral: [[0, 0], [1, 1]], missingRGBCurveInterpolation: 'linear', preview: 'SDR sRGB' }) };
  return api;
  }
  global.StudioRenderer = Object.assign(createRenderer(), { create: createRenderer });
})(typeof window !== 'undefined' ? window : globalThis);
