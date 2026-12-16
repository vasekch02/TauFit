'use strict';

const $ = id => document.getElementById(id);
const fieldValue = id => $(id).value.trim();
const checked = id => $(id).checked;
const token = document.querySelector('meta[name=tess-session]').content;
const names = {stars:'Hvězdy', targets:'Cíle a data', analysis:'Analýza pulsací', review:'Ruční revize', fit:'Orbitální fit', results:'Výsledky'};
const labels = {
  data:'Přehled stažených dat', inventory:'Dostupnost v archivu', analysis:'Přehled analýzy',
  candidates:'Schválené kadence a módy', orbits:'Souhrn orbit', errors:'Odložené fity',
  catalog:'Parametry z katalogů', catalog_test:'Katalogy pro omezený výběr',
  variability:'Charakteristiky módů (proměnnost)', variability_groups:'Charakteristiky hvězd (společné chování módů)'
};
const states = {running:'Běží', stopping:'Zastavuje se', done:'Hotovo', attention:'Ke kontrole', stopped:'Přerušeno', error:'Chyba'};
const orbitKinds = {fit:'Fit k posouzení', partial:'Neúplný výsledek', failed:'Fit odložen', error:'Chyba výstupu'};
const fieldNames = {
  data:'Stažená data a segmenty', analysis:'Výstup a run.json analýzy', pm:'Kořen existujících PM výsledků',
  review:'Uložená ruční revize', candidates:'Vlastní CSV kandidátů (nepovinné)', orbits:'Výchozí složka orbit'
};
const artifactNames = {
  'fit_result.json':'Stáhnout statistiky JSON', 'orbita.png':'Stáhnout PNG', 'shrnuti.txt':'Shrnutí TXT',
  'kontrola_modu.csv':'Kontrola módů CSV', 'kontrola_kadenci.csv':'Kontrola kadencí CSV',
  'alternativni_periody.csv':'Alternativní periody CSV', 'periodogram.csv':'Periodogram CSV',
  'rezidua.csv':'Rezidua CSV', 'pouzita_pm.csv':'Použitá PM CSV', 'vyrazena_pm.csv':'Vyřazená PM CSV'
};
const analysisNames = {pm_plot:'PM graf', fm_plot:'FM graf', track_plot:'TRACK graf',
  reference_plot:'Referenční graf', pm:'PM CSV', fm:'FM CSV', track:'TRACK CSV', nyquist:'Kontrola Nyquistu',
  variability_plot:'Proměnnost (komplexní rovina)'};
const cadenceSeconds = {'TESS 2 min':120, 'TESS 200 s':200, 'TESS 10 min':600, 'Kepler LC':1765.46, 'Kepler SC':58.85};
const blockDays = {'TESS 2 min':25, 'TESS 200 s':25, 'TESS 10 min':25, 'Kepler LC':85, 'Kepler SC':28};

let projects={}, pid='', projectState=null, view='targets', targetMode='single', targetDirty=false;
let jobs=[], jobId='', lastJobOut='', watcher=false, settingsId='', tableKey='', tableLoading=0;
let picker=null, currentGallery=null, galleryRows=[], orbitIndex=0, statsGeneration=0;
let analysisRows=[], analysisImageGeneration=0, stateGeneration=0, galleryGeneration=0, analysisGeneration=0;
let galleryUrl='', analysisUrl='', activeReview='', currentTableOptions={};
let desiredFitOut='', previousTargets='', outputPreferences={};
let starRows=[], starChecked=new Set(), starShown='', starGeneration=0, starPlotUrl='', starGroups=[];
const fileHeaders = {'X-Tess-Session':token};
const urlFor = (path, params={}) => path + '?' + new URLSearchParams(Object.entries(params).filter(([,v])=>v!==undefined && v!==null));
const endpoint = (path, params={}) => urlFor(path, {id:pid, ...params});
// Windows paths use "\\", Linux/macOS "/"; keep whichever the base path already uses.
const sepOf = base => (base.includes('\\') && !base.includes('/')) ? '\\' : (projectState?.sep && !base.includes('/') ? projectState.sep : '/');
const pathJoin = (base, child) => {
  const sep=sepOf(base);
  return base.replace(/[\\/]+$/,'') + sep + child.split('/').join(sep);
};
const normPath = p => p.replace(/[\\/]+$/,'');
const human = (v, digits=6) => v == null || v === '' || !Number.isFinite(Number(v)) ? '—' :
  Number(v).toLocaleString('cs-CZ',{maximumSignificantDigits:digits});
const isActive = j => j && ['running','stopping'].includes(j.status);
const safeBrowserURL = url => /^http:\/\/127\.0\.0\.1:[1-9]\d{0,4}\/$/.test(url);

function el(tag, text, cls) {
  const x = document.createElement(tag);
  if(text !== undefined) x.textContent = text;
  if(cls) x.className = cls;
  return x;
}
function option(parent, val, text) {
  const x=el('option',text);
  x.value=val;
  parent.append(x);
}
function button(text, fn, cls='tiny outline') {
  const x=el('button',text,cls);
  x.type='button';
  x.addEventListener('click', fn);
  return x;
}
function preferences(getKey, setVal) {
  try {
    if(setVal === undefined) return localStorage.getItem('taufit:' + getKey);
    localStorage.setItem('taufit:' + getKey,setVal);
  } catch (_) {}
  return null;
}
async function request(path, body) {
  const opt = {headers:{...fileHeaders}};
  if(body!==undefined) {
    opt.method='POST';
    opt.headers['Content-Type']='application/json';
    opt.body=JSON.stringify(body);
  }
  let resp;
  try { resp=await fetch(path,opt); }
  catch(e) {
    // Program za oknem neběží (byl ukončen nebo spadl): srozumitelná zpráva místo „Failed to fetch“.
    throw new Error('Spojení s TauFitem se přerušilo – program pravděpodobně už neběží. Zavři toto okno a spusť TauFit znovu z ikony. Rozpracované výpočty zůstaly uložené.');
  }
  if(!resp.ok) {
    let details;
    try { details=(await resp.json()).error; } catch (_) {}
    throw new Error(details || ('Požadavek selhal (' + resp.status + ').'));
  }
  return resp;
}
async function api(path, body) { return (await request(path,body)).json(); }
function say(text, error=false) {
  $('alert').hidden=!text;
  $('alert').textContent=text || '';
  $('alert').className=error?'notice warn':'notice';
}
function error(err) { say(err.message || String(err),true); }
function guard(fn) {return async (...args)=>{try {await fn(...args);} catch(e) {error(e);}};}
function smallError(id,e) {$(id).hidden=!e;$(id).textContent=e?.message||String(e||'');}
function updateOption(id, val, enabled) {
  const o = [...$(id).options].find(x=>x.value===val);
  if(o) o.disabled=!enabled;
}

function tabs(which) {
  view=which;
  for(const [key,name] of Object.entries(names)) {
    $('view-'+key).hidden=key!==which;
    const nav=document.querySelector('[data-view="'+key+'"]');
    if(key===which) nav.setAttribute('aria-current','page');
    else nav.removeAttribute('aria-current');
  }
  $('breadcrumbs').textContent=(projects[pid]?.name||'Pracovní prostor')+' / '+names[which];
  if(which==='stars') loadStars().catch(error);
  if(which==='results') loadRuns().then(()=>{ if(!currentGallery && fieldValue('resultDir')) loadGallery(false).catch(error); }).catch(error);
  window.scrollTo({top:0});
}
function renderProjects() {
  $('project').replaceChildren();
  for(const [key,p] of Object.entries(projects)) option($('project'),key,p.name);
  $('project').value=pid;
}
function setMode(mode) {
  targetMode=mode;
  $('typeSingle').setAttribute('aria-pressed',mode==='single');
  $('typeTxt').setAttribute('aria-pressed',mode==='txt');
  $('singleBox').hidden=mode!=='single';
  $('txtBox').hidden=mode!=='txt';
}
function hydrateSelection() {
  const ids=projects[pid]?.targets || [];
  setMode(ids.length>1 ? 'txt' : 'single');
  $('singleTic').value=ids.length===1 ? ids[0] : '';
  $('txtText').value=ids.length>1 ? ids.join('\n') : '';
  $('txtFile').value='';
  targetDirty=false;
  previousTargets=ids.join(',');
  updateScope();
}
function updateScope() {
  const ids=projects[pid]?.targets || [];
  $('scope').textContent=ids.length===1?'TIC '+ids[0]:ids.length>1?human(ids.length)+' TIC':'Celý projekt';
  $('selectionInfo').textContent=ids.length===1 ? 'Používáš TIC '+ids[0]+'.'
    : ids.length>1 ? 'Vybráno '+human(ids.length)+' TIC: '+ids.slice(0,5).join(', ')+(ids.length>5?'…':'')+'.'
    : 'Pro nový běh zadej TIC nebo TXT. U existujících dat můžeš rovnou otevřít ruční revizi.';
  if(targetDirty) $('selectionInfo').textContent += ' Upravený vstup ještě nebyl použit.';
}
function useFormat(project) {
  $('downloadFormat').value=projectState?.format_hint||((pid==='jih'||pid==='sever'||project?.ls_engine==='legacy')?'legacy':'compact');
}
function refreshFitFields(resetOutput=false) {
  const p=projects[pid];
  if(!p) return;
  const ids=p.targets||[], fromScope=fieldValue('fitPmSource')==='scoped';
  const single=fieldValue('fitSource')==='single';
  const filt=cadences('fit').length>0;
  $('fitSingle').hidden=!single;
  $('fitModes').disabled=fieldValue('fitCombine')==='joint';
  if(ids.length===1&&(!fieldValue('fitTic')||resetOutput)) $('fitTic').value=ids[0];
  const base=(ids.length ? projectState?.analysis_used : p.pm) || p.pm;
  let suggested=p.orbits;
  const joint=fieldValue('fitCombine')==='joint';
  if(joint && !p.orbits.endsWith('_spolecne')) suggested=p.orbits+'_spolecne';
  if(!joint && p.orbits.endsWith('_spolecne')) suggested=p.orbits.replace(/_spolecne$/,'');
  if(ids.length || single || filt) {
    const suffix=single && !ids.length && /^\d+$/.test(fieldValue('fitTic')) ? '_TIC_'+fieldValue('fitTic') : '';
    suggested=pathJoin(base, 'orbitalni_fity_'+(fromScope?'aktivni_':'vybrane_')+
      (fieldValue('fitCombine')==='joint'?'spolecne':'zvlast')+suffix);
  }
  if(resetOutput || !fieldValue('fitOut') || fieldValue('fitOut')===desiredFitOut) $('fitOut').value=suggested;
  desiredFitOut=suggested;
  $('fitHint').textContent=single?'Použij jen pro ověření konkrétního TIC. Vynechané módy se berou podle filtrů fitteru.'
    : 'Seznam pro fit: '+(fromScope ? pathJoin(base,'PM_grafy/revize/kandidati_pro_fit.csv') : (projectState?.candidate_path||p.candidates||pathJoin(p.review,'kandidati_pro_fit.csv')));
}
function refreshReviewFields(preferDefault=false) {
  if(!projects[pid]) return;
  const p=projects[pid], isScoped=fieldValue('reviewSource')==='scoped';
  if(preferDefault) $('reviewScope').value=(isScoped?projectState?.scoped_review_union:projectState?.review_is_union)?'extend':'regular';
  if(isScoped && ['extend','cadences'].includes(fieldValue('reviewScope')) && !projectState?.scoped_review_union) $('reviewScope').value='regular';
  $('unionBox').hidden=fieldValue('reviewScope')!=='union';
  $('reviewStyle').disabled=fieldValue('reviewScope')!=='regular';
  if($('reviewStyle').disabled) $('reviewStyle').value='manual';
  $('reviewPath').textContent='Rozhodnutí: '+(isScoped && projectState ? pathJoin(projectState.analysis_used,'PM_grafy/revize') : p.review);
}

async function refreshState(reset=false) {
  const g=++stateGeneration, id=pid;
  const d=await api(endpoint('/api/state'));
  if(g!==stateGeneration || id!==pid) return;
  projectState=d;
  const p=d.paths;
  projects[pid]=p;
  document.body.classList.toggle('library',!!d.library);
  $('settingsRoot').textContent=p.data;
  $('dataPath').textContent=p.data+(d.storage?.data==='missing_drive'?' (disk není připojený)':d.data_exists?'':' (složka zatím chybí)');
  const offline=Object.entries(d.storage||{}).filter(([,v])=>v==='missing_drive').map(([k])=>k);
  if(offline.length) say('Disk s daty projektu není připojený ('+offline.map(k=>p[k]).join(', ')+'). Připoj ho, nebo změň cesty v Nastavení projektu.',true);
  $('analysisPath').textContent=d.analysis_used;
  $('diskSpace').textContent=d.disk ? human(d.disk.free/(1024**3),4)+' GiB' : '—';
  $('diskSpace').title=d.disk?.at||'';
  $('studyPath').textContent=d.manifest_error || d.analysis_used;
  $('manifestBadge').textContent=d.manifest ? 'Běh: '+(d.manifest.state||'uložený') : 'Nový výstup';
  $('manifestBadge').className='pill'+(d.manifest_error?' warn':'');
  if(reset) {
    hydrateSelection();
    useFormat(p);
    for(const key of ['reviewSource','fitPmSource','analysisOutputSource']) $(key).value=(key==='analysisOutputSource'?d.scoped_analysis_exists:d.scoped_pm_exists)?'scoped':'project';
    $('fitCombine').value=(d.library||p.orbits.includes('spolecne'))?'joint':'separate';   // knihovna: jako vypracované společné fity
    $('fitSource').value='selection';
    $('fitTic').value=(p.targets||[]).length===1?p.targets[0]:'';
    const results=d.fit_ready_dirs||[];
    const scoped=results.find(f=>f.startsWith(normPath(d.analysis_used)+sepOf(d.analysis_used)) && (p.targets||[]).length);
    $('resultDir').value=scoped||outputPreferences[pid]||p.orbits;
    $('orbitQuery').value='';$('scanQuery').value='';
  }
  for(const key of ['reviewSource','fitPmSource','analysisOutputSource']) {
    const available=key==='analysisOutputSource'?d.scoped_analysis_exists:d.scoped_pm_exists;
    updateOption(key,'scoped',available);
    if(!available) $(key).value='project';
  }
  const resultDirs=Array.from(new Set([...(d.orbit_dirs||[]),fieldValue('resultDir'),lastJobOut].filter(Boolean)));
  $('resultDirs').replaceChildren();
  for(const folder of resultDirs) option($('resultDirs'),folder,folder);
  refreshFitFields(reset);
  refreshReviewFields(reset);
}
async function switchProject(id) {
  pid=id;
  preferences('project',id);
  say('');
  renderProjects();
  projectState=null;jobId='';lastJobOut='';jobs=[];currentGallery=null;
  statsGeneration++;galleryGeneration++;analysisGeneration++;analysisImageGeneration++;
  $('galleryPanel').hidden=true;$('analysisOutputs').hidden=true;
  $('jobLog').textContent='Zatím neběží žádná úloha.';
  renderReview();
  starRows=[];starChecked=new Set();starShown='';$('starDetail').hidden=true;
  await refreshState(true);
  if(projectState?.library && view==='targets') view='stars';
  if(!projectState?.library && view==='stars') view='targets';
  tabs(view);
  await poll();
}
async function saveTargets(mode) {
  const text=mode==='single'?fieldValue('singleTic'):mode==='txt'?$('txtText').value:'';
  const r=await api('/api/targets',{id:pid,mode,text});
  projects[pid].targets=r.targets;
  if(r.targets.join(',')!==previousTargets) {
    currentGallery=null;$('galleryPanel').hidden=true;$('analysisOutputs').hidden=true;
    statsGeneration++;galleryGeneration++;analysisGeneration++;analysisImageGeneration++;
    await refreshState(true);
  } else hydrateSelection();
  say(mode==='all'?'Zobrazuješ celý projekt.':'Výběr uložen. Pokračuj stažením, analýzou nebo revizí.');
}
const cadences=key=>[...document.querySelectorAll('[data-cadences="'+key+'"] input:checked')].map(x=>x.value);

function actionOptions(kind) {
  if(['variability','pm_plots','orbit_plots'].includes(kind)) return {};
  if(kind==='complete') return {analysis:actionOptions('analysis_new'), fit:actionOptions('fit'), auto_review:checked('completeAuto')};
  if(kind==='import') return {source:fieldValue('importSource'), variability:checked('importVariability'), link:checked('importLink'), orbits:fieldValue('importOrbits')};
  if(kind==='auto') {
    return {download:actionOptions('download'), analysis:actionOptions('analysis_new'),
            joint:checked('autoJoint'), no_drift:checked('autoNoDrift')};
  }
  if(['download','inventory'].includes(kind)) {
    return {mission:fieldValue('mission'), kepler_cadence:fieldValue('keplerCadence'), segment_by:fieldValue('segmentBy'),
            lc_target:fieldValue('lcTarget'), lc_min:fieldValue('lcMin'), lc_max:fieldValue('lcMax'),
            sc_target:fieldValue('scTarget'), sc_min:fieldValue('scMin'), sc_max:fieldValue('scMax'),
            points_target:fieldValue('pointsTarget'), points_min:fieldValue('pointsMin'), points_max:fieldValue('pointsMax'),
            cadence_mode:fieldValue('downloadCadence'), format:fieldValue('downloadFormat'), limit:fieldValue('downloadLimit'),
            segment_days:fieldValue('segmentDays'), min_days:fieldValue('minDays'), max_days:fieldValue('maxDays'),
            coverage:fieldValue('coverage'), gap_days:fieldValue('gapDays'), refresh_archive:checked('refreshArchive'), keep_fits:checked('keepFits')};
  }
  if(kind.startsWith('analysis_')) {
    return {modes:[['pm','modePm'],['fm','modeFm'],['track','modeTrack']].filter(([,k])=>checked(k)).map(([m])=>m),
      cadences:cadences('analysis'), plot_level:fieldValue('plotLevel'), nfreq:fieldValue('nfreq'), workers:fieldValue('workers'),
      group_limit:fieldValue('groupLimit'), limit:fieldValue('segmentLimit'), in_tic:checked('inTic'),
      nyquist:fieldValue('nyquistMode'), nyquist_fmax:fieldValue('nyquistFmax')};
  }
  if(kind==='review') return {scope:fieldValue('reviewScope'),style:fieldValue('reviewStyle'),lists:fieldValue('unionLists'),active:fieldValue('reviewSource')==='scoped'};
  if(kind==='fit' || kind==='fit_list') return {source:fieldValue('fitSource'), active:fieldValue('fitPmSource')==='scoped',
      out:fieldValue('fitOut'), tic:fieldValue('fitTic'), fit_modes:fieldValue('fitModes'), cadences:cadences('fit'),
      joint:fieldValue('fitCombine')==='joint', period_min:fieldValue('periodMin'), period_max:fieldValue('periodMax'),
      period_guess:fieldValue('periodGuess'), primary_mass:fieldValue('primaryMass'), no_drift:checked('noDrift'), diagonal:checked('diagonal'),
      refit_all:checked('refitAll')};
  if(kind==='catalog') return {directory:fieldValue('resultDir'),masses:fieldValue('catalogMasses'),catalog_limit:fieldValue('catalogLimit'),gaia:checked('catalogGaia'),tic_mass:checked('ticMass')};
  if(kind==='gallery_export') return {directory:fieldValue('resultDir')};
  return {};
}
async function start(kind) {
  if(!pid) throw new Error('Nejdřív vyber projekt.');
  if(targetDirty) throw new Error('Vstup se změnil. Potvrď ho tlačítkem Použít tento výběr.');
  const o=actionOptions(kind);
  const ids=projects[pid].targets||[];
  if(!ids.length && ['download','inventory','auto'].includes(kind)) throw new Error('Nejdřív zadej TIC nebo načti TXT.');
  if(!ids.length && !(kind==='fit' && o.source==='single') && ['analysis_new','analysis_resume','reference_plots','fit','catalog','variability','pm_plots','orbit_plots','complete'].includes(kind)) {
    if(!window.confirm('Spustit tento krok pro celý projekt '+projects[pid].name+'?')) return;
    o.all_confirmed=true;
  }
  const j=await api('/api/start',{id:pid,kind,options:o});
  jobId=j.id;
  say(kind==='review'?'Načítám ruční revizi…':'Úloha byla spuštěna.');
  showActivity(kind!=='review');
  renderJob(j);
  await poll();
}

function showActivity(visible) {
  $('activity').hidden=!visible;
  $('activityToggle').setAttribute('aria-expanded',visible);
  if(visible && view!=='review') $('activity').scrollIntoView({block:'nearest'});
}
function listJobs() {
  $('jobSelect').replaceChildren();
  if(!jobs.length) option($('jobSelect'),'','Žádná úloha');
  for(const j of jobs) option($('jobSelect'),j.id,j.title+' · '+(projects[j.project]?.name||j.project)+' · '+states[j.status]);
  if(!jobs.some(j=>j.id===jobId)) jobId=jobs[0]?.id||'';
  $('jobSelect').value=jobId;
}
function renderJob(j) {
  const state=states[j.status]||j.status;
  $('jobState').textContent=state+(j.age>=0?' · '+human(j.age,5)+' s':'');
  $('jobState').className='pill'+(j.status==='error'?' error':j.status==='attention'?' warn':'');
  $('stopJob').hidden=!isActive(j);
  $('stopJob').disabled=j.status==='stopping';
  const log=$('jobLog'), near=log.scrollHeight-log.scrollTop-log.clientHeight<45;
  const lines=(j.log||[]).join('\n')||'Čekám na první výpis…';
  if(log.textContent!==lines) {log.textContent=lines; if(near || isActive(j)) log.scrollTop=log.scrollHeight;}
  $('jobSummary').hidden=!j.progress;
  $('jobSummary').textContent=j.progress||'';
  $('jobCommand').textContent=j.command||'';
  const match=/(?:Zpracováno |Hotové úlohy: |Hotovo )(\d+)\s*\/\s*(\d+)/i.exec(j.progress||lines.split('\n').slice(-14).join('\n'));
  const progress=$('jobProgress');
  progress.hidden=!isActive(j) && !match;
  if(match && Number(match[2])>0) {progress.max=Number(match[2]);progress.value=Number(match[1]);}
  else {progress.removeAttribute('value');}
}
function renderReview() {
  const review=jobs.find(j=>j.project===pid && j.role==='review' && isActive(j));
  $('reviewStop').hidden=!review;
  $('reviewStop').disabled=review?.status==='stopping';
  const next=review && safeBrowserURL(review.address||'')?review.address:'';
  if(next!==activeReview) {
    activeReview=next;
    $('reviewFrame').hidden=!next;
    if(next) $('reviewFrame').src=next;
    else {$('reviewFrame').src='about:blank';$('reviewFrame').removeAttribute('src');}
    $('openReviewTab').hidden=!next || !!nativeApi();
    if(next) $('openReviewTab').href=next;
    else $('openReviewTab').removeAttribute('href');
    if(next && view==='review') say('');
  }
}
const seenDone=new Set();
async function poll() {
  if(watcher || !pid) return;
  watcher=true;
  const requestPid=pid;
  try {
    const list=await api(endpoint('/api/jobs'));
    if(pid!==requestPid) return;
    jobs=list;listJobs();renderReview();
    if(jobId) {
      const current=await api(urlFor('/api/job',{job:jobId}));
      if(pid!==requestPid) return;
      renderJob(current);
    }
    for(const j of jobs) {
      if(j.project!==pid || isActive(j) || seenDone.has(j.id)) continue;
      seenDone.add(j.id);
      if(j.role==='review' && j.status==='error') {
        say('Ruční revize se neotevřela. Podrobnost je v průběhu úloh.',true);showActivity(true);
      } else if(j.status==='error') say(j.title+': úloha skončila chybou. Podrobnost je v průběhu.',true);
      else if(projectState?.library && ['done','attention','stopped'].includes(j.status) && j.role!=='review') {
        const messages={auto:'Automatický režim je hotový. Výsledky najdeš u jednotlivých hvězd (klikni na hvězdu).',
          import:'Import je hotový. Starší výsledky jsou převzaté k jednotlivým hvězdám (klikni na hvězdu).',
          fit:'Orbitální fit je hotový. Orbitu najdeš v detailu hvězdy nebo na kartě Výsledky.',
          pm_plots:'Grafy PM jsou doplněné o okolí frekvencí. Najdeš je v detailu hvězdy (PM graf) i v ruční revizi.',
          complete:'Dopočítání je hotové. Co u hvězd ještě zbývá, ukazuje sloupec Další krok (filtr „Něco chybí nebo je zastaralé“).',
          orbit_plots:'Grafy orbit jsou překreslené s periodogramem ve frekvenci. Najdeš je v detailu hvězdy i na kartě Výsledky.'};
        if(j.kind==='fit') messages.fit='Orbitální fit nových kandidátů je hotový. Nové orbity najdeš v detailu hvězdy i na kartě Výsledky (Všechny hvězdy).';
        say(j.status==='stopped'?j.title+': přerušeno.':(messages[j.kind]||j.title+': '+states[j.status]+'.')+
            (j.status==='attention'?' Některé kroky skončily s upozorněním, projdi průběh.':''),j.status==='attention');
        if(['auto','import'].includes(j.kind) && j.status!=='stopped') tabs('stars');
        else if(view==='stars') loadStars().catch(error);
        if(starShown) showStar(starShown).catch(()=>{});
      }
      else if(j.kind==='auto' && ['done','attention'].includes(j.status) && j.output) {
        lastJobOut=j.output; outputPreferences[pid]=j.output; $('resultDir').value=j.output;
        const runs=await loadRuns(j.output).catch(()=>[]);
        if(runs?.some(r=>r.path===j.output)) {
          say('Automatický režim je hotový. Zobrazuji jeho výsledky.');
          tabs('results'); await loadGallery(false);
        } else say('Automatický režim skončil. Kandidáti na dvojhvězdu nebyli nalezeni nebo fit nevznikl; podrobnosti jsou v průběhu úloh.',true);
      }
      else if(j.kind==='fit'||j.kind==='demo') {
        if(j.status==='done'||j.status==='attention') {
          lastJobOut=j.output; outputPreferences[pid]=j.output; $('resultDir').value=j.output;
          say(j.title+(j.status==='done'?': výsledky jsou k dispozici na kartě Výsledky.':': některé případy vyžadují kontrolu.'),j.status==='attention');
          if(view==='results') await loadGallery(false);
        }
      } else if(j.role!=='review' && ['done','attention','stopped'].includes(j.status)) {
        say(j.title+': '+states[j.status]+'.',j.status==='attention');
      }
      if((j.kind==='analysis_new'||j.kind==='analysis_resume') && ['done','attention','stopped'].includes(j.status)) {
        await refreshState(false);
        if(projectState?.scoped_analysis_exists) $('analysisOutputSource').value='scoped';
        if(projectState?.scoped_pm_exists) {
          for(const field of ['reviewSource','fitPmSource','analysisOutputSource']) $(field).value='scoped';
          refreshReviewFields(true);refreshFitFields();
        }
      } else {
        await refreshState(false);
      }
    }
  } catch(e) {
    if (!$('activity').hidden && pid===requestPid) error(e);
  } finally { watcher=false; }
}
async function stopJob(id) {
  if(id) {await api('/api/stop',{job:id});await poll();}
}

function openSettings() {
  settingsId=pid;
  fillProjectForm(projects[pid]||{});
  if(!$('settings').open) $('settings').showModal();
}
function fillProjectForm(p) {
  $('settingsHeading').textContent=settingsId?'Nastavení projektu':'Nový projekt';
  $('projectName').value=p.name||'';
  for(const key of Object.keys(fieldNames)) $('s-'+key).value=p[key]||'';
  $('lsEngine').value=p.ls_engine||'auto';
  $('orbitEngine').value=p.orbit_engine||'compact';
  smallError('settingsError',null);
}
async function saveProject() {
  smallError('settingsError',null);
  try {
    const data={id:settingsId,name:fieldValue('projectName'),ls_engine:fieldValue('lsEngine'),orbit_engine:fieldValue('orbitEngine')};
    for(const key of Object.keys(fieldNames)) data[key]=fieldValue('s-'+key);
    const r=await api('/api/projects',data);
    projects=r.projects;$('settings').close();
    await switchProject(r.id);
  } catch(e) {smallError('settingsError',e);}
}
function pick(field,isFile) {
  picker={field,type:isFile?'file':'dir',location:null};
  $('pickerTitle').textContent=isFile?'Vybrat soubor':'Vybrat složku';
  $('pickerAccept').hidden=isFile;
  $('picker').showModal();
  browse(fieldValue(field)||projects[pid]?.data||'').catch(e=>smallError('pickerError',e));
}
async function browse(path) {
  smallError('pickerError',null);
  const requestPicker=picker;
  if(!picker) return;
  const d=await api(urlFor('/api/picker',{path,kind:picker.type}));
  if(picker!==requestPicker) return;
  picker.location=d;$('pickerPath').value=d.path;
  $('pickerDrives').replaceChildren(...(d.drives||[]).map(x=>button('💾 '+x,guard(()=>browse(x)))));
  $('pickerList').replaceChildren();
  for(const row of d.entries) {
    const text=(row.dir?'▸ ':'')+row.name;
    const child=d.path.replace(/[\\/]+$/,'')+(d.sep||'/')+row.name;
    $('pickerList').append(button(text,guard(()=>row.dir?browse(child):acceptPick(child))));
  }
  if(d.clipped) $('pickerList').append(el('p','Výpis je dlouhý. Cestu můžeš napsat přímo do pole nahoře.','muted'));
}
function acceptPick(path) {
  if(!picker) return;
  $(picker.field).value=path;
  if(picker.field==='resultDir') {
    currentGallery=null;$('galleryPanel').hidden=true;outputPreferences[pid]=path;
  }
  $('picker').close();picker=null;
}

function makeTable(columns, rows) {
  const wrap=el('div',undefined,'table-wrap');
  const table=el('table'), head=el('thead'), line=el('tr');
  for(const col of columns) {
    const th=el('th',col);th.scope='col';line.append(th);
  }
  head.append(line);table.append(head);
  const body=el('tbody');
  for(const row of rows) {
    const tr=el('tr');
    for(const col of columns) tr.append(el('td',row[col] ?? '—'));
    body.append(tr);
  }
  table.append(body);wrap.append(table);
  return wrap;
}
const nativeApi=()=>window.pywebview?.api;
function base64Of(blob) {
  return new Promise((ok,fail)=>{const r=new FileReader();r.onload=()=>ok(String(r.result).split(',')[1]||'');r.onerror=fail;r.readAsDataURL(blob);});
}
async function download(url, name) {
  const r=await request(url);
  const blob=await r.blob();
  if(nativeApi()?.save_file) {   // vlastní okno: běžné dialogové okno „Uložit jako“
    const saved=await nativeApi().save_file(name, await base64Of(blob));
    if(saved) say('Uloženo: '+saved);
    return;
  }
  const link=el('a');
  link.href=URL.createObjectURL(blob);link.download=name;
  document.body.append(link);link.click();link.remove();
  setTimeout(()=>URL.revokeObjectURL(link.href),30000);
}
function openTable(key) {
  tableKey=key;currentTableOptions={};
  if(['orbits','errors','catalog','catalog_test'].includes(key)) currentTableOptions.directory=fieldValue('resultDir');
  if(key==='candidates' && fieldValue('reviewSource')==='scoped') currentTableOptions.active='1';
  $('tableTitle').textContent=labels[key]||key;
  $('tableQuery').value='';$('tableData').replaceChildren();$('tableHint').textContent='Načítám…';
  if(!$('tableDialog').open) $('tableDialog').showModal();
  return refreshTable();
}
async function refreshTable() {
  const gen=++tableLoading;
  try {
    const d=await api(endpoint('/api/table',{key:tableKey,q:fieldValue('tableQuery'),...currentTableOptions}));
    if(gen!==tableLoading) return;
    $('tableHint').textContent=d.path+' · '+human(d.match)+' odpovídajících řádků'+(d.match>d.rows.length?' · prvních '+d.rows.length:'');
    $('tableData').replaceChildren(makeTable(d.columns,d.rows));
  } catch(e) {
    if(gen===tableLoading) {$('tableHint').textContent=e.message;$('tableData').replaceChildren();}
  }
}
function tableFilename(key) {
  return ({data:'prehled.csv',inventory:'prehled.csv',analysis:'prehled.csv',candidates:'kandidati_pro_fit.csv',
    orbits:'souhrn_orbit.csv',errors:'chyby.csv',catalog:'vlastnosti_kandidatu.csv',catalog_test:'vlastnosti_kandidatu_zkouska.csv',
    variability:'charakteristiky_modu.csv',variability_groups:'charakteristiky_skupin.csv'})[key]||'vysledky.csv';
}

async function loadAnalysis() {
  const generation=++analysisGeneration;
  $('analysisOutputs').hidden=false;
  const source=fieldValue('analysisOutputSource');
  $('analysisHint').textContent='Načítám…';
  $('analysisPlot').hidden=true;
  try {
    const d=await api(endpoint('/api/analysis-index',{source}));
    if(generation!==analysisGeneration) return;
    analysisRows=d;filterAnalysis();
  } catch(e) {
    if(generation===analysisGeneration) {$('analysisHint').textContent=e.message;analysisRows=[];filterAnalysis(false);}
  }
}
function filterAnalysis(updateText=true) {
  const q=fieldValue('scanQuery').replace(/^TIC[_ ]*/i,'');
  const old=fieldValue('analysisGroup'), s=$('analysisGroup');
  const groups=analysisRows.filter(g=>g.tic.includes(q));
  s.replaceChildren();
  for(const x of groups) option(s,x.id,x.tic+' / '+x.cadence);
  if(groups.some(g=>g.id===old)) s.value=old;
  if(updateText) $('analysisHint').textContent=groups.length ? groups.length+' dvojic TIC a kadence.' : 'Pro tento výběr zatím nejsou uložené výstupy.';
  showAnalysis();
}
function showAnalysis() {
  const x=analysisRows.find(g=>g.id===fieldValue('analysisGroup'));
  const bar=$('analysisFileActions');
  bar.replaceChildren();
  $('analysisPlot').hidden=true;
  if(!x) {analysisImageGeneration++;return;}
  const select=x.files.find(k=>k.endsWith('_plot'));
  for(const key of x.files) {
    const selectFile={source:fieldValue('analysisOutputSource'),group:x.id,file:key};
    const url=endpoint('/api/analysis-file',selectFile);
    bar.append(button(analysisNames[key]||key,guard(()=>key.endsWith('_plot')?
      setAnalysisImage(url):key==='nyquist'?showNyquist(url):download(url,key+'.csv'))));
  }
  if(select) setAnalysisImage(endpoint('/api/analysis-file',{source:fieldValue('analysisOutputSource'),group:x.id,file:select})).catch(error);
}
async function showNyquist(url) {
  const r=await (await request(url)).json();
  const statusNames={sub_nyquist:'skutečná (pod Nyquistem)',super_nyquist:'alias → skutečná nad Nyquistem',ambiguous:'nejednoznačné – zkontroluj',no_check:'bez aliasů v pásmu'};
  const rows=(r.modes||[]).map(m=>({'Mód':m.mode,'Nalezeno [d⁻¹]':human(m.observed_d_inv,9),'Skutečná [d⁻¹]':human(m.best_d_inv,9),
    'Stav':statusNames[m.status]||m.status,'Poměr 2./1. píku':m.second_to_best_power==null?'—':human(m.second_to_best_power,3)}));
  $('analysisHint').textContent='Nyquist '+human(r.nyquist_d_inv,6)+' d⁻¹ (krok '+human(r.cadence_s,7)+' s), prohledáno do '+human(r.fmax_d_inv,4)+
    ' d⁻¹. '+(r.applied?'Reference byla přepočtena se skutečnými frekvencemi.':'Reference nebyla měněna.')+(r.apply_error?' '+r.apply_error:'');
  $('analysisPlot').hidden=true;
  const old=document.getElementById('nyquistTable'); if(old) old.remove();
  const table=makeTable(Object.keys(rows[0]||{'Mód':''}),rows); table.id='nyquistTable';
  $('analysisHint').after(table);
}
async function setAnalysisImage(url) {
  const old=document.getElementById('nyquistTable'); if(old) old.remove();
  const gen=++analysisImageGeneration;
  const file=await (await request(url)).blob();
  if(gen!==analysisImageGeneration) return;
  if(analysisUrl) URL.revokeObjectURL(analysisUrl);
  analysisUrl=URL.createObjectURL(file);
  $('analysisPlot').src=analysisUrl;$('analysisPlot').hidden=false;
}

async function loadRuns(prefer) {
  if(!pid) return;
  const d=await api(endpoint('/api/runs',{id:pid}));
  const sel=$('resultRun');
  const when=t=>t?new Date(t*1000).toLocaleString('cs-CZ',{day:'numeric',month:'numeric',hour:'2-digit',minute:'2-digit'}):'';
  sel.replaceChildren(...(d.runs.length?d.runs.map(r=>{
    const o=document.createElement('option');o.value=r.path;
    o.textContent=r.label+' · '+r.fits+(r.fits===1?' fit':' fitů')+(r.modified?' · '+when(r.modified):'');
    return o;
  }):[Object.assign(document.createElement('option'),{value:'',textContent:'Zatím žádné výsledky orbit'})]));
  const want=prefer||fieldValue('resultDir');
  if(want && d.runs.some(r=>r.path===want)) sel.value=want;
  if(sel.value) $('resultDir').value=sel.value;
  $('resultRunHint').textContent=d.runs.length?'Nejnovější výsledky jsou nahoře.':'Výsledky se tu objeví po orbitálním fitu nebo automatickém režimu.';
  return d.runs;
}
async function openFolder(which) {
  const st=projectState||{};
  const path={data:st.paths?.data, project:st.paths?.data, analysis:st.analysis_used, results:fieldValue('resultDir')}[which];
  if(!path) throw new Error('Složka zatím neexistuje.');
  await api('/api/open',{id:pid,path});
}
async function loadGallery(explicit=true) {
  const gen=++galleryGeneration;
  const dir=fieldValue('resultDir');
  if(!dir) { if(explicit) throw new Error('Vyber složku s orbitami.'); return; }
  $('galleryPanel').hidden=false;
  $('galleryHint').textContent='Načítám přehled fitů…';
  $('orbitDetail').hidden=true;
  const rpid=pid;
  try {
    const d=await api(endpoint('/api/gallery',{directory:dir}));
    if(gen!==galleryGeneration || rpid!==pid) return;
    currentGallery=d;outputPreferences[pid]=dir;
    $('orbitScope').value=d.items.some(x=>x.current)?'current':'all';
    const cd=$('orbitCadence');
    cd.replaceChildren();option(cd,'','Všechny');
    for(const c of [...new Set(d.items.map(x=>x.cadence))].sort((a,b)=>a.localeCompare(b,'cs',{numeric:true}))) option(cd,c,c);
    orbitIndex=0;
    filterGallery(false);
    if(explicit) say('');
  } catch(e) {
    if(gen!==galleryGeneration) return;
    currentGallery=null;galleryRows=[];
    $('galleryHint').textContent=e.message;
    $('orbitSelect').replaceChildren();$('orbitPos').textContent='0 / 0';
    $('orbitPrev').disabled=$('orbitNext').disabled=true;
  }
}
function filterGallery(keep=true) {
  if(!currentGallery) return;
  const old=keep?galleryRows[orbitIndex]?.id:'';
  const query=fieldValue('orbitQuery').replace(/^TIC[_ ]*/i,'');
  const scope=fieldValue('orbitScope'), cad=fieldValue('orbitCadence');
  galleryRows=currentGallery.items.filter(r=>(!query||r.tic.includes(query))&&(!cad||r.cadence===cad)
    &&(scope==='all'||scope==='current'&&r.current||scope==='problems'&&r.kind!=='fit'));
  orbitIndex=Math.max(0,galleryRows.findIndex(r=>r.id===old));
  $('orbitSelect').replaceChildren();
  for(const [i,r] of galleryRows.entries()) option($('orbitSelect'),String(i),r.tic+' / '+r.cadence+' · '+(r.id.split('/').pop()||orbitKinds[r.kind]));
  $('galleryHint').textContent=currentGallery.directory+' · '+human(galleryRows.length)+' záznamů'+
    (currentGallery.issues?.length?' · '+currentGallery.issues.join(' | '):'');
  showOrbit().catch(error);
}
function fact(root,label,content) {
  const node=el('div',undefined,'fact');
  node.append(el('small',label),el('strong',content));
  root.append(node);
}
function param(p) {
  return p && p.value!=null ? human(p.value)+(p.sigma==null?'':' ± '+human(p.sigma,3)) : '—';
}
function artifactUrl(row,file,save=false) {
  return endpoint('/api/artifact',{directory:currentGallery.directory,fit:row.id,file,download:save?'1':undefined});
}
async function showOrbit() {
  const gen=++statsGeneration;
  const row=galleryRows[orbitIndex];
  $('orbitSelect').value=String(orbitIndex);
  $('orbitPrev').disabled=!row||orbitIndex===0;
  $('orbitNext').disabled=!row||orbitIndex===galleryRows.length-1;
  $('orbitPos').textContent=(row?orbitIndex+1:0)+' / '+galleryRows.length;
  $('orbitDetail').hidden=!row;
  $('orbitStats').hidden=true;$('orbitStats').replaceChildren();
  if(galleryUrl) {URL.revokeObjectURL(galleryUrl);galleryUrl='';}
  $('orbitFigure').hidden=true;$('orbitFigure').classList.remove('zoom');$('orbitPlot').removeAttribute('src');
  if(!row) return;
  $('orbitName').textContent=row.tic+' / '+row.cadence;
  $('orbitStatus').textContent=orbitKinds[row.kind]||row.kind;
  $('orbitStatus').className='pill'+(row.kind==='fit'?'':' warn');
  const facts=$('orbitFacts'), p=row.parameters||{};
  facts.replaceChildren();
  fact(facts,'Oběžná perioda [d]',param(p.P_orb_days));
  fact(facts,'Excentricita',param(p.e));
  fact(facts,'a₁ sin i / c [s]',param(p.a1_sini_c_s));
  fact(facts,'Redukované χ²',human(row.chi));
  fact(facts,'Segmenty',row.segments??'—');
  fact(facts,'Pulsace',Array.isArray(row.modes)?row.modes.join(', '):row.modes||'—');
  $('orbitError').textContent=row.error||'';$('orbitError').hidden=!row.error;
  $('notesList').replaceChildren(...(row.notes||[]).map(n=>el('li',n)));
  $('orbitNotes').hidden=!row.notes?.length;$('orbitNotes').open=false;
  const links=$('orbitLinks');links.replaceChildren();
  if(row.links.includes('fit_result.json')) links.append(button('Zobrazit statistiky',guard(()=>showStats(row,gen)),'outline'));
  if(row.image) links.append(button('Zvětšit graf',()=>{$('orbitFigure').classList.toggle('zoom');}));
  for(const name of row.links) links.append(button(artifactNames[name]||name,guard(()=>download(artifactUrl(row,name,true),name))));
  if(row.image) {
    try {
      const file=await (await request(artifactUrl(row,'orbita.png'))).blob();
      if(gen!==statsGeneration) return;
      galleryUrl=URL.createObjectURL(file);
      $('orbitPlot').src=galleryUrl;
      $('orbitFigure').hidden=false;
    } catch(e) {
      if(gen===statsGeneration) {$('orbitError').hidden=false;$('orbitError').textContent=e.message;}
    }
  }
}
async function showStats(row,gen) {
  const dst=$('orbitStats');dst.hidden=false;dst.replaceChildren(el('p','Načítám podrobnosti…','muted'));
  let p;
  try { p=await api(artifactUrl(row,'fit_result.json')); }
  catch(e) {if(gen===statsGeneration) dst.replaceChildren(el('p',e.message,'error'));return;}
  if(gen!==statsGeneration) return;
  dst.replaceChildren();
  dst.append(el('h3','Parametry a formální chyby'));
  const parameters = {...p.parameters,...p.derived};
  dst.append(makeTable(['Veličina','Hodnota','Chyba','Jednotka'],
    Object.entries(parameters).filter(([,v])=>v && typeof v==='object').map(([k,v])=>({
      'Veličina':k,'Hodnota':human(v.value),'Chyba':human(v.sigma,4),'Jednotka':v.unit || '—'}))));
  for(const [heading,key,columns] of [
    ['Kontrola jednotlivých módů','mode_checks',['mode','n_segments','scale_of_common_delay','reduced_chi2','status']],
    ['Příspěvky kadencí','cadence_checks',['cadence_s','used_measurements','used_segments','weighted_residual_rms_s']],
    ['Alternativní periody','alternatives',['P_orb_days','e','delta_chi2']]
  ]) {
    if(key==='alternatives' && Array.isArray(p[key]) && !p[key].length) {
      dst.append(el('h3',heading),el('p','Žádná konkurenční perioda: jiné periody v hledaném rozsahu vycházejí výrazně hůř, výsledek je jednoznačný.','muted'));
      continue;
    }
    if(!Array.isArray(p[key])||!p[key].length) continue;
    dst.append(el('h3',heading),makeTable(columns,p[key].map(r=>Object.fromEntries(columns.map(c=>[c,typeof r[c]==='number'?human(r[c]):(r[c]??'—')])))));
  }
  const diag=p.diagnostics||{}, keys=['cycles_covered','maximum_orbital_phase_gap','delta_BIC_null_minus_orbit','converged_starts'];
  const rows=keys.filter(k=>diag[k]!=null).map(k=>({'Ukazatel':k,'Hodnota':human(diag[k])}));
  if(rows.length) dst.append(el('h3','Diagnostika fitu'),makeTable(['Ukazatel','Hodnota'],rows));
  dst.append(el('p','Pro úplnou kovarianci, diagnostické příznaky a nastavení stáhni JSON.','muted fine'));
  dst.scrollIntoView({block:'nearest'});
}
function moveOrbit(step) {
  const next=orbitIndex+step;
  if(next>=0&&next<galleryRows.length) {orbitIndex=next;showOrbit().catch(error);}
}

for(const b of document.querySelectorAll('[data-view]')) b.addEventListener('click',()=>tabs(b.dataset.view));
for(const b of document.querySelectorAll('[data-run]')) b.addEventListener('click',guard(()=>start(b.dataset.run)));
for(const b of document.querySelectorAll('[data-table]')) b.addEventListener('click',guard(()=>openTable(b.dataset.table)));
for(const b of document.querySelectorAll('[data-pick]')) b.addEventListener('click',()=>pick(b.dataset.pick,!!b.dataset.file));
for(const b of document.querySelectorAll('[data-close]')) b.addEventListener('click',()=>$(b.dataset.close).close());
$('settingsOpen').onclick=$('editProject').onclick=openSettings;
for(const [key,label] of Object.entries(fieldNames)) {
  const field=el('label',label), pair=el('div',undefined,'field-pick'), input=el('input');
  input.id='s-'+key;input.placeholder='/absolutní/cesta';
  pair.append(input,button('Vybrat',()=>pick(input.id,key==='candidates')));
  field.append(pair);$('settingsPaths').append(field);
}
$('newProject').onclick=()=>{settingsId='';fillProjectForm({});};
$('fillPaths').onclick=()=>{
  const base=normPath(fieldValue('s-data'));
  if(!base) {smallError('settingsError','Nejdřív vyber složku dat.');return;}
  const pm=pathJoin(base,'analyza_usporna');
  $('s-analysis').value=$('s-pm').value=pm;
  $('s-review').value=pathJoin(pm,'PM_grafy/revize');
  $('s-orbits').value=pathJoin(pm,'orbitalni_fity_spolecne');
};
$('saveProject').onclick=saveProject;
$('project').onchange=guard(()=>switchProject(fieldValue('project')));
$('typeSingle').onclick=()=>setMode('single');
$('typeTxt').onclick=()=>setMode('txt');
for(const k of ['singleTic','txtText']) $(k).oninput=()=>{targetDirty=true;updateScope();};
$('singleTic').onkeydown=guard(async e=>{if(e.key==='Enter'){e.preventDefault();await saveTargets('single');}});
$('applyTargets').onclick=guard(()=>saveTargets(targetMode));
$('allTargets').onclick=guard(()=>saveTargets('all'));
$('txtFile').onchange=guard(async ()=>{
  const file=$('txtFile').files[0];
  if(!file) return;
  if(file.size>1024*1024) throw new Error('TXT soubor musí být menší než 1 MiB.');
  $('txtText').value=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
  targetDirty=true;updateScope();
  await saveTargets('txt');
});
$('pickerGo').onclick=guard(()=>browse(fieldValue('pickerPath')));
$('pickerPath').onkeydown=guard(e=>{if(e.key==='Enter')return browse(fieldValue('pickerPath'));});
$('pickerUp').onclick=guard(()=>picker?.location&&browse(picker.location.parent));
$('pickerHome').onclick=guard(()=>picker?.location&&browse(picker.location.home));
$('pickerAccept').onclick=()=>picker?.location&&acceptPick(picker.location.path);
$('tableQuery').oninput=()=>{clearTimeout(window.tessTableDelay);window.tessTableDelay=setTimeout(refreshTable,160);};
$('tableDownload').onclick=guard(()=>download(endpoint('/api/table-file',{key:tableKey,...currentTableOptions}),tableFilename(tableKey)));
$('activityToggle').onclick=()=>showActivity($('activity').hidden);
$('hideActivity').onclick=()=>showActivity(false);
$('jobSelect').onchange=()=>{jobId=fieldValue('jobSelect');poll();};
$('stopJob').onclick=guard(()=>stopJob(jobId));
$('reviewStop').onclick=guard(()=>stopJob(jobs.find(j=>j.role==='review'&&j.project===pid&&isActive(j))?.id));
$('reviewSource').onchange=()=>refreshReviewFields(true);
$('reviewScope').onchange=()=>refreshReviewFields(false);
for(const k of ['fitSource','fitPmSource','fitCombine','fitTic']) $(k).onchange=()=>refreshFitFields();
for(const el of document.querySelectorAll('[data-cadences=fit] input')) el.onchange=()=>refreshFitFields();
$('loadGallery').onclick=guard(()=>loadGallery());
$('resultRun').onchange=guard(()=>{ if(fieldValue('resultRun')) { $('resultDir').value=fieldValue('resultRun'); return loadGallery(); } });
for(const b of document.querySelectorAll('[data-open]')) b.addEventListener('click',guard(()=>openFolder(b.dataset.open)));
$('resultDir').onchange=()=>{currentGallery=null;$('galleryPanel').hidden=true;};
for(const k of ['orbitCadence','orbitScope']) $(k).onchange=()=>filterGallery();
$('orbitQuery').oninput=()=>filterGallery();
$('orbitSelect').onchange=()=>{orbitIndex=Number(fieldValue('orbitSelect'));showOrbit().catch(error);};
$('orbitPrev').onclick=()=>moveOrbit(-1);$('orbitNext').onclick=()=>moveOrbit(1);
$('openAnalysisOutputs').onclick=$('analysisOutputSource').onchange=$('reloadAnalysisOutputs').onclick=guard(loadAnalysis);
$('scanQuery').oninput=()=>filterAnalysis();
$('analysisGroup').onchange=showAnalysis;
window.addEventListener('keydown',e=>{
  if(view!=='results'||!currentGallery||e.altKey||e.ctrlKey||e.metaKey||e.target.matches?.('input,textarea,select,button')||document.querySelector('dialog[open]')) return;
  if(e.key==='ArrowLeft'||e.key==='ArrowRight') {e.preventDefault();moveOrbit(e.key==='ArrowLeft'?-1:1);}
});

// ---------- Knihovna hvězd ----------
const cadText=list=>list?list.split(' ').filter(Boolean).join(', '):'';
function nextStep(r) {
  const s=el('span',r.next_text||'—',r.next==='done'?'status-ok':r.next==='removed'?'status-none':'status-todo');
  if(r.issues) {s.append(el('span',' ⚠','error'));s.title=r.issues;}
  return s;
}
async function removeStars() {
  if(!pid) throw new Error('Nejdřív vyber projekt.');
  const tics=[...starChecked];
  if(!tics.length) throw new Error('Zaškrtni v seznamu hvězdy, které se mají z projektu odebrat.');
  if(!window.confirm('Odebrat z projektu '+human(tics.length)+(tics.length===1?' hvězdu':tics.length<5?' hvězdy':' hvězd')+
    '?\n\nSložky se přesunou do odebrane/ v projektu, nic se nemaže. Vrátit je jde tlačítkem „Vrátit odebrané“.')) return;
  const r=await api('/api/stars/remove',{id:pid,tics});
  starChecked.clear();
  if(starShown&&r.removed.includes(starShown)) {$('starDetail').hidden=true;starShown='';}
  const fresh=await api('/api/projects');
  if(fresh[pid]) {projects[pid]=fresh[pid];hydrateSelection();}
  say('Odebráno '+human(r.removed.length)+' hvězd. Jsou ve složce '+r.folder+'.');
  await loadStars(true);
}
async function restoreStars() {
  const r=await api('/api/stars/restore',{id:pid});
  say('Vráceno '+human(r.restored.length)+' hvězd.'+(r.skipped.length?' Nevráceno '+r.skipped.length+' (hvězda se stejným TIC už v projektu je): '+r.skipped.join(', '):''),!!r.skipped.length);
  await loadStars(true);
}
function starStatus(text, empty='—') {
  return el('span', text||empty, text?'status-ok':'status-none');
}
async function loadStars(force=false) {
  if(!projectState?.library) return;
  const gen=++starGeneration, rpid=pid;
  if(force) $('starCount').textContent='(načítám…)';
  const d=await api(endpoint('/api/stars',force?{refresh:'1'}:{}));
  if(gen!==starGeneration || rpid!==pid) return;
  starRows=d.stars||[];
  $('starsRestore').hidden=!d.removed_count;
  $('starsRestore').textContent='Vrátit odebrané ('+human(d.removed_count||0)+')';
  const known=new Set(starRows.map(r=>r.tic));
  starChecked=new Set([...starChecked].filter(t=>known.has(t)));
  renderStars();
}
function renderStars() {
  const q=fieldValue('starFilter').replace(/^TIC[_ ]*/i,''), kind=fieldValue('starKind');
  const has=(r,label)=>(r.review||'').includes(label);
  const keep={'':()=>true, candidate:r=>has(r,'kandidát'), candidate_new:r=>has(r,'kandidát')&&!r.orbits,
    orbit:r=>!!r.orbits, undecided:r=>!r.review||!/kandidát|bez změny|ke kontrole/.test(r.review),
    check:r=>has(r,'ke kontrole'), removed:r=>has(r,'bez změny')&&!has(r,'kandidát'),
    todo:r=>!['done','removed'].includes(r.next)||!!r.issues, stale:r=>/starší/.test(r.issues||''),
    next_review:r=>r.next==='review', next_fit:r=>r.next==='fit'}[kind]||(()=>true);
  const rows=starRows.filter(r=>(!q||r.tic.includes(q))&&keep(r));
  const box=$('starTable');
  $('starCount').textContent=starRows.length?'('+human(starRows.length)+')':'';
  if(!starRows.length) {
    box.replaceChildren(el('p','Projekt zatím nemá žádné hvězdy. Napiš TIC nahoře a zvol Stáhnout nebo Udělat vše automaticky, nebo importuj starší výsledky.','muted'));
    updateStarTarget();return;
  }
  const table=document.createElement('table'), head=document.createElement('tr');
  const all=document.createElement('input');all.type='checkbox';all.setAttribute('aria-label','Vybrat všechny zobrazené');
  all.checked=rows.length>0&&rows.every(r=>starChecked.has(r.tic));
  all.onchange=()=>{for(const r of rows) all.checked?starChecked.add(r.tic):starChecked.delete(r.tic);renderStars();};
  const th0=document.createElement('th');th0.append(all);head.append(th0);
  for(const h of ['Hvězda','Další krok','Data','Analýza','Proměnnost','Revize','Orbita','Archiv']) head.append(el('th',h));
  const thead=document.createElement('thead');thead.append(head);
  const body=document.createElement('tbody');
  for(const r of rows) {
    const tr=document.createElement('tr');
    if(r.tic===starShown) tr.className='active';
    const box1=document.createElement('input');box1.type='checkbox';box1.checked=starChecked.has(r.tic);
    box1.setAttribute('aria-label','Vybrat '+r.tic);
    box1.onclick=e=>e.stopPropagation();
    box1.onchange=()=>{box1.checked?starChecked.add(r.tic):starChecked.delete(r.tic);updateStarTarget();};
    const c0=document.createElement('td');c0.append(box1);tr.append(c0);
    const name=el('strong','TIC '+r.tic.slice(4));
    const cells=[r.offline?el('span',undefined):name, nextStep(r), starStatus(cadText(r.data)+(r.linked&&r.data?' (z disku)':'')),
      starStatus(cadText(r.analysis)+(r.imported?' (import)':'')),
      el('span',r.variability||'—',r.variability?'':'status-none'),
      el('span',r.review||'—',r.review?'':'status-none'),
      starStatus(r.orbits?(r.P_orb_days?'P = '+human(r.P_orb_days,4)+' d':r.orbits+' výsledek'):''),
      el('span',r.archived?String(r.archived):'—',r.archived?'':'status-none')];
    if(r.offline) {cells[0].append(name,el('span',' ⚠ disk nepřipojen','error fine'));cells[0].title='Data této hvězdy se čtou ze staršího projektu, který teď není dostupný. Připoj disk.';}
    for(const c of cells) {const td=document.createElement('td');td.append(c);tr.append(td);}
    tr.onclick=()=>showStar(r.tic).catch(error);
    body.append(tr);
  }
  table.append(thead,body);
  box.replaceChildren(table);
  updateStarTarget();
}
function typedStars() {
  return $('starInput').value.split(/[\n,;]+/).map(x=>x.trim()).filter(Boolean);
}
function updateStarTarget() {
  const n=starChecked.size, typed=typedStars().length;
  $('starTarget').textContent=n?'Akce proběhne pro '+human(n)+' zaškrtnut'+(n===1?'ou hvězdu':n<5?'é hvězdy':'ých hvězd')+'.'
    : typed?'Akce proběhne pro '+human(typed)+' napsan'+(typed===1?'ou hvězdu':typed<5?'é hvězdy':'ých hvězd')+'.'
    : 'Není nic zaškrtnuto ani napsáno: analýza a proměnnost proběhnou pro všechny hvězdy projektu.';
}
async function starAction(kind) {
  if(!pid) throw new Error('Nejdřív vyber projekt.');
  const ids=starChecked.size?[...starChecked].map(t=>t.slice(4)):typedStars();
  if(!ids.length && ['download','auto'].includes(kind))
    throw new Error('Napiš do pole TIC nebo KIC hvězd, které se mají stáhnout, nebo hvězdy zaškrtni v seznamu.');
  const r=await api('/api/targets',{id:pid,mode:ids.length?'txt':'all',text:ids.join('\n')});
  projects[pid].targets=r.targets;targetDirty=false;
  hydrateSelection();
  await refreshState(false);
  await start(kind);
  if(!starChecked.size) $('starInput').value='';
  updateStarTarget();
}
async function showStar(tic) {
  const gen=++starGeneration;
  const d=await api(endpoint('/api/star',{tic}));
  if(gen!==starGeneration) return;
  starShown=d.tic;
  for(const tr of $('starTable').querySelectorAll('tbody tr')) tr.classList.toggle('active',tr.querySelector('strong')?.textContent==='TIC '+d.tic.slice(4));
  $('starDetail').hidden=false;
  $('starTitle').textContent='TIC '+d.tic.slice(4);
  $('starSummary').textContent=(d.data.length?'Stažená data: '+d.data.join(', ')+'.':'Data zatím nejsou stažená.')+' Složka: '+d.folder;
  const row=starRows.find(r=>r.tic===d.tic);
  if(row?.next_text) $('starSummary').textContent+=' · Další krok: '+row.next_text+(row.issues?' ('+row.issues+')':'')+'.';
  $('starOpen').onclick=guard(()=>api('/api/open',{id:pid,path:d.folder}));
  starGroups=d.groups||[];
  const sel=$('starCadence');sel.replaceChildren();
  for(const g of starGroups) option(sel,g.id,g.cadence);
  $('starHint').textContent=starGroups.length?'':'Analýza pulsací zatím není hotová. Zaškrtni hvězdu a zvol Analyzovat.';
  showStarGroup();
  // proměnnost
  const v=$('starVariability');v.replaceChildren();
  if(d.variability.length) {
    v.append(el('h3','Proměnnost'));
    v.append(makeTable(['Kadence','Mód','Frekvence [d⁻¹]','Modulace amplitudy','Rozptyl zpoždění [s]','Popis'],
      d.variability.map(r=>({'Kadence':r.cadence,'Mód':r.mode,'Frekvence [d⁻¹]':human(r.frequency_d_inv,7),
        'Modulace amplitudy':human(r.amp_modulation_index,3),'Rozptyl zpoždění [s]':human(r.delay_rms_s,4),'Popis':r.labels||'—'}))));
  }
  // orbita
  const o=$('starOrbit');o.replaceChildren();
  if(!d.orbit) o.append(el('p','Orbitální fit zatím neproběhl. Pro kandidáty ho spustí Udělat vše automaticky, nebo ruční revize a karta Orbitální fit.','muted'));
  else {
    const gal=await api(endpoint('/api/gallery',{directory:d.orbit}));
    if(gen!==starGeneration) return;
    const items=gal.items.filter(x=>x.current).length?gal.items.filter(x=>x.current):gal.items;
    for(const row of items.slice(0,4)) {
      const card=el('div',undefined,'orbit-card'), facts=el('div',undefined,'facts'), p=row.parameters||{};
      card.append(el('strong',row.cadence+' · '+(orbitKinds[row.kind]||row.kind)));
      fact(facts,'Oběžná perioda [d]',param(p.P_orb_days));fact(facts,'Excentricita',param(p.e));
      fact(facts,'a₁ sin i / c [s]',param(p.a1_sini_c_s));fact(facts,'Redukované χ²',human(row.chi));
      card.append(facts);
      if(row.error) card.append(el('p',row.error,'error'));
      if(row.image) {
        const img=document.createElement('img');img.className='science-plot';img.alt='Orbita '+d.tic;
        request(endpoint('/api/artifact',{directory:gal.directory,fit:row.id,file:'orbita.png'})).then(r=>r.blob())
          .then(b=>{if(gen===starGeneration) img.src=URL.createObjectURL(b);}).catch(()=>img.remove());
        card.append(img);
      }
      o.append(card);
    }
    o.append(button('Otevřít ve Výsledcích',guard(async ()=>{
      $('resultDir').value=gal.directory;tabs('results');await loadRuns(gal.directory);await loadGallery(false);
    }),'outline'));
  }
  $('starArchive').hidden=!d.archive.length;
  $('starArchiveList').replaceChildren(...d.archive.map(a=>el('li',a.replace('/',' · '))));
  $('starDetail').scrollIntoView({behavior:'smooth',block:'start'});
}
function showStarGroup() {
  const g=starGroups.find(x=>x.id===fieldValue('starCadence'));
  const bar=$('starFiles');bar.replaceChildren();
  $('starPlot').hidden=true;
  if(!g) return;
  const url=key=>endpoint('/api/analysis-file',{source:'star',group:g.id,file:key});
  const order=['variability_plot','pm_plot','track_plot','fm_plot','reference_plot'];
  const plots=order.filter(k=>g.files.includes(k));
  const showPlot=async key=>{
    const gen=++analysisImageGeneration;
    const blob=await (await request(url(key))).blob();
    if(gen!==analysisImageGeneration) return;
    if(starPlotUrl) URL.revokeObjectURL(starPlotUrl);
    starPlotUrl=URL.createObjectURL(blob);$('starPlot').src=starPlotUrl;$('starPlot').hidden=false;
  };
  for(const key of g.files) {
    if(key==='nyquist') continue;
    bar.append(button(analysisNames[key]||key,guard(()=>key.endsWith('_plot')?showPlot(key):download(url(key),g.tic+'_'+g.cadence+'_'+key+'.csv'))));
  }
  if(plots.length) showPlot(plots.includes('pm_plot')?'pm_plot':plots[0]).catch(error);
}
for(const b of document.querySelectorAll('[data-staraction]')) b.addEventListener('click',guard(()=>starAction(b.dataset.staraction)));
$('starsReload').onclick=guard(()=>loadStars(true));
$('starsRemove').onclick=guard(removeStars);
$('starsRestore').onclick=guard(restoreStars);
$('starFilter').oninput=renderStars;
$('starKind').onchange=renderStars;
$('starInput').oninput=updateStarTarget;
$('starCadence').onchange=showStarGroup;
$('starClose').onclick=()=>{$('starDetail').hidden=true;starShown='';renderStars();};
$('starFile').onchange=guard(async ()=>{
  const file=$('starFile').files[0];
  if(!file) return;
  if(file.size>1024*1024) throw new Error('TXT soubor musí být menší než 1 MiB.');
  $('starInput').value=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
  $('starFile').value='';starChecked.clear();renderStars();
});
$('importOpen').onclick=()=>{smallError('importError',null);$('importDialog').showModal();};
$('importStart').onclick=async ()=>{
  smallError('importError',null);
  try {
    if(!fieldValue('importSource')) throw new Error('Vyber složku se staršími výsledky.');
    await start('import');
    $('importDialog').close();
  } catch(e) {smallError('importError',e);}
};

function refreshSegmentation() {
  const points=fieldValue('segmentBy')==='points';
  $('segDays').hidden=points;$('segPoints').hidden=!points;
  const n=Number(fieldValue('pointsTarget'));
  if(points && n>0) {
    const parts=Object.entries(cadenceSeconds).map(([name,sec])=>{
      const days=n*sec/86400;
      return name+' ≈ '+human(days,3)+' d'+(days>blockDays[name]?' (delší než souvislý blok dat – segment nevznikne)':'');
    });
    $('pointsHint').textContent='Stejný počet bodů znamená pro každou kadenci jinou délku: '+parts.join(' · ')+'.';
  }
}
function refreshMission() {
  const kepler=fieldValue('mission')!=='tess';
  $('keplerCadence').disabled=!kepler;
  $('downloadCadence').disabled=fieldValue('mission')==='kepler';
  updateOption('downloadFormat','legacy',!kepler);
  if(kepler) $('downloadFormat').value='compact';
}
async function createQuickProject() {
  smallError('welcomeError',null);
  try {
    const r=await api('/api/projects/quick',{name:fieldValue('welcomeName'),folder:fieldValue('welcomeFolder')});
    projects=r.projects;$('welcome').close();
    if(!pid) setInterval(poll,1600);
    await switchProject(r.id);
    say('Projekt je připravený. Zadej hvězdy a stáhni data.');
  } catch(e) {smallError('welcomeError',e);}
}
async function quitStudio() {
  if(!window.confirm('Ukončit TauFit? Otevřená karta přestane fungovat.')) return;
  try { await api('/api/quit',{}); }
  catch(e) {
    if(!/Běží výpočetní úloha/.test(e.message) || !window.confirm(e.message+' Přesto ukončit? Rozpracovaný stav se uloží.')) throw e;
    await api('/api/quit',{force:true});
  }
  quitting=true;
  document.body.replaceChildren(el('p','TauFit byl ukončen. Okno můžeš zavřít. Znovu ho spustíš z nabídky Start nebo zástupcem.','notice'));
  setTimeout(()=>nativeApi()?.quit ? nativeApi().quit() : window.close(),600);  // okno aplikace se zavře samo
}
let quitting=false;
// Zavření okna ukončí TauFit; běžící výpočet by se zastavil (stav se uloží), proto se zeptáme.
window.addEventListener('beforeunload',e=>{
  if(quitting || nativeApi() || !jobs.some(j=>isActive(j) && j.role!=='review')) return;
  e.preventDefault(); e.returnValue='';
});
$('segmentBy').onchange=refreshSegmentation;
$('pointsTarget').oninput=refreshSegmentation;
$('mission').onchange=refreshMission;
$('welcomeCreate').onclick=createQuickProject;
$('quickProject').onclick=()=>{$('settings').close();$('welcome').showModal();};
$('quitStudio').onclick=guard(quitStudio);
refreshSegmentation();refreshMission();

(async ()=>{
  try {
    projects=await api('/api/projects');
    const preferred=preferences('project');
    const first=preferred&&projects[preferred]?preferred:projects.sever?'sever':Object.keys(projects)[0];
    if(!first) {
      $('breadcrumbs').textContent='Začni vytvořením projektu';
      $('welcome').showModal();
      return;
    }
    await switchProject(first);
    setInterval(poll,1600);
  } catch(e) {error(e);}
})();
