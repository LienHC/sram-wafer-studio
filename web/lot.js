// Lot Database workspace, using the Studio desktop bridge and chart export controls.
const lotState = {catalog:null,context:'',subtitle:'',result:null,chart:'box',request:0,catalogRequest:0,
  lots:[],hues:new Map(),selected:null,waferChoices:new Map(),measurements:new Map(),catalogCache:new Map(),
  cardButtons:null,waferLayout:'',waferButtons:new Map(),timer:null,queued:null,chartBusy:false};
const lotMetric = {CURRENT:'Current',FBC:'Fail Bit Count',VMIN:'Vmin','FBC by BLK':'FBC by BLK'};
const lotNumber = value => Number(value).toLocaleString('en-US',{maximumSignificantDigits:5});
const lotWafer = value => '#'+String(value).padStart(2,'0');
const testVersionLabel = value => value==null?'Version not recorded':value==='Unknown'?'Unknown version':'Ver.'+value;
const lotCardId = (lot,version) => JSON.stringify([lot,version]);
const lotPrefix = value => value.trim().slice(0,6).toUpperCase();
const lotCardTitle = (lot,version) => lot+' · '+testVersionLabel(version);
const lotStageLabel = source => source.wt==null?'STEP '+source.step:'WT'+source.wt;
const sourceCardId = source => lotCardId(lotPrefix(source.lot),source.version);
const selectedLotCards = () => lotState.lots.filter(item=>lotState.selected.has(lotCardId(item.lot,item.version)));
const numericOrder = (a,b) => a.localeCompare(b,'en',{numeric:true});

function lotOptions(select, rows, selected) {
  select.replaceChildren(...rows.map(([value,label])=>{
    const option=el('option',label);option.value=value;return option;
  }));
  if(rows.some(([value])=>String(value)===String(selected)))select.value=selected;
}

function toggleCard(set,id) {
  if(set.has(id))set.delete(id);
  else set.add(id);
}

function bindLotSelection(button,id,change){
  let pointer=null;
  button.dataset.selectionId=id;
  button.onpointerdown=event=>{pointer={alt:event.altKey,shift:event.shiftKey};};
  button.onpointercancel=()=>{pointer=null;};
  const select=safe(async event=>{
    const modifiers=event.detail===0?null:pointer;
    pointer=null;
    const shift=event.shiftKey||modifiers?.shift;
    const alt=event.altKey||modifiers?.alt;
    await change(shift||(!alt&&$('lot-select-mode').value==='only'));
    if(event.detail===0||event.type==='keydown')
      [...$('lot-workspace').querySelectorAll('[data-selection-id]')].find(card=>card.dataset.selectionId===id)?.focus();
  });
  button.onclick=select;
  button.onkeydown=event=>{
    if((event.shiftKey||event.altKey)&&['Enter',' '].includes(event.key)){
      event.preventDefault();
      if(!event.repeat)select(event);
    }
  };
}

async function refreshLot(preferred) {
  const revision=++lotState.catalogRequest;
  const overview=await api('lot-catalog',{});
  if(revision!==lotState.catalogRequest)return;
  $('lot-location').textContent=overview.folder;
  $('lot-empty').hidden=!!overview.lots.length;
  $('lot-workspace').hidden=!overview.lots.length;
  lotState.lots=overview.lots;
  lotState.cardButtons=null;
  lotState.catalogCache.clear();
  $('lot-compact').disabled=s.busy||!overview.lots.length;
  lotState.hues=new Map([...new Set(overview.lots.map(item=>item.lot))].map((lot,index)=>[lot,index*137.508%360]));
  await loadTestFlows(overview.versions);
  if(revision!==lotState.catalogRequest||!overview.lots.length)return;
  const keys=overview.lots.map(item=>lotCardId(item.lot,item.version));
  const active=preferred?lotCardId(lotPrefix(preferred.lot),preferred.version):keys[0];
  lotState.selected=new Set(lotState.selected===null?[active]:[...lotState.selected].filter(id=>keys.includes(id)));
  if(preferred&&keys.includes(active))lotState.selected.add(active);
  await loadLotSelection();
}

function paintLotCards(){
  if(lotState.cardButtons){
    for(const [id,button] of lotState.cardButtons)
      button.setAttribute('aria-pressed',String(lotState.selected.has(id)));
    return;
  }
  lotState.cardButtons=new Map();
  put('lot-cards',...lotState.lots.map(item=>{
    const id=lotCardId(item.lot,item.version);
    const button=el('button',null,'lot-card');
    lotState.cardButtons.set(id,button);
    button.dataset.lot=item.lot;
    button.dataset.version=item.version??'';
    button.style.setProperty('--lot-hue',String(lotState.hues.get(item.lot)));
    button.setAttribute('aria-pressed',String(lotState.selected.has(id)));
    button.append(el('strong',lotCardTitle(item.lot,item.version)),
      el('span',item.wafers+(item.wafers===1?' wafer':' wafers')));
    bindLotSelection(button,id,async only=>{
      if(only){
        lotState.selected=new Set([id]);
        lotState.waferChoices.delete(id);
      }else{
        if(!lotState.selected.has(id))lotState.waferChoices.delete(id);
        toggleCard(lotState.selected,id);
      }
      await loadLotSelection();
    });
    return button;
  }));
}

function cacheLotDetails(keys,detail){
  const stores=new Map(keys.map(key=>[key,{sources:[],outputs:[],series:[]}]));
  const sources=new Map();
  for(const source of detail.sources){
    const bucket=stores.get(lotPrefix(source.lot));
    if(bucket){bucket.sources.push(source);sources.set(source.id,bucket);}
  }
  for(const row of detail.series)sources.get(row.source)?.series.push(row);
  for(const row of detail.outputs)stores.get(row.lot_key)?.outputs.push(row);
  for(const [key,bucket] of stores)lotState.catalogCache.set(key,bucket);
}

async function loadLotSelection(refresh=false){
  const revision=++lotState.catalogRequest;
  ++lotState.request;
  if(refresh)lotState.catalogCache.clear();
  paintLotCards();
  const cards=selectedLotCards();
  const keys=[...new Set(cards.map(card=>card.lot))];
  const missing=keys.filter(key=>!lotState.catalogCache.has(key));
  if(missing.length){
    $('lot-scope').setAttribute('aria-busy','true');
    for(const button of lotState.waferButtons.values())button.disabled=true;
    updatingLotChart(true);
    try{
      const detail=await api('lot-catalog',{keys:missing,details_only:true});
      if(revision!==lotState.catalogRequest)return;
      cacheLotDetails(missing,detail);
    }catch(error){
      if(revision!==lotState.catalogRequest)return;
      $('lot-scope').removeAttribute('aria-busy');
      for(const button of lotState.waferButtons.values())button.disabled=false;
      updatingLotChart(false);
      throw error;
    }
  }
  lotState.catalog={sources:[],outputs:[],series:[]};
  for(const key of keys){
    const entry=lotState.catalogCache.get(key);
    for(const field of ['sources','outputs','series'])
      lotState.catalog[field]=lotState.catalog[field].concat(entry[field]);
  }
  lotState.catalog.outputs.sort((a,b)=>b.id-a.id);
  lotState.waferGroups=lotWaferGroups();
  $('lot-scope').hidden=!cards.length;
  $('lot-scope').removeAttribute('aria-busy');
  await changeLotWafers();
}

function lotWaferGroups(){
  const sources=new Map(),outputs=new Map();
  for(const row of lotState.catalog.sources){
    const id=sourceCardId(row);
    if(!sources.has(id))sources.set(id,new Set());
    sources.get(id).add(row.wafer);
  }
  for(const row of lotState.catalog.outputs){
    const id=lotCardId(row.lot_key,row.version);
    if(!outputs.has(id))outputs.set(id,new Set());
    row.wafers.forEach(wafer=>outputs.get(id).add(wafer));
  }
  return selectedLotCards().map(card=>{
    const id=lotCardId(card.lot,card.version);
    const wafers=[...new Set([...(sources.get(id)||[]),...(outputs.get(id)||[])])].sort((a,b)=>a-b);
    return {card,id,wafers};
  });
}

function paintWaferCards(groups){
  const count=(field)=>groups.reduce((total,group)=>total+group[field].length,0);
  $('lot-wafer-count').textContent=count('chosen')+' / '+count('wafers')+' wafers selected';
  const layout=JSON.stringify(groups.map(({id,wafers})=>[id,wafers]));
  if(layout===lotState.waferLayout){
    for(const {id,wafers,chosen} of groups){
      const selected=new Set(chosen);
      for(const wafer of wafers){
        const button=lotState.waferButtons.get(JSON.stringify([id,wafer]));
        button.disabled=false;
        button.setAttribute('aria-pressed',String(selected.has(wafer)));
      }
    }
    return;
  }
  lotState.waferLayout=layout;
  lotState.waferButtons.clear();
  put('lot-wafer-cards',...groups.map(({card,id,wafers,chosen})=>{
    const group=el('div',null,'lot-wafer-group');
    const title=lotCardTitle(card.lot,card.version);
    group.setAttribute('role','group');
    group.setAttribute('aria-label',title);
    group.style.setProperty('--lot-hue',String(lotState.hues.get(card.lot)));
    group.append(el('span',title,'lot-wafer-group-name'));
    for(const wafer of wafers){
      const button=el('button',lotWafer(wafer),'lot-wafer');
      button.dataset.wafer=wafer;
      button.setAttribute('aria-pressed',String(chosen.includes(wafer)));
      const buttonId=JSON.stringify([id,wafer]);
      lotState.waferButtons.set(buttonId,button);
      bindLotSelection(button,buttonId,async only=>{
        if(only){
          for(const current of lotState.waferGroups)lotState.waferChoices.set(current.id,new Set());
          lotState.waferChoices.set(id,new Set([wafer]));
        }else{
          const selection=new Set(lotState.waferChoices.get(id)||wafers);
          toggleCard(selection,wafer);
          lotState.waferChoices.set(id,selection);
        }
        await changeLotWafers();
      });
      group.append(button);
    }
    return group;
  }));
}

function paintLotFiles(chosen){
  if($('lot-sources').parentElement.open){
    const sources=lotState.catalog.sources.filter(source=>chosen.get(sourceCardId(source))?.has(source.wafer)).map(source=>{
      const row=el('div',null,'lot-source-row'),identity=el('div');
      identity.append(el('strong',source.filename),el('small',[
        source.lot,lotWafer(source.wafer),lotStageLabel(source),testVersionLabel(source.version),lotNumber(source.size/1024)+' KiB'
      ].filter(Boolean).join(' · ')));
      const button=el('button','Export original','quiet');
      button.onclick=safe(async()=>{
        const result=await api('lot-export-source',{id:source.id});
        notice('Saved '+result.path);
        await loadLotSelection(true);
      });
      row.append(identity,button);
      return row;
    });
    put('lot-sources',...(sources.length?sources:[el('p','No archived ASC for the selected wafers.','lot-chart-note')]));
  }
  if($('lot-outputs').parentElement.open){
    const outputs=lotState.catalog.outputs.filter(report=>{
      const wafers=chosen.get(lotCardId(report.lot_key,report.version));
      return report.wafers.some(wafer=>wafers?.has(wafer));
    }).map(report=>{
      const row=el('div',null,'lot-source-row'),identity=el('div');
      identity.append(el('strong',report.name),el('small',[report.lot_key,report.function.replaceAll('_',' '),
        report.version?testVersionLabel(report.version):'',report.wafers.map(lotWafer).join(', ')].filter(Boolean).join(' · ')));
      const button=el('button','Open file','quiet');
      button.onclick=safe(()=>api('lot-output-open',{id:report.id}));
      row.append(identity,button);
      return row;
    });
    put('lot-outputs',...(outputs.length?outputs:[el('p','No saved output for the selected wafers.','lot-chart-note')]));
  }
}
async function changeLotWafers(){
  const groups=lotState.waferGroups.map(group=>{
    const selected=lotState.waferChoices.get(group.id);
    return {...group,chosen:selected?group.wafers.filter(wafer=>selected.has(wafer)):group.wafers};
  });
  const chosen=new Map(groups.map(group=>[group.id,new Set(group.chosen)]));
  lotState.chosen=chosen;
  paintWaferCards(groups);
  paintLotFiles(chosen);
  lotState.selectedSources=lotState.catalog.sources.filter(source=>chosen.get(sourceCardId(source))?.has(source.wafer));
  const stages=[...new Set(lotState.selectedSources.map(lotStageLabel))].sort(numericOrder);
  lotOptions($('lot-step'),[['','All stages'],...stages.map(stage=>[stage,stage])],$('lot-step').value);
  await updateLotSeries();
}

async function updateLotSeries(){
  const stage=$('lot-step').value;
  const sources=new Map(lotState.selectedSources.filter(source=>!stage||lotStageLabel(source)===stage).map(source=>[source.id,source]));
  const indexes=new Map();
  for(const [version,config] of Object.entries(testFlowState.flows))
    indexes.set(version,new Map(config.rows.map((row,index)=>[row.tno,{index,name:row.name}])));
  const measurements=new Map();
  for(const row of lotState.catalog.series){
    const source=sources.get(row.source);
    if(!source)continue;
    const index=indexes.get(source.version==='Unknown'?'':source.version);
    if(index&&!index.has(row.tno))continue;
    const entry=index?.get(row.tno);
    const identity=entry?.name.trim()?['name',entry.name.trim().toLowerCase()]:['version',source.version];
    const key=JSON.stringify([row.tno,row.kind,identity]);
    if(!measurements.has(key))measurements.set(key,{tno:row.tno,kind:row.kind,entry,sources:[]});
    measurements.get(key).sources.push(source);
  }
  lotState.measurements=measurements;
  const count=selectedLotCards().length;
  const available=row=>new Set(row.sources.map(sourceCardId)).size;
  const choices=[...measurements].sort(([,a],[,b])=>
    available(b)-available(a)||(a.entry?.index??a.tno)-(b.entry?.index??b.tno));
  lotOptions($('lot-series'),choices.map(([key,row])=>{
    const versions=[...new Set(row.sources.map(source=>source.version))];
    const label=['TNO '+row.tno,row.entry?.name,lotMetric[row.kind],
      count>1?versions.map(testVersionLabel).join(' / '):'',count>1?available(row)+'/'+count+' Lot groups':''].filter(Boolean).join(' · ');
    return [key,label];
  }),$('lot-series').value);
  await loadLotDistribution();
}

function updatingLotChart(value){
  $('lot-chart-updating').hidden=!value;
  for(const button of $('lot-result').querySelectorAll('.chart-export-actions button'))button.disabled=value;
}

async function runLatestLotChart(){
  if(lotState.chartBusy||lotState.timer!==null||!lotState.queued)return;
  const request=lotState.queued;
  lotState.queued=null;
  lotState.chartBusy=true;
  try{await request();}
  finally{
    lotState.chartBusy=false;
    if(lotState.queued)void runLatestLotChart();
  }
}

async function loadLotDistribution(){
  const revision=++lotState.request;
  const measurement=lotState.measurements.get($('lot-series').value);
  lotState.result=null;
  clearTimeout(lotState.timer);
  lotState.timer=null;
  lotState.queued=null;
  $('lot-blk-label').hidden=measurement?.kind!=='FBC by BLK';
  if(!measurement){
    updatingLotChart(false);
    put('lot-result',el('p',lotState.selected.size?'No measurements match the selected Lots, wafers or stage.':'Select a Lot to view measurements.','card empty'));
    return;
  }
  const {tno,kind,sources}=measurement;
  const blk=kind==='FBC by BLK'?$('lot-blk').value:'';
  const cards=new Map();
  for(const source of sources){
    const id=sourceCardId(source);
    if(!cards.has(id))cards.set(id,{lot_key:lotPrefix(source.lot),version:source.version,wafers:new Set(),stages:new Set()});
    const group=cards.get(id);
    group.wafers.add(source.wafer);
    group.stages.add(lotStageLabel(source));
  }
  const scopes=[...cards.values()].sort((a,b)=>a.lot_key.localeCompare(b.lot_key)||a.version.localeCompare(b.version));
  const subtitle=scopes.map(group=>{
    const waferLabel=group.wafers.size===1?group.lot_key+lotWafer([...group.wafers][0]):group.lot_key+' · '+group.wafers.size+' wafers';
    return [waferLabel,[...group.stages].sort(numericOrder).join('-'),testVersionLabel(group.version)].join(' ');
  }).join(' | ');
  const details=['TNO '+tno,lotMetric[kind],kind==='FBC by BLK'?(blk?'BLK '+blk:'All blocks'):''].filter(Boolean).join(' · ');
  updatingLotChart(true);
  lotState.queued=async()=>{
    if(revision!==lotState.request)return;
    try{
      const result=await api('lot-distribution',{sources:sources.map(source=>source.id),tno,kind,blk});
      if(revision!==lotState.request)return;
      lotState.context=subtitle+' · '+details;
      lotState.subtitle=subtitle;
      lotState.chartScope={lot_scopes:scopes.map(({lot_key,version,wafers})=>({lot_key,version,wafers:[...wafers]}))};
      const sourceKey=(lot,row)=>JSON.stringify([lot,row.version,row.wafer,row.step]);
      const wtByRun=new Map(sources.map(source=>[sourceKey(source.lot,source),source.wt]));
      for(const group of result.groups){
        const wt=wtByRun.get(sourceKey(group.source_lot,group))??group.wt;
        const wafer=(result.batches?.length?group.lot:'')+lotWafer(group.wafer);
        group.label=[wafer,wt==null?'':'WT'+wt,testVersionLabel(group.version)].filter(Boolean).join(' · ');
      }
      lotState.result=result;
      renderLotResult();
      updatingLotChart(false);
    }catch(error){
      if(revision!==lotState.request)return;
      put('lot-result',el('p',error.message,'card empty'));
      updatingLotChart(false);
      notice(error.message,'failure');
    }
  };
  lotState.timer=setTimeout(()=>{
    lotState.timer=null;
    void runLatestLotChart();
  },75);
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

function lotBatchColor(batch,batches){
  const index=batches.findIndex(item=>item.lot===batch.lot&&item.version===batch.version);
  const prior=batches.slice(0,index).filter(item=>item.lot===batch.lot).length;
  return 'hsl('+((lotState.hues.get(batch.lot)??0)+prior*45)+' 58% 37%)';
}

function lotBox(result){
  const leftPadding=Math.min(282,Math.max(178,...result.groups.map(group=>group.label.length*7.8+20)));
  const graph=lotCanvas('Box plot',Math.max(185,result.groups.length*39+80),result.unit,
    lotRange(result.stats.min,result.stats.max),leftPadding);
  const {add,x,left,top}=graph;
  result.groups.forEach((group,i)=>{
    const y=top+19+i*39;
    add('text',{x:left-10,y:y+5,'text-anchor':'end',class:'chart-label'},group.label);
    const color=result.batches.length?lotBatchColor(group,result.batches):'#345B73';
    const attrs={stroke:color,'stroke-width':2};
    add('line',{...attrs,x1:x(group.low),x2:x(group.high),y1:y,y2:y});
    for(const q of [group.low,group.high])add('line',{...attrs,x1:x(q),x2:x(q),y1:y-7,y2:y+7});
    lotPoint(graph,'rect',{...attrs,x:x(group.q1),y:y-10,width:Math.max(1,x(group.q3)-x(group.q1)),height:20,fill:result.batches.length?color:'#C1E2DC','fill-opacity':result.batches.length ? .22 : 1},
      group.label+' · n='+group.n+' · Q1 '+lotNumber(group.q1)+' · median '+lotNumber(group.median)+' · Q3 '+lotNumber(group.q3));
    add('line',{...attrs,x1:x(group.median),x2:x(group.median),y1:y-10,y2:y+10,stroke:result.batches.length?color:'#106759','stroke-width':3});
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
  const {histogram,stats,batches}=result;
  const graph=lotCanvas('Histogram',278,result.unit,lotRange(stats.min,stats.max,.055));
  const datasets=batches.length?batches.map(batch=>({...batch,color:lotBatchColor(batch,batches)})):[{histogram,color:'#5289A3'}];
  const peak=datasets.reduce((max,set)=>Math.max(max,...set.histogram.bins.map(bin=>bin.count),...(set.histogram.curve||[]).map(pair=>pair[1])),1);
  const cap=peak<5?Math.ceil(peak):Math.ceil(peak/5)*5;
  const y=lotY(graph,cap,'Count',value=>lotNumber(value));
  let exactWidth=Math.min(16*datasets.length,52);
  if(histogram.exact){
    const centers=histogram.bins.map(bin=>graph.x(bin.x));
    for(let i=1;i<centers.length;i++)exactWidth=Math.min(exactWidth,(centers[i]-centers[i-1])*.84);
  }
  datasets.forEach((set,index)=>{
    const {bins,exact,curve=[]}=set.histogram;
    const name=batches.length?lotCardTitle(set.lot,set.version):'';
    for(const bin of bins){
      if(!bin.count)continue;
      const slot=exact?exactWidth:graph.x(bin.right)-graph.x(bin.left);
      const width=slot/datasets.length;
      const x=(exact?graph.x(bin.x)-slot/2:graph.x(bin.left))+width*index;
      const label=exact?lotNumber(bin.x):lotNumber(bin.left)+' to '+lotNumber(bin.right);
      lotPoint(graph,'rect',{x,y:y(bin.count),width:width*.94,height:graph.bottom-y(bin.count),fill:set.color},
        [name,label,bin.count].filter(Boolean).join(' · '));
    }
    if(curve.length)graph.add('polyline',{points:curve.map(([value,count])=>graph.x(value)+','+y(count)).join(' '),
      fill:'none',stroke:batches.length?set.color:'#A44C43','stroke-width':2.4,
      'stroke-dasharray':batches.length?'5 3':'','aria-label':name?'Normal fit · '+name:'Normal fit'});
  });
  return graph.svg;
}

function lotEcdf(result){
  const {batches}=result;
  const graph=lotCanvas('Empirical cumulative distribution',278,result.unit,lotRange(result.stats.min,result.stats.max));
  const y=lotY(graph,100,'Cumulative',value=>value+'%');
  for(const batch of (batches.length?batches:[result])){
    let path='M '+graph.left+' '+graph.bottom;
    for(const [value,probability] of batch.ecdf)path+=' H '+graph.x(value)+' V '+y(probability*100);
    path+=' H '+graph.right;
    graph.add('path',{d:path,fill:'none',stroke:batches.length?lotBatchColor(batch,batches):'#126B61','stroke-width':2.5,
      'aria-label':batches.length?lotCardTitle(batch.lot,batch.version):'ECDF'});
  }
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
  const batches=result.batches;
  const legend=batches.length?chartLegend(
    batches.map(batch=>lotCardTitle(batch.lot,batch.version)+' · n='+nfmt.format(batch.n)),
    batches.map(batch=>lotBatchColor(batch,batches))):null;
  header.append(tabs,chartExportActions(chart,title,()=>legend));
  const scroll=el('div',null,'lot-plot-scroll');
  scroll.append(chart);
  const notes={
    box:'Whiskers cover observed values within 1.5 × IQR. Orange points mark observations outside the fences.'+
      (result.groups.some(group=>group.markers_reduced)?' The plot shows the lowest and highest outlier values when a group has over 100 distinct outliers.':''),
    hist:batches.length?'Counts by Lot on shared bins. Dashed lines show per-Lot normal fits when available.':result.histogram.curve?.length?'Blue bars show observed counts. The red line is a fitted normal curve on the same count scale.':
      result.kind==='CURRENT'?'Observed counts. The normal curve requires at least eight values, four distinct values and nonzero spread.':
      'Observed counts. FBC counts and stepped Vmin measurements are shown without a normal fit.',
    ecdf:'Percent of observations at or below each value.'+(result.ecdf_reduced?' The display retains a subset of exact ECDF points.':'')
  };
  card.append(header);
  if(lotState.chart==='hist'||lotState.selected.size>1){
    const heading=el('div',null,'lot-chart-heading');
    heading.append(el('h3',title),el('p',lotState.subtitle,'lot-chart-subtitle'));
    chart.setAttribute('aria-description',lotState.subtitle);
    card.append(heading);
  }
  if(legend)card.append(legend);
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
  for(const name of ['Wafer / WT / Version','N','Min','Q1','Median','Q3','P95','Max','Mean','SD','Outliers'])headRow.append(el('th',name));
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
$('lot-all-lots').onclick=safe(async()=>{
  lotState.selected=new Set(lotState.lots.map(card=>lotCardId(card.lot,card.version)));
  lotState.waferChoices.clear();
  await loadLotSelection();
});
$('lot-all-wafers').onclick=safe(async()=>{
  for(const card of selectedLotCards())lotState.waferChoices.delete(lotCardId(card.lot,card.version));
  await changeLotWafers();
});
$('lot-step').onchange=safe(updateLotSeries);
$('lot-series').onchange=$('lot-blk').onchange=safe(loadLotDistribution);
$('lot-folder').onclick=safe(()=>api('lot-folder',{}));
$('lot-compact').onclick=safe(()=>run('lot-compact',{}));
for(const id of ['lot-sources','lot-outputs']){
  const section=$(id).parentElement;
  section.ontoggle=()=>{if(section.open&&lotState.chosen)paintLotFiles(lotState.chosen);};
}
$('lot-import').onclick=safe(async()=>{
  const result=await api('pick',{kind:'lot-asc'});
  if(!result.paths.length)return;
  s.measurement=result.paths;
  renderFiles('measurement');
  $('lot-import-queue').open=true;
});
