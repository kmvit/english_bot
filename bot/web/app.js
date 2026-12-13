'use strict';
const $ = id => document.getElementById(id);
const tg = window.Telegram?.WebApp;
const icons = {
  heart:'M20 5a5 5 0 0 0-8 1 5 5 0 0 0-8 6l8 8 8-8a5 5 0 0 0 0-7Z',
  ...sceneIcons,
  ...passportIcons,
  star:'M12 2l3 6.5 7 1-5 5 1.2 7-6.2-3.4-6.2 3.4 1.2-7-5-5 7-1z',
  check:'M5 12l5 5 10-11',
  person:'M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21a8 7 0 0 1 16 0Z',
  wave:'M3 10v4m4.5-8v12M12 3v18m4.5-14v10m4.5-7v4',
  sliders:'M3 7h4m4 0h10M3 17h10m4 0h4M7 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0m6 10a2 2 0 1 0 4 0 2 2 0 1 0-4 0',
  play:'M7 4l13 8-13 8Z', pause:'M8 5v14m8-14v14',
  mic:'M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0ZM5 11v1a7 7 0 0 0 14 0v-1M12 19v3M9 22h6',
  volume:'M3 9h4l5-4v14l-5-4H3ZM16 9q3 3 0 6m3-9q6 6 0 12',
  book:'M12 6Q6 3 2 5v14q4-2 10 1 6-3 10-1V5q-5-2-10 1v14',
  left:'M15 6l-6 6 6 6',down:'M6 9l6 6 6-6',right:'M9 6l6 6-6 6',close:'M6 6l12 12M6 18 18 6',
  chart:'M4 20V10h3v10zM11 20V4h3v16zM18 20v-7h3v7z',
  home:'M3 10l9-8 9 8v11h-6v-7H9v7H3Z',talk:'M4 18a9 9 0 1 1 5 2l-6 2zM8 11h.1m4 0h.1m4 0h.1',
  send:'M3 4l18 8-18 8 3-8zM6 12h15'
};
function icon(el,key){
  el.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+icons[key]+'"/></svg>';
}
document.querySelectorAll('[data-icon]').forEach(el=>icon(el,el.dataset.icon));
const node=(tag,text,cls='')=>{const el=document.createElement(tag);el.textContent=text;el.className=cls;return el};
let state,tab='welcome',busy=false,lesson=false,rec,stream,timer,clip,discard=false;
const local=!!window.localInit;
const auth=tg?.initData || window.localInit || '';
const messages={409:'Миссия изменилась. Открой её заново на карте.',402:'Пробные ответы закончились. Для продолжения нужен Pro.',400:'Проверь длину сообщения или записи.',401:'Открой приложение заново из меню бота.',403:'Нет доступа к этому профилю.',413:'Запись слишком большая. Сократи её.',415:'Этот формат записи не поддерживается.',422:'Не удалось разобрать речь. Попробуй ещё раз.',429:'Предыдущий ответ ещё готовится.',503:'Преподаватель временно недоступен.'};
async function api(path,body){
  const headers={'X-Telegram-Init-Data':auth};
  if(missionId && path==='turn'){
    headers['X-Mission']=missionId;
    headers['X-Revision']=String(currentScene().revision)
  }else if(lesson && path==='turn')headers['X-Practice']=lesson;
  const res=await fetch('/api/'+path,{headers,method:body?'POST':'GET',body,cache:'no-store'});
  if(res.status===402&&path==='turn')await refresh();
  if(path==='shop'&&res.status===409)throw Error('Не хватает монет или покупка уже недоступна.');
  if(!res.ok)throw Error(messages[res.status]||'Не удалось загрузить ответ. Проверь соединение.');
  return res.json();
}
function notice(t=''){$('notice').hidden=!t;$('notice').textContent=t}
const player=new Audio(),translationAudio=new Audio(),audition=new Audio();
let library;
function stopAll(){
  for(const a of [sample,sampleRu,player,translationAudio,audition,...document.querySelectorAll('audio')])a.pause()
}
async function listen(a){
  if(!a.paused){a.pause();return}
  stopAll();try{await a.play()}catch{notice('Не удалось включить звук. Попробуй ещё раз.')}
}
const firstNotes=document.querySelector('#home details').innerHTML;
const practices=[
  {key:'trip',title:'Поездка в горы',
   text:document.querySelector('#home h2').textContent,translation:document.querySelector('#translation p').textContent,notes:firstNotes},
  {key:'peak',title:'На вершине',
   text:'You did it! How did you feel when you finally got there?',
   translation:'У тебя получилось! Что ты почувствовал, когда наконец добрался?',
   notes:firstNotes.split('</summary>')[0]+'</summary><p><b>You did it!</b> — так поздравляют, когда у человека получилось что-то непростое.</p><p><b>Got there</b> — «добрался туда». Перед <i>there</i> предлог <i>to</i> не нужен.</p>'}
];
let practice=practices[0];
function pick(n){
  stopAll();practice=practices[n];player.src=clipFor("en",practice.key).src;translationAudio.src=clipFor("ru",practice.key).src;setRate(player,state.speed);
  $('lessonIndex').textContent='Фраза '+(n+1)+' из 2';
  document.querySelector('figcaption').textContent=practice.title;
  document.querySelector('#home h2').textContent=practice.text;
  document.querySelector('#translation p').textContent=practice.translation;
  const d=document.querySelector('#home details');d.open=false;d.innerHTML=practice.notes;
  $('translation').hidden=true;$('toggleLabel').textContent='Показать перевод';draw()
}
$('next').onclick=$('previous').onclick=()=>pick(practice===practices[0]?1:0);
function draw(){
  if(!state)return;
  const {bars,seconds}=clipFor('en',practice.key);
  const c=$('wave').getContext('2d'),t=player.currentTime;
  c.clearRect(0,0,620,65);
  bars.forEach((v,n)=>{c.fillStyle=n/bars.length<t/player.duration?'#ff7846':'#238678';c.beginPath();c.roundRect(n*10,(65-v)/2,6,v,3);c.fill()});
  $('time').textContent='0:0'+(t?Math.floor(t):seconds);
  icon($('play'),player.paused?'play':'pause');icon($('kira'),translationAudio.paused?'volume':'pause');
}
for(const a of [player,translationAudio])for(const event of ['play','pause','ended','timeupdate'])a.addEventListener(event,draw);
$('wave').onclick=e=>{if(player.duration)player.currentTime=e.offsetX/e.target.clientWidth*player.duration};
$('play').onclick=()=>listen(player);$('kira').onclick=()=>listen(translationAudio);
function setRate(audio,rate){
  audio.defaultPlaybackRate=rate;
  audio.playbackRate=rate;
  if(audio===player)$('speed').textContent=String(rate).replace('.',',')+'×';
}
$('speed').onclick=()=>{
  const rates=[...new Set([state.speed,1,.8,.65])];
  setRate(player,rates[(rates.indexOf(player.playbackRate)+1)%rates.length]);
};
$('translate').onclick=()=>{translationAudio.pause();$('translation').hidden=!$('translation').hidden;$('toggleLabel').textContent=$('translation').hidden?'Показать перевод':'Скрыть перевод'};
// Пример — только для прослушивания. В историю он не попадает.
const examples={
  neutral:['What made you text her? Did she reply?', 'Почему ты решил ей написать? Она ответила?'],
  casual:['No way! Come on, spill the tea. What did she say?', 'Да ладно! Ну-ка, давай все подробности. Что она сказала?'],
  savage:['Oh, for fuck’s sake! Again? What the hell did you send her this time?', 'Бля, ну опять?! Что ты ей, чёрт возьми, на этот раз написал?'],
  sarcastic:['Oh, brilliant. What could possibly go wrong? Did she reply?', 'Блестящий план. Что вообще могло пойти не так? Она ответила?'],
  strict:['Tell me exactly what you wrote. Use the past tense.', 'Скажи точно, что ты ей написал. Используй прошедшее время.']
};
function clipFor(lang,key){
  const voice=state.partner[lang];
  return library[voice][key==='custom'?'neutral':key]
}
const sample=new Audio(),sampleRu=new Audio();
let tone='neutral';
const toneButtons=[...document.querySelectorAll('[data-tone]')];
function previewTone(key){
  stopAll();
  tone=key;
  $('scene').dataset.tone=key;
  toneButtons.forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.tone===key)));
  sample.src=clipFor('en',key).src;setRate(sample,state.speed);
  sampleRu.src=clipFor('ru',key).src;
  const [en,ru]=examples[key]||examples.neutral;
  $('sampleText').textContent=en;
  $('sampleRu').textContent=ru;
  $('sampleName').textContent=state.choices.styles[key][0]+' характер';
  if(key==='custom')$('sampleName').textContent='Пример голоса';
  $('sampleRu').hidden=true;
  $('sampleTranslate').setAttribute('aria-expanded','false');
  $('sampleLabel').textContent='Перевод';
  $('toneHint').textContent=key==='custom'?'Твой характер включится в разговоре. Здесь пример голоса.':state.choices.styles[key][1];
  drawSample();
}
function drawSample(){
  if(!state)return;
  const c=$('sampleWave').getContext('2d'),{bars,seconds:duration}=clipFor('en',tone);
  c.clearRect(0,0,620,65);
  bars.forEach((v,n)=>{
    c.fillStyle=n/bars.length<sample.currentTime/sample.duration?'#ff7846':'#238678';
    c.beginPath();c.roundRect(n*10,(65-v)/2,6,v,3);c.fill();
  });
  const seconds=sample.currentTime&&!sample.ended?Math.floor(sample.currentTime):duration;
  $('sampleTime').textContent='0:0'+seconds;
  icon($('sampleIcon'),sample.paused?'play':'pause');
  $('samplePlay').setAttribute('aria-label',sample.paused?'Послушать пример ответа':'Пауза');
}
toneButtons.forEach(b=>b.onclick=()=>previewTone(b.dataset.tone));
for(const event of ['timeupdate','play','pause','ended'])sample.addEventListener(event,drawSample);
$('samplePlay').onclick=()=>listen(sample);
$('sampleTranslate').onclick=()=>{
  const visible=$('sampleRu').hidden;
  $('sampleRu').hidden=!visible;
  $('sampleTranslate').setAttribute('aria-expanded',String(visible));
  $('sampleLabel').textContent=visible?'Скрыть перевод':'Перевод';
  if(visible)listen(sampleRu);else sampleRu.pause()
};
$('tryNow').onclick=async()=>{
  if(busy)return;
  stopAll();
  const chosen=tone;
  lock(true);
  toneButtons.forEach(b=>b.disabled=true);
  try{
    if(state.style!==chosen)update(await api('settings',JSON.stringify({tutor_style:chosen})));
    if(lesson&&!clip&&!$('text').value){lesson=false;renderHistory()}
    show('chat');
    hint();
  }catch(e){$('toneHint').textContent=e.message}
  finally{lock(false);toneButtons.forEach(b=>b.disabled=false)}
};
$('resume').onclick=()=>show('chat');
$('toLesson').onclick=()=>show('home');
$('backHome').onclick=()=>show('welcome');
$('toProfile').onclick=()=>show('account');
$('toStats').onclick=()=>show('stats');
function welcomeHeader(){
  const intro=tab==='welcome';
  const canResume=state.total>0||!!clip||!!lesson;
  $('settings').hidden=intro;
  $('resume').hidden=!intro||!canResume;
  $('freeBadge').hidden=!intro||canResume||state.access.billing;
}
function hint(){
  if(missionId){$('hint').textContent='Отвечай на английском голосом или текстом.';return}
  if(!state.access.pro&&!state.access.unlimited&&!state.access.left){$('hint').textContent=messages[402];return}
  $('hint').textContent=state.model==='gemini'?'Запись получит Gemini через OpenRouter.':'Голос распознаётся до отправки текста в GPT.';
}
let dirty=false;
function renderProfile(){
  const name=state.name||state.firstName||'Ученик';
  $('person').textContent=name;
  $('avatar').textContent=Array.from(name)[0].toUpperCase();
  $('signIn').textContent=local?'Тестовый профиль':'Вход через Telegram';
  $('privacy').textContent=local?'Локальная версия. Для проверки используется отдельная база на этом Mac.':'Профиль привязан к твоему аккаунту Telegram. У приложения и чата с ботом общая история.';
  $('accountTitle').textContent=state.level?'Мой профиль':'Настроим занятия';
  $('accountSummary').hidden=!state.level;
  $('myTurns').textContent=state.total;
  $('myWords').textContent=state.vocabulary;
  $('saveProfile').textContent=state.level?'Сохранить':'Начать занятия';
  if(!dirty){
    $('nickname').value=state.name||'';
    $('nickname').placeholder=state.firstName;
    $('myLevel').value=state.level||'A2';
    $('interests').value=state.interests;
  }
}
$('profileForm').oninput=()=>{dirty=true;$('saveStatus').textContent=''};
$('profileForm').onsubmit=async e=>{
  e.preventDefault();
  const first=!state.level;
  const body={name:$('nickname').value.trim(),level:$('myLevel').value,interests:$('interests').value.trim()};
  const fields=$('profileForm').querySelectorAll('input,select,textarea,button');
  fields.forEach(el=>el.disabled=true);
  try{
    const next=await api('account',JSON.stringify(body));
    dirty=false;update(next);
    $('saveStatus').textContent='Профиль сохранён';
    if(first&&tab==='account')show('quests')
  }catch(error){$('saveStatus').textContent=error.message}
  finally{fields.forEach(el=>el.disabled=false)}
};
$('preferences').onclick=()=>$('settings').click();
$('accountStats').onclick=()=>show('stats');
$('accountWords').onclick=()=>{show('stats');$('words').scrollIntoView({block:'center'})};
function update(s){
  if(state&&s.level!==state.level)$('myLevel').value=s.level||'A2';
  const changed=!state||s.speed!==state.speed||s.style!==state.style||s.partner.en!==state.partner.en||s.partner.ru!==state.partner.ru;
  state=s;
  renderGame(s.game);renderChapter();renderPassport(s.passport);
  if(changed){
    pick(practices.indexOf(practice));
    previewTone(s.style);
  }
  $('practiceName').textContent=s.choices.en[s.partner.en];
  $('partnerInfo').textContent=[s.partner.name||s.choices.en[s.partner.en],s.choices.styles[s.style][0], 'перевод — '+s.choices.ru[s.partner.ru]].join(' · ');
  $('choosePartner').querySelector('span:nth-child(2)').textContent='Голос и характер';
  const intro=$('thread').querySelector('.intro');
  if(intro)intro.textContent=greeting();
  renderProfile();renderMemory();renderPlan();welcomeHeader();
  $('level').textContent=s.level||'Старт';
  $('model').textContent=s.model==='gemini'?'Gemini':'GPT-4.1';
  $('today').textContent='Голосовых сегодня · '+s.days[6].count;
  $('explain').textContent=s.model==='gemini'?'Gemini 3.1 Flash-Lite получает текст и аудио через OpenRouter.':'GPT получает текст после распознавания голосового.';
  document.querySelectorAll('[data-model]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.model===s.model));
  $('levelChoice').value=s.level||'';
  $('levelInfo').textContent='Английская речь · '+String(s.speed).replace('.',',')+'×. Уровень меняешь только ты.';
  $('ruChoice').checked=s.translation;$('voiceChoice').checked=s.voice;$('onlyChoice').checked=s.only;
  $('onlyChoice').disabled=!s.voice;
  $('envInfo').textContent=local?'Локальный режим. История хранится в тестовой базе на Mac.':'Настройки общие с чатом в Telegram.';
  $('chart').replaceChildren();const max=Math.max(1,...s.days.map(d=>d.count));
  for(const day of s.days){
    const el=node('div','','bar'),bar=node('i','',day.count?'':'empty');
    bar.style.height=day.count/max*90+'px';
    el.append(node('b',day.count),bar,node('span',new Date(day.day+'T12:00:00').toLocaleDateString('ru',{weekday:'short'})));
    el.title=day.day;$('chart').append(el)
  }
  $('metrics').replaceChildren();
  for(const [title,num] of [['голосовых за неделю',s.days.reduce((a,b)=>a+b.count,0)],['слов/мин за 7 дней',s.wpm==null?'—':Math.round(s.wpm)],['реплик за всё время',s.total],['слов в словаре',s.vocabulary]]){
    const el=node('div','');el.append(node('b',num),node('small',title));$('metrics').append(el)
  }
  for(const [id,list,empty] of [['errors',s.errors,'Здесь появятся ошибки из твоих диалогов.'],['words',s.words,'Новые слова появятся после занятий.']]){
    $(id).replaceChildren();
    if(!list.length)$(id).append(node('p',empty,'muted'));
    list.forEach(v=>{const el=node('div',v.word||v.text,'entry');el.append(node('span',v.word?v.meaning||'':'Встречалось раз: '+v.count));$(id).append(el)})
  }
  if(!busy)hint()
}
async function refresh(){
  const ref=local?new URLSearchParams(location.search).get('ref'):null;
  update(await api(ref?'state?ref='+encodeURIComponent(ref):'state'))
}
function bubble(text,mine=false){
  const el=node('div',text,'bubble'+(mine?' me':''));
  $('thread').append(el);return el
}
function greeting(){
  return state.partner.name?"Hey, I'm "+state.partner.name+"! What's on your mind?":"Hey! What's on your mind?"
}
function renderHistory(){
  $('thread').replaceChildren();
  for(const item of state.history)bubble(item.content,item.role==='user');
  if(!state.history.length)bubble(greeting()).classList.add('intro')
}
function scrollEnd(){if(tab==='chat')requestAnimationFrame(()=>window.scrollTo(0,document.body.scrollHeight))}
function show(id){
  if(rec||stream||sceneRequest)return;
  if(missionId&&id!=='chat'){
    if(busy||clip||$('text').value.trim()){
      $('hint').textContent=busy?'Дождись ответа персонажа.':'Отправь или удали черновик перед выходом.';return
    }
    leaveRole()
  }
  stopAll();tab=id;welcomeHeader();
  if(id!=='account')$('saveStatus').textContent='';
  for(const key of ['welcome','home','chat','stats','account','admin','quests','london','passport'])$(key).hidden=key!==id;
  document.querySelectorAll('[data-tab]').forEach(el=>el.setAttribute('aria-current',el.dataset.tab===(missionId?'london':id==='home'?'welcome':id)));
  if(id==='admin')loadAdmin();
  if(id==='quests'||id==='passport')refreshGame();
  if(tg?.BackButton){if(id==='welcome')tg.BackButton.hide();else tg.BackButton.show()}
  window.scrollTo(0,0);scrollEnd()
}
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>{
  if(b.dataset.tab==='chat'&&missionId){
    show('london');if(missionId)return
  }
  show(b.dataset.tab)
});
$('daily').onclick=()=>show('stats');
$('start').onclick=()=>{
  if(!busy&&!clip&&lesson!==practice.key){
    lesson=practice.key;$('thread').replaceChildren();const el=bubble(document.querySelector('#home h2').textContent);
    const a=node('audio','');a.controls=true;a.src=clipFor('en',practice.key).src;setRate(a,state.speed);el.append(a);
    const starter=practice.key==='trip'?'I went there…':'I felt…';
    const help=node('button','Начать с «'+starter+'»','starter');
    help.onclick=()=>{
      if(!$('text').value.trim()&&!busy&&!clip){
        $('text').value=starter.slice(0,-1)+' ';inputMode();$('text').focus();help.remove()
      }
    };
    if(!$('text').value.trim())el.append(help)
  }
  show('chat')
};
$('history').onclick=async()=>{
  try{
    await refresh();$('pastList').replaceChildren();
    for(const h of state.history)$('pastList').append(node('div',h.content,'bubble'+(h.role==='user'?' me':'')));
    if(!state.history.length)$('pastList').append(node('p','История появится после первого ответа.'));
    $('past').showModal();$('past').scrollTop=0
  }catch(e){$('hint').textContent=e.message}
};
$('closePast').onclick=()=>$('past').close();
$('settings').onclick=()=>$('prefs').showModal();$('close').onclick=()=>$('prefs').close();
async function change(key,value){
  const fields=$('prefs').querySelectorAll('select,input,button');
  fields.forEach(b=>b.disabled=true);
  let next=state;
  try{next=await api('settings',JSON.stringify({[key]:value}))}
  catch(e){$('prefs').close();notice(e.message)}
  finally{fields.forEach(b=>b.disabled=false);update(next)}
}
document.querySelectorAll('[data-model]').forEach(b=>b.onclick=()=>change('teacher_model',b.dataset.model));
for(const [id,key] of Object.entries({levelChoice:'level',ruChoice:'translate_replies',voiceChoice:'voice_replies',onlyChoice:'voice_only'})){
  $(id).onchange=()=>change(key,$(id).type==='checkbox'?$(id).checked:$(id).value)
}
function lock(value){
  busy=value;
  for(const id of ['text','send','mic','settings','submitVoice','discard','history','start','tryNow','accountPartner','choosePartner','settingsPartner'])$(id).disabled=value;
}
function clearClip(){
  $('own').pause();if(clip)URL.revokeObjectURL($('own').src);
  clip=null;$('own').removeAttribute('src');$('review').hidden=true;$('form').hidden=false;
}
function inputMode(){$('send').hidden=!$('text').value.trim();$('mic').hidden=!$('send').hidden}
$('text').oninput=inputMode;
$('form').onsubmit=e=>{e.preventDefault();if($('text').value.trim())submit($('text').value.trim())};
$('submitVoice').onclick=()=>submit(clip);
async function submit(body){
  if(busy||!body||sceneRequest)return;
  if(!state.access.pro&&!state.access.unlimited&&!state.access.left){
    try{await refresh()}catch(e){$('hint').textContent=e.message;return}
    if(!state.access.pro&&!state.access.left){hint();return}
  }
  stopAll();lock(true);notice();$('hint').textContent='Преподаватель готовит ответ…';scrollEnd();
  try{
    const res=await api('turn',body);
    lesson=false;clearClip();$('text').value='';inputMode();
    $('thread').querySelector('.intro')?.remove();$('thread').querySelector('.starter')?.remove();bubble(res.student,true);
    const el=bubble(res.only&&res.audio?'':res.reply);
    const block=node('div','');
    if(res.translation)block.append(node('p',res.translation));
    if(res.only&&res.audio){
      const d=node('details','');d.append(node('summary','Показать текст'),node('p',res.reply),block);el.append(d)
    }else el.append(block);
    if(res.audio){
      const a=node('audio','');a.controls=true;a.src='data:audio/mpeg;base64,'+res.audio;el.append(a);
      if(tab==='chat')a.play().catch(()=>{});
    }else if(res.voiceEnabled)el.append(node('small','Озвучка временно недоступна.'));
    if(res.feedback)el.append(node('p',res.feedback));
    if(res.mission){
      state.london=res.london;
      renderChapter();
      displayStep(res.mission)
    }
    const previous=state.game.level, oldBook=state.passport;
    let label;
    if(res.reward)label=rewardLabel(res.reward);
    scrollEnd();try{
      await refresh();hint();showPrize(oldBook,state.passport);
      if(label && state.game.level>previous)label.textContent+=' · Уровень '+state.game.level+'!';
      scrollEnd()
    }catch{notice('Ответ получен. Для обновления прогресса перезайди в приложение.')}
  }catch(e){$('hint').textContent=e.message}
  finally{lock(false)}
}
function endStream(){clearInterval(timer);stream?.getTracks().forEach(t=>t.stop());stream=null}
function finish(drop){
  discard=drop;
  if(rec?.state==='recording')rec.stop()
}
$('cancel').onclick=()=>finish(true);$('finish').onclick=()=>finish(false);
$('discard').onclick=()=>{clearClip();hint()};
$('mic').onclick=async()=>{
  stopAll();lock(true);discard=false;
  try{
    stream=await navigator.mediaDevices.getUserMedia({audio:true});
    if(tab!=='chat'||document.hidden){endStream();lock(false);return}
    const chunks=[];
    const mime=['audio/webm;codecs=opus','audio/mp4','audio/ogg;codecs=opus'].find(t=>MediaRecorder.isTypeSupported(t));
    rec=new MediaRecorder(stream,mime?{mimeType:mime}:undefined);
    rec.ondataavailable=e=>{if(e.data.size)chunks.push(e.data)};
    rec.onstop=()=>{
      endStream();$('recording').hidden=true;$('form').hidden=false;lock(false);hint();
      if(!discard&&chunks.length){
        clip=new Blob(chunks,{type:rec.mimeType||chunks[0].type});$('own').src=URL.createObjectURL(clip);
        $('form').hidden=true;$('review').hidden=false;
      }
      rec=null;scrollEnd()
    };
    rec.start();$('form').hidden=true;$('recording').hidden=false;
    const start=Date.now();
    const tick=()=>{const sec=Math.floor((Date.now()-start)/1000);$('elapsed').textContent='● '+sec+' / '+state.limit+' с';if(sec>=state.limit)finish(false)};
    tick();timer=setInterval(tick,200);$('hint').textContent='Перед отправкой можно прослушать запись.';scrollEnd()
  }catch{endStream();rec=null;lock(false);$('hint').textContent='Микрофон недоступен. Разреши доступ или напиши ответ.'}
};
document.addEventListener('visibilitychange',()=>{if(document.hidden){stopAll();finish(true)}});
window.addEventListener('pagehide',()=>{stopAll();finish(true);endStream()});
document.addEventListener('play',e=>{if(e.target.tagName==='AUDIO')document.querySelectorAll('audio').forEach(a=>{if(a!==e.target)a.pause()})},true);
async function init(){
  $('settings').disabled=true;draw();tg?.ready();tg?.expand();tg?.BackButton?.onClick(()=>show(missionId?'london':'welcome'));
  try{
    const manifest=await fetch('/samples/waves.json');
    if(!manifest.ok)throw Error('Не удалось загрузить примеры голосов.');
    library=await manifest.json();
    await refresh();renderHistory();$('settings').disabled=false;
    document.querySelector('nav').hidden=false;
    const startPage=state.game.total>0?'quests':'welcome';
    const links={'#memory':'account','#passport':'passport','#badges':'passport','#shop':'passport','#london':'london','#account':'account','#quests':'quests','#welcome':'welcome'};
    show(state.access.admin&&location.hash==='#admin'?'admin':links[location.hash]||startPage)
    if(location.hash==='#memory')$('openMemory').click()
  }catch(e){notice(e.message)}
  finally{$('loading').hidden=true}
}
const dateOf=t=>new Date(t*1000).toLocaleDateString('ru-RU');
function renderPlan(){
  const a=state.access;
  $('manage').hidden=!a.admin;
  $('allowance').hidden=a.unlimited;
  $('tariff').textContent=a.pro?'Pro до '+dateOf(a.until):'Бесплатно · '+a.left+' из '+a.free;
  $('meter').hidden=a.pro;
  $('meter').replaceChildren();
  for(let n=0;n<Math.min(a.free,50);n++)$('meter').append(node('i','',n<a.left?'left':''));
  $('conditions').textContent=a.pro?'Доступ активен. Автопродления нет.':a.left?
    'Один ответ, разбор или задание расходует одну попытку. Лимит общий для чата и приложения и не обновляется.':messages[402];
  $('invite').hidden=!state.invite;
  $('invites').textContent='Зарегистрировались по твоей ссылке — '+a.invited;
  $('link').value=local?location.origin+'/?demo=3&ref='+state.invite:state.invite||'';
}
$('copy').onclick=async()=>{
  try{await navigator.clipboard.writeText($('link').value);$('copy').textContent='Ссылка скопирована'}
  catch{$('link').select();$('copy').textContent='Скопируй выделенную ссылку'}
};
$('sync').onclick=async()=>{try{await refresh();notice()}catch(e){notice(e.message)}};
$('manage').onclick=()=>show('admin');
let page=0,search='',revision=0;
function userRow(u,owner){
  const el=node('details',''),summary=node('summary','');
  const label=u.name||'Ученик '+u.id;
  const billing=state.access.billing;
  const guest=billing&&u.gift_until*1000>Date.now(), paid=billing&&u.paid_until*1000>Date.now();
  const status=u.blocked?'Пауза':u.id===owner?'Владелец':paid||guest?'Pro':'Бесплатно';
  const identity=node('div','');
  identity.append(node('b',label),node('small','ID '+u.id+' · '+(u.level||'Уровень не выбран')));
  summary.append(identity,node('span',status));el.append(summary);
  el.append(node('p','Ответов: '+(u.answers||0)+' · Приглашено: '+u.invited+' · API: $'+(u.cost||0).toFixed(4)));
  el.append(node('p','Последнее занятие — '+(u.last_day||'ещё не было')));
  if(u.referred_by)el.append(node('p','Пригласил участник '+u.referred_by));
  if(paid)el.append(node('p','Оплачен до '+dateOf(u.paid_until)));
  if(guest)el.append(node('p','Подарок до '+dateOf(u.gift_until)));
  if(u.id!==owner){
    const row=node('div','','row');
    for(const [key,text] of [guest?['revoke','Отозвать подарок']:['grant','Подарить 30 дней'],u.blocked?['unblock','Вернуть доступ']:['block','Приостановить']]){
      if(!billing && ['grant','revoke'].includes(key))continue;
      const button=node('button',text);
      button.onclick=()=>{
        $('actionTitle').textContent=text+'?';
        $('actionText').textContent=label+' · ID '+u.id+'. '+(!billing?(u.blocked?'Ученик снова сможет заниматься.':'Вход и занятия будут недоступны.'):key==='block'?'Вход и занятия будут недоступны. Срок Pro продолжит идти.':key==='grant'?'Подарок действует с сегодняшнего дня. Оплаченный срок не меняется.':'Оплаченный срок не меняется.');
        $('yes').onclick=async()=>{
          $('yes').disabled=true;
          try{await api('admin',JSON.stringify({id:u.id,action:key}));await loadAdmin()}
          catch(e){$('adminStatus').textContent=e.message}
          finally{$('yes').disabled=false;$('confirm').close()}
        };
        $('confirm').showModal()
      };
      row.append(button)
    }
    el.append(row)
  }
  return el
}
async function loadAdmin(){
  const current=++revision;
  $('adminStatus').textContent='Загрузка…';
  try{
    const s=await api('admin?page='+page+'&q='+encodeURIComponent(search));
    if(current!==revision)return;
    $('active').textContent=s.active;
    $('returning').textContent='Вернулись — '+s.returning+' · Новых — '+s.joined;
    const max=Math.max(1,...s.days.map(v=>v.count));
    $('activity').replaceChildren();
    s.days.forEach(d=>{
      const col=node('div','','bar'),i=node('i','');
      i.style.height=60*d.count/max+'px';i.className=d.count?'':'empty';
      col.append(node('b',d.count),i,node('span',new Date(d.day+'T12:00:00').toLocaleDateString('ru',{weekday:'short'})));
      $('activity').append(col)
    });
    $('adminStats').replaceChildren();
    for(const [title,n] of [['всего профилей',s.users],['с доступом Pro',s.pro],['по приглашению',s.referrals],['ответов за 7 дней',s.answers],['оплаты за 7 дней',s.revenue+' ₽'],['расходы API','$'+s.cost.toFixed(4)]]){
      if(!state.access.billing&&['с доступом Pro','оплаты за 7 дней'].includes(title))continue;
      const metric=node('div','');metric.append(node('b',n),node('small',title));$('adminStats').append(metric)
    }
    $('people').replaceChildren(...s.people.map(u=>userRow(u,s.owner)));
    $('adminStatus').textContent=s.people.length?'':'Никого не нашли';
    $('prevUsers').hidden=!page;$('moreUsers').hidden=!s.more;
  }catch(e){$('adminStatus').textContent=e.message}
}
$('no').onclick=()=>$('confirm').close();
$('prevUsers').onclick=()=>{page--;loadAdmin()};
$('moreUsers').onclick=()=>{page++;loadAdmin()};
$('reloadAdmin').onclick=loadAdmin;
$('search').onsubmit=e=>{e.preventDefault();search=$('query').value.trim();page=0;loadAdmin()};

// Черновик хранится только до сохранения или закрытия окна.
let draft,playingButton;
function pausePreview(){
  if(playingButton)icon(playingButton.querySelector('[data-icon]'),'play');
  playingButton=null
}
audition.onpause=pausePreview;
audition.onended=pausePreview;
async function auditionClip(btn,src){
  if(playingButton===btn&&!audition.paused){audition.pause();return}
  stopAll();pausePreview();
  audition.src=src;
  try{
    setRate(audition,btn.closest('#ruList')?1:state.speed);
    await audition.play();
    playingButton=btn;
    icon(btn.querySelector('[data-icon]'),'pause')
  }catch(e){if(e.name!=='AbortError')$('partnerError').textContent='Не удалось включить пример.'}
}
function selectVoice(lang,voice){
  draft[lang]=voice;
  for(const b of $(lang+'List').children)b.setAttribute('aria-pressed',String(b.dataset.voice===voice))
}
function renderCharacter(){
  audition.pause();
  const key=$('character').value;
  $('customStyle').hidden=key!=='custom';
  $('customStyle').required=key==='custom';
  $('hearCharacter').hidden=key==='custom';
  $('characterInfo').textContent=state.choices.styles[key][1]
}
function openPartner(){
  if(busy)return;
  stopAll();
  const {styles}=state.choices;
  draft={...state.partner};
  $('partnerName').value=draft.name;
  $('customStyle').value=draft.custom;
  $('partnerError').textContent='';
  $('voiceNotice').textContent=!state.choices.fish?'Для выбранных голосов нужен Fish Audio.':
    !state.voice?'Голосовые ответы выключены в настройках.':!state.translation?'Перевод выключен в настройках.':'Нажми на голос, чтобы выбрать и послушать.';
  for(const lang of ['en','ru']){
    const list=$(lang+'List');
    list.replaceChildren();
    for(const [key,name] of Object.entries(state.choices[lang])){
      const b=node('button',''),mark=node('span','');
      b.type='button';b.dataset.voice=key;
      mark.dataset.icon='play';icon(mark,'play');
      b.append(mark,name);
      b.onclick=()=>{selectVoice(lang,key);auditionClip(b,library[key].neutral.src)};
      list.append(b)
    }
    selectVoice(lang,draft[lang])
  }
  $('character').replaceChildren(...Object.entries(styles).map(([key,[name]])=>new Option(name,key)));
  $('character').value=tab==='welcome'?tone:state.style;
  renderCharacter();
  $('partner').showModal();$('partner').scrollTop=0
}
$('character').onchange=renderCharacter;
$('hearCharacter').onclick=()=>auditionClip($('hearCharacter'),library[draft.en][$('character').value].src);
$('choosePartner').onclick=$('accountPartner').onclick=openPartner;
$('settingsPartner').onclick=()=>{$('prefs').close();openPartner()};
$('closePartner').onclick=()=>$('partner').close();
$('partner').onclose=()=>{audition.pause();pausePreview()};
$('partnerForm').onsubmit=async e=>{
  e.preventDefault();
  const style=$('character').value,custom=$('customStyle').value.trim();
  if(style==='custom'&&!custom){$('partnerError').textContent='Добавь описание характера.';return}
  const choice={...draft,name:$('partnerName').value.trim(),style,custom};
  const fields=$('partnerForm').querySelectorAll('button,input,textarea,select');
  fields.forEach(b=>b.disabled=true);
  try{
    const next=await api('partner',JSON.stringify(choice));
    update(next);
    if(tone!==next.style)previewTone(next.style);
    $('partner').close()
  }catch(error){$('partnerError').textContent=error.message}
  finally{fields.forEach(b=>b.disabled=false)}
};
setupPassport();
setupLondon();
setupGame();
init();

function renderMemory(){
  const f=state.friendship;
  $('bondSummary').textContent=f.stage+' · '+(f.enabled?'Записей в памяти — '+f.notes.length:'Память выключена');
  $('withPartner').textContent='Ты и '+(state.partner.name||state.choices.en[state.partner.en]);
  $('stage').textContent=f.stage;
  const steps=['Знакомство','Приятели','Друзья','Близкие друзья'];
  $('bondSteps').replaceChildren(...steps.map((s,i)=>node('i','',i<=steps.indexOf(f.stage)?'filled':'')));
  $('bondStats').textContent='Дней общения — '+f.days+' · Ответов — '+f.turns;
  $('bondNext').textContent=f.next?'Дальше «'+f.next[2]+'» · от '+f.next[1]+' дней и '+f.next[0]+' ответов':'Вы прошли все четыре этапа дружбы';
  $('toggleMemory').setAttribute('aria-checked',String(f.enabled));
  $('toggleMemory').textContent=f.enabled?'Включена':'Выключена';
  $('memoryInfo').textContent=f.enabled
    ? 'Собеседник может вспомнить эти темы в чате и утреннем вопросе. Выключение удалит все записи.'
    : 'Включи, чтобы сохранять короткие цитаты из новых разговоров об интересах, событиях и планах. Они будут передаваться выбранной модели через OpenRouter. Не сообщай секреты и контакты.';
  $('clearMemory').hidden=!f.notes.length;
  $('noteList').replaceChildren();
  if(f.enabled&&!f.notes.length)$('noteList').append(node('p','Записей пока нет. Расскажи в чате, чем увлекаешься.'));
  const date=d=>d.split('-').reverse().join('.');
  for(const n of f.notes){
    const card=node('article',''),actions=node('div',''), edit=node('button','Исправить'), forget=node('button','Забыть');
    const title={interest:'Интерес',event:'Событие',plan:'План'}[n.kind];
    card.append(node('small',title+' · '+date(n.day)+(n.due?' → '+date(n.due):'')),node('p',n.text),actions);
    actions.append(edit,forget);
    edit.onclick=()=>{
      $('noteText').value=n.text;$('noteError').textContent='';
      $('saveNote').onclick=()=>saveMemory({id:n.id,text:$('noteText').value});
      $('editNote').showModal()
    };
    forget.onclick=()=>confirmMemory('Забыть запись?',{id:n.id});
    $('noteList').append(card)
  }
}
async function saveMemory(body){
  const editing=$('editNote').open;
  const status=editing?$('noteError'):$('memoryStatus');
  status.textContent='';
  const buttons=document.querySelectorAll('#memory button,#editNote button');
  buttons.forEach(b=>b.disabled=true);
  try{
    update(await api('memory',JSON.stringify(body)));
    if(editing)$('editNote').close();
    $('memoryStatus').textContent='Изменения сохранены';
  }catch(e){
    status.textContent=editing?'Проверь дату и текст (3–160 символов, без контактов и секретов) или обнови страницу.':e.message
  }finally{buttons.forEach(b=>b.disabled=false)}
}
function confirmMemory(title,body){
  $('actionTitle').textContent=title;
  $('actionText').textContent='Восстановить удалённые записи нельзя. История чата и дружба сохранятся.';
  $('yes').onclick=()=>{$('confirm').close();saveMemory(body)};
  $('confirm').showModal()
}
$('openMemory').onclick=()=>{$('memoryStatus').textContent='';$('memory').showModal();$('memory').scrollTop=0};
$('closeMemory').onclick=()=>$('memory').close();
$('cancelNote').onclick=()=>$('editNote').close();
$('toggleMemory').onclick=()=>state.friendship.enabled?confirmMemory('Выключить память и забыть всё?',{enabled:false}):saveMemory({enabled:true});
$('clearMemory').onclick=()=>confirmMemory('Забыть все записи?',{action:'clear'});
