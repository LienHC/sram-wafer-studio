// Lot Database workspace, using the Studio desktop bridge and chart export controls.
const lotState = {catalog:null, context:'', subtitle:'', result:null, chart:'box', request:0, catalogRequest:0, lots:[], hues:new Map(), active:null, selection:null};
const lotMetric = {CURRENT:'Current',FBC:'Fail Bit Count',VMIN:'Vmin','FBC by BLK':'FBC by BLK'};
const lotNumber = value => Number(value).toLocaleString('en-US',{maximumSignificantDigits:5});
const lotWafer = value => '#'+String(value).padStart(2,'0');
const testVersionLabel = value => value==null?'Version not recorded':value==='Unknown'?'Unknown version':'Ver.'+value;
const sameLotCard = (a,b) => a!=null&&b!=null&&a.lot===b.lot&&a.version===b.version;
const lotSeriesKey = ({version,tno,kind}) => JSON.stringify([version,tno,kind]);
const lotStageLabel = source => source.wt==null?'STEP '+source.step:'WT'+source.wt;

function lotOptions(select, rows, selected) {
  select.replaceChildren(...rows.map(([value,label])=>{
    const option=el('option',label);option.value=value;return option;
  }));
  if(rows.some(([value])=>String(value)===String(selected)))select.value=selected;
}

async function refreshLot(preferred) {
  const revision=++lotState.catalogRequest;
  const overview=await api('lot-catalog',{});
  if(revision!==lotState.catalogRequest)return;
  $('lot-location').textContent=overview.folder;
  $('lot-empty').hidden=!!overview.lots.length;
  $('lot-workspace').hidden=!overview.lots.length;
  lotState.lots=overview.lots;
  lotState.hues=new Map([...new Set(overview.lots.map(item=>item.lot))].map((lot,index)=>[lot,index*137.508%360]));
  await loadTestFlows(overview.versions);
  if(revision!==lotState.catalogRequest||!overview.lots.length)return;
  const key=preferred?{lot:preferred.lot.slice(0,6).toUpperCase(),version:preferred.version}:null;
  const active=overview.lots.find(item=>sameLotCard(item,key))||
    overview.lots.find(item=>sameLotCard(item,lotState.active))||overview.lots[0];
  await selectLot(active);
}

function paintLotCards(){
  put('lot-cards',...lotState.lots.map(item=>{
    const button=el('button',null,'lot-card');
    button.dataset.lot=item.lot;
    button.dataset.version=item.version??'';
    button.style.setProperty('--lot-hue',String(lotState.hues.get(item.lot)));
    button.setAttribute('aria-pressed',String(sameLotCard(item,lotState.active)));
    button.append(el('strong',item.lot+' · '+testVersionLabel(item.version)),
      el('span',item.wafers+(item.wafers===1?' wafer':' wafers')));
    button.onclick=safe(async event=>{
      await selectLot(item);
      if(event.detail===0)$('lot-cards').querySelector('[aria-pressed=true]')?.focus();
    });
    return button;
  }));
}

async function selectLot(lot) {
  const revision=++lotState.catalogRequest;
  if(!sameLotCard(lot,lotState.active)){
    ++lotState.request;
    lotState.selection=null;
    lotState.catalog=null;
    $('lot-step').value='';
    $('lot-scope').hidden=true;
    put('lot-result');
  }
  lotState.active=lot;
  paintLotCards();
  const detail=await api('lot-catalog',{key:lot.lot});
  if(revision!==lotState.catalogRequest)return;
  lotState.catalog=detail;
  $('lot-scope').hidden=false;
  await changeLotWafers();
}

function scopedLotRows(rows){
  return rows.filter(row=>row.version===lotState.active.version);
}

function lotWafers(){
  return [...new Set([...scopedLotRows(lotState.catalog.sources).map(row=>row.wafer),
    ...scopedLotRows(lotState.catalog.outputs).flatMap(row=>row.wafers)])].sort((a,b)=>a-b);
}

function selectedLotWafers(){
  const wafers=lotWafers();
  return lotState.selection===null?wafers:wafers.filter(wafer=>lotState.selection.has(wafer));
}

function paintWaferCards(){
  const wafers=lotWafers(),chosen=selectedLotWafers();
  $('lot-scope').style.setProperty('--lot-hue',String(lotState.hues.get(lotState.active.lot)));
  $('lot-wafer-count').textContent=chosen.length+' / '+wafers.length+' wafers selected';
  put('lot-wafer-cards',...wafers.map(wafer=>{
    const button=el('button',lotWafer(wafer),'lot-wafer');
    button.dataset.wafer=wafer;
    button.setAttribute('aria-pressed',String(chosen.includes(wafer)));
    button.onclick=safe(async event=>{
      const selection=new Set(event.shiftKey?[wafer]:selectedLotWafers());
      if(!event.shiftKey) {
        if(selection.has(wafer))selection.delete(wafer);
        else selection.add(wafer);
      }
      lotState.selection=selection;
      await changeLotWafers();
      if(event.detail===0)document.querySelector('#lot-wafer-cards [data-wafer="'+wafer+'"]')?.focus();
    });
    return button;
  }));
}

function paintLotFiles(){
  const chosen=new Set(selectedLotWafers());
  const sources=scopedLotRows(lotState.catalog.sources).filter(source=>chosen.has(source.wafer)).map(source=>{
    const row=el('div',null,'lot-source-row'), identity=el('div');
    identity.append(el('strong',source.filename),el('small',[
      source.lot,lotWafer(source.wafer),lotStageLabel(source),testVersionLabel(source.version),lotNumber(source.size/1024)+' KiB'
    ].filter(Boolean).join(' · ')));
    const button=el('button','Export original','quiet');
    button.onclick=safe(async()=>{
      const result=await api('lot-export-source',{id:source.id});
      notice('Saved '+result.path);
      await selectLot(lotState.active);
    });
    row.append(identity,button);
    return row;
  });
  put('lot-sources',...(sources.length?sources:[el('p','No archived ASC for the selected wafers.','lot-chart-note')]));
  const outputs=scopedLotRows(lotState.catalog.outputs).filter(report=>report.wafers.some(wafer=>chosen.has(wafer))).map(report=>{
    const row=el('div',null,'lot-source-row'), identity=el('div');
    identity.append(el('strong',report.name),el('small',[report.function.replaceAll('_',' '),
      report.version?testVersionLabel(report.version):'',report.wafers.map(lotWafer).join(', ')].filter(Boolean).join(' · ')));
    const button=el('button','Open file','quiet');
    button.onclick=safe(()=>api('lot-output-open',{id:report.id}));
    row.append(identity,button);
    return row;
  });
  put('lot-outputs',...(outputs.length?outputs:[el('p','No saved output for the selected wafers.','lot-chart-note')]));
}

function filteredLotSources() {
  const wafers=new Set(selectedLotWafers()),step=$('lot-step').value;
  return scopedLotRows(lotState.catalog.sources).filter(row=>wafers.has(row.wafer)&&(!step||String(row.step)===step));
}

async function changeLotWafers() {
  paintWaferCards();
  paintLotFiles();
  const wafers=new Set(selectedLotWafers()),stages=new Map();
  for(const source of scopedLotRows(lotState.catalog.sources)) {
    if(!wafers.has(source.wafer))continue;
    if(!stages.has(source.step))stages.set(source.step,new Set());
    stages.get(source.step).add(lotStageLabel(source));
  }
  const choices=[...stages].sort(([a],[b])=>a-b).map(([step,labels])=>
    [step,labels.size===1?[...labels][0]:'STEP '+step]);
  lotOptions($('lot-step'),[['','All stages'],...choices],$('lot-step').value);
  await updateLotSeries();
}

async function updateLotSeries() {
  const sources=new Map(filteredLotSources().map(source=>[source.id,source]));
  const indexes=new Map();
  for(const [version,config] of Object.entries(testFlowState.flows)){
    indexes.set(version,new Map(config.rows.map((row,index)=>[row.tno,{index,name:row.name}])));
  }
  const list=lotState.catalog.series.flatMap(row=>{
    const source=sources.get(row.source);
    if(!source)return [];
    const index=indexes.get(source.version==='Unknown'?'':source.version);
    if(index&&!index.has(row.tno))return [];
    return [{...row,version:source.version,entry:index?.get(row.tno)}];
  });
  const series=new Map(list.map(row=>[lotSeriesKey(row),row]));
  const choices=[...series].sort(([,a],[,b])=>a.version.localeCompare(b.version)||
    (a.entry?.index??a.tno)-(b.entry?.index??b.tno));
  lotOptions($('lot-series'),choices.map(([key,row])=>[key,[
    'TNO '+row.tno,row.entry?.name,lotMetric[row.kind]
  ].filter(Boolean).join(' · ')]),$('lot-series').value);
  await loadLotDistribution();
}

async function loadLotDistribution() {
  const revision=++lotState.request;
  const series=$('lot-series').value;
  lotState.result=null;
  const [version,tno,kind]=series?JSON.parse(series):[null,null,null];
  $('lot-blk-label').hidden=kind!=='FBC by BLK';
  if(!series) {
    put('lot-result',el('p','This selection has no archived CURRENT, FCNTD, Vmin or FBC by BLK records.','card empty'));
    return;
  }
  const key=lotState.active.lot,wafers=selectedLotWafers(),step=$('lot-step').value;
  const blk=kind==='FBC by BLK'?$('lot-blk').value:'';
  const sourceIds=new Set(lotState.catalog.series.filter(row=>row.tno===tno&&row.kind===kind).map(row=>row.source));
  const sources=filteredLotSources().filter(row=>row.version===version&&sourceIds.has(row.id));
  const includedWafers=[...new Set(sources.map(source=>source.wafer))];
  const stages=[...new Set(sources.map(lotStageLabel))].sort((a,b)=>a.localeCompare(b,'en',{numeric:true}));
  const waferLabel=includedWafers.length===1?key+lotWafer(includedWafers[0]):key+' · '+includedWafers.length+' wafers';
  const subtitle=[waferLabel,stages.join('-'),testVersionLabel(version)].filter(Boolean).join(' ');
  const scope=[subtitle,'TNO '+tno,lotMetric[kind],
    kind==='FBC by BLK'?(blk?'BLK '+blk:'All blocks'):''].filter(Boolean).join(' · ');
  put('lot-result',el('p','Calculating distributions…','card empty'));
  try {
    const result=await api('lot-distribution',{key,version,wafers,step,tno,kind,blk});
    if(revision!==lotState.request)return;
    lotState.context=scope;
    lotState.subtitle=subtitle;
    lotState.chartScope={lot_key:key,version,wafers:includedWafers};
    lotState.result=result;
    renderLotResult();
  }catch(error){
    if(revision!==lotState.request)return;
    put('lot-result',el('p',error.message,'card empty'));
    throw error;
  }
}

function lotCanvas(label,height,unit,range,left=178) {
  const width=860,right=832,top=23,bottom=height-50;
  const svg=exportSvgNode('svg',{viewBox:'0 0 '+width+' '+height,role:'img','aria-label':label});
  svg.dataset.lotContext=lotState.context;
  svg.dataset.lotExport=JSON.stringify(lotState.chartScope);
  const add=(tag,attrs,text,parent=svg)=>{
    const node=exportSvgNode(tag,attrs,text);parent.append(node);return node;
  };
  add('title',{},label);
  const [min,max]=range;
  const x=value=>left+(value-min)/(max-min)*(right-left);
  for(let i=0;i<=5;i++){
    const value=min+(max-min)*i/5;
    const px=x(value);
    add('line',{x1:px,y1:top,x2:px,y2:bottom,class:'chart-grid'});
    add('text',{x:px,y:bottom+20,'text-anchor':'middle',class:'chart-label'},lotNumber(value));
  }
  add('line',{x1:left,y1:bottom,x2:right,y2:bottom,class:'chart-axis'});
  add('text',{x:(left+right)/2,y:height-8,'text-anchor':'middle',class:'chart-label chart-axis-title'},unit);
  return {svg,add,x,left,right,top,bottom,min,max};
}

function lotRange(min,max,extra=.04){
  const pad=min===max?Math.max(Math.abs(min)*.04,.001):(max-min)*extra;
  return [min-pad,max+pad];
}

function lotPoint(graph,tag,attrs,label) {
  const node=graph.add(tag,{...attrs,tabindex:0,'aria-label':label});
  graph.add('title',{},label,node);
}

function lotBox(result){
  const leftPadding=Math.min(282,Math.max(178,...result.groups.map(group=>group.label.length*7.8+20)));
  const graph=lotCanvas('Box plot',Math.max(185,result.groups.length*39+80),result.unit,
    lotRange(result.stats.min,result.stats.max),leftPadding);
  const {add,x,left,top}=graph;
  result.groups.forEach((group,i)=>{
    const y=top+19+i*39;
    add('text',{x:left-10,y:y+5,'text-anchor':'end',class:'chart-label'},group.label);
    const attrs={stroke:'#345B73','stroke-width':2};
    add('line',{...attrs,x1:x(group.low),x2:x(group.high),y1:y,y2:y});
    for(const q of [group.low,group.high])add('line',{...attrs,x1:x(q),x2:x(q),y1:y-7,y2:y+7});
    lotPoint(graph,'rect',{...attrs,x:x(group.q1),y:y-10,width:Math.max(1,x(group.q3)-x(group.q1)),height:20,fill:'#C1E2DC'},
      group.label+' · n='+group.n+' · Q1 '+lotNumber(group.q1)+' · median '+lotNumber(group.median)+' · Q3 '+lotNumber(group.q3));
    add('line',{...attrs,x1:x(group.median),x2:x(group.median),y1:y-10,y2:y+10,stroke:'#106759','stroke-width':3});
    for(const [value,count] of group.markers){
      lotPoint(graph,'circle',{cx:x(value),cy:y,r:3.3,fill:'#C86A38'},lotNumber(value)+' · '+count+(count===1?' observation':' observations'));
    }
  });
  return graph.svg;
}

function lotY(graph,max,label,fmt){
  const {add,left,right,top,bottom}=graph;
  const y=value=>bottom-value/max*(bottom-top);
  add('line',{x1:left,y1:top,x2:left,y2:bottom,class:'chart-axis'});
  add('text',{x:left,y:top-7,'text-anchor':'start',class:'chart-label chart-axis-title'},label);
  const ticks=max<5?max:5;
  for(let i=0;i<=ticks;i++){
    const value=max*i/ticks;
    add('line',{x1:left,y1:y(value),x2:right,y2:y(value),class:'chart-grid'});
    add('text',{x:left-12,y:y(value)+4,'text-anchor':'end',class:'chart-label'},fmt(value));
  }
  return y;
}

function lotHistogram(result){
  const {histogram,stats}=result;
  const {bins,exact,curve=[]}=histogram;
  const graph=lotCanvas('Histogram',278,result.unit,lotRange(stats.min,stats.max,.055));
  const top=Math.max(...bins.map(bin=>bin.count),...curve.map(pair=>pair[1]));
  const cap=top<5?Math.ceil(top):Math.ceil(top/5)*5;
  const y=lotY(graph,cap,'Count',value=>lotNumber(value));
  for(const bin of bins){
    const width=exact?Math.min(16,520/bins.length):Math.max(1,graph.x(bin.right)-graph.x(bin.left)-1);
    const x=exact?graph.x(bin.x)-width/2:graph.x(bin.left);
    const label=exact?lotNumber(bin.x):lotNumber(bin.left)+' to '+lotNumber(bin.right);
    if(bin.count)lotPoint(graph,'rect',{x,y:y(bin.count),width,height:graph.bottom-y(bin.count),fill:'#5289A3'},label+' · '+bin.count);
  }
  if(curve.length)graph.add('polyline',{points:curve.map(([value,count])=>graph.x(value)+','+y(count)).join(' '),
    fill:'none',stroke:'#A44C43','stroke-width':2.4,'aria-label':'Normal fit'});
  return graph.svg;
}

function lotEcdf(result){
  const graph=lotCanvas('Empirical cumulative distribution',278,result.unit,lotRange(result.stats.min,result.stats.max));
  const y=lotY(graph,100,'Cumulative',value=>value+'%');
  const x=graph.x;
  let path='M '+graph.left+' '+graph.bottom;
  for(const [value,probability] of result.ecdf)path+=' H '+x(value)+' V '+y(probability*100);
  path+=' H '+graph.right;
  graph.add('path',{d:path,fill:'none',stroke:'#126B61','stroke-width':2.5});
  return graph.svg;
}

function lotChartCard(result){
  const card=el('section',null,'card lot-plot');
  const header=el('div',null,'toolbar');
  const tabs=el('div',null,'chips');
  for(const [mode,label] of [['box','Box plot'],['hist','Histogram'],['ecdf','ECDF']]){
    const button=el('button',label,mode===lotState.chart?'active':'');
    button.setAttribute('aria-pressed',mode===lotState.chart?'true':'false');
    button.onclick=()=>{lotState.chart=mode;renderLotResult();};
    tabs.append(button);
  }
  const chart=lotState.chart==='hist'?lotHistogram(result):lotState.chart==='ecdf'?lotEcdf(result):lotBox(result);
  const title=chart.getAttribute('aria-label');
  header.append(tabs,chartExportActions(chart,title));
  const scroll=el('div',null,'lot-plot-scroll');
  scroll.append(chart);
  const notes={
    box:'Whiskers cover observed values within 1.5 × IQR. Orange points mark observations outside the fences.'+
      (result.groups.some(group=>group.markers_reduced)?' The plot shows the lowest and highest outlier values when a group has over 100 distinct outliers.':''),
    hist:result.histogram.curve?.length?'Blue bars show observed counts. The red line is a fitted normal curve on the same count scale.':
      result.kind==='CURRENT'?'Observed counts. The normal curve requires at least eight values, four distinct values and nonzero spread.':
      'Observed counts. FBC counts and stepped Vmin measurements are shown without a normal fit.',
    ecdf:'Percent of observations at or below each value.'+(result.ecdf_reduced?' The display retains a subset of exact ECDF points.':'')
  };
  card.append(header);
  if(lotState.chart==='hist'){
    const heading=el('div',null,'lot-chart-heading');
    heading.append(el('h3','Histogram'),el('p',lotState.subtitle,'lot-chart-subtitle'));
    chart.setAttribute('aria-description',lotState.subtitle);
    card.append(heading);
  }
  card.append(scroll,el('p',notes[lotState.chart],'lot-chart-note'));
  return card;
}

function lotSummary(result){
  const card=el('section',null,'card lot-summary');
  const metrics=el('div',null,'lot-metrics');
  for(const [label,value] of [['Observations',nfmt.format(result.stats.n)],['Median',lotNumber(result.stats.median)+' '+result.unit],
    ['P95',lotNumber(result.stats.p95)+' '+result.unit],['IQR',lotNumber(result.stats.q3-result.stats.q1)+' '+result.unit]]){
    const tile=el('div');
    tile.append(el('span',label),el('strong',value));
    metrics.append(tile);
  }
  card.append(metrics);
  const table=el('table'),head=el('thead'),headRow=el('tr'),body=el('tbody'),scroll=el('div',null,'table-scroll lot-summary-table');
  for(const name of ['Wafer / Stage','N','Min','Q1','Median','Q3','P95','Max','Mean','SD','Outliers'])headRow.append(el('th',name));
  head.append(headRow);
  for(const group of result.groups){
    const row=el('tr');
    for(const value of [group.label,nfmt.format(group.n),...[group.min,group.q1,group.median,group.q3,group.p95,group.max,group.mean,group.sd].map(lotNumber),nfmt.format(group.outliers)])
      row.append(el('td',value));
    body.append(row);
  }
  table.append(head,body);scroll.append(table);card.append(scroll);
  return card;
}

function renderLotResult(){
  const result=lotState.result;
  if(!result)return;
  const excluded=Object.entries(result.excluded).map(([reason,count])=>reason+' '+nfmt.format(count));
  const note=excluded.length?el('p','Excluded codes · '+excluded.join(' · '),'lot-chart-note'):null;
  if(!result.stats){
    put('lot-result',el('p','No numeric observations for this selection.','card empty'),...(note?[note]:[]));
    return;
  }
  put('lot-result',lotChartCard(result),lotSummary(result),...(note?[note]:[]));
}

lotOptions($('lot-blk'),[['','All blocks'],...Array.from({length:256},(_,b)=>[b,'BLK '+b])],'');
$('lot-all-wafers').onclick=safe(async()=>{
  lotState.selection=null;
  await changeLotWafers();
});
$('lot-step').onchange=safe(updateLotSeries);
$('lot-series').onchange=$('lot-blk').onchange=safe(loadLotDistribution);
$('lot-folder').onclick=safe(()=>api('lot-folder',{}));
$('lot-import').onclick=safe(async()=>{
  const result=await api('pick',{kind:'lot-asc'});
  if(!result.paths.length)return;
  s.measurement=result.paths;
  renderFiles('measurement');
  $('lot-import-queue').open=true;
});
