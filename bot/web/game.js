// Игровой прогресс приходит с сервера. В браузере награды не начисляются.
const ranks=['Новичок','Собеседник','Рассказчик','Знаток','Мастер беседы'];
const dailyIcons={turns:'talk',voices:'mic',words:'book'};
const decl=(n,forms)=>n+' '+forms[n%100>=11&&n%100<=14?2:n%10===1?0:n%10>=2&&n%10<=4?1:2];
const dayCount=n=>decl(n,['день','дня','дней']);
let resetTimer,taskFocus;

function renderGame(g){
  const part=g.total%g.step;
  $('rank').textContent='Игровой уровень '+g.level;
  $('titleRank').textContent=ranks[Math.min(g.level-1,ranks.length-1)];
  $('xpLine').textContent=part+' / '+g.step+' XP'+(g.level>1?' · всего '+g.total:'');
  $('filled').style.width=(100*part/g.step)+'%';
  $('series').textContent=g.streak?dayCount(g.streak)+' подряд':'Начни серию';
  $('record').textContent='Рекорд · '+dayCount(g.best);
  $('week').replaceChildren();
  for(const d of g.week){
    const date=new Date(d.day+'T12:00:00');
    const day=node('div','',d.restored?'restored':d.xp?'trained':d.day===g.day?'activeDay':'');
    const dot=node('b',date.getDate());
    if(d.restored)icon(dot,'shield');else if(d.xp)icon(dot,'check');
    day.setAttribute('aria-label',date.toLocaleDateString('ru')+' · '+(d.restored?'Серия восстановлена':d.xp+' XP'));
    day.append(node('small',date.toLocaleDateString('ru',{weekday:'short'})),dot);
    $('week').append(day);
  }
  $('taskCount').textContent='Выполнено '+g.completed+' из 3';
  $('earned').textContent='Сегодня +'+g.today+' XP';
  const titles={
    turns:'Ответь '+decl(g.tasks.turns.goal,['раз','раза','раз']),
    voices:'Отправь '+decl(g.tasks.voices.goal,['голосовое','голосовых','голосовых']),
    words:g.focus.length===1?'Слово дня':'Слова дня'
  };
  $('tasks').replaceChildren();
  for(const [key,task] of Object.entries(g.tasks)){
    const btn=node('button','','quest '+key+(task.done?' complete':''));
    const emblem=node('span','','symbol');icon(emblem,task.done?'check':dailyIcons[key]);
    const body=node('span','','taskBody');
    const label=node('span','','row');
    label.append(node('b',titles[key]),node('span','+'+task.xp+' XP','points'));
    body.append(label);
    if(key==='words'){
      for(const word of g.focus){
        const text=word.word+(word.meaning?' — '+word.meaning:'');
        body.append(node('small',text,word.done?'used':''));
      }
    }else{
      const meter=node('span','','taskMeter');
      const bar=node('span','');bar.style.width=(100*task.count/task.goal)+'%';
      meter.append(bar);body.append(meter);
    }
    const count=node('small',task.done?'Готово':task.count+'/'+task.goal);
    if(key==='words'&&!task.done)count.textContent='Используй в разговоре · '+count.textContent;
    body.append(count);
    btn.append(emblem,body);
    btn.onclick=()=>goTask(key);
    $('tasks').append(btn);
  }
  const won=g.completed===3;
  $('prize').classList.toggle('won',won);
  $('prizeTitle').textContent=won?'Бонус получен!':'Сундук дня';
  const value='+'+g.bonus+' XP и '+decl(state.passport.chest,['монета','монеты','монет']);
  $('prizeText').textContent=value+(won?' уже на счету':' за три задания');
  $('questAction').textContent=won?'Продолжить разговор':g.today?'Продолжить занятие':'Начать занятие';
  $('xpLabel').textContent='Уровень '+g.level+' · '+g.total+' XP · Серия '+dayCount(g.streak);
  $('pointRules').textContent='Текстовая реплика +'+g.points.text+' XP, голосовая +'+g.points.voice+' XP, верный ответ в тренировке бота +'+g.points.drill+' XP.';
  $('bonusRules').textContent='Одной фразой можно выполнить несколько заданий. Награды начисляются автоматически. Каждые '+g.step+' XP дают новый игровой уровень.';
  $('resetAt').textContent='Задания сменятся в '+new Date(g.reset*1000).toLocaleTimeString('ru',{hour:'2-digit',minute:'2-digit'})+' по времени устройства.';
  renderQuestLink(g);
  clearTimeout(resetTimer);
  resetTimer=setTimeout(refreshGame,Math.max(30000,g.reset*1000-Date.now()+1000));
}

function renderQuestLink(g){
  const word=g.focus.find(w=>!w.done);
  let tip='Задания '+g.completed+'/3 · '+g.total+' XP';
  if(taskFocus==='voices'&&!g.tasks.voices.done)tip='Нажми микрофон и ответь по-английски';
  else if(word)tip='Скажи «'+word.word+'» в предложении · '+g.completed+'/3';
  $('questLink').textContent=tip;
  $('gameEntry').textContent='Задания дня · '+g.completed+'/3';
}

function goTask(key){
  taskFocus=key;
  renderQuestLink(state.game);show('chat');
  if(key==='turns'||key==='words')$('text').focus();
}

function rewardLabel(reward){
  const extra=reward.bonus?' · Сундук дня открыт':reward.finished.length?' · '+decl(reward.finished.length,['задание','задания','заданий'])+' ✓':'';
  const link=node('button','+'+reward.gain+' XP'+extra,'xpGain');
  link.onclick=()=>show('quests');
  $('thread').append(link);
  return link
}

async function refreshGame(){
  if(!state||busy||document.hidden)return;
  try{
    const s=await api('state');
    if(!busy&&!buying){state.game=s.game;state.passport=s.passport;renderGame(s.game);renderPassport(s.passport)}
  }catch(e){notice(e.message)}
}
function setupGame(){
  $('rules').onclick=()=>$('guide').showModal();
  $('closeGuide').onclick=()=>$('guide').close();
  $('questLink').onclick=$('xpSummary').onclick=$('gameEntry').onclick=()=>show('quests');
  $('playToday').onclick=()=>goTask(state.game.tasks.turns.done&&!state.game.tasks.voices.done?'voices':'turns');
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)refreshGame()});
}
