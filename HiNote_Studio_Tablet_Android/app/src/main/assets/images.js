'use strict';
// All geometry uses the same 1000 x 1600 page as PencilEngine.
const ImageEditor = (() => {
  const el = id => document.getElementById(id), clone = x => JSON.parse(JSON.stringify(x));
  const clamp = (n,a,b) => Math.max(a,Math.min(b,n));
  const fullCrop = () => ({left:0,top:0,right:1,bottom:1});
  let images = [], minimumPages = 1, selectedId = null, active = false, busy = false, ticket = 0, pending = null;
  let gesture = null, pointers = new Map(), crop = null, cropStart = null, frame = null, suppressMathClickUntil=0;
  let gridKey='';const previewTouches=new Map();
  const selected = () => images.find(im => im.id === selectedId && im.page === currentPage);
  const src = asset => `https://hinote.local/images/${asset}`;
  const newId = () => 'im_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2,12);
  const factor = () => .675 * zoom;
  const normalizeAngle = a => ((a % 360) + 360) % 360;
  function sanitize(list) {
    if (!Array.isArray(list) || list.length > 200) throw Error('El borrador supera 200 imágenes');
    const ids = new Set(), perPage=new Map();
    return list.map(raw => {
      if (!raw || !/^[a-zA-Z0-9_-]{1,80}$/.test(raw.id || '') || ids.has(raw.id) || !/^[a-f0-9]{64}$/.test(raw.asset || '')) throw Error('Imagen de borrador inválida');
      ids.add(raw.id);
      const im = {id:raw.id,asset:raw.asset};
      for (const [key,low,high] of [['page',0,499],['x',-3200,3200],['y',-3200,3200],['width',1,3200],['height',1,3200],['angle',-360,360],['pixelWidth',1,2560],['pixelHeight',1,2560]]) {
        if (!Number.isFinite(raw[key]) || raw[key]<low || raw[key]>high) throw Error('Transformación de imagen inválida');
        im[key]=raw[key];
      }
      if (!Number.isInteger(im.page)) throw Error('Página de imagen inválida');
      perPage.set(im.page,(perPage.get(im.page)||0)+1);if(perPage.get(im.page)>20)throw Error('Cada página admite hasta 20 imágenes');
      const c=raw.crop;
      if (!c || ![c.left,c.top,c.right,c.bottom].every(Number.isFinite) || c.left<0 || c.top<0 || c.right>1 || c.bottom>1 || c.right-c.left<.01 || c.bottom-c.top<.01) throw Error('Recorte de imagen inválido');
      im.crop={left:c.left,top:c.top,right:c.right,bottom:c.bottom}; return im;
    });
  }
  function state() { return {images:clone(images),minimumPages}; }
  function splicePages(start,remove,add){
    const delta=add-remove;
    const removed=new Set(images.filter(im=>im.page>=start&&im.page<start+remove).map(im=>im.id));
    images=images.filter(im=>!removed.has(im.id));
    for(const im of images)if(im.page>=start+remove)im.page+=delta;
    minimumPages=1;
    if(!images.some(im=>im.id===selectedId))selectedId=null;
    return removed;
  }
  function restore(data) {
    images=sanitize(data.images || []); minimumPages=1; selectedId=null;
    // Whole-document restores load their own lines. Image-only restores reuse
    // existing anchors and add any missing references to the current document.
    if(!data.lines){
      const lines=readLines(), anchors=new Set(lines.flat().map(seg=>seg.imageId));
      const missing=images.filter(im=>!anchors.has(im.id));
      if(missing.length){
        for(const im of missing)insertObject(lines,null,'imageId',im.id);
        renderLines(lines);
      }
    }
    if (typeof currentPage !== 'undefined') render();
  }
  function locate(id){
    const im=images.find(item=>item.id===id);if(!im)return;
    currentPage=im.page;window.StudioUI?.setTab('insert');drawCurrent();select(id);
  }
  function reconcile(lines){
    const ids=new Set(lines.flat().map(seg=>seg.imageId).filter(Boolean));
    if(images.every(im=>ids.has(im.id)))return;
    images=images.filter(im=>ids.has(im.id));if(!selected())selectedId=null;
    modified();
  }
  function anchor(id,point){
    const lines=readLines(),caret=insertObject(lines,point,'imageId',id);
    renderLines(lines);restoreSelection({start:caret,end:caret},false);
  }
  function count() { return Math.max(1,minimumPages,composition?.page_count||1,...images.map(im=>im.page+1)); }
  function position(node, im) {
    const k=factor(); Object.assign(node.style,{left:`${im.x*k}px`,top:`${im.y*k}px`,width:`${im.width*k}px`,height:`${im.height*k}px`,transform:`rotate(${im.angle}deg)`});
  }
  function selection() {
    const im=selected(), box=el('imageSelection'); box.classList.toggle('hidden',!active||!im||exporting||busy);
    if(im)position(box,im);positionTools();
  }
  function positionTools(){
    const bar=el('imageQuickActions'),im=selected();if(!bar)return;
    const card=el('previewWrap').closest('.previewCard'),heading=card.querySelector('.cardhead'),readout=el('imageRotationReadout');
    card.classList.remove('imageToolsDocked');if(!gesture?.image)heading.style.minHeight='';
    const visible=active&&im&&!exporting&&!busy;bar.classList.toggle('hidden',!visible);
    const rotating=!!(visible&&gesture?.image&&gesture.moved&&(gesture.type==='rotate'||(gesture.type==='pairImage'&&Math.abs(im.angle-gesture.base.angle)>.5)));
    el('previewWrap').classList.toggle('imageRotating',rotating);card.classList.toggle('imageRotating',rotating);readout?.classList.toggle('hidden',!rotating);
    if(!visible)return;
    const wrap=el('previewWrap').getBoundingClientRect(),box=el('imageSelection').getBoundingClientRect();
    const left=wrap.left+8,right=wrap.right-8,top=wrap.top+8,bottom=wrap.bottom-8;
    bar.style.maxWidth=Math.max(44,right-left)+'px';
    const onscreen=box.right>left&&box.left<right&&box.bottom>top&&box.top<bottom;
    bar.style.visibility=onscreen?'visible':'hidden';
    const w=bar.offsetWidth,h=bar.offsetHeight,x=clamp(box.left,left,Math.max(left,right-w)),y=clamp(box.top,top,Math.max(top,bottom-h));
    // Never clamp a bar onto the image. Try all four sides, then dock in the
    // preview heading when the image fills the available viewport.
    // Leave the 28px corner hit tolerance unobstructed too.
    const free=[[x,box.top-h-32],[x,box.bottom+32],[box.left-w-32,y],[box.right+32,y]].find(([x,y])=>x>=left&&x+w<=right&&y>=top&&y+h<=bottom);
    let position=free;
    if(!position&&onscreen){
      if(!gesture?.moved)card.classList.add('imageToolsDocked');heading.style.minHeight=h+'px';
      const head=heading.getBoundingClientRect();position=[head.left+(head.width-w)/2,head.top+(head.height-h)/2];
    }
    if(position){bar.style.left=position[0]+'px';bar.style.top=position[1]+'px';}
    if(rotating&&readout){
      card.classList.remove('imageToolsDocked');
      readout.textContent=`${Math.round(normalizeAngle(im.angle)*10)/10}°`;
      const head=heading.getBoundingClientRect();readout.style.left=(head.right-readout.offsetWidth-20)+'px';readout.style.top=(head.top+(head.height-readout.offsetHeight)/2)+'px';
    }
  }
  function renderGrid() {
    const c=el('gridCanvas'),resolution=previewResolution(),step=(composition?.layout?.table_grid_step || composition?.layout?.grid_step || 58.8)*.675;
    const key=`${resolution}:${step}:${el('gridCheck').checked}`;if(gridKey===key)return;gridKey=key;
    c.width=675*resolution;c.height=1080*resolution;
    const ctx=c.getContext('2d');ctx.setTransform(resolution,0,0,resolution,0,0);
    ctx.fillStyle='#fff';ctx.fillRect(0,0,675,1080);
    if(el('gridCheck').checked){
      ctx.strokeStyle='rgba(115,160,180,.18)';ctx.lineWidth=.405;ctx.beginPath();
      for(let x=0;x<=675;x+=step){ctx.moveTo(x,0);ctx.lineTo(x,1080);}
      for(let y=0;y<=1080;y+=step){ctx.moveTo(0,y);ctx.lineTo(675,y);}
      ctx.stroke();
    }
  }
  function render() {
    if(frame!==null){cancelAnimationFrame(frame);frame=null;}
    const layer=el('imageLayer'), visible=images.filter(im=>im.page===currentPage), keep=new Set(visible.map(im=>im.id));
    for(const node of [...layer.children]) if(!keep.has(node.dataset.id))node.remove();
    for(const im of visible){
      let node=[...layer.children].find(n=>n.dataset.id===im.id);
      if(!node){node=document.createElement('div');node.className='pageImage';node.dataset.id=im.id;const img=new Image();img.draggable=false;img.alt='Imagen de la nota';img.onerror=()=>toast('No se pudo cargar una imagen. Intenta reemplazarla.');node.append(img);}
      const img=node.firstChild,url=src(im.asset);if(img.getAttribute('src')!==url)img.src=url;
      const cw=im.crop.right-im.crop.left,ch=im.crop.bottom-im.crop.top;
      Object.assign(img.style,{width:`${100/cw}%`,height:`${100/ch}%`,left:`${-im.crop.left*100/cw}%`,top:`${-im.crop.top*100/ch}%`});
      position(node,im);layer.append(node);
    }
    renderGrid(); selection(); updateControls();
  }
  function scheduleRender(){if(frame===null)frame=requestAnimationFrame(()=>{frame=null;render();});}
  function updateControls(){
    const im=selected();
    document.querySelectorAll('[data-image-action]').forEach(n=>n.disabled=exporting||busy||folderBusy||!im);
    el('insertImage').disabled=exporting||busy||folderBusy||images.length>=200;

    if(im && document.activeElement!==el('imageAngle'))el('imageAngle').value=Math.round(normalizeAngle(im.angle)*10)/10;
    if(im && document.activeElement!==el('imagePage'))el('imagePage').value=im.page+1;
    el('imageHint').classList.toggle('hidden',!active);
    window.StudioUI?.ribbon();
  }
  function modified(){
    currentPage=clamp(currentPage,0,count()-1);queueDraft();controls();render();
    el('pageBadge').textContent=`Página ${currentPage+1}/${count()}`;
  }
  function edit(op){
    if(exporting||CalibrationUI.isBusy()||busy||ime)return; finishGesture(false);checkpoint();op();checkpoint();modified();
  }
  function mode(enabled){finishGesture(false);active=enabled;render();}
  function select(id){selectedId=id;if(id){TableEditor.clearSelection();MathGraphEditor.clearSelection();}selection();updateControls();}
  function insert(replace=false){
    if(exporting||CalibrationUI.isBusy()||busy)return;
    if(!replace && images.length>=200){toast('La nota admite hasta 200 imágenes');return;}
    if(!replace && images.filter(im=>im.page===currentPage).length>=20){toast('Cada página admite hasta 20 imágenes. Añade otra página.');return;}
    if(!window.AndroidBridge?.requestImage){toast('Inserta imágenes desde la app Android');return;}
    finishGesture(false);pending={point:bookmark()?.start,id:replace?selectedId:null,page:currentPage};busy=true;updateControls();controls();
    try{AndroidBridge.requestImage(++ticket);}catch(e){busy=false;pending=null;updateControls();controls();toast(e.message);}
  }
  window.onImageImported=(id,raw,error)=>{
    if(id!==ticket)return;const target=pending;busy=false;pending=null;updateControls();controls();
    if(error){toast(error);return;}if(!raw||!target)return;
    try{
      const a=JSON.parse(raw);
      if(!/^[a-f0-9]{64}$/.test(a.asset)||!(a.pixelWidth>0&&a.pixelHeight>0))throw Error('Imagen inválida');
      edit(()=>{
        let im=target.id?images.find(i=>i.id===target.id):null;
        if(im){im.asset=a.asset;im.pixelWidth=a.pixelWidth;im.pixelHeight=a.pixelHeight;im.crop=fullCrop();im.height=im.width*a.pixelHeight/a.pixelWidth;fit(im);}
        else{
          const scale=Math.min(700/a.pixelWidth,900/a.pixelHeight);
          im={id:newId(),asset:a.asset,page:target.page,x:80,y:150,width:a.pixelWidth*scale,height:a.pixelHeight*scale,angle:0,pixelWidth:a.pixelWidth,pixelHeight:a.pixelHeight,crop:fullCrop()};
          images.push(im);anchor(im.id,target.point);
        }
        currentPage=im.page;selectedId=im.id;
      });
      window.StudioUI?.setTab('insert');drawCurrent();
      if(!composition&&!composing)refreshPreview();
      toast('Imagen guardada. Puedes moverla, girarla o recortarla.');
    }catch(e){toast(e.message);}
  };
  function fit(im){
    const k=Math.min(1,1500/im.width,1500/im.height);im.width=Math.max(12,im.width*k);im.height=Math.max(12,im.height*k);
    // Keep the center on the page; rotated corners may intentionally cross its edge.
    const cx=clamp(im.x+im.width/2,0,1000),cy=clamp(im.y+im.height/2,0,1600);im.x=cx-im.width/2;im.y=cy-im.height/2;
    im.angle=normalizeAngle(im.angle);
  }
  function setAngle(value){if(!Number.isFinite(value))return;edit(()=>{const im=selected();if(im)im.angle=normalizeAngle(value);});}
  function reorder(front){edit(()=>{const im=selected();if(!im)return;images.splice(images.indexOf(im),1);front?images.push(im):images.unshift(im);});}
  function point(event){const rect=el('canvasShell').getBoundingClientRect(),k=factor();return {x:(event.clientX-rect.left)/k,y:(event.clientY-rect.top)/k};}
  function local(p,im){const r=-im.angle*Math.PI/180,dx=p.x-im.x-im.width/2,dy=p.y-im.y-im.height/2;return {x:dx*Math.cos(r)-dy*Math.sin(r),y:dx*Math.sin(r)+dy*Math.cos(r)};}
  function hit(p){return [...images].reverse().find(im=>{if(im.page!==currentPage)return false;const q=local(p,im);return Math.abs(q.x)<=im.width/2&&Math.abs(q.y)<=im.height/2;});}
  function cornerAt(e){
    const im=selected();if(!active||!im||exporting||busy||e.target.closest('.imageQuickActions'))return null;
    const q=local(point(e),im),k=factor();
    // Screen pixels, independent of page zoom and image rotation.
    return [['nw',-1,-1],['ne',1,-1],['sw',-1,1],['se',1,1]].find(([,x,y])=>Math.hypot(q.x-x*im.width/2,q.y-y*im.height/2)*k<=28)?.[0]||null;
  }
  function pointerData(e){return {clientX:e.clientX,clientY:e.clientY};}
  const distance=(a,b)=>Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY);
  const direction=(a,b)=>Math.atan2(b.clientY-a.clientY,b.clientX-a.clientX)*180/Math.PI;
  function startPair(){
    const [a,b]=[...pointers.values()];if(!a||!b)return;
    const im=selected();const mid={clientX:(a.clientX+b.clientX)/2,clientY:(a.clientY+b.clientY)/2};
    // A pinch never completes a pending tap or promotes an unselected image.
    // Only a gesture that began on a selected image can transform that image.
    gesture={...gesture,type:gesture?.image&&im?'pairImage':'pairView',imageTap:null,mathTap:false,moved:true,base:im?clone(im):null,start:point(mid),distance:Math.max(1,distance(a,b)),direction:direction(a,b),zoom,mid,
      scrollX:el('previewWrap').scrollLeft,scrollY:el('previewWrap').scrollTop};
  }
  function pointerDown(e){
    const corner=cornerAt(e);
    if((!corner&&e.target.closest('.tableQuickActions,.tableResize,.objectQuickActions,.objectResize'))||MathGraphEditor.isDragging())return;
    if(e.target.closest('.imageQuickActions')&&!e.target.closest('[data-handle]'))return;
    if(exporting||CalibrationUI.isBusy()||busy||e.button>0||!el('cropDialog').classList.contains('hidden'))return;
    if(pointers.size>=2){e.preventDefault();return;}
    e.preventDefault();pointers.set(e.pointerId,pointerData(e));el('previewWrap').setPointerCapture(e.pointerId);
    if(pointers.size===2){if(gesture)gesture.mathTap=false;startPair();return;}
    const math=e.target.closest('.objectSelect,.tableSelect'),p=point(e),handle=e.target.closest('[data-handle]')?.dataset.handle||corner;
    // Geometric image hit-testing works even when ink/table overlays are above
    // it. Outside the (possibly rotated) image bounds the table remains usable.
    const im=active?(handle?selected():hit(p)):null;
    const mathObject=math?.closest('.objectHit,.tableHit')?.dataset.id;
    if(im&&im.id===selectedId){
      select(im.id);checkpoint();gesture={page:currentPage,type:handle==='rotate'?'rotate':handle&&handle!=='move'?'resize':'move',image:true,handle,base:clone(im),original:state(),start:point(e),startClient:pointerData(e),moved:false,mathObject,angle:Math.atan2(p.y-im.y-im.height/2,p.x-im.x-im.width/2)*180/Math.PI};
    }else gesture={page:currentPage,type:'pan',image:false,imageTap:im?.id||null,start:pointerData(e),scrollX:el('previewWrap').scrollLeft,scrollY:el('previewWrap').scrollTop,mathObject,tableTap:!!math?.classList.contains('tableSelect'),mathTap:!im&&!!math,moved:false};
  }
  function pointerMove(e){
    if(!pointers.has(e.pointerId)||!gesture)return;e.preventDefault();pointers.set(e.pointerId,pointerData(e));
    const g=gesture,im=selected();
    if(g.image&&(pointers.size>=2||g.moved||distance(pointerData(e),g.startClient)>4)){g.moved=true;el('previewWrap').classList.add('objectManipulating');}
    if(g.type==='pan'&&Math.hypot(e.clientX-g.start.clientX,e.clientY-g.start.clientY)>8){g.mathTap=false;g.moved=true;}
    if(pointers.size>=2){
      const [a,b]=[...pointers.values()],ratio=distance(a,b)/g.distance,mid={clientX:(a.clientX+b.clientX)/2,clientY:(a.clientY+b.clientY)/2};
      if(g.type==='pairImage'&&im){
        const p=point(mid),base=g.base;let k=clamp(ratio,Math.max(12/base.width,12/base.height),Math.min(1500/base.width,1500/base.height));
        im.width=base.width*k;im.height=base.height*k;
        im.x=base.x+base.width/2+(p.x-g.start.x)-im.width/2;im.y=base.y+base.height/2+(p.y-g.start.y)-im.height/2;
        im.angle=base.angle+direction(a,b)-g.direction;fit(im);scheduleRender();
      }else if(g.type==='pairView'){
        const wrap=el('previewWrap'),r=wrap.getBoundingClientRect();zoom=clamp(g.zoom*ratio,.25,2.5);applyZoom();
        const actual=zoom/g.zoom;wrap.scrollLeft=(g.scrollX+g.mid.clientX-r.left)*actual-(mid.clientX-r.left);wrap.scrollTop=(g.scrollY+g.mid.clientY-r.top)*actual-(mid.clientY-r.top);
      }return;
    }
    if(g.type==='pan'){el('previewWrap').scrollLeft=g.scrollX+g.start.clientX-e.clientX;el('previewWrap').scrollTop=g.scrollY+g.start.clientY-e.clientY;return;}
    if(!im||!g.base)return;const p=point(e),base=g.base;
    if(g.type==='move'){im.x=base.x+p.x-g.start.x;im.y=base.y+p.y-g.start.y;}
    if(g.type==='rotate')im.angle=base.angle+Math.atan2(p.y-base.y-base.height/2,p.x-base.x-base.width/2)*180/Math.PI-g.angle;
    if(g.type==='resize'){
      const q=local(p,base),s=local(g.start,base),d=s.x*s.x+s.y*s.y;
      const k=clamp(d?(q.x*s.x+q.y*s.y)/d:1,Math.max(12/base.width,12/base.height),Math.min(1500/base.width,1500/base.height));
      im.width=base.width*k;im.height=base.height*k;im.x=base.x+(base.width-im.width)/2;im.y=base.y+(base.height-im.height)/2;
    }
    fit(im);scheduleRender();
  }
  function finishGesture(cancel){
    if(!gesture){pointers.clear();return;}
    const g=gesture;gesture=null;pointers.clear();
    if(g.image){el('previewWrap').classList.remove('objectManipulating');if(cancel&&g.original){images=clone(g.original.images);minimumPages=g.original.minimumPages;}checkpoint();modified();}
  }
  function pointerUp(e){
    if(!pointers.has(e.pointerId))return;pointers.delete(e.pointerId);
    if(e.type!=='pointerup'){finishGesture(true);return;}
    if(pointers.size===0&&(gesture?.image||gesture?.mathObject))window.StudioUI?.absorbTap?.(e);
    if(pointers.size===0&&gesture?.type==='rotate'&&!gesture.moved){const im=selected();if(im)im.angle=normalizeAngle(gesture.base.angle+90);}
    if(pointers.size===0){const g=gesture,math=g?.mathTap?g.mathObject:null,table=g?.tableTap,im=g?.imageTap&&!g?.moved?g.imageTap:null;if(g?.image||g?.mathObject||g?.moved||im)suppressMathClickUntil=Date.now()+500;finishGesture(false);if(im)select(im);else if(math){if(table)TableEditor.selectPreview(math);else MathGraphEditor.selectPreview(math);}else if(g?.type==='pan'&&!g.moved)select(null);return;}
    if(pointers.size>=2){startPair();return;}
    // After multitouch, the remaining finger pans/moves from its new position.
    const a=[...pointers.values()][0],im=selected();
    if(gesture?.image&&im)gesture={...gesture,type:'move',base:clone(im),start:point(a)};
    else gesture={page:currentPage,type:'pan',image:false,moved:true,start:a,scrollX:el('previewWrap').scrollLeft,scrollY:el('previewWrap').scrollTop};
  }
  function updateCrop(){
    if(!crop)return;
    for(const key of ['left','top','right','bottom'])el('crop'+key[0].toUpperCase()+key.slice(1)).value=Math.round(crop[key]*100);
    Object.assign(el('cropBox').style,{left:crop.left*100+'%',top:crop.top*100+'%',width:(crop.right-crop.left)*100+'%',height:(crop.bottom-crop.top)*100+'%'});
  }
  function openCrop(){const im=selected();if(!im||busy||exporting)return;finishGesture(false);crop=clone(im.crop);el('cropSource').src=src(im.asset);el('cropDialog').classList.remove('hidden');document.querySelector('.app').inert=true;updateCrop();el('cancelCrop').focus();}
  function closeCrop(){crop=null;cropStart=null;el('cropDialog').classList.add('hidden');document.querySelector('.app').inert=false;el('cropSource').removeAttribute('src');el('cropImage').focus();}
  function applyCrop(){
    const im=selected();if(!im||!crop)return;const next=clone(crop);closeCrop();
    edit(()=>{
      const old=im.crop,w=im.width/(old.right-old.left),h=im.height/(old.bottom-old.top);
      const dx=(next.left+next.right-old.left-old.right)*w/2,dy=(next.top+next.bottom-old.top-old.bottom)*h/2,r=im.angle*Math.PI/180;
      const cx=im.x+im.width/2+dx*Math.cos(r)-dy*Math.sin(r),cy=im.y+im.height/2+dx*Math.sin(r)+dy*Math.cos(r);
      im.width=w*(next.right-next.left);im.height=h*(next.bottom-next.top);im.x=cx-im.width/2;im.y=cy-im.height/2;im.crop=next;fit(im);
    });
  }
  for(const key of ['left','top','right','bottom'])el('crop'+key[0].toUpperCase()+key.slice(1)).addEventListener('input',e=>{
    if(!crop)return;crop[key]=Number(e.target.value)/100;
    if(key==='left')crop.left=Math.min(crop.left,crop.right-.01);if(key==='right')crop.right=Math.max(crop.right,crop.left+.01);
    if(key==='top')crop.top=Math.min(crop.top,crop.bottom-.01);if(key==='bottom')crop.bottom=Math.max(crop.bottom,crop.top+.01);updateCrop();
  });
  const cropPoint=e=>{const r=el('cropStage').getBoundingClientRect();return {x:clamp((e.clientX-r.left)/r.width,0,1),y:clamp((e.clientY-r.top)/r.height,0,1)};};
  el('cropStage').addEventListener('pointerdown',e=>{e.preventDefault();cropStart=cropPoint(e);el('cropStage').setPointerCapture(e.pointerId);});
  el('cropStage').addEventListener('pointermove',e=>{if(!cropStart||!crop)return;const p=cropPoint(e);const c={left:Math.min(cropStart.x,p.x),right:Math.max(cropStart.x,p.x),top:Math.min(cropStart.y,p.y),bottom:Math.max(cropStart.y,p.y)};if(c.right-c.left>=.01&&c.bottom-c.top>=.01){crop=c;updateCrop();}});
  for(const type of ['pointerup','pointercancel'])el('cropStage').addEventListener(type,()=>cropStart=null);
  el('cancelCrop').onclick=closeCrop;el('applyCrop').onclick=applyCrop;el('resetCrop').onclick=()=>{crop=fullCrop();updateCrop();};
  el('insertImage').onclick=()=>insert();el('replaceImage').onclick=()=>insert(true);el('cropImage').onclick=openCrop;
  // Pointer gestures rotate on release; Enter/Space activate the same button.
  el('rotateImageRight').onclick=e=>{if(e.detail===0)setAngle((selected()?.angle||0)+90);};
  el('imageAngle').onchange=e=>setAngle(Number(e.target.value));
  el('imagePage').onchange=e=>{const page=Number(e.target.value)-1;if(!Number.isInteger(page)||page<0||page>=500){updateControls();return;}if(page!==currentPage&&images.filter(im=>im.page===page).length>=20){toast('La página destino ya tiene 20 imágenes');updateControls();return;}edit(()=>{const im=selected();if(im){im.page=page;currentPage=page;}});drawCurrent();};
  el('imageBack').onclick=()=>reorder(false);el('imageFront').onclick=()=>reorder(true);
  el('deleteImage').onclick=()=>edit(()=>{renderLines(removeObject(readLines(),'imageId',selectedId));images=images.filter(im=>im.id!==selectedId);selectedId=null;});
  el('duplicateImage').onclick=()=>{if(images.length>=200||images.filter(im=>im.page===currentPage).length>=20){toast('Límite: 20 imágenes por página y 200 por nota');return;}edit(()=>{const im=selected();if(im){const copy=clone(im);copy.id=newId();copy.x+=25;copy.y+=25;fit(copy);images.push(copy);anchor(copy.id,objectPosition(readLines(),'imageId',im.id));selectedId=copy.id;}});};
  // Decide multitouch in capture phase, before a selected table/formula can
  // claim the second finger of a gesture that started by panning the page.
  el('previewWrap').addEventListener('pointerdown',e=>{
    if(e.pointerType!=='touch')return;previewTouches.set(e.pointerId,pointerData(e));
    if(previewTouches.size<2||(!gesture&&!MathGraphEditor.isDragging()&&!TableEditor.isDragging()))return;
    e.preventDefault();e.stopImmediatePropagation();
    if(previewTouches.size>2){pointers.set(e.pointerId,pointerData(e));el('previewWrap').setPointerCapture(e.pointerId);return;}
    if(gesture?.image){pointerDown(e);return;}
    MathGraphEditor.cancelPreviewDrag();TableEditor.cancelPreviewDrag();finishGesture(true);
    pointers=new Map(previewTouches);gesture={page:currentPage,type:'pan',image:false,moved:true};startPair();
    for(const id of pointers.keys())el('previewWrap').setPointerCapture(id);
  },true);
  el('previewWrap').addEventListener('pointermove',e=>{if(previewTouches.has(e.pointerId))previewTouches.set(e.pointerId,pointerData(e));},true);
  for(const type of ['pointerup','pointercancel'])el('previewWrap').addEventListener(type,e=>previewTouches.delete(e.pointerId),true);
  el('previewWrap').addEventListener('pointerdown',pointerDown);
  el('previewWrap').addEventListener('pointerdown',e=>{
    // Selected image handles win over transparent table/formula hit areas.
    if(!pointers.size&&cornerAt(e)){pointerDown(e);e.stopPropagation();}
  },true);
  el('previewWrap').addEventListener('scroll',positionTools,{passive:true});
  el('previewWrap').addEventListener('click',e=>{const suppress=Date.now()<suppressMathClickUntil&&(e.target===el('previewWrap')||e.target.closest('.objectSelect,.tableSelect'));suppressMathClickUntil=0;if(suppress){e.preventDefault();e.stopPropagation();}},true);
  el('previewWrap').addEventListener('pointermove',pointerMove);
  for(const type of ['pointerup','pointercancel','lostpointercapture'])el('previewWrap').addEventListener(type,pointerUp);
  window.addEventListener('blur',()=>{previewTouches.clear();finishGesture(false);});
  document.addEventListener('keydown',e=>{
    if(!el('cropDialog').classList.contains('hidden')){
      if(e.key==='Escape'){e.preventDefault();closeCrop();}
      if(e.key==='Tab'){const f=[...el('cropDialog').querySelectorAll('button,input')],i=f.indexOf(document.activeElement),n=e.shiftKey?(i-1+f.length)%f.length:(i+1)%f.length;e.preventDefault();f[n].focus();}return;
    }
    if(e.key==='Escape'&&active){finishGesture(true);select(null);}
  });
  return {state,restore,count,locate,reconcile,render,updateControls,mode,finishGesture,pageChanged:()=>{if(gesture&&gesture.page!==currentPage)finishGesture(true);},sanitize,selected,select,normalizeAngle,splicePages,
    hitAt:e=>active?(cornerAt(e)?selected():hit(point(e))):null,isBusy:()=>busy||folderBusy,exportJSON:()=>JSON.stringify(images),selection,modified};
})();
