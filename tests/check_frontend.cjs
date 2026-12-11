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

const result=obj=>new Response(JSON.stringify(obj),{headers:{'Content-Type':'application/json'}});
const req=async (url,opt)=>{
  const u=new URL(url,'http://127.0.0.1:8765/'),body=opt?.body?JSON.parse(opt.body):undefined;
  reqs.push({route:u.pathname,body,headers:opt?.headers});
  if(u.pathname==='/api/projects')return result({sever:proj});
  if(u.pathname==='/api/state')return result({paths:proj,tables:{},analysis_used:proj.analysis+'/vyber',candidate_path:proj.review+'/kandidati_pro_fit.csv',
    data_exists:true,scoped_pm_exists:false,review_is_union:false,orbit_dirs:[proj.orbits],library});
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
  if(u.pathname==='/api/start'){
    const j={id:'test',title:body.kind,project:body.id,status:'running',role:'job',age:0,log:[],output:''};
    running.splice(0,1,j);return result(j);
  }
  throw new Error('Unexpected request: '+url);
};
const globals={console,URL,URLSearchParams,TextDecoder,fetch:req,setTimeout,clearTimeout,setInterval:()=>{},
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
  console.log('Frontend: knihovna hvězd – seznam, akce nad zaškrtnutými i napsanými hvězdami a import ověřeny.');
  console.log('Frontend: jedno TIC, automatické načtení TXT a volby analýzy ověřeny.');
})().catch(err=>{console.error(err);process.exitCode=1;});
