'use strict';
const DEFAULTS = { enabled:true, hideMode:'hide', showBadge:true, dock:'tab', blocklistMode:'blur', mangaMode:'blur', mangaVersions:true, mangaSignin:true, browserResolverEnabled:true, apiBase:'http://127.0.0.1:47734', pairingToken:'', extensionId:'', lastError:'', profiles:[] };
const $ = id => document.getElementById(id);
function state(text, kind){const el=$('connection');el.textContent=text;el.className='status'+(kind?' '+kind:'');}
async function load(){ const data=await browser.storage.local.get(DEFAULTS); $('enabled').checked=!!data.enabled;$('showBadge').checked=!!data.showBadge;$('browserResolverEnabled').checked=data.browserResolverEnabled!==false;$('hideMode').value=data.hideMode||'hide';$('dock').value=data.dock==='off'?'off':'tab';$('blocklistMode').value=['blur','hide','off'].includes(data.blocklistMode)?data.blocklistMode:'blur';$('mangaMode').value=['blur','hide','mark','off'].includes(data.mangaMode)?data.mangaMode:'blur';$('mangaVersions').checked=data.mangaVersions!==false;$('mangaSignin').checked=data.mangaSignin!==false;$('apiBase').value=data.apiBase||DEFAULTS.apiBase; state(data.pairingToken?'Сопряжение сохранено':'Требуется сопряжение',data.pairingToken?'':'bad'); if(data.lastError)$('out').textContent='Последняя ошибка: '+data.lastError; status(); }
async function save(){await browser.storage.local.set({enabled:$('enabled').checked,showBadge:$('showBadge').checked,browserResolverEnabled:$('browserResolverEnabled').checked,hideMode:$('hideMode').value,dock:$('dock').value,blocklistMode:$('blocklistMode').value,mangaMode:$('mangaMode').value,mangaVersions:$('mangaVersions').checked,mangaSignin:$('mangaSignin').checked,apiBase:$('apiBase').value.trim()||DEFAULTS.apiBase});$('out').textContent='Сохранено';}
async function send(type,extra={}){const r=await browser.runtime.sendMessage({type,...extra});if(!r||r.ok===false)throw new Error(r&&r.error||'request_failed');return r;}
async function status() {
  try {
    const {status: info} = await send('LB_STATUS');
    const version = info.app_version ? ` · ${info.app_version}` : '';
    const downloads = info.download_policy?.enabled;
    const policy = downloads === true ? ' · скачивание включено' :
                   downloads === false ? ' · скачивание выключено' : '';
    state(`Программа на связи${version}${policy}`, 'ok');
    const jobs = info.browser_import || {};
    const helper = info.external_browser?.connected ? 'на связи' : 'ожидает подключения';
    $('out').textContent = [
      `В очереди на импорт: ${Number(jobs.queued || 0)}`,
      `В работе: ${Number(jobs.active || 0)}`,
      `Помощник браузера: ${helper}`,
      `Профилей сайтов: ${Number(info.site_profiles?.count || 0)}`,
    ].join('\n');
  } catch (error) {
    const reason = String(error.message || error);
    state(reason.includes('pairing_required') ? 'Требуется сопряжение' : 'Нет связи с программой', 'bad');
    $('out').textContent = reason;
  }
}
function tagWord(n){n=Number(n||0);const a=n%10,b=n%100;return n+' '+(a===1&&b!==11?'тег':a>=2&&a<=4&&(b<12||b>14)?'тега':'тегов');}
function when(ms){if(!ms)return 'никогда';const d=new Date(ms);return d.toLocaleDateString()+' '+d.toLocaleTimeString().slice(0,5);}
async function offline(){try{const r=await send('LB_OFFLINE_STATUS');$('offline').textContent=`Офлайн-список: ${Number(r.index_count||0)} картинок, обновлён ${when(r.index_synced_at)} · в очереди: ${Number(r.queue||0)} · блоклист: ${tagWord(r.blocklist_count)}`;}catch(e){$('offline').textContent='Офлайн-список: '+String(e.message||e);}}
async function offlineSync(){try{const r=await send('LB_OFFLINE_SYNC');$('out').textContent=`Офлайн-список: ${Number(r.index_count||0)}; отправлено из очереди: ${Number(r.sent||0)}; блоклист: ${tagWord(r.blocklist_count)}`;}catch(e){$('out').textContent='Программа не отвечает — список и очередь обновятся, когда она запустится';}await offline();}
async function pair(){try{const code=$('pairCode').value.replace(/\D/g,'');const r=await send('LB_PAIR',{code,displayName:'Local Booru Companion'});$('pairCode').value='';$('out').textContent='Сопряжение выполнено: '+String(r.extension_id||'');await status();}catch(e){$('out').textContent='Сопряжение не выполнено: '+String(e.message||e);}}
async function unpair(){try{await send('LB_UNPAIR');}catch(e){}await browser.storage.local.set({pairingToken:'',extensionId:''});state('Требуется сопряжение','bad');$('out').textContent='Сопряжение отозвано';}
async function profiles(){try{const r=await send('LB_REFRESH_PROFILES');$('out').textContent='Профилей загружено: '+Number((r.profiles||[]).length);}catch(e){$('out').textContent=String(e.message||e);}}
async function permissions(){try{const tabs=await browser.tabs.query({active:true,currentWindow:true});const r=await send('LB_REQUEST_PERMISSIONS',{tab:tabs[0]||null});$('out').textContent=r.granted?'Разрешения выданы: '+Number((r.origins||[]).length):'Разрешения не выданы';}catch(e){$('out').textContent=String(e.message||e);}}
async function cookies() {
  const emptyMessage = 'Нет подходящих cookies для передачи.';
  try {
    const [tab] = await browser.tabs.query({active: true, currentWindow: true});
    const result = await send('LB_TRANSFER_COOKIES', {tab: tab || null});
    const count = Number(result.cookie_count);
    $('out').textContent = Number.isInteger(count) && count > 0
      ? `Программа получила cookies для ${String(result.domain || 'сайта')}: ${count}. Вход ещё не проверен.`
      : emptyMessage;
  } catch (error) {
    const reason = String(error.message || error);
    $('out').textContent = reason.includes('no_usable_cookies') ? emptyMessage : reason;
  }
}
// (0.10.0) the program's sites of manga: their sign-in goes to the program; a new address — allowed here (the browser asks)
let mangaOrigins=[];
function mangaOriginsLoad(){send('LB_MANGA_ORIGINS').then(r=>{mangaOrigins=r.origins||[];}).catch(()=>{});}
async function mangaPermissions(){if(!mangaOrigins.length){$('out').textContent='Программа не ответила — список сайтов манги пока неизвестен';mangaOriginsLoad();return;}try{const granted=await browser.permissions.request({origins:mangaOrigins});if(!granted){$('out').textContent='Разрешение не выдано';return;}const r=await send('LB_MANGA_SEND_ALL');$('out').textContent=`Сайты манги разрешены: ${Number(r.sites||0)}; вход передан программе: ${Number(r.sent||0)}`;}catch(e){$('out').textContent=String(e.message||e);}}
$('save').addEventListener('click',save);$('mangaPermissions').addEventListener('click',mangaPermissions);mangaOriginsLoad();$('status').addEventListener('click',status);$('pair').addEventListener('click',pair);$('unpair').addEventListener('click',unpair);$('profiles').addEventListener('click',profiles);$('permissions').addEventListener('click',permissions);$('cookies').addEventListener('click',cookies);$('offlineSync').addEventListener('click',offlineSync);load();offline();
