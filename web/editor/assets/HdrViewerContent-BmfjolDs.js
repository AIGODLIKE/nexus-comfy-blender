import"./rolldown-runtime-CM1DJQSe.js";import{C as e,F as t,Ft as n,G as r,H as i,Kt as a,L as o,O as s,P as c,R as l,Rt as u,S as d,Tt as f,U as p,Wt as m,Yt as h,at as g,b as _,bt as v,ct as y,ot as b,ut as x,wt as S,yt as C}from"./vendor-vue-core-DyDHSBJn.js";import{r as w}from"./vendor-i18n-D_kNcftw.js";import{t as T}from"./Button-BIakO02t.js";import{Dt as E,G as D,Ht as O,L as k,Ot as A,Tt as j,W as M,et as N,f as P,ht as F,lt as ee,ot as I,p as L,st as te,tt as R,vt as z,x as B}from"./vendor-three-bxGCyHx3.js";import{n as V}from"./downloadUtil-C9JbnsOF.js";import{r as H,s as U}from"./hdrFormatUtil-BPHUtkRk.js";import{t as W}from"./histogramUtil-ChFnB6_u.js";var G=[.3127,.329],K={sRGB:{red:[.64,.33],green:[.3,.6],blue:[.15,.06],white:G},"Rec.2020":{red:[.708,.292],green:[.17,.797],blue:[.131,.046],white:G}},q=Object.keys(K),J=[1,0,0,0,1,0,0,0,1];function rgbToXyz(e){let[t,n]=e.red,[r,i]=e.green,[a,o]=e.blue,[s,c]=e.white,l=s/c,u=(1-s-c)/c,d=t*(o-i)+a*(i-n)+r*(n-o),f=l*(o-i)-r*(o-1+o*(l+u))+a*(i-1+i*(l+u)),p=l*(n-o)+t*(o-1+o*(l+u))-a*(n-1+n*(l+u)),m=l*(i-n)-t*(i-1+i*(l+u))+r*(n-1+n*(l+u)),h=f/d,g=p/d,_=m/d;return[h*t,g*r,_*a,h*n,g*i,_*o,h*(1-t-n),g*(1-r-i),_*(1-a-o)]}function multiply(e,t){let n=Array.from({length:9},()=>0);for(let r=0;r<3;r++)for(let i=0;i<3;i++){let a=0;for(let n=0;n<3;n++)a+=e[r*3+n]*t[n*3+i];n[r*3+i]=a}return n}function invert(e){let[t,n,r,i,a,o,s,c,l]=e,u=t*(a*l-o*c)-n*(i*l-o*s)+r*(i*c-a*s);if(u===0)return J;let d=1/u;return[(a*l-o*c)*d,(r*c-n*l)*d,(n*o-r*a)*d,(o*s-i*l)*d,(t*l-r*s)*d,(r*i-t*o)*d,(i*c-a*s)*d,(n*s-t*c)*d,(t*a-n*i)*d]}var Y=invert(rgbToXyz(K.sRGB));function gamutToSrgbMatrix(e){return e===`sRGB`?J:multiply(Y,rgbToXyz(K[e]))}function matchesGamut(e,t){let n=K[t],r=.01;return Math.abs(e.redX-n.red[0])<r&&Math.abs(e.redY-n.red[1])<r&&Math.abs(e.greenX-n.green[0])<r&&Math.abs(e.greenY-n.green[1])<r&&Math.abs(e.blueX-n.blue[0])<r&&Math.abs(e.blueY-n.blue[1])<r&&Math.abs(e.whiteX-n.white[0])<r&&Math.abs(e.whiteY-n.white[1])<r}function detectGamutFromChromaticities(e){return e?q.find(t=>matchesGamut(e,t))??`sRGB`:`sRGB`}var X=`
out vec2 vUv;

void main() {
  vUv = uv;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}
`,Z=`
in vec2 vUv;
out vec4 frag_color;

uniform sampler2D uImage;
uniform mat3 uGamutToSRGB;
uniform float uGain;
uniform int uChannel;
uniform bool uDither;
uniform bool uClipWarnings;
uniform vec2 uClipRange;
uniform bool uCheckerboard;
uniform float uCheckerSize;

const float CHECK_DARK_LINEAR = 0.1329;
const float CHECK_LIGHT_LINEAR = 0.3185;

float linearToS(float a) {
  float s = sign(a);
  a = abs(a);
  return s * (a < 0.0031308 ? 12.92 * a : 1.055 * pow(a, 1.0 / 2.4) - 0.055);
}

vec3 linearToSRGB(vec3 c) {
  return vec3(linearToS(c.r), linearToS(c.g), linearToS(c.b));
}

float ign(vec2 p) {
  return fract(52.9829189 * fract(0.06711056 * p.x + 0.00583715 * p.y));
}

float tent(float r) {
  float rp = sqrt(2.0 * r);
  float rn = sqrt(2.0 * r + 1.0) - 1.0;
  return (r < 0.0) ? 0.5 * rn : 0.5 * rp;
}

void main() {
  vec4 texel = texture(uImage, vUv);
  vec3 mapped = uGamutToSRGB * texel.rgb;

  vec3 selected;
  if (uChannel == 1) selected = vec3(mapped.r);
  else if (uChannel == 2) selected = vec3(mapped.g);
  else if (uChannel == 3) selected = vec3(mapped.b);
  else if (uChannel == 4) selected = vec3(texel.a);
  else if (uChannel == 5)
    selected = vec3(dot(mapped, vec3(0.2126, 0.7152, 0.0722)));
  else selected = mapped;

  vec3 exposed = selected * uGain;

  vec3 composited = exposed;
  if (uCheckerboard && uChannel == 0) {
    vec2 cell = floor(gl_FragCoord.xy / uCheckerSize);
    float check = mod(cell.x + cell.y, 2.0) == 0.0
      ? CHECK_DARK_LINEAR
      : CHECK_LIGHT_LINEAR;
    composited += (1.0 - clamp(texel.a, 0.0, 1.0)) * vec3(check);
  }

  vec3 display = linearToSRGB(composited);

  if (uDither) {
    float r = ign(gl_FragCoord.xy) - 0.5;
    display += vec3(tent(r) / 255.0);
  }

  display = clamp(display, 0.0, 1.0);

  if (uClipWarnings) {
    float zebra1 =
      mod(floor((gl_FragCoord.x + gl_FragCoord.y) / 8.0), 2.0) == 0.0 ? 0.0 : 1.0;
    float zebra2 =
      mod(floor((gl_FragCoord.x - gl_FragCoord.y) / 8.0), 2.0) == 0.0 ? 0.0 : 1.0;
    bvec3 over = greaterThan(exposed, vec3(uClipRange.y));
    bvec3 under = lessThan(exposed, vec3(uClipRange.x));
    display = mix(display, vec3(zebra1), vec3(over));
    display = mix(display, vec3(zebra2), vec3(under));
  }

  frag_color = vec4(display, 1.0);
}
`;function computeImageStats(e,t,n){let r=1/0,i=-1/0,a=0,o=0,s=0,c=0,l=0;for(let u=0;u<t;u++){let t=e(u);if(Number.isNaN(t)){c++;continue}if(!Number.isFinite(t)){l++;continue}(n!==4||u%n!==3)&&(t<r&&(r=t),t>i&&(i=t),a+=t,o+=t*t,s++)}if(s===0)return{min:0,max:0,mean:0,stdDev:0,nanCount:c,infCount:l};let u=a/s,d=Math.max(0,o/s-u*u);return{min:r,max:i,mean:u,stdDev:Math.sqrt(d),nanCount:c,infCount:l}}function computeChannelHistograms(e,t,n,r=256){let i=r-1,a=new Uint32Array(r),o=new Uint32Array(r),s=new Uint32Array(r),c=new Uint32Array(r),l=n===4?new Uint32Array(r):null,accumulate=(e,t)=>{if(Number.isNaN(t))return;let n=Math.floor(Math.max(0,t)*r);e[n>i?i:n]++};for(let r=0;r+n-1<t;r+=n){let t=e(r),i=n>=3?e(r+1):t,u=n>=3?e(r+2):t;accumulate(a,t),accumulate(o,i),accumulate(s,u),l&&accumulate(l,e(r+3)),accumulate(c,n>=3?.2126*t+.7152*i+.0722*u:t)}return{r:a,g:o,b:s,a:l,luminance:c}}var WebGLViewport=class{renderer;resizeObserver=null;constructor(e){this.renderer=e}observeResize(e,t){typeof ResizeObserver>`u`||(this.resizeObserver?.disconnect(),this.resizeObserver=new ResizeObserver(()=>t()),this.resizeObserver.observe(e))}disposeRenderer(){this.resizeObserver?.disconnect(),this.resizeObserver=null,this.renderer.forceContextLoss(),this.renderer.domElement.dispatchEvent(new Event(`webglcontextlost`,{bubbles:!0,cancelable:!0})),this.renderer.dispose(),this.renderer.domElement.remove()}},Q=.05,ne=64,re=8,ie=[`rgb`,`r`,`g`,`b`,`a`,`luminance`],ae={rgb:0,r:1,g:2,b:3,a:4,luminance:5};function createLoader(e){if(H(e)?.toLowerCase().endsWith(`.hdr`))return new P;let t=new L;return t.setDataType(M),t}function makeReader(e,t){return t===1016?t=>k.fromHalfFloat(e[t]):t=>e[t]}function loadHdrTexture(e){return new Promise((t,n)=>{createLoader(e).load(e,(e,n)=>{let r=n.header?.chromaticities;t({texture:e,gamut:detectGamutFromChromaticities(r)})},void 0,n)})}function useHdrViewer(){let e=n(0),t=n(!0),r=n(!1),i=n(!0),a=n(`sRGB`),o=n(`rgb`),s=n(!0),l=n(null),d=n(null),f=n(null),p=u(null),m=n(null),h=c(()=>{let e=p.value;if(!e)return null;switch(o.value){case`r`:return e.r;case`g`:return e.g;case`b`:return e.b;case`a`:return e.a;default:return e.luminance}}),g=u(null),_=null,y=null,x=null,S=null,C=null,w=null,T=null,k=1,M=!1,P=null,L=0,V=0,H=4,U=new j,W=new O;function requestRender(){!_||M||(M=!0,requestAnimationFrame(()=>{M=!1,_&&x&&S&&_.render(x,S)}))}function containerSize(){let e=g.value;return{width:e?.clientWidth||1,height:e?.clientHeight||1}}function updateProjection(){if(!S)return;let{width:e,height:t}=containerSize(),n=.5*e/t;S.left=-n,S.right=n,S.top=.5,S.bottom=-.5,S.updateProjectionMatrix()}function fitView(){if(!S)return;let{width:e,height:t}=containerSize(),n=e/t;S.zoom=Math.min(1,n/k),S.position.set(0,0,1),S.updateProjectionMatrix(),requestRender()}function applyUniforms(){if(!C)return;C.uniforms.uGain.value=2**e.value,C.uniforms.uDither.value=t.value,C.uniforms.uClipWarnings.value=r.value,C.uniforms.uCheckerboard.value=i.value,C.uniforms.uChannel.value=ae[o.value];let n=gamutToSrgbMatrix(a.value);C.uniforms.uGamutToSRGB.value.set(n[0],n[1],n[2],n[3],n[4],n[5],n[6],n[7],n[8]),requestRender()}function buildScene(){_=new B({antialias:!1,alpha:!1}),y=new WebGLViewport(_),_.outputColorSpace=R,_.setPixelRatio(window.devicePixelRatio),_.setClearColor(657930,1),x=new E,S=new F(-1,1,1,-1,.1,10),S.position.set(0,0,1),C=new A({glslVersion:D,vertexShader:X,fragmentShader:Z,uniforms:{uImage:{value:null},uGamutToSRGB:{value:new te},uGain:{value:1},uChannel:{value:0},uDither:{value:!0},uClipWarnings:{value:!1},uClipRange:{value:new O(0,1)},uCheckerboard:{value:!0},uCheckerSize:{value:re*_.getPixelRatio()}}}),w=new ee(new z(1,1),C),x.add(w)}function resize(){if(!_)return;let{width:e,height:t}=containerSize();_.setSize(e,t,!1),updateProjection(),requestRender()}function setTexture(e){if(!C||!w)return;e.colorSpace=R,e.minFilter=N,e.magFilter=N,e.needsUpdate=!0;let{width:t,height:n,data:r}=e.image;T=e,k=t/n,w.scale.set(k,1,1),C.uniforms.uImage.value=e,d.value=`${t} x ${n}`,r&&(L=t,V=n,H=r.length/(t*n),P=makeReader(r,e.type),f.value=computeImageStats(P,r.length,H),p.value=computeChannelHistograms(P,r.length,H))}async function mount(e,t){g.value=e,s.value=!0,l.value=null;try{buildScene(),e.appendChild(_.domElement),_.domElement.classList.add(`block`,`size-full`),resize(),applyUniforms(),attachInteractions(_.domElement),y.observeResize(e,resize);let{texture:n,gamut:r}=await loadHdrTexture(t);if(!C||!w){n.dispose();return}a.value=r,setTexture(n),applyUniforms(),fitView()}catch(e){l.value=e instanceof Error?e.message:String(e),dispose()}finally{s.value=!1}}function normalizeExposure(){let t=f.value?.max??0;e.value=t>0?-Math.log2(t):0}function attachInteractions(e){e.addEventListener(`wheel`,onWheel,{passive:!1}),e.addEventListener(`pointerdown`,onPointerDown),e.addEventListener(`pointermove`,onHoverMove),e.addEventListener(`pointerleave`,onHoverLeave)}function onWheel(e){if(!S)return;e.preventDefault();let t=Math.exp(-e.deltaY*.001),n=I.clamp(S.zoom*t,Q,ne);S.zoom=n,S.updateProjectionMatrix(),requestRender()}let G=null;function onPointerDown(e){S&&(G={x:e.clientX,y:e.clientY,camX:S.position.x,camY:S.position.y},window.addEventListener(`pointermove`,onPointerMove),window.addEventListener(`pointerup`,onPointerUp))}function onPointerMove(e){if(!S||!G)return;let{height:t}=containerSize(),n=1/(t*S.zoom);S.position.x=G.camX-(e.clientX-G.x)*n,S.position.y=G.camY+(e.clientY-G.y)*n,requestRender()}function onPointerUp(){G=null,window.removeEventListener(`pointermove`,onPointerMove),window.removeEventListener(`pointerup`,onPointerUp)}function onHoverMove(e){if(!S||!w||!_||G||!P)return;let t=_.domElement.getBoundingClientRect();W.x=(e.clientX-t.left)/t.width*2-1,W.y=-((e.clientY-t.top)/t.height*2-1),U.setFromCamera(W,S);let n=U.intersectObject(w).at(0);if(!n?.uv){m.value=null;return}let r=I.clamp(Math.floor(n.uv.x*L),0,L-1),i=I.clamp(Math.floor(n.uv.y*V),0,V-1),a=(i*L+r)*H;m.value={x:r,y:V-1-i,r:P(a),g:P(a+1),b:P(a+2),a:H===4?P(a+3):null}}function onHoverLeave(){m.value=null}function dispose(){window.removeEventListener(`pointermove`,onPointerMove),window.removeEventListener(`pointerup`,onPointerUp),_&&(_.domElement.removeEventListener(`wheel`,onWheel),_.domElement.removeEventListener(`pointerdown`,onPointerDown),_.domElement.removeEventListener(`pointermove`,onHoverMove),_.domElement.removeEventListener(`pointerleave`,onHoverLeave)),y?.disposeRenderer(),T?.dispose(),C?.dispose(),w?.geometry.dispose(),_=null,y=null,x=null,S=null,C=null,w=null,T=null,P=null}return v([e,t,r,i,a,o],applyUniforms),b(dispose),{exposureStops:e,dither:t,clipWarnings:r,checkerboard:i,gamut:a,channel:o,loading:s,error:l,dimensions:d,stats:f,histogram:h,pixel:m,mount,dispose,fitView,normalizeExposure}}var oe={class:`flex size-full bg-background`},se={class:`relative flex-1`},ce={key:0,class:`absolute inset-0 flex items-center justify-center`},le={key:1,role:`alert`,class:`absolute inset-0 flex flex-col items-center justify-center gap-2`},ue={class:`text-sm`},de={key:2,class:`absolute top-2 left-2 rounded-sm bg-background/80 px-2 py-1 font-mono text-xs`,"data-testid":`hdr-pixel-readout`},fe={class:`flex w-72 flex-col`,"data-testid":`hdr-viewer-sidebar`},pe={class:`flex-1 overflow-y-auto p-4`},me={class:`space-y-2`},he={class:`space-y-4 p-2`},ge={class:`flex flex-col gap-2`},_e=[`aria-label`],ve={class:`space-y-4 p-2`},ye={class:`flex flex-col gap-2`},be=[`aria-label`],xe=[`value`],Se={class:`flex flex-col gap-2`},Ce=[`aria-label`],we=[`value`],Te={class:`space-y-4 p-2`},Ee={class:`flex items-center gap-2`},De={for:`hdr-dither`,class:`cursor-pointer`},Oe={class:`flex items-center gap-2`},ke={for:`hdr-clip`,class:`cursor-pointer`},Ae={class:`flex items-center gap-2`},je={for:`hdr-checkerboard`,class:`cursor-pointer`},Me={key:0,class:`space-y-2 p-2`},Ne={viewBox:`0 0 1 1`,preserveAspectRatio:`none`,class:`aspect-3/2 w-full rounded-sm bg-secondary`},Pe=[`d`],$={key:1,class:`space-y-1 p-2 text-xs tabular-nums`},Fe={key:0,class:`flex justify-between`},Ie={class:`flex justify-between`},Le={class:`flex justify-between`},Re={class:`flex justify-between`},ze={class:`flex justify-between`},Be={key:1,class:`flex justify-between text-destructive`},Ve={key:2,class:`flex justify-between text-destructive`},He={class:`p-4`},Ue={class:`flex gap-2`},We=r({__name:`HdrViewerContent`,props:{imageUrl:{}},setup(n){let{t:r}=w(),u=useHdrViewer(),v=q,b=ie,E=C(`containerRef`),D=c(()=>{let e=u.exposureStops.value;return`${e>0?`+`:``}${e.toFixed(1)}`}),O=c(()=>u.histogram.value?W(u.histogram.value):``),k=c(()=>{switch(u.channel.value){case`r`:return`text-red-500`;case`g`:return`text-green-500`;case`b`:return`text-blue-500`;default:return`text-foreground`}}),A=c(()=>({rgb:r(`hdrViewer.channels.rgb`),r:r(`hdrViewer.channels.r`),g:r(`hdrViewer.channels.g`),b:r(`hdrViewer.channels.b`),a:r(`hdrViewer.channels.a`),luminance:r(`hdrViewer.channels.luminance`)}));function formatNum(e){return Number.isFinite(e)?Math.abs(e)>=1e3||e!==0&&Math.abs(e)<.001?e.toExponential(3):e.toFixed(4):String(e)}function handleDownload(){V(U(n.imageUrl))}return g(()=>{E.value&&u.mount(E.value,n.imageUrl)}),(n,r)=>(y(),l(`div`,oe,[t(`div`,se,[t(`div`,{ref_key:`containerRef`,ref:E,class:`absolute size-full`,"data-testid":`hdr-viewer-canvas`},null,512),m(u).loading.value?(y(),l(`div`,ce,h(n.$t(`g.loading`))+`... `,1)):m(u).error.value?(y(),l(`div`,le,[r[6]||=t(`i`,{class:`icon-[lucide--image-off] size-12`},null,-1),t(`p`,ue,h(n.$t(`hdrViewer.failedToLoad`)),1)])):o(``,!0),m(u).pixel.value?(y(),l(`div`,de,[t(`div`,null,h(m(u).pixel.value.x)+`, `+h(m(u).pixel.value.y),1),t(`div`,null,[i(h(formatNum(m(u).pixel.value.r))+` `+h(formatNum(m(u).pixel.value.g))+` `+h(formatNum(m(u).pixel.value.b))+` `,1),m(u).pixel.value.a===null?o(``,!0):(y(),l(s,{key:0},[i(h(formatNum(m(u).pixel.value.a)),1)],64))])])):o(``,!0)]),t(`div`,fe,[t(`div`,pe,[t(`div`,me,[t(`div`,he,[t(`div`,ge,[t(`label`,null,h(n.$t(`hdrViewer.exposure`))+`: `+h(D.value),1),f(t(`input`,{"onUpdate:modelValue":r[0]||=e=>m(u).exposureStops.value=e,type:`range`,min:`-10`,max:`10`,step:`0.1`,class:`w-full`,"aria-label":n.$t(`hdrViewer.exposure`)},null,8,_e),[[e,m(u).exposureStops.value,void 0,{number:!0}]])]),p(T,{variant:`secondary`,class:`w-full`,onClick:m(u).normalizeExposure},{default:S(()=>[i(h(n.$t(`hdrViewer.normalizeExposure`)),1)]),_:1},8,[`onClick`])]),t(`div`,ve,[t(`div`,ye,[t(`label`,null,h(n.$t(`hdrViewer.channel`)),1),f(t(`select`,{"onUpdate:modelValue":r[1]||=e=>m(u).channel.value=e,class:`w-full rounded-sm bg-secondary px-2 py-1`,"aria-label":n.$t(`hdrViewer.channel`)},[(y(!0),l(s,null,x(m(b),e=>(y(),l(`option`,{key:e,value:e},h(A.value[e]),9,xe))),128))],8,be),[[d,m(u).channel.value]])]),t(`div`,Se,[t(`label`,null,h(n.$t(`hdrViewer.sourceGamut`)),1),f(t(`select`,{"onUpdate:modelValue":r[2]||=e=>m(u).gamut.value=e,class:`w-full rounded-sm bg-secondary px-2 py-1`,"aria-label":n.$t(`hdrViewer.sourceGamut`)},[(y(!0),l(s,null,x(m(v),e=>(y(),l(`option`,{key:e,value:e},h(e),9,we))),128))],8,Ce),[[d,m(u).gamut.value]])])]),t(`div`,Te,[t(`div`,Ee,[f(t(`input`,{id:`hdr-dither`,"onUpdate:modelValue":r[3]||=e=>m(u).dither.value=e,type:`checkbox`,class:`size-4 cursor-pointer accent-muted-foreground`},null,512),[[_,m(u).dither.value]]),t(`label`,De,h(n.$t(`hdrViewer.dither`)),1)]),t(`div`,Oe,[f(t(`input`,{id:`hdr-clip`,"onUpdate:modelValue":r[4]||=e=>m(u).clipWarnings.value=e,type:`checkbox`,class:`size-4 cursor-pointer accent-muted-foreground`},null,512),[[_,m(u).clipWarnings.value]]),t(`label`,ke,h(n.$t(`hdrViewer.clipWarnings`)),1)]),t(`div`,Ae,[f(t(`input`,{id:`hdr-checkerboard`,"onUpdate:modelValue":r[5]||=e=>m(u).checkerboard.value=e,type:`checkbox`,class:`size-4 cursor-pointer accent-muted-foreground`},null,512),[[_,m(u).checkerboard.value]]),t(`label`,je,h(n.$t(`hdrViewer.checkerboard`)),1)])]),O.value?(y(),l(`div`,Me,[t(`label`,null,h(n.$t(`hdrViewer.histogram`)),1),(y(),l(`svg`,Ne,[t(`path`,{d:O.value,class:a(k.value),fill:`currentColor`,"fill-opacity":`0.5`,stroke:`none`},null,10,Pe)]))])):o(``,!0),m(u).stats.value?(y(),l(`div`,$,[m(u).dimensions.value?(y(),l(`div`,Fe,[t(`span`,null,h(n.$t(`hdrViewer.resolution`)),1),t(`span`,null,h(m(u).dimensions.value),1)])):o(``,!0),t(`div`,Ie,[t(`span`,null,h(n.$t(`hdrViewer.min`)),1),t(`span`,null,h(formatNum(m(u).stats.value.min)),1)]),t(`div`,Le,[t(`span`,null,h(n.$t(`hdrViewer.max`)),1),t(`span`,null,h(formatNum(m(u).stats.value.max)),1)]),t(`div`,Re,[t(`span`,null,h(n.$t(`hdrViewer.mean`)),1),t(`span`,null,h(formatNum(m(u).stats.value.mean)),1)]),t(`div`,ze,[t(`span`,null,h(n.$t(`hdrViewer.stdDev`)),1),t(`span`,null,h(formatNum(m(u).stats.value.stdDev)),1)]),m(u).stats.value.nanCount?(y(),l(`div`,Be,[t(`span`,null,h(n.$t(`hdrViewer.nan`)),1),t(`span`,null,h(m(u).stats.value.nanCount),1)])):o(``,!0),m(u).stats.value.infCount?(y(),l(`div`,Ve,[t(`span`,null,h(n.$t(`hdrViewer.inf`)),1),t(`span`,null,h(m(u).stats.value.infCount),1)])):o(``,!0)])):o(``,!0)])]),t(`div`,He,[t(`div`,Ue,[p(T,{variant:`secondary`,class:`flex-1`,onClick:m(u).fitView},{default:S(()=>[i(h(n.$t(`hdrViewer.fitView`)),1)]),_:1},8,[`onClick`]),p(T,{variant:`secondary`,class:`flex-1`,onClick:handleDownload},{default:S(()=>[i(h(n.$t(`g.downloadImage`)),1)]),_:1})])])])]))}});export{We as default};