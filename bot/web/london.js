// Состояние сцены приходит с сервера. Обычный чат остаётся отдельным.
let missionId=null, sceneRequest=false, savedChat=null;
const sceneIcons={
 airport:'M9 7V4h6v3M4 7h16v13H4zM8 7v13m8-13v13M7 20v2m10-2v2',
 taxi:'M3 12l2-6h14l2 6v7H3zm0 0h18M7 15h1m8 0h1M6 19v2m12-2v2M10 3h4',
 hotel:'M5 21V3h14v18M3 21h18m-11 0v-5h4v5M9 7h1m4 0h1m-6 4h1m4 0h1',
 pub:'M3 5h13v16H3zm13 3h3q4 0 2 6l-5 3M7 10v7m5-7v7M4 5q2-5 5-2 5-3 6 2',
 passport:'M5 3h14v18H5zM9 17h6m1-7a4 4 0 1 1-8 0 4 4 0 0 1 8 0m-8 0h8m-4-4v8',
 map:'M3 6l6-3 6 3 6-3v15l-6 3-6-3-6 3zM9 3v15m6-12v15',
 padlock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3'
};
function currentScene(){return state.london.items.find(item=>item.id===missionId)}
function stars(n){return '★'.repeat(n)+'☆'.repeat(3-n)}
function renderChapter(){
  const chapter=state.london;
  $('starTotal').textContent='★ '+chapter.stars+' / 15';
  $('routeStatus').textContent='Пройдено '+chapter.passed+' из 5';
  $('story').textContent=chapter.stars===15?'Все 15 звёзд твои! Можешь повторить любую сцену в другом стиле.':chapter.passed===5?'Глава пройдена! Вернись в любую сцену, чтобы собрать все звёзды.':'Ты в Лондоне на один день. В Хитроу пропал чемодан, а вечером у тебя поезд. Успеешь всё уладить?';
  const target=chapter.items.find(s=>s.unlocked&&!s.done)||chapter.items.find(s=>s.stars<3)||chapter.items[0];
  $('route').replaceChildren();
  chapter.items.forEach((s,i)=>{
    const btn=node('button','','stop'+(s.unlocked?'':' locked')+(target===s?' nextStop':''));
    btn.dataset.scene=s.id;
    const sign=node('span','','station');icon(sign, s.unlocked?s.id:'padlock');
    const info=node('span','');
    info.append(node('b',s.title),node('small',!s.unlocked?'После миссии '+i:s.done?'Пройдено':s.revision?'Шаг '+(s.step+1)+' из '+s.goals.length:s.role));
    const result=node('span',s.stars?stars(s.stars):'+'+s.xp+' XP','routePoints');
    btn.append(sign,info,result);btn.disabled=!s.unlocked;
    btn.onclick=()=>brief(s);$('route').append(btn)
  });
  $('continueStory').textContent=chapter.stars===15?'Открыть первую сцену':target.done?'Улучшить результат':target.revision?'Продолжить миссию':'Начать миссию';
  $('continueStory').onclick=()=>brief(target);
  if(missionId&&currentScene())renderObjective(currentScene())
}
function brief(s){
  if(busy||sceneRequest||!s.unlocked)return;
  if(!missionId&&(clip||$('text').value.trim())){notice('В разговоре есть черновик. Сначала отправь или удали его.');show('chat');return}
  notice();stopAll();
  $('sceneNumber').textContent='Лондон · Миссия '+(state.london.items.indexOf(s)+1)+' из 5';
  $('sceneTitle').textContent=s.title;$('sceneBrief').textContent=s.brief;
  $('goalList').replaceChildren(...s.goals.map((g,i)=>node('li',g,i<s.step?'goalDone':'')));
  const coins=state.passport.stamps.find(x=>x.key===s.id).coins;
  $('sceneReward').textContent=s.stars?'Лучший результат '+stars(s.stars)+' · Награда уже получена':'За первое прохождение +'+s.xp+' XP и '+decl(coins,['монета','монеты','монет']);
  $('enterScene').textContent=missionId===s.id?'К диалогу':s.done?'Посмотреть финал':s.revision?'Продолжить':'Начать разговор';
  $('enterScene').onclick=()=>{$('brief').close();if(missionId!==s.id)enter(s)};
  $('retryScene').hidden=!s.done;
  $('retryScene').onclick=async()=>{
    $('brief').close();const r=await sceneAction(s,'replay');
    if(r)enter(state.london.items.find(i=>i.id===s.id))
  };
  $('brief').showModal()
}
async function sceneAction(s,action){
  if(sceneRequest||busy)return;
  sceneRequest=true;
  try{
    const r=await api('mission',JSON.stringify({id:s.id,revision:s.revision,action}));
    state.london=r.london;renderChapter();return r
  }catch(e){notice(e.message);await refresh().catch(()=>{})}
  finally{sceneRequest=false}
}
function renderObjective(s){
  $('compose').hidden=s.done;
  $('objective').hidden=s.done;
  $('stepCount').textContent='Шаг '+(s.step+1)+' из '+s.goals.length+(s.voiced?' · Голос ✓':'');
  $('stepTitle').textContent=s.goals[s.step]||'';
  $('getHint').textContent=s.hinted?'Подсказка':'Подсказка −1★';
}
function enter(s){
  if(busy||clip||rec)return;
  stopAll();
  if(!missionId){
    savedChat={nodes:Array.from($('thread').childNodes),lesson};
    lesson=false
  }
  missionId=s.id;
  $('regularHead').hidden=true;$('questLink').hidden=true;$('roleHead').hidden=false;
  $('roleName').textContent=s.role;
  $('thread').replaceChildren();
  const first=bubble(s.opening);
  if(state.voice){
    const play=node('button','Послушать','starter');
    play.onclick=async()=>{
      play.disabled=true;play.textContent='Озвучиваю…';
      try{
        const result=await api('opening',JSON.stringify({id:s.id}));
        if(missionId!==s.id||!first.isConnected)return;
        const audio=node('audio','');audio.controls=true;audio.src='data:audio/mpeg;base64,'+result.audio;
        play.replaceWith(audio);audio.play().catch(()=>{})
      }catch{play.textContent='Повторить озвучку';play.disabled=false}
    };
    first.append(node('br',''),play)
  }
  for(const item of s.history)bubble(item.content,item.role==='user');
  $('ending').hidden=true;$('answerHint').hidden=true;
  renderObjective(s);hint();show('chat');
  if(s.done)finishScene(s,0,false);
}
function leaveRole(){
  if(!missionId)return;
  missionId=null;
  $('roleHead').hidden=true;$('regularHead').hidden=false;$('questLink').hidden=false;
  $('objective').hidden=true;$('ending').hidden=true;$('compose').hidden=false;
  $('thread').replaceChildren(...savedChat.nodes);lesson=savedChat.lesson;savedChat=null;hint()
}
function finishScene(s,bonus,newWin){
  const el=$('ending');
  el.hidden=false;el.replaceChildren();
  el.append(node('div',stars(s.earned),'wonStars'),node('h2',s.id==='passport'?'Лондон пройден!':'Миссия пройдена!'),node('p',s.ending));
  const score=bonus?'+'+bonus+' XP за миссию':'Лучший результат '+stars(s.stars);
  el.append(node('b',score),node('small',(!s.voiced?'Попробуй ответить голосом. ':'')+(s.hinted?'Пройди без подсказок.':'')));
  const next=state.london.items[state.london.items.indexOf(s)+1];
  const go=node('button',next?'Дальше · '+next.title:'Вернуться к карте','primary');
  go.onclick=()=>{show('london');if(next)brief(next)};
  el.append(go);
  const replay=node('button','Пройти ещё раз');
  replay.onclick=async()=>{const r=await sceneAction(s,'replay');if(r)enter(currentScene())};
  el.append(replay);
  if(s.id==='passport'){
    const stamp=node('button','Посмотреть штамп Лондона','stampReward');
    stamp.onclick=()=>openBook('stamps');el.append(stamp)
  }
  if(newWin&&tg?.isVersionAtLeast?.('6.1'))tg.HapticFeedback?.notificationOccurred?.('success');
  scrollEnd()
}
function displayStep(result){
  $('answerHint').hidden=true;
  const s=currentScene();
  if(s.done){finishScene(s,result.bonus,true);return}
  const line=node('small',result.passed?'✓ Шаг выполнен':'Попробуй ещё раз. Цель под диалогом.','stepNote');
  $('thread').append(line);renderObjective(s)
}
function setupLondon(){
  $('hideBrief').onclick=()=>$('brief').close();
  $('leaveScene').onclick=()=>show('london');
  $('showBrief').onclick=()=>brief(currentScene());
  $('noHint').onclick=()=>$('hintDialog').close();
  $('getHint').onclick=()=>{
    if(busy||sceneRequest)return;
    if(currentScene().hinted)requestHint();else $('hintDialog').showModal()
  };
  $('yesHint').onclick=()=>{$('hintDialog').close();requestHint()};
  async function requestHint(){
    const s=currentScene();
    if(!s||busy||sceneRequest)return;
    const r=await sceneAction(s,'hint');
    if(!r)return;
    $('answerHint').textContent=r.hint;$('answerHint').hidden=false;scrollEnd()
  };
  document.querySelectorAll('[data-london]').forEach(b=>b.onclick=()=>show('london'))
}
