const $=s=>document.querySelector(s);
async function api(url,body){
  const res=await fetch(url,{method:body==null?'GET':'POST',body,cache:'no-store'});
  if(!res.ok)throw Error(res.status===401?'Код недействителен или устарел.':'Не удалось выполнить запрос. Попробуй ещё раз.');
  return await res.json()
}
async function run(fn){
  $('#notice').textContent='';
  const buttons=document.querySelectorAll('button');buttons.forEach(b=>b.disabled=true);
  try{await fn()}catch(e){$('#notice').textContent=e.message}
  finally{buttons.forEach(b=>b.disabled=false)}
}
async function refresh(){
  const s=await api('/me');
  $('#plan').hidden=false;$('#login').hidden=true;$('#demo').hidden=!s.demo;
  $('#name').textContent=s.name;
  $('#access').textContent=s.until*1000>Date.now()?'Pro до '+new Date(s.until*1000).toLocaleString('ru'):'Бесплатных ответов осталось — '+s.left;
  $('#buy').textContent=(s.demo?'Проверить оплату · ':'Оплатить · ')+s.price+' ₽'
}
$('form').onsubmit=e=>{e.preventDefault();run(async()=>{await api('/login',$('input').value.trim());$('input').value='';await refresh()})};
$('#buy').onclick=()=>run(async()=>{const r=await api('/me/checkout','');location.assign(r.url)});
$('#refresh').onclick=()=>run(refresh);
$('#leave').onclick=()=>run(async()=>{await api('/logout','');location.replace('/')});
refresh().catch(()=>{});
