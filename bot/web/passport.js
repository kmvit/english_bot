'use strict';
const passportIcons={
  plane:'M2 11l7-2 1-7h4l1 7 7 2v3l-7-1-1 6 3 2v1H7v-1l3-2-1-6-7 1z',
  crown:'M3 6l5 5 4-8 4 8 5-5-2 12H5zM6 21h12',
  shield:'M12 2l9 4v6c0 5-4 8-9 10-5-2-9-5-9-10V6zM8 12l3 3 5-6',
  tower:'M4 21h16M7 21V8h10v13M6 8l6-6 6 6M9 13a3 3 0 1 0 6 0 3 3 0 1 0-6 0M12 11v2h1M10 18h4',
  flame:'M12 2c2 6 8 8 8 13a8 7 0 1 1-16 0c0-3 1-5 4-7l1 4c3-3 3-6 3-10zm0 12q-6 7 0 7 6 0 0-7z'
};
let buying=false;
let bookPane=location.hash==='#shop'?'shop':location.hash==='#badges'?'badges':'stamps';
const coins=n=>decl(n,['монета','монеты','монет']);
const bookDate=day=>new Date(day+'T12:00:00').toLocaleDateString('ru-RU');
function choosePane(key){
  bookPane=key;
  document.querySelectorAll('[data-pane]').forEach(b=>{
    const selected=b.dataset.pane===key;
    b.setAttribute('aria-pressed',selected);
    $(b.dataset.pane).hidden=!selected;
  })
}
function openBook(key){
  show('passport');
  if(tab==='passport')choosePane(key)
}
function medal(b){
  const box=node('span','','medal '+b.icon+(b.day?' unlocked':''));
  icon(box,b.icon);return box
}
function coinTag(n){
  const c=node('span','','cash');
  c.append(node('span','','coinIcon'),node('b',n));return c
}
function inspect(b){
  $('itemTitle').textContent=b.title;
  $('itemArt').replaceChildren(medal(b));
  $('itemText').textContent=b.hint;
  $('purchaseNote').textContent=b.day?'Открыто '+bookDate(b.day)+' · +'+coins(b.coins):
    b.count+' из '+b.goal+' · Награда — '+coins(b.coins);
  const button=$('itemAction');
  button.disabled=false;
  button.textContent=b.day?'Понятно':{chat:'Перейти к разговору',stats:'Открыть прогресс',quests:'К заданиям',london:'Открыть Лондон'}[b.target];
  button.onclick=()=>{
    $('itemDialog').close();
    if(!b.day)show(b.target)
  };
  $('itemDialog').showModal()
}
function miniCover(key){
  const cover=node('span','','cover miniCover');
  cover.dataset.cover=key;
  cover.append(document.querySelector('#coverCard .emblem').cloneNode(true));
  return cover
}
function offer(item,title,price){
  const restore=item==='restore', afford=price<=state.passport.balance;
  $('itemTitle').textContent=title;
  $('itemArt').replaceChildren();
  if(!restore)$('itemArt').append(miniCover(item));
  $('itemText').textContent=(restore?'Пропущенный день отметим щитом. Опыт и бонусы за него не начисляются. ':'')+
    (price?'Стоимость — '+coins(price)+'. Баланс — '+coins(state.passport.balance)+'.':'Обложка уже в твоей коллекции.');
  $('purchaseNote').textContent=afford?'':'Не хватает ещё '+coins(price-state.passport.balance)+'.';
  const btn=$('itemAction');
  btn.textContent=!afford?'Как заработать':price?'Потратить '+coins(price):'Выбрать обложку';
  btn.disabled=false;
  btn.onclick=async()=>{
    if(!afford){$('itemDialog').close();choosePane('badges');return}
    if(buying)return;
    buying=true;btn.disabled=true;
    try{
      update(await api('shop',JSON.stringify({item})));
      $('itemDialog').close();
      choosePane(restore?'shop':'stamps');window.scrollTo(0,0)
    }catch(e){
      $('purchaseNote').textContent=e.message;
      await refresh().catch(()=>{})
    }finally{buying=false;btn.disabled=false}
  };
  $('itemDialog').showModal()
}
function renderPassport(p){
  $('wallet').hidden=false;
  $('balance').textContent=p.balance;
  $('wallet').setAttribute('aria-label','Паспорт · '+coins(p.balance));
  $('coverCard').dataset.cover=p.cover;
  $('traveller').textContent=state.name||state.firstName||'Путешественник';
  $('travelRank').textContent='Уровень '+state.game.level+'  ·  '+state.game.total+' XP';
  $('joinDate').textContent='В пути с '+new Date(p.since).toLocaleDateString('ru-RU');
  const earned=p.badges.filter(b=>b.day).length;
  $('passportSummary').textContent=coins(p.balance)+' · '+earned+' из '+p.badges.length+' наград';
  $('badgeSummary').textContent='Мои достижения · '+earned+' из '+p.badges.length;
  $('badgeCount').textContent=earned+' / '+p.badges.length;
  $('badgeList').replaceChildren();
  for(const b of p.badges){
    const button=node('button','','badgeTile');
    button.dataset.badge=b.key;button.onclick=()=>inspect(b);
    const text=node('div','');text.append(node('b',b.title),node('small',b.hint));
    const meta=node('span','','row');
    meta.append(node('small',b.day?'Получено':b.count+' / '+b.goal),coinTag('+'+b.coins));
    text.append(meta);
    if(!b.day){const bar=node('progress','');bar.max=b.goal;bar.value=b.count;bar.setAttribute('aria-label',b.hint);text.append(bar)}
    button.append(medal(b),text);$('badgeList').append(button)
  }
  const stops=p.stamps.filter(s=>s.day).length;
  $('chapterStars').textContent='★ '+p.stamps.reduce((n,s)=>n+s.stars,0)+' / 15';
  $('stampTicket').classList.toggle('inked',!!p.londonDay);
  $('stampDate').textContent=p.londonDay?bookDate(p.londonDay):'В пути';
  $('stampCount').textContent=p.londonDay?'Штамп получен!':'Миссии · '+stops+' из '+p.stamps.length;
  $('stampInfo').textContent=p.londonDay?'Все пять историй пройдены.':'Пройди все пять миссий, чтобы получить штамп.';
  $('stampLink').textContent=stops?'К карте Лондона →':'Начать с Хитроу →';
  $('stampRoute').replaceChildren();
  for(const stop of p.stamps){
    const row=node('div','','stampRow'+(stop.day?' marked':''));
    const mark=node('span','','cityMark');icon(mark,stop.key);
    const body=node('div','');body.append(node('b',stop.title),node('small',stop.day?bookDate(stop.day)+' · '+stars(stop.stars):'Ещё не пройдено'));
    row.append(mark,body,coinTag('+'+stop.coins));$('stampRoute').append(row)
  }
  $('coverList').replaceChildren();
  for(const cover of p.covers){
    const b=node('button','','coverChoice');
    b.dataset.item=cover.key;
    const info=node('span','');info.append(node('b',cover.name));
    const worn=p.cover===cover.key;
    info.append(cover.owned?node('small',worn?'✓ Выбрана':'Выбрать'):coinTag(cover.price));
    b.disabled=worn;b.onclick=()=>offer(cover.key,cover.name,cover.owned?0:cover.price);
    b.append(miniCover(cover.key),info);$('coverList').append(b)
  }
  $('restoreText').textContent=state.game.canRestore?'Ты вернулся после пропуска. Восстановить вчерашний день?':
    'Можно восстановить вчерашний пропуск, если ты занимался сегодня и позавчера.';
  $('restore').disabled=!state.game.canRestore;
  $('restore').textContent='Восстановить · '+coins(p.restoreCost);
  $('restore').onclick=()=>offer('restore','Восстановить серию',p.restoreCost);
  $('earningRules').textContent='Зарабатывай монеты за достижения, сундук дня и первое прохождение миссий. Монеты можно тратить только в игре.';
  $('walletInfo').textContent='На счету '+coins(p.balance)+'. '+(p.ledger.length?'Последние операции':'Первую награду принесёт ответ по-английски.');
  $('entries').replaceChildren();
  for(const item of p.ledger){
    const row=node('div','','row transaction'),text=node('div',item.title);
    text.append(node('small',bookDate(item.day)));row.append(text,coinTag((item.amount>0?'+':'')+item.amount));
    $('entries').append(row)
  }
  choosePane(bookPane)
}
function showPrize(before,after){
  const delta=after.balance-before.balance;
  if(delta<=0)return;
  const unlocked=after.badges.filter(b=>b.day&&!before.badges.find(x=>x.key===b.key)?.day);
  const stamp=after.londonDay&&!before.londonDay;
  const label=stamp?'Штамп Лондона':unlocked.length?unlocked.map(b=>b.title).join(' · '):'Монеты получены';
  const chip=node('button','','awardNotice');
  chip.append(node('b',label),coinTag('+'+delta));
  chip.onclick=()=>openBook(stamp?'stamps':unlocked.length?'badges':'shop');
  if(missionId&&currentScene().done)$('ending').prepend(chip);else $('thread').append(chip)
}
function setupPassport(){
  $('wallet').onclick=()=>tab==='passport'?$('walletDialog').showModal():openBook('stamps');
  $('transactions').onclick=()=>$('walletDialog').showModal();
  $('shopLink').onclick=()=>{$('walletDialog').close();choosePane('shop')};
  document.querySelectorAll('[data-close]').forEach(b=>b.onclick=()=>$(b.dataset.close).close());
  document.querySelectorAll('[data-pane]').forEach(b=>b.onclick=()=>choosePane(b.dataset.pane));
  document.querySelectorAll('[data-book]').forEach(b=>b.onclick=()=>openBook(b.dataset.book))
}
