// LOT Database workspace, using the Studio desktop bridge and chart export controls.
const lotState = {catalog:null, context:'', result:null, chart:'box', request:0, catalogRequest:0};
const lotMetric = {CURRENT:'Current',FBC:'Fail Bit Count',VMIN:'Vmin','FBC by BLK':'FBC by BLK'};
const lotNumber = value => Number(value).toLocaleString('en-US',{maximumSignificantDigits:5});
const lotWafer = value => '#'+String(value).padStart(2,'0');
const lotSeriesKey = ({tno,kind}) => JSON.stringify([tno,kind]);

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
  if(!overview.lots.length)return;
  const previous=$('lot-key').value;
  lotOptions($('lot-key'),overview.lots.map(({lot,files})=>[lot,lot+' · '+files+(files===1?' file':' files')]),preferred||previous);
  await selectLot();
}

async function selectLot() {
  const revision=++lotState.catalogRequest;
  const lot=$('lot-key').value;
  const detail=await api('lot-catalog',{lot});
  if(revision!==lotState.catalogRequest)return;
  lotState.catalog=detail;
  const wafers=[...new Set(detail.sources.map(row=>row.wafer))];
  lotOptions($('lot-wafer'),[['','All wafers'],...wafers.map(w=>[w,lotWafer(w)])],$('lot-wafer').value);
  const sourceRows=detail.sources.map(source=>{
    const row=el('div',null,'lot-source-row');
    const identity=el('div');
    identity.append(el('strong',source.filename),el('small',[
      lotWafer(source.wafer),source.wt==null?'':'WT'+source.wt,'STEP '+source.step,
      source.version==='Unknown'?'':'Ver '+source.version,lotNumber(source.size/1024)+' KiB'
    ].filter(Boolean).join(' · ')));
    const button=el('button','Export original','quiet');
    button.onclick=safe(async()=>{
      const result=await api('lot-export-source',{id:source.id});
      if(!result.cancelled)notice('Exported '+result.path);
    });
    row.append(identity,button);
    return row;
  });
  put('lot-sources',...sourceRows);
  await changeLotWafer();
}

function filteredLotSources() {
  const wafer=$('lot-wafer').value,step=$('lot-step').value;
  return lotState.catalog.sources.filter(row=>(!wafer||String(row.wafer)===wafer)&&(!step||String(row.step)===step));
}

async function changeLotWafer() {
  if(!lotState.catalog)return;
  const wafer=$('lot-wafer').value;
  const stages=new Map();
  for(const source of lotState.catalog.sources) {
    if(wafer&&String(source.wafer)!==wafer)continue;
    if(!stages.has(source.step))stages.set(source.step,new Set());
    stages.get(source.step).add(source.wt);
  }
  const options=[...stages].sort(([a],[b])=>a-b).map(([step,labels])=>{
    const wt=labels.size===1?[...labels][0]:null;
    return [step,(wt==null?'':'WT'+wt+' · ')+'STEP '+step];
  });
  lotOptions($('lot-step'),[['','All stages'],...options],$('lot-step').value);
  await updateLotSeries();
}

async function updateLotSeries() {
  const sources=new Set(filteredLotSources().map(source=>source.id));
  const series=new Map(lotState.catalog.series.filter(row=>sources.has(row.source)).map(row=>[lotSeriesKey(row),row]));
  lotOptions($('lot-series'),[...series].map(([key,row])=>[key,'TNO '+row.tno+' · '+lotMetric[row.kind]]),$('lot-series').value);
  await loadLotDistribution();
}

async function loadLotDistribution() {
  const revision=++lotState.request;
  const series=$('lot-series').value;
  lotState.result=null;
  const [tno,kind]=series?JSON.parse(series):[null,null];
  $('lot-blk-label').hidden=kind!=='FBC by BLK';
  if(!series) {
    put('lot-result',el('p','This selection has no CURRENT, FCNTD, Vmin or FBC by BLK records. The source ASC is still archived.','card empty'));
    return;
  }
  const lot=$('lot-key').value,wafer=$('lot-wafer').value,step=$('lot-step').value;
  const blk=kind==='FBC by BLK'?$('lot-blk').value:'';
  const scope=[lot,wafer?lotWafer(wafer):'All wafers',step?'STEP '+step:'All stages',
    'TNO '+tno,lotMetric[kind],kind==='FBC by BLK'?(blk?'BLK '+blk:'All blocks'):''].filter(Boolean).join(' · ');
  put('lot-result',el('p','Calculating distributions…','card empty'));
  try {
    const result=await api('lot-distribution',{lot,wafer,step,tno,kind,blk});
    if(revision!==lotState.request)return;
    lotState.context=scope;
    lotState.result=result;
    renderLotResult();
  }catch(error){
    if(revision!==lotState.request)return;
    put('lot-result',el('p',error.message,'card empty'));
    throw error;
  }
}

function lotCanvas(label,height,unit,range) {
  const width=860,left=178,right=832,top=23,bottom=height-50;
  const svg=exportSvgNode('svg',{viewBox:'0 0 '+width+' '+height,role:'img','aria-label':label});
  svg.dataset.lotContext=lotState.context;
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
  const graph=lotCanvas('Box plot',Math.max(185,result.groups.length*39+80),result.unit,lotRange(result.stats.min,result.stats.max));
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
  const graph=lotCanvas(exact?'Observed frequencies':'Histogram',278,result.unit,lotRange(stats.min,stats.max,.055));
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
  card.append(header,scroll,el('p',notes[lotState.chart],'lot-chart-note'));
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
$('lot-key').onchange=safe(selectLot);
$('lot-wafer').onchange=safe(changeLotWafer);
$('lot-step').onchange=safe(updateLotSeries);
$('lot-series').onchange=$('lot-blk').onchange=safe(loadLotDistribution);
$('lot-folder').onclick=safe(()=>api('lot-folder',{}));
$('lot-import').onclick=safe(async()=>{
  const result=await api('pick',{kind:'lot-asc'});
  if(result.paths.length)await run('lot-import',{path:result.paths[0]});
});
