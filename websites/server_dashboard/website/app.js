const $ = selector => document.querySelector(selector);
const esc = value => String(value ?? "—").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const palette = name => getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim();
const colors = Object.fromEntries(["purple","blue","green","amber","red"].map(key=>[key,`var(--${key})`]));
const controlIcons={"Ⅱ":'<svg viewBox="0 0 24 24"><path d="M9 5v14M15 5v14"/></svg>',"▶":'<svg viewBox="0 0 24 24"><path d="m8 5 11 7-11 7z"/></svg>',"↻":'<svg viewBox="0 0 24 24"><path d="M20 11a8 8 0 1 0-2.3 6M20 4v7h-7"/></svg>',"▣":'<svg viewBox="0 0 24 24"><path d="M3 7h7l2 2h9v10H3z"/></svg>',"⌫":'<svg viewBox="0 0 24 24"><path d="M4 7h16M9 7V4h6v3m-9 0 1 13h10l1-13M10 11v5M14 11v5"/></svg>',download:'<svg viewBox="0 0 24 24"><path d="M12 3v12m-5-5 5 5 5-5M5 20h14"/></svg>',edit:'<svg viewBox="0 0 24 24"><path d="m4 20 4-1 11-11-3-3L5 16zM14 7l3 3"/></svg>',file:'<svg viewBox="0 0 24 24"><path d="M6 3h8l4 4v14H6zM14 3v5h5"/></svg>',folder:'<svg viewBox="0 0 24 24"><path d="M3 7h7l2 2h9v10H3z"/></svg>'};
const fmtBytes = value => { let n=Number(value||0); for(const unit of ["B","KB","MB","GB","TB"]){if(Math.abs(n)<1024)return `${n.toFixed(unit==="B"?0:1)} ${unit}`;n/=1024;}return `${n.toFixed(1)} PB`; };
const fmtDuration = seconds => {const s=Math.max(0,Math.round(Number(seconds||0))),d=Math.floor(s/86400),h=Math.floor(s%86400/3600),m=Math.floor(s%3600/60),r=s%60;return `${d?d+"d ":""}${h?`${h}h `:""}${m?`${m}m `:""}${r}s`;};
const fmtPercent = value => value==null?"—":`${Number(value).toFixed(Number(value)%1?1:0)}%`;
const fmtAvailability = value => value==null?"—":`${Number(value).toFixed(2)}%`;
const detailRow = (label,value) => `<div class="detail-row"><span>${esc(label)}</span><b>${esc(value)}</b></div>`;
const summaryItem = (label,value,note="",accent="purple",progress=null) => `<div class="summary-item" style="--accent:${colors[accent]}"><span>${esc(label)}</span><b>${esc(value)}</b>${progress==null?"":`<div class="summary-meter"><i style="width:${Math.max(0,Math.min(100,Number(progress)||0))}%"></i></div>`}${note?`<small>${esc(note)}</small>`:""}</div>`;
const trendPoints = points => {const clean=(points||[]).filter(p=>Number.isFinite(p.ts)&&Number.isFinite(p.value));if(clean.length<2)return[];const origin=clean[0].ts,xs=clean.map(p=>p.ts-origin),xMean=xs.reduce((a,b)=>a+b,0)/xs.length,yMean=clean.reduce((a,p)=>a+p.value,0)/clean.length,denom=xs.reduce((a,x)=>a+(x-xMean)**2,0),slope=denom?xs.reduce((a,x,i)=>a+(x-xMean)*(clean[i].value-yMean),0)/denom:0;return clean.map((p,i)=>({ts:p.ts,value:Math.max(0,yMean+slope*(xs[i]-xMean))}));};
let currentData={},historyData={},lastHistoryRender=0,errorRows=[],sessionData={authenticated:false,csrf:null},confirmAction=null,fileSite="",filePath="",editorPath="",deleteSite="";

function chart(id, series, options={}) {
  const canvas=$(id), empty=$(options.empty), rect=canvas.getBoundingClientRect();
  if(!rect.width||!rect.height)return;
  const chartName=canvas.closest("article")?.querySelector("h3")?.textContent || canvas.closest(".site-card")?.querySelector(".site-title b")?.textContent || "Historical metrics";
  canvas.setAttribute("aria-label",chartName);
  const ratio=Math.min(window.devicePixelRatio||1,2),ctx=canvas.getContext("2d");
  canvas.width=Math.round(rect.width*ratio);canvas.height=Math.round(rect.height*ratio);ctx.setTransform(ratio,0,0,ratio,0,0);
  const w=rect.width,h=rect.height,p={l:48,r:16,t:13,b:28},pw=w-p.l-p.r,ph=h-p.t-p.b;
  const valid=series.map(s=>({...s,color:s.color?.startsWith("var(--")?palette(s.color.slice(6,-1)):s.color,points:(s.points||[]).filter(x=>Number.isFinite(x.value)&&Number.isFinite(x.ts))})).filter(s=>s.points.length);
  ctx.clearRect(0,0,w,h);const style=getComputedStyle(document.documentElement),grid=style.getPropertyValue("--line"),muted=style.getPropertyValue("--muted");
  let all=valid.flatMap(s=>s.points),first=all.length?Math.min(...all.map(x=>x.ts)):0,last=all.length?Math.max(...all.map(x=>x.ts)):1;if(last<=first)last=first+1;
  let max=options.max??Math.max(1,...all.map(x=>x.value)),min=options.min??0;if(max<=min)max=min+1;
  ctx.font="11px system-ui";ctx.textBaseline="middle";
  for(let i=0;i<=4;i++){const y=p.t+ph*i/4,value=max-(max-min)*i/4;ctx.strokeStyle=grid;ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(p.l,y);ctx.lineTo(w-p.r,y);ctx.stroke();ctx.fillStyle=muted;ctx.fillText(options.axis?options.axis(value):Math.round(value),3,y);}
  if(!all.length){empty.hidden=false;canvas._chart=null;canvas.removeAttribute("tabindex");return;}empty.hidden=true;
  canvas.tabIndex=0;
  if(valid.length===1 && !valid[0].step && valid[0].points.length>1){
    const row=valid[0], gradient=ctx.createLinearGradient(0,p.t,0,p.t+ph);
    gradient.addColorStop(0,row.color+"30");gradient.addColorStop(1,row.color+"00");ctx.fillStyle=gradient;
    ctx.beginPath();
    row.points.forEach((point,index)=>{const x=p.l+pw*(point.ts-first)/(last-first),y=p.t+ph*(1-(point.value-min)/(max-min));index?ctx.lineTo(x,y):ctx.moveTo(x,y);});
    const edge=point=>p.l+pw*(point.ts-first)/(last-first);
    ctx.lineTo(edge(row.points.at(-1)),p.t+ph);ctx.lineTo(edge(row.points[0]),p.t+ph);ctx.closePath();ctx.fill();
  }
  for(const s of valid){ctx.strokeStyle=s.color;ctx.lineWidth=s.width||2;ctx.globalAlpha=s.opacity??1;ctx.setLineDash(s.dashed?[7,6]:[]);ctx.lineJoin="round";ctx.lineCap="round";ctx.beginPath();let started=false,previousY=0;for(const point of s.points){const x=p.l+pw*(point.ts-first)/(last-first),y=p.t+ph*(1-(point.value-min)/(max-min));if(s.step&&started){ctx.lineTo(x,previousY);ctx.lineTo(x,y);}else if(started)ctx.lineTo(x,y);else ctx.moveTo(x,y);started=true;previousY=y;}ctx.stroke();ctx.setLineDash([]);ctx.globalAlpha=1;}
  ctx.fillStyle=muted;ctx.textBaseline="alphabetic";const leftLabel=new Date(first*1000).toLocaleString([], {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"}),rightLabel=new Date(last*1000).toLocaleString([], {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});ctx.fillText(leftLabel,p.l,h-5);ctx.fillText(rightLabel,w-p.r-ctx.measureText(rightLabel).width,h-5);
  canvas.parentElement.querySelectorAll(".chart-hover-point,.chart-annotation").forEach(item=>item.remove());
  let cursor=canvas.parentElement.querySelector(".chart-cursor");if(!cursor){cursor=document.createElement("i");cursor.className="chart-cursor";canvas.parentElement.append(cursor);}
  const dots=valid.map(s=>{const dot=document.createElement("i");dot.className="chart-hover-point";dot.style.setProperty("--series",s.color);canvas.parentElement.append(dot);return dot;});
  for(const [index,marker] of (options.markers||[]).entries()){if(marker.ts<first||marker.ts>last)continue;const badge=document.createElement("span"),value=Math.max(min,Math.min(max,marker.value??0)),x=p.l+pw*(marker.ts-first)/(last-first),y=p.t+ph*(1-(value-min)/(max-min));badge.className="chart-annotation";badge.textContent=marker.label;badge.style.left=`${x}px`;badge.style.top=`${Math.max(p.t+8,y-18-(marker.stack??index%3)*28)}px`;badge.title=marker.title||"Outage";canvas.parentElement.append(badge);}
  canvas._chart={series:valid,first,last,min,max,p,pw,ph,format:options.tooltip||((v)=>String(v)),cursor,dots};
  if(!canvas._tooltipBound){canvas.addEventListener("pointermove",showTooltip);canvas.addEventListener("pointerleave",hideTooltip);
    canvas.addEventListener("blur",hideTooltip);
    canvas.addEventListener("keydown",event=>{
      const active=canvas._chart;
      if(!active)return;
      if(event.key==="Escape"){hideTooltip(event);return;}
      if(!["ArrowLeft","ArrowRight","Home","End"].includes(event.key))return;
      event.preventDefault();
      const bounds=canvas.getBoundingClientRect(), delta=event.key==="ArrowLeft"?-.04:.04;
      canvas._chartPosition=event.key==="Home"?0:event.key==="End"?1:Math.max(0,Math.min(1,(canvas._chartPosition??.5)+delta));
      showTooltip({currentTarget:canvas,clientX:bounds.left+active.p.l+canvas._chartPosition*active.pw,clientY:bounds.top+16});
    });canvas._tooltipBound=true;}
}

function showTooltip(event){const model=event.currentTarget._chart;if(!model)return;const rect=event.currentTarget.getBoundingClientRect(),x=Math.max(model.p.l,Math.min(model.p.l+model.pw,event.clientX-rect.left)),ts=model.first+(x-model.p.l)/model.pw*(model.last-model.first);let anchor=null,rows=[];model.series.forEach((s,index)=>{const point=s.points.reduce((best,p)=>!best||Math.abs(p.ts-ts)<Math.abs(best.ts-ts)?p:best,null);if(!point)return;if(!anchor||Math.abs(point.ts-ts)<Math.abs(anchor-ts))anchor=point.ts;rows.push({name:s.name,color:s.color,value:(s.format||model.format)(point.value),ts:point.ts});const dot=model.dots[index];dot.style.left=`${model.p.l+model.pw*(point.ts-model.first)/(model.last-model.first)}px`;dot.style.top=`${model.p.t+model.ph*(1-(point.value-model.min)/(model.max-model.min))}px`;dot.style.display="block";});if(!rows.length)return;model.cursor.style.left=`${x}px`;event.currentTarget.parentElement.classList.add("cursor-active");const tooltip=$("#chart-tooltip");tooltip.innerHTML=`<b>${new Date(anchor*1000).toLocaleString()}</b>${rows.map(r=>`<span><label><i style="--series:${r.color}"></i>${esc(r.name)}</label><strong>${esc(r.value)}</strong></span>`).join("")}`;tooltip.style.display="block";const left=Math.max(8,Math.min(window.innerWidth-tooltip.offsetWidth-10,event.clientX+14)),top=Math.max(8,event.clientY-tooltip.offsetHeight-12);tooltip.style.left=`${left}px`;tooltip.style.top=`${top}px`;}
function hideTooltip(event){$("#chart-tooltip").style.display="none";event?.currentTarget?.parentElement.classList.remove("cursor-active");event?.currentTarget?._chart?.dots?.forEach(dot=>dot.style.display="none");}

function renderAlerts(alerts){const host=$("#alerts");if(!alerts?.length){host.innerHTML='<div class="health-banner healthy"><b>Everything looks healthy.</b><span>All supervised processes are running and no urgent limits are exceeded.</span></div>';return;}host.innerHTML=alerts.map(a=>`<div class="health-banner ${a.level==="critical"?"critical":"warning"}"><b>${esc(a.title)}</b><span>${esc(a.message)}</span></div>`).join("");}

const revisionLabel = value => value ? String(value).slice(0,8) : "Not deployed";
const checkTime = value => value ? new Date(value*1000).toLocaleString() : "Not checked";
const updateAvailable = item => item?.status === "available" && !!item.remote && (item.update_available ?? item.remote !== item.installed);
const workingDeployment = item => ["checking","deploying"].includes(item?.status);
function deploymentStatus(item){
  if(item.status === "current") return "Up to date";
  if(item.status === "available") return item.auto_update ? "Update queued" : "Update available";
  if(item.status === "deploying") return "Updating…";
  if(item.status === "checking") return "Checking…";
  if(item.status === "error") return "Update failed";
  return "Waiting for check";
}
function stableMarkup(element, markup){if(element._markup!==markup){element.innerHTML=markup;element._markup=markup;}}
function repositoryLine(item){
  if(!item)return "";
  const state=item.status||"waiting",link=`https://github.com/${item.repository}`;
  return `<div class="repository-line"><a class="repo-name" href="${esc(link)}" target="_blank" rel="noopener noreferrer" title="${esc(item.repository)}">${esc(item.repository)}</a><span>· main</span>${item.installed?`<code>${esc(revisionLabel(item.installed))}</code>`:""}<span class="git-status ${esc(state)}" title="${esc(checkTime(item.checked_at))}"><i></i>${esc(deploymentStatus(item))}</span></div>${item.error?`<p class="repo-error">${esc(item.error)}</p>`:""}`;
}
const runtimeLabel = type => ({static:"Static HTML",python:"Python",php:"PHP",proxy:"Reverse proxy"})[type] || "Website";
function websiteKind(type, github){
  return `<span class="kind website-kind">${github?"GitHub + ":""}${runtimeLabel(type)}</span>`;
}
const faviconRequests = new Map(), faviconQueue = [];
let faviconActive=0;
function loadFavicons(host){
  for(const image of host.querySelectorAll(".site-icon img[data-favicon]")){
    if(image.dataset.iconRequested)continue;
    image.dataset.iconRequested="true";
    const url=image.dataset.favicon;
    if(!faviconRequests.has(url)){
      faviconRequests.set(url,new Promise(resolve=>faviconQueue.push({url,resolve})));
    }
    faviconRequests.get(url).then(source=>{if(source && image.isConnected)image.src=source;});
  }
  drainFavicons();
}
function drainFavicons(){
  while(faviconActive<3 && faviconQueue.length){
    const job=faviconQueue.shift();
    faviconActive++;
    fetch(job.url,{signal:AbortSignal.timeout(12000)}).then(async response=>{
      if(response.status===503 && !job.retried){
        job.retried=true;
        setTimeout(()=>{faviconQueue.push(job);drainFavicons();},900);
        return;
      }
      if(!response.ok || response.status===204 || !response.headers.get("content-type")?.startsWith("image/"))return job.resolve(null);
      const blob=await response.blob();
      const reader=new FileReader();
      reader.onload=()=>job.resolve(reader.result);
      reader.onerror=()=>job.resolve(null);
      reader.readAsDataURL(blob);
    }).catch(()=>job.resolve(null)).finally(()=>{faviconActive--;drainFavicons();});
  }
}
function websiteIdentity(name, domain, details){
  return `<div class="website-identity"><span class="site-icon" aria-hidden="true"><span>${esc((domain||name||"?").charAt(0).toUpperCase())}</span>${name?`<img alt="" decoding="async" data-favicon="/api/site-favicon?site=${esc(encodeURIComponent(name))}">`:""}</span><div class="service-copy">${details}</div></div>`;
}
document.addEventListener("load",event=>{
  if(event.target.matches?.(".site-icon img"))event.target.classList.add("ready");
},true);
function repositoryActions(name,item){
  if(!item)return "";
  const busy=workingDeployment(item), target=esc(name);
  const check=`<button type="button" class="quiet-button" data-deploy-check="${target}" ${busy?"disabled":""}>${item.status==="checking"?"Checking…":"Check for updates"}</button>`;
  const update=!item.auto_update&&updateAvailable(item)?`<button type="button" class="primary-button inline-update" data-deploy-apply="${target}" data-revision="${esc(item.remote)}">Update</button>`:"";
  return check+update;
}
function renderServerRelease(current){
  const item=current.deployments?.server, host=$("#server-deployment");$("#release-version").textContent=`v${current.version||"—"}`;
  if(!item){stableMarkup(host,'<div class="empty-state">Waiting for the manager…</div>');return;}
  const state=item.status||"waiting",busy=workingDeployment(item);
  stableMarkup(host,`<div class="repository-line"><span class="git-status ${esc(state)}"><i></i>${esc(deploymentStatus(item))}</span></div><div class="release-details"><div><span>Installed revision</span><code>${esc(revisionLabel(item.installed))}</code></div><div><span>Remote revision</span><code>${esc(revisionLabel(item.remote))}</code></div><div><span>Last check</span><strong>${esc(checkTime(item.checked_at))}</strong></div></div>${item.error?`<p class="deploy-error">${esc(item.error)}</p>`:""}<div class="release-controls"><label class="release-policy"><input type="checkbox" data-deploy-policy="server" data-enable="${!item.auto_update}" ${item.auto_update?"checked":""} ${busy?"disabled":""}>Automatic server updates</label><div class="release-actions"><button class="quiet-button" data-deploy-check="server" ${busy?"disabled":""}>Check now</button>${!item.auto_update&&updateAvailable(item)?`<button class="primary-button" data-deploy-apply="server" data-revision="${esc(item.remote)}">Update server</button>`:""}</div></div>`);
}
function renderLive(current){
  const system=current.system||{},battery=system.battery||{},processes=current.processes||[],running=processes.filter(p=>p.status==="running").length;
  $("#temperature-current").textContent=system.temperature_c!=null?`${Number(system.temperature_c).toFixed(1)} °C`:"Unavailable";
  const publicSites=Object.values(current.websites||{}).filter(s=>s.public),online=publicSites.filter(s=>s.status==="online"&&(!s.health||s.health.ok)).length;
  renderAlerts(current.alerts||[]);
  renderServerRelease(current);
  $("#host-label").textContent=system.hostname||"Server Observatory";
  $("#rail-status").textContent=(current.alerts||[]).length?"Needs attention":"Systems operational";$(".rail-footer").classList.toggle("attention",!!current.alerts?.length);
  $("#updated").textContent=`Updated ${new Date(current.updated_at).toLocaleString()} · live snapshot every ${current.server_settings?.snapshot_seconds||5} seconds`;
  $("#overview-kpis").innerHTML=[
    ["Supervised processes",`${running} / ${processes.length}`,running===processes.length?"All running":"Attention required","green",processes.length?running/processes.length*100:0],
    ["Public websites",`${online} / ${publicSites.length}`,online===publicSites.length?"Reachable":"Check services","blue",publicSites.length?online/publicSites.length*100:0],
    ["CPU right now",fmtPercent(system.cpu_used_percent),`${system.cpu_count||"—"} cores · load ${system.load_average_1m??"—"}`,"purple",system.cpu_used_percent],
    ["Memory right now",fmtPercent(system.memory_used_percent),`${fmtBytes(system.memory_used_bytes)} of ${fmtBytes(system.memory_total_bytes)}`,"amber",system.memory_used_percent]
  ].map(([label,value,note,accent,progress])=>`<article class="kpi" style="--accent:${colors[accent]}"><span class="label">${label}</span><strong>${value}</strong><div class="summary-meter"><i style="width:${Math.max(0,Math.min(100,Number(progress)||0))}%"></i></div><small>${note}</small></article>`).join("");
  $("#overview-meta").innerHTML=[["Public IPv4",current.public_ip||"Unavailable"],["Dynamic DNS",current.ddns?.status||"checking"],["System uptime",fmtDuration(system.system_uptime_seconds)],["Last IP change",current.last_ip_change?new Date(current.last_ip_change).toLocaleString():"None recorded"]].map(([a,b])=>`<div><span>${a}</span><b>${esc(b)}</b></div>`).join("");
  const updates=current.updates||{},updateHint=$("#update-hint"),updateCount=updates.available_count||0,installState=current.update_install||{};
  updateHint.className=`update-status ${updates.error?"error":updates.reboot_required?"warning":updateCount?"available":"current"}`;
  const packagePanel=$("#update-packages"),packages=updates.packages||[];
  packagePanel.innerHTML=updateCount?`<div class="update-packages-head"><b>${packages.length} package${packages.length===1?"":"s"}</b><span>${updates.security_count||0} security updates</span></div><div class="package-list">${packages.map(item=>{const pkg=typeof item==="string"?{name:item}:item;return `<div class="package-item ${pkg.security?"security":""}"><b>${esc(pkg.name)}</b><span>${esc(pkg.version||"")}${pkg.security?" · security":""}</span></div>`;}).join("")}</div>`:'<div class="empty-state">No pending packages.</div>';
  if(updates.error)updateHint.innerHTML=`<span class="update-symbol">!</span><div><b>Update status unavailable</b><small>${esc(updates.error)}</small></div>`;
  else if(updates.reboot_required)updateHint.innerHTML=`<span class="update-symbol">↻</span><div><b>Restart required</b><small>Ubuntu needs a reboot to finish installed updates${updateCount?` · ${updateCount} additional update${updateCount===1?"":"s"} available`:""}.</small></div>`;
  else if(updateCount){const details=[`${updateCount} package update${updateCount===1?"":"s"} available`,updates.security_count?`${updates.security_count} security`:null,updates.caddy_update?"Caddy included":null].filter(Boolean).join(" · ");updateHint.innerHTML=`<span class="update-symbol">↓</span><div><b>${installState.status==="running"?"Installing updates…":"Updates available"}</b><small>${esc(details)} · checked ${new Date(updates.checked_at).toLocaleString()}</small></div>`;}
  else if(updates.checked_at)updateHint.innerHTML=`<span class="update-symbol">✓</span><div><b>System packages are current</b><small>No updates detected · checked ${new Date(updates.checked_at).toLocaleString()}</small></div>`;
  $(".updates-panel .install-updates").disabled=!updateCount||installState.status==="running"||!current.privileged_controls_available;
  $(".updates-panel .install-updates").textContent=installState.status==="running"?"Installing…":"↓ Install updates";
  $("#update-install-result").innerHTML=!current.privileged_controls_available?'<div class="operation-result failed"><b>Installation control is locked by Ubuntu service hardening</b><small>The package list is accurate, but browser installation requires an explicit security-setting decision.</small></div>':installState.status&&installState.status!=="idle"?`<div class="operation-result ${esc(installState.status)}"><b>${esc(installState.message||installState.status)}</b>${installState.finished?`<span>${new Date(installState.finished*1000).toLocaleString()}</span>`:""}${installState.status==="failed"?`<small>${esc((installState.output||"").split("\n").slice(-2).join(" "))}</small>`:""}</div>`:"";
  const namesByDomain=Object.fromEntries(Object.entries(current.websites||{}).map(([name,site])=>[site.domain,name]));
  const iconButton=(icon,label,attrs="",classes="")=>`<button class="mini-control icon-control ${classes}" ${attrs} aria-label="${esc(label)}" data-tip="${esc(label)}">${controlIcons[icon]||icon}</button>`;
  const serviceCard=p=>{
    const name=namesByDomain[p.name],site=name?current.websites[name]:null,isSystem=!site,repo=site?current.deployments?.["site-"+name]:null;
    const canPause=!!site?.public,canRestart=(isSystem&&current.privileged_controls_available)||["python","php"].includes(site?.type),systemService=p.name==="Caddy"?"caddy":p.name==="PHP-FPM"?"php-fpm":"server-manager",pauseAction=site?.paused?"resume":"pause",restarts=Number(p.restarts||0),visibility=site?`<span class="visibility ${site.public?"public":"local"}">${site.public?"● Public":"⌂ Local"}</span>`:"",deleteAttrs=name==="server_dashboard"?'disabled':`data-delete-site="${esc(name)}"`,pauseButton=isSystem?"":iconButton(site?.paused?"▶":"Ⅱ",site?.paused?"Resume website":"Pause website",canPause?`data-site="${esc(name)}" data-action="${pauseAction}"`:"disabled",site?.paused?"resume":"pause");
    const details=`<div><b>${esc(p.name)}</b>${isSystem?`<span class="kind">${esc(p.kind)}</span>`:websiteKind(site.type,repo||site.github)}${visibility}<span class="state badge-state ${esc(p.status)}"><i></i>${esc(p.status)}</span>${restarts?`<span class="restart-badge">${restarts} restart${restarts===1?"":"s"}</span>`:""}</div><div class="detail">${esc(p.detail)}</div>${repositoryLine(repo)}`;
    return `<article class="service-row ${isSystem?"system-service":"website-service"} ${repo?"github-row":""} status-${esc(p.status)}">${isSystem?`<div class="service-copy">${details}</div>`:websiteIdentity(name,p.name,details)}<div class="site-controls">${repositoryActions("site-"+name,repo)}${pauseButton}${iconButton("↻",isSystem?`Restart ${p.name}`:"Restart backend",canRestart?(isSystem?`data-service="${systemService}" data-action="restart"`:`data-site="${esc(name)}" data-action="restart"`):"disabled")}${isSystem?"":iconButton("▣","Open files",`data-files="${esc(name)}"`,"file-button")+iconButton("⌫","Delete website",deleteAttrs,"delete-site-button")}</div></article>`;
  };
  const systemNames=["Server Manager","Caddy","PHP-FPM"];
  stableMarkup($("#system-service-list"),processes.filter(p=>systemNames.includes(p.name)).map(serviceCard).join(""));
  const pending=Object.entries(current.deployments||{}).filter(([id])=>id.startsWith("site-")&&!current.websites?.[id.slice(5)]);
  const pendingRows=pending.map(([id,item])=>{const name=id.slice(5);return `<article class="service-row github-row git-pending-row">${websiteIdentity(name,item.domain,`<div><b>${esc(item.domain||name)}</b>${websiteKind(item.runtime,true)}<span class="state">Not deployed</span></div>${repositoryLine(item)}`)}<div class="site-controls">${repositoryActions(id,item)}${iconButton("▣","Open files",`data-files="${esc(name)}"`)}${iconButton("⌫","Remove website",`data-delete-site="${esc(name)}"`)}</div></article>`;});
  const normal=processes.filter(p=>!systemNames.includes(p.name));
  stableMarkup($("#website-service-list"),normal.map(serviceCard).concat(pendingRows).join("")||'<div class="empty-state">No websites yet.</div>');
  if(!$("#websites").hidden)loadFavicons($("#website-service-list"));
  const count=normal.length+pending.length,updatesAvailable=Object.entries(current.deployments||{}).filter(([id,item])=>id.startsWith("site-")&&!item.auto_update&&updateAvailable(item)).length;
  $("#website-count").textContent=`${count} website${count===1?"":"s"}${updatesAvailable?` · ${updatesAvailable} update${updatesAvailable===1?"":"s"} available`:""}`;
  const allSites=Object.values(current.websites||{}),healthySites=allSites.filter(site=>site.status==="online"&&(!site.health||site.health.ok)).length,publicCount=allSites.filter(site=>site.public).length,dynamicCount=allSites.filter(site=>["python","php"].includes(site.type)).length,totalRestarts=allSites.reduce((sum,site)=>sum+(site.restart_count||0),0);$("#website-summary").innerHTML=summaryItem("Websites healthy",`${healthySites} of ${allSites.length}`,"current state","green",allSites.length?healthySites/allSites.length*100:0)+summaryItem("Public websites",publicCount,`${allSites.length-publicCount} LAN-only`,"blue",allSites.length?publicCount/allSites.length*100:0)+summaryItem("Dynamic backends",dynamicCount,`${allSites.filter(s=>s.type==="python").length} Python · ${allSites.filter(s=>s.type==="php").length} PHP`,"purple",allSites.length?dynamicCount/allSites.length*100:0)+summaryItem("Backend restarts",totalRestarts,"since manager start",totalRestarts?"amber":"green",Math.min(100,totalRestarts/3*100));
  const rx=system.network_receive_bytes_per_second,tx=system.network_send_bytes_per_second;
  const linkCapacity=(system.wifi?.link_speed_mbps||0)*1e6/8;$("#network-summary").innerHTML=summaryItem("Current download",`${fmtBytes(rx)}/s`,"machine-wide","blue",linkCapacity?rx/linkCapacity*100:null)+summaryItem("Current upload",`${fmtBytes(tx)}/s`,"machine-wide","green",linkCapacity?tx/linkCapacity*100:null)+summaryItem("Received since boot",fmtBytes(system.network_received_bytes),"all interfaces","purple")+summaryItem("Sent since boot",fmtBytes(system.network_sent_bytes),"all interfaces","amber");
  const wifi=system.wifi||{};$("#network-details").innerHTML=detailRow("Public IPv4",current.public_ip||"Unavailable")+detailRow("Caddy",current.caddy_running?"Running":"Stopped")+detailRow("Dynamic DNS",current.ddns?.status||"checking")+detailRow("Wi-Fi",wifi.ssid||"Unavailable")+detailRow("Signal",wifi.signal_percent!=null?`${wifi.signal_percent}%`:"Unavailable")+detailRow("Link speed",wifi.link_speed_mbps!=null?`${wifi.link_speed_mbps} Mbps`:"Unavailable")+detailRow("Channel use",wifi.channel_utilization_percent!=null?`${wifi.channel_utilization_percent}%`:"Unavailable");
  $("#interfaces").innerHTML=(system.interfaces||[]).map(i=>`<div class="interface"><div><b>${esc(i.name)}</b><span>${esc(i.state||"unknown")}</span></div><small>${esc((i.addresses||[]).join(" · ")||"No address")}</small><small>${i.speed_mbps!=null?`${esc(i.speed_mbps)} Mbps · `:""}${esc(i.type||"network")}</small></div>`).join("")||'<div class="empty-state">No interfaces reported.</div>';
  const metrics=[["CPU",system.cpu_used_percent,`${system.cpu_frequency_mhz??"—"} MHz`,"green"],["Memory",system.memory_used_percent,`${fmtBytes(system.memory_used_bytes)} used`,"blue"],["Storage",system.disk_used_percent,`${fmtBytes(system.disk_free_bytes)} free`,"amber"],["Battery",battery.percentage,battery.status||"Unavailable","purple"]];
  $("#system-current").innerHTML=metrics.map(([label,value,note,accent])=>`<article class="metric-card" style="--accent:${colors[accent]}"><span class="label">${label}</span><strong>${fmtPercent(value)}</strong><div class="meter"><i style="width:${Math.max(0,Math.min(100,Number(value||0)))}%"></i></div><small>${esc(note)}</small></article>`).join("");
  $("#power-details").innerHTML=detailRow("Battery",fmtPercent(battery.percentage))+detailRow("Status",battery.status||"Unavailable")+detailRow("Health",fmtPercent(battery.health_percent))+detailRow("Temperature",battery.temperature_c!=null?`${battery.temperature_c} °C`:"Unavailable")+detailRow("Current power draw",battery.power_watts!=null?`${battery.power_watts} W`:"Unavailable")+detailRow("Time remaining",battery.time_remaining_seconds!=null?fmtDuration(battery.time_remaining_seconds):"Unavailable")+detailRow("Charge cycles",battery.cycle_count??"Unavailable")+detailRow("AC power",system.on_ac_power==null?"Unavailable":system.on_ac_power?"Connected":"Disconnected");
  $("#hardware-details").innerHTML=[["Operating system",system.os_pretty_name],["Kernel",system.kernel],["Architecture",system.architecture],["Hostname",system.hostname],["CPU frequency",system.cpu_frequency_mhz!=null?`${system.cpu_frequency_mhz} MHz`:null],["System temperature",system.temperature_c!=null?`${system.temperature_c} °C`:null],["OS processes",system.process_count],["Pi throttling",system.raspberry_pi_throttled]].map(([a,b])=>detailRow(a,b??"Unavailable")).join("");
  $("#server-overview").innerHTML=summaryItem("Manager uptime",fmtDuration(current.uptime_seconds),"current run","purple")+summaryItem("Managed websites",Object.keys(current.websites||{}).length,`${Object.values(current.websites||{}).filter(site=>site.public).length} public`,"blue")+summaryItem("Public IPv4",current.public_ip||"Unavailable","Dynamic DNS address","green")+summaryItem("Software updates",current.updates?.available_count||0,current.updates?.available_count?"attention recommended":"system current",current.updates?.available_count?"amber":"green");
}

function publicNames(current){return new Set(Object.entries(current.websites||{}).filter(([,s])=>s.public).map(([name])=>name));}
function renderHistory(current,history){
  const publicSet=publicNames(current),filter=$("#availability-filter"),previousFilter=filter.value,siteOptions=[...publicSet].map(name=>`<option value="${esc(name)}">${esc(current.websites[name]?.domain||name)}</option>`).join("");filter.innerHTML=`<option value="all">All websites & outages</option>${siteOptions}`;filter.value=publicSet.has(previousFilter)?previousFilter:"all";const availabilitySet=filter.value==="all"?publicSet:new Set([filter.value]),availability=history.availability||{},publicAvailability=[...availabilitySet].map(n=>availability[n]?.percent).filter(v=>v!=null),avgAvailability=publicAvailability.length?publicAvailability.reduce((a,b)=>a+b,0)/publicAvailability.length:0;
  const reasonNames={server_offline:"Monitoring/server offline",paused:"Intentionally paused",caddy_stopped:"Caddy stopped",backend_stopped:"Backend stopped",php_fpm_stopped:"PHP-FPM stopped",dns_failure:"DNS failure",tls_certificate_error:"TLS certificate error",tls_error:"TLS connection error",connection_refused:"Connection refused",timeout:"Timeout",http_error:"HTTP error",connection_failed:"Connection failed",upstream_unreachable:"Proxy upstream offline",upstream_error:"Proxy upstream error"},rawOutages=(history.outages||[]).filter(o=>availabilitySet.has(o.site)).sort((a,b)=>a.started-b.started),outages=[];
  const mergeWindow=Math.max(45,Number(history.range?.health_interval_seconds||60)*3),reasonPriority={server_offline:9,caddy_stopped:8,php_fpm_stopped:7,backend_stopped:6,upstream_unreachable:5};
  for(const outage of rawOutages){const end=outage.ended||Number(history.range?.end||Date.now()/1000),match=[...outages].reverse().find(item=>{const overlaps=outage.started<=item.end&&end>=item.started,sharedRestart=outage.reason==="server_offline"&&item.reason==="server_offline"&&outage.started<=item.end+mergeWindow&&end>=item.started-mergeWindow;return overlaps||sharedRestart;});if(match){match.started=Math.min(match.started,outage.started);match.end=Math.max(match.end,end);match.ongoing=match.ongoing||!outage.ended;match.sites.add(outage.site);if((reasonPriority[outage.reason]||0)>(reasonPriority[match.reason]||0)){match.reason=outage.reason;match.detail=outage.detail;}else if(outage.detail&&!match.details.includes(outage.detail))match.details.push(outage.detail);}else outages.push({started:outage.started,end,ongoing:!outage.ended,reason:outage.reason,detail:outage.detail,details:[outage.detail].filter(Boolean),sites:new Set([outage.site])});}
  const chronological=outages.sort((a,b)=>a.started-b.started);chronological.forEach((o,index)=>{o.label=String(index+1);o.ended=o.ongoing?null:o.end;o.allSites=filter.value==="all"&&o.sites.size>=availabilitySet.size;});
  const processes=current.processes||[],restarts=processes.reduce((n,p)=>n+(p.restarts||0),0),running=processes.filter(p=>p.status==="running").length;
  $("#service-summary").innerHTML=summaryItem("Processes running",`${running} of ${processes.length}`,"current state","green",processes.length?running/processes.length*100:0)+summaryItem("Public reachability",fmtAvailability(avgAvailability),"average in range","blue",avgAvailability)+summaryItem("Recorded restarts",restarts,"relative to warning level",restarts?"red":"purple",Math.min(100,restarts/5*100))+summaryItem("Manager uptime",fmtDuration(current.uptime_seconds),"current run","amber");
  const range=history.range||{},healthByTime=new Map(),healthBucket=Math.max(1,range.health_bucket_seconds||range.health_interval_seconds||60),firstBucket=Math.ceil(Number(range.start||0)/healthBucket)*healthBucket,lastCompleteBucket=Math.floor(Number(range.end||0)/healthBucket)*healthBucket-healthBucket;if(availabilitySet.size&&lastCompleteBucket>=firstBucket){for(let ts=firstBucket;ts<=lastCompleteBucket;ts+=healthBucket){const activeSites=new Set();for(const outage of outages)if(outage.started<ts+healthBucket&&outage.end>ts)for(const site of outage.sites)activeSites.add(site);healthByTime.set(ts,Math.max(0,100-activeSites.size/availabilitySet.size*100));}}const healthPoints=[...healthByTime].map(([ts,value])=>({ts,value}));
  const markers=chronological.map(o=>({ts:o.started+(o.end-o.started)/2,value:Math.max(0,100-o.sites.size/Math.max(1,availabilitySet.size)*100),label:o.label,stack:0,title:`${o.label}: ${reasonNames[o.reason]||o.reason}`}));chart("#uptime-chart",[{name:filter.value==="all"?"Public delivery":current.websites[filter.value]?.domain||filter.value,color:colors.green,points:healthPoints,format:fmtAvailability,step:true}],{empty:"#uptime-empty",min:0,max:100,axis:v=>`${Math.round(v)}%`,tooltip:fmtAvailability,markers});
  const totals={},timeline={};for(const item of history.traffic||[]){if(!publicSet.has(item.site))continue;const total=totals[item.site]??={requests:0,pageviews:0,bytes:0,s4xx:0,s5xx:0};for(const key of Object.keys(total))total[key]+=item[key]||0;const bucket=timeline[item.bucket]??={requests:0,errors:0};bucket.requests+=item.requests||0;bucket.errors+=(item.s4xx||0)+(item.s5xx||0);}
  const visits=[...publicSet].reduce((n,s)=>n+(history.visits?.[s]||0),0),visitors=[...publicSet].reduce((n,s)=>n+(history.visitors?.[s]||0),0),requests=Object.values(totals).reduce((n,t)=>n+t.requests,0),served=Object.values(totals).reduce((n,t)=>n+t.bytes,0),errors=Object.values(totals).reduce((n,t)=>n+t.s4xx+t.s5xx,0);
  $("#traffic-summary").innerHTML=summaryItem("Page loads",visits,"reloads included","blue")+summaryItem("Unique visitors",visitors,"hashed IP addresses","green")+summaryItem("HTTP bytes served",fmtBytes(served),"website responses","purple")+summaryItem("Failed requests",errors,`${requests} total requests`,errors?"red":"amber",requests?errors/requests*100:0);
  const times=Object.keys(timeline).map(Number).sort((a,b)=>a-b),successfulPoints=times.map(ts=>({ts,value:Math.max(0,timeline[ts].requests-timeline[ts].errors)})),failedPoints=times.map(ts=>({ts,value:timeline[ts].errors}));chart("#requests-chart",[{name:"Successful",color:colors.blue,points:successfulPoints,format:v=>Math.round(v)},{name:"Success trend",color:colors.blue,points:trendPoints(successfulPoints),format:v=>Number(v).toFixed(1),dashed:true,width:1.5,opacity:.7},{name:"Failed",color:colors.amber,points:failedPoints,format:v=>Math.round(v)}],{empty:"#requests-empty",min:0,axis:v=>Math.round(v)});
  $("#site-list").innerHTML=[...publicSet].map(name=>{const site=current.websites[name],t=totals[name]||{},a=availability[name],views=history.visits?.[name]||0,people=history.visitors?.[name]||0,success=t.requests?((t.requests-(t.s4xx||0)-(t.s5xx||0))/t.requests*100):100;return `<article class="site-card"><div class="site-title"><div><b>${esc(site.domain)}</b><small>${esc(site.type)} · ${esc(name)}</small></div><span class="state ${site.status==="online"?"":"error"}">${esc(site.status)}</span></div><div class="site-stats"><div><b>${views}</b><span>page loads</span></div><div><b>${people}</b><span>visitors</span></div><div><b>${fmtAvailability(a?.percent||0)}</b><span>reachable</span></div><div><b>${success.toFixed(1)}%</b><span>successful</span></div><div><b>${people?(views/people).toFixed(1):"0"}</b><span>pages / visitor</span></div><div><b>${fmtBytes(t.bytes||0)}</b><span>served</span></div></div><div class="site-chart chart"><canvas id="site-chart-${esc(name)}"></canvas><div class="chart-empty" id="site-empty-${esc(name)}">No visitor history.</div></div></article>`;}).join("");
  for(const name of publicSet){const siteTraffic=(history.traffic||[]).filter(x=>x.site===name),successPoints=siteTraffic.map(x=>({ts:x.bucket,value:Math.max(0,(x.requests||0)-(x.s4xx||0)-(x.s5xx||0))})),failPoints=siteTraffic.map(x=>({ts:x.bucket,value:(x.s4xx||0)+(x.s5xx||0)}));chart(`#site-chart-${CSS.escape(name)}`,[{name:"Successful",color:colors.blue,points:successPoints,format:v=>Math.round(v)},{name:"Success trend",color:colors.blue,points:trendPoints(successPoints),format:v=>Number(v).toFixed(1),dashed:true,width:1.5,opacity:.7},{name:"Failed",color:colors.amber,points:failPoints,format:v=>Math.round(v)}],{empty:`#site-empty-${CSS.escape(name)}`,min:0,axis:v=>Math.round(v)});}
  const samples=history.samples||[],rates=[];for(let i=1;i<samples.length;i++){const dt=samples[i].ts-samples[i-1].ts;if(dt<=0||dt>3600)continue;rates.push({ts:samples[i].ts,down:Math.max(0,(samples[i].rx-samples[i-1].rx)*8/dt/1e6),up:Math.max(0,(samples[i].tx-samples[i-1].tx)*8/dt/1e6)});}chart("#network-chart",[{name:"Download",color:colors.blue,points:rates.map(x=>({ts:x.ts,value:x.down})),format:v=>`${v.toFixed(v<1?2:1)} Mbps`},{name:"Upload",color:colors.green,points:rates.map(x=>({ts:x.ts,value:x.up})),format:v=>`${v.toFixed(v<1?2:1)} Mbps`}],{empty:"#network-empty",min:0,axis:v=>v.toFixed(v<1?2:1),tooltip:v=>`${v.toFixed(2)} Mbps`});
  chart("#system-chart",[{name:"CPU",color:colors.green,points:samples.map(s=>({ts:s.ts,value:s.cpu})),format:fmtPercent},{name:"Memory",color:colors.blue,points:samples.map(s=>({ts:s.ts,value:s.memory})),format:fmtPercent},{name:"Disk",color:colors.amber,points:samples.map(s=>({ts:s.ts,value:s.disk})),format:fmtPercent},{name:"Battery",color:colors.purple,points:samples.map(s=>({ts:s.ts,value:s.battery})),format:fmtPercent}],{empty:"#system-empty",min:0,max:100,axis:v=>`${Math.round(v)}%`,tooltip:fmtPercent});
  chart("#temperature-chart",[{name:"Temperature",color:colors.red,points:samples.map(s=>({ts:s.ts,value:s.temperature})),format:v=>`${Number(v).toFixed(1)} °C`}],{empty:"#temperature-empty",min:0,max:100,axis:v=>`${Math.round(v)}°`,tooltip:v=>`${Number(v).toFixed(1)} °C`});
  const summary=history.summary||{};$("#temperature-summary").textContent=summary.maximum_temperature_c!=null?`In this range: max ${summary.maximum_temperature_c} °C · average ${summary.average_temperature_c} °C`:"No temperature history";
  errorRows=history.http_errors||[];renderErrors();$("#error-summary").textContent=`${errorRows.length} most recent · ${errors} total in range`;
  const eventInfo={
    manager_started:["success","Manager started","▶"],manager_stopped:["warning","Manager stopped","■"],
    backend_started:["success","Backend started","▶"],backend_stopped:["warning","Backend stopped","■"],
    backend_restart:["warning","Backend restarted","↻"],backend_error:["critical","Backend error","!"],
    website_added:["info","Website added","+"],website_removed:["warning","Website removed","−"],
    website_updated:["info","Website updated","↻"],website_paused:["warning","Website paused","‖"],website_resumed:["success","Website resumed","▶"],website_recovered:["success","Website recovered","✓"],
    website_unreachable:["critical","Website unreachable","!"],configuration_applied:["success","Configuration applied","✓"],
    caddy_error:["critical","Caddy error","!"],configuration_error:["critical","Configuration rejected","!"],
    configuration_recovered:["success","Configuration repaired","✓"],ddns_error:["critical","Dynamic DNS error","!"],
    ddns_recovered:["success","Dynamic DNS recovered","✓"],public_ip_change:["info","Public IP changed","↗"],
    updates_available:["warning","Updates available","↓"],system_updated:["success","System updated","✓"],
    reboot_required:["warning","Restart required","↻"],health_warning:["critical","Health warning","!"],
    health_recovered:["success","Health warning resolved","✓"]
  };
  const events=history.events||[];
  $("#event-count").textContent=`${events.length} event${events.length===1?"":"s"} in selected range`;
  $("#events").innerHTML=events.map(e=>{const [severity,title,icon]=eventInfo[e.kind]||["info",e.kind.replaceAll("_"," "),"•"];const site=e.site?(current.websites?.[e.site]?.domain||e.site):"";return `<div class="event ${severity}"><div class="event-icon" aria-hidden="true">${icon}</div><div class="event-copy"><div><b>${esc(title)}</b>${site?`<span class="event-site">${esc(site)}</span>`:""}</div><p>${esc(e.message)}</p></div><time datetime="${new Date(e.ts*1000).toISOString()}"><b>${new Date(e.ts*1000).toLocaleDateString([], {month:"short",day:"numeric"})}</b><span>${new Date(e.ts*1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit",second:"2-digit"})}</span></time></div>`;}).join("")||'<div class="empty-state">No significant events occurred in this time range.</div>';
  const nowSeconds=Date.now()/1000;$("#outage-list").innerHTML=[...outages].reverse().map(o=>{const affected=[...o.sites].map(site=>current.websites?.[site]?.domain||site);return `<article class="outage-item"><div class="outage-label">${esc(o.label)}</div><div class="outage-main"><div><b>${esc(o.allSites?"All public websites":affected.join(", "))}</b><span class="outage-reason">${esc(reasonNames[o.reason]||o.reason.replaceAll("_"," "))}</span></div><p>Affected: ${esc(affected.join(", "))}${o.detail?` · ${esc(o.detail)}`:""}</p><small>${new Date(o.started*1000).toLocaleString()} · <strong>${esc(fmtDuration((o.ended||nowSeconds)-o.started))}</strong>${o.ended?"":" · ongoing"}</small></div></article>`;}).join("");$("#empty-outages").hidden=outages.length>0;
}

function renderErrors(){const query=$("#error-search").value.toLowerCase(),status=$("#error-status").value,filtered=errorRows.filter(e=>(!status||String(e.status).startsWith(status))&&(!query||`${e.site} ${e.uri}`.toLowerCase().includes(query)));$("#http-errors").innerHTML=filtered.map(e=>`<tr><td>${new Date(e.ts*1000).toLocaleString()}</td><td>${esc(currentData.websites?.[e.site]?.domain||e.site)}</td><td><span class="status-code s${Math.floor(e.status/100)}">${e.status}</span></td><td>${esc(e.method)}</td><td title="${esc(e.uri)}">${esc(e.uri)}</td></tr>`).join("");$("#empty-errors").hidden=filtered.length>0;}

async function load(forceHistory=false){if(!sessionData.authenticated)return;try{const response=await fetch(`/api/dashboard?hours=${$("#range").value}`,{cache:"no-store"});if(response.status===401){showLogin();return;}if(!response.ok)throw new Error(`HTTP ${response.status}`);const payload=await response.json();currentData=payload.current||{};historyData=payload.history||{};renderLive(currentData);if(forceHistory||Date.now()-lastHistoryRender>14000){renderHistory(currentData,historyData);lastHistoryRender=Date.now();}}catch(error){$("#alerts").innerHTML='<div class="health-banner critical"><b>Monitoring connection lost.</b><span>The page will retry automatically.</span></div>';}}

function showLogin(){sessionData={authenticated:false,csrf:null};document.querySelectorAll(".modal").forEach(m=>m.hidden=true);$("#login-screen").hidden=false;$(".shell").inert=true;$("#login-password").value="";}
function toast(message,error=false){const host=$("#toast");clearTimeout(host._timeout);host.textContent=message;host.className=`toast${error?" error":""}`;host.hidden=false;host._timeout=setTimeout(()=>host.hidden=true,4000);}
function confirmControl(title,message){return new Promise(resolve=>{if(confirmAction)confirmAction(false);confirmAction=resolve;$("#confirm-title").textContent=title;$("#confirm-message").textContent=message;$("#confirm-dialog").hidden=false;$("#confirm-cancel").focus();});}
async function postControl(path,body={}){const response=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":sessionData.csrf},body:JSON.stringify(body)});const payload=await response.json();if(response.status===401)showLogin();if(!response.ok)throw new Error(payload.error||`HTTP ${response.status}`);return payload;}
async function getJson(path){const response=await fetch(path,{cache:"no-store"}),payload=await response.json();if(response.status===401)showLogin();if(!response.ok)throw new Error(payload.error||`HTTP ${response.status}`);return payload;}
function downloadUrl(url){const link=document.createElement("a");link.href=url;link.download="";document.body.append(link);link.click();link.remove();}
async function openFiles(site,path=""){fileSite=site;filePath=path;$("#files-dialog").hidden=false;$("#files-title").textContent=currentData.websites?.[site]?.domain||site;await loadFiles();}
async function loadFiles(){try{const data=await getJson(`/api/files?site=${encodeURIComponent(fileSite)}&path=${encodeURIComponent(filePath)}`);$("#files-up").disabled=!filePath;$("#file-count").textContent=`${data.items.length} item${data.items.length===1?"":"s"}`;const parts=filePath?filePath.split("/"):[];$("#files-breadcrumbs").innerHTML=`<button data-path="">${esc(fileSite)}</button>${parts.map((part,index)=>`<span>/</span><button data-path="${esc(parts.slice(0,index+1).join("/"))}">${esc(part)}</button>`).join("")}`;$("#file-list").innerHTML=data.items.map(item=>`<div class="file-row ${item.type}"><button class="file-open" data-file-path="${esc(item.path)}" data-file-type="${item.type}"><i>${item.type==="folder"?"▰":"▤"}</i><span><b>${esc(item.name)}</b><small>${item.type==="folder"?"Folder":"File"}</small></span></button><time>${new Date(item.modified*1000).toLocaleString()}</time><span class="file-size">${item.type==="file"?fmtBytes(item.size):"—"}</span><div class="file-actions"><button class="icon-button" data-file-download="${esc(item.path)}" ${item.type==="folder"?"disabled":""} aria-label="Download ${esc(item.name)}" data-tip="Download">↓</button><button class="icon-button" data-file-rename="${esc(item.path)}" data-file-name="${esc(item.name)}" aria-label="Rename ${esc(item.name)}" data-tip="Rename">✎</button><button class="icon-button danger-icon" data-file-delete="${esc(item.path)}" aria-label="Delete ${esc(item.name)}" data-tip="Delete">×</button></div></div>`).join("");$("#file-empty").hidden=data.items.length>0;}catch(error){toast(error.message,true);}}

$("#range").addEventListener("change",()=>load(true));$("#availability-filter").addEventListener("change",()=>renderHistory(currentData,historyData));$("#error-search").addEventListener("input",renderErrors);$("#error-status").addEventListener("change",renderErrors);$(".updates-panel .install-updates").addEventListener("click",async()=>{const approved=await confirmControl("Install Ubuntu updates?","The fixed-action helper can install only official configured Ubuntu package updates.");if(!approved)return;try{await postControl("/api/install-updates",{});toast("Update installation queued");await load();}catch(error){toast(error.message,true);}});
document.addEventListener("click",async event=>{const fileButton=event.target.closest("[data-files]");if(fileButton)return openFiles(fileButton.dataset.files);const removeSite=event.target.closest("[data-delete-site]");if(removeSite){deleteSite=removeSite.dataset.deleteSite;const site=currentData.websites?.[deleteSite]||currentData.deployments?.["site-"+deleteSite]||{};$("#site-delete-domain").textContent=site.domain||deleteSite;$("#site-delete-required").textContent=deleteSite;$("#site-delete-confirmation").value="";$("#site-delete-error").textContent="";$("#site-delete-dialog").hidden=false;$("#site-delete-confirmation").focus();return;}const button=event.target.closest(".service-row [data-action]");if(!button)return;const {site,service,action}=button.dataset;if(service){const approved=await confirmControl(`Restart ${service}?`,"This system service will be briefly unavailable.");if(!approved)return;try{await postControl("/api/service-control",{service,action});toast(`${service}: restart requested`);setTimeout(()=>load(true),2500);}catch(error){toast(error.message,true);}return;}const domain=currentData.websites?.[site]?.domain||site,label=action==="pause"?"Pause website?":action==="resume"?"Resume website?":"Restart backend?",message=action==="pause"?`${domain} will immediately stop serving on the LAN and internet until resumed.`:action==="resume"?`${domain} will start serving again.`:`The Python process for ${domain} will restart. A very short interruption is expected.`,approved=await confirmControl(label,message);if(!approved)return;try{await postControl("/api/site-control",{site,action});toast(`${domain}: ${action} requested`);setTimeout(()=>load(true),1800);}catch(error){toast(error.message,true);}});
document.addEventListener("click",async event=>{const button=event.target.closest("[data-server-action]");if(!button)return;const approved=await confirmControl("Refresh update information?","The cached Ubuntu package update list will be checked again.");if(!approved)return;try{await postControl("/api/server-control",{action:"refresh_updates"});toast("Update check requested");setTimeout(()=>load(true),1800);}catch(error){toast(error.message,true);}});
$("#confirm-cancel").addEventListener("click",()=>{$("#confirm-dialog").hidden=true;confirmAction?.(false);confirmAction=null;});$("#confirm-accept").addEventListener("click",()=>{$("#confirm-dialog").hidden=true;confirmAction?.(true);confirmAction=null;});
$("#login-form").addEventListener("submit",async event=>{event.preventDefault();$("#login-error").textContent="";try{const response=await fetch("/api/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({password:$("#login-password").value})}),payload=await response.json();if(!response.ok)throw new Error(payload.error||"Login failed");sessionData=payload;$("#login-password").value="";$("#login-screen").hidden=true;$(".shell").inert=false;await load(true);}catch(error){$("#login-error").textContent=error.message;}});
$("#change-password").addEventListener("click",()=>{$("#password-form").reset();$("#password-error").textContent="";$("#password-dialog").hidden=false;$("#current-password").focus();});$("#password-cancel").addEventListener("click",()=>$("#password-dialog").hidden=true);$("#password-form").addEventListener("submit",async event=>{event.preventDefault();$("#password-error").textContent="";try{await postControl("/api/change-password",{current_password:$("#current-password").value,new_password:$("#new-password").value,confirm_password:$("#repeat-password").value});$("#password-dialog").hidden=true;toast("Observatory password changed");}catch(error){$("#password-error").textContent=error.message;}});
$("#files-close").addEventListener("click",()=>$("#files-dialog").hidden=true);$("#files-up").addEventListener("click",()=>{filePath=filePath.split("/").slice(0,-1).join("/");loadFiles();});$("#files-breadcrumbs").addEventListener("click",event=>{const button=event.target.closest("[data-path]");if(button){filePath=button.dataset.path;loadFiles();}});
$("#file-list").addEventListener("click",async event=>{const rename=event.target.closest("[data-file-rename]");if(rename){const newName=prompt("New file or folder name",rename.dataset.fileName);if(!newName||newName===rename.dataset.fileName)return;const approved=await confirmControl("Rename item?",`${rename.dataset.fileRename} will be renamed to ${newName}.`);if(!approved)return;try{await postControl("/api/file-rename",{site:fileSite,path:rename.dataset.fileRename,name:newName});toast("Renamed");await loadFiles();}catch(error){toast(error.message,true);}return;}const open=event.target.closest("[data-file-path]"),download=event.target.closest("[data-file-download]"),remove=event.target.closest("[data-file-delete]");if(download)return downloadUrl(`/api/file-download?site=${encodeURIComponent(fileSite)}&path=${encodeURIComponent(download.dataset.fileDownload)}`);if(remove){const approved=await confirmControl("Delete file or folder?",`${remove.dataset.fileDelete} will be permanently removed. This cannot be undone.`);if(!approved)return;try{await postControl("/api/file-delete",{site:fileSite,path:remove.dataset.fileDelete});toast("Deleted");await loadFiles();}catch(error){toast(error.message,true);}return;}if(!open)return;if(open.dataset.fileType==="folder"){filePath=open.dataset.filePath;return loadFiles();}try{const data=await getJson(`/api/file?site=${encodeURIComponent(fileSite)}&path=${encodeURIComponent(open.dataset.filePath)}`);editorPath=data.path;$("#editor-title").textContent=data.path;$("#editor-content").value=data.content;$("#editor-dialog").hidden=false;}catch(error){toast(`${error.message}. Use Download for binary or large files.`,true);}});
$("#editor-close").addEventListener("click",()=>$("#editor-dialog").hidden=true);$("#editor-download").addEventListener("click",()=>downloadUrl(`/api/file-download?site=${encodeURIComponent(fileSite)}&path=${encodeURIComponent(editorPath)}`));$("#editor-delete").addEventListener("click",async()=>{const approved=await confirmControl("Delete this file?",`${editorPath} will be permanently removed.`);if(!approved)return;try{await postControl("/api/file-delete",{site:fileSite,path:editorPath});$("#editor-dialog").hidden=true;toast("File deleted");await loadFiles();}catch(error){toast(error.message,true);}});$("#editor-form").addEventListener("submit",async event=>{event.preventDefault();const approved=await confirmControl("Save file changes?",`Replace the contents of ${editorPath}?`);if(!approved)return;try{await postControl("/api/file-save",{site:fileSite,path:editorPath,content:$("#editor-content").value});$("#editor-dialog").hidden=true;toast("File saved");await loadFiles();}catch(error){toast(error.message,true);}});
$("#folder-new").addEventListener("click",async()=>{const name=prompt("New folder name");if(!name)return;const path=[filePath,name].filter(Boolean).join("/"),approved=await confirmControl("Create folder?",`Create ${path} inside ${fileSite}?`);if(!approved)return;try{await postControl("/api/folder-create",{site:fileSite,path});toast("Folder created");await loadFiles();}catch(error){toast(error.message,true);}});
async function uploadSelection(input,isFolder){const files=[...input.files];input.value="";if(!files.length)return;const total=files.reduce((sum,file)=>sum+file.size,0),label=isFolder?(files[0].webkitRelativePath.split("/")[0]||"folder"):`${files.length} file${files.length===1?"":"s"}`,approved=await confirmControl(`Upload ${isFolder?"folder":"files"}?`,`Upload ${label} (${files.length} files, ${fmtBytes(total)}) into ${filePath||fileSite}? Existing files will not be overwritten.`);if(!approved)return;const panel=$("#upload-progress"),meter=$("#upload-meter"),detail=$("#upload-detail");panel.hidden=false;meter.max=files.length;meter.value=0;try{const authorization=await postControl("/api/upload-authorize",{site:fileSite,path:filePath});for(let index=0;index<files.length;index++){const file=files[index],relative=isFolder?file.webkitRelativePath:file.name;if(file.size>authorization.max_file_bytes)throw new Error(`${relative} exceeds the per-file upload limit`);$("#upload-title").textContent=`Uploading ${index+1} of ${files.length}`;detail.textContent=`${relative} · ${fmtBytes(file.size)}`;const response=await fetch(`/api/file-upload?token=${encodeURIComponent(authorization.token)}&path=${encodeURIComponent(relative)}`,{method:"PUT",headers:{"Content-Type":"application/octet-stream","X-CSRF-Token":sessionData.csrf},body:file});const result=await response.json();if(!response.ok)throw new Error(`${relative}: ${result.error||`HTTP ${response.status}`}`);meter.value=index+1;}toast(`${label} uploaded successfully`);await loadFiles();}catch(error){toast(error.message,true);}finally{setTimeout(()=>panel.hidden=true,1200);}}
$("#file-upload").addEventListener("change",event=>uploadSelection(event.target,false));
$("#edit-server-config").addEventListener("click",async()=>{try{const data=await getJson("/api/server-config");$("#server-config-content").value=data.content;$("#server-config-error").textContent="";$("#server-config-dialog").hidden=false;}catch(error){toast(error.message,true);}});$("#server-config-close").addEventListener("click",()=>$("#server-config-dialog").hidden=true);$("#server-config-cancel").addEventListener("click",()=>$("#server-config-dialog").hidden=true);$("#server-config-form").addEventListener("submit",async event=>{event.preventDefault();const approved=await confirmControl("Save global configuration?","Invalid settings can stop services. The JSON will be validated before it is saved.");if(!approved)return;try{await postControl("/api/server-config",{content:$("#server-config-content").value});$("#server-config-dialog").hidden=true;toast("Global configuration saved");setTimeout(()=>load(true),1500);}catch(error){$("#server-config-error").textContent=error.message;}});
function updateSiteForm(){const type=$("#site-type").value,github=type==="github",runtime=github?$("#github-runtime").value:type,ssh=$("#github-transport").value==="ssh";$("#github-fields").hidden=!github;$("#github-repo").required=github;$("#github-identity-field").hidden=!ssh;$("#github-access-hint").textContent=ssh?"Use a read-only SSH deploy key on this machine.":"Public repositories require no credentials.";$("#site-port-field").hidden=!["python","php"].includes(runtime);$("#site-upstream-field").hidden=type!=="proxy";$("#site-upstream").required=type==="proxy";$("#github-entry-label").textContent=runtime==="python"?"Python entrypoint":"Document root";}
$("#create-site").addEventListener("click",()=>{$("#site-form").reset();updateSiteForm();$("#site-error").textContent="";$("#site-dialog").hidden=false;$("#site-name").focus();});$("#site-cancel").addEventListener("click",()=>$("#site-dialog").hidden=true);$("#site-close").addEventListener("click",()=>$("#site-dialog").hidden=true);$("#site-type").addEventListener("change",updateSiteForm);$("#github-transport").addEventListener("change",updateSiteForm);$("#github-runtime").addEventListener("change",()=>{$("#github-entry").value=$("#github-runtime").value==="python"?"server.py":".";updateSiteForm();});
$("#site-form").addEventListener("submit",async event=>{event.preventDefault();const type=$("#site-type").value,runtime=$("#github-runtime").value,payload={name:$("#site-name").value,domain:$("#site-domain").value,type,upstream:$("#site-upstream").value,public:$("#site-public").checked};if(type==="github"){payload.runtime=runtime;payload.root=$("#github-entry").value;payload.entrypoint=$("#github-entry").value;payload.github={repository:$("#github-repo").value.trim(),source:$("#github-source").value.trim()||".",transport:$("#github-transport").value,identity:$("#github-transport").value==="ssh"?$("#github-identity").value.trim():"",auto_update:$("#github-auto").checked,preserve:$("#github-preserve").value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean)};}const approved=await confirmControl("Create new website?",(type==="github"?"Only deploy code you trust. ":"")+(payload.public?"This domain will be published through HTTPS once the site and DNS are ready.":"The new website starts unpublished."));if(!approved)return;try{const result=await postControl("/api/site-create",payload);$("#site-dialog").hidden=true;toast(result.port?`Website created · LAN port ${result.port}`:"Website created");await load(true);activateTab("websites");}catch(error){$("#site-error").textContent=error.message;}});
$("#site-delete-cancel").addEventListener("click",()=>$("#site-delete-dialog").hidden=true);$("#site-delete-form").addEventListener("submit",async event=>{event.preventDefault();const confirmation=$("#site-delete-confirmation").value;if(confirmation!==deleteSite){$("#site-delete-error").textContent="The website folder name does not match.";return;}const domain=currentData.websites?.[deleteSite]?.domain||deleteSite,approved=await confirmControl("Final confirmation",`Remove ${domain} from service and move its entire folder to quarantine?`);if(!approved)return;try{const result=await postControl("/api/site-delete",{site:deleteSite,confirmation});$("#site-delete-dialog").hidden=true;toast(`${domain} removed. Recovery folder: ${result.quarantine}`);setTimeout(()=>load(true),1500);}catch(error){$("#site-delete-error").textContent=error.message;}});

let resizeTimer;window.addEventListener("resize",()=>{clearTimeout(resizeTimer);resizeTimer=setTimeout(()=>renderHistory(currentData,historyData),150)});window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change",()=>renderHistory(currentData,historyData));
async function tick(){await load();setTimeout(tick,(currentData.server_settings?.snapshot_seconds||5)*1000)}
async function boot(){try{const response=await fetch("/api/session",{cache:"no-store"}),session=await response.json();sessionData=session;if(session.authenticated){$("#login-screen").hidden=true;$(".shell").inert=false;await load(true);}else {showLogin();if(session.trusted_transport===false)$("#login-error").textContent="Use HTTPS or this computer’s localhost to sign in.";}}catch(error){$("#login-error").textContent="Could not contact the Observatory service.";}setTimeout(tick,5000);}boot();
async function droppedEntries(dataTransfer){const records=[];const walk=entry=>new Promise((resolve,reject)=>{if(entry.isFile)entry.file(file=>{records.push({file,relative:entry.fullPath.replace(/^\//,"")});resolve();},reject);else{const reader=entry.createReader(),children=[];const read=()=>reader.readEntries(async batch=>{if(!batch.length){for(const child of children)await walk(child);resolve();return;}children.push(...batch);read();},reject);read();}});for(const item of dataTransfer.items||[]){const entry=item.webkitGetAsEntry?.();if(entry)await walk(entry);else{const file=item.getAsFile?.();if(file)records.push({file,relative:file.name});}}return records;}
async function uploadDropped(records){if(!records.length)return;const total=records.reduce((sum,item)=>sum+item.file.size,0),approved=await confirmControl("Upload items?",`Upload ${records.length} files (${fmtBytes(total)}) into ${filePath||fileSite}? Folder structure will be preserved.`);if(!approved)return;const panel=$("#upload-progress"),meter=$("#upload-meter"),detail=$("#upload-detail");panel.hidden=false;meter.max=records.length;meter.value=0;try{const authorization=await postControl("/api/upload-authorize",{site:fileSite,path:filePath});for(let index=0;index<records.length;index++){const {file,relative}=records[index];if(file.size>authorization.max_file_bytes)throw new Error(`${relative} exceeds the per-file upload limit`);$("#upload-title").textContent=`Uploading ${index+1} of ${records.length}`;detail.textContent=`${relative} · ${fmtBytes(file.size)}`;const response=await fetch(`/api/file-upload?token=${encodeURIComponent(authorization.token)}&path=${encodeURIComponent(relative)}`,{method:"PUT",headers:{"Content-Type":"application/octet-stream","X-CSRF-Token":sessionData.csrf},body:file}),result=await response.json();if(!response.ok)throw new Error(`${relative}: ${result.error||`HTTP ${response.status}`}`);meter.value=index+1;}toast("Upload completed");await loadFiles();}catch(error){toast(error.message,true);}finally{setTimeout(()=>panel.hidden=true,1200);}}
const fileManager=$(".file-manager");fileManager.addEventListener("dragover",event=>{event.preventDefault();fileManager.classList.add("drop-ready");});fileManager.addEventListener("dragleave",event=>{if(!fileManager.contains(event.relatedTarget))fileManager.classList.remove("drop-ready");});fileManager.addEventListener("drop",async event=>{event.preventDefault();fileManager.classList.remove("drop-ready");await uploadDropped(await droppedEntries(event.dataTransfer));});
const globalHealth=$("#global-health"),alertsHost=$("#alerts");if(globalHealth&&alertsHost)globalHealth.append(alertsHost);
const serverPanels=$("#server-panels"),systemSection=$("#system"),coreServices=$("#system-service-list")?.closest(".service-group"),configPanel=$("#edit-server-config")?.closest(".panel");if(serverPanels){if(configPanel)serverPanels.append(configPanel);if(coreServices)serverPanels.append(coreServices);if(systemSection)for(const child of [...systemSection.children])if(!child.classList.contains("section-title"))serverPanels.append(child);}systemSection?.remove();
function activateTab(name,updateHash=true){if(name==="deployments")name="websites";const requested=document.getElementById(name),selected=requested?.classList.contains("dashboard-section")?requested:document.getElementById("overview");$("#page-title").textContent=document.querySelector(`.tab-bar [data-tab="${selected.id}"] span`)?.textContent||"Overview";document.querySelectorAll(".dashboard-section").forEach(section=>section.hidden=section!==selected);document.querySelectorAll(".tab-bar [data-tab]").forEach(button=>{const active=button.dataset.tab===selected.id;button.classList.toggle("active",active);if(active){
    button.setAttribute("aria-current","page");
    const rail=button.parentElement;
    if(rail.scrollWidth>rail.clientWidth){
      const start=button.getBoundingClientRect().left-rail.getBoundingClientRect().left+rail.scrollLeft;
      rail.scrollLeft=Math.max(0,start-(rail.clientWidth-button.offsetWidth)/2);
    }
  }else button.removeAttribute("aria-current");});if(updateHash)history.replaceState(null,"",`#${selected.id}`);if(selected.id==="websites")loadFavicons($("#website-service-list"));document.documentElement.scrollTop=0;document.body.scrollTop=0;setTimeout(()=>{if(historyData.range)renderHistory(currentData,historyData);},0);}
$(".tab-bar").addEventListener("click",event=>{const button=event.target.closest("[data-tab]");if(button)activateTab(button.dataset.tab);});
activateTab(location.hash.slice(1)||"overview",false);

$(".control-brand").addEventListener("click",event=>{event.preventDefault();activateTab("overview");});$("#logout-button").addEventListener("click",async()=>{try{await postControl("/api/logout");}catch(error){toast(error.message,true);return;}showLogin();});
document.addEventListener("click",async event=>{const check=event.target.closest("[data-deploy-check]"),apply=event.target.closest("[data-deploy-apply]");if(!check&&!apply)return;const button=check||apply,target=check?button.dataset.deployCheck:button.dataset.deployApply;if(apply&&!await confirmControl(target==="server"?"Update Observatory?":"Deploy revision?",target==="server"?"The server platform will restart briefly. Hosted websites and configuration will be preserved.":`Deploy revision ${button.dataset.revision.slice(0,8)}? Protected files stay untouched.`))return;button.disabled=true;try{await postControl("/api/deployment",{target,action:check?"check":"deploy",revision:button.dataset.revision});toast(check?"Update check queued":"Deployment queued");setTimeout(()=>load(true),2500);}catch(error){toast(error.message,true);}finally{button.disabled=false;}});

document.addEventListener("click",async event=>{const button=event.target.closest("[data-deploy-policy]");if(!button)return;event.preventDefault();const target=button.dataset.deployPolicy,enabled=button.dataset.enable==="true";const message=enabled?(target==="server"?"Future main-branch changes will update and restart Observatory automatically. Only enable this for tested releases.":"New main-branch revisions will be deployed without further confirmation."):"New revisions will wait for your approval.";if(!await confirmControl(enabled?"Enable automatic updates?":"Switch to manual updates?",message))return;button.disabled=true;try{await postControl("/api/deployment-policy",{target,auto_update:enabled});toast(enabled?"Automatic updates enabled":"Manual updates enabled");await load(true);}catch(error){toast(error.message,true);}finally{button.disabled=false;}});

// Keep keyboard interaction inside the topmost dialog, including nested confirmations.
const overlays = [...document.querySelectorAll(".modal,.login-screen")];
const dialogCloseIds = {
  "confirm-dialog":"confirm-cancel","password-dialog":"password-cancel",
  "files-dialog":"files-close","editor-dialog":"editor-close","site-dialog":"site-cancel",
  "site-delete-dialog":"site-delete-cancel","server-config-dialog":"server-config-cancel"
};
let topOverlay = null;
let lastActionControl = null;
document.addEventListener("pointerdown",event=>{
  const control=event.target.closest?.("button,a[href],input,select,textarea");
  if(control && !control.disabled)lastActionControl=control;
},true);
document.addEventListener("keydown",event=>{
  if((event.key==="Enter"||event.key===" ")&&document.activeElement?.matches("button,a[href]")){
    lastActionControl=document.activeElement;
  }
},true);
const focusReturn = new WeakMap();
const visibleControls = overlay => [...overlay.querySelectorAll(
  'button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], [tabindex="0"]'
)].filter(node=>node.getClientRects().length && !node.closest("[hidden]"));
function syncOverlays(){
  const visible = overlays.filter(node=>!node.hidden);
  const z = node => Number(getComputedStyle(node).zIndex)||0;
  const next = visible.sort((a,b)=>z(a)-z(b)).at(-1)||null;
  $(".shell").inert = !!next;
  for(const node of overlays)node.inert=!!next&&node!==next;
  if(next===topOverlay)return;
  const previous = topOverlay;
  const returning = previous?.hidden ? focusReturn.get(previous) : null;
  if(next && !focusReturn.has(next)){
    const active=document.activeElement;
    const relevant=node=>node?.isConnected && (previous ? previous.contains(node) : $(".shell").contains(node));
    focusReturn.set(next,relevant(active)?active:relevant(lastActionControl)?lastActionControl:null);
  }
  if(previous?.hidden)focusReturn.delete(previous);
  topOverlay=next;
  if(returning?.isConnected && (!next||next.contains(returning)))returning.focus({preventScroll:true});
  if(next && !next.contains(document.activeElement)){
    (next.querySelector("[autofocus]")||visibleControls(next)[0])?.focus({preventScroll:true});
  }
}
const overlayObserver=new MutationObserver(syncOverlays);
for(const node of overlays)overlayObserver.observe(node,{attributeFilter:["hidden"]});
syncOverlays();
document.addEventListener("keydown",event=>{
  if(!topOverlay)return;
  if(event.key==="Escape"){
    const id=dialogCloseIds[topOverlay.id];
    if(id){event.preventDefault();document.getElementById(id)?.click();}
  }
  if(event.key!=="Tab")return;
  const controls=visibleControls(topOverlay), first=controls[0], last=controls.at(-1);
  if(!first){event.preventDefault();return;}
  if(event.shiftKey && (document.activeElement===first||!topOverlay.contains(document.activeElement))){
    event.preventDefault();last.focus();
  }else if(!event.shiftKey && (document.activeElement===last||!topOverlay.contains(document.activeElement))){
    event.preventDefault();first.focus();
  }
});
const controlTooltip=document.createElement("div");
controlTooltip.className="control-tooltip";
controlTooltip.setAttribute("aria-hidden","true");
document.body.append(controlTooltip);
let tipAnchor=null;
function hideControlTip(){controlTooltip.style.display="none";tipAnchor=null;}
function showControlTip(event){
  const button=event.target.closest?.("[data-tip]:not(:disabled)");
  if(!button || event.pointerType==="touch")return;
  tipAnchor=button;
  controlTooltip.textContent=button.dataset.tip;
  controlTooltip.style.display="block";
  const rect=button.getBoundingClientRect(), width=controlTooltip.offsetWidth, height=controlTooltip.offsetHeight;
  controlTooltip.style.left=`${Math.max(8,Math.min(innerWidth-width-8,rect.left+(rect.width-width)/2))}px`;
  controlTooltip.style.top=`${Math.max(8,rect.bottom+height+7<innerHeight?rect.bottom+6:rect.top-height-6)}px`;
}
for(const type of ["pointerover","focusin"])document.addEventListener(type,showControlTip);
for(const type of ["pointerout","focusout"])document.addEventListener(type,event=>{
  if(tipAnchor?.contains(event.target)&&!tipAnchor.contains(event.relatedTarget))hideControlTip();
});
for(const type of ["scroll","resize"])window.addEventListener(type,hideControlTip,{passive:true,capture:true});
document.addEventListener("click",hideControlTip);
