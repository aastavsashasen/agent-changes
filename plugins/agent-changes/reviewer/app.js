(function mount(resume) {
"use strict";
const panelVersion="0.11.1";
const root=document.getElementById("acRoot");
const $ = id => root.querySelector("#"+id);
const lifetime=resume?.lifetime || new AbortController();
function listen(node,event,handler,options={}) {
  node.addEventListener(event,handler,{...options,signal:lifetime.signal});
}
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
let checkout, peerOrigin;
let canOpenFile=false;
let panelTarget, enabledProjects;
const requests = new Map();
let serial = resume?.serial || 0;
let refreshUpdates=false;
const scopes = ["base","reviewed","last"];
let active, scope = "base", busy = false, generation = 0, pending = null;
let projects = {}, chats = [], project = "", running = false, loading = false;
const layout = $("mode");
layout.value = innerWidth < 820 ? "Unified" : "Split";

function note(text) {
  $("notice").hidden = !text;
  $("notice").textContent = text;
}
// Navigation can replace every item while a commit review is running.
// Attach its progress and result only to the exact revision submitted.
function matchingItem(chat, request) {
  return chat?.items.find(t=>t.project===request.project && t.revision===request.revision);
}
function commitNote(request, text) {
  const item=matchingItem(chats.find(c=>c.id===request.id),request);
  if(!item) return;
  item.commitNotice=text;
  if(item===active) note(text);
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
listen(window,"message",e=>{
  if(e.source!==parent || (peerOrigin && peerOrigin!==e.origin)) return;
  const data=e.data, waiter=requests.get(data?.id);
  const incoming=data?.method==="ui/notifications/tool-input"?data.params?.arguments:
    data?.method==="ui/notifications/tool-result"?data.params?._meta?.focus:null;
  if(data?.jsonrpc==="2.0" && incoming?.checkout){
    // The host can replay both notifications. Only use them to open a new panel.
    if(checkout) return;
    panelTarget=incoming;
    if(enabledProjects && Object.hasOwn(enabledProjects,incoming.checkout))
      openProject(incoming.checkout,incoming.chat);
    return;
  }
  if(data?.jsonrpc!=="2.0" || !waiter || data.method) return;
  if(e.origin!=="null") peerOrigin=e.origin;
  requests.delete(data.id);
  clearTimeout(waiter.timer);
  if(data.error) waiter.reject(Error(data.error.message));
  else waiter.resolve(data.result);
});
async function api(op, params = {}, includeMeta=false) {
  const response = await rpc("tools/call",{name:"review_action",arguments:{op,checkout,...params}});
  if(response.isError || response._meta?.review === undefined)
    throw Error(response.content?.[0]?.text || "The desktop host did not return review data.");
  return includeMeta ? response._meta : response._meta.review;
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
// A new panel can be connected to an older service that sends only text.
// Color the lines already being drawn, without fetching any folded content.
const pythonWords=new Set(("and as assert async await break case class continue def del elif else except "+
  "False finally for from global if import in is lambda match None nonlocal not or pass raise return True try while with yield").split(" "));
const codeWords=new Set(("abstract as async await break case catch class const continue default do else enum export "+
  "extends false final finally fn for from func function if import in instanceof interface let new null of private "+
  "protected public return static struct switch this throw true try type undefined var void while yield").split(" "));
const sqlWords=new Set("select from where as join on and or not null order by group limit insert into update set delete create table values".split(" "));
function panelSpans(file,line) {
  if(!line || line.length>8192) return [];
  const ext=file.split(".").pop().toLowerCase();
  const py=/^py[iw]?$/.test(ext), data=/^(ya?ml|jsonl?|toml|ini|cfg)$/.test(ext);
  const shell=/^(sh|bash|ps1|psm1)$/.test(ext), sql=ext==="sql";
  if(!py && !data && !shell && !sql && !/^(?:[cm]?js|[jt]sx?|css|scss|html?|xml|svg|java|cs|cpp|hpp|c|h|go|rs|rb|php)$/.test(ext)) return [];
  const result=[];
  let previous="";
  const tokens=/"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\x60(?:\\.|[^\x60\\])*\x60|#|\/\/|--|@[a-zA-Z_][\w.]*|[a-zA-Z_$][\w$]*|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?|[^\s]/gu;
  for(const match of line.matchAll(tokens)) {
    const word=match[0], start=match.index, end=start+word.length;
    if((word==="#" && (py || data || shell || ext==="rb")) || (sql && word==="--") ||
       (word==="//" && !py && !data && !shell && !sql)) {
      result.push([start,line.replace(/\r?\n$/,"").length,"comment"]);
      break;
    }
    let kind;
    if(data && /^[\w$"']/.test(word) && /^\s*[:=]/.test(line.slice(end))) kind="key";
    else if(/^["'\x60]/.test(word)) kind="string";
    else if(/^\d/.test(word)) kind="number";
    else if(data) {
      if(/^(true|false|yes|no|on|off|null)$/i.test(word)) kind="keyword";
      else if(/^\w/.test(word)) kind="string";
    } else if(word.startsWith("@")) kind="decorator";
    else if(["class","interface","struct","enum"].includes(previous)) kind="type";
    else if(sql ? sqlWords.has(word.toLowerCase()) : (py?pythonWords:codeWords).has(word)) kind="keyword";
    else if(py && /^(self|cls|int|str|dict|list|set|float|bool|tuple|len|print|range|enumerate|isinstance)$/.test(word)) kind="builtin";
    else if(/^[\w$]/.test(word) && (/^(def|function|fn|func)$/.test(previous) || line[end]==="(")) kind="function";
    if(kind) result.push([start,end,kind]);
    previous=word;
  }
  return result;
}
function appendCode(node,value,spans,file) {
  // Python returns code-point offsets. Browser matches use UTF-16 offsets.
  const points=spans?.length ? Array.from(value) : null;
  if(!points) spans=panelSpans(file,value);
  if(!spans.length) {node.append(value);return;}
  const slice=(a,b)=>points ? points.slice(a,b).join("") : value.slice(a,b);
  const length=points?.length ?? value.length;
  let from=0;
  for(const [start,end,kind] of spans) {
    if(start<from || end<=start || end>length) continue;
    if(start>from) node.append(slice(from,start));
    node.append(element("span",slice(start,end),"tok-"+kind));
    from=end;
  }
  if(from<length) node.append(slice(from));
}
function cell(number, value, style, model, side) {
  const c = element("div", "", "cell " + style);
  if(number===null) return c;
  c.dataset.side=side;
  c.dataset.line=number;
  const sign=style==="removed"?"−":style==="added"?"+":"";
  const code=element("code");
  appendCode(code,value.replace(/\n$/, ""),model.colors[side][number],model.file);
  c.append(copyButton(model.file+":"+number,side==="old"?"Copy original line":"Copy line"),
    element("span", sign+number, "num"), code);
  return c;
}
function* rows(group, split, model) {
  for (const [tag, a, old, b, next] of group) {
    const same = tag === "equal";
    if (split) {
      for (let i=0; i<Math.max(old.length,next.length); i++) {
        const e = element("div","","row");
        e.append(cell(i<old.length ? a+i : null, old[i], !same && i<old.length ? "removed" : "",model,"old"),
                 cell(i<next.length ? b+i : null, next[i], !same && i<next.length ? "added" : "",model,"new"));
        yield e;
      }
    } else {
      if (!same) for (let i=0;i<old.length;i++) yield cell(a+i, old[i], "removed",model,"old");
      for (let i=0;i<next.length;i++) yield cell(b+i, next[i], same?"":"added",model,"new");
    }
  }
}

// Each gap is bounded by two independently numbered sides of the diff.
// Inserting a line in an earlier change offsets only the proposed side.
function sections({groups,total}) {
  const parts=[];
  let a=1,b=1;
  for(const group of groups) {
    const count=group[0][3]-b;
    if(count) parts.push({a,b,count,down:parts.length>0,up:true});
    parts.push(group);
    const [,i,old,k,next]=group.at(-1);
    a=i+old.length;
    b=k+next.length;
  }
  if(groups.length && b<=total) parts.push({a,b,count:total-b+1,down:true,up:false});
  return parts;
}

function gapBar(model,gap) {
  const bar=element("div","","gap");
  const {a,b,count}=gap;
  const edge=!gap.down?" above":!gap.up?" below":"";
  bar.append(element("span",count+(count===1?" hidden line":" hidden lines")+edge));
  if(model.legacy) {
    // Old servers omit the text, even when the new toolbar is already visible.
    if(model.canOpen) {
      const open=openFileButton(model.file);
      open.title="Open the current file in ChatGPT. The saved review may differ.";
      bar.append(open);
    }
    return bar;
  }
  const add=(direction,amount,label,title)=>{
    const button=element("button",label);
    button.title=title;
    button.setAttribute("aria-label",title);
    button.onclick=async()=>{
      for(const item of bar.querySelectorAll("button")) item.disabled=true;
      const offset=direction==="up"?count-amount:0;
      try {
        const text=await readContext(model,a+offset,b+offset,amount);
        if(!bar.isConnected) return;
        if(!Array.isArray(text) || text.length!==amount) throw Error("Refresh the review to load these lines.");
        const visible=[["equal",a+offset,text,b+offset,text]];
        const parts=[visible];
        if(amount<count) {
          if(offset) parts.unshift({...gap,count:count-amount});
          else parts.push({...gap,a:a+amount,b:b+amount,count:count-amount});
        }
        const fragment=document.createDocumentFragment();
        for(const part of parts) {
          if(part===visible) {
            let rendered=0;
            for(const line of rows(visible,layout.value==="Split",model)) {
              fragment.append(line);
              if(++rendered%450===0) {
                bar.firstChild.textContent="Expanding "+rendered+" of "+amount;
                await new Promise(requestAnimationFrame);
                if(!bar.isConnected) return;
              }
            }
          } else fragment.append(gapBar(model,part));
        }
        // Replace only this gap. The other files and their fold states stay put.
        const anchor=bar.nextElementSibling;
        const top=anchor?.getBoundingClientRect().top;
        model.parts.splice(model.parts.indexOf(gap),1,...parts);
        bar.replaceWith(fragment);
        if(direction==="up" && anchor) window.scrollBy(0,anchor.getBoundingClientRect().top-top);
      } catch(error) {
        if(bar.isConnected) bar.replaceWith(gapBar(model,gap));
        toast(error.message);
      }
    };
    bar.append(button);
  };
  bar.updateStep=()=>{
    if(!bar.querySelector("button:disabled")) bar.replaceWith(gapBar(model,gap));
  };
  const n=Math.min(count,Number($("step").value));
  if(gap.down && (n<count || !gap.up)) add("down",n,"↓ "+n,"Expand "+n+" below the previous change");
  if(n<count || !edge) add("all",count,"Expand all","Expand all "+count+" hidden "+(count===1?"line":"lines"));
  if(gap.up && (n<count || !gap.down)) add("up",n,"↑ "+n,"Expand "+n+" above the next change");
  return bar;
}
const closestCell=node=>(node?.nodeType===1 ? node : node?.parentElement)?.closest(".cell[data-line]");
listen(document,"selectionchange",()=>{
  const sel=window.getSelection(), btn=$("range");
  btn.hidden=true;
  if(!sel || sel.isCollapsed || !sel.rangeCount) return;
  const range=sel.getRangeAt(0);
  const a=closestCell(range.startContainer), b=closestCell(range.endContainer);
  if(!a || !b || a.closest("details")!==b.closest("details")) return;
  const file=a.closest("details").dataset.file;
  const side=a.dataset.side===b.dataset.side?a.dataset.side:"new";
  const selected=Array.from(a.closest("details").querySelectorAll('.cell[data-side="'+side+'"] code'))
    .filter(c=>{
      if(!range.intersectsNode(c)) return false;
      if(!c.contains(range.endContainer) || range.endOffset) return true;
      // Offset zero in a later syntax span can still include part of this line.
      const prefix=range.cloneRange();
      prefix.setStart(c,0);
      return !!prefix.toString();
    });
  if(!selected.length) return;
  const lo=selected[0].parentElement.dataset.line, hi=selected.at(-1).parentElement.dataset.line;
  const span = lo===hi ? lo : lo+"-"+hi;
  btn.textContent="Copy "+(side==="old"?"original ":"")+"lines "+span;
  btn.title=file+":"+span;
  btn.onclick=()=>copy(btn.title);
  btn.hidden=false;
});
$("range").onmousedown=e=>e.preventDefault();
const loaded=new WeakMap();
function paint(body,model,visibleRows=0) {
  const split=layout.value==="Split";
  function* stream() {
    // The open iterator may outlive a gap that has since been expanded.
    for(const part of model.parts.slice()) {
      if(Array.isArray(part)) yield* rows(part,split,model);
      else yield gapBar(model,part);
    }
  }
  // Unified uses two rows for a replacement that takes one row in Split.
  // Once the whole file is visible, switching layouts must keep its tail.
  const initialRows=model.complete ? Infinity : Math.max(450,body.childElementCount,visibleRows);
  body.replaceChildren();
  if(!model.parts.length) body.append(element("p",body.parentElement.dataset.pure ?
    "Moved without content changes." : "Empty file or metadata change","hunk"));
  const lines=stream();
  function batch(limit=450) {
    const fragment=document.createDocumentFragment();
    for(let i=0;i<limit;i++) {
      const line=lines.next();
      if(line.done) {model.complete=true;body.append(fragment);return;}
      fragment.append(line.value);
    }
    const more=element("button","Show more lines","more");
    more.onclick=()=>{more.remove();batch();};
    body.append(fragment,more);
  }
  batch(initialRows);
}
let preferredContext;
function setCompatibility(legacy) {
  if(legacy===$("context").disabled) return;
  if(legacy) preferredContext=$("context").value;
  $("context").value=legacy?"4":preferredContext;
  $("context").disabled=$("step").disabled=legacy;
  $("compat").hidden=!legacy;
}
// A manually revealed block is a standalone group of equal lines. Remember
// its bounds only. Re-read the text against the current revision on return.
function revealedRanges(parts) {
  const ranges=[];
  for(const part of parts || []) {
    if(part.length!==1 || part[0][0]!=="equal") continue;
    const [,,,start,lines]=part[0], last=ranges.at(-1);
    if(last?.end===start) last.end+=lines.length;
    else ranges.push({start,end:start+lines.length});
  }
  return ranges;
}
async function readContext(model,oldStart,start,count) {
  const response=await api("context",{...model.request,start,count,...(refreshUpdates?{panelVersion}:{})});
  if(Array.isArray(response)) return response;
  for(const [line,spans] of Object.entries(response.colors)) {
    model.colors.new[line]=spans;
    model.colors.old[oldStart+(Number(line)-start)]=spans;
  }
  return response.lines;
}
async function restoreRanges(body,model,ranges) {
  const parts=[];
  for(const gap of model.parts) {
    if(Array.isArray(gap)) {parts.push(gap);continue;}
    let cursor=gap.b;
    const limit=gap.b+gap.count;
    const original=n=>gap.a+(n-gap.b);
    const hidden=end=>({...gap,a:original(cursor),b:cursor,count:end-cursor});
    for(const range of ranges) {
      if(range.start>=limit) break;
      const start=Math.max(cursor,range.start),end=Math.min(limit,range.end);
      if(start>=end) continue;
      if(cursor<start) parts.push(hidden(start));
      if(!body.isConnected || loaded.get(body)!==model) return;
      const text=await readContext(model,original(start),start,end-start);
      if(!Array.isArray(text) || text.length!==end-start) throw Error("Refresh to restore hidden lines.");
      parts.push([["equal",original(start),text,start,text]]);
      cursor=end;
    }
    if(cursor<limit) parts.push(hidden(limit));
  }
  model.parts=parts;
}
async function renderFile(body,path,resume) {
  const context=Number($("context").value);
  const current=loaded.get(body);
  if(current?.context===context) return;
  const model={context,file:absolute(path),request:{...ref(),path},
    canOpen:!!body.parentElement.querySelector("summary .native")};
  loaded.set(body,model);
  if(!body.childElementCount) body.append(element("p","Loading changes…","hunk"));
  try {
    const response=await api("file",{...model.request,context});
    if(!body.isConnected || loaded.get(body)!==model) return;
    // Old responses contain four-line hunks with no file length. We can
    // identify leading and internal gaps, but cannot infer a trailing gap.
    model.legacy=Array.isArray(response);
    model.colors=response.colors || {old:{},new:{}};
    setCompatibility(model.legacy);
    if(!model.legacy && context!==Number($("context").value)) return renderFile(body,path);
    model.parts=sections(model.legacy?{groups:response,total:0}:response);
    if(!model.legacy && resume?.context===context && resume.ranges.length) {
      try {await restoreRanges(body,model,resume.ranges);}
      catch(error) {if(body.isConnected && loaded.get(body)===model) toast(error.message);}
      if(!body.isConnected || loaded.get(body)!==model) return;
    }
    paint(body,model,resume?.rows);
  } catch(e) {
    if(loaded.get(body)!==model) return;
    loaded.delete(body);
    body.textContent=e.message;
  }
}
function treeRow(f,entry,folders) {
  let branch=$("tree"), prefix="";
  const parts=f.path.split("/");
  const name=parts.pop();
  for(const folder of parts) {
    prefix+=folder+"/";
    if(!folders.has(prefix)) {
      const node=element("details");
      node.dataset.folder=prefix;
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
  return link;
}
// The host's file bridge accepts an absolute path only. It cannot select a
// working diff. Never navigate to a thread or ask the model to handle a click.
function openFileButton(path) {
  const button=element("button","Open file","native");
  button.title="Open this file in ChatGPT. Choose Show changes there to compare edits.";
  button.onclick=async e=>{
    e.preventDefault();
    e.stopPropagation();
    if(!e.isTrusted || button.disabled || !canOpenFile) return;
    button.disabled=true;
    try {
      const result=await rpc("openai/files/open",{path});
      if(result?.isError) throw Error("ChatGPT could not open the selected file.");
    } catch(error) {
      note("Open file failed. "+error.message);
    } finally {button.disabled=false;}
  };
  return button;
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

// Toolbar help is local and independent of the commit prompt.
let settingTip,settingTimer;
function hideSettingTip(){
  clearTimeout(settingTimer);
  if(settingTip) settingTip.hidden=true;
  settingTip=null;
}
for(const button of $("diffBar").querySelectorAll(".settingHelp")) {
  const tip=$(button.getAttribute("aria-describedby"));
  const show=()=>{
    hideSettingTip();
    settingTip=tip;
    tip.hidden=false;
  };
  button.onmouseenter=button.onfocus=button.onclick=show;
  button.onblur=hideSettingTip;
  button.onmouseleave=tip.onmouseleave=()=>{
    clearTimeout(settingTimer);
    settingTimer=setTimeout(hideSettingTip,180);
  };
  tip.onmouseenter=()=>clearTimeout(settingTimer);
}
listen(document,"keydown",e=>{
  if(e.key==="Escape") {closeHelp();hideSettingTip();}
});
listen(document,"pointerdown",e=>{
  if(!e.target.closest(".commitGroup")) closeHelp();
  if(!e.target.closest(".settingHelp, .setting [role=tooltip]")) hideSettingTip();
});
// Panel-local reading positions. Titles and paths can repeat across chats
// and linked repositories, so key by the two stable IDs.
const positions=resume?.positions || new Map();
let restoring=0;
for(const event of ["wheel","pointerdown","touchstart","keydown"]) {
  listen(window,event,()=>{restoring=0;},{capture:true,passive:true});
}
function rememberPosition() {
  if(!active || active.committed || restoring) return;
  const chat=positions.get(active.id) || {repos:new Map()};
  chat.project=project;
  positions.set(active.id,chat);
  const open=new Map();
  const entries=$("files").querySelectorAll("details");
  for(const entry of entries) {
    if(!entry.open) continue;
    const body=entry.lastElementChild, model=loaded.get(body);
    open.set(entry.dataset.path,{
      // Exclude the pagination button, or allow a final iterator check.
      rows:model?.complete ? body.childElementCount+1 : Math.max(0,body.childElementCount-1),
      context:model?.context,ranges:revealedRanges(model?.parts)
    });
  }
  const place={
    scope,open,y:scrollY,filter:$("search").value,summary:$("summary").open,hide:$("hideReviewed").checked,
    hideSpace:$("hideSpace").checked,
    current:$("tree").querySelector(".current")?.title,
    folded:new Set(Array.from($("tree").querySelectorAll("details:not([open])"),d=>d.dataset.folder)),
    tree:$("tree").scrollTop,sidebar:$("sidebar").scrollTop
  };
  // Keep a line at its screen position even when files get added above it.
  const top=$("diffBar").getBoundingClientRect().bottom;
  for(const entry of entries) {
    const box=entry.getBoundingClientRect();
    if(box.bottom<=top) continue;
    if(box.top>top) break;
    place.path=entry.dataset.path;
    place.offset=box.top;
    const y=Math.ceil(entry.firstElementChild.getBoundingClientRect().bottom)+1;
    const hit=document.elementFromPoint(box.left+8,y);
    const cell=hit?.closest(".row")?.querySelector(".cell[data-line]") || hit?.closest(".cell[data-line]");
    if(cell && entry.contains(cell)) {
      place.line=cell.dataset.line;
      place.side=cell.dataset.side;
      place.lineTop=cell.getBoundingClientRect().top;
    }
    break;
  }
  chat.repos.set(project,place);
}
function restorePosition(place) {
  $("sidebar").scrollTop=place.sidebar;
  $("tree").scrollTop=place.tree;
  const entry=place.path && Array.from($("files").children).find(e=>e.dataset.path===place.path);
  let y=place.y;
  if(entry) {
    const line=place.line && entry.querySelector('.cell[data-side="'+place.side+'"][data-line="'+place.line+'"]');
    const box=entry.getBoundingClientRect();
    const bar=$("diffBar").getBoundingClientRect().height;
    // If the file got shorter, fall back to the file header.
    const offset=place.offset+box.height>bar ? place.offset : bar;
    y=line ? scrollY+line.getBoundingClientRect().top-place.lineTop : scrollY+box.top-offset;
  }
  window.scrollTo(0,y);
}
function reviewable() {
  return active && !active.committed && projects[project].fileReviews && scopes.includes(scope);
}
function remaining() {
  return new Set(active.scopes.reviewed.map(f=>f.path));
}
function showProgress() {
  $("hideLabel").hidden=!reviewable() || scope==="reviewed";
  $("progress").hidden=!reviewable();
  if(!reviewable()) return;
  const total=active.scopes.base.length;
  $("progress").textContent=(total-remaining().size)+" / "+total+" reviewed";
}
function updateReviews() {
  showProgress();
  if(scope==="reviewed" || $("hideReviewed").checked) {
    rememberPosition();
    return files(positions.get(active.id)?.repos.get(project)).catch(e=>note(e.message));
  }
  const todo=remaining();
  for(const b of $("files").querySelectorAll(".fileReview"))
    reviewLabel(b,!todo.has(b.dataset.path));
  for(const link of $("tree").querySelectorAll(".leaf button[title]:not(.copy)"))
    link.parentElement.classList.toggle("done",!todo.has(link.title));
}
function reviewLabel(button,done) {
  button.setAttribute("aria-pressed",String(done));
  button.textContent=done?"✓ Reviewed":"Mark reviewed";
  button.title=(done?"Reopen review for ":"Mark file reviewed: ")+button.dataset.path;
}
function reviewButton(path,done) {
  const b=element("button","","fileReview");
  b.dataset.path=path;
  b.disabled=$("mark").disabled;
  reviewLabel(b,done);
  b.onclick=async e=>{
    e.preventDefault();
    e.stopPropagation();
    if(busy || running || loading || pending || !reviewable()) return;
    const request={...ref(),path};
    busy=true;enableButtons();
    try {
      const op=b.getAttribute("aria-pressed")==="true"?"unmark-file":"mark-file";
      const result=await api(op,request);
      active.scopes.reviewed=result.reviewed;
      await updateReviews();
    } catch(error) {note(error.message);}
    finally {busy=false;enableButtons();}
  };
  return b;
}
$("hideReviewed").onchange=$("hideSpace").onchange=()=> {
  rememberPosition();
  files(positions.get(active.id)?.repos.get(project)).catch(e=>note(e.message));
};

function editColumn(name,edits,path) {
  const col=element("div","","edits");
  col.append(element("b",name));
  for(const edit of edits) {
    const block=element("div","",edit.overlap?"overlap":"");
    const where=edit.start>edit.end ? "Insert before line "+edit.start :
      edit.start===edit.end ? "Line "+edit.start : "Lines "+edit.start+"–"+edit.end;
    block.append(element("small",where+(edit.overlap?" · Overlap":"")));
    for(const [prefix,lines,css,colors] of [["− ",edit.before,"removed",edit.beforeColors],
                                            ["+ ",edit.after,"added",edit.afterColors]]) {
      if(!lines.length) continue;
      const pre=element("pre","",css);
      lines.forEach((line,i)=>{pre.append(prefix);appendCode(pre,line,colors?.[i+1],path);});
      block.append(pre);
    }
    col.append(block);
  }
  if(!edits.length) col.append(element("small","No text changes"));
  return col;
}
function sharedChanges(path,peers,problem) {
  const box=element("section","","sharedBlock");
  const compare=element("button",(problem?"⚠ Check overlap":"Compare edits")+" · "+peers.join(", "),"compare");
  compare.setAttribute("aria-expanded","false");
  if(problem) compare.classList.add("risk");
  const grid=element("div","","comparison");
  grid.hidden=true;
  compare.onclick=async()=>{
    grid.hidden=!grid.hidden;
    compare.setAttribute("aria-expanded",String(!grid.hidden));
    if(grid.hidden || grid.childElementCount) return;
    compare.disabled=true;
    try {
      const results=await api("compare",{...ref(),path});
      if(!grid.isConnected) return;
      grid.append(element("small","All chat changes for this file · Line numbers refer to the original version."));
      for(const peer of results) {
        const result=element("div","","peerDiff");
        const label=peer.title+" · "+peer.id.slice(-6);
        result.append(element("strong",peer.problem || "Separate edits · can combine",peer.problem?"risk":"ok"));
        if(peer.mine) {
          const cols=element("div","","editPair");
          cols.append(editColumn(active.title,peer.mine,path),editColumn(label,peer.theirs,path));
          result.append(cols);
        } else result.append(element("b",label));
        if(peer.combined) {
          const combined=element("button","Combined preview","combined");
          const preview=editColumn("These two chats only",peer.combined,path);
          preview.hidden=true;
          combined.setAttribute("aria-expanded","false");
          combined.onclick=()=>{
            preview.hidden=!preview.hidden;
            combined.setAttribute("aria-expanded",String(!preview.hidden));
          };
          result.append(combined,preview);
        }
        grid.append(result);
      }
    } catch(error) {grid.textContent=error.message;}
    finally {compare.disabled=false;}
  };
  box.append(compare,grid);
  return box;
}
async function files(place) {
  const version = ++generation;
  restoring=place ? version : 0;
  const box = $("files"), folders=new Map();
  box.replaceChildren();
  $("tree").replaceChildren();
  $("fileCount").textContent="0";
  $("range").hidden=true;
  $("spaceLabel").hidden=true;
  if (!active) { $("total").textContent=""; return; }
  const list = active.scopes[scope] ?? (await api("file",ref())).map(path=>({path}));
  if (version !== generation) return;
  const search = $("search").value.toLowerCase();
  const todo=remaining();
  const hide=reviewable() && $("hideReviewed").checked;
  $("spaceLabel").hidden=!list.some(f=>f.whitespace && !f.source);
  const hideSpace=!$("spaceLabel").hidden && $("hideSpace").checked;
  const filtered = list.filter(f=>(!hide || todo.has(f.path)) &&
    (!hideSpace || !f.whitespace || f.source) &&
    (f.path.toLowerCase().includes(search) || f.source?.toLowerCase().includes(search)))
    .sort((a,b)=>a.path.localeCompare(b.path));
  $("total").textContent = scopes.includes(scope) ? totals(filtered) : filtered.length + " files";
  $("fileCount").textContent=filtered.length;
  $("expand").textContent = "Expand all files";
  if (!filtered.length) box.append(element("p",search || hideSpace ? "No files match the current filters." :
    scope==="reviewed" || hide ? "All caught up. No files awaiting review." : "No changes in this view.","empty"));
  const loads=[];
  for (const f of filtered) {
    const entry=element("details"), label=element("summary"), body=element("div");
    entry.dataset.path=f.path;
    entry.dataset.file=absolute(f.path);
    if(f.pure) entry.dataset.pure="true";
    const move=f.inferred?"Likely move":f.pure?"Moved":"Moved + edited";
    label.append(element("small",f.source?move:f.status || "",f.status || ""),
      element("b",f.source?f.source+" → "+f.path:f.path),
      copyButton(entry.dataset.file,"Copy path"));
    if(f.whitespace) label.append(element("small","Whitespace only"));
    const stats = element("span");
    if (f.status) stats.append(element("em","+"+f.added), "  ", element("strong","−"+f.removed));
    label.append(stats);
    if (canOpenFile && f.status!=="D" && scopes.includes(scope))
      label.append(openFileButton(entry.dataset.file));
    if(reviewable()) label.append(reviewButton(f.path,!todo.has(f.path)));
    entry.append(label);
    if(scopes.includes(scope)) for(const path of [f.source,f.path].filter(Boolean)) {
      const peers=active.shared[path];
      if(peers?.length) entry.append(reviewable() ? sharedChanges(path,peers,active.issues[path]) :
        element("div","Shared with "+peers.join(", "),"hunk"));
    }
    entry.append(body);
    entry.ontoggle=()=>{if (entry.open && entry.isConnected) renderFile(body,f.path);};
    box.append(entry);
    const link=treeRow(f,entry,folders);
    if(reviewable() && !todo.has(f.path)) link.parentElement.classList.add("done");
    if(f.source) link.setAttribute("aria-label","Moved from "+f.source+" to "+f.path);
    if(place?.current===f.path) link.classList.add("current");
    if(place ? place.open.has(f.path) : box.children.length===1) {
      entry.open=true;
      loads.push(renderFile(body,f.path,place?.open.get(f.path)));
    }
  }
  if(!place) return;
  for(const folder of place.folded) {
    const node=folders.get(folder);
    if(node) node.open=false;
  }
  if(filtered.length && loads.length===filtered.length) $("expand").textContent="Collapse all files";
  // All open files above the reading position must finish laying out first.
  await Promise.all(loads);
  if(restoring===version) {
    restoring=0;
    restorePosition(place);
  }
}
function selectChat(id, which) {
  const choices=chats.find(c=>c.id===id)?.items || [];
  active=choices.find(t=>t.project===which) || choices[0];
  project=active?.project || "";
  note(active?.commitNotice || "");
}
function pick(id,which) {
  rememberPosition();
  selectChat(id,which);
  resumeReview();
}
function resumeReview() {
  let place=positions.get(active?.id)?.repos.get(project);
  if(place && !scopes.includes(place.scope) && !active.history.some(h=>h.id===place.scope)) place=null;
  scope=place?.scope || "base";
  $("summary").open=!!place?.summary;
  $("search").value=place?.filter || "";
  $("hideReviewed").checked=!!place?.hide;
  $("hideSpace").checked=!!place?.hideSpace;
  if(!place) window.scrollTo(0,0);
  render(false,place);
}
function fallbackSummary(list) {
  return [["A","Added"],["M","Updated"],["D","Removed"],["R","Moved"]].flatMap(([flag,verb])=>{
    const files=list.filter(f=>f.status===flag).map(f=>f.path.split("/").pop());
    return files.length ? [verb+" "+files.slice(0,3).join(", ")+(files.length>3?" and "+(files.length-3)+" more":"")] : [];
  });
}
function enableButtons() {
  $("refresh").disabled=busy;
  $("mark").disabled=!active || !!active.committed || !scopes.includes(scope) || busy || running || loading;
  const canCommit=active?.staged && !Object.keys(active.issues).length && scope==="base" && active.scopes.base.length;
  $("commit").disabled=busy || running || loading || !canCommit;
  for(const b of $("files").querySelectorAll(".fileReview")) b.disabled=$("mark").disabled;
  $("commit").title=canCommit?"Review all files in this chat and repository":"Stage the full chat and resolve issues, then select All chat changes.";
}
function render(keepFiles=false,place) {
  closeHelp();
  $("summary").hidden=!active;
  $("help").disabled=!active;
  const repo=projects[project];
  $("repo").textContent=repo.repo+"  /  "+repo.branch;
  $("name").textContent=active?.title || "No pending reviews";
  $("state").textContent=active?.committed ? "Committed · "+active.committed :
    active ? (Object.keys(active.issues).length ? "Needs attention" :
    active.staged ? "Staged for review" : "In progress")+"  ·  "+active.revision.slice(0,8) : "";
  $("bullets").replaceChildren();
  $("projects").replaceChildren();
  $("chats").replaceChildren();
  $("jumpChat").hidden=chats.length<2;
  $("jumpChat").replaceChildren(new Option("Chats",""));
  $("jumpChat").options[0].disabled=true;
  for (const chat of chats) {
    const selected=active?.id===chat.id && !active.committed;
    const button=element("button",chat.title,selected?"active":"");
    button.title=chat.id;
    const duplicate=chats.filter(c=>c.title===chat.title).length>1;
    const label=(selected?"✓ ":"")+chat.title+(duplicate?" · "+chat.id.slice(-6):"");
    $("jumpChat").add(new Option(label,chat.id));
    button.append(element("small",(chat.items.some(t=>Object.keys(t.issues).length)?"⚠  ":"")+
      totals(chat.items.flatMap(t=>t.scopes.base))+(duplicate?" · "+chat.id.slice(-6):"")));
    button.onclick=()=>refresh(chat.id);
    $("chats").append(button);
    if(!selected) continue;
    if(chat.items.length>1) for(const t of chat.items) {
      const tab=element("button",projects[t.project].repo+" · "+t.scopes.base.length,t===active?"active":"");
      tab.onclick=()=>{if(!busy && !loading) pick(chat.id,t.project);};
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
  renderHistory();
  for (const [path,problem] of Object.entries({...active?.relocated,...active?.issues}))
    $("issues").append(element("div",path+" · "+problem));
  for (const b of $("scopes").children) b.classList.toggle("active",b.dataset.key===scope);
  $("older").hidden=!active || !!active.committed || !!repo.fileReviews;
  enableButtons();
  showProgress();
  if(!keepFiles) files(place).catch(e=>note(e.message));
}
function renderHistory() {
  $("history").replaceChildren(new Option("Review history",""));
  for (const h of (active?.history||[]).slice().reverse())
    $("history").add(new Option(new Date(h.time*1000).toLocaleString()+" · "+h.id.slice(0,8),h.id));
  $("history").value=scopes.includes(scope)?"":scope;
  $("history").disabled=!active?.history.length;
}
function indexReviews(next) {
  const previous=new Map(chats.map(c=>[c.id,c]));
  projects={"":next,...next.projects};
  const ids=new Map();
  for(const [key,p] of Object.entries(projects)) for (const t of p.chats || []) {
    if(!ids.has(t.id)) ids.set(t.id,{id:t.id,title:t.title,items:[]});
    const item={...t,project:key};
    item.commitNotice=matchingItem(previous.get(t.id),item)?.commitNotice;
    ids.get(t.id).items.push(item);
  }
  chats=Array.from(ids.values()).sort((a,b)=>Math.max(...b.items.map(t=>t.updated))-Math.max(...a.items.map(t=>t.updated)));
}
// Only an explicit Refresh can request the installed component from AC.
// It travels separately from repository data. Keep the host frame, connection
// and reading positions, and retire the old listeners only after a good mount.
function installPanel(component,snapshot,target) {
  const page=new DOMParser().parseFromString(component,"text/html");
  const nextRoot=page.getElementById("acRoot"), style=page.getElementById("acStyle");
  const source=page.getElementById("acScript"), oldStyle=document.getElementById("acStyle");
  if(!nextRoot || !style || !source || !oldStyle || !nextRoot.querySelector("#refresh"))
    throw Error("Incomplete AC update. Try Refresh again.");
  const script=document.createElement("script");
  const handoff={snapshot,target,positions,chats,serial,checkout,peerOrigin,canOpenFile,
    theme:$("theme").value,mode:layout.value,zoom,sidebar:!$("layout").classList.contains("collapsed"),
    context:$("context").value,step:$("step").value,lifetime:new AbortController()};
  script.handoff=handoff;
  script.textContent=source.textContent;
  const oldScript=document.getElementById("acScript");
  if(oldScript?.nonce) script.nonce=oldScript.nonce;
  if(oldStyle.nonce) style.nonce=oldStyle.nonce;
  try {
    root.replaceWith(nextRoot);
    oldStyle.replaceWith(style);
    document.body.append(script);
    if(!handoff.ready) throw Error("This host could not apply the update. Reopen just the AC tab.");
  } catch(error) {
    handoff.lifetime.abort();
    nextRoot.replaceWith(root);
    style.replaceWith(oldStyle);
    script.remove();
    applyTheme(handoff.theme);
    throw error;
  } finally {
    delete script.handoff;
  }
  oldScript?.remove();
  script.id="acScript";
  lifetime.abort();
  for(const timer of [tipTimer,settingTimer,guideTimer,toastTimer]) clearTimeout(timer);
  for(const request of requests.values()) clearTimeout(request.timer);
  requests.clear();
}

// Load a fresh snapshot only on open, sidebar selection or explicit Refresh.
// A slow response from an earlier click must never undo the latest selection.
let refreshId=0;
async function refresh(target=active?.id,manual=false,snapshot=null) {
  if(busy || pending || !checkout) return;
  const serial=++refreshId;
  loading=true;
  enableButtons();
  $("live").textContent="Loading…";
  try {
    const check=manual && refreshUpdates && !running;
    const result=snapshot ? {review:snapshot} : await api("refresh",check?{panelVersion}:{},true);
    if(serial!==refreshId) return;
    const next=result.review;
    const previous=active, oldScope=scope, hadReviewControls=!!reviewable();
    rememberPosition();
    if(check && result.component && next.serviceVersion!==panelVersion)
      return installPanel(result.component,next,target);
    indexReviews(next);
    const match=chats.find(t=>t.id===target);
    const id=match?.id || chats[0]?.id;
    selectChat(id,positions.get(id)?.project || "");
    $("live").textContent=next.mode+" · "+new Date().toLocaleTimeString();
    $("brand").title="Agent Changes "+panelVersion+" · Service "+(next.serviceVersion || "version unknown");
    const same=previous && active?.id===previous.id && project===previous.project;
    if(!scopes.includes(scope) && !active?.history.some(h=>h.id===scope)) scope="base";
    // Leave expanded gaps and selection intact when only other chats changed.
    // A reconnected service may add or remove review controls on unchanged files.
    const keepFiles=same && oldScope===scope && hadReviewControls===!!reviewable() && !$("context").disabled &&
      previous.revision===active.revision && previous.updated===active.updated &&
      JSON.stringify(previous.shared)===JSON.stringify(active.shared) &&
      JSON.stringify(previous.issues)===JSON.stringify(active.issues) &&
      JSON.stringify(previous.scopes.reviewed)===JSON.stringify(active.scopes.reviewed) &&
      JSON.stringify(previous.scopes[scope])===JSON.stringify(active.scopes[scope]) &&
      Array.from($("files").querySelectorAll("details[open]")).every(e=>loaded.get(e.lastElementChild)?.parts);
    if(keepFiles) render(true);
    else resumeReview();
    if(result.updateNotice) note(result.updateNotice);
    else if(manual && !refreshUpdates) toast("Changes refreshed. Open a new Agent Changes tab to load panel updates on this older service.");
    else if(manual && !check) toast("Refresh again after the commit review to check for updates.");
    else if(manual) toast("AC "+panelVersion+" · Up to date locally");
  } catch(e) {
    if(serial!==refreshId) return;
    note(e.message);$("live").textContent="Refresh failed";
  } finally {
    if(serial===refreshId && !lifetime.signal.aborted) {loading=false;enableButtons();}
  }
}
$("mark").onclick=async()=>{
  if(busy || loading || running || pending || !active) return;
  const request=ref();
  busy=true;enableButtons();
  try {
    const result=await api("mark",request);
    const marked=result.chats.find(c=>c.id===request.id);
    if(marked?.revision!==request.revision) throw Error("Refresh to see the latest checkpoint.");
    active.history=marked.history;
    active.scopes.reviewed=marked.scopes.reviewed;
    renderHistory();
    await updateReviews();
    toast("Checkpoint saved. No commit was made.");
  } catch(e) {note(e.message);}
  finally {busy=false;enableButtons();}
};
$("commit").onclick=async()=>{
  if(busy || loading || running || pending || !active) return;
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
  } catch(e){pending=null;commitNote(request,e.message);}
  finally {busy=false;enableButtons();}
};
$("cancel").onclick=()=>$("confirm").close();
$("confirm").onclose=()=>{
  const discarded=pending;
  pending=null;
  // Approval takes the token before closing. A cancelled preview should not
  // delay updates in other tabs until its three-minute timeout.
  if(discarded && refreshUpdates) api("cancel-preview",discarded).catch(()=>{});
};
$("approve").onclick=async e=>{
  if(!pending || !e.isTrusted || running) return;
  const request=pending;
  pending=null;
  running=true;
  $("confirm").close();enableButtons();
  commitNote(request,"GPT-6.2 Sol is checking the approved revision "+request.revision.slice(0,8)+"…");
  try {
    const {job}=await api("confirm",request);
    let result;
    do {
      await new Promise(done=>setTimeout(done,1300));
      result=await api("job",{job,project:request.project});
    } while(result.status==="running");
    if(result.status==="done") {
      const chat=chats.find(c=>c.id===request.id);
      const item=matchingItem(chat,request);
      if(item) {
        item.committed=result.commit.slice(0,10);
        item.staged=false;
        commitNote(request,"Committed "+item.committed+" · "+result.message);
        // Remove just the confirmed repository from navigation, without
        // polling or switching away from the code the user is reading.
        chat.items=chat.items.filter(t=>t!==item);
        if(!chat.items.length) chats=chats.filter(c=>c!==chat);
        positions.get(request.id)?.repos.delete(request.project);
        render(true);
      }
    } else commitNote(request,result.message);
  } catch(e){commitNote(request,"Check Git status before retrying. "+e.message);}
  finally {running=false;enableButtons();}
};
$("refresh").onclick=()=>refresh(active?.id,true);
$("jumpChat").onchange=e=>{
  const id=e.target.value;
  e.target.selectedIndex=0;
  refresh(id);
};
$("expand").onclick=()=>{
  const open=$("expand").textContent==="Expand all files";
  for (const row of $("files").children) row.open=open;
  $("expand").textContent=open?"Collapse all files":"Expand all files";
};
for (const b of $("scopes").children) b.onclick=()=>{scope=b.dataset.key;render();};
$("history").onchange=e=>{scope=e.target.value || "base";render();};
$("search").oninput=()=>files().catch(e=>note(e.message));
// Keep zoom inside this panel. Screen coordinates include CSS zoom, while
// sticky offsets inside the scaled root use its unscaled layout dimensions.
const preferred=resume?.zoom ?? Number(saved("zoom"));
let zoom=preferred>=70 && preferred<=150 && preferred%10===0 ? preferred : 90;
function measureBar() {
  const height=$("diffBar").getBoundingClientRect().height;
  root.style.setProperty("--bar-height",height*100/zoom+"px");
  document.documentElement.style.scrollPaddingTop=height+"px";
}
function applyZoom() {
  root.style.zoom=zoom+"%";
  root.style.setProperty("--scale",zoom/100);
  $("zoomOut").disabled=zoom<=70;
  $("zoomIn").disabled=zoom>=150;
  $("zoomReset").textContent=zoom+"%";
  $("zoomReset").setAttribute("aria-label","Zoom "+zoom+"%. Reset to 100%");
  measureBar();
}
function changeZoom(value) {
  rememberPosition();
  const place=positions.get(active?.id)?.repos.get(project);
  const entry=place?.line && Array.from($("files").children).find(e=>e.dataset.path===place.path);
  const pinnedHeight=()=>$("diffBar").getBoundingClientRect().height+
    (entry?.firstElementChild.getBoundingClientRect().height || 0);
  const before=pinnedHeight();
  zoom=value;
  saved("zoom",zoom);
  applyZoom();
  if(entry) restorePosition({...place,lineTop:place.lineTop+pinnedHeight()-before});
  else if(place?.path) restorePosition(place);
}
$("zoomOut").onclick=()=>changeZoom(zoom-10);
$("zoomIn").onclick=()=>changeZoom(zoom+10);
$("zoomReset").onclick=()=>changeZoom(100);
applyZoom();
const barObserver=new ResizeObserver(measureBar);
barObserver.observe($("diffBar"));
lifetime.signal.addEventListener("abort",()=>barObserver.disconnect(),{once:true});
for(const id of ["context","step"]) {
  const pref=saved(id);
  if(Array.from($(id).options).some(o=>o.value===pref)) $(id).value=pref;
  $(id).onchange=()=>{
    saved(id,$(id).value);
    if(id==="context") {
      for(const entry of $("files").querySelectorAll("details[open]"))
        renderFile(entry.lastElementChild,entry.dataset.path);
    } else {
      for(const bar of $("files").querySelectorAll(".gap")) bar.updateStep?.();
    }
  };
}
layout.onchange=()=>{
  for(const entry of $("files").querySelectorAll("details")) {
    const body=entry.lastElementChild,model=loaded.get(body);
    if(model?.parts) paint(body,model);
  }
};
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
// ChatGPT owns the outer document theme and may set it after initialization.
function applyTheme(value) {
  $("theme").value=value;
  document.body.dataset.acTheme=value;
}
applyTheme("classic");
$("theme").onchange=()=>applyTheme($("theme").value);
function openProject(id,chat) {
  checkout=id;
  $("choose").hidden=true;
  $("layout").hidden=false;
  refresh(chat);
}
async function start(){
  const host=await rpc("ui/initialize",{appInfo:{name:"Agent Changes",version:panelVersion},appCapabilities:{},protocolVersion:"2026-01-26"});
  canOpenFile=!!host?.hostCapabilities?.experimental?.["openai/files"];
  parent.postMessage({jsonrpc:"2.0",method:"ui/notifications/initialized",params:{}},peerOrigin || "*");
  const config=await api("projects");
  refreshUpdates=!!config.refreshUpdates;
  enabledProjects=config.choices;
  const initial=Object.hasOwn(config.choices,panelTarget?.checkout)?panelTarget.checkout:config.default;
  if(initial) openProject(initial,panelTarget?.chat || config.focus);
  else {
    $("choose").hidden=false;
    $("layout").hidden=true;
    for(const [id,name] of Object.entries(config.choices)) {
      const b=element("button",name);
      b.onclick=()=>openProject(id,config.focus);
      $("choose").append(b);
    }
    if(!Object.keys(config.choices).length) note("Enable a local checkout to start tracking changes.");
  }
}
// Keep shortcuts and their legend together. No key authorizes a commit.
const guide=$("shortcuts"), keyButton=$("keys");
let guideTimer, pinned=false;
function showKeys(show,lock=false) {
  clearTimeout(guideTimer);
  pinned=show && lock;
  guide.hidden=!show;
  keyButton.setAttribute("aria-expanded",String(show));
}
function leaveKeys() {
  clearTimeout(guideTimer);
  if(!pinned) guideTimer=setTimeout(()=>showKeys(false),280);
}
keyButton.onmouseenter=()=>{
  clearTimeout(guideTimer);
  if(guide.hidden) guideTimer=setTimeout(()=>showKeys(true),520);
};
keyButton.onclick=()=>showKeys(!pinned,true);
keyButton.onmouseleave=guide.onmouseleave=leaveKeys;
guide.onmouseenter=()=>clearTimeout(guideTimer);
$("hideKeys").onclick=()=>showKeys(false);
listen(document,"pointerdown",e=>{
  if(!guide.contains(e.target) && !keyButton.contains(e.target)) showKeys(false);
});

function currentFile() {
  const entries=Array.from($("files").querySelectorAll("details"));
  const focus=document.activeElement?.closest("#files details");
  const top=$("diffBar").getBoundingClientRect().bottom;
  return focus && focus.getBoundingClientRect().bottom>top && focus.getBoundingClientRect().top<innerHeight ?
    focus : entries.find(e=>e.getBoundingClientRect().bottom>top);
}
function stepFile(direction) {
  const entries=Array.from($("files").querySelectorAll("details"));
  const current=currentFile();
  const next=entries[entries.indexOf(current)+direction];
  if(!next) return toast(direction>0?"Last file":"First file");
  next.open=true;
  next.firstElementChild.focus({preventScroll:true});
  next.scrollIntoView({block:"start"});
  for(const link of $("tree").querySelectorAll(".leaf button:not(.copy)"))
    link.classList.toggle("current",link.title===next.dataset.path);
}
function stepChange(direction) {
  const changed=e=>e?.matches(".added,.removed") || e?.querySelector(".added,.removed");
  const items=new Set();
  for(const cell of $("files").querySelectorAll("details[open] .cell.added,details[open] .cell.removed")) {
    const row=cell.closest(".row") || cell;
    if(!changed(row.previousElementSibling)) items.add(row);
  }
  const list=Array.from(items);
  if(direction<0) list.reverse();
  for(const row of list) {
    const entry=row.closest("details");
    const y=$("diffBar").getBoundingClientRect().height+entry.firstElementChild.getBoundingClientRect().height;
    const delta=row.getBoundingClientRect().top-y;
    if(delta*direction>2) {
      entry.firstElementChild.focus({preventScroll:true});
      window.scrollBy(0,delta);
      return;
    }
  }
  toast(direction>0?"Last change in open files":"First change in open files");
}
function stepChat(direction) {
  const chat=chats[chats.findIndex(c=>c.id===active?.id)+direction];
  if(chat) refresh(chat.id);
  else toast(direction>0?"Last chat":"First chat");
}
function toggleReview() {
  const button=currentFile()?.querySelector(".fileReview");
  if(button && !button.disabled) button.click();
}
const bindings=[
  ["J","Next file",()=>stepFile(1)],["K","Previous file",()=>stepFile(-1)],
  ["N","Next change in open files",()=>stepChange(1)],["P","Previous change in open files",()=>stepChange(-1)],
  ["[","Previous chat",()=>stepChat(-1)],["]","Next chat",()=>stepChat(1)],
  ["V","Toggle file reviewed",toggleReview],
  ["H","Show or hide reviewed files",()=>{if(!$("hideLabel").hidden) $("hideReviewed").click();}],
  ["/","Find a file",()=>$("search").focus()],
  ["S","Switch Split / Unified",()=>{layout.value=layout.value==="Split"?"Unified":"Split";layout.onchange();}],
  ["B","Toggle sidebar",()=>$("toggle").click()],
  ["?","Show or hide shortcuts",()=>showKeys(guide.hidden,true)]
];
for(const [key,label] of bindings) {
  const item=element("div");
  item.append(element("kbd",key),element("span",label));
  $("bindings").append(item);
}
listen(document,"keydown",e=>{
  if(e.defaultPrevented || e.isComposing || e.metaKey || e.ctrlKey || e.altKey || $("confirm").open) return;
  if(e.key==="Escape") {
    showKeys(false);
    if(e.target===$("search")) e.target.blur();
    return;
  }
  if(e.target.closest("input,select,textarea,[contenteditable]") || (e.shiftKey && e.key!=="?")) return;
  const match=bindings.find(([key])=>key===e.key.toUpperCase());
  if(!match) return;
  e.preventDefault();
  if(e.repeat || (match[0]!=="?" && (!active || busy || pending || loading))) return;
  if(match[0]!=="?") showKeys(false);
  match[2]();
});
if(resume) {
  if(resume.snapshot.serviceVersion!==panelVersion) throw Error("AC version mismatch");
  ({checkout,peerOrigin,canOpenFile,chats}=resume);
  refreshUpdates=true;
  applyTheme(resume.theme);
  sidebar(resume.sidebar);
  layout.value=resume.mode;
  $("context").value=resume.context;
  $("step").value=resume.step;
  refresh(resume.target,false,resume.snapshot);
  toast("Updated AC to "+panelVersion);
  resume.ready=true;
  resume=null;
} else start().catch(e=>note(e.message));
})(document.currentScript?.handoff);
