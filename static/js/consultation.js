/**
 * Page de consultation/édition d'un sujet — port des interactions du nœud
 * "Construire page consultation moderne" : édition inline du post avec
 * mise en forme Unicode (gras/italique/souligné), copie, régénération IA,
 * validation, carrousel de médias, lightbox, génération de média,
 * publication multi-comptes et génération d'idées supplémentaires.
 */
(function(){
  var WEBHOOK_BASE='/app';
  var VIEW=window.__PG_VIEW||{ideas:[],requestId:''};
  var currentActionIndex=null, currentAction='', currentMediaIndex=null, currentPublishIndex=null;
  var currentMediaMode='create', currentMediaTarget=null;

  function esc(v){
    return String(v==null?'':v).replace(/[&<>"']/g,function(c){
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});
  }
  function showToast(message,type){
    var c=document.getElementById('toastContainer');
    if(!c){ if(window.pgToast)window.pgToast(message,type); return; }
    var el=document.createElement('div');
    el.className='toast '+(type||'success'); el.textContent=String(message||'');
    c.appendChild(el);
    requestAnimationFrame(function(){el.classList.add('show');});
    setTimeout(function(){el.classList.remove('show');setTimeout(function(){el.remove();},220);},3800);
  }
  window.showToast=showToast;

  function ideaAt(i){ return (VIEW.ideas||[])[i]||{}; }
  function postBox(i){ return document.getElementById('copy-'+i); }

  /* ---------- Centre d’activité IA — parité V90 ---------- */
  var aiActivityJobs=new Map();
  function aiJobKey(job){return String(job&&job.id||'').trim();}
  function aiActiveJobs(){return Array.from(aiActivityJobs.values()).filter(function(job){return String(job.status||'processing')==='processing';});}
  function aiJobIcon(type){return type==='video'?'▶':(type==='image'?'▧':'✦');}
  function renderAiActivity(){
    var root=document.getElementById('pgAiActivity'),toggle=document.getElementById('pgAiActivityToggle'),panel=document.getElementById('pgAiActivityPanel'),list=document.getElementById('pgAiActivityList');
    if(!root||!toggle||!list)return;
    var jobs=Array.from(aiActivityJobs.values()),active=aiActiveJobs();
    if(!jobs.length){root.hidden=true;return;}
    root.hidden=false;
    var title=document.getElementById('pgAiActivityTitle'),subtitle=document.getElementById('pgAiActivitySubtitle'),count=document.getElementById('pgAiActivityCount');
    if(active.length){
      if(title)title.textContent=window.t('js.ai.running',{count:active.length});
      if(subtitle)subtitle.textContent=active.map(function(j){return j.label||window.t('js.ai.processing');}).slice(0,2).join(' · ');
      if(count)count.textContent=String(active.length);
    }else{
      var failed=jobs.filter(function(j){return j.status==='failed';});
      if(title)title.textContent=failed.length?window.t('js.ai.error_title'):window.t('js.ai.done_title');
      if(subtitle)subtitle.textContent=failed.length?(failed[0].message||window.t('js.ai.task_failed')):window.t('js.ai.all_done');
      if(count)count.textContent=failed.length?'!':'✓';
    }
    list.innerHTML=jobs.slice(-8).map(function(job){
      var status=String(job.status||'processing'),statusLabel=status==='completed'?window.t('js.status.completed'):(status==='failed'?window.t('js.status.failed'):window.t('js.status.running'));
      return '<div class="pgAiJob '+esc(status)+'"><span class="pgAiJobIcon">'+esc(aiJobIcon(job.type))+'</span><span class="pgAiJobText"><b>'+esc(job.label||window.t('js.ai.processing'))+'</b><small>'+esc(job.message||window.t('js.ai.server_side'))+'</small></span><span class="pgAiJobStatus">'+esc(statusLabel)+'</span></div>';
    }).join('');
    if(panel&&!active.length&&toggle.getAttribute('aria-expanded')!=='true')panel.hidden=true;
  }
  function updateAiJob(id,patch){
    id=String(id||'').trim();if(!id)return;
    var current=aiActivityJobs.get(id)||{id:id,status:'processing'};
    aiActivityJobs.set(id,Object.assign({},current,patch||{}));renderAiActivity();
  }
  function completeAiJob(id,message){updateAiJob(id,{status:'completed',message:message||window.t('js.done')});setTimeout(function(){var j=aiActivityJobs.get(String(id));if(j&&j.status==='completed'){aiActivityJobs.delete(String(id));renderAiActivity();}},5000);}
  function failAiJob(id,message){updateAiJob(id,{status:'failed',message:message||window.t('js.ai.processing_failed')});}
  window.pgAiActivity={updateJob:updateAiJob,completeJob:completeAiJob,failJob:failAiJob,hasActiveJobs:function(){return aiActiveJobs().length>0;}};
  (Array.isArray(VIEW.backgroundJobs)?VIEW.backgroundJobs:[]).forEach(function(job){if(aiJobKey(job))aiActivityJobs.set(aiJobKey(job),Object.assign({status:'processing'},job));});
  document.addEventListener('DOMContentLoaded',function(){
    var toggle=document.getElementById('pgAiActivityToggle'),panel=document.getElementById('pgAiActivityPanel'),close=document.getElementById('pgAiActivityClose');
    if(toggle&&panel)toggle.addEventListener('click',function(){var open=toggle.getAttribute('aria-expanded')==='true';toggle.setAttribute('aria-expanded',open?'false':'true');panel.hidden=open;});
    if(close&&panel&&toggle)close.addEventListener('click',function(){panel.hidden=true;toggle.setAttribute('aria-expanded','false');});
    renderAiActivity();
  });

  /* ---------- Mise en forme Unicode (gras / italique / souligné) ---------- */
  var UNICODE_MAPS={
    bold:{offsetUpper:0x1D400-65,offsetLower:0x1D41A-97,offsetDigit:0x1D7CE-48},
    italic:{offsetUpper:0x1D434-65,offsetLower:0x1D44E-97,offsetDigit:0}
  };
  function styledCodePoint(ch,style){
    var map=UNICODE_MAPS[style],code=ch.codePointAt(0);if(!map)return null;
    if(style==='italic'&&ch==='h')return 0x210E;
    if(code>=65&&code<=90)return code+map.offsetUpper;
    if(code>=97&&code<=122)return code+map.offsetLower;
    if(map.offsetDigit&&code>=48&&code<=57)return code+map.offsetDigit;
    return null;
  }
  function plainStyleChar(ch,style){
    var map=UNICODE_MAPS[style],code=ch.codePointAt(0);if(!map)return null;
    if(style==='italic'&&code===0x210E)return 'h';
    if(code>=65+map.offsetUpper&&code<=90+map.offsetUpper)return String.fromCharCode(code-map.offsetUpper);
    if(code>=97+map.offsetLower&&code<=122+map.offsetLower)return String.fromCharCode(code-map.offsetLower);
    if(map.offsetDigit&&code>=48+map.offsetDigit&&code<=57+map.offsetDigit)return String.fromCharCode(code-map.offsetDigit);
    return null;
  }
  function hasUnicodeStyle(text,style){
    if(style==='underline')return String(text||'').indexOf('\u0332')>=0;
    return Array.from(String(text||'')).some(function(ch){return plainStyleChar(ch,style)!==null;});
  }
  function removeUnicodeStyle(text,style){
    if(style==='underline')return String(text||'').replace(/\u0332/g,'');
    return Array.from(String(text||'')).map(function(ch){return plainStyleChar(ch,style)||ch;}).join('');
  }
  function toUnicodeStyle(text,style){
    if(style==='underline'){
      return Array.from(String(text||'')).map(function(ch){return ch==='\n'||ch==='\u0332'?ch:ch+'\u0332';}).join('');
    }
    var map=UNICODE_MAPS[style];
    if(!map)return text;
    return Array.from(String(text||'')).map(function(ch){
      var code=styledCodePoint(ch,style);
      return code===null?ch:String.fromCodePoint(code);
    }).join('');
  }
  window.formatPostSelection=function(i,style){
    var box=postBox(i); if(!box)return false;
    var start=box.selectionStart, end=box.selectionEnd;
    if(start===end){ showToast(window.t('js.cons.select_text'),'info'); return false; }
    var selected=box.value.slice(start,end);
    var replaced=hasUnicodeStyle(selected,style)?removeUnicodeStyle(selected,style):toUnicodeStyle(selected,style);
    box.value=box.value.slice(0,start)+replaced+box.value.slice(end);
    box.setSelectionRange(start,start+replaced.length);
    box.focus();
    window.markPostEdited(i);
    syncLivePostPreview(i);
    window.updateFormatToolbar(i);
    return false;
  };
  window.updateFormatToolbar=function(){ /* état visuel de la barre : sans effet requis */ };

  window.updateFormatToolbar=function(i){
    var box=postBox(i);if(!box)return;
    var selected=box.value.slice(box.selectionStart||0,box.selectionEnd||0);
    ['bold','italic','underline'].forEach(function(style){
      var button=document.getElementById('fmt-'+style+'-'+i),active=selected&&hasUnicodeStyle(selected,style);
      if(button){button.classList.toggle('active',!!active);button.setAttribute('aria-pressed',active?'true':'false');}
    });
  };

  window.copyPost=async function(elementId,btn){
    var el=document.getElementById(elementId); if(!el)return false;
    try{
      await navigator.clipboard.writeText(el.value||el.textContent||'');
      showToast(window.t('js.cons.post_copied'),'success');
      if(btn){ var prev=btn.textContent; btn.textContent='✓'; setTimeout(function(){btn.textContent=prev;},1200); }
    }catch(e){ showToast(window.t('js.copy_failed'),'error'); }
    return false;
  };
  window.copyFullPost=window.copyPost;
  window.copyBox=window.copyPost;

  /* ---------- Sauvegarde automatique de l'édition ---------- */
  var saveTimers={};
  window.markPostEdited=function(i){
    var status=document.getElementById('post-edit-status-'+i);
    if(status)status.textContent=window.t('js.cons.unsaved');
    clearTimeout(saveTimers[i]);
    saveTimers[i]=setTimeout(function(){ window.savePostEdit(i); },1200);
  };
  window.savePostEdit=async function(i){
    var box=postBox(i); var idea=ideaAt(i);
    if(!box||!idea.idea_id)return;
    var status=document.getElementById('post-edit-status-'+i);
    if(status)status.textContent=window.t('js.saving');
    try{
      var r=await fetch(WEBHOOK_BASE+'/post-ideas-autosave',{
        method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({idea_id:idea.idea_id,field:'post_text',value:box.value})});
      var d=await r.json().catch(function(){return {};});
      if(!r.ok||d.success===false)throw new Error(d.message||('HTTP '+r.status));
      if(status)status.textContent=window.t('js.saved');
      setTimeout(function(){ if(status&&status.textContent===window.t('js.saved'))status.textContent=''; },2200);
      return true;
    }catch(e){ if(status)status.textContent=e.message||window.t('js.cons.save_failed'); return false; }
  };
  window.handlePostPaste=function(event,i){ setTimeout(function(){ window.markPostEdited(i); },0); };

  window.shareIdea=async function(i,btn){
    var idea=ideaAt(i);
    var url=location.origin+WEBHOOK_BASE+'/posts/view?'+(VIEW.readOnly?'':'request_id='+encodeURIComponent(VIEW.requestId||'')+'&')+
      'idea_id='+encodeURIComponent(idea.idea_id||'');
    try{ await navigator.clipboard.writeText(url); showToast(window.t('js.cons.link_copied'),'success'); }
    catch(e){ showToast(window.t('js.copy_failed'),'error'); }
    return false;
  };

  /* ---------- Modale d'action (Valider / Refuser / Régénérer / À valider) ---------- */
  function ACTION_LABELS_MAP(){return {
    'Valider':{title:window.t('js.act.approve.title'),desc:window.t('js.act.approve.desc'),confirm:window.t('js.act.approve'),
      instructions:window.t('js.act.approve.instructions')},
    'Refuser':{title:window.t('js.act.reject.title'),desc:window.t('js.act.reject.desc'),confirm:window.t('js.act.reject'),
      instructions:window.t('js.act.reject.instructions')},
    'À valider':{title:window.t('js.act.request.title'),desc:window.t('js.act.request.desc'),
      confirm:window.t('js.act.request.confirm'),instructions:window.t('js.act.note')},
    'Régénérer':{title:window.t('js.act.regen.title'),desc:window.t('js.act.regen.desc'),
      confirm:window.t('js.act.regen'),instructions:window.t('js.act.regen.instructions')}
  };}
  window.openActionModal=function(i,action){
    currentActionIndex=i; currentAction=action;
    var meta=ACTION_LABELS_MAP()[action]||{title:action,desc:'',confirm:window.t('js.confirm'),instructions:window.t('js.act.regen.instructions')};
    document.getElementById('modalTitle').textContent=meta.title;
    document.getElementById('modalDescription').textContent=meta.desc;
    document.getElementById('modalConfirm').textContent=meta.confirm;
    document.getElementById('modalInstructionsLabel').textContent=meta.instructions;
    document.getElementById('modalInstructions').value='';
    document.getElementById('modalStatus').textContent='';
    var idea=ideaAt(i);
    document.getElementById('modalIdea').innerHTML='<b>'+esc(idea.title||'')+'</b>';
    document.getElementById('actionModal').classList.add('isVisible');
    return false;
  };
  window.closeActionModal=function(){
    document.getElementById('actionModal').classList.remove('isVisible'); return false;
  };
  window.confirmActionModal=async function(){
    if(currentActionIndex===null)return false;
    var idea=ideaAt(currentActionIndex);
    var instructions=document.getElementById('modalInstructions').value;
    var status=document.getElementById('modalStatus');
    var confirmBtn=document.getElementById('modalConfirm');
    var apiAction=currentAction==='Régénérer'?'regenerate':
      (currentAction==='Valider'?'validate':(currentAction==='Refuser'?'reject':'request_review'));
    confirmBtn.disabled=true; status.textContent=window.t('js.processing');
    try{
      var r=await fetch(WEBHOOK_BASE+'/post-ideas-action',{
        method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({idea_id:idea.idea_id,action:apiAction,instructions:instructions})});
      var d=await r.json().catch(function(){return {};});
      if(!r.ok||d.success===false)throw new Error(d.message||('HTTP '+r.status));
      showToast(window.t('js.cons.action_applied'),'success');
      window.closeActionModal();
      setTimeout(function(){location.reload();},600);
    }catch(e){ status.textContent=e.message||window.t('js.cons.action_failed'); confirmBtn.disabled=false; }
    return false;
  };
  window.submitAction=window.confirmActionModal;

  /* ---------- Carrousel + lightbox (fallbacks déjà globaux dans l'original) ---------- */
  window.showCarouselMedia=function(index,pos){
    var items=Array.prototype.slice.call(document.querySelectorAll('[data-carousel-item="'+Number(index)+'"]'));
    if(!items.length)return false;
    var total=items.length;
    var next=((Number(pos)||0)%total+total)%total;
    items.forEach(function(el,i){ el.classList.toggle('active',i===next); });
    items.forEach(function(el){
      var c=el.querySelector('.mediaCarouselCounter');
      if(c)c.textContent=(next+1)+' / '+total;
    });
    return false;
  };
  window.moveCarouselMedia=function(index,delta){
    var items=Array.prototype.slice.call(document.querySelectorAll('[data-carousel-item="'+Number(index)+'"]'));
    if(!items.length)return false;
    var current=items.findIndex(function(el){return el.classList.contains('active');});
    if(current<0)current=0;
    return window.showCarouselMedia(Number(index),current+(Number(delta)||0));
  };
  window.closeMediaLightbox=function(){
    var root=document.getElementById('mediaLightbox');
    if(root)root.classList.remove('show');
    return false;
  };
  window.openMediaLightbox=function(index,pos){
    var item=document.querySelector('[data-carousel-item="'+Number(index)+'"][data-media-pos="'+Number(pos)+'"]');
    if(!item)return false;
    var img=item.querySelector('img'); var vid=item.querySelector('video');
    var root=document.getElementById('mediaLightbox');
    if(!root){
      root=document.createElement('div'); root.id='mediaLightbox'; root.className='lightboxOverlay';
      root.innerHTML='<div class="lightboxCard"><div class="lightboxActions">'+
        '<a id="mediaLightboxDownload" class="lightboxBtn" target="_blank" rel="noopener" download>'+window.t('js.download')+'</a>'+
        '<button type="button" class="lightboxBtn lightboxClose" onclick="window.closeMediaLightbox()">×</button>'+
        '</div><div class="lightboxStage" id="mediaLightboxStage"></div></div>';
      root.addEventListener('click',function(e){ if(e.target===root)window.closeMediaLightbox(); });
      document.body.appendChild(root);
    }
    var stage=root.querySelector('#mediaLightboxStage');
    var dl=root.querySelector('#mediaLightboxDownload');
    root.classList.add('show');
    var src=img?(img.currentSrc||img.getAttribute('src')||''):(vid?(vid.currentSrc||vid.src||''):'');
    if(!src)return false;
    if(dl){ dl.href=src; dl.style.display='inline-flex'; }
    if(stage)stage.innerHTML=img
      ? '<img src="'+src.replace(/"/g,'&quot;')+'" alt="'+window.t('js.media')+'">'
      : '<video src="'+src.replace(/"/g,'&quot;')+'" controls autoplay playsinline preload="auto"></video>';
    return false;
  };

  function readyMediaItems(items){
    return (Array.isArray(items)?items:[]).filter(function(m){
      return String(m&&m.status||'ready').toLowerCase()==='ready' && String(m&&m.url||m&&m.public_url||m&&m.external_url||'').trim();
    }).map(function(m){
      var out=Object.assign({},m); out.url=String(out.url||out.public_url||out.external_url||'').trim(); return out;
    });
  }
  function mediaObjectMetadata(media){
    var value=media&&media.metadata;
    if(value&&typeof value==='object'&&!Array.isArray(value))return value;
    if(typeof value==='string'){try{var parsed=JSON.parse(value);return parsed&&typeof parsed==='object'?parsed:{};}catch(_e){}}
    return {};
  }
  function mediaKindLabel(media){return String(media&&media.media_type||'').toLowerCase()==='video'?window.t('js.video'):window.t('js.image');}
  function mediaByPos(i,pos){var items=readyMediaItems(ideaAt(i).media||[]);return items[Number(pos)]||null;}
  function notifyPostMediaSelected(i){
    var card=document.getElementById('card-'+i);
    if(card)card.dispatchEvent(new CustomEvent('pg:post-media-selected'));
  }
  function acceptLoadedMedia(i,items,revision){
    var idea=ideaAt(i),previous=idea.media||[],previousSelection=idea.selected_media_id;items=readyMediaItems(items);
    if(revision!==(idea._mediaSelectionRevision||0)){
      var id=String(idea.selected_media_id||''),chosen=previous.find(function(m){return String(m.id||'')===id;});
      if(chosen&&!items.some(function(m){return String(m.id||'')===id;}))items.push(chosen);
      items.forEach(function(m){m.media_role=String(m.id||'')===id?'cover':null;});
    }else{var cover=items.find(function(m){return m.media_role==='cover';});idea.selected_media_id=cover?cover.id:null;}
    idea.media=items;idea.media_count=items.length;
    if(idea.selected_media_id&&idea.selected_media_id!==previousSelection)notifyPostMediaSelected(i);
    return items;
  }
  function mediaCarouselHtml(items,i){
    items=readyMediaItems(items);
    if(!items.length)return '<div class="mediaPlaceholder"><div><b>'+window.t('js.cons.no_usable_media')+'</b><span>'+window.t('js.cons.no_usable_media.hint')+'</span></div></div>';
    var selectedId=String(ideaAt(i).selected_media_id||'');
    var selectedPos=items.findIndex(function(m){return selectedId?String(m.id||'')===selectedId:String(m.media_role||'')==='cover';});
    var activePos=selectedPos>=0?selectedPos:0;
    var cards=items.map(function(m,pos){
      var id=esc(m.id||''), rawUrl=String(m.url||'').trim(), url=esc(rawUrl), isVideo=String(m.media_type||'').toLowerCase()==='video';
      var selected=selectedId?selectedId===String(m.id||''):String(m.media_role||'')==='cover';
      var proxy=isVideo?(WEBHOOK_BASE+'/posts/media-video.mp4?media_id='+encodeURIComponent(m.id||'')):rawUrl;
      var preview='<div class="mediaPreviewFrame" data-open-media-preview="1" data-media-index="'+i+'" data-media-pos="'+pos+'">'+
        '<div class="mediaPreviewOverlay"><button type="button" class="mediaCornerBtn" onclick="event.preventDefault();event.stopPropagation();window.openMediaLightbox('+i+','+pos+');return false" title="'+window.t('js.enlarge')+'" aria-label="'+window.t('js.enlarge')+'">□</button></div>'+
        (isVideo
          ? '<video controls playsinline preload="metadata" src="'+url+'" data-video-proxy-url="'+esc(proxy)+'"></video>'
          : '<img src="'+url+'" alt="'+window.t('js.media.preview')+'" onclick="window.openMediaLightbox('+i+','+pos+')">')+
        '</div>';
      var selectBtn=VIEW.readOnly?'':(selected
        ? '<button type="button" class="mediaUiBtn selected" data-select-media-btn disabled aria-disabled="true">'+window.t('js.selected')+'</button>'
        : '<button type="button" class="mediaUiBtn primary" data-select-media-btn onclick="event.preventDefault();event.stopPropagation();window.selectMedia(\''+id+'\','+i+',this);return false">'+window.t('js.choose_media')+'</button>');
      var modifyBtn=VIEW.readOnly?'':'<button type="button" class="mediaUiBtn" data-edit-media="1" onclick="event.preventDefault();event.stopPropagation();window.openMediaEditModal('+i+','+pos+');return false">'+window.t('js.edit')+'</button>';
      var downloadBtn='<button type="button" class="mediaUiBtn" onclick="event.preventDefault();event.stopPropagation();window.downloadGalleryMedia('+i+','+pos+');return false">'+window.t('js.download')+'</button>';
      var deleteBtn=VIEW.readOnly?'':'<button type="button" class="mediaUiBtn danger" onclick="event.preventDefault();event.stopPropagation();window.deleteMedia(\''+id+'\','+i+');return false">'+window.t('js.delete')+'</button>';
      var badge=selected?'<span class="status published" data-media-selected-badge>'+window.t('js.selected')+'</span>':'';
      return '<div class="mediaCarouselItem '+(pos===activePos?'active ':'')+'" data-carousel-item="'+i+'" data-media-pos="'+pos+'" data-media-id="'+id+'" data-media-kind="'+(isVideo?'video':'image')+'">'+
        preview+'<div class="mediaCarouselMeta"><span>'+mediaKindLabel(m)+'</span><span class="mediaCarouselCounter">'+(pos+1)+' / '+items.length+'</span>'+badge+'</div>'+
        '<div class="mediaActionRow">'+selectBtn+modifyBtn+downloadBtn+deleteBtn+'</div></div>';
    }).join('');
    return '<div class="mediaCarouselShell" data-carousel-shell="'+i+'">'+
      (items.length>1?'<button type="button" class="carouselNav" onclick="event.preventDefault();window.moveCarouselMedia('+i+',-1);return false" aria-label="'+window.t('js.media_prev')+'">‹</button>':'<span></span>')+
      '<div class="mediaCarousel" id="media-carousel-'+i+'">'+cards+'</div>'+
      (items.length>1?'<button type="button" class="carouselNav" onclick="event.preventDefault();window.moveCarouselMedia('+i+',1);return false" aria-label="'+window.t('js.media_next')+'">›</button>':'<span></span>')+'</div>';
  }
  function mediaSlotHeader(i){
    if(VIEW.readOnly)return '<div class="mediaHeader"><span class="mediaLabel">'+window.t('js.media')+'</span></div>';
    return '<div class="mediaHeader"><span class="mediaLabel">'+window.t('js.media')+'</span><div class="mediaHeaderActions">'+
      '<button type="button" class="mediaBtn" id="media-btn-inline-'+i+'" data-media-index="'+i+'" onclick="return window.openMediaModal('+i+')">'+window.t('js.media.generate')+'</button>'+
      '<button type="button" class="mediaDownload" onclick="window.openPixabay('+i+')">Pixabay</button>'+
      '<button type="button" class="mediaDownload" onclick="importMedia('+i+')">'+window.t('js.media.import')+'</button></div></div>';
  }
  function mediaCollapsedHtml(i,count){
    count=Math.max(0,Number(count)||0);
    if(!count)return '<div class="mediaPlaceholder"><div><b>'+window.t('js.media.none')+'</b><span>'+window.t('js.media.none_hint')+'</span></div></div>';
    return '<div class="mediaPlaceholder" style="border:1px solid var(--brand-tint-2);background:var(--brand-tint);padding:24px"><div style="width:100%;display:flex;flex-direction:column;align-items:center;gap:14px"><b style="font-size:16px">'+window.t('js.media.available',{count:count})+'</b><button type="button" class="mediaBtn mediaLoadBtn" data-load-idea-media="'+i+'" onclick="event.preventDefault();event.stopPropagation();window.loadIdeaMedia('+i+',1,this);return false">'+window.t('js.media.see',{count:count})+'</button></div></div>';
  }
  function renderMediaCollapsed(i,count){
    var slot=document.getElementById('media-slot-'+i);if(slot)slot.innerHTML=mediaSlotHeader(i)+mediaCollapsedHtml(i,count);
  }
  async function refreshIdeaMediaCollapsed(i){
    var idea=ideaAt(i);if(!idea.idea_id)return [];
    var revision=idea._mediaSelectionRevision||0;
    var r=await fetch(WEBHOOK_BASE+'/posts/idea-media-json?idea_id='+encodeURIComponent(idea.idea_id),{cache:'no-store'});
    var d=await r.json().catch(function(){return {};});if(!r.ok||d.success===false)throw new Error(d.message||('HTTP '+r.status));
    var items=acceptLoadedMedia(i,d.data||[],revision);renderMediaCollapsed(i,items.length);syncLivePostMedia(i);return items;
  }
  async function pollVideoMediaUntilFinished(i,mediaId,jobKey){
    jobKey=jobKey||('media-'+mediaId);var started=Date.now(),maxMs=45*60*1000,temporaryErrors=0;
    updateAiJob(jobKey,{id:jobKey,media_id:mediaId,idea_id:ideaAt(i).idea_id,type:'video',label:window.t('js.video.gen_label'),status:'processing',message:window.t('js.video.server_side')});
    while(Date.now()-started<maxMs){
      try{
        var r=await fetch(WEBHOOK_BASE+'/post-ideas-video/status?media_id='+encodeURIComponent(mediaId),{cache:'no-store'});
        var d=await r.json().catch(function(){return {};});
        if(r.ok&&d.success!==false){
          var data=d.data||{},state=String(data.status||'running').toLowerCase();temporaryErrors=0;
          if(data.url||['done','ready','completed','complete','success','succeeded'].indexOf(state)>=0){
            var items=await refreshIdeaMediaCollapsed(i);completeAiJob(jobKey,window.t('js.video.ready',{count:items.length}));showToast(window.t('js.video.ready_toast'),'success');return data;
          }
          updateAiJob(jobKey,{status:'processing',message:window.t('js.video.progress',{state:(state||window.t('js.status.running'))})});
        }else if(r.status===404||r.status===422){
          var msg=d.message||d.error||window.t('js.video.failed');failAiJob(jobKey,msg);showToast(msg,'error');return null;
        }else{temporaryErrors++;updateAiJob(jobKey,{status:'processing',message:window.t('js.video.sync_pending')});}
      }catch(e){temporaryErrors++;updateAiJob(jobKey,{status:'processing',message:window.t('js.video.sync_pending')});}
      await new Promise(function(resolve){setTimeout(resolve,temporaryErrors>2?10000:5000);});
    }
    failAiJob(jobKey,window.t('js.video.timeout'));return null;
  }
  function applyLoadedMedia(i,items,revision){
    items=acceptLoadedMedia(i,items,revision);
    var slot=document.getElementById('media-slot-'+i);
    if(slot)slot.innerHTML=mediaSlotHeader(i)+mediaCarouselHtml(items,i);
    syncLivePostMedia(i);
    return items;
  }
  window.loadIdeaMedia=async function(i,_force,btn){
    var idea=ideaAt(i); if(!idea.idea_id)return false;
    var revision=idea._mediaSelectionRevision||0;
    var original=btn?btn.textContent:window.t('js.media.see_link');
    if(btn){ btn.disabled=true; btn.classList.add('loading'); btn.textContent=window.t('js.loading'); }
    try{
      var r=await fetch(WEBHOOK_BASE+'/posts/idea-media-json?idea_id='+encodeURIComponent(idea.idea_id),{cache:'no-store'});
      var d=await r.json().catch(function(){return {};});
      if(!r.ok||d.success===false)throw new Error(d.message||('HTTP '+r.status));
      var items=applyLoadedMedia(i,d.data||[],revision);
      if(!items.length){ showToast(window.t('js.cons.no_media'),'info'); return false; }
      showToast(window.t('js.media.loaded',{count:items.length}),'success');
      return true;
    }catch(e){ showToast(window.t('js.media.load_failed')+' '+(e.message||e),'error'); return false; }
    finally{ if(btn&&document.body.contains(btn)){btn.disabled=false;btn.classList.remove('loading');btn.textContent=original;} }
  };

  var mediaSelectionQueues={};
  window.selectMedia=function(mediaId,i,clickedBtn){
    var key=String(ideaAt(i).idea_id||i),task=(mediaSelectionQueues[key]||Promise.resolve()).then(function(){return performMediaSelection(mediaId,i,clickedBtn);});
    mediaSelectionQueues[key]=task.catch(function(){});return task;
  };
  async function performMediaSelection(mediaId,i,clickedBtn){
    var idea=ideaAt(i);
    if(clickedBtn&&clickedBtn.dataset.loading==='1')return false;
    var original=clickedBtn?clickedBtn.textContent:window.t('js.choose_media');
    if(clickedBtn){clickedBtn.dataset.loading='1';clickedBtn.disabled=true;clickedBtn.classList.add('loading');clickedBtn.textContent=window.t('js.selecting');}
    try{
      var r=await fetch(WEBHOOK_BASE+'/media-select',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({idea_id:idea.idea_id,media_id:mediaId})});
      var d=await r.json().catch(function(){return {};});
      if(!r.ok||d.success===false)throw new Error(d.message||window.t('js.cons.select_failed'));
      idea.selected_media_id=mediaId;
      idea._mediaSelectionRevision=(idea._mediaSelectionRevision||0)+1;
      (idea.media||[]).forEach(function(m){m.media_role=String(m.id)===String(mediaId)?'cover':null;});
      syncLivePostMedia(i);
      document.querySelectorAll('[data-carousel-item="'+Number(i)+'"]').forEach(function(item){
        var selected=String(item.getAttribute('data-media-id')||'')===String(mediaId);
        var btn=item.querySelector('[data-select-media-btn]');
        if(btn){
          btn.disabled=selected;btn.setAttribute('aria-disabled',selected?'true':'false');
          btn.classList.toggle('selected',selected);btn.classList.toggle('primary',!selected);
          btn.classList.remove('loading');delete btn.dataset.loading;btn.textContent=selected?window.t('js.selected'):window.t('js.choose_media');
        }
        var badge=item.querySelector('[data-media-selected-badge]');
        if(selected&&!badge){badge=document.createElement('span');badge.className='status published';badge.setAttribute('data-media-selected-badge','');badge.textContent=window.t('js.selected');item.querySelector('.mediaCarouselMeta')?.appendChild(badge);}
        else if(!selected&&badge)badge.remove();
      });
      showToast(window.t('js.cons.media_selected'),'success');
      notifyPostMediaSelected(i);
    }catch(e){
      if(clickedBtn){clickedBtn.disabled=false;clickedBtn.classList.remove('loading');delete clickedBtn.dataset.loading;clickedBtn.textContent=original;}
      showToast(e.message||window.t('js.cons.select_failed'),'error');
    }
    return false;
  }
  window.downloadGalleryMedia=function(i,pos){
    var media=mediaByPos(i,pos);if(!media)return false;
    var item=document.querySelector('[data-carousel-item="'+Number(i)+'"][data-media-pos="'+Number(pos)+'"]');
    var el=item&&(item.querySelector('img')||item.querySelector('video'));
    var url=String(media.url||media.public_url||media.external_url||(el&&(el.currentSrc||el.src))||'').trim();
    if(!url){showToast(window.t('js.cons.no_download'),'error');return false;}
    var a=document.createElement('a');a.href=url;a.download=String(media.file_name||('media-'+(Number(pos)+1)));a.target='_blank';a.rel='noopener';
    document.body.appendChild(a);a.click();a.remove();return false;
  };
  window.openMediaEditModal=function(i,pos){
    var target=mediaByPos(i,pos);if(!target){showToast(window.t('js.cons.media_not_found'),'error');return false;}
    currentMediaMode='edit';currentMediaTarget=target;
    return window.openMediaModal(i,String(target.media_type||'').toLowerCase()==='video'?'video':'image',{mode:'edit',target:target});
  };
  window.deleteMedia=async function(mediaId,i){
    if(!(await window.pgConfirm(window.t('js.cons.confirm_delete_media'),{danger:true,confirmText:window.t('js.delete')})))return false;
    try{
      var r=await fetch(WEBHOOK_BASE+'/media-delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({media_id:mediaId})});
      var d=await r.json().catch(function(){return {};});
      if(!r.ok||d.success===false)throw new Error(d.message||'Suppression impossible.');
      showToast(window.t('js.cons.media_deleted'),'success');
      await window.loadIdeaMedia(i,1,null);
    }catch(e){ showToast(e.message||window.t('js.delete_failed'),'error'); }
    return false;
  };

  /* ---------- Génération de média — parité du modal n8n V90 ---------- */
  var mediaInspirationDataUrl='';
  var mediaFirstFrameDataUrl='';
  var mediaFirstFrameGeneratedUrl='';
  var mediaStyleState={image:[],video:[],firstframe:[]};
  function IMAGE_STYLES_LIST(){return [
    ['linkedin_pro',window.t('js.style.linkedin_pro')],['instagram_impact',window.t('js.style.instagram_impact')],['illustration_minimaliste',window.t('js.style.illustration_minimaliste')],
    ['illustration_b2b',window.t('js.style.illustration_b2b')],['mockup_saas',window.t('js.style.mockup_saas')],['photo_realiste',window.t('js.style.photo_realiste')],
    ['infographie',window.t('js.style.infographie')],['isometrique',window.t('js.style.isometrique')],['flat_design',window.t('js.style.flat_design')],['3d',window.t('js.style.3d')],
    ['3d_clean',window.t('js.style.3d_clean')],['cover_linkedin',window.t('js.style.cover_linkedin')],['visuel_reel',window.t('js.style.visuel_reel')],
    ['avatar',window.t('js.style.avatar')],['objet_anime',window.t('js.style.objet_anime')]
  ];}
  function VIDEO_STYLES_LIST(){return [
    ['demo_produit',window.t('js.style.demo_produit')],['video_explicative',window.t('js.style.video_explicative')],['avant_apres',window.t('js.style.avant_apres')],
    ['storytelling_court',window.t('js.style.storytelling_court')],['motion_design',window.t('js.style.motion_design')],['video_realiste',window.t('js.style.video_realiste')],
    ['avatar',window.t('js.style.avatar')],['objet_anime',window.t('js.style.objet_anime')]
  ];}
  function ASPECT_DESCRIPTIONS_MAP(){return {
    '4:5':window.t('js.aspect.4_5'),'3:4':window.t('js.aspect.4_5'),'1:1':window.t('js.aspect.1_1'),'16:9':window.t('js.aspect.16_9'),'9:16':window.t('js.aspect.9_16')
  };}
  function createMiniMultiSelect(id,options,stateKey){
    var mount=document.getElementById(id);if(!mount)return;
    mount.innerHTML='<div class="miniMultiBox"><div class="miniMultiTags"></div><input type="text" class="miniMultiInput" placeholder="'+window.t('js.search_or_add')+'" autocomplete="off"></div><div class="miniMultiOptions"></div>';
    var tags=mount.querySelector('.miniMultiTags'),input=mount.querySelector('.miniMultiInput'),opts=mount.querySelector('.miniMultiOptions');
    function render(){
      tags.innerHTML='';mediaStyleState[stateKey].forEach(function(v){
        var label=(options.find(function(o){return o[0]===v;})||[v,v])[1];var tag=document.createElement('span');tag.className='miniMultiTag';
        tag.innerHTML='<span></span><button type="button" aria-label="'+window.t('js.remove')+'">×</button>';tag.querySelector('span').textContent=label;
        tag.querySelector('button').onclick=function(){mediaStyleState[stateKey]=mediaStyleState[stateKey].filter(function(x){return x!==v;});render();};tags.appendChild(tag);
      });renderOptions();
    }
    function add(value){value=String(value||'').trim();if(!value)return;if(!mediaStyleState[stateKey].includes(value))mediaStyleState[stateKey].push(value);input.value='';render();}
    function renderOptions(){var q=input.value.trim().toLowerCase();opts.innerHTML='';var rows=options.filter(function(o){return !mediaStyleState[stateKey].includes(o[0])&&(!q||o[1].toLowerCase().includes(q)||o[0].includes(q));});
      rows.slice(0,15).forEach(function(o){var b=document.createElement('button');b.type='button';b.className='miniMultiOption';b.textContent=o[1];b.onmousedown=function(e){e.preventDefault();add(o[0]);};opts.appendChild(b);});
      if(q&&!rows.some(function(o){return o[1].toLowerCase()===q||o[0]===q;})){var b=document.createElement('button');b.type='button';b.className='miniMultiOption';b.textContent=window.t('js.add_prefix')+input.value.trim();b.onmousedown=function(e){e.preventDefault();add(input.value.trim());};opts.prepend(b);}
    }
    input.onfocus=function(){renderOptions();opts.classList.add('isOpen');};input.oninput=function(){renderOptions();opts.classList.add('isOpen');};
    input.onblur=function(){setTimeout(function(){opts.classList.remove('isOpen');},150);};input.onkeydown=function(e){if(e.key==='Enter'){e.preventDefault();var first=opts.querySelector('.miniMultiOption');if(first)first.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,cancelable:true}));else add(input.value);}};
    mount.querySelector('.miniMultiBox').onclick=function(){input.focus();};render();
  }
  function syncAspectPicker(selectId){
    var select=document.getElementById(selectId);var picker=document.querySelector('[data-aspect-select="'+selectId+'"]');if(!select||!picker)return;
    var value=select.value;var label=picker.querySelector('[data-aspect-current-label]');var desc=picker.querySelector('[data-aspect-current-description]');
    if(label)label.textContent=value;if(desc)desc.textContent=ASPECT_DESCRIPTIONS_MAP()[value]||window.t('pm.media.format');
    picker.querySelectorAll('[data-aspect-value]').forEach(function(b){b.classList.toggle('isSelected',b.getAttribute('data-aspect-value')===value);});
  }
  function bindAspectPickers(){
    document.querySelectorAll('[data-aspect-select]').forEach(function(picker){if(picker.__bound)return;picker.__bound=true;var id=picker.getAttribute('data-aspect-select');
      picker.addEventListener('click',function(e){var b=e.target.closest&&e.target.closest('[data-aspect-value]');if(!b)return;e.preventDefault();var select=document.getElementById(id);if(select){select.value=b.getAttribute('data-aspect-value');syncAspectPicker(id);if(id==='videoAspect')renderImageModels('videoFirstFrameModel');}picker.removeAttribute('open');});syncAspectPicker(id);});
  }
  function selectedMediaType(){return (document.querySelector('input[name="media_type"]:checked')||{}).value||'image';}
  var imageModels=[],imageModelAliases={},catalogRequest=0,catalogState='loading';
  var modelFields=['imageModel','videoFirstFrameModel'];
  var compactModelCount=5;
  function selectedImageModel(id){
    var value=document.getElementById(id).value;
    return imageModels.find(function(model){return model.id===value;});
  }
  function renderImageModels(id,saved){
    var select=document.getElementById(id),button=document.getElementById(id+'More');
    var frame=id==='videoFirstFrameModel';
    var current=imageModelAliases[saved]||saved||select.value;
    var videoAspect=document.getElementById('videoAspect').value;
    var eligible=imageModels.filter(function(model){
      if(frame)return !videoAspect||model.aspects.includes(videoAspect);
      return !mediaInspirationDataUrl||model.max_references>0;
    });
    var selected=eligible.find(function(model){return model.id===current;})||eligible[0];
    var expanded=button.getAttribute('aria-expanded')==='true';
    var visible=expanded?eligible:eligible.slice(0,compactModelCount);
    // Keep an edited or previously selected model visible in the compact list.
    if(selected&&!visible.includes(selected))visible[visible.length-1]=selected;
    select.replaceChildren();
    visible.forEach(function(model){select.add(new Option(model.name,model.id));});
    if(selected){
      select.value=selected.id;
    }else{
      var label=catalogState==='loading'?'js.loading':catalogState==='error'?'js.image_models.error':'js.image_models.empty';
      select.add(new Option(window.t(label),''));
    }
    select.disabled=!selected;
    select.title=select.selectedOptions[0].textContent;
    button.hidden=catalogState!=='error'&&eligible.length<=compactModelCount;
    button.textContent=window.t(catalogState==='error'?'js.image_models.retry':expanded?'js.image_models.less':'js.image_models.more');
    if(frame){
      var generateBtn=document.getElementById('videoFirstFrameGenerateBtn');
      generateBtn.disabled=!selected||generateBtn.dataset.busy==='true';
      syncFirstFrameQualityLabels();
    }else{
      syncQualityLabels();
    }
  }
  async function loadImageModels(){
    var request=++catalogRequest;
    imageModels=[];imageModelAliases={};catalogState='loading';
    modelFields.forEach(function(id){
      document.getElementById(id+'More').setAttribute('aria-expanded','false');
      renderImageModels(id);
    });
    try{
      var response=await fetch(WEBHOOK_BASE+'/media/image-models',{cache:'no-store'});
      var result=await response.json();
      if(request!==catalogRequest)return;
      if(!response.ok||!result.success||!Array.isArray(result.data)||!result.data.length)throw new Error();
      imageModels=result.data;imageModelAliases=result.aliases||{};catalogState='ready';
    }catch(error){
      if(request!==catalogRequest)return;
      catalogState='error';
    }
    renderImageModels('imageModel',mediaObjectMetadata(currentMediaTarget||{}).image_model);
    renderImageModels('videoFirstFrameModel');
  }
  document.addEventListener('click',function(event){
    var button=event.target.closest('.imageModelsMore');
    if(!button)return;
    if(catalogState==='error'){loadImageModels();return;}
    var id=button.getAttribute('aria-controls'),select=document.getElementById(id);
    var expand=button.getAttribute('aria-expanded')!=='true';
    button.setAttribute('aria-expanded',String(expand));
    renderImageModels(id);
    select.focus();
    if(expand&&select.showPicker){
      try{select.showPicker();}catch(e){/* The focused select remains keyboard accessible. */}
    }
  });
  function setImageQualityLabels(model,q,help){
    q.closest('.field').hidden=!!model&&!model.has_high_quality;
    if(!model)return;
    if(!model.has_high_quality)q.value='standard';
    q.options[0].textContent=window.t('js.q.std')+(model.standard_resolution?' ('+model.standard_resolution+')':'');
    q.options[1].textContent=window.t('js.q.high')+(model.high_resolution?' ('+model.high_resolution+')':'');
    if(help)help.textContent=window.t('js.q.help_image');
  }
  var videoModels=[],videoRequest=0;
  function videoField(id){return document.getElementById('video'+id);}
  function updateVideoPrice(hasFrame){
    const output=videoField('Price');
    const model=videoModels.find(m=>m.id===videoField('Model').value);
    if(!model){output.textContent='';return;}
    const prices=model.pricing||{}, seconds=Number(videoField('Duration').value);
    const resolution=videoField('Resolution').value.toLowerCase();
    const quality=videoField('Quality').value.toLowerCase();
    const audio=videoField('Audio').checked?'with_audio':'without_audio';
    const money=n=>n.toLocaleString(document.documentElement.lang||undefined,{
      style:'currency',currency:'USD',currencyDisplay:'code',maximumFractionDigits:6
    });
    const read=(...keys)=>{
      for(const key of keys){
        const raw=prices[key];
        if(raw!=null&&String(raw).trim()&&Number.isFinite(+raw)&&+raw>=0)
          return key.startsWith('cents_')?+raw/100:+raw;
      }
    };
    const token=read('video_tokens_'+resolution,'video_tokens_'+audio,'video_tokens');
    if(token!=null){
      output.textContent=money(token*1000)+' / 1 000 tokens · '+window.t('js.video.variable_cost');
      return;
    }
    const rate=read('duration_seconds_'+audio+'_'+resolution,'duration_seconds_'+audio,
      'duration_seconds_'+resolution,'duration_seconds','video_output_seconds_'+resolution,
      'cents_per_video_output_second_'+resolution,'cents_per_second_output_'+quality+'_'+resolution,
      'cents_per_second_output_'+resolution,'cents_per_second_output');
    if(rate==null||!seconds){output.textContent=window.t('js.video.no_price');return;}
    if(hasFrame===undefined)hasFrame=!!videoField('FirstFramePreview').querySelector('img');
    const extra=hasFrame?(read('cents_per_image_input')||0):0;
    const variable=Object.keys(prices).some(k=>k.startsWith('long_duration_'));
    output.textContent=variable?money(rate)+'/s · '+window.t('js.video.variable_cost'):
      window.t('js.video.estimate')+' ≈ '+money(seconds*rate+extra)+' ('+seconds+' s × '+money(rate)+'/s'+(extra?' + '+money(extra):'')+')';
  }
  function videoChoices(id,values,preferred){
    var field=videoField(id),options=Array.isArray(values)?values.filter(function(value){return value!==null&&value!==undefined&&String(value).trim()!=='';}):[];
    field.replaceChildren();
    options.forEach(function(value){
      var label=id==='Duration'?window.t('pm.media.sec',{n:value}):value;
      field.add(new Option(label,value));
    });
    var selected=options.find(function(value){return String(value)===String(preferred);});
    field.value=String(selected===undefined?(options[0]===undefined?'':options[0]):selected);
    field.closest('.field').hidden=!options.length;
  }
  function applyVideoModel(saved){
    var model=videoModels.find(function(m){return m.id===videoField('Model').value;});
    if(!model)return;
    videoChoices('Duration',model.durations,saved.duration||6);
    videoChoices('Aspect',model.aspects,saved.aspect_ratio||'9:16');
    videoChoices('Resolution',model.resolutions,saved.resolution||'480p');
    videoChoices('Quality',model.qualities,saved.video_quality||'low');
    videoField('Audio').closest('.field').hidden=!model.audio;
    videoField('Audio').checked=model.audio&&!!saved.generate_audio;
    videoField('FirstFrameField').hidden=!model.first_frame;
    videoField('FirstFrameSource').value='none';
    mediaFirstFrameGeneratedUrl='';mediaFirstFrameDataUrl='';
    renderImageModels('videoFirstFrameModel');
    updateVideoFirstFrameUi();
    syncQualityLabels();
  }
  async function loadVideoModels(){
    var request=++videoRequest,select=videoField('Model'),status=videoField('CatalogStatus');
    videoModels=[];select.replaceChildren();select.disabled=true;
    videoField('Price').textContent='';
    videoField('Retry').hidden=true;status.textContent=window.t('js.loading');
    syncQualityLabels();
    try{
      var response=await fetch(WEBHOOK_BASE+'/media/video-models',{cache:'no-store'});
      var body=await response.json();
      if(request!==videoRequest)return;
      if(!response.ok||!body.success||!body.data.length)throw Error(body.message||window.t('js.gen_failed'));
      var saved=mediaObjectMetadata(currentMediaTarget||{});
      videoModels=body.data;
      videoModels.forEach(function(m){select.add(new Option(m.name,m.id));});
      var preferred=saved.video_model||body.default;
      if(videoModels.some(function(m){return m.id===preferred;}))select.value=preferred;
      select.disabled=false;status.textContent='';
      applyVideoModel(saved);
    }catch(error){
      if(request!==videoRequest)return;
      select.disabled=true;status.textContent=error.message;videoField('Retry').hidden=false;
      syncQualityLabels();
    }
  }
  document.addEventListener('click',function(e){if(e.target.id==='videoRetry')loadVideoModels();});
  function syncQualityLabels(){
    var type=selectedMediaType(),q=document.getElementById('mediaQuality'),help=document.getElementById('mediaQualityHelp');if(!q)return;
    var model=selectedImageModel('imageModel');
    var confirm=document.getElementById('mediaModalConfirm');
    confirm.disabled=confirm.dataset.busy==='true'||(type==='image'&&!model);
    if(type==='video'){
      q.closest('.field').hidden=true;
      confirm.disabled=confirm.dataset.busy==='true'||videoField('Model').disabled||!videoField('Model').value;
      return;
    }
    setImageQualityLabels(model,q,help);
    if(!model)return;
    var aspect=document.getElementById('imageAspect'),portrait=document.querySelector('[data-image-portrait]');
    var portraitRatio=model.aspects.includes('4:5')?'4:5':'3:4';
    portrait.dataset.aspectValue=portraitRatio;
    portrait.querySelector('b').textContent=portraitRatio;
    var ratios=[];
    document.querySelectorAll('[data-aspect-select="imageAspect"] [data-aspect-value]').forEach(function(option){
      var value=option.dataset.aspectValue,available=model.aspects.includes(value);
      option.style.display=available?'':'none';
      if(available)ratios.push(value);
    });
    document.getElementById('imageAspectField').style.display=ratios.length?'block':'none';
    if(!ratios.includes(aspect.value))aspect.value=ratios[0]||'';
    syncAspectPicker('imageAspect');
  }
  function populateFirstFrames(i){
    var idea=ideaAt(i),picker=document.getElementById('videoFirstFrameCarouselImage');if(!picker)return;
    picker.innerHTML='';
    var images=readyMediaItems(idea.media||[]).filter(function(m){return String(m.media_type||'').toLowerCase()==='image';});
    if(!images.length){var empty=document.createElement('option');empty.value='';empty.textContent=window.t('js.ff.no_image');picker.appendChild(empty);picker.disabled=true;}
    else{picker.disabled=false;images.forEach(function(m,pos){var o=document.createElement('option');o.value=m.url;o.textContent=window.t('js.image')+' '+(pos+1)+(m.file_name?' · '+m.file_name:'');picker.appendChild(o);});}
    var source=document.getElementById('videoFirstFrameSource');if(source)source.value='none';
    var status=document.getElementById('videoFirstFrameStatus');if(status)status.textContent=window.t('js.ff.none_active');
    updateVideoFirstFrameUi();
  }
  function syncFirstFrameQualityLabels(){
    var q=document.getElementById('videoFirstFrameQuality'),model=document.getElementById('videoFirstFrameModel'),help=document.getElementById('videoFirstFrameQualityHelp');if(!q||!model)return;
    setImageQualityLabels(selectedImageModel('videoFirstFrameModel'),q,help);
  }
  function updateVideoFirstFrameUi(){
    var source=document.getElementById('videoFirstFrameSource'),wrap=document.getElementById('videoFirstFrameCarouselPickerWrap'),upload=document.getElementById('videoFirstFrameUploadBtn'),gen=document.getElementById('videoFirstFrameGenerateOptions'),preview=document.getElementById('videoFirstFramePreview'),status=document.getElementById('videoFirstFrameStatus');
    if(!source)return;var value=source.value||'none';if(wrap)wrap.style.display=value==='selected_image'?'block':'none';if(upload)upload.style.display=value==='upload'?'inline-flex':'none';if(gen)gen.style.display=value==='generate_image'?'block':'none';
    if(value==='generate_image'){createMiniMultiSelect('videoFirstFrameStyleSelect',IMAGE_STYLES_LIST(),'firstframe');syncFirstFrameQualityLabels();}
    var url='';if(value==='selected_image')url=document.getElementById('videoFirstFrameCarouselImage')?.value||'';else if(value==='upload')url=mediaFirstFrameDataUrl;else if(value==='generate_image')url=mediaFirstFrameGeneratedUrl;
    if(preview)preview.innerHTML=url?'<img src="'+esc(url)+'" alt="'+window.t('js.ff.alt')+'">':'';
    if(status)status.textContent=url?window.t('js.ff.active'):window.t('js.ff.none_active');
    updateVideoPrice(!!url);
  }
  function toggleMediaOptions(){
    var type=selectedMediaType();document.querySelectorAll('#modalMediaType .mediaTypeOption').forEach(function(l){var r=l.querySelector('input');l.classList.toggle('active',!!(r&&r.checked));});
    document.getElementById('mediaModalBox').classList.toggle('videoMode',type==='video');
    ['mediaInspirationField','imageModelField','imageStyleField','imageAspectField','mediaInstructionsField'].forEach(function(id){var e=document.getElementById(id);if(e)e.style.display=type==='image'?'block':'none';});
    var v=document.getElementById('videoOptions');if(v)v.style.display=type==='video'?'block':'none';syncQualityLabels();if(type==='video'){updateVideoFirstFrameUi();if(!videoModels.length)loadVideoModels();}
    var btn=document.getElementById('mediaModalConfirm');if(btn){btn.textContent=type==='video'?window.t('js.gen_video'):window.t('js.gen_image');btn.classList.toggle('ok',type==='video');}
  }
  window.openMediaModal=function(i,forcedType,options){
    options=options&&typeof options==='object'?options:{};
    currentMediaIndex=Number(i);
    if(options.mode==='edit'){currentMediaMode='edit';currentMediaTarget=options.target||currentMediaTarget||null;}else if(currentMediaMode!=='edit'){currentMediaMode='create';currentMediaTarget=null;}
    var target=currentMediaMode==='edit'?currentMediaTarget:null;
    var metadata=mediaObjectMetadata(target||{});
    mediaInspirationDataUrl='';mediaFirstFrameDataUrl='';mediaFirstFrameGeneratedUrl='';mediaStyleState.image=[];mediaStyleState.video=[];mediaStyleState.firstframe=[];
    document.getElementById('mediaModalStatus').textContent='';document.getElementById('mediaModalStatus').className='modalStatus';
    document.getElementById('mediaInstructions').value='';document.getElementById('modalVideoScenarioText').value='';
    document.getElementById('mediaInspirationStatus').textContent=window.t('pm.media.inspi.empty');
    document.getElementById('mediaQuality').value='standard';document.getElementById('videoDuration').value='6';document.getElementById('videoFirstFrameQuality').value='standard';document.getElementById('videoFirstFrameInstructions').value='';
    document.getElementById('imageAspect').value='4:5';document.getElementById('videoAspect').value='9:16';
    var targetType=target&&String(target.media_type||'').toLowerCase()==='video'?'video':'image';
    var requested=(forcedType==='video'||forcedType==='image')?forcedType:(target?targetType:'image');
    if(target){
      document.getElementById('mediaQuality').value=String(metadata.quality||'standard').toLowerCase()==='haute'?'haute':'standard';
      var aspect=String(metadata.aspect_ratio||'');if(requested==='video'&&['9:16','16:9'].includes(aspect))document.getElementById('videoAspect').value=aspect;if(requested==='image'&&['4:5','3:4','1:1','16:9'].includes(aspect))document.getElementById('imageAspect').value=aspect;
      var styles=String(metadata.visual_style||'').split(',').map(function(v){return v.trim();}).filter(Boolean);mediaStyleState[requested]=styles;
      if(requested==='video'){document.getElementById('videoDuration').value=String([4,6,8,10,12,15].includes(Number(metadata.duration))?Number(metadata.duration):6);document.getElementById('modalVideoScenarioText').value=String(metadata.user_instructions||target.scenario_text||target.prompt||'');}
      else{document.getElementById('mediaInstructions').value=String(metadata.user_instructions||'');mediaInspirationDataUrl=String(target.url||'');document.getElementById('mediaInspirationStatus').textContent=window.t('js.ff.current_as_ref');}
    }
    document.querySelectorAll('input[name="media_type"]').forEach(function(r){r.checked=r.value===requested;r.disabled=!!target&&r.value!==requested;var label=r.closest('.mediaTypeOption');if(label)label.style.opacity=r.disabled?'0.45':'1';});
    var badge=document.getElementById('mediaUseMacaron');badge.checked=typeof metadata.use_macaron==='boolean'?metadata.use_macaron:ideaAt(i).use_macaron!==false;
    document.getElementById('mediaMacaronPosition').value=metadata.macaron_position||'bottom-right';
    window.syncMediaMacaron();
    var idea=ideaAt(i);document.getElementById('mediaModalIdea').innerHTML='<b>#'+(Number(i)+1)+' · '+esc(idea.post_title||idea.title||window.t('js.post'))+'</b><br><span>'+esc(idea.recommended_format||'post')+'</span>';
    var title=document.getElementById('mediaModalTitle'),desc=document.getElementById('mediaModalDescription');
    if(title)title.textContent=target?window.t('js.media.edit_title'):window.t('pv.media.generate');
    if(desc)desc.textContent=target?window.t('js.media.edit_desc'):window.t('pm.media.desc');
    videoRequest++;videoModels=[];videoField('Model').disabled=true;
    loadImageModels();
    createMiniMultiSelect('imageStyleSelect',IMAGE_STYLES_LIST(),'image');createMiniMultiSelect('videoStyleSelect',VIDEO_STYLES_LIST(),'video');bindAspectPickers();populateFirstFrames(i);toggleMediaOptions();
    var confirm=document.getElementById('mediaModalConfirm');if(confirm&&target)confirm.textContent=requested==='video'?window.t('js.edit_video'):window.t('js.edit_image');
    document.getElementById('mediaModal').classList.add('isVisible');return false;
  };
  window.closeMediaModal=function(){document.getElementById('mediaModal').classList.remove('isVisible');currentMediaIndex=null;currentMediaMode='create';currentMediaTarget=null;document.querySelectorAll('input[name="media_type"]').forEach(function(r){r.disabled=false;var label=r.closest('.mediaTypeOption');if(label)label.style.opacity='1';});return false;};
  document.addEventListener('change',function(e){
    if(!e.target)return;
    if(e.target.name==='media_type')toggleMediaOptions();
    if(e.target.id==='videoModel')applyVideoModel({});
    if(['videoResolution','videoDuration','videoAudio','videoQuality'].includes(e.target.id))updateVideoPrice();
    if(e.target.id==='videoAspect')renderImageModels('videoFirstFrameModel');
    if(modelFields.includes(e.target.id)){
      e.target.title=e.target.selectedOptions[0].textContent;
      if(e.target.id==='imageModel')syncQualityLabels();
      else syncFirstFrameQualityLabels();
    }
    if(['videoFirstFrameSource','videoFirstFrameCarouselImage'].includes(e.target.id))updateVideoFirstFrameUi();
  });
  window.chooseMediaInspiration=function(){var f=document.getElementById('mediaInspirationFile');if(f)f.click();return false;};
  document.addEventListener('change',function(e){if(!e.target||e.target.id!=='mediaInspirationFile')return;var file=e.target.files&&e.target.files[0];if(!file)return;if(!String(file.type||'').startsWith('image/')){showToast(window.t('js.pick_image'),'error');return;}if(file.size>12*1024*1024){showToast(window.t('js.image_too_large_12'),'error');return;}var reader=new FileReader();reader.onload=function(){mediaInspirationDataUrl=String(reader.result||'');renderImageModels('imageModel');document.getElementById('mediaInspirationStatus').textContent=window.t('js.ff.imported',{name:file.name});};reader.onerror=function(){showToast(window.t('js.image_read_failed'),'error');};reader.readAsDataURL(file);});
  window.importVideoFirstFrame=function(){
    if(currentMediaIndex===null)return false;var input=document.createElement('input');input.type='file';input.accept='image/png,image/jpeg,image/webp';input.style.display='none';document.body.appendChild(input);
    input.onchange=function(){var file=input.files&&input.files[0];input.remove();if(!file)return;if(!String(file.type||'').startsWith('image/')){showToast(window.t('js.image_format_invalid'),'error');return;}if(file.size>25*1024*1024){showToast(window.t('js.image_too_large_25'),'error');return;}var reader=new FileReader();reader.onload=function(){mediaFirstFrameDataUrl=String(reader.result||'');mediaFirstFrameGeneratedUrl='';updateVideoFirstFrameUi();showToast(window.t('js.ff.imported_ok'),'success');};reader.onerror=function(){showToast(window.t('js.image_read_failed'),'error');};reader.readAsDataURL(file);};input.click();return false;
  };
  window.generateVideoFirstFrameImage=async function(){
    if(currentMediaIndex===null||!selectedImageModel('videoFirstFrameModel')||document.getElementById('videoFirstFrameGenerateBtn').disabled)return false;var styles=mediaStyleState.firstframe||[],status=document.getElementById('mediaModalStatus'),btn=document.getElementById('videoFirstFrameGenerateBtn');if(!styles.length){status.textContent=window.t('js.ff.pick_style');status.className='modalStatus error';return false;}
    var i=currentMediaIndex,idea=ideaAt(i),aspect=document.getElementById('videoAspect').value||'9:16',instructions=document.getElementById('videoFirstFrameInstructions').value||'';
    var prompt=[window.t('js.prompt.first_frame_intro'),ideaContext(i),window.t('js.prompt.requested_style',{styles:styles.join(', ')}),window.t('js.prompt.required_format',{format:aspect}),instructions?window.t('js.prompt.user_instructions',{instructions:instructions}):'',window.t('js.prompt.first_frame_constraints')].filter(Boolean).join('\n\n');
    btn.dataset.busy='true';btn.disabled=true;status.textContent=window.t('js.ff.generating');status.className='modalStatus show';
    try{var r=await fetch(WEBHOOK_BASE+'/post-ideas-image',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({idea_id:idea.idea_id,prompt:prompt,aspect_ratio:aspect,quality:document.getElementById('videoFirstFrameQuality').value,image_model:document.getElementById('videoFirstFrameModel').value,visual_style:styles.join(', ')})});var d=await r.json().catch(function(){return {};});if(!r.ok||d.success===false)throw new Error(d.message||('HTTP '+r.status));var url=String((d.data||{}).url||'').trim();if(!url)throw new Error(window.t('js.ff.no_url'));mediaFirstFrameGeneratedUrl=url;mediaFirstFrameDataUrl='';document.getElementById('videoFirstFrameSource').value='generate_image';updateVideoFirstFrameUi();status.textContent=window.t('js.ff.generated');status.className='modalStatus show';await window.loadIdeaMedia(i,1,null);}
    catch(e){status.textContent=e.message||window.t('js.ff.gen_failed');status.className='modalStatus error';}finally{delete btn.dataset.busy;btn.disabled=!selectedImageModel('videoFirstFrameModel');}return false;
  };
  function ideaContext(i){var idea=ideaAt(i);return [idea.post_title||idea.title,idea.full_text,idea.summary,idea.business_problem_solved,idea.ai_or_software_solution,idea.concrete_application_example].filter(Boolean).join('\n\n');}
  function buildMediaPrompt(i,type){
    var idea=ideaAt(i),styles=mediaStyleState[type]||[],instructions=type==='video'?document.getElementById('modalVideoScenarioText').value:document.getElementById('mediaInstructions').value;
    var aspect=type==='video'?document.getElementById('videoAspect').value:document.getElementById('imageAspect').value;
    var base=window.t(type==='video'?'js.prompt.video_intro':'js.prompt.image_intro');
    return [base,ideaContext(i),window.t('js.prompt.requested_style',{styles:styles.join(', ')}),aspect?window.t('js.prompt.required_format',{format:aspect}):'',instructions?window.t('js.prompt.user_instructions',{instructions:instructions}):'',window.t(type==='image'?'js.prompt.image_constraints':'js.prompt.video_constraints')].filter(Boolean).join('\n\n');
  }
  window.generateMediaInstructionsWithAI=async function(){
    if(currentMediaIndex===null)return false;var type=selectedMediaType();var btn=document.getElementById(type==='video'?'modalRegenerateScenarioBtn':'mediaGeneratePromptBtn');var status=document.getElementById('mediaModalStatus');if(btn)btn.disabled=true;status.textContent=window.t('js.instr.generating');status.className='modalStatus show';
    try{var r=await fetch(WEBHOOK_BASE+'/post-ideas-media-assist',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({idea_id:ideaAt(currentMediaIndex).idea_id,media_type:type,aspect_ratio:type==='video'?document.getElementById('videoAspect').value:document.getElementById('imageAspect').value,styles:mediaStyleState[type],current_instructions:type==='video'?document.getElementById('modalVideoScenarioText').value:document.getElementById('mediaInstructions').value,duration:Number(document.getElementById('videoDuration').value||6)})});var d=await r.json().catch(function(){return {};});if(!r.ok||d.success===false)throw new Error(d.message||('HTTP '+r.status));var text=String((d.data||{}).instructions||'').trim();if(!text)throw new Error(window.t('js.strat.no_instructions'));var field=document.getElementById(type==='video'?'modalVideoScenarioText':'mediaInstructions');field.value=text;field.dispatchEvent(new Event('input',{bubbles:true}));status.textContent=window.t('js.instr.generated');status.className='modalStatus show';}
    catch(e){status.textContent=e.message||window.t('js.instr.gen_failed');status.className='modalStatus error';}finally{if(btn)btn.disabled=false;}return false;
  };
  window.confirmMediaModal=async function(){
    if(currentMediaIndex===null)return false;var i=currentMediaIndex,idea=ideaAt(i),type=selectedMediaType(),status=document.getElementById('mediaModalStatus'),loader=document.getElementById('mediaLoader'),confirm=document.getElementById('mediaModalConfirm');var styles=mediaStyleState[type]||[];
    if(confirm.disabled||(type==='image'&&!selectedImageModel('imageModel')))return false;
    if(!styles.length){status.textContent=window.t('js.pick_style',{type:(type==='video'?window.t('js.video').toLowerCase():window.t('js.image').toLowerCase())});status.className='modalStatus error';return false;}
    var aspect=type==='video'?document.getElementById('videoAspect').value:document.getElementById('imageAspect').value;
    var rawInstructions=type==='video'?(document.getElementById('modalVideoScenarioText').value||''):(document.getElementById('mediaInstructions').value||'');
    var payload={idea_id:idea.idea_id,prompt:buildMediaPrompt(i,type),aspect_ratio:aspect,quality:document.getElementById('mediaQuality').value,visual_style:styles.join(', '),user_instructions:rawInstructions,use_macaron:document.getElementById('mediaUseMacaron').checked,macaron_position:document.getElementById('mediaMacaronPosition').value};
    if(currentMediaMode==='edit'&&currentMediaTarget)payload.edit_source_media_id=String(currentMediaTarget.id||'');
    if(type==='image'){payload.image_model=document.getElementById('imageModel').value;if(mediaInspirationDataUrl)payload.image_refs=[mediaInspirationDataUrl];}
    else{payload.video_model=videoField('Model').value;
      payload.resolution=videoField('Resolution').value;
      payload.video_quality=videoField('Quality').value;
      payload.generate_audio=videoField('Audio').checked;
      delete payload.quality;
      payload.duration=Number(document.getElementById('videoDuration').value||6);payload.scenario=rawInstructions;var ffSource=document.getElementById('videoFirstFrameSource').value,ff='';if(ffSource==='selected_image')ff=document.getElementById('videoFirstFrameCarouselImage').value||'';else if(ffSource==='upload')ff=mediaFirstFrameDataUrl;else if(ffSource==='generate_image')ff=mediaFirstFrameGeneratedUrl;if(ff)payload.first_frame_url=ff;}
    status.textContent=window.t('js.generating');status.className='modalStatus show';if(loader)loader.classList.add('show');confirm.dataset.busy='true';confirm.disabled=true;
    try{var endpoint=type==='video'?'/post-ideas-video':'/post-ideas-image';var r=await fetch(WEBHOOK_BASE+endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});var d=await r.json().catch(function(){return {};});if(!r.ok||d.success===false)throw new Error(d.message||('HTTP '+r.status));var created=d.data||{};showToast(type==='video'?window.t('js.video.launched'):window.t('js.image.generated'),'success');window.closeMediaModal();if(type==='image')await window.loadIdeaMedia(i,1,null);else if(created.media_id){var jobKey='media-'+String(created.media_id);pollVideoMediaUntilFinished(i,String(created.media_id),jobKey);}}
    catch(e){status.textContent=e.message||window.t('js.gen_failed');status.className='modalStatus error';}
    finally{if(loader)loader.classList.remove('show');delete confirm.dataset.busy;syncQualityLabels();}return false;
  };
  window.syncMediaMacaron=function(){
    var enabled=document.getElementById('mediaUseMacaron').checked;
    document.getElementById('mediaMacaronPositionWrap').style.display=enabled?'flex':'none';
    document.getElementById('mediaMacaronThumbImg').parentElement.style.display=enabled?'flex':'none';
  };
  var mediaUploadsInProgress=new Set();
  window.importMedia=function(i){
    if(mediaUploadsInProgress.has(i))return false;
    var input=document.createElement('input');input.type='file';input.multiple=true;
    input.accept='image/jpeg,image/png,image/webp,video/mp4,video/quicktime,.mov';
    input.onchange=async function(){
      var files=Array.from(input.files||[]);if(!files.length)return;
      mediaUploadsInProgress.add(i);
      var imported=0;
      try{
        for(var file of files){
          var limit=file.type.startsWith('image/')?20:100;
          if(file.size>limit*1024*1024){showToast(file.name+' : '+limit+' Mo maximum.','error');continue;}
          showToast('Import de '+file.name+' en cours…','info');
          var form=new FormData();form.append('idea_id',ideaAt(i).idea_id);form.append('file',file);
          try{
            var r=await fetch(WEBHOOK_BASE+'/post-ideas-media-upload',{method:'POST',body:form});
            var d=await r.json().catch(function(){return {};});
            if(!r.ok||d.success===false)throw new Error(d.message||window.t('js.import_failed'));
            imported++;
          }catch(e){showToast(file.name+' : '+(e.message||window.t('js.import_failed')),'error');}
        }
        if(imported){await window.loadIdeaMedia(i,1,null);showToast(imported+' média(s) importé(s).','success');}
      }finally{mediaUploadsInProgress.delete(i);}
    };
    input.click();return false;
  };

  var pixabayState={idea:null,page:1,hasMore:false,filters:'',mediaType:'image',selected:new Set(),busy:false};
  function pixabayStatus(message,error){var el=document.getElementById('pixabayStatus');el.textContent=message;el.className=error?'error':'';}
  function syncPixabaySuggestions(){
    var value=' '+document.getElementById('pixabayQuery').value.trim().replace(/\s+/g,' ').toLocaleLowerCase()+' ';
    document.querySelectorAll('#pixabaySuggestions button').forEach(function(button){
      button.setAttribute('aria-pressed',String(value.includes(' '+button.dataset.query.toLocaleLowerCase()+' ')));
    });
  }
  function syncPixabayButtons(){
    var state=pixabayState;
    document.getElementById('pixabayPrev').disabled=state.busy||state.page<=1;
    document.getElementById('pixabayNext').disabled=state.busy||!state.hasMore;
    var importButton=document.getElementById('pixabayImportBtn');
    importButton.disabled=state.busy||!state.selected.size;
    importButton.textContent=state.selected.size?'Ajouter la sélection ('+state.selected.size+')':'Ajouter la sélection';
    document.getElementById('pixabayPage').closest('nav').hidden=state.page<=1&&!state.hasMore;
    document.getElementById('pixabaySearchBtn').disabled=state.busy;
    document.getElementById('pixabayMediaType').disabled=state.busy;
    document.getElementById('pixabayOrientation').disabled=state.busy||document.getElementById('pixabayRatio').value!=='all';
    document.getElementById('pixabayRatio').disabled=state.busy;
    document.querySelectorAll('#pixabaySuggestions button').forEach(function(button){button.disabled=state.busy;});
    document.querySelectorAll('#pixabayResults input').forEach(function(input){input.disabled=state.busy;});
  }
  window.openPixabay=async function(i){
    if(pixabayState.busy)return false;
    pixabayState.idea=i;pixabayState.selected.clear();pixabayState.page=1;pixabayState.hasMore=false;
    document.getElementById('pixabayResults').replaceChildren();document.getElementById('pixabayPage').textContent='';
    document.getElementById('pixabayQuery').value='';document.getElementById('pixabaySuggestions').replaceChildren();
    pixabayStatus('Analyse du sujet du post…');syncPixabayButtons();
    document.getElementById('pixabayModal').classList.add('isVisible');document.getElementById('pixabayQuery').focus();
    pixabayState.busy=true;syncPixabayButtons();
    try{
      var idea=ideaAt(i),editor=postBox(i);
      var r=await fetch(WEBHOOK_BASE+'/media/pixabay/keywords',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({idea_id:idea.idea_id,title:idea.post_title||idea.title||'',post_text:editor?editor.value:(idea.full_text||idea.summary||'')})});
      var d=await r.json().catch(function(){return {};});if(!r.ok||d.success===false)throw new Error(d.message||'Analyse du post impossible.');
      d.data.queries.forEach(function(query){
        var button=document.createElement('button');button.type='button';button.className='pixabayButton';button.textContent=query;button.dataset.query=query;button.setAttribute('aria-pressed','false');
        button.onclick=function(){
          if(pixabayState.busy)return;
          var input=document.getElementById('pixabayQuery'),value=input.value.trim().replace(/\s+/g,' ');
          if(button.getAttribute('aria-pressed')==='true'){
            var padded=' '+value+' ',index=padded.toLocaleLowerCase().indexOf(' '+query.toLocaleLowerCase()+' ');
            value=(padded.slice(0,index)+' '+padded.slice(index+query.length+2)).trim().replace(/\s+/g,' ');
          }else{value=(value+' '+query).trim();}
          if(value.length>100){pixabayStatus('La recherche est limitée à 100 caractères. Retirez une suggestion avant d’en ajouter une autre.',true);return;}
          input.value=value;syncPixabaySuggestions();
          pixabayStatus('Vous pouvez combiner plusieurs suggestions. Cliquez sur Rechercher pour actualiser les résultats.');
        };
        document.getElementById('pixabaySuggestions').append(button);
      });
      pixabayStatus('Saisissez un mot-clé ou choisissez une suggestion, puis cliquez sur Rechercher.');
    }catch(e){pixabayStatus(e.message||'Analyse du post impossible.',true);return false;}
    finally{pixabayState.busy=false;syncPixabayButtons();}
    return false;
  };
  window.closePixabay=function(){
    if(pixabayState.busy)return false;
    document.getElementById('pixabayModal').classList.remove('isVisible');
    var trigger=document.querySelector('#media-slot-'+pixabayState.idea+' [onclick*="openPixabay"]');if(trigger)trigger.focus();return false;
  };
  async function searchPixabay(page,paginating){
    if(pixabayState.busy)return;
    var params=new URLSearchParams(paginating?pixabayState.filters:{
      q:document.getElementById('pixabayQuery').value.trim(),
      media_type:document.getElementById('pixabayMediaType').value
    });
    var mediaType=params.get('media_type');
    if(!paginating&&mediaType==='image'){
      var ratio=document.getElementById('pixabayRatio').value;
      params.set('ratio',ratio);
      if(ratio==='all')params.set('orientation',document.getElementById('pixabayOrientation').value);
    }
    var filters=params.toString();
    if(filters!==pixabayState.filters){
      pixabayState.selected.clear();pixabayState.page=1;pixabayState.hasMore=false;
      document.getElementById('pixabayResults').replaceChildren();
      document.getElementById('pixabayPage').textContent='';
    }
    if(!params.get('q')||!pixabayForm.reportValidity()){syncPixabayButtons();return;}
    pixabayState.busy=true;syncPixabayButtons();pixabayStatus('Recherche en cours…');
    try{
      params.set('page',page);
      var r=await fetch(WEBHOOK_BASE+'/media/pixabay?'+params);
      var d=await r.json().catch(function(){return {};});if(!r.ok||d.success===false)throw new Error(d.message||'Recherche impossible.');
      pixabayState.filters=filters;pixabayState.page=page;pixabayState.hasMore=d.data.has_more;
      pixabayState.mediaType=mediaType;
      var results=document.getElementById('pixabayResults');results.replaceChildren();
      var isVideo=mediaType==='video',items=isVideo?d.data.videos:d.data.photos;
      items.forEach(function(photo){
        var card=document.createElement('div');card.className='pixabayPhoto';
        var label=document.createElement('label');
        if(isVideo){
          var video=document.createElement('video');video.poster=photo.preview;video.src=photo.video_url;
          video.controls=true;video.preload='none';video.playsInline=true;video.setAttribute('aria-label',photo.tags||'Vidéo Pixabay');card.append(video);
        }else{
          var image=document.createElement('img');image.src=photo.preview;image.alt=photo.tags;image.loading='lazy';label.append(image);
        }
        var text=document.createElement('span'),check=document.createElement('input');check.type='checkbox';check.dataset.photoId=photo.id;check.checked=pixabayState.selected.has(photo.id);
        check.addEventListener('change',function(){if(check.checked)pixabayState.selected.add(photo.id);else pixabayState.selected.delete(photo.id);syncPixabayButtons();});
        var choice=isVideo?'Choisir cette vidéo':'Choisir cette photo';
        if(isVideo&&photo.duration)choice+=' · '+photo.duration+' s';
        if(!isVideo&&photo.width&&photo.height)choice+=' · '+photo.width+' × '+photo.height;
        text.append(check,document.createTextNode(choice));label.append(text);
        var credit=document.createElement('a');credit.href=photo.page_url;credit.target='_blank';credit.rel='noopener noreferrer';credit.textContent=photo.author+' · Pixabay';
        card.append(label,credit);results.append(card);
      });
      document.getElementById('pixabayPage').textContent='Page '+page;
      pixabayStatus(items.length?'Sélectionnez les médias à ajouter.':
        pixabayState.hasMore?'Aucun résultat sur cette page. Essayez la page suivante.':'Aucun résultat. Essayez d’autres mots-clés ou filtres.');
    }catch(e){pixabayStatus(e.message||'Recherche impossible.',true);}
    finally{pixabayState.busy=false;syncPixabayButtons();}
  }
  var pixabayForm=document.getElementById('pixabaySearchForm');
  if(pixabayForm){
    document.getElementById('pixabayMediaType').addEventListener('change',function(){
      var video=this.value==='video';
      document.getElementById('pixabayOrientationField').hidden=video;
      document.getElementById('pixabayImageFormat').hidden=video;
    });
    document.getElementById('pixabayModal').addEventListener('keydown',function(event){
      if(event.key==='Escape'){event.preventDefault();window.closePixabay();return;}
      if(event.key!=='Tab')return;
      var controls=Array.from(this.querySelectorAll('button:not(:disabled),input:not(:disabled),select:not(:disabled),a[href],video[controls]'))
        .filter(function(control){return control.getClientRects().length;});
      var first=controls[0],last=controls[controls.length-1];
      if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}
      if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}
    });
    document.getElementById('pixabayRatio').addEventListener('change',syncPixabayButtons);
    document.getElementById('pixabayQuery').addEventListener('input',syncPixabaySuggestions);
    pixabayForm.addEventListener('submit',function(e){e.preventDefault();searchPixabay(1);});
    document.getElementById('pixabayPrev').onclick=function(){searchPixabay(pixabayState.page-1,true);};
    document.getElementById('pixabayNext').onclick=function(){searchPixabay(pixabayState.page+1,true);};
    document.getElementById('pixabayImportBtn').onclick=async function(){
      if(pixabayState.busy||!pixabayState.selected.size)return;
      var i=pixabayState.idea,ids=Array.from(pixabayState.selected),count=0,errors=[];
      var closeAfterImport=false;
      pixabayState.busy=true;syncPixabayButtons();
      try{
        for(var [index,id] of ids.entries()){
          pixabayStatus('Import du média '+(index+1)+' / '+ids.length+'…');
          try{
            var payload={idea_id:ideaAt(i).idea_id,media_type:pixabayState.mediaType};
            payload[pixabayState.mediaType==='video'?'video_id':'image_id']=id;
            var r=await fetch(WEBHOOK_BASE+'/media/pixabay/import',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
            var d=await r.json().catch(function(){return {};});if(!r.ok||d.success===false)throw new Error(d.message||'Import impossible.');
            count++;pixabayState.selected.delete(id);
          }catch(e){errors.push(e.message||'Import impossible.');}
        }
        if(count)await window.loadIdeaMedia(i,1,null);
        document.querySelectorAll('#pixabayResults input').forEach(function(input){input.checked=pixabayState.selected.has(Number(input.dataset.photoId));});
        pixabayStatus(count+' média(s) ajouté(s).'+(errors.length?' '+errors.join(' '):' Choisissez le média à publier dans la galerie.'),errors.length>0);
        closeAfterImport=pixabayState.mediaType==='image'&&count===ids.length;
      }finally{pixabayState.busy=false;syncPixabayButtons();}
      if(closeAfterImport)window.closePixabay();
    };
  }

  /* ---------- Publication — parité du modal n8n V90 ---------- */
  var publishAccountsCache={loaded:false,loading:null,items:[]};
  var publishTargetSelectionState=new Set();

  function toDatetimeLocalValue(date){
    var d=new Date(date);d.setSeconds(0,0);
    function pad(n){return String(n).padStart(2,'0');}
    return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate())+'T'+pad(d.getHours())+':'+pad(d.getMinutes());
  }
  function minScheduledDate(){
    var d=new Date(Date.now()+2*60*1000);d.setMinutes(Math.ceil(d.getMinutes()/5)*5,0,0);return d;
  }
  function updatePublishDateMin(){
    var dt=document.getElementById('publishDateTime');if(dt)dt.min=toDatetimeLocalValue(minScheduledDate());
  }
  function clearPublishFieldError(wrapId,errorId){
    var wrap=document.getElementById(wrapId);if(wrap)wrap.classList.remove('hasPublishError');
    var error=document.getElementById(errorId);if(error)error.style.display='';
  }
  function clearAllPublishFieldErrors(){
    clearPublishFieldError('publishAccountSelectorsWrap','publishAccountsError');
    clearPublishFieldError('publishContentTypeWrap','publishContentTypesError');
    clearPublishFieldError('publishModeWrap','publishModeError');
    clearPublishFieldError('publishDateWrap','publishDateError');
    clearPublishFieldError('publishMediaWrap','publishMediaError');
  }
  function markPublishFieldError(wrapId,errorId,message){
    var wrap=document.getElementById(wrapId);if(wrap)wrap.classList.add('hasPublishError');
    var error=document.getElementById(errorId);if(error){if(message)error.textContent=message;error.style.display='block';}
  }
  function focusFirstPublishError(){
    var first=document.querySelector('#publishModal .hasPublishError');if(!first)return;
    first.scrollIntoView({behavior:'smooth',block:'center'});
    var focusable=first.querySelector('input:not([type="hidden"]),select,button');if(focusable)setTimeout(function(){focusable.focus();},220);
  }
  function setPublishModalStatus(message,isError){
    var el=document.getElementById('publishModalStatus');if(!el)return;
    el.textContent=String(message||'');el.className='modalStatus '+(isError?'error':'show');
  }

  function selectedPublishMedia(idea){
    var id=String(idea&&idea.selected_media_id||'').trim();if(!id)return null;
    var list=readyMediaItems(idea&&idea.media||[]);
    return list.find(function(m){return String(m.id||m.media_id||'')===id;})||null;
  }
  function ideaHasImageMedia(idea){var m=selectedPublishMedia(idea);return !!m&&String(m.media_type||'').toLowerCase()==='image';}
  function ideaHasVideoMedia(idea){var m=selectedPublishMedia(idea);return !!m&&String(m.media_type||'').toLowerCase()==='video';}
  function mediaGallery(idea){return readyMediaItems(idea&&idea.media||[]);}
  function publishMediaPreviewHtml(idea,index){
    var media=selectedPublishMedia(idea),available=mediaGallery(idea).length;
    if(!media){
      return '<div class="mediaSection" style="margin:0"><div class="mediaPlaceholder"><div><b>'+
        (available?window.t('js.pub.none_selected'):window.t('js.pub.none_available'))+'</b><span>'+
        (available?window.t('js.pub.available_hint',{count:available}):window.t('js.pub.generate_hint'))+
        '</span></div></div></div>';
    }
    var url=String(media.url||media.public_url||media.external_url||'').trim();
    var type=String(media.media_type||'').toLowerCase();
    if(type==='video'){
      return '<div class="mediaSection" style="margin:0"><div class="mediaHeader"><span class="mediaLabel">'+window.t('js.pub.video_attached')+'</span></div><video src="'+esc(url)+'" controls playsinline preload="metadata" class="mediaImg"></video><div class="mediaMeta">'+window.t('js.pub.video_will_attach')+'</div></div>';
    }
    return '<div class="mediaSection" style="margin:0"><div class="mediaHeader"><span class="mediaLabel">'+window.t('js.pub.image_attached')+'</span></div><img src="'+esc(url)+'" alt="'+window.t('js.pub.image_alt',{n:(Number(index)+1)})+'" class="mediaImg" style="max-height:420px;object-fit:contain;object-position:center center"><div class="mediaMeta">'+window.t('js.pub.image_will_attach')+'</div></div>';
  }

  function publishPlatformLabel(platform){return {linkedin:'LinkedIn',facebook:'Facebook',instagram:'Instagram'}[platform]||platform;}
  function publishContentTypeLabel(type,platform){return platform==='youtube'?(type==='short'?'Short':window.t('yt.video')):(type==='reel'?'Reel':(type==='story'?'Story':'Post'));}
  function publishAccountService(account){return String(account&&account.service||'').trim().toLowerCase();}
  function publishAccountConnectionProvider(account){return String(account&&account.connection_provider||'').trim().toLowerCase();}
  function publishAccountTitle(account){return String(account&&account.display_name||account&&account.platform_account_name||account&&account.external_username||account&&account.external_account_id||account&&account.label||window.t('js.pub.unnamed_account'));}
  function publishAccountRouteLabel(account){
    var provider=String(account&&account.provider||'').toLowerCase(),connection=publishAccountConnectionProvider(account),service=publishAccountService(account);
    if(provider==='buffer'||connection==='buffer')return 'Buffer API'+(service?' · '+service:'');
    if(connection==='meta_direct')return 'Meta · Instagram Login';
    if(connection==='meta_facebook'&&provider==='facebook')return 'Meta · Page Facebook';
    if(provider==='youtube')return 'YouTube · Google';
    return provider==='instagram'?'Instagram Login':(provider==='facebook'?'Meta · Facebook':window.t('js.pub.provider'));
  }
  function publishAccountDetail(account,platform){
    return [publishAccountRouteLabel(account),account&&account.external_username?'@'+String(account.external_username).replace(/^@+/, ''):'',account&&account.external_account_id||''].filter(Boolean).join(' · ');
  }
  function accountLooksLinkedinBuffer(account){return publishAccountService(account).includes('linkedin')||String(account&&account.platform||'').toLowerCase()==='linkedin';}
  function accountLooksInstagramBuffer(account){return publishAccountService(account).includes('instagram')||String(account&&account.platform||'').toLowerCase()==='instagram';}
  function activePublishAccounts(platform){
    return publishAccountsCache.items.filter(function(account){
      if(!account||account.is_active===false)return false;
      var provider=String(account.provider||'').toLowerCase(),connection=publishAccountConnectionProvider(account),service=publishAccountService(account),declared=String(account.platform||'').toLowerCase();
      if(platform==='linkedin')return provider==='buffer'&&(accountLooksLinkedinBuffer(account)||declared==='linkedin');
      if(platform==='instagram')return (provider==='buffer'&&(accountLooksInstagramBuffer(account)||declared==='instagram'))||(provider==='instagram'&&(connection==='meta_direct'||!connection));
      if(platform==='facebook')return (provider==='buffer'&&(service.includes('facebook')||declared==='facebook'))||(provider==='facebook'&&(connection==='meta_facebook'||!connection));
      if(platform==='youtube')return provider==='youtube';
      return false;
    });
  }
  function inferPublishContentTypeFromAccount(platform,account){
    var label=[account&&account.label,account&&account.display_name,account&&account.platform_account_name,account&&account.service].join(' ').toLowerCase();
    if(platform==='instagram'){
      if(/story|stories/.test(label))return 'story';if(/reel|réel/.test(label))return 'reel';
    }
    if(platform==='facebook'&&/reel|réel/.test(label))return 'reel';
    return 'standard';
  }
  function publishTargetsForAccount(platform,account){
    var hasImage=ideaHasImageMedia(ideaAt(currentPublishIndex)),hasVideo=ideaHasVideoMedia(ideaAt(currentPublishIndex));
    var provider=String(account&&account.provider||'').toLowerCase(),connection=publishAccountConnectionProvider(account),isBuffer=provider==='buffer'||connection==='buffer';
    var directInstagram=platform==='instagram'&&provider==='instagram'&&(connection==='meta_direct'||!connection),targets=[];
    function add(type){targets.push({platform:platform,account:account,contentType:type,disabled:false,disabledReason:''});}
    function missingMedia(){targets.push({platform:platform,account:account,contentType:'standard',disabled:true,disabledReason:window.t('js.pub.media_none_selected')});}
    if(platform==='youtube'){
      if(hasVideo){add('standard');add('short');}else missingMedia();
      return targets;
    }
    if(platform==='linkedin'){
      if(isBuffer)add('standard');
      return targets;
    }
    if(platform==='instagram'){
      // Les types proposés dépendent du média réellement sélectionné.
      // Meta direct : image = Post/Story ; vidéo = Reel/Story.
      if(directInstagram){
        if(hasImage){add('standard');add('story');}
        else if(hasVideo){add('reel');add('story');}
        else missingMedia();
        return targets;
      }
      // Buffer : image = Post/Story ; vidéo = Post/Reel/Story.
      if(isBuffer){
        if(hasImage){add('standard');add('story');}
        else if(hasVideo){
          var base=inferPublishContentTypeFromAccount(platform,account);
          var order=base==='reel'?['reel','standard','story']:(base==='story'?['story','standard','reel']:['standard','reel','story']);
          order.forEach(add);
        }else missingMedia();
        return targets;
      }
      return targets;
    }
    if(platform==='facebook'){
      add('standard');
      if(hasVideo)add('reel');
      return targets;
    }
    return targets;
  }
  function publishTargetKey(platform,type,id){return [platform,type,id].map(function(v){return String(v||'').trim();}).join('|');}
  function parsePublishTargetKey(key){var parts=String(key||'').split('|');return {platform:parts[0]||'',contentType:parts[1]||'standard',socialAccountId:parts[2]||''};}
  function publishAccountById(platform,id){return activePublishAccounts(platform).find(function(a){return String(a.id||'')===String(id||'');})||null;}
  function getSelectedPublishTargets(){
    return Array.from(publishTargetSelectionState).map(parsePublishTargetKey).map(function(target){
      var account=publishAccountById(target.platform,target.socialAccountId);if(!account)return null;
      return {platform:target.platform,contentType:target.contentType||'standard',socialAccountId:target.socialAccountId,accountName:publishAccountTitle(account),account:account};
    }).filter(Boolean);
  }
  function getSelectedPublishPlatforms(){return Array.from(new Set(getSelectedPublishTargets().map(function(t){return t.platform;}))).filter(Boolean);}
  function getSelectedPublishContentTypes(){return Array.from(new Set(getSelectedPublishTargets().map(function(t){return t.contentType||'standard';}))).filter(Boolean);}
  function prunePublishSelections(){
    Array.from(publishTargetSelectionState).forEach(function(key){
      var target=parsePublishTargetKey(key),account=publishAccountById(target.platform,target.socialAccountId);
      if(!account||!publishTargetsForAccount(target.platform,account).some(function(item){return item.contentType===target.contentType&&!item.disabled;}))publishTargetSelectionState.delete(key);
    });
  }
  async function ensurePublishAccountsLoaded(force){
    if(publishAccountsCache.loaded&&!force){renderPublishAccountSelectors();return publishAccountsCache.items;}
    if(publishAccountsCache.loading)return publishAccountsCache.loading;
    var box=document.getElementById('publishAccountSelectors');if(box)box.innerHTML='<div class="publishAccountEmpty">'+window.t('js.pub.loading_accounts')+'</div>';
    publishAccountsCache.loading=(async function(){
      var r=await fetch(WEBHOOK_BASE+'/networks/publishable',{cache:'no-store'}),d=await r.json().catch(function(){return {};});
      if(!r.ok||d.success===false)throw new Error(d.message||('HTTP '+r.status));
      publishAccountsCache.items=(d.data&&Array.isArray(d.data.accounts))?d.data.accounts:(Array.isArray(d.accounts)?d.accounts:[]);
      publishAccountsCache.loaded=true;renderPublishAccountSelectors();updatePublishTypeVisibility();return publishAccountsCache.items;
    })().catch(function(error){if(box)box.innerHTML='<div class="publishAccountError">'+window.t('js.pub.accounts_unavailable')+' '+esc(error.message)+'<br><a href="'+WEBHOOK_BASE+'/networks" target="_blank" rel="noopener">'+window.t('js.pub.manage_networks')+'</a></div>';throw error;}).finally(function(){publishAccountsCache.loading=null;});
    return publishAccountsCache.loading;
  }
  function renderPublishAccountSelectors(){
    var mount=document.getElementById('publishAccountSelectors');if(!mount)return;
    var modal=document.getElementById('publishModal');
    if(modal)modal.onpointerdown=function(event){
      var dropdown=modal.querySelector('.publishAccountDropdown.isOpen');
      var selector=dropdown&&dropdown.closest('.publishAccountMultiSelect');
      if(selector&&!selector.contains(event.target))dropdown.classList.remove('isOpen');
    };
    prunePublishSelections();
    var platforms=['linkedin','facebook','instagram','youtube'];
    var availablePlatforms=platforms.filter(function(p){return activePublishAccounts(p).length>0;});
    var allTargets=[];availablePlatforms.forEach(function(p){activePublishAccounts(p).forEach(function(a){publishTargetsForAccount(p,a).forEach(function(t){allTargets.push(t);});});});
    if(!allTargets.length){var selected=selectedPublishMedia(ideaAt(currentPublishIndex));var msg=selected?window.t('js.pub.no_match_media'):window.t('js.pub.no_match_instagram');mount.innerHTML='<div class="publishAccountError">'+esc(msg)+' <a href="'+WEBHOOK_BASE+'/networks" target="_blank" rel="noopener">'+window.t('js.pub.manage_networks')+'</a></div>';updatePublishTypeVisibility();return;}
    mount.innerHTML='<div class="publishAccountMultiBox"><div class="publishAccountTags"></div><input class="publishAccountSearch" type="text" autocomplete="off" placeholder="'+window.t('js.pub.search_placeholder')+'"></div><div class="publishAccountDropdown"></div><div class="publishAccountHidden"></div><div class="publishAccountSummary"></div>';
    var box=mount.querySelector('.publishAccountMultiBox'),tags=mount.querySelector('.publishAccountTags'),search=mount.querySelector('.publishAccountSearch'),dropdown=mount.querySelector('.publishAccountDropdown'),hidden=mount.querySelector('.publishAccountHidden'),summary=mount.querySelector('.publishAccountSummary');
    function selectedTargets(){return getSelectedPublishTargets();}
    function selectionChanged(){draw();if(getSelectedPublishPlatforms().length)clearPublishFieldError('publishAccountSelectorsWrap','publishAccountsError');updatePublishTypeVisibility();window.updatePublishMediaRequirement();search.focus();}
    function toggle(platform,type,id){var key=publishTargetKey(platform,type,id);if(publishTargetSelectionState.has(key))publishTargetSelectionState.delete(key);else{if(platform==='youtube')Array.from(publishTargetSelectionState).forEach(function(k){var target=parsePublishTargetKey(k);if(target.platform===platform&&target.socialAccountId===id)publishTargetSelectionState.delete(k);});publishTargetSelectionState.add(key);}selectionChanged();}
    function draw(){
      tags.innerHTML='';hidden.innerHTML='';var targets=selectedTargets();
      targets.forEach(function(target){
        var tag=document.createElement('span');tag.className='publishAccountTag';var text=document.createElement('span');text.textContent=publishPlatformLabel(target.platform)+' '+publishContentTypeLabel(target.contentType,target.platform)+' · '+publishAccountRouteLabel(target.account)+' · '+target.accountName;
        var remove=document.createElement('button');remove.type='button';remove.setAttribute('aria-label',window.t('js.remove')+' '+target.accountName);remove.textContent='×';remove.addEventListener('click',function(e){e.stopPropagation();publishTargetSelectionState.delete(publishTargetKey(target.platform,target.contentType,target.socialAccountId));selectionChanged();});tag.appendChild(text);tag.appendChild(remove);tags.appendChild(tag);
        var input=document.createElement('input');input.type='checkbox';input.hidden=true;input.checked=true;input.name='publishTarget';input.value=JSON.stringify({platform:target.platform,contentType:target.contentType,socialAccountId:target.socialAccountId});hidden.appendChild(input);
      });
      summary.textContent=targets.length?window.t('js.pub.n_selected',{count:targets.length})+' · '+targets.map(function(t){return publishPlatformLabel(t.platform)+' '+publishContentTypeLabel(t.contentType,t.platform);}).join(', '):window.t(allTargets.every(function(target){return target.disabled;})?'js.pub.media_none_selected':'js.pub.none_selected_summary');
      drawOptions();
    }
    function drawOptions(){
      var q=String(search.value||'').trim().toLowerCase();dropdown.innerHTML='';var count=0;
      availablePlatforms.forEach(function(platform){
        var list=[];activePublishAccounts(platform).forEach(function(account){publishTargetsForAccount(platform,account).forEach(function(item){var hay=[publishPlatformLabel(item.platform),publishContentTypeLabel(item.contentType,item.platform),publishAccountTitle(item.account),publishAccountDetail(item.account,item.platform),item.disabledReason].join(' ').toLowerCase();if(!q||hay.includes(q))list.push(item);});});
        if(!list.length)return;var group=document.createElement('div');group.className='publishAccountGroupTitle';group.textContent=publishPlatformLabel(platform);dropdown.appendChild(group);
        list.forEach(function(item){
          var id=String(item.account.id||'').trim();if(!id)return;count++;var key=publishTargetKey(item.platform,item.contentType,id),selected=publishTargetSelectionState.has(key);
          var button=document.createElement('button');button.type='button';button.className='publishAccountOption'+(selected?' selected':'')+(item.disabled?' disabled':'');button.disabled=!!item.disabled;
          var tx=document.createElement('span');tx.className='publishAccountOptionText';var title=document.createElement('b');title.textContent=publishPlatformLabel(item.platform)+' '+publishContentTypeLabel(item.contentType,item.platform)+' · '+publishAccountRouteLabel(item.account)+' · '+publishAccountTitle(item.account);var detail=document.createElement('small');detail.textContent=(publishAccountDetail(item.account,item.platform)||publishPlatformLabel(item.platform))+(item.disabledReason?' · '+item.disabledReason:'');var mark=document.createElement('span');mark.className='publishAccountOptionMark';mark.textContent=item.disabled?'':'✓';tx.appendChild(title);tx.appendChild(detail);button.appendChild(tx);button.appendChild(mark);
          if(!item.disabled)button.addEventListener('click',function(){toggle(item.platform,item.contentType,id);});dropdown.appendChild(button);
        });
      });
      if(!count){var empty=document.createElement('div');empty.className='publishAccountEmpty';empty.textContent=q?window.t('js.pub.no_search_match'):window.t('js.pub.no_match_media');dropdown.appendChild(empty);}
    }
    box.addEventListener('click',function(){search.focus();});search.addEventListener('focus',function(){drawOptions();dropdown.classList.add('isOpen');});search.addEventListener('input',function(){drawOptions();dropdown.classList.add('isOpen');});search.addEventListener('keydown',function(e){if(e.key==='Escape'){dropdown.classList.remove('isOpen');search.blur();}});draw();
  }
  function updatePublishTypeVisibility(){
    var youtubeFields=document.getElementById('youtubeFields');if(youtubeFields)youtubeFields.hidden=!getSelectedPublishPlatforms().includes('youtube');
    var wrap=document.getElementById('publishContentTypeWrap'),hint=document.getElementById('publishContentTypeHint'),box=document.getElementById('publishContentTypes'),targets=getSelectedPublishTargets();
    if(wrap)wrap.style.display='none';if(box)box.innerHTML='';if(hint)hint.textContent=targets.length?window.t('js.pub.type_determined')+' '+targets.map(function(t){return publishPlatformLabel(t.platform)+' '+publishContentTypeLabel(t.contentType,t.platform);}).join(', ')+'.':window.t('js.pub.pick_account_type');
    clearPublishFieldError('publishContentTypeWrap','publishContentTypesError');window.updatePublishMediaRequirement();
  }
  function publishWithoutMediaConfirmed(){var cb=document.getElementById('publishWithoutMedia');return !!(cb&&cb.checked);}
  function canExplicitlyPublishWithoutMedia(platforms,types){return platforms.length>0&&types.length>0&&platforms.every(function(p){return p==='linkedin'||p==='facebook';})&&types.every(function(t){return t==='standard';});}
  function updatePublishMediaRequirementCore(){
    if(currentPublishIndex===null)return {requiresMedia:false,selectedMediaId:'',omitMedia:false,effectiveMediaId:null};
    var idea=ideaAt(currentPublishIndex),selected=selectedPublishMedia(idea),platforms=getSelectedPublishPlatforms(),types=getSelectedPublishContentTypes(),hasTarget=platforms.length>0&&types.length>0,canText=canExplicitlyPublishWithoutMedia(platforms,types),without=publishWithoutMediaConfirmed();
    var requirement=document.getElementById('publishMediaRequirement'),choose=document.getElementById('publishChooseMediaBtn'),withoutWrap=document.getElementById('publishWithoutMediaWrap'),mark=document.getElementById('publishMediaRequiredMark'),available=mediaGallery(idea).length;
    var selectedMediaId=selected?String(selected.id||selected.media_id||'').trim():'';
    var requiresMedia=Boolean(hasTarget&&!canText);
    if(mark)mark.style.display=requiresMedia?'inline':'none';
    if(selected){
      if(requirement){requirement.style.background='var(--success-tint)';requirement.style.border='1px solid transparent';requirement.style.color='var(--success-ink)';requirement.textContent=window.t('js.pub.media_ok');}
      if(choose)choose.style.display='none';if(withoutWrap)withoutWrap.style.display='none';var cb=document.getElementById('publishWithoutMedia');if(cb)cb.checked=false;clearPublishFieldError('publishMediaWrap','publishMediaError');
      return {requiresMedia:requiresMedia,selectedMediaId:selectedMediaId,omitMedia:false,effectiveMediaId:selectedMediaId||null};
    }
    if(requirement){requirement.style.background='var(--danger-tint)';requirement.style.border='1px solid transparent';requirement.style.color='var(--danger-ink)';requirement.textContent=available?window.t('js.pub.media_exists_unselected'):window.t('js.pub.media_none_selected');}
    if(choose)choose.style.display='inline-flex';if(withoutWrap)withoutWrap.style.display=canText?'inline-flex':'none';if(!canText){var cb2=document.getElementById('publishWithoutMedia');if(cb2)cb2.checked=false;}if(canText&&without)clearPublishFieldError('publishMediaWrap','publishMediaError');
    var omitMedia=Boolean(canText&&without);
    return {requiresMedia:requiresMedia,selectedMediaId:'',omitMedia:omitMedia,effectiveMediaId:omitMedia?null:(selectedMediaId||null)};
  }
  window.updatePublishMediaRequirement=function(){return updatePublishMediaRequirementCore();};
  window.focusMediaSelectionFromPublish=function(){
    var index=currentPublishIndex;if(index===null)return false;window.closePublishModal();var slot=document.getElementById('media-slot-'+index);if(slot)slot.scrollIntoView({behavior:'smooth',block:'center'});showToast(window.t('js.pub.pick_media_explicit'),'error');return false;
  };
  function updatePublishScheduleVisibility(){
    var mode=(document.getElementById('publishMode')||{}).value||'',wrap=document.getElementById('publishDateWrap'),dt=document.getElementById('publishDateTime'),confirm=document.getElementById('publishModalConfirm');
    if(wrap)wrap.style.display=mode==='scheduled'?'block':'none';if(dt)dt.required=mode==='scheduled';if(mode)clearPublishFieldError('publishModeWrap','publishModeError');if(mode!=='scheduled')clearPublishFieldError('publishDateWrap','publishDateError');updatePublishTypeVisibility();if(confirm){confirm.disabled=false;confirm.textContent=mode==='scheduled'?window.t('pm.pub.when.schedule'):window.t('pv.act.publish');}
  }
  window.openPublishModal=async function(i){
    if(VIEW.readOnly)return;
    currentPublishIndex=i;var idea=ideaAt(i),modal=document.getElementById('publishModal');
    var ytTitle=document.getElementById('youtubeTitle');if(ytTitle){ytTitle.value=String(idea.title||idea.ready_post&&idea.ready_post.title||'').slice(0,100);document.getElementById('youtubeDescription').value=(postBox(i)||{}).value||'';document.getElementById('youtubeTags').value='';document.getElementById('youtubePrivacy').value='private';document.getElementById('youtubeKids').value='';}
    document.getElementById('publishModalIdea').innerHTML='<b>#'+(Number(i)+1)+' · '+esc(idea.ready_post&&idea.ready_post.title||idea.title||window.t('js.post'))+'</b><br><span>'+esc(idea.recommended_format||window.t('js.pub.format_undefined'))+'</span>';
    document.getElementById('publishPostPreview').value=(postBox(i)||{}).value||'';var preview=document.getElementById('publishMediaPreview');if(preview)preview.innerHTML=publishMediaPreviewHtml(idea,i);
    var noMedia=document.getElementById('publishWithoutMedia');if(noMedia)noMedia.checked=false;var status=document.getElementById('publishModalStatus');if(status){status.textContent='';status.className='modalStatus';}
    clearAllPublishFieldErrors();var mode=document.getElementById('publishMode');if(mode)mode.value='';var dt=document.getElementById('publishDateTime');if(dt)dt.value='';updatePublishDateMin();updatePublishScheduleVisibility();renderPublishAccountSelectors();modal.classList.add('isVisible');
    try{await ensurePublishAccountsLoaded(false);}catch(_e){}return false;
  };
  window.closePublishModal=function(){var modal=document.getElementById('publishModal');if(modal)modal.classList.remove('isVisible');currentPublishIndex=null;return false;};
  document.addEventListener('change',function(e){
    if(e.target&&e.target.id==='publishMode')updatePublishScheduleVisibility();
    else if(e.target&&e.target.id==='publishWithoutMedia'){clearPublishFieldError('publishMediaWrap','publishMediaError');window.updatePublishMediaRequirement();}
    else if(e.target&&e.target.id==='publishDateTime'&&e.target.value)clearPublishFieldError('publishDateWrap','publishDateError');
  });
  window.confirmPublishModal=async function(){
    var index=currentPublishIndex;if(index===null)return false;var idea=ideaAt(index),platforms=getSelectedPublishPlatforms(),types=getSelectedPublishContentTypes(),mode=(document.getElementById('publishMode')||{}).value||'',scheduledLocal=(document.getElementById('publishDateTime')||{}).value||'';
    clearAllPublishFieldErrors();var missing=false;if(!platforms.length){markPublishFieldError('publishAccountSelectorsWrap','publishAccountsError',window.t('pm.pub.accounts.err'));missing=true;}if(!mode){markPublishFieldError('publishModeWrap','publishModeError',window.t('pm.pub.when.err'));missing=true;}if(mode==='scheduled'&&!scheduledLocal){markPublishFieldError('publishDateWrap','publishDateError',window.t('js.pub.pick_datetime'));missing=true;}if(missing){setPublishModalStatus(window.t('js.pub.fill_required'),true);focusFirstPublishError();return false;}
    var selected=selectedPublishMedia(idea);if(!selected){var candidates=mediaGallery(idea);if(candidates.length===1){setPublishModalStatus(window.t('js.pub.preparing_media'));await window.selectMedia(String(candidates[0].id||candidates[0].media_id||''),index,null);selected=selectedPublishMedia(idea);}}
    var canText=canExplicitlyPublishWithoutMedia(platforms,types),without=publishWithoutMediaConfirmed();var mediaState=window.updatePublishMediaRequirement();if(mediaState&&mediaState.requiresMedia&&!mediaState.selectedMediaId){markPublishFieldError('publishMediaWrap','publishMediaError',window.t('pm.pub.media.err'));setPublishModalStatus(window.t('pm.pub.media.err'),true);focusFirstPublishError();return false;}if(!selected&&!(canText&&without)){markPublishFieldError('publishMediaWrap','publishMediaError',window.t('js.pub.pick_media_or_confirm'));setPublishModalStatus(window.t('js.pub.pick_media_or_check'),true);window.updatePublishMediaRequirement();focusFirstPublishError();return false;}
    if(platforms.includes('instagram')&&!selected){markPublishFieldError('publishMediaWrap','publishMediaError',window.t('js.pub.instagram_needs_media'));setPublishModalStatus(window.t('js.pub.instagram_needs_media_short'),true);focusFirstPublishError();return false;}
    if(types.includes('reel')&&!ideaHasVideoMedia(idea)){markPublishFieldError('publishMediaWrap','publishMediaError',window.t('js.pub.reel_needs_video'));setPublishModalStatus(window.t('js.pub.reel_needs_video_short'),true);focusFirstPublishError();return false;}
    if(types.includes('story')&&!selected){markPublishFieldError('publishMediaWrap','publishMediaError',window.t('js.pub.story_needs_media'));setPublishModalStatus(window.t('js.pub.story_needs_media_short'),true);focusFirstPublishError();return false;}
    if(mode==='scheduled'){updatePublishDateMin();var ts=new Date(scheduledLocal).getTime();if(!Number.isFinite(ts)||ts<minScheduledDate().getTime()-1000){markPublishFieldError('publishDateWrap','publishDateError',window.t('js.strat.future_datetime'));setPublishModalStatus(window.t('js.strat.future_datetime'),true);focusFirstPublishError();return false;}}
    var ytOptions=null;
    if(platforms.includes('youtube')){
      var title=document.getElementById('youtubeTitle'),kids=document.getElementById('youtubeKids');
      if(!title.value.trim()||!kids.value||!selected||selected.media_type!=='video'){setPublishModalStatus(window.t('yt.required'),true);return false;}
      ytOptions={title:title.value.trim(),description:document.getElementById('youtubeDescription').value,tags:document.getElementById('youtubeTags').value.split(/[,;\n]+/).map(function(t){return t.trim();}).filter(Boolean),privacy:document.getElementById('youtubePrivacy').value,made_for_kids:kids.value==='yes'};
    }
    var btn=document.getElementById('publishModalConfirm');if(btn)btn.disabled=true;setPublishModalStatus(window.t('js.pub.saving_text'));
    try{
      if(saveTimers[index]){clearTimeout(saveTimers[index]);saveTimers[index]=null;}var saved=await window.savePostEdit(currentPublishIndex);if(saved===false)throw new Error(window.t('js.pub.save_failed'));
      setPublishModalStatus(mode==='scheduled'?window.t('js.pub.scheduling'):window.t('js.pub.publishing'));var scheduledAt=mode==='scheduled'?new Date(scheduledLocal).toISOString():null;
      var targets=getSelectedPublishTargets().map(function(t){return {provider:String(t.account.provider||'').toLowerCase(),platform:t.platform,account_id:t.socialAccountId,publish_content_type:t.contentType||'standard',publish_mode:mode==='scheduled'?'scheduled':'immediate',scheduled_at:scheduledAt,youtube:t.platform==='youtube'?ytOptions:undefined};});
      var r=await fetch(WEBHOOK_BASE+'/post-ideas-publish',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({idea_id:idea.idea_id,version_id:idea.version_id,media_id:(mediaState&&mediaState.effectiveMediaId)||null,timezone:(window.pgUserTimezone?window.pgUserTimezone():window.__PG_TIMEZONE||'UTC'),targets:targets})});var d=await r.json().catch(function(){return {};});if(!r.ok||d.success===false)throw new Error(d.message||('HTTP '+r.status));
      var publicationResults=(d.data||{}).results||[];
      var allScheduled=publicationResults.length>0&&publicationResults.every(function(result){return result.status==='scheduled';});
      var uploading=publicationResults.filter(function(r){return r.platform==='youtube'&&r.status==='processing';});if(uploading.length){window.closePublishModal();uploading.forEach(function(r){watchYoutubePublication(r.publication_id,index);});}else{showToast(allScheduled?window.t('pv.act.scheduled'):(d.message||window.t('js.pub.processed')),'success');window.closePublishModal();setTimeout(function(){location.reload();},800);}
    }catch(e){setPublishModalStatus(e.message||window.t('js.pub.failed'),true);if(btn)btn.disabled=false;}return false;
  };
  window.publishSelectedPost=window.confirmPublishModal;

  function watchYoutubePublication(id,index){
    var container=document.querySelector('[data-youtube-progress="'+index+'"]');if(!container)return;
    var host=document.createElement('div');host.dataset.youtubeJob=id;container.appendChild(host);
    var publishButton=document.getElementById('publish-btn-'+index);if(publishButton)publishButton.disabled=true;
    async function tick(){
      try{
        var response=await fetch(WEBHOOK_BASE+'/posts/publication-progress/'+encodeURIComponent(id),{cache:'no-store'}),body=await response.json();
        if(!response.ok||!body.success){host.textContent=window.t('yt.progress_unavailable');return;}
        var job=body.data||{};host.replaceChildren();
        var text=document.createElement('p');host.appendChild(text);
        if(job.status==='failed'){text.textContent=job.error_message||window.t('js.pub.failed');if(publishButton)publishButton.disabled=false;return;}
        if(job.status==='published'){
          ideaAt(index).is_published=true;if(publishButton)publishButton.disabled=false;
          text.textContent=window.t('yt.confirmed');
          if(['public','private','unlisted'].includes(job.video_privacy))text.textContent+=' '+window.t('yt.privacy')+' : '+window.t('yt.'+job.video_privacy);
          if(job.video_url&&/^https:\/\/www\.youtube\.com\/watch\?v=[A-Za-z0-9_-]+$/.test(job.video_url)){var link=document.createElement('a');link.href=job.video_url;link.target='_blank';link.rel='noopener noreferrer';link.textContent=window.t('yt.open');host.appendChild(link);}return;
        }
        var total=Number(job.upload_total_bytes||0),done=Number(job.upload_bytes||0);
        text.textContent=window.t('yt.uploading')+(total?' '+Math.floor(done*100/total)+'% ('+done+' / '+total+' '+window.t('yt.bytes')+')':'');
        var bar=document.createElement('progress');bar.max=total||1;if(total)bar.value=done;bar.setAttribute('aria-label',window.t('yt.uploading'));host.appendChild(bar);
        if(job.error_message){var retry=document.createElement('p');retry.textContent=job.error_message;host.appendChild(retry);}
        setTimeout(tick,2000);
      }catch(_e){host.textContent=window.t('yt.progress_unavailable');setTimeout(tick,5000);}
    }
    tick();
  }
  (VIEW.publicationJobs||[]).forEach(function(job){var index=(VIEW.ideas||[]).findIndex(function(idea){return idea.idea_id===job.idea_id;});if(index>=0)watchYoutubePublication(job.publication_id,index);});


  function ideaIndexById(ideaId){var id=String(ideaId||'').trim();return (VIEW.ideas||[]).findIndex(function(idea){return String(idea.idea_id||'')===id;});}
  function startRestoredAiMediaJobs(){
    (Array.isArray(VIEW.backgroundJobs)?VIEW.backgroundJobs:[]).forEach(function(job){
      if(String(job.type||'').toLowerCase()!=='video'||!job.media_id)return;
      var i=ideaIndexById(job.idea_id);if(i<0)return;
      pollVideoMediaUntilFinished(i,String(job.media_id),String(job.id||('media-'+job.media_id)));
    });
  }
  setTimeout(startRestoredAiMediaJobs,700);

  /* ---------- Génération d'idées en arrière-plan — parité V90 ---------- */
  var generationPollTimer=null;
  function setGenerateMoreLaunchBusy(busy){
    var launchButton=document.querySelector('.moreIdeasFooter .moreIdeasBtn');
    if(!launchButton)return;
    launchButton.disabled=Boolean(busy);
    launchButton.textContent=busy?window.t('pv.more.running'):window.t('pv.more');
    launchButton.title=busy?window.t('pv.more.busy'):'';
  }
  async function fetchGenerationStatus(){
    if(!VIEW.requestId)return null;
    var r=await fetch(WEBHOOK_BASE+'/posts/generation-status?request_id='+encodeURIComponent(VIEW.requestId),{credentials:'same-origin',cache:'no-store',headers:{'Accept':'application/json'}});
    var d=await r.json().catch(function(){return {};});
    if(!r.ok||d.success===false)throw new Error(d.message||('HTTP '+r.status));
    return d.data||d;
  }
  function stopGenerationPoll(){if(generationPollTimer){clearTimeout(generationPollTimer);generationPollTimer=null;}}
  function scheduleGenerationPoll(statusEl){
    stopGenerationPoll();
    async function tick(){
      try{
        var d=await fetchGenerationStatus();
        if(!d)return;
        var js=String(d.job_status||'').toLowerCase();
        var rs=String(d.status||'').toLowerCase();
        var active=['queued','running','retry'].indexOf(js)>=0||['generating','generating_more'].indexOf(rs)>=0;
        if(active){
          updateAiJob('ideas-'+VIEW.requestId,{type:'ideas',label:window.t('js.ideas.gen_label'),status:'processing',message:window.t('js.ideas.available_bg',{count:(d.ideas_count||0)})});
        }
        if(statusEl&&active){
          statusEl.textContent=window.t('js.ideas.available_bg',{count:(d.ideas_count||0)});
          statusEl.className='generateMoreStatus show loading';
        }
        if(active){generationPollTimer=setTimeout(tick,2500);return;}
        if(js==='failed'||rs==='failed'){
          var err=d.job_error||d.last_error||window.t('js.strat.gen_failed');
          failAiJob('ideas-'+VIEW.requestId,err);
          if(statusEl){statusEl.textContent=err;statusEl.className='generateMoreStatus error';}
          setGenerateMoreLaunchBusy(false);
          if(typeof showToast==='function')showToast(err,'error');
          return;
        }
        completeAiJob('ideas-'+VIEW.requestId,window.t('js.ideas.gen_done'));
        window.location.reload();
      }catch(error){
        if(statusEl){statusEl.textContent=window.t('js.ideas.check_failed')+' '+error.message;statusEl.className='generateMoreStatus error';}
        generationPollTimer=setTimeout(tick,5000);
      }
    }
    generationPollTimer=setTimeout(tick,1200);
  }
  window.submitGenerateMoreIdeas=async function(event,form){
    if(event&&event.preventDefault)event.preventDefault();
    var status=document.getElementById('generateMoreStatus');
    var submit=form&&form.querySelector('button[type="submit"]');
    var count=Math.max(1,Math.min(8,Math.round(Number(form&&form.post_count&&form.post_count.value||3))));
    if(!Number.isFinite(count)){if(status){status.textContent=window.t('js.ideas.range_error');status.className='generateMoreStatus error';}return false;}
    if(status){status.textContent=window.t('js.ideas.launching');status.className='generateMoreStatus show loading';}
    if(submit){submit.disabled=true;submit.classList.add('loading');}
    try{
      var r=await fetch(WEBHOOK_BASE+'/posts/generate-more',{
        method:'POST',headers:{'Content-Type':'application/json','Accept':'application/json','X-PG-Api-Context':'generate_more'},
        credentials:'same-origin',
        body:JSON.stringify({request_id:VIEW.requestId,post_count:count,additional_count:count,api_response_format:'json',api_context:'generate_more'})});
      var raw=await r.text();var d={};try{d=raw?JSON.parse(raw):{};}catch(_e){}
      if(!r.ok||d.success===false)throw new Error(d.message||d.error||raw||('HTTP '+r.status));
      if(d.async===true||['queued','pending','processing','generating','accepted'].indexOf(String(d.status||'queued').toLowerCase())>=0){
        var backgroundMessage=d.message||window.t('js.ideas.launched_bg');
        updateAiJob('ideas-'+VIEW.requestId,{type:'ideas',label:window.t('js.ideas.gen_label'),status:'processing',message:backgroundMessage});
        if(status){status.textContent=backgroundMessage;status.className='generateMoreStatus show loading';}
        var modal=document.getElementById('generateMoreModal');
        if(modal)modal.classList.remove('isVisible');
        setGenerateMoreLaunchBusy(true);
        if(typeof showToast==='function')showToast(window.t('js.ideas.launched_bg'),'success');
        scheduleGenerationPoll(null);
        return false;
      }
      window.location.reload();
    }catch(e){
      if(status){status.textContent=e.message||window.t('js.gen_failed');status.className='generateMoreStatus error';}
      if(typeof showToast==='function')showToast(window.t('js.ideas.gen_more_failed'),'error');
      if(submit){submit.disabled=false;submit.classList.remove('loading');}
    }
    return false;
  };
  if(VIEW.generationInProgress)scheduleGenerationPoll(null);
  function syncLivePostPreview(index){
    var input=document.getElementById('copy-'+index);
    if(!input)return;
    document.querySelectorAll('[data-live-post-text="'+index+'"]').forEach(function(node){node.textContent=input.value||'';});
  }
  function syncLivePostMedia(index){
    var host=document.querySelector('[data-live-post-media="'+index+'"]');
    if(!host)return;
    var idea=ideaAt(index);
    var media=selectedPublishMedia(idea);
    host.replaceChildren();
    host.classList.toggle('empty',!media);
    if(!media){var placeholder=document.createElement('span');placeholder.textContent=window.t('js.media.preview_empty');host.appendChild(placeholder);return;}
    var id=String(media.id||media.media_id||''),isVideo=String(media.media_type||'').toLowerCase()==='video';
    var element=document.createElement(isVideo?'video':'img');
    element.src=isVideo?WEBHOOK_BASE+'/posts/media-video.mp4?media_id='+encodeURIComponent(id):(media.url||media.public_url||media.external_url||WEBHOOK_BASE+'/posts/media-image.jpg?media_id='+encodeURIComponent(id));
    if(isVideo){element.muted=true;element.playsInline=true;element.preload='metadata';}else element.alt=window.t('js.media.post_alt');
    host.appendChild(element);
  }
  window.updatePostPhonePreview=syncLivePostPreview;
  function applyPostDisplayMode(mode,index){
    mode=['editor','split','preview'].indexOf(mode)>=0?mode:'split';
    var card=index===undefined?null:document.getElementById('card-'+index);
    if(index!==undefined&&!card)return;
    var scope=card||document;
    scope.querySelectorAll('[data-post-workspace]').forEach(function(workspace){
      workspace.classList.remove('mode-editor','mode-split','mode-preview');
      workspace.classList.add('mode-'+mode);
    });
    scope.querySelectorAll('[data-post-view-mode]').forEach(function(button){
      var active=button.getAttribute('data-post-view-mode')===mode;
      button.classList.toggle('active',active);
      button.setAttribute('aria-pressed',active?'true':'false');
    });
    try{localStorage.setItem(card?'contentpilot-post-display:'+card.dataset.ideaId:'contentpilot-post-display',mode);}catch(_e){}
  }
  window.setPostDisplayMode=applyPostDisplayMode;
  var savedPostDisplay='split';
  try{savedPostDisplay=localStorage.getItem('contentpilot-post-display')||'split';}catch(_e){}
  applyPostDisplayMode(savedPostDisplay);
  document.querySelectorAll('[data-idea-id][data-idea-index]').forEach(function(card){
    try{var mode=localStorage.getItem('contentpilot-post-display:'+card.dataset.ideaId);if(mode)applyPostDisplayMode(mode,card.dataset.ideaIndex);}catch(ignore){}
  });
  document.querySelectorAll('textarea.copyBox[id^="copy-"]').forEach(function(input){
    var index=input.id.slice(5);
    input.addEventListener('input',function(){syncLivePostPreview(index);});
    syncLivePostPreview(index);
    syncLivePostMedia(index);
  });
})();
