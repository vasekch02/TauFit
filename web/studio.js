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
const rateMarks = {dobry:'✓ ', kontrola:'? ', spatny:'✗ '};
const rateNames = {dobry:'dobrý', kontrola:'ke kontrole', spatny:'špatný'};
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

let projectEpoch=0, starListGeneration=0, runGeneration=0, sampleGeneration=0;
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
  if(which==='results' && resultPanel==='classes' && !classData) loadClasses().catch(error);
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
  const epoch=++projectEpoch;
  pid=id;
  visibleStars=[];selectAllStars=null;
  starGeneration++;starListGeneration++;runGeneration++;sampleGeneration++;tableLoading++;
  clearClasses();
  resetClassFilters();
  resultTab('gallery');
  for(const u of statUrls) URL.revokeObjectURL(u);
  statUrls=[];statFolder='';$('statBody').replaceChildren();$('statHint').textContent='';
  for(const u of sensUrls) URL.revokeObjectURL(u);
  sensUrls=[];sensFolder='';sensLoaded=false;$('sensBody').replaceChildren();$('sensHint').textContent='';$('sensBox').open=false;
  for(const u of [galleryUrl,analysisUrl,starPlotUrl]) if(u) URL.revokeObjectURL(u);
  galleryUrl=analysisUrl=starPlotUrl='';galleryRows=[];analysisRows=[];starGroups=[];
  $('starInput').value='';$('starFile').value='';$('starFilter').value='';$('starKind').value='';
  $('starTable').replaceChildren();$('starSelection').textContent='';$('starCount').textContent='';
  $('resultRun').replaceChildren();$('resultDir').value='';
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
  if(epoch!==projectEpoch) return;
  if(projectState?.library && view==='targets') view='stars';
  if(!projectState?.library && view==='stars') view='targets';
  tabs(view);
  await poll();
}
async function saveTargets(mode) {
  const epoch=projectEpoch;
  const text=mode==='single'?fieldValue('singleTic'):mode==='txt'?$('txtText').value:'';
  const r=await api('/api/targets',{id:pid,mode,text});
  if(epoch!==projectEpoch) return;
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
  if(['variability','pm_plots','orbit_plots','loo','mc','stats'].includes(kind)) return {};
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
async function start(kind, extra={}) {
  if(!pid) throw new Error('Nejdřív vyber projekt.');
  if(targetDirty) throw new Error('Vstup se změnil. Potvrď ho tlačítkem Použít tento výběr.');
  const o=Object.assign(actionOptions(kind),extra);
  const ids=projects[pid].targets||[];
  if(!ids.length && ['download','inventory','auto'].includes(kind)) throw new Error('Nejdřív zadej TIC nebo načti TXT.');
  if(!ids.length && !(kind==='fit' && o.source==='single') && ['analysis_new','analysis_resume','reference_plots','fit','catalog','variability','pm_plots','orbit_plots','complete'].includes(kind)) {
    if(!window.confirm('Spustit tento krok pro celý projekt '+projects[pid].name+'?')) return;
    o.all_confirmed=true;
  }
  const epoch=projectEpoch;
  const j=await api('/api/start',{id:pid,kind,options:o,expected_targets:ids});
  if(epoch!==projectEpoch) return;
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
          orbit_plots:'Grafy orbit jsou překreslené s periodogramem ve frekvenci. Najdeš je v detailu hvězdy i na kartě Výsledky.',
          stats:'Statistika vzorku je spočtená. Najdeš ji na kartě Výsledky → Statistika vzorku.',
          mc:'Monte Carlo kalibrace doběhla. Výsledek (FAP, odhad času) je v detailu hvězdy v klasifikaci a v prehled/kalibrace.',
          sensitivity:'Obecná simulace citlivosti doběhla. Výsledky jsou ve Výsledcích → Klasifikace dvojhvězd → Obecná citlivost metody (pilot jen odhadne čas).',
          loo:'Kontrola vynechání módu je hotová. Výsledek je v detailu hvězdy v klasifikaci a promítá se do návrhu třídy.'};
        if(j.kind==='fit') messages.fit='Orbitální fit nových kandidátů je hotový. Nové orbity najdeš v detailu hvězdy i na kartě Výsledky (Všechny hvězdy).';
        say(j.status==='stopped'?j.title+': přerušeno.':(messages[j.kind]||j.title+': '+states[j.status]+'.')+
            (j.status==='attention'?' Některé kroky skončily s upozorněním, projdi průběh.':''),j.status==='attention');
        if(['auto','import'].includes(j.kind) && j.status!=='stopped') tabs('stars');
        else if(view==='stars') loadStars().catch(error);
        if(starShown) showStar(starShown).catch(()=>{});
        if(classData) loadClasses().catch(error);
        if(j.kind==='stats') loadStats().catch(error);
        if(j.kind==='sensitivity') {$('sensBox').open=true;loadSensitivity().catch(error);}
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
  const gen=++runGeneration;
  const d=await api(endpoint('/api/runs',{id:pid}));
  if(gen!==runGeneration) return [];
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
  const path={data:st.paths?.data, project:st.paths?.data, analysis:st.analysis_used, results:fieldValue('resultDir'),
    classification:classData?.folder, statistics:statFolder, sensitivity:sensFolder}[which];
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
let keepIndex=null;
function rateCounts() {
  const rows=currentGallery?.items.filter(r=>r.rating_key&&r.current)||[];
  const n=v=>rows.filter(r=>r.rating===v).length;
  $('rateCounts').textContent=rows.length?'Aktuální fity: '+human(n('dobry'))+' dobrých · '+human(n('kontrola'))+' ke kontrole · '+
    human(n('spatny'))+' špatných · '+human(rows.filter(r=>!r.rating).length)+' neohodnocených':'';
}
async function rateOrbit(value) {
  const row=galleryRows[orbitIndex];
  if(!row?.rating_key) return;
  const epoch=projectEpoch, gallery=currentGallery;
  const note=fieldValue('rateNote');
  await api('/api/rating',{id:pid,key:row.rating_key,value,note});
  if(epoch!==projectEpoch || gallery!==currentGallery) return;
  clearClasses();
  for(const r of currentGallery.items) if(r.rating_key===row.rating_key) {r.rating=value;r.rating_note=value?note:'';}
  if(galleryRows[orbitIndex]!==row) return;
  const index=orbitIndex, stays=!fieldValue('orbitRating')||(fieldValue('orbitRating')==='none'?!value:fieldValue('orbitRating')===value);
  say(row.tic+' / '+row.cadence+': '+(value?'fit označen jako '+rateNames[value]:'hodnocení zrušeno')+'.');
  if(stays) {
    filterGallery(true);
    if($('rateAdvance').checked&&value) moveOrbit(1);
  } else {
    // fit z filtru vypadl → na jeho místo přijde další
    keepIndex=$('rateAdvance').checked?index:Math.max(0,index-1);
    filterGallery(false);keepIndex=null;
  }
}
function filterGallery(keep=true) {
  if(!currentGallery) return;
  const old=keep?galleryRows[orbitIndex]?.id:'';
  const query=fieldValue('orbitQuery').replace(/^TIC[_ ]*/i,'');
  const scope=fieldValue('orbitScope'), cad=fieldValue('orbitCadence'), rating=fieldValue('orbitRating');
  galleryRows=currentGallery.items.filter(r=>(!query||r.tic.includes(query))&&(!cad||r.cadence===cad)
    &&(scope==='all'||scope==='current'&&r.current||scope==='problems'&&r.kind!=='fit')
    &&(!rating||(rating==='none'?r.rating_key&&!r.rating:r.rating===rating)));
  orbitIndex=Math.max(0,galleryRows.findIndex(r=>r.id===old));
  if(keep===false&&typeof keepIndex==='number') orbitIndex=Math.min(keepIndex,Math.max(0,galleryRows.length-1));
  $('orbitSelect').replaceChildren();
  for(const [i,r] of galleryRows.entries()) option($('orbitSelect'),String(i),(rateMarks[r.rating]||'')+r.tic+' / '+r.cadence+' · '+(r.id.split('/').pop()||orbitKinds[r.kind]));
  rateCounts();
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
  $('ratingBar').hidden=!row.rating_key;
  for(const b of document.querySelectorAll('[data-rate]')) b.classList.toggle('chosen',!!b.dataset.rate&&b.dataset.rate===row.rating);
  $('rateNote').value=row.rating_note||'';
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
for(const k of ['orbitCadence','orbitScope','orbitRating']) $(k).onchange=()=>filterGallery();
for(const b of document.querySelectorAll('[data-rtab]')) b.addEventListener('click',()=>resultTab(b.dataset.rtab));
for(const k of ['classFilter','classQuality','classCadence','classManual','classWarn','classSort']) $(k).onchange=filterClasses;
$('classQuery').oninput=filterClasses;
$('classDiff').onclick=()=>{$('classWarn').value=fieldValue('classWarn')==='modediff'?'':'modediff';filterClasses();};
$('classReset').onclick=()=>{resetClassFilters();filterClasses();};
$('classPrev').onclick=()=>{classPage--;$('classTable').scrollTop=0;renderClasses();};
$('classNext').onclick=()=>{classPage++;$('classTable').scrollTop=0;renderClasses();};
$('classClose').onclick=()=>{hideClass();renderClasses();$('classTable').scrollIntoView({block:'nearest'});};
$('classErrors').onchange=guard(setErrorMode);
$('classReload').onclick=guard(()=>loadClasses(true));
$('classExport').onclick=guard(exportClasses);
$('classRules').onclick=guard(openRules);
$('verdictSave').onclick=guard(saveVerdict);
$('statReload').onclick=guard(loadStats);
$('sensPilot').onclick=guard(()=>startSensitivity(3));$('sensRun').onclick=guard(()=>startSensitivity(0));$('sensReload').onclick=guard(loadSensitivity);
$('sensBox').addEventListener('toggle',()=>{if($('sensBox').open&&!sensLoaded) loadSensitivity().catch(error);});
try { $('sensWorkers').value=String(Math.max(1,(navigator.hardwareConcurrency||2)-2)); } catch(e) {}
$('statRun').onclick=guard(()=>start('stats',{min_segments:Number(fieldValue('statMinSeg')),bootstrap:Number(fieldValue('statBoot')),seed:Number(fieldValue('statSeed'))}));
$('classLoo').onclick=guard(()=>startLoo(classShown?[classShown]:[]));
$('mcPilot').onclick=guard(()=>startMc(3));$('mcRun').onclick=guard(()=>startMc(0));
$('mcWorkers').value=String(Math.max(1,((typeof navigator!=='undefined'&&navigator.hardwareConcurrency)||2)-1));
$('classLooAll').onclick=guard(()=>startLoo(filteredClasses.filter(r=>r.proposal==='B').map(r=>r.tic)));
$('rulesSave').onclick=guard(()=>saveRules(false));$('rulesReset').onclick=guard(()=>saveRules(true));
for(const b of document.querySelectorAll('[data-rate]')) b.addEventListener('click',guard(async()=>{b.blur();await rateOrbit(b.dataset.rate);}));
$('rateNote').onkeydown=guard(async e=>{
  if(e.key!=='Enter') return;
  e.preventDefault();
  const row=galleryRows[orbitIndex];
  if(!row?.rating) throw new Error('Poznámka se uloží k hodnocení: nejdřív fit ohodnoť (1, 2 nebo 3).');
  const advance=$('rateAdvance').checked;$('rateAdvance').checked=false;
  try {await rateOrbit(row.rating);} finally {$('rateAdvance').checked=advance;}
  $('rateNote').blur();
});
$('orbitQuery').oninput=()=>filterGallery();
$('orbitSelect').onchange=()=>{orbitIndex=Number(fieldValue('orbitSelect'));showOrbit().catch(error);};
$('orbitPrev').onclick=()=>moveOrbit(-1);$('orbitNext').onclick=()=>moveOrbit(1);
$('openAnalysisOutputs').onclick=$('analysisOutputSource').onchange=$('reloadAnalysisOutputs').onclick=guard(loadAnalysis);
$('scanQuery').oninput=()=>filterAnalysis();
$('analysisGroup').onchange=showAnalysis;
window.addEventListener('keydown',e=>{
  if(view!=='results'||resultPanel!=='gallery'||$('galleryPanel').hidden||$('orbitDetail').hidden||!currentGallery||e.altKey||e.ctrlKey||e.metaKey||e.target.matches?.('input,textarea,select,button')||document.querySelector('dialog[open]')) return;
  if(e.key==='ArrowLeft'||e.key==='ArrowRight') {e.preventDefault();moveOrbit(e.key==='ArrowLeft'?-1:1);}
});
window.addEventListener('keydown',e=>{
  // hodnocení fitů klávesami 1/2/3/0 (i když je zaměřené tlačítko)
  if(view!=='results'||resultPanel!=='gallery'||$('galleryPanel').hidden||$('orbitDetail').hidden||!currentGallery||$('ratingBar').hidden||e.altKey||e.ctrlKey||e.metaKey||e.repeat
     ||e.target.matches?.('input,textarea,select')||document.querySelector('dialog[open]')) return;
  const value={'1':'dobry','2':'kontrola','3':'spatny','0':''}[e.key];
  if(value===undefined) return;
  e.preventDefault();
  guard(()=>rateOrbit(value))();
});

// ---------- Klasifikace dvojhvězd (karta Výsledky) ----------
let classData=null, classShown='', classGeneration=0, classUrl='';
let classPage=0, filteredClasses=[], classRecord=null;
const pageSize=150;
function hideClass() {
  classGeneration++;
  classShown='';classRecord=null;$('classDetail').hidden=true;
  if(classUrl) URL.revokeObjectURL(classUrl);
  classUrl='';$('classFigure').hidden=true;
}
function clearClasses() {
  hideClass();classData=null;filteredClasses=[];classPage=0;
  for(const key of ['classTable','classCounts','classHint','classAlt','classVersion','classProblems']) $(key).replaceChildren();
  $('classProblems').hidden=true;
  $('classPages').hidden=true;
  $('classErrors').disabled=true;$('classLooAll').disabled=true;$('classExport').disabled=true;
}
function resetClassFilters() {
  for(const id of ['classFilter','classQuery','classQuality','classCadence','classManual','classWarn','classSort']) $(id).value='';
}
function filterClasses() {
  classPage=0;
  $('classTable').scrollTop=0;
  renderClasses();
}
const classColors={A:'class-a',B:'class-b',C:'class-c',D:'class-d',E:'class-e',N:'class-n'};
let resultPanel='gallery';
function resultTab(which) {
  resultPanel=which;
  for(const b of document.querySelectorAll('[data-rtab]')) b.classList.toggle('chosen',b.dataset.rtab===which);
  for(const p of document.querySelectorAll('[data-rpanel]')) p.hidden=p.dataset.rpanel!==which;
  if(which==='classes'&&!classData) loadClasses().catch(error);
  if(which==='stats') loadStats().catch(error);
}
function classPill(cls,label) {
  return el('span',cls+(label?' · '+label:''),'pill class-pill '+(classColors[cls]||''));
}
async function loadClasses(force=false) {
  const previous=classShown, page=classPage;
  clearClasses();
  const gen=classGeneration;
  $('classHint').textContent='Vyhodnocuji hotové fity (jen čtení)…';
  let d;
  try { d=await api(endpoint('/api/classification',force?{refresh:1}:{})); }
  catch(e) {
    if(gen!==classGeneration) return;
    $('classHint').textContent='Načtení selhalo. Zkontroluj projekt a klikni na Obnovit.';
    throw e;
  }
  if(gen!==classGeneration) return;
  classData=d;classPage=page;$('classErrors').disabled=false;$('classExport').disabled=false;
  $('classVersion').textContent='pravidla '+d.rules_version+' · '+(d.error_mode||'surové chyby');
  const counts=$('classCounts');counts.replaceChildren();
  for(const [k,name] of Object.entries(d.classes)) {
    const card=button('',()=>{$('classFilter').value=fieldValue('classFilter')===k?'':k;filterClasses();},'count-button');
    card.dataset.cls=k;
    card.append(classPill(k),el('strong',human(d.counts[k]||0)),el('small',name));
    counts.append(card);
  }
  $('classErrors').value=d.rules.rescale_errors?'rescaled':'raw';
  const problems=d.problems||[];
  $('classProblems').hidden=!problems.length;
  if(problems.length) $('classProblems').replaceChildren(el('strong','Některé ruční záznamy nejdou úplně přečíst. '),
    el('span','Přehled je zobrazený bez nich; export a statistika se do opravy nespustí. '),
    (()=>{const u=el('ul');for(const p of problems.slice(0,8)) u.append(el('li',p));return u;})());
  const differ=d.rows.filter(r=>r.proposal_alt!==r.proposal).length;
  $('classAlt').textContent='Třídy platí pro '+(d.error_mode||'surové chyby')+'. Pro srovnání návrhy v druhém režimu ('+(d.alt_error_mode||'')+'): '+
    Object.keys(d.classes).filter(k=>d.proposals_alt?.[k]).map(k=>k+' '+human(d.proposals_alt[k])).join(' · ')+
    ' · návrh se liší u '+human(differ)+' hvězd (filtr Varování → „návrh závisí na režimu chyb“).';
  const sel=$('classFilter'), keep=sel.value;sel.replaceChildren();option(sel,'','Všechny');
  for(const [k,v] of Object.entries(d.classes)) option(sel,k,k+' – '+v);
  sel.value=keep;
  const cad=$('classCadence'), keepCad=cad.value;cad.replaceChildren();option(cad,'','Všechny');
  for(const c of [...new Set(d.rows.flatMap(r=>r.cadences))].sort((a,b)=>a.localeCompare(b,'cs',{numeric:true}))) option(cad,c,c);
  cad.value=keepCad;
  renderClasses();
  if(previous && filteredClasses.slice(classPage*pageSize,(classPage+1)*pageSize).some(r=>r.tic===previous)) await showClass(previous);
}
function renderClasses() {
  if(!classData) return;
  const q=fieldValue('classQuery').replace(/^TIC[_ ]*/i,''), cls=fieldValue('classFilter'), qual=fieldValue('classQuality'),
        cad=fieldValue('classCadence'), man=fieldValue('classManual'), warn=fieldValue('classWarn');
  const rows=classData.rows.filter(r=>(!q||r.tic.includes(q))&&(!cls||r.final===cls)&&(!qual||r.quality===qual)
    &&(!cad||r.cadences.includes(cad))
    &&(!man||man==='manual'&&r.manual||man==='differs'&&r.manual&&r.final!==r.proposal||man==='none'&&!r.manual
       ||man==='K'&&/kandidát/.test(r.review)||man==='B'&&/bez změny/.test(r.review))
    &&(!warn||warn==='yes'&&r.warnings||warn==='no'&&!r.warnings||warn==='pb2'&&r.pb2||warn==='modediff'&&r.proposal_alt!==r.proposal));
  const resc=!!classData.rules.rescale_errors, sort=fieldValue('classSort');
  const metric=r=>sort==='tic'?Number(r.tic.slice(4)):sort==='difference'?Number(r.proposal!==r.proposal_alt):
    sort==='dbic'&&resc?r.dbic_s:r[sort];
  if(sort) rows.sort((a,b)=>{
    const x=metric(a), y=metric(b);
    if(x==null || y==null) return Number(x==null)-Number(y==null);
    return (sort==='P'||sort==='tic'?1:-1)*(x-y);
  });
  filteredClasses=rows;
  const pages=Math.max(1,Math.ceil(rows.length/pageSize));
  classPage=Math.max(0,Math.min(classPage,pages-1));
  const visible=rows.slice(classPage*pageSize,(classPage+1)*pageSize);
  if(classShown && !visible.some(r=>r.tic===classShown)) hideClass();
  $('classPages').hidden=pages===1;
  $('classPage').textContent=(classPage+1)+' / '+pages;
  $('classPrev').disabled=classPage===0;$('classNext').disabled=classPage+1===pages;
  const nB=rows.filter(r=>r.proposal==='B').length;
  $('classLooAll').disabled=!nB;
  $('classLooAll').textContent='Vynechat módy u návrhů B ve filtru ('+human(nB)+')';
  $('classDiff').setAttribute('aria-pressed',String(warn==='modediff'));
  for(const card of $('classCounts').children) card.setAttribute('aria-pressed',String(cls===card.dataset.cls));
  const table=el('table','', 'class-table'), head=el('tr');
  const heads=['TIC','Návrh','Konečná',resc?'Druhý režim (surové)':'Druhý režim (přešk.)','Kvalita orbity','χ²_red','ΔBIC','ΔBIC přešk.',resc?'ΔAIC přešk.':'ΔAIC',resc?'x/σx přešk.':'x/σx','P [d]','e','Nezáv. módy','Kadence','Ruční revize PM','⚠'];
  const tips={'χ²_red':'Redukované χ² modelu s orbitou; > 1 znamená, že rozptyl reziduí je větší, než udávají chyby.',
    'ΔBIC přešk.':'Δχ²/max(1, χ²_red) − 5 ln N: ΔBIC s chybami zvětšenými podle reziduí.',
    'Druhý režim (surové)':'Návrh třídy, kdyby se chyby nepřeškálovaly.','Druhý režim (přešk.)':'Návrh třídy, kdyby se chyby přeškálovaly podle χ²_red (jen pro srovnání).'};
  for(const h of heads) {
    const th=el('th',h);
    if(tips[h]) th.title=tips[h];
    if(h===(resc?'ΔBIC přešk.':'ΔBIC')) th.className='used-metric';
    head.append(th);
  }
  const thead=el('thead');thead.append(head);table.append(thead);
  const body=el('tbody');
  for(const r of visible) {
    const tr=el('tr');tr.tabIndex=0;tr.className=r.tic===classShown?'chosen':'';
    tr.onclick=tr.onkeydown=e=>{if(e.type==='keydown'&&e.key!=='Enter')return;guard(()=>showClass(r.tic))();};
    const final=el('td');final.append(classPill(r.final,r.manual?'ručně':''));
    const alt=el('td',r.proposal_alt===r.proposal?'=':r.proposal_alt, r.proposal_alt===r.proposal?'muted':'status-todo');
    tr.append(el('td',r.tic),el('td',r.proposal),final,alt,el('td',classData.quality[r.quality]||r.quality),el('td',human(r.chi2r,3)),
      el('td',human(r.dbic,4),resc?'':'used-metric'),el('td',human(r.dbic_s,4),resc?'used-metric':''),el('td',human(resc?r.daic_s:r.daic,4)),el('td',human(r.xsnr,3)),el('td',human(r.P,5)),el('td',human(r.e,3)),
      el('td',r.independent==null?'—':String(r.independent)+(r.pb2?' (PB2?)':'')),el('td',r.cadences.join(', ')||'—'),
      el('td',r.review||'—'),el('td',r.warnings?String(r.warnings):''));
    tr.title=r.reason;
    body.append(tr);
  }
  table.append(body);
  $('classTable').replaceChildren(rows.length?table:el('p',classData.rows.length?'Filtrům neodpovídá žádná hvězda. Zkus zrušit filtry.':'V projektu zatím nejsou žádné hvězdy.','muted empty-row'));
  $('classHint').textContent=human(rows.length)+' z '+human(classData.rows.length)+' hvězd (každé TIC jednou)'+
    (classData.offline.length?' · nepřipojené orbity: '+classData.offline.length+' hvězd':'')+' · zvýrazněné ΔBIC odpovídá režimu chyb';
}
function conditionTable(items) {
  const t=el('table'), h=el('tr');
  for(const x of ['Podmínka','Naměřeno','Mez','Výsledek','Poznámka']) h.append(el('th',x));
  const th=el('thead');th.append(h);t.append(th);const b=el('tbody');
  for(const c of items) {
    const tr=el('tr');
    tr.append(el('td',c.podminka),el('td',String(c.hodnota??'—')),el('td',c.mez||''),
      el('td',c.vysledek,c.vysledek==='ano'?'status-ok':c.vysledek==='ne'?'status-todo':'status-none'),el('td',c.poznamka||''));
    b.append(tr);
  }
  t.append(b);const w=el('div',undefined,'table-wrap');w.append(t);return w;
}
async function showClass(tic) {
  hideClass();
  const gen=classGeneration;
  classShown=tic;
  for(const tr of document.querySelectorAll('#classTable tr')) tr.classList.toggle('chosen',tr.firstChild?.textContent===tic);
  let d;
  try { d=await api(endpoint('/api/classification/star',{tic})); }
  catch(e) {if(gen!==classGeneration) return;hideClass();throw e;}
  if(gen!==classGeneration) return;
  if(d.tic!==tic || (d.rules_version && d.rules_version!==classData?.rules_version)) {
    hideClass();throw new Error('Změnil se výsledek klasifikace. Obnov seznam hvězd.');
  }
  classRecord=d;
  $('classDetail').hidden=false;
  $('classTitle').textContent=d.tic;
  $('classPills').replaceChildren(el('span','Návrh: '+d.proposal+' – '+d.classes[d.proposal],'pill'),
    classPill(d.final,'konečná'+(d.manual?' (ručně)':'')), el('span','Orbita: '+d.quality_names[d.quality],'pill'+(d.quality==='good'?'':' warn')),
    ...(d.evaluation?.alternative?[el('span',d.evaluation.alternative.error_mode+': '+d.evaluation.alternative.proposal,'pill'+(d.evaluation.alternative.proposal===d.proposal?'':' warn'))]:[]));
  $('classReason').textContent=d.proposal_reason||'';
  const warns=[...new Set(d.warnings||[])];
  $('classWarnings').replaceChildren(...(warns.length?[el('h3','Varování'),(()=>{const u=el('ul');for(const w of warns)u.append(el('li',w));return u;})()]:[]));
  const sel=$('verdictClass');sel.replaceChildren();option(sel,'','— bez ručního verdiktu (platí návrh) —');
  for(const [k,v] of Object.entries(d.classes)) option(sel,k,k+' – '+v);
  sel.value=d.manual?.verdikt||'';
  $('verdictReason').value=d.manual?.duvod||'';$('verdictMethod').value=d.manual?.metoda||'';
  $('verdictInfo').textContent=d.manual?'Uloženo '+d.manual.zmeneno+' (pravidla '+d.manual.verze_pravidel+', návrh tehdy '+d.manual.navrh_aplikace+')':'';
  const body=$('classBody');body.replaceChildren();
  const ev=d.evaluation;
  for(const k of ['classLoo','mcPilot','mcRun']) $(k).disabled=!d.fit;
  if(d.fit) body.append(el('p','Použitý fit: '+d.fit.id+' · kadence '+(d.fit.cadences_used||[]).join(', ')+' · vytvořen '+(d.fit.created||'—')+
    ' · verze fitteru '+(d.fit.version||'—')+(d.fit.rating?' · moje hodnocení: '+d.fit.rating:'')+(d.fit.others?' · další aktuální fity: '+d.fit.others:''),'muted fine'));
  if(ev) {
    const c=ev.comparison;
    body.append(el('h3','Porovnání modelů (stejná měření, kovariance a trendy)'));
    if(c.available) {
      body.append(makeTable(['Model','χ²','N','parametry k','stupně volnosti','χ²_red','BIC','AIC','AICc'],[
        {'Model':'H0: τⱼ = bⱼ'+(c.drift?' + cⱼ(t − t_ref)':''),'χ²':human(c.chi2_0,6),'N':c.N,'parametry k':c.k0,'stupně volnosti':c.dof_0,'χ²_red':human(c.reduced_chi2_0,4),'BIC':human(c.bic_0,6),'AIC':human(c.aic_0,6),'AICc':human(c.aicc_0,6)},
        {'Model':'H1: H0 + τ_orb(t)','χ²':human(c.chi2_1,6),'N':c.N,'parametry k':c.k1,'stupně volnosti':c.dof_1,'χ²_red':human(c.reduced_chi2_1,4),'BIC':human(c.bic_1,6),'AIC':human(c.aic_1,6),'AICc':human(c.aicc_1,6)}]));
      body.append(el('p','ΔAIC = AIC₀ − AIC₁ = Δχ² − 2(k₁−k₀) = '+human(c.delta_aic,6)+' (penalizace '+human(c.aic_penalty,3)+') · ΔAICc = '+human(c.delta_aicc,6)+
        '. AIC je jen pro srovnání (penalizuje méně než BIC); třídy se řídí ΔBIC. Absolutní BIC a AIC platí jen do konstanty společné oběma modelům, smysl mají rozdíly.','muted fine'));
      body.append(el('p','Δχ² = χ²₀ − χ²₁ = '+human(c.delta_chi2,6)+' · ΔBIC = BIC₀ − BIC₁ = Δχ² − (k₁−k₀) ln N = '+human(c.delta_bic,6)+
        ' (penalizace '+human(c.penalty,4)+')'+(c.stored_matches===false?' · POZOR: uložené ΔBIC ve fitu se liší – použit přepočet':c.stored_matches?' · znaménko ověřeno proti fitu':'')+
        '. Kladné ΔBIC favorizuje orbitu; není to pravděpodobnost binarity a Δχ² nelze bez kalibrace testovat jako χ² s 5 stupni volnosti.','muted fine'));
      const alt=ev.alternative||{};
      body.append(el('p','Režim chyb: '+(ev.error_mode||'surové chyby')+'. χ²_red s orbitou = '+human(c.reduced_chi2_1,4)+
        (c.chi2_scale>1?' → přeškálování: chyby × '+human(c.sigma_factor,4)+', Δχ²/χ²_red = '+human(c.delta_chi2_scaled,6)+
          ', ΔBIC = '+human(c.delta_bic_scaled,6)+', ΔAIC = '+human(c.delta_aic_scaled,6)+', x/σx = '+human(ev.quality.xsnr_scaled,3)
          :' ≤ 1: přeškálování nic nemění (chyby se nikdy nezmenšují)')+
        '. V druhém režimu ('+(alt.error_mode||'')+') by byl návrh '+(alt.proposal||'—')+(alt.proposal&&alt.proposal!==d.proposal?' – '+alt.reason:'')+
        ' Přeškálování mění jen odhad nejistot, měření i orbita zůstávají stejné.','notice'+(alt.proposal&&alt.proposal!==d.proposal?' warn':'')));
    } else body.append(el('p',c.reason||'Porovnání není k dispozici.','notice warn'));
    body.append(el('h3','Podmínky síly důkazů'),conditionTable(ev.conditions));
    body.append(el('h3','Kvalita orbitálního řešení: '+d.quality_names[ev.quality.state]),conditionTable(ev.quality.checks));
    const q=ev.quality;
    const params=[['P [d]','P','sP',8],['x = a₁ sin i / c [s]','x','sx',6],['e','e','se',5],
      ['ω [rad]','omega','somega',5],['T₀ [BTJD]','T0','sT0',9],['f(M) [M☉]','fm','sfm',5]];
    body.append(el('h3','Parametry orbity a jejich nejistoty'),
      makeTable(['Parametr','Hodnota','σ z fitu','σ přeškálovaná'],params.map(([label,val,key,digits])=>({
        'Parametr':label,'Hodnota':human(q[val],digits),'σ z fitu':human(q[key],4),'σ přeškálovaná':human(q.scaled_errors?.[key],4)}))),
      el('p','Přeškálované nejistoty předpokládají společný násobek chyb. Fit a měření zůstávají stejné. Vysoké χ²_red vyžaduje kontrolu reziduí.','muted fine'));
    if(q.alternatives?.length) body.append(el('h3','Alternativní periody'),makeTable(['P [d]','e','Δχ²'],q.alternatives.map(a=>({'P [d]':human(a.P_orb_days,6),'e':human(a.e,3),'Δχ²':human(a.delta_chi2,4)}))));
    body.append(el('h3','Shoda módů (podmíněná kontrola při fixní orbitě)'),
      makeTable(['Série','Pulsace','f [d⁻¹]','segmenty','s','σₛ','faktor chyb','s/σₛ','|s−1|/σₛ','χ²_red','stav','varování'],
        ev.modes.map(m=>({'Série':m.series,'Pulsace':m.group,'f [d⁻¹]':human(m.frequency,7),'segmenty':m.n_segments,'s':human(m.scale,4),
          'σₛ':human(m.sigma_scale_used??m.sigma_scale,3)+(m.rescaled&&m.error_factor>1?' (surová '+human(m.sigma_scale,3)+')':''),
          'faktor chyb':m.rescaled?'× '+human(m.error_factor,3):'—',
          's/σₛ':human(m.scale_snr,3),'|s−1|/σₛ':human(m.deviation_sigma,3),'χ²_red':human(m.reduced_chi2,3),'stav':m.status,'varování':m.warnings.join('; ')}))));
    if(d.loo?.groups?.length) {
      body.append(el('h3','Kontrola vynechání módu: '+d.loo.summary),
        makeTable(['Vynechaná pulsace','Série','Stav','P ze zbytku [d]','ΔP [σ]','Δx [σ]','alias','Δχ²_pred','s ± σₛ','χ²_red pred.'],
          d.loo.groups.map(g=>({'Vynechaná pulsace':g.group,'Série':g.series.join(', '),'Stav':g.state+(g.reason?' – '+g.reason:''),
            'P ze zbytku [d]':human(g.P,6),'ΔP [σ]':human(g.delta_P_sigma,3),'Δx [σ]':human(g.delta_x_sigma,3),'alias':g.alias||'',
            'Δχ²_pred':human(g.delta_chi2_pred,4),'s ± σₛ':g.scale==null?'—':human(g.scale,3)+' ± '+human(g.sigma_scale,2),'χ²_red pred.':human(g.reduced_chi2_pred,3)}))),
        el('p',(d.loo.note||'')+(d.loo.dependent_removed?.length?' Harmonické/kombinační série vyřazené ze všech běhů: '+d.loo.dependent_removed.join(', ')+'.':'')+' Spočteno '+(d.loo.created||'—')+'.','muted fine'));
    }
    const mc=Object.entries(d.mc||{});
    if(mc.length) {
      const fapRows=mc.filter(([k])=>k!=='citlivost');
      if(fapRows.length) body.append(el('h3','Monte Carlo kalibrace falešných detekcí'),
        makeTable(['Scénář','B','r','neúspěšné','FAP = (r+1)/(B+1)','horní 95% mez','mez rozlišení','q (BH, rodina)','semínko','s / realizace'],
          fapRows.map(([k,s])=>({'Scénář':s.scenario_text,'B':s.B,'r':s.r,'neúspěšné':s.failed,'FAP = (r+1)/(B+1)':human(s.FAP,3),
            'horní 95% mez':human(s.FAP_upper95,3),'mez rozlišení':human(s.resolution,2),'q (BH, rodina)':s.q_BH==null?'—':human(s.q_BH,3)+' ('+s.family+' hvězd)',
            'semínko':s.seed,'s / realizace':human(s.seconds_per_realization,3)}))),
          el('p','Δχ² pozorované: '+human(fapRows[0][1].observed_delta_chi2,6)+'. '+(fapRows[0][1].conditional||'')+' Pracovní práh 0,001. Výsledky jedné hvězdy nejsou kalibrací celého vzorku; korekce na vícenásobné testování je v prehled/kalibrace/kalibrace_fap.csv.','muted fine'));
      const sens=d.mc.citlivost;
      if(sens?.table?.length) body.append(el('h3','Citlivost (vložené orbity, šum: '+(sens.noise||'bílý')+')'),el('p','Kritérium detekce: '+(sens.criterion||''),'muted fine'),
        makeTable(['P [d]','x [s]','e','orbit v základně','n','detekce','detekce 95%','správná perioda','perioda 95%'],
          sens.table.map(c=>({'P [d]':human(c.P_d,4),'x [s]':human(c.x_s,3),'e':c.e,'orbit v základně':human(c.cycles,2),'n':c.n,
            'detekce':human(c.detection_rate,2),'detekce 95%':human(c.detection_ci95[0],2)+'–'+human(c.detection_ci95[1],2),
            'správná perioda':human(c.period_correct_rate,2),'perioda 95%':human(c.period_ci95[0],2)+'–'+human(c.period_ci95[1],2)}))));
    }
    body.append(el('p','Podporující mód: |s − 1| ≤ '+classData.rules.support.scale_sigma_k+'σₛ a s/σₛ ≥ '+classData.rules.support.scale_snr_min+
      (ev.rescaled?' (σₛ × √max(1, χ²_red módu))':'')+
      '. „Pulsace“ slučuje stejnou frekvenci v různých kadencích (není to nezávislé potvrzení). Rezidua po módech viz graf fitu níže.','muted fine'));
  }
  if(classUrl) {URL.revokeObjectURL(classUrl);classUrl='';}
  $('classFigure').hidden=true;
  if(d.fit?.id) {
    try {
      const blob=await (await request(endpoint('/api/artifact',{directory:d.orbits_dir,fit:d.fit.id,file:'orbita.png'}))).blob();
      if(gen!==classGeneration) return;
      classUrl=URL.createObjectURL(blob);$('classPlot').src=classUrl;$('classFigure').hidden=false;
    } catch(e) {
      if(gen!==classGeneration) return;
      $('classFigure').hidden=true;
      body.append(el('p','Graf orbity se nepodařilo načíst. '+e.message,'notice warn'));
    }
  }
  $('classDetail').scrollIntoView({block:'start'});
}
async function saveVerdict() {
  if(!classShown || classRecord?.tic!==classShown || $('classDetail').hidden) return;
  const epoch=projectEpoch, tic=classShown;
  const verdict=fieldValue('verdictClass');
  if(verdict&&!fieldValue('verdictReason')) throw new Error('Napiš důvod ručního verdiktu.');
  $('verdictSave').disabled=true;
  try {
    await api('/api/classification/verdict',{id:pid,tic,verdict,reason:fieldValue('verdictReason'),method:fieldValue('verdictMethod'),
      expected_manual:classRecord.manual??null,expected_fit:classRecord.fit?.id||'',expected_rules:classData.rules_version});
  } finally { $('verdictSave').disabled=false; }
  if(epoch!==projectEpoch) return;
  say(tic+': '+(verdict?'ruční verdikt '+verdict+' uložen.':'ruční verdikt zrušen, platí návrh aplikace.'));
  await loadClasses();
}
const ruleNames={A:'Třída A',B:'Třída B',D:'Třída D',support:'Podporující mód',residuals:'Rezidua',orbit:'Kvalita orbity',modes:'Módy',loo:'Vynechání módu'};
const ruleFields={delta_bic_min:'ΔBIC větší než',x_snr_min:'x/σx alespoň',independent_modes_min:'nezávislé podporující módy alespoň',
  delta_bic_max:'ΔBIC nejvýše',scale_sigma_k:'|s−1| nejvýše k·σₛ, k =',scale_snr_min:'s/σₛ alespoň',reduced_chi2_max:'χ²_red nejvýše',
  alternative_delta_chi2_min:'konkurenční perioda: Δχ² alespoň',phase_gap_max:'mezera ve fázi nejvýše',cycles_min:'základna/perioda alespoň',
  segment_fraction_max:'segment / perioda nejvýše',bound_fraction:'tolerance meze (podíl rozsahu)',same_mode_tolerance_d_inv:'stejná pulsace: |Δf| ≤ [d⁻¹]',
  combination_tolerance_d_inv:'harmonické/kombinace: |Δf| ≤ [d⁻¹]',weak_significance:'slabý mód: A/σA pod',close_peak_rayleigh_factor:'blízký pík: násobek 1/T segmentu',
  min_segments:'nedostatek dat: méně segmentů než',prediction_delta_chi2_min:'předpověď vynechané série: Δχ² alespoň',
  parameter_sigma_max:'P a x proti úplnému fitu nejvýše [σ]'};
function openRules() {
  const r=classData?.rules; if(!r) throw new Error('Nejdřív načti klasifikaci.');
  const form=$('rulesForm');form.replaceChildren();
  for(const [section,values] of Object.entries(r)) {
    if(typeof values!=='object') continue;
    const box=el('fieldset');box.append(el('legend',ruleNames[section]||section));
    for(const [k,v] of Object.entries(values)) {
      const l=el('label',ruleFields[k]||k), i=el('input');i.type='number';i.step='any';i.min='0';i.value=v;i.dataset.section=section;i.dataset.key=k;
      l.append(i);box.append(l);
    }
    form.append(box);
  }
  const l=el('label',undefined,'check'), c=el('input');c.type='checkbox';c.id='ruleManualD';c.checked=!!r.manual_negative_review_as_D;
  l.append(c,el('span',' Doložená negativní ruční revize PM (B) bez fitu se počítá jako D (s uvedením metody)'));form.append(l);
  const l2=el('label',undefined,'check'), c2=el('input');c2.type='checkbox';c2.id='ruleRescale';c2.checked=!!r.rescale_errors;
  l2.append(c2,el('span',' Přeškálovat chyby zpoždění podle χ²_red (volitelné; jinak surové chyby z fitu)'));form.append(l2);
  $('rulesError').hidden=true;$('rulesDialog').showModal();
}
async function saveRules(reset=false) {
  const epoch=projectEpoch;
  if(reset&&!window.confirm('Vrátit všechny pracovní prahy a režim chyb na výchozí hodnoty?')) return;
  const rules={};
  if(!reset) {
    for(const i of document.querySelectorAll('#rulesForm input[type=number]')) {
      const v=Number(i.value);
      if(!i.value.trim()||!Number.isFinite(v)||v<0) {$('rulesError').hidden=false;$('rulesError').textContent='Neplatná hodnota: '+(ruleFields[i.dataset.key]||i.dataset.key);return;}
      (rules[i.dataset.section] ||= {})[i.dataset.key]=v;
    }
    rules.manual_negative_review_as_D=checked('ruleManualD');
    rules.rescale_errors=checked('ruleRescale');
  }
  try { await api('/api/classification/rules',{id:pid,rules,expected_rules:classData.rules_version}); }
  catch(e) {$('rulesError').hidden=false;$('rulesError').textContent=e.message;return;}
  if(epoch!==projectEpoch) return;
  $('rulesDialog').close();say('Prahy uloženy. Návrhy přepočteny, ruční verdikty zůstaly.');
  await loadClasses();
}
async function setErrorMode() {
  if(!classData) return;
  const rescale=fieldValue('classErrors')==='rescaled';
  if(rescale===!!classData.rules.rescale_errors) return;
  const epoch=projectEpoch, data=classData;
  $('classErrors').disabled=true;
  try { await api('/api/classification/rules',{id:pid,expected_rules:data.rules_version,rules:{...data.rules,rescale_errors:rescale}}); }
  catch(e) {
    if(epoch!==projectEpoch) return;
    $('classErrors').disabled=false;$('classErrors').value=data.rules.rescale_errors?'rescaled':'raw';throw e;
  }
  if(epoch!==projectEpoch) return;
  say(rescale?'Třídy teď počítám s chybami přeškálovanými podle χ²_red. Nic se nefitovalo znovu; ruční verdikty zůstaly.'
             :'Třídy teď počítám se surovými chybami z fitu (výchozí). Ruční verdikty zůstaly.');
  await loadClasses();
}
async function startLoo(tics) {
  if(!tics.length) throw new Error('Žádné hvězdy pro kontrolu.');
  if(!window.confirm('Kontrola vynechání módu pro '+human(tics.length)+' hvězd.\n\nPro každou nezávislou pulsaci se orbita najde znovu ze zbývajících módů – trvá to jako několik orbitálních fitů na hvězdu (minuty až desítky minut na hvězdu). Pokračovat?')) return;
  await start('loo',{tics});
}
function mcOptions(pilot) {
  const params={};
  for(const k of ['red_amplitude_s','red_timescale_d','red_common_fraction','beat_ratio_min','beat_ratio_max','walk_cycles_per_sqrt_day','am_depth_max','inj_periods']) {
    const v=fieldValue('mc_'+k); if(v!=='') params[k]=Number(v);
  }
  params.inj_noise=fieldValue('mc_inj_noise');
  for(const k of ['inj_x_factors','inj_e']) {
    const values=fieldValue('mc_'+k).split(/[,; ]+/).filter(Boolean).map(Number);
    if(!values.length||!values.every(Number.isFinite)) throw new Error('Zkontroluj mřížku simulací. Použij desetinnou tečku a čárky mezi hodnotami.');
    params[k]=values;
  }
  return {tics:[classShown],scenario:fieldValue('mcScenario'),n:Number(fieldValue('mcN')),seed:Number(fieldValue('mcSeed')),
          workers:Number(fieldValue('mcWorkers')),pilot,params};
}
async function startMc(pilot) {
  if(!classShown || !classRecord?.fit) throw new Error('Nejdřív vyber hvězdu s aktuálním fitem.');
  const o=mcOptions(pilot);
  if(!(o.n>=1)||!(o.workers>=1)) throw new Error('Zadej počet realizací a pracovníků.');
  if(!pilot&&!window.confirm('Spustit '+human(o.n)+' realizací pro '+classShown+' ('+o.workers+' pracovníků)?\n\nJedna realizace trvá zhruba jako jeden orbitální fit; tisíce realizací můžou běžet hodiny až dny. Odhad dá pilot. Přerušený běh lze se stejným nastavením dokončit později.')) return;
  await start('mc',o);
}
let statFolder='', statUrls=[];
async function loadStats() {
  const gen=++sampleGeneration;
  const d=await api(endpoint('/api/statistics'));
  if(gen!==sampleGeneration) return;
  statFolder=d.folder;
  const body=$('statBody');body.replaceChildren();
  for(const u of statUrls) URL.revokeObjectURL(u);statUrls=[];
  const m=d.summary;
  if(!m) {$('statHint').textContent='Statistika zatím nebyla spočtena.';return;}
  $('statHint').textContent='Běh '+m.vytvoreno+' · '+human(m.pocet_TIC)+' hvězd · '+human(m.pocet_rad_modu)+' řádků módů · katalog: '+m.katalog+(m.chybi_pm?' · bez pm.csv: '+m.chybi_pm:'');
  if(m.rezim_chyb_klasifikace) $('statHint').textContent+=' · klasifikace při výpočtu – '+m.rezim_chyb_klasifikace+' ('+m.verze_pravidel+')';
  const rows=m.souhrn.map(s=>{
    const r={'Vzorek':s.vzorek,'TIC':s.TIC,'bez analýzy':s.bez_analyzy,'dosud nevyhodnoceno':s.dosud_nevyhodnoceno,'použitelné A':s.pouzitelne_A,'použitelné A i f':s.pouzitelne_f};
    for(const [k,v] of Object.entries(s)) if(v&&typeof v==='object'&&'n' in v) r[k]=v.n+' ('+(v.podil==null?'—':Math.round(100*v.podil)+' %')+(v.CI95?.[0]==null?'':', '+Math.round(100*v.CI95[0])+'–'+Math.round(100*v.CI95[1])+' %')+')';
    return r;});
  // přehledněji: řádky = ukazatele, sloupce = vzorky
  const metrics=[...new Set(rows.flatMap(r=>Object.keys(r)))].filter(k=>k!=='Vzorek');
  const cols=['Ukazatel',...rows.map(r=>r['Vzorek'])];
  body.append(el('h3','Četnosti změn (dominantní mód; 95% Wilsonův interval)'),
    makeTable(cols,metrics.map(k=>Object.fromEntries([['Ukazatel',k],...rows.map(r=>[r['Vzorek'],r[k]??'—'])]))));
  body.append(el('p','Vyřazené třídy a počty vyhodnotitelných TIC jsou u každého vzorku; čtyřcestné rozdělení jen pro hvězdy s vyhodnocenou amplitudou i frekvencí. Tabulky: statistika_modu.csv, statistika_hvezd.csv, statistika_casovych_skal.csv; jednotky a jmenovatele v souhrn.json.','muted fine'));
  for(const name of m.grafy||[]) {
    try {
      const blob=await (await request(endpoint('/api/statistics/figure',{name}))).blob();
      if(gen!==sampleGeneration) return;
      const u=URL.createObjectURL(blob);statUrls.push(u);
      const img=el('img');img.src=u;img.className='science-plot';img.alt=name;body.append(img);
    } catch(e) {
      if(gen!==sampleGeneration) return;
      body.append(el('p','Graf '+name+' se nepodařilo načíst. '+e.message,'notice warn'));
    }
  }
  const notes=el('ul');for(const n of m.poznamky||[]) notes.append(el('li',n));body.append(el('h3','Poznámky k metodě'),notes);
}
// ---------- Obecná citlivost metody ----------
let sensFolder='', sensUrls=[], sensLoaded=false;
function sensOptions(pilot) {
  return {reps:Number(fieldValue('sensReps')),workers:Number(fieldValue('sensWorkers')),seed:Number(fieldValue('sensSeed')),
          eccentric:checked('sensEcc'),pilot};
}
async function startSensitivity(pilot) {
  const o=sensOptions(pilot);
  if(!(o.reps>=1)||!(o.workers>=1)) throw new Error('Zadej počet opakování a pracovníků.');
  if(!pilot&&!window.confirm('Spustit obecnou simulaci citlivosti ('+o.workers+' pracovníků)?\n\nJedna realizace trvá zhruba jako jeden orbitální fit; výchozí běh má asi 1300 realizací a může trvat hodiny. Odhad dá pilot. Přerušený běh lze se stejným nastavením dokončit později.')) return;
  await start('sensitivity',o);
}
async function loadSensitivity() {
  const epoch=projectEpoch;
  const d=await api(endpoint('/api/sensitivity'));
  if(epoch!==projectEpoch) return;
  sensLoaded=true;sensFolder=d.folder;
  const body=$('sensBody');body.replaceChildren();
  for(const u of sensUrls) URL.revokeObjectURL(u);sensUrls=[];
  const m=d.summary;
  if(!m) {$('sensHint').textContent='Simulace zatím neproběhla. Začni pilotem.';return;}
  $('sensHint').textContent='Běh '+m.run+' · '+m.created+' · '+human(m.done)+' z '+human(m.planned)+' realizací'+
    (m.complete?'':' (neúplné – spusť znovu se stejným nastavením, pokračuje)')+' · detekce ΔBIC > '+human(m.threshold,3)+
    ' · chyby '+(m.rescale_errors?'přeškálované podle χ²_red':'surové')+' · limity pro '+human(m.sample.hvezd)+' hvězd'+
    (m.seconds_per_realization?' · '+human(m.seconds_per_realization,3)+' s na realizaci, celý běh ≈ '+human(m.estimate_hours_all,2)+' h':'');
  for(const w of m.warnings||[]) body.append(el('p',w,'notice warn'));
  body.append(el('h3','Šablony pozorování (odvozené ze vzorku)'),makeTable(['Šablona'],m.templates.map(t=>({'Šablona':t.label}))));
  const pts=[...new Set(m.q_table.map(r=>r.PT))].sort((a,b)=>a-b);
  for(const e of [...new Set(m.q_table.map(r=>r.e))]) {
    const cols=['P/T',...m.templates.map(t=>'pokrytí '+Math.round(100*t.coverage)+' %')];
    body.append(el('h3','Potřebné Q pro 90% detekci (e = '+human(e,2)+')'),makeTable(cols,pts.map(pt=>Object.fromEntries([['P/T',human(pt,3)],
      ...m.templates.map((t,i)=>{const r=m.q_table.find(x=>x.template===t.id&&x.PT===pt&&x.e===e);
        return [cols[i+1],!r||r.Q90==null?'—':(r.Q90_flag||'')+human(r.Q90,3)];})]))));
  }
  body.append(el('p','Q = x·√(N/2)/σ_τ, limit hvězdy x₉₀ = Q₉₀ · σ_τ / √(N/2). „>“ = 90 % nedosaženo ani při největším Q (typicky perioda mimo rozsah hledání, P > T/2); „≤“ = dosaženo už při nejmenším Q. Neúspěšné hledání se počítá jako nenalezená orbita.','muted fine'));
  const fmtIqr=v=>v?human(v[0],3)+' – '+human(v[1],3):'—';
  body.append(el('h3','Nejmenší spolehlivě detekovatelná orbita podle tříd (nejcitlivější kadence každé hvězdy)'),
    makeTable(['Třída','hvězd','x₉₀ při P = 100 d: medián [s]','kvartily [s]','x₉₀ při P = 200 d: medián [s]','kvartily [s] '],
      m.classes.map(c=>({'Třída':c.trida,'hvězd':c.hvezd,'x₉₀ při P = 100 d: medián [s]':human(c.x90_P100d_median_s,3),'kvartily [s]':fmtIqr(c.x90_P100d_kvartily_s),
        'x₉₀ při P = 200 d: medián [s]':human(c.x90_P200d_median_s,3),'kvartily [s] ':fmtIqr(c.x90_P200d_kvartily_s)}))));
  for(const name of m.grafy||[]) {
    try {
      const blob=await (await request(endpoint('/api/sensitivity/figure',{name}))).blob();
      if(epoch!==projectEpoch) return;
      const u=URL.createObjectURL(blob);sensUrls.push(u);
      const img=el('img');img.src=u;img.className='science-plot';img.alt=name;body.append(img);
    } catch(e) {}
  }
  body.append(el('p','Tabulky ve složce výstupů: limity_hvezd.csv (hvězda, nejcitlivější kadence, x₉₀ pro P/T a pro P = 50–400 d), limity_hvezd_kadence.csv, prahy_Q.csv, mapa_detekce.csv, vlastnosti_dat.csv. Bílý šum: v korelovaném šumu bývá citlivost horší.','muted fine'));
}
async function exportClasses() {
  say('Exportuji klasifikaci…');
  const epoch=projectEpoch;
  $('classExport').disabled=true;
  let r;
  try {r=await api('/api/classification/export',{id:pid,expected_rules:classData?.rules_version});}
  finally {$('classExport').disabled=!classData;}
  if(epoch!==projectEpoch) return;
  say('Uloženo '+human(r.rows)+' hvězd do '+r.run+' (a jako aktuální do prehled/klasifikace).');
}

// ---------- Knihovna hvězd ----------
const cadText=list=>list?list.split(' ').filter(Boolean).join(', '):'';
function nextStep(r) {
  const s=el('span',r.next_text||'—',r.next==='done'?'status-ok':r.next==='removed'?'status-none':'status-todo');
  if(r.issues) {s.append(el('span',' ⚠','error'));s.title=r.issues;}
  return s;
}
async function removeStars() {
  const epoch=projectEpoch;
  if(!pid) throw new Error('Nejdřív vyber projekt.');
  const tics=[...starChecked];
  if(!tics.length) throw new Error('Zaškrtni v seznamu hvězdy, které se mají z projektu odebrat.');
  const shown=new Set(visibleStars.map(r=>r.tic)), hidden=tics.filter(t=>!shown.has(t)).length;
  if(!window.confirm('Odebrat z projektu '+human(tics.length)+(tics.length===1?' hvězdu':tics.length<5?' hvězdy':' hvězd')+
    '?'+(hidden>0?'\nVýběr zahrnuje i hvězdy mimo filtr ('+hidden+').':'')+'\n\nSložky se přesunou do odebrane/ v projektu, nic se nemaže. Vrátit je jde tlačítkem „Vrátit odebrané“.')) return;
  const r=await api('/api/stars/remove',{id:pid,tics});
  if(epoch!==projectEpoch) return;
  starChecked.clear();
  if(starShown&&r.removed.includes(starShown)) {$('starDetail').hidden=true;starShown='';}
  const fresh=await api('/api/projects');
  if(epoch!==projectEpoch) return;
  if(fresh[pid]) {projects[pid]=fresh[pid];hydrateSelection();}
  say('Odebráno '+human(r.removed.length)+' hvězd. Jsou ve složce '+r.folder+'.');
  await loadStars(true);
}
async function restoreStars() {
  const epoch=projectEpoch;
  const r=await api('/api/stars/restore',{id:pid});
  if(epoch!==projectEpoch) return;
  say('Vráceno '+human(r.restored.length)+' hvězd.'+(r.skipped.length?' Nevráceno '+r.skipped.length+' (hvězda se stejným TIC už v projektu je): '+r.skipped.join(', '):''),!!r.skipped.length);
  await loadStars(true);
}
function starStatus(text, empty='—') {
  return el('span', text||empty, text?'status-ok':'status-none');
}
async function loadStars(force=false) {
  if(!projectState?.library) return;
  const gen=++starListGeneration, rpid=pid;
  if(force) clearClasses();
  if(force) $('starCount').textContent='(načítám…)';
  let d=await api(endpoint('/api/stars',force?{refresh:'1'}:{preview:1}));
  if(gen!==starListGeneration || rpid!==pid) return;
  if(d.preview) {
    starRows=d.stars||[];renderStars();
    $('starCount').textContent='(uložený seznam, ověřuji stav na disku…)';
    d=await api(endpoint('/api/stars'));
  }
  if(gen!==starListGeneration || rpid!==pid) return;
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
    next_review:r=>r.next==='review', next_fit:r=>r.next==='fit', next_rate:r=>r.next==='rate',
    next_check:r=>r.next==='check', next_rejected:r=>r.next==='rejected'}[kind]||(()=>true);
  const rows=starRows.filter(r=>(!q||r.tic.includes(q))&&keep(r));
  const box=$('starTable');
  visibleStars=rows;
  selectAllStars=null;
  $('starCount').textContent=starRows.length?'('+human(starRows.length)+')':'';
  if(!starRows.length) {
    box.replaceChildren(el('p','Projekt zatím nemá žádné hvězdy. Napiš TIC nahoře a zvol Stáhnout nebo Udělat vše automaticky, nebo importuj starší výsledky.','muted'));
    updateStarTarget();return;
  }
  const table=document.createElement('table'), head=document.createElement('tr');
  const all=document.createElement('input');all.type='checkbox';all.setAttribute('aria-label','Vybrat všechny zobrazené');
  selectAllStars=all;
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
    tr.tabIndex=0;
    tr.onkeydown=e=>{if(e.target===tr && e.key==='Enter') tr.onclick();};
    tr.onclick=()=>showStar(r.tic).catch(error);
    body.append(tr);
  }
  table.append(thead,body);
  box.replaceChildren(rows.length?table:el('p','Filtrům neodpovídá žádná hvězda. Zkus zrušit filtry.','muted empty-row'));
  updateStarTarget();
}
function typedStars() {
  return $('starInput').value.split(/[\n,;]+/).map(x=>x.trim()).filter(Boolean);
}
let visibleStars=[], selectAllStars=null;
function updateStarTarget() {
  const count=visibleStars.reduce((n,r)=>n+Number(starChecked.has(r.tic)),0);
  const hidden=starChecked.size-count;
  if(selectAllStars) {
    selectAllStars.checked=!!count && count===visibleStars.length;
    selectAllStars.indeterminate=count>0 && count<visibleStars.length;
  }
  $('starSelection').textContent='Zobrazeno '+human(visibleStars.length)+' z '+human(starRows.length)+' · vybráno '+human(starChecked.size)+(hidden?' · mimo filtr '+human(hidden):'');
  $('starSelection').classList.toggle('status-todo',hidden>0);
  $('starsUncheck').disabled=!starChecked.size;
  const n=starChecked.size, typed=typedStars().length;
  $('starTarget').textContent=n?'Akce proběhne pro '+human(n)+' zaškrtnut'+(n===1?'ou hvězdu':n<5?'é hvězdy':'ých hvězd')+'.'
    : typed?'Akce proběhne pro '+human(typed)+' napsan'+(typed===1?'ou hvězdu':typed<5?'é hvězdy':'ých hvězd')+'.'
    : 'Není nic zaškrtnuto ani napsáno: analýza a proměnnost proběhnou pro všechny hvězdy projektu.';
  if(hidden) $('starTarget').textContent+=' Výběr zahrnuje i hvězdy mimo filtr ('+human(hidden)+').';
  if(n && typed) $('starTarget').textContent+=' Zadaný text se při zaškrtnutém výběru nepoužije.';
  // výběr uložený z dřívější akce platí i pro tlačítka na kartách 02–05 (fit, katalog…) – ať je vidět a jde zrušit
  const saved=(pid&&projects[pid]?.targets)||[];
  $('starSaved').hidden=!saved.length;
  $('starSavedText').textContent='Uložený výběr z poslední akce: '+human(saved.length)+(saved.length===1?' hvězda':saved.length<5?' hvězdy':' hvězd')+
    (saved.length<=5?' ('+saved.join(', ')+')':'')+'. Tlačítka na kartách 02–05 (fit, katalog…) pracují jen s ním.';
}
async function clearSelection() {
  const epoch=projectEpoch;
  const r=await api('/api/targets',{id:pid,mode:'all',text:''});
  if(epoch!==projectEpoch) return;
  projects[pid].targets=r.targets;targetDirty=false;
  hydrateSelection();await refreshState(false);updateStarTarget();
  say('Výběr zrušen: akce teď pracují s celým projektem.');
}
async function starAction(kind) {
  const epoch=projectEpoch;
  if(!pid) throw new Error('Nejdřív vyber projekt.');
  const ids=starChecked.size?[...starChecked].map(t=>t.slice(4)):typedStars();
  if(!ids.length && ['download','auto'].includes(kind))
    throw new Error('Napiš do pole TIC nebo KIC hvězd, které se mají stáhnout, nebo hvězdy zaškrtni v seznamu.');
  const r=await api('/api/targets',{id:pid,mode:ids.length?'txt':'all',text:ids.join('\n')});
  if(epoch!==projectEpoch) return;
  projects[pid].targets=r.targets;targetDirty=false;
  hydrateSelection();
  await refreshState(false);
  if(epoch!==projectEpoch) return;
  if((projects[pid].targets||[]).join(',')!==r.targets.join(',')) throw new Error('Změnil se výběr hvězd. Zkontroluj ho a opakuj akci.');
  await start(kind);
  if(epoch!==projectEpoch) return;
  if(!starChecked.size) $('starInput').value='';
  updateStarTarget();
}
async function showStar(tic) {
  const gen=++starGeneration;
  $('starDetail').hidden=true;starShown='';analysisImageGeneration++;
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
$('starClearSel').onclick=guard(clearSelection);
$('starsRestore').onclick=guard(restoreStars);
$('starFilter').oninput=renderStars;
$('starKind').onchange=renderStars;
$('starInput').oninput=updateStarTarget;
$('starCadence').onchange=showStarGroup;
$('starsReset').onclick=()=>{$('starFilter').value='';$('starKind').value='';renderStars();};
$('starsUncheck').onclick=()=>{starChecked.clear();renderStars();};
$('starClose').onclick=()=>{starGeneration++;analysisImageGeneration++;$('starDetail').hidden=true;starShown='';renderStars();};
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
