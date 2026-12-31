/* Exercise upload, the TIC form and the scoped action payloads without a browser. */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const web=path.join(__dirname,'..','web');
const html=fs.readFileSync(path.join(web,'index.html'),'utf8');
const code=fs.readFileSync(path.join(web,'studio.js'),'utf8');
const inputs=new Map();
class Node {
  constructor(tag='div',opts={}) {
    this.tagName=tag.toUpperCase(); this.children=[]; this.value=opts.value||'';this.dataset={};
    this.checked=false;this.hidden=false;this.files=[];this.attributes={};this.textContent='';this.open=false;
    this.classList={toggle(){},remove(){}};
  }
  append(...nodes) {
    for(const n of nodes) {
      this.children.push(n);
      if(n.id) inputs.set(n.id,n);
      if(this.tagName==='SELECT' && this.children.length===1) this.value=n.value;
      for(const x of n.children||[]) if(x.id) inputs.set(x.id,x);
    }
  }
  replaceChildren(...n) {this.children=[];this.append(...n);}
  get options(){return this.children;}
  setAttribute(k,v){this.attributes[k]=String(v);}
  removeAttribute(k){delete this.attributes[k];delete this[k];}
  addEventListener(name,fn){this['on'+name]=fn;}
  scrollIntoView(){}
  showModal(){this.open=true;}
  close(){this.open=false;}
}
for (const [,tag,id] of html.matchAll(/<([a-z]+)[^>]*\sid="([^"]+)"/g)) inputs.set(id,new Node(tag));
const selected={pm:[],fit:[]};
const reqs=[], running=[];
let library=false;
const proj={name:'Zkušební SEVER',targets:[],ls_engine:'auto',orbit_engine:'compact',
  data:'/mnt/TESS data',analysis:'/mnt/TESS data/analyza_usporna',pm:'/mnt/TESS data/analyza_usporna',
  review:'/mnt/TESS data/analyza_usporna/PM_grafy/revize',orbits:'/mnt/TESS data/analyza_usporna/orbitalni_fity_spolecne',candidates:''};
const nav=Object.fromEntries(['stars','targets','analysis','review','fit','results'].map(k=>[k,new Node('button')]));
for(const k of ['modePm','modeFm','modeTrack']) inputs.get(k).checked=true;
for(const [k,v] of Object.entries({plotLevel:'summary',downloadCadence:'all',reviewScope:'regular',reviewStyle:'manual',
  fitPmSource:'project',analysisOutputSource:'project',reviewSource:'project',fitSource:'selection',fitCombine:'joint'})) inputs.get(k).value=v;

// Klasifikace: hvězda, kde přeškálování chyb mění návrh (C → B), a hvězda bez fitu.
const classRules={popis:'x',A:{delta_bic_min:10,x_snr_min:5,independent_modes_min:2},B:{delta_bic_min:6,x_snr_min:3,independent_modes_min:2},
  D:{delta_bic_max:2},support:{scale_sigma_k:3,scale_snr_min:3},residuals:{reduced_chi2_max:2},manual_negative_review_as_D:true,rescale_errors:false};
const classSummary={rows:[
  {tic:'TIC_1',proposal:'C',proposal_alt:'B',final:'C',manual:false,quality:'good',dbic:9000,dbic_s:2000,daic:9010,chi2r:4,xsnr:40,P:200,e:0.2,
   independent:1,supporting:1,pb2:false,cadences:['120'],rating:'dobry',review:'',warnings:0,failed:1,unknown:0,reason:'rozpor'},
  {tic:'TIC_2',proposal:'N',proposal_alt:'N',final:'N',manual:false,quality:'unknown',dbic:null,dbic_s:null,daic:null,chi2r:null,xsnr:null,P:null,e:null,
   independent:null,supporting:null,pb2:false,cadences:[],rating:'',review:'',warnings:0,failed:0,unknown:0,reason:''}],
  counts:{C:1,N:1},proposals:{C:1,N:1},proposals_alt:{B:1,N:1},rules:classRules,error_mode:'surové chyby',alt_error_mode:'přeškálované chyby (√χ²_red)',
  rules_version:'klasifikace-1/abc',offline:[],classes:{A:'a',B:'b',C:'c',D:'d',E:'e',N:'n'},quality:{good:'dobře určená',ambiguous:'nejednoznačná',unknown:'nelze posoudit'}};
const classStar={tic:'TIC_1',proposal:'C',final:'C',manual:null,quality:'good',proposal_reason:'rozpor',warnings:[],classes:classSummary.classes,quality_names:classSummary.quality,
  fit:{id:'TIC_1/120/fit_a',cadences_used:['120']},orbits_dir:'/x',
  evaluation:{error_mode:'surové chyby',rescaled:false,alternative:{error_mode:'přeškálované chyby (√χ²_red)',proposal:'B',reason:'Splněny podmínky třídy B'},
    comparison:{available:true,N:100,k0:6,k1:11,dof_0:94,dof_1:89,chi2_0:9400,chi2_1:356,reduced_chi2_0:100,reduced_chi2_1:4,delta_chi2:9044,delta_bic:9021,
      penalty:23,chi2_scale:4,sigma_factor:2,delta_chi2_scaled:2261,delta_bic_scaled:2238,delta_aic_scaled:2251,delta_aic:9034,aic_penalty:10},
    conditions:[{podminka:'ΔBIC',hodnota:'9021',mez:'> 6',vysledek:'ano',poznamka:''}],
    quality:{state:'good',checks:[],xsnr:40,xsnr_scaled:20,alternatives:[]},
    modes:[{series:'F1',group:'P1',frequency:15,n_segments:20,scale:0.85,sigma_scale:0.03,sigma_scale_used:0.03,error_factor:1,rescaled:false,
      scale_snr:28,deviation_sigma:5,reduced_chi2:6,status:'neshoda',warnings:[]}],
    nyquist_missing:['600s:F5'],period_risks:['Perioda 372 d je blízko jednomu roku (365.2 d).'],
    models_state:'aktuální',long_period:true,
    models:{scaled:false,best_poly:'polynom 2',kepler_vs_poly:-12.5,long_period:true,created:'dnes',
      table:[{model:'přímka',popis:'posuny a trendy',k:6,chi2:9400,delta_bic_vs_H0:0,h0:true},{model:'polynom 2',popis:'společná parabola',k:7,chi2:300,delta_bic_vs_H0:9095},
             {model:'Kepler',popis:'orbita',k:11,chi2:356,delta_bic_vs_H0:9021}],
      periodogram:{P_LS:400,P_fit:200,relation:'2P',resolution_d_inv:0.001,window_at_orbit:0.3,top:[{P:400},{P:133}],window_peaks:[{P:365.3,window:0.8}],
        per_mode:[{series:'F1',P_LS:401,power:0.9,relation:'2P'}]}}},
  loo:{summary:'stabilní',created:'dnes',full:{P:200,x:60,e:0.2,delta_bic:9021,N:100,reduced_chi2:4},
    groups:[{group:'P1',series:['F1'],state:'předpověď potvrzena',P:201,x:59,e:0.21,delta_bic:4000,N:60,reduced_chi2:3.5,delta_P_sigma:0.5}]}};
const fit=(name,state,extra)=>({ref:(state==='odebraný'?'odebrane':'orbita')+':120s/'+name,cadence:'120s',fit:name,state,rating:'',rating_note:'',image:false,created:'2026-01-01T00:00:00Z',modes:['F1','F2'],
  P:100,sigma_P:1,x:50,sigma_x:2,e:0.1,sigma_e:0.05,delta_bic:900,chi2_red:1.1,N:80,segments:40,loo:'',kepler_vs_poly:20,relations:{},compare:null,...extra});
let fits=[];
const plotsDefault={amplitude:'percent',delay:'s',time:'btjd',frequency:'d',font:10,title:true,title_pm:'',title_orbit:'',tags:true,labels:{},app_warnings:true};
const result=obj=>new Response(JSON.stringify(obj),{headers:{'Content-Type':'application/json'}});
const req=async (url,opt)=>{
  const u=new URL(url,'http://127.0.0.1:8765/'),body=opt?.body?JSON.parse(opt.body):undefined;
  reqs.push({route:u.pathname,body,headers:opt?.headers});
  if(u.pathname==='/api/projects')return result({sever:proj});
  if(u.pathname==='/api/state')return result({paths:proj,tables:{},analysis_used:proj.analysis+'/vyber',candidate_path:proj.review+'/kandidati_pro_fit.csv',
    data_exists:true,scoped_pm_exists:false,review_is_union:false,orbit_dirs:[proj.orbits],library,plots:{...plotsDefault},plots_default:plotsDefault,plots_labels:{time:'Time',delay:'Time delay'}});
  if(u.pathname==='/api/plots')return result({plots:body.values});
  if(u.pathname==='/api/fits')return result(body?{fits:1}:{tic:u.searchParams.get('tic'),fits,notes:['120s: F4 má zázněje']});
  if(u.pathname==='/api/fits/cleanup')return result({fits:body.dry?3:2,stars:1,problems:[]});
  if(u.pathname==='/api/stars')return result({library:true,stars:[
    {tic:'TIC_1',data:'1765s',analysis:'1765s',imported:'',variability:'',review:'',orbits:0,archived:0},
    {tic:'TIC_22',data:'120s',analysis:'',imported:'',variability:'',review:'',orbits:0,archived:0}]});
  if(u.pathname==='/api/jobs')return result(running);
  if(u.pathname==='/api/job')return result(running[0]);
  if(u.pathname==='/api/targets'){
    const a=body.text.replace(/^\ufeff/,'').split(/\r?\n/).map(x=>x.split('#')[0].trim()).filter(Boolean);
    proj.targets=body.mode==='all'?[]:[...new Set(a.map(x=>x.replace(/^TIC[_ ]*/i,'')))];
    return result({targets:proj.targets});
  }
  if(u.pathname==='/api/classification')return result(classSummary);
  if(u.pathname==='/api/classification/rules'){classSummary.rules={...body.rules};return result({rules:classSummary.rules});}
  if(u.pathname==='/api/classification/star')return result(classStar);
  if(u.pathname==='/api/classification/leave')return result({});
  if(['/api/classification/lines-plot','/api/classification/period-orbit'].includes(u.pathname))return new Response('png');
  if(u.pathname==='/api/classification/lines')return result({periods:true,drift:true,lines:[{series:'120s:F1',frequency:15.1234567,n:20,offset:3,slope:-0.0881,delta_f:1.55e-5}]});
  if(u.pathname==='/api/classification/period')return result({tic:'TIC_1',period:{state:'nejednoznačná',summary:['Delší perioda 1621 d popisuje data lépe (Δχ² = -407.9), ale pokrývá jen 1.6 oběhu.'],
    reduced_chi2:4,range_fit:[55,1298],range_scan:[55,2596],created:'dnes',minima:[{P:1620.8,x:223.2,e:0.62,delta_chi2:-408,cycles:1.6,phase_gap:0.35,relation:'',flags:['méně než 2 oběhy','mimo původní rozsah']},
      {P:1060.9,x:128.9,e:0.22,delta_chi2:0,cycles:2.45,phase_gap:0.22,relation:'uložená perioda',flags:[]}]}});
  if(u.pathname==='/api/artifact')return new Response('',{status:404});
  if(u.pathname==='/api/sensitivity')return result({folder:'/k/prehled/kalibrace/obecna/abc',summary:{run:'abc',created:'dnes',done:10,planned:12,complete:false,
    threshold:6,rescale_errors:true,sample:{hvezd:5},seconds_per_realization:20,estimate_hours_left:1.5,workers:4,grafy:[],
    params:{e_grid:[0]},self_check:{n:30,ratio_median:1.02},
    templates:[{id:'t1',coverage:1,N:120,P_min:40,P_max:395},{id:'t2',coverage:0.25,N:60,P_min:40,P_max:395}],
    q_table:[{template:'all',bin:'',e:0,Q90:10,Q90_flag:'',Q90_ci95:[9.5,10.6],Q90_period:12.5,Q90_period_flag:'',Q90_period_ci95:[11.8,13.4]},
      {template:'t1',bin:'',e:0,Q90:6.2,Q90_flag:'',Q90_ci95:[6,7],Q90_period:9,Q90_period_flag:'',Q90_period_ci95:[8,10]},
      {template:'t2',bin:'',e:0,Q90:16,Q90_flag:'>',Q90_ci95:[15,20],Q90_period:16,Q90_period_flag:'>',Q90_period_ci95:[15,20]}],
    false_alarms:sensOld?undefined:[{template:'all',n:150,hits:1,rate:1/150,rate_ci95:[0.001,0.037]},{template:'t1',n:75,hits:1},{template:'t2',n:75,hits:0}],
    classes:[{trida:'D',hvezd:4,x90_P100d_median_s:21.5,x90_P100d_kvartily_s:[15,30],x90_P200d_median_s:25,x90_P200d_kvartily_s:[18,35]}]}});
  if(u.pathname==='/api/start'){
    const j={id:'test',title:body.kind,project:body.id,status:'running',role:'job',age:0,log:[],output:''};
    running.splice(0,1,j);return result(j);
  }
  throw new Error('Unexpected request: '+url);
};
let sensOld=false;
const globals={console,AbortController,URL,URLSearchParams,TextDecoder,fetch:req,setTimeout,clearTimeout,setInterval:()=>{},
  localStorage:{getItem:()=>null,setItem(){}},
  window:{scrollTo(){},confirm(){throw new Error('Filtered run unexpectedly requests confirmation.');},addEventListener(){}},
  document:{
    body:new Node('body'),
    getElementById(id){assert(inputs.has(id),id);return inputs.get(id);},
    createElement(tag){return new Node(tag);},
    querySelector(q) {
      if(q==='meta[name=tess-session]') return {content:'test-session'};
      const m=/^\[data-view="([^"]+)"\]$/.exec(q);
      return m?nav[m[1]]:null;
    },
    querySelectorAll(){return [];}
  }
};
const ctx=vm.createContext(globals);
const text=n=>typeof n==='string'?n:(n.textContent||'')+(n.children||[]).map(text).join(' ');
const delay=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
  await vm.runInContext(code,ctx);
  const x=id=>inputs.get(id);
  assert.equal(x('scope').textContent,'Celý projekt');
  x('singleTic').value='260353074';x('singleTic').oninput();
  assert.match(x('selectionInfo').textContent,/ještě nebyl použit/);
  await x('applyTargets').onclick();
  assert.equal(x('scope').textContent,'TIC 260353074');
  assert.equal(reqs.findLast(x=>x.route==='/api/targets').body.mode,'single');
  await vm.runInContext("start('download')",ctx);
  const single=reqs.findLast(x=>x.route==='/api/start');
  assert.equal(single.body.kind,'download');assert.equal(single.body.id,'sever');
  assert.equal(single.body.options.all_confirmed,undefined);
  x('typeTxt').onclick();
  const data=Buffer.from('\ufeffTIC 279613634\n25117273\n# poznámka\n25117273\n');
  x('txtFile').files=[{size:data.length,arrayBuffer:async()=>data}];
  await x('txtFile').onchange();
  assert.equal(x('scope').textContent,'2 TIC');
  assert.equal(x('txtText').value,'279613634\n25117273');
  assert.deepEqual(proj.targets,['279613634','25117273']);
  await vm.runInContext("start('analysis_list')",ctx);
  const step=reqs.findLast(x=>x.route==='/api/start');
  assert.equal(step.body.kind,'analysis_list');
  assert.deepEqual(step.body.options.modes,['pm','fm','track']);
  assert(reqs.every(r=>r.headers['X-Tess-Session']==='test-session'));
  await delay();
  // Knihovna hvězd: akce nad zaškrtnutými hvězdami
  library=true;
  await vm.runInContext("switchProject('sever')",ctx);
  assert.equal(vm.runInContext('view',ctx),'stars');
  await delay();
  assert.equal(vm.runInContext('starRows.length',ctx),2);
  vm.runInContext("starChecked.add('TIC_22')",ctx);
  await vm.runInContext("starAction('analysis_new')",ctx);
  assert.deepEqual(proj.targets,['22']);
  assert.equal(reqs.findLast(x=>x.route==='/api/start').body.kind,'analysis_new');
  x('starInput').value='';
  vm.runInContext("starChecked.clear()",ctx);
  await assert.rejects(vm.runInContext("starAction('download')",ctx),/Napiš do pole/);
  x('starInput').value='260353074\nKIC 9651065';
  await vm.runInContext("starAction('auto')",ctx);
  assert.equal(reqs.findLast(x=>x.route==='/api/targets').body.text,'260353074\nKIC 9651065');
  x('importSource').value='/media/disk/JIH';x('importVariability').checked=true;x('importLink').checked=true;
  await x('importStart').onclick();
  const imp=reqs.findLast(x=>x.route==='/api/start').body;
  assert.equal(imp.kind,'import');assert.deepEqual(imp.options,{source:'/media/disk/JIH',variability:true,link:true,orbits:''});
  // Uložený výběr je vidět a jde zrušit (akce pak pracují s celým projektem)
  assert.equal(x('starSaved').hidden,false);
  await x('starClearSel').onclick();
  assert.deepEqual(proj.targets,[]);assert.equal(x('starSaved').hidden,true);
  // Klasifikace: přeškálování chyb je volitelné, druhý režim je vždy vidět, přepnutí zachová ostatní prahy
  await vm.runInContext('loadClasses()',ctx);
  assert.equal(x('classErrors').value,'raw');
  assert.match(x('classAlt').textContent,/druhém režimu.*B 1.*liší u 1 hvězd/);
  // základní tabulka má jen rozhodující sloupce, zbytek zapne volba „všechny sloupce“
  const headsOf=()=>x('classTable').children[0].children[0].children[0].children.map(t=>text(t).trim());
  assert(!headsOf().includes('Druhý režim (přešk.)') && headsOf().includes('ΔBIC') && headsOf().includes('Orbita − polynom'),headsOf().join('|'));
  x('classAllCols').checked=true;x('classAllCols').onchange();
  const table=x('classTable').children[0], heads=headsOf();
  assert(heads.includes('ΔBIC přešk.') && heads.includes('χ²_red') && heads.includes('Druhý režim (přešk.)'),heads.join('|'));
  const first=table.children[1].children[0].children;
  assert.equal(first[heads.indexOf('Druhý režim (přešk.)')].textContent,'B');
  assert.equal(table.children[1].children[1].children[heads.indexOf('Druhý režim (přešk.)')].textContent,'=');
  x('classWarn').value='modediff';vm.runInContext('renderClasses()',ctx);
  assert.equal(x('classTable').children[0].children[1].children.length,1);x('classWarn').value='';
  await vm.runInContext("showClass('TIC_1')",ctx);
  for(let i=0;i<20;i++) await new Promise(r=>setImmediate(r));
  const detail=JSON.stringify(text(x('classBody')));
  // rozšířená kontrola periody: závěr, konkurenční minima a upozornění; tlačítko pošle zvolený počet oběhů
  for(const t of ['Kontrola periody','nejednoznačná','pokrývá jen 1.6 oběhu','−408','−102','mimo původní rozsah','není potvrzená orbita'].map(t=>t.replace('−','-'))) assert(detail.replace(/−/g,'-').includes(t),t+detail.slice(-1500));
  // naměřená data s přímkou: kreslí se až po rozbalení, jen jednou, s konkurenčními periodami
  {
    const s=x('classBody').children.find(n=>n.tagName==='DETAILS'&&text(n).includes('přímka a orbita')), count=()=>reqs.filter(r=>r.route==='/api/classification/lines').length;
    assert(s);assert.equal(count(),0);
    s.open=true;for(const f of s.listeners?.toggle||[]) f();
    await vm.runInContext("linesPlot('TIC_1',window.__box=document.createElement('div'))",ctx);
    const t=text(ctx.window.__box);
    assert.match(t,/Stejná data, jiné periody/);assert.match(t,/120s:F1/);assert.match(t,/1,[56]e-5/);
    assert(reqs.some(r=>r.route==='/api/classification/lines-plot'));
  }
  // zvolená perioda: tlačítka u konkurenčních period, vlastní perioda, zvolené fity a výměna hlavního fitu
  {
    const all=(n,f,out=[])=>{if(typeof n==='object'&&n) {if(f(n)) out.push(n);for(const c of n.children||[]) all(c,f,out);}return out;};
    const section=x('classBody').children.find(n=>n.tagName==='DETAILS'&&text(n).includes('Kontrola periody')), named=t=>all(section,n=>n.tagName==='BUTTON'&&text(n).trim()===t);
    assert.equal(named('Zobrazit').length,2);assert.equal(named('Nafitovat').length,2);      // u uložené periody se nefituje; druhé je vlastní perioda
    await named('Nafitovat')[0].onclick();
    let b=reqs.findLast(r=>r.route==='/api/start').body;assert.equal(b.kind,'period_fit');assert.equal(b.options.tic,'TIC_1');assert.equal(b.options.period,1620.8);assert(b.options.fit.includes('/fit_'),b.options.fit);
    running.splice(0,running.length);
    const n=reqs.length;await named('Zobrazit')[0].onclick();
    assert(reqs.slice(n).some(r=>r.route==='/api/classification/period-orbit'));assert.match(text(section),/není to potvrzená orbita/i);
    // přechod na jinou hvězdu zruší načítání i kreslení té opuštěné
    const signal=vm.runInContext('classLoads.signal',ctx);
    vm.runInContext('leaveClass()',ctx);assert.equal(signal.aborted,true);
    assert.deepEqual(reqs.findLast(r=>r.route==='/api/classification/leave').body.tic,'TIC_1');
  }
  x('periodCycles').value='0.8';await x('classPeriod').onclick();
  {const b=reqs.findLast(r=>r.route==='/api/start').body;assert.equal(b.kind,'period');assert.deepEqual(b.options,{tics:['TIC_1'],min_cycles:0.8});}
  // souhrn nahoře: hodnoty podle chyby, nesplněné a nevyhodnocené podmínky; sekce jsou rozbalovací
  const facts=text(x('classFacts'));
  assert(facts.includes('ΔBIC orbity') && facts.includes('Vynechání módu stabilní') && facts.includes('2P (400 d)'),facts);
  assert(text(x('verdictRisks')).includes('jednomu roku')&&text(x('verdictRisks')).includes('není falešná')&&text(x('verdictRisks')).includes('600s:F5'),text(x('verdictRisks')));
  assert(text(x('classFails')).includes('Všechny podmínky'),text(x('classFails')));
  assert(x('classBody').children.filter(n=>n.tagName==='DETAILS').length>=7);
  assert(detail.includes('1 z 1 splněno'),detail.slice(0,400));
  assert.match(detail,/chyby × 2.*ΔBIC = 2[\s ]?238.*druhém režimu.*návrh B/);
  // porovnání modelů (přímka, polynomy, orbita), periodogram, vynechání módu s ΔBIC
  assert.match(detail,/Porovnání modelů zpoždění.*polynom 2.*ΔBIC = −?-?12[,.]5.*dlouhoperiodickou/);
  assert.match(detail,/Graf modelů tu zatím není/);
  assert.match(detail,/P_LS = 400 d \(2P s fitem.*365[,.]3 d/);
  assert.doesNotMatch(detail,/přeskok|Odlehlé/i);
  assert(JSON.stringify(x('classBody').children).includes('přímka (H0)'),'řádek H0 v tabulce modelů');
  assert.match(detail,/Kontrola vynechání módu *stabilní/);
  const looTable=x('classBody').children.find(n=>n.tagName==='DETAILS'&&text(n).includes('úplný fit'));
  assert(looTable && /4.?000 \(60\)/u.test(JSON.stringify(looTable)) && JSON.stringify(looTable).includes('úplný fit'),JSON.stringify(looTable).match(/.{40}\(60\).{10}/));
  await x('classModels').onclick();
  {const b=reqs.findLast(r=>r.route==='/api/start').body;assert.equal(b.kind,'models');assert.deepEqual(b.options,{tics:['TIC_1']});}
  await x('classModelsAll').onclick();
  assert.deepEqual(reqs.findLast(r=>r.route==='/api/start').body.options,{tics:'all'});
  // zaškrtávání: hromadné kontroly jen pro zaškrtnuté, vynechání módu i pro B podle hodnocení, hotové se přeskočí
  {
    const rows=vm.runInContext('classData.rows',ctx), keep=rows.map(r=>({...r})), lastStart=()=>reqs.findLast(r=>r.route==='/api/start').body;
    const ask=ctx.window.confirm;ctx.window.confirm=()=>true;
    rows.push(...['TIC_3','TIC_4','TIC_5'].map(t=>({...rows[0],tic:t})));
    rows.forEach(r=>{r.fit=r.tic!=='TIC_2';r.loo='';});
    Object.assign(rows[2],{final:'B',rated:true});Object.assign(rows[3],{final:'B',proposal:'B',loo:'hotovo'});Object.assign(rows[4],{final:'D',proposal:'B',manual:true});
    vm.runInContext('renderClasses()',ctx);
    assert.match(x('classLooAll').textContent,/A a B ve filtru \(zbývá 1\)/);
    await x('classLooAll').onclick();assert.deepEqual(lastStart().options,{tics:['TIC_3']});
    x('classManual').value='rated';vm.runInContext('renderClasses()',ctx);assert.equal(vm.runInContext('filteredClasses.map(r=>r.tic).join()',ctx),'TIC_3');
    x('classManual').value='';vm.runInContext('renderClasses()',ctx);
    const tick=i=>x('classTable').children[0].children[1].children[i].children[0].children[0];
    tick(0).checked=true;tick(0).onchange();tick(3).checked=true;tick(3).onchange();
    assert.match(x('classHint').textContent,/zaškrtnuto 2/);assert.match(x('classLooAll').textContent,/zaškrtnutých \(zbývá 1\)/);assert.equal(x('classUncheck').hidden,false);
    await x('classLooAll').onclick();assert.deepEqual(lastStart().options,{tics:['TIC_1']});
    await x('classModelsAll').onclick();assert.deepEqual(lastStart().options,{tics:['TIC_1','TIC_4']});
    // kontrola periody: sloupec, filtr a hromadné tlačítko (A, B a C; platné výsledky přeskočí, zastaralé nabídne)
    x('classUncheck').onclick();
    const per=(code,label,P=null,d=null)=>({code,label,P,delta_chi2:d,cycles:P?1.6:null});
    rows[0].period=per('none','nespočteno');rows[2].period=per('longer','delší sedí lépe',1621,-407.9);rows[3].period=per('stale','zastaralé');rows[4].period=per('none','nespočteno');
    vm.runInContext('renderClasses()',ctx);
    assert.match(x('classPeriodAll').textContent,/A, B a C ve filtru \(zbývá 2\)/);
    await x('classPeriodAll').onclick();assert.equal(lastStart().kind,'period');assert.deepEqual(lastStart().options,{tics:['TIC_1','TIC_4']});
    assert.match(JSON.stringify(x('classTable')),/delší sedí lépe/);assert.match(JSON.stringify(x('classTable')),/1.?621 d · Δχ² -?−?407/u);
    x('classPeriodState').value='longer';vm.runInContext('renderClasses()',ctx);assert.equal(vm.runInContext('filteredClasses.map(r=>r.tic).join()',ctx),'TIC_3');
    x('classPeriodState').value='';rows[0].period=rows[3].period=per('ok','jednoznačná');vm.runInContext('renderClasses()',ctx);
    assert.match(x('classPeriodAll').textContent,/vše hotovo/);assert.equal(x('classPeriodAll').disabled,true);
    const all=x('classTable').children[0].children[0].children[0].children[0].children[0];
    all.checked=true;all.onchange();assert.equal(vm.runInContext('classChecked.size',ctx),5);
    x('classUncheck').onclick();assert.equal(vm.runInContext('classChecked.size',ctx),0);assert.match(x('classModelsAll').textContent,/všechny fity/);
    ctx.window.confirm=ask;rows.length=0;rows.push(...keep);vm.runInContext('renderClasses()',ctx);
  }
  x('classErrors').value='rescaled';await x('classErrors').onchange();
  const saved=reqs.findLast(r=>r.route==='/api/classification/rules').body.rules;
  assert.equal(saved.rescale_errors,true);assert.equal(saved.B.delta_bic_min,6);assert.equal(saved.manual_negative_review_as_D,true);
  assert.equal(x('classErrors').value,'rescaled');
  x('classErrors').value='rescaled';await x('classErrors').onchange();
  assert.equal(reqs.filter(r=>r.route==='/api/classification/rules').length,1,'stejný režim se znovu neukládá');
  // Vadný ruční záznam: přehled se ukáže s varováním
  classSummary.problems=['Neplatný verdikt TIC_9 v rucni_verdikty.csv. Řádek přeskočen.'];
  await vm.runInContext('loadClasses()',ctx);
  assert.equal(x('classProblems').hidden,false);
  assert.match(JSON.stringify(x('classProblems').children.map(n=>n.textContent||n.children.map(c=>c.textContent))),/TIC_9/);
  classSummary.problems=[];await vm.runInContext('loadClasses()',ctx);assert.equal(x('classProblems').hidden,true);
  // Obecná citlivost: výsledky a spuštění s volbami
  await vm.runInContext('loadSensitivity()',ctx);
  assert.match(x('sensHint').textContent,/10 z 12.*neúplné.*ΔBIC > 6.*zbývá ≈ 1,5 h \(pracovníků: 4\)/);
  const sens=JSON.stringify(x('sensBody').children.map(n=>JSON.stringify(n,(k,v)=>k==='attributes'?undefined:v)));
  for(const t of ['10 (9,5–10,6)','12,5 (11,8–13,4)','1 z 150','6,2 (6–7)','nedosaženo do 16','21,5','přeškálované','korelovaný šum']) assert(sens.includes(t),t+sens.slice(0,900));
  assert(sens.includes('≈ 49,5 s')&&sens.includes('≈ 61,9 s'),'převod na sekundy: Q·σ/√(N/2) pro N = 100, σ = 35 s');
  sensOld=true;await vm.runInContext('loadSensitivity()',ctx);
  assert.match(JSON.stringify(x('sensBody').children.map(n=>n.textContent)),/starší verze simulace/);assert.equal(x('sensBody').children.length,1);sensOld=false;
  x('sensReps').value='4';x('sensWorkers').value='3';x('sensSeed').value='2';x('sensEcc').checked=false;x('sensStars').checked=true;x('sensShape').value='general';x('sensT').value='900';x('sensW').value='12';x('sensM').value='4';
  await x('sensPilot').onclick();
  const sj=reqs.findLast(r=>r.route==='/api/start').body;
  assert.equal(sj.kind,'sensitivity');assert.deepEqual(sj.options,{reps:4,workers:3,seed:2,eccentric:false,stars:true,shape:'general',pilot:12,baseline:900,segment:12,modes:4});
  x('sensShape').value='sample';await x('sensPilot').onclick();
  assert.deepEqual(reqs.findLast(r=>r.route==='/api/start').body.options,{reps:4,workers:3,seed:2,eccentric:false,stars:true,shape:'sample',pilot:12});
  classSummary.rows=Array.from({length:3010},(_,i)=>({...classSummary.rows[0],tic:'TIC_'+(i+1),chi2r:i}));
  await vm.runInContext('loadClasses()',ctx);
  // řazení kliknutím na záhlaví: největší první, pak obráceně, pak původní pořadí
  const sortBy=name=>x('classTable').children[0].children[0].children[0].children.find(t=>text(t).includes(name)).children[0].onclick();
  const firstTic=()=>x('classTable').children[0].children[1].children[0].dataset.tic;
  sortBy('χ²_red');sortBy('χ²_red');assert.equal(firstTic(),'TIC_1');
  sortBy('χ²_red');assert.equal(vm.runInContext('classSort.key',ctx),'');
  sortBy('χ²_red');
  assert.equal(x('classTable').children[0].children[1].children.length,150);
  assert.equal(x('classTable').children[0].children[1].children[0].dataset.tic,'TIC_3010');
  vm.runInContext('classPage=20;renderClasses()',ctx);
  assert.equal(x('classTable').children[0].children[1].children.length,10);
  assert.equal(vm.runInContext('filteredClasses.length',ctx),3010);
  await vm.runInContext("switchProject('sever')",ctx);
  assert.equal(vm.runInContext('classData',ctx),null);
  assert.equal(x('classDetail').hidden,true);
  console.log('Frontend: klasifikace – volitelné přeškálování chyb, druhý režim, filtr a zrušení uloženého výběru ověřeny.');
  // Překreslení hotových grafů: vlastní úloha jen pro vybrané hvězdy, bez voleb výpočtu
  vm.runInContext("starChecked=new Set(['TIC_22'])",ctx);
  await vm.runInContext("starAction('replot')",ctx);
  {const b=reqs.findLast(r=>r.route==='/api/start').body;assert.equal(b.kind,'replot');assert.deepEqual(Object.keys(b.options),[]);assert.deepEqual(proj.targets,['22']);}
  await vm.runInContext("starAction('pm_replot')",ctx);
  {const b=reqs.findLast(r=>r.route==='/api/start').body;assert.equal(b.kind,'pm_replot');assert.deepEqual(Object.keys(b.options),[]);}
  // Starší fity: přehled, porovnání, odebrání; nastavení grafů
  {
    const last=route=>reqs.findLast(r=>r.route===route&&r.body).body, buttons=n=>[n,...n.children.flatMap(buttons)].filter(c=>c.tagName==='BUTTON');
    const box=new Node('div'), ask=ctx.window.confirm, c={removed:['F4'],added:[],delta_P:0.5,delta_P_sigma:0.3,delta_x:0,delta_x_sigma:0,delta_e:0,delta_e_sigma:0,ref:'orbita:120s/fit_b'};
    fits=[fit('fit_b','aktuální')];ctx.box=box;
    await vm.runInContext("fitHistory('TIC_1',box,()=>{})",ctx);assert.match(text(box),/má jen aktuální fit/);assert.equal(buttons(box).length,0);
    fits=[fit('fit_b','aktuální'),fit('fit_a','starší',{modes:['F1','F2','F4'],compare:c}),fit('fit_c','odebraný',{compare:c})];
    await vm.runInContext("fitHistory('TIC_1',box,d=>{window.seen=d.fits.length;})",ctx);assert.equal(ctx.window.seen,3);
    assert.deepEqual(buttons(box).map(b=>b.textContent),['Porovnat','Použít jako hlavní','Odebrat','Porovnat','Vrátit','Smazat natrvalo','Porovnání všech hvězd (CSV)']);
    buttons(box)[0].onclick();assert.match(text(box),/Vyřazené módy: F4\..*F4 má zázněje/);
    await buttons(box)[2].onclick();assert.deepEqual({...last('/api/fits')},{id:'sever',tic:'TIC_1',action:'remove',refs:['orbita:120s/fit_a']});
    ctx.window.confirm=()=>false;await buttons(box)[5].onclick();assert.equal(last('/api/fits').action,'remove','bez potvrzení se nemaže');
    ctx.window.confirm=()=>true;await buttons(box)[5].onclick();assert.deepEqual([last('/api/fits').action,...last('/api/fits').refs],['delete','odebrane:120s/fit_c']);
    vm.runInContext("starChecked=new Set(['TIC_22'])",ctx);await x('fitsCleanup').onclick();
    assert.deepEqual({...last('/api/fits/cleanup')},{id:'sever',tics:['TIC_22']});ctx.window.confirm=ask;
    vm.runInContext('openPlots()',ctx);assert.equal(x('pl-amplitude').value,'percent');assert.equal(x('pl-tags').checked,true);
    x('pl-delay').value='min';x('pl-app_warnings').checked=false;x('pll-delay').value='O − C';
    await x('plotsSave').onclick();const v=last('/api/plots').values;
    assert.deepEqual([v.delay,v.font,v.app_warnings,v.labels.delay],['min',10,false,'O − C']);assert.equal(vm.runInContext('showsWarnings()',ctx),false);
    await x('plotsSaveRedraw').onclick();assert.equal(last('/api/start').kind,'replot');
    vm.runInContext('starChecked=new Set()',ctx);
  }
  // Přehled nahoře, doporučený krok, řazení a pole Přidat hvězdy
  vm.runInContext(`starRows=[{tic:'TIC_1',next:'rate',next_text:'ohodnotit fit',issues:'',orbits:1,P_orb_days:300},{tic:'TIC_22',next:'review',next_text:'posoudit',issues:'',orbits:0},
    {tic:'TIC_3',next:'review',next_text:'posoudit',issues:'',orbits:1,P_orb_days:20}];starChecked=new Set();renderStars()`,ctx);
  assert.match(text(x('starCounts')),/2 čeká na revizi +1 fit k ohodnocení/);
  assert.match(x('starHintText').textContent,/Na ruční revizi čeká 2 hvězdy/);assert.equal(x('starHintNext').hidden,false);
  assert.equal(x('badge-review').textContent,'2');assert.equal(x('badge-fit').hidden,true);
  x('starCounts').children[0].onclick();
  assert.equal(x('starKind').value,'next_review');assert.equal(vm.runInContext('visibleStars.length',ctx),2);
  vm.runInContext(`starRows[1].multiples='120s: F3 ≈ 2×F1, F5 ≈ 3×F1; 20s: F3 ≈ 2×F1';starRows[1].review='120s: kandidát'`,ctx);
  assert.deepEqual([...vm.runInContext('multipleList(starRows[1])',ctx)],['F3 ≈ 2×F1','F5 ≈ 3×F1']);
  assert.equal(vm.runInContext('multipleCell(starRows[1]).textContent',ctx),'F3 ≈ 2×F1 +1');
  assert.equal(vm.runInContext('multipleCell(starRows[0]).textContent',ctx),'—');
  for(const kind of ['multiples','multiples_candidate']) {x('starKind').value=kind;vm.runInContext('filterStars()',ctx);assert.equal(vm.runInContext('visibleStars.map(r=>r.tic).join()',ctx),'TIC_22');}
  x('starKind').value='next_review';vm.runInContext('filterStars()',ctx);
  x('starsReset').onclick();
  const starHead=()=>x('starTable').children[0].children[0].children[0].children.find(t=>text(t).includes('Orbita')).children[0];
  starHead().onclick();
  assert.deepEqual(vm.runInContext('visibleStars.map(r=>r.tic)',ctx).join(),'TIC_3,TIC_1,TIC_22');      // bez orbity na konci
  x('starsReset').onclick();
  vm.runInContext("starChecked.add('TIC_22');renderStars()",ctx);
  assert.equal(x('starHintNext').hidden,true);
  x('starInput').value='555';                       // tlačítka v panelu Přidat berou napsané hvězdy, ne zaškrtnuté
  await vm.runInContext("starAction('download','typed')",ctx);
  assert.deepEqual(proj.targets,['555']);assert.equal(x('scopeClear').hidden,false);assert.equal(x('starInput').value,'');
  await vm.runInContext("starAction('complete',['TIC_3'])",ctx);assert.deepEqual(proj.targets,['3']);
  await x('scopeClear').onclick();assert.deepEqual(proj.targets,[]);assert.equal(x('scopeClear').hidden,true);
  // Zaokrouhlení podle chyby a trvání úlohy
  const m=v=>vm.runInContext(v,ctx);
  assert.equal(m('measured(260.249,0.315)'),'260,25 ± 0,32');assert.equal(m('measured(161.165,1.12)'),'161,2 ± 1,1');
  assert.equal(m('measured(5,null)'),'5');assert.equal(m('measured(null,1)'),'—');assert.equal(m('duration(5025)'),'1 h 23 min');
  await vm.runInContext('loadStars()',ctx);
  // Odebrání hvězd: potvrzení upozorní na zaškrtnuté hvězdy mimo filtr (dřív chyba „hidden is not defined“)
  vm.runInContext("starChecked=new Set(['TIC_1','TIC_22'])",ctx);
  x('starFilter').value='22';vm.runInContext('renderStars()',ctx);
  assert.match(x('starSelection').textContent,/mimo filtr 1/);
  let asked='';globals.window.confirm=m=>{asked=m;return false;};
  await vm.runInContext('removeStars()',ctx);
  assert.match(asked,/Odebrat z projektu 2 hvězdy\?\nVýběr zahrnuje i hvězdy mimo filtr \(1\)/);
  globals.window.confirm=()=>{throw new Error('Filtered run unexpectedly requests confirmation.');};
  x('starFilter').value='';vm.runInContext("starChecked=new Set()",ctx);vm.runInContext('renderStars()',ctx);
  console.log('Frontend: knihovna hvězd – seznam, akce nad zaškrtnutými i napsanými hvězdami a import ověřeny.');
  console.log('Frontend: jedno TIC, automatické načtení TXT a volby analýzy ověřeny.');
})().catch(err=>{console.error(err);process.exitCode=1;});
