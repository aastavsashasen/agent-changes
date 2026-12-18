"use strict";
const $ = id => document.getElementById(id);
const element = (tag, text = "", css = "") => {
  const e = document.createElement(tag);
  e.className = css;
  e.textContent = text;
  return e;
};
function saved(name, val) {
  try {
    if (val !== undefined) localStorage.setItem("agentChanges." + name, val);
    return localStorage.getItem("agentChanges." + name);
  } catch {return null;}
}
let focusId, checkout, peerOrigin;
// The containing conversation stays fixed as the user explores other chats.
// Do not infer it from the selected review, shared server, or another tab.
let hostThread;
const isThread=id=>typeof id==="string" && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id);
function bindThread(id) {
  hostThread=isThread(id)?id:"";
}
let panelTarget, enabledProjects;
const requests = new Map();
let serial = 0;
const scopes = ["base","reviewed","last"];
let active, catalog, scope = "base", busy = false, generation = 0, pending = null;
let projects = {}, chats = [], project = "", running = false, ready = false;
const layout = $("mode");
layout.value = innerWidth < 820 ? "Unified" : "Split";

function note(text) {
  $("notice").hidden = !text;
  $("notice").textContent = text;
}
let toastTimer;
function toast(message) {
  $("toast").textContent = message;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(()=>$("toast").hidden=true,2300);
}

// MCP Apps bridge. Only the parent frame may reply to outstanding requests.
function rpc(method,params) {
  const id = ++serial;
  return new Promise((resolve,reject)=>{
    const timer = setTimeout(()=>{requests.delete(id);reject(Error("No response from the desktop panel."));},30000);
    requests.set(id,{resolve,reject,timer});
    parent.postMessage({jsonrpc:"2.0",id,method,params},peerOrigin || "*");
  });
}
window.addEventListener("message",e=>{
  if(e.source!==parent || (peerOrigin && peerOrigin!==e.origin)) return;
  const data=e.data, waiter=requests.get(data?.id);
  const incoming=data?.method==="ui/notifications/tool-input"?data.params?.arguments:
    data?.method==="ui/notifications/tool-result"?data.params?._meta?.focus:null;
  if(data?.jsonrpc==="2.0" && incoming?.checkout){
    panelTarget=incoming;
    if(isThread(incoming.thread)) bindThread(incoming.thread);
    if(enabledProjects && Object.hasOwn(enabledProjects,panelTarget.checkout) && !pending && !running) {
      checkout=panelTarget.checkout;
      focusId=panelTarget.chat;
      $("choose").hidden=true;
      $("layout").hidden=false;
      ready=true;
      refresh("refresh");
    }
    return;
  }
  if(data?.jsonrpc!=="2.0" || !waiter || data.method) return;
  if(e.origin!=="null") peerOrigin=e.origin;
  requests.delete(data.id);
  clearTimeout(waiter.timer);
  if(data.error) waiter.reject(Error(data.error.message));
  else waiter.resolve(data.result);
});
async function api(op, params = {}) {
  const response = await rpc("tools/call",{name:"review_action",arguments:{op,checkout,...params}});
  if(response.isError || response._meta?.review === undefined)
    throw Error(response.content?.[0]?.text || "The desktop host did not return review data.");
  return response._meta.review;
}
const ref = () => ({id:active.id, revision:active.revision, scope, project});
function totals(files) {
  return files.length + (files.length === 1 ? " file" : " files") + "   +" +
    files.reduce((n,f)=>n+f.added,0) + "   −" + files.reduce((n,f)=>n+f.removed,0);
}
function absolute(path, root=projects[project].root) {
  return root.includes("\\") ? root+"\\"+path.replaceAll("/","\\") : root+"/"+path;
}
async function copy(value) {
  try {
    await navigator.clipboard.writeText(value);
  } catch {
    const field = element("textarea");
    field.value=value;
    document.body.append(field);
    field.select();
    const ok=document.execCommand("copy");
    field.remove();
    if(!ok) {note("Clipboard blocked. Copy this reference manually  " + value);return;}
  }
  toast("Copied  " + value);
}
function copyButton(value, title) {
  const button = element("button","","copy");
  button.title=title+" · "+value;
  button.setAttribute("aria-label",button.title);
  button.onmousedown=e=>e.preventDefault();
  button.onclick=e=>{e.preventDefault();e.stopPropagation();copy(value);};
  return button;
}
function cell(number, value, style, file, side) {
  const c = element("div", "", "cell " + style);
  if(number===null) return c;
  c.dataset.side=side;
  c.dataset.line=number;
  const sign=style==="removed"?"−":style==="added"?"+":"";
  c.append(copyButton(file+":"+number,side==="old"?"Copy original line":"Copy line"),
    element("span", sign+number, "num"), element("code", value.replace(/\n$/, "")));
  return c;
}
function* rows(data, split, file) {
  for (const group of data) {
    yield element("div", "−" + group[0][1] + "    +" + group[0][3], "hunk");
    for (const [tag, a, old, b, next] of group) {
      const same = tag === "equal";
      if (split) {
        for (let i=0; i<Math.max(old.length,next.length); i++) {
          const e = element("div","","row");
          e.append(cell(i<old.length ? a+i : null, old[i], !same && i<old.length ? "removed" : "",file,"old"),
                   cell(i<next.length ? b+i : null, next[i], !same && i<next.length ? "added" : "",file,"new"));
          yield e;
        }
      } else {
        if (!same) for (let i=0;i<old.length;i++) yield cell(a+i, old[i], "removed",file,"old");
        for (let i=0;i<next.length;i++) yield cell(b+i, next[i], same?"":"added",file,"new");
      }
    }
  }
}
const closestCell=node=>(node?.nodeType===1 ? node : node?.parentElement)?.closest(".cell[data-line]");
document.addEventListener("selectionchange",()=>{
  const sel=window.getSelection(), btn=$("range");
  btn.hidden=true;
  if(!sel || sel.isCollapsed || !sel.rangeCount) return;
  const range=sel.getRangeAt(0);
  const a=closestCell(range.startContainer), b=closestCell(range.endContainer);
  if(!a || !b || a.closest("details")!==b.closest("details")) return;
  const file=a.closest("details").dataset.file;
  const side=a.dataset.side===b.dataset.side?a.dataset.side:"new";
  const selected=Array.from(a.closest("details").querySelectorAll('.cell[data-side="'+side+'"] code'))
    .filter(c=>range.intersectsNode(c) && !(range.endOffset===0 && c.contains(range.endContainer)));
  if(!selected.length) return;
  const lo=selected[0].parentElement.dataset.line, hi=selected.at(-1).parentElement.dataset.line;
  const span = lo===hi ? lo : lo+"-"+hi;
  btn.textContent="Copy "+(side==="old"?"original ":"")+"lines "+span;
  btn.title=file+":"+span;
  btn.onclick=()=>copy(btn.title);
  btn.hidden=false;
});
$("range").onmousedown=e=>e.preventDefault();
async function renderFile(body,path) {
  if (body.childElementCount) return;
  body.append(element("p","Loading changes…","hunk"));
  try {
    const file=absolute(path);
    const groups=await api("file",{...ref(),path});
    if (!body.isConnected) return;
    body.replaceChildren();
    if (!groups.length) body.append(element("p","Empty file or metadata change","hunk"));
    const stream = rows(groups,layout.value==="Split",file);
    function batch() {
      const fragment = document.createDocumentFragment();
      for (let i=0;i<450;i++) {
        const line = stream.next();
        if (line.done) { body.append(fragment); return; }
        fragment.append(line.value);
      }
      const more = element("button","Show more lines","more");
      more.onclick = () => {more.remove();batch();};
      body.append(fragment,more);
    }
    batch();
  } catch(e) {body.textContent=e.message;}
}
function treeRow(f,entry,folders) {
  let branch=$("tree"), prefix="";
  const parts=f.path.split("/");
  const name=parts.pop();
  for(const folder of parts) {
    prefix+=folder+"/";
    if(!folders.has(prefix)) {
      const node=element("details");
      node.open=true;
      node.append(element("summary",folder));
      folders.set(prefix,node);
      branch.append(node);
    }
    branch=folders.get(prefix);
  }
  const row=element("div","","leaf"), link=element("button",name);
  link.title=f.path;
  link.onclick=()=>{
    for(const b of $("tree").querySelectorAll(".current")) b.classList.remove("current");
    link.classList.add("current");
    entry.open=true;
    entry.scrollIntoView({block:"start"});
  };
  row.append(element("small",f.status || "",f.status || ""),link,copyButton(absolute(f.path),"Copy path"));
  branch.append(row);
}
function changesLink(f) {
  const link=element("button","Changes ↗","native");
  link.title="Open this file in ChatGPT’s built-in Changes tab";
  link.onclick=async e=>{
    e.preventDefault();
    e.stopPropagation();
    if(!e.isTrusted || link.disabled) return;
    const request={...ref(),path:f.path};
    link.disabled=true;
    try {
      if(!hostThread && !await chooseConversation()) return;
      await api("native-review",{...request,thread:hostThread});
      toast("Requested ChatGPT Changes · "+f.path);
    } catch(error) { note(error.message); }
    finally {link.disabled=false;}
  };
  return link;
}

// New Tab and global launches can arrive with empty arguments. Never guess
// which conversation hosts a manually opened panel.
function chooseConversation() {
  const dialog=$("conversation"), list=$("destinations");
  list.replaceChildren();
  for(const chat of chats.filter(c=>isThread(c.id))) {
    const b=element("button",chat.title+" · "+chat.id.slice(-6));
    b.onclick=()=>dialog.close(chat.id);
    list.append(b);
  }
  dialog.returnValue="";
  $("dismiss").onclick=()=>dialog.close("");
  return new Promise(resolve=>{
    dialog.onclose=()=>{
      if(isThread(dialog.returnValue)) bindThread(dialog.returnValue);
      resolve(!!hostThread);
    };
    dialog.showModal();
  });
}

let tipTimer,tipRequest=0;
function closeHelp(){
  clearTimeout(tipTimer);
  ++tipRequest;
  $("tip").hidden=true;
  $("help").setAttribute("aria-expanded","false");
}
async function showHelp(){
  clearTimeout(tipTimer);
  if(!active || !$("tip").hidden) return;
  const id=++tipRequest;
  $("help").setAttribute("aria-expanded","true");
  $("tip").hidden=false;
  $("agentModel").textContent="Commit agent";
  $("prompt").textContent="Loading prompt…";
  try {
    const data=await api("prompt",ref());
    if(id!==tipRequest) return;
    $("agentModel").textContent=data.model.toUpperCase().replace("-SOL"," Sol")+" · "+
      data.effort[0].toUpperCase()+data.effort.slice(1);
    $("prompt").textContent=data.prompt;
    $("prompt").scrollTop=0;
  } catch(error) {if(id===tipRequest) $("prompt").textContent=error.message;}
}
const delayClose=()=>{clearTimeout(tipTimer);tipTimer=setTimeout(closeHelp,180);};
for(const node of [$("help"),$("tip")]) {
  node.onmouseenter=showHelp;
  node.onmouseleave=delayClose;
  node.onfocus=showHelp;
  node.onblur=delayClose;
}
$("help").onclick=showHelp;
$("tip").tabIndex=0;
document.addEventListener("keydown",e=>{if(e.key==="Escape")closeHelp();});
document.addEventListener("pointerdown",e=>{if(!e.target.closest(".commitGroup"))closeHelp();});
async function files() {
  const version = ++generation;
  const box = $("files"), folders=new Map();
  box.replaceChildren();
  $("tree").replaceChildren();
  $("fileCount").textContent="0";
  $("range").hidden=true;
  if (!active) { $("total").textContent=""; return; }
  const list = active.scopes[scope] ?? (await api("file",ref())).map(path=>({path}));
  if (version !== generation) return;
  const search = $("search").value.toLowerCase();
  const filtered = list.filter(f=>f.path.toLowerCase().includes(search)).sort((a,b)=>a.path.localeCompare(b.path));
  $("total").textContent = scopes.includes(scope) ? totals(filtered) : filtered.length + " files";
  $("fileCount").textContent=filtered.length;
  $("expand").textContent = "Expand all";
  if (!filtered.length) box.append(element("p",search ? "No matching files" :
    scope==="reviewed" ? "All caught up. No new changes since your checkpoint." : "No changes in this view.","empty"));
  for (const f of filtered) {
    const entry=element("details"), label=element("summary"), body=element("div");
    entry.dataset.file=absolute(f.path);
    label.append(element("small",f.status || "",f.status || ""),element("b",f.path),
      copyButton(entry.dataset.file,"Copy path"));
    const stats = element("span");
    if (f.status) stats.append(element("em","+"+f.added), "  ", element("strong","−"+f.removed));
    label.append(stats,changesLink(f));
    entry.append(label);
    if (active.shared[f.path]) entry.append(element("div","Shared with "+active.shared[f.path].join(", "),"hunk"));
    entry.append(body);
    entry.ontoggle=()=>{if (entry.open) renderFile(body,f.path);};
    box.append(entry);
    treeRow(f,entry,folders);
    if (box.children.length===1) entry.open=true;
  }
}
function selectChat(id, which) {
  const choices=chats.find(c=>c.id===id)?.items || [];
  active=choices.find(t=>t.project===which) || choices[0];
  project=active?.project || "";
}
function pick(id,which) {
  $("summary").open=false;
  selectChat(id,which);
  scope="base";
  $("search").value="";
  render();
  window.scrollTo(0,0);
}
function fallbackSummary(list) {
  return [["A","Added"],["M","Updated"],["D","Removed"]].flatMap(([flag,verb])=>{
    const files=list.filter(f=>f.status===flag).map(f=>f.path.split("/").pop());
    return files.length ? [verb+" "+files.slice(0,3).join(", ")+(files.length>3?" and "+(files.length-3)+" more":"")] : [];
  });
}
function enableButtons() {
  $("mark").disabled=!active || !scopes.includes(scope) || busy || running;
  const canCommit=active?.staged && !Object.keys(active.issues).length && scope==="base" && active.scopes.base.length;
  $("commit").disabled=busy || running || !canCommit;
  $("commit").title=canCommit?"Review all files in this chat and repository":"Stage the full chat and resolve issues, then select All chat changes.";
}
function render() {
  closeHelp();
  $("summary").hidden=!active;
  $("help").disabled=!active;
  const repo=projects[project];
  $("repo").textContent=repo.repo+"  /  "+repo.branch;
  $("name").textContent=active?.title || "No pending reviews";
  $("state").textContent=active ? (Object.keys(active.issues).length ? "Needs attention" :
    active.staged ? "Staged for review" : "In progress")+"  ·  "+active.revision.slice(0,8) : "";
  $("bullets").replaceChildren();
  $("projects").replaceChildren();
  $("chats").replaceChildren();
  for (const chat of chats) {
    const selected=active?.id===chat.id;
    const button=element("button",chat.title,selected?"active":"");
    button.title=chat.id;
    const duplicate=chats.filter(c=>c.title===chat.title).length>1;
    button.append(element("small",(chat.items.some(t=>Object.keys(t.issues).length)?"⚠  ":"")+
      totals(chat.items.flatMap(t=>t.scopes.base))+(duplicate?" · "+chat.id.slice(-6):"")));
    button.onclick=()=>pick(chat.id);
    $("chats").append(button);
    if(!selected) continue;
    if(chat.items.length>1) for(const t of chat.items) {
      const tab=element("button",projects[t.project].repo+" · "+t.scopes.base.length,t===active?"active":"");
      tab.onclick=()=>pick(chat.id,t.project);
      $("projects").append(tab);
    }
    const bullets=active.bullets?.length?active.bullets:fallbackSummary(active.scopes.base);
    $("bullets").replaceChildren(...bullets.map(b=>element("li",b)));
  }
  $("count").textContent=chats.length;
  const unassigned=Object.values(projects).flatMap(p=>p.error?[p.error]:p.unassigned.map(f=>p.repo+"/"+f));
  $("others").hidden=!unassigned.length;
  $("others").querySelector("summary").textContent="No verified owner · "+unassigned.length;
  $("others").querySelector("div").replaceChildren(...unassigned.map(p=>element("p",p)));
  $("issues").replaceChildren();
  $("history").replaceChildren(new Option("Review history",""));
  for (const h of (active?.history||[]).slice().reverse())
    $("history").add(new Option(new Date(h.time*1000).toLocaleString()+" · "+h.id.slice(0,8),h.id));
  $("history").value=scopes.includes(scope)?"":scope;
  $("history").disabled=!active?.history.length;
  for (const [path,problem] of Object.entries({...active?.moves,...active?.relocated,...active?.issues}))
    $("issues").append(element("div",path+" · "+problem));
  for (const b of $("scopes").children) b.classList.toggle("active",b.dataset.key===scope);
  enableButtons();
  files().catch(e=>note(e.message));
}
function indexReviews(next) {
  projects={"":next,...next.projects};
  const ids=new Map();
  for(const [key,p] of Object.entries(projects)) for (const t of p.chats || []) {
    if(!ids.has(t.id)) ids.set(t.id,{id:t.id,title:t.title,items:[]});
    ids.get(t.id).items.push({...t,project:key});
  }
  chats=Array.from(ids.values()).sort((a,b)=>Math.max(...b.items.map(t=>t.updated))-Math.max(...a.items.map(t=>t.updated)));
}
let polling=false, refreshId=0;
async function refresh(op="list") {
  if(busy || pending || !ready) return;
  const background=op==="list" && !!catalog;
  if(background && polling) return;
  const serial=++refreshId;
  if(background) polling=true;
  else {busy=true;enableButtons();}
  const marking=op==="mark"?ref():null;
  try {
    if(marking) await api(op,marking);
    const next=await api(op==="list"?"list":"refresh");
    if(serial!==refreshId || pending || (background && busy)) return;
    const target=focusId || active?.id;
    const which=focusId ? "" : project;
    const changed=JSON.stringify(catalog)!==JSON.stringify(next);
    catalog=next;
    $("live").textContent=next.mode+" · "+new Date().toLocaleTimeString();
    if (changed || op!=="list" || focusId) {
      indexReviews(next);
      const match=chats.find(t=>t.id===target);
      if (!match || focusId) scope="base";
      selectChat(match?.id || chats[0]?.id,which);
      focusId=null;
      if (marking && active?.id===marking.id && project===marking.project) scope="reviewed";
      if(!scopes.includes(scope) && !active?.history.some(h=>h.id===scope)) scope="base";
      render();
    }
    if(op==="mark") toast("Checkpoint saved. No commit was made.");
    if($("notice").dataset.error) note("");
    delete $("notice").dataset.error;
  } catch(e) {
    if(serial!==refreshId) return;
    note(e.message);$("notice").dataset.error="true";$("live").textContent="Refresh failed";
  } finally {
    if(background) polling=false;
    else busy=false;
    enableButtons();
  }
}
$("commit").onclick=async()=>{
  if(busy || running || pending || !active) return;
  ++refreshId;
  const request=ref();
  busy=true;enableButtons();
  try {
    const preview=await api("preview",request);
    if(!active || JSON.stringify(request)!==JSON.stringify(ref())) throw Error("Selection changed. Retry.");
    pending={...request,token:preview.token};
    $("proposal").textContent=active.title+" · "+projects[project].repo+" / "+projects[project].branch+
      " · "+request.revision.slice(0,12)+" · "+preview.paths.length+" files, including filtered files.";
    $("paths").replaceChildren(...preview.paths.map(p=>element("li",p)));
    $("coverage").textContent=preview.excerpts.length?
      "The agent receives only excerpts for these large changes. Review their full contents before approval. "+preview.excerpts.join(", "):
      "The agent receives this exact patch and checks for conflicts.";
    $("confirm").showModal();
  } catch(e){pending=null;note(e.message);}
  finally {busy=false;enableButtons();}
};
$("cancel").onclick=()=>$("confirm").close();
$("confirm").onclose=()=>{pending=null;};
$("approve").onclick=async e=>{
  if(!pending || !e.isTrusted || running) return;
  const request=pending;
  pending=null;
  running=true;
  $("confirm").close();enableButtons();
  note("GPT-6.2 Sol is checking the approved revision "+request.revision.slice(0,8)+"…");
  try {
    const {job}=await api("confirm",request);
    let result;
    do {
      await new Promise(done=>setTimeout(done,1300));
      result=await api("job",{job,project:request.project});
    } while(result.status==="running");
    note(result.status==="done" ? "Committed "+result.commit.slice(0,10)+" · "+result.message : result.message);
  } catch(e){note("Check Git status before retrying. "+e.message);}
  finally {running=false;enableButtons();refresh("refresh");}
};
$("refresh").onclick=()=>refresh("refresh");
$("mark").onclick=()=>refresh("mark");
$("expand").onclick=()=>{
  const open=$("expand").textContent==="Expand all";
  for (const row of $("files").children) row.open=open;
  $("expand").textContent=open?"Collapse all":"Expand all";
};
for (const b of $("scopes").children) b.onclick=()=>{scope=b.dataset.key;render();};
$("history").onchange=e=>{scope=e.target.value || "base";render();};
$("search").oninput=layout.onchange=()=>files().catch(e=>note(e.message));
function sidebar(visible) {
  $("layout").classList.toggle("collapsed",!visible);
  $("toggle").setAttribute("aria-expanded",String(visible));
  $("toggle").title=visible?"Hide chats and files":"Show chats and files";
}
sidebar(saved("sidebar")!=="hidden");
$("toggle").onclick=()=>{
  const visible=$("layout").classList.contains("collapsed");
  sidebar(visible);
  saved("sidebar",visible?"visible":"hidden");
};
$("theme").value=saved("theme") || "classic";
$("theme").onchange=()=>document.documentElement.dataset.theme=saved("theme",$("theme").value) || $("theme").value;
$("theme").onchange();
async function start(){
  await rpc("ui/initialize",{appInfo:{name:"Agent Changes",version:"0.6.0"},appCapabilities:{},protocolVersion:"2026-01-26"});
  parent.postMessage({jsonrpc:"2.0",method:"ui/notifications/initialized",params:{}},peerOrigin || "*");
  const config=await api("projects");
  enabledProjects=config.choices;
  focusId=panelTarget?.chat || config.focus;
  checkout=Object.hasOwn(config.choices,panelTarget?.checkout)?panelTarget.checkout:config.default;
  if(!checkout) {
    $("choose").hidden=false;
    $("layout").hidden=true;
    for(const [id,name] of Object.entries(config.choices)) {
      const b=element("button",name);
      b.onclick=()=>{checkout=id;$("choose").hidden=true;$("layout").hidden=false;ready=true;refresh();};
      $("choose").append(b);
    }
    if(!Object.keys(config.choices).length) note("Enable a local checkout to start tracking changes.");
  }
  ready=!!checkout;
  refresh();
  setInterval(()=>{if (!document.hidden) refresh();},7000);
}
start().catch(e=>note(e.message));
