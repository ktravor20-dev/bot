"use strict";
const $ = id => document.getElementById(id);
const pages = {market:"Market",positions:"Positions",orders:"Orders",closed:"Closed trades",
               account:"Account",settings:"Settings",events:"Events"};
const currentPage = Object.hasOwn(pages,location.pathname.slice(1)) ? location.pathname.slice(1) : "market";
const livePage = currentPage==="account" && new URLSearchParams(location.search).get("mode")==="live";
for(const link of document.querySelectorAll("nav a")) {
  if(link.pathname==="/"+currentPage) link.setAttribute("aria-current","page");
}
for(const page of document.querySelectorAll("[data-page]")) page.hidden=livePage||page.id!==currentPage;
$("page-title").textContent=livePage?"Live account":pages[currentPage];
document.title=(livePage?"Live account":pages[currentPage])+" · Tradebot";
const state = {mode:livePage?"live":"demo", journal:null, account:null, quotes:{}, quoteTimes:{}, changes:{}, market:null, chartAt:0,
               busy:false, closeSymbol:null, closeIds:{}, feed:[], notice:null};
const number = value => value === null || value === undefined || value === "" ? null : Number(value);
const fmt = (value, places=2) => {
  const n=number(value);
  return Number.isFinite(n) ? n.toLocaleString(undefined,{maximumFractionDigits:places}) : "—";
};
const sign = value => number(value)>0 ? "positive" : number(value)<0 ? "negative" : "";
function element(tag, val, cls) {
  const node=document.createElement(tag);
  if(val!==undefined) node.textContent=val;
  if(cls) node.className=cls;
  return node;
}
function status(id, val, cls="") { $(id).textContent=val; $(id).className=cls; }
function note(message) {
  const box=$("toast"); box.textContent=message; box.hidden=false;
  clearTimeout(state.notice); state.notice=setTimeout(()=>{box.hidden=true;},8000);
}
async function api(path, data) {
  const controller=new AbortController();
  const timer=setTimeout(()=>controller.abort(),30000);
  try {
    const response=await fetch(path,data===undefined ? {signal:controller.signal} : {
      signal:controller.signal,method:"POST",
      headers:{"Content-Type":"application/json","X-Tradebot-Token":state.journal?.csrf||""},
      body:JSON.stringify(data)
    });
    const result=await response.json();
    if(!response.ok) throw Error(result.error||"Could not update dashboard");
    return result;
  } finally {clearTimeout(timer);}
}
function table(id, headers, rows, empty) {
  const root=$(id);
  root.replaceChildren();
  if(!rows.length) {root.append(element("p",empty,"empty muted")); return;}
  const t=element("table"), head=element("thead"), hr=element("tr"), body=element("tbody");
  for(const label of headers){ const cell=element("th",label); cell.scope="col"; hr.append(cell); }
  head.append(hr);
  for(const row of rows) {
    const tr=element("tr");
    for(const item of row) {
      const [val,cls]=Array.isArray(item)?item:[item,""];
      tr.append(element("td",val??"—",cls));
    }
    body.append(tr);
  }
  t.append(head,body); root.append(t);
}
function svg(tag, attrs, text) {
  const node=document.createElementNS("http://www.w3.org/2000/svg",tag);
  for(const [key,val] of Object.entries(attrs)) node.setAttribute(key,val);
  if(text!==undefined) node.textContent=text;
  return node;
}
function plot() {
  const candles=state.market?.candles || [];
  const root=$("plot"); root.replaceChildren();
  if(!candles.length) return;
  const data=candles.map(row=>row.map(Number)).filter(row=>row.length===5 && row.every(Number.isFinite));
  if(!data.length) return;
  const min=Math.min(...data.map(c=>c[3])), max=Math.max(...data.map(c=>c[2]));
  const span=(max-min)||Math.max(Math.abs(max)*.001,.000001);
  const y=v=>20+(max-v)*260/span, left=13,right=744, step=(right-left)/data.length;
  for(let i=0;i<=4;i++) {
    const val=max-i*span/4, py=y(val);
    root.append(svg("line",{x1:left,y1:py,x2:right,y2:py,class:"chart-grid"}));
    root.append(svg("text",{x:right+9,y:py+4},fmt(val,6)));
  }
  data.forEach(([time,o,h,l,c],i)=>{
    const x=left+(i+.5)*step, cls=c>=o?"candle-up":"candle-down";
    root.append(svg("line",{x1:x,y1:y(h),x2:x,y2:y(l),class:cls}));
    const body=svg("rect",{x:x-step*.29,y:Math.min(y(o),y(c)),width:step*.58,height:Math.max(1,Math.abs(y(o)-y(c))),class:cls});
    body.append(svg("title",{},new Date(time).toLocaleString()+" · O "+fmt(o,6)+" H "+fmt(h,6)+" L "+fmt(l,6)+" C "+fmt(c,6)));
    root.append(body);
    if(i%Math.ceil(data.length/5)===0)
      root.append(svg("text",{x,y:305},$("interval").value==="1d"?new Date(time).toLocaleDateString():new Date(time).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"})));
  });
}
function updateQuotes(quotes) {
  for(const [symbol, raw] of Object.entries(quotes)) {
    const n=Number(raw), old=state.quotes[symbol];
    if(!Number.isFinite(n)||n<=0) continue;
    if(old===undefined || n!==old) {
      state.changes[symbol]=old===undefined?"":sign(n-old);
      if(symbol===$("pair").value) {
        state.feed.unshift([new Date().toLocaleTimeString(),symbol,fmt(n,8)+" USDT",state.changes[symbol]]);
        state.feed=state.feed.slice(0,12);
      }
    }
    state.quotes[symbol]=n;
    state.quoteTimes[symbol]=Date.now();
  }
}
function marked(symbol) {return state.quoteTimes[symbol] && Date.now()-state.quoteTimes[symbol] < 20000 ? state.quotes[symbol] : undefined;}
function positions() {
  const root=$("position-list");
  root.replaceChildren();
  const list=state.journal?.positions||[];
  if(!list.length) root.append(element("p",state.journal?"No Tradebot positions in the journal.":"Loading Tradebot positions…","panel empty muted"));
  let total=0, canMark=Boolean(state.journal);
  for(const p of list) {
    const price=marked(p.symbol), pnl=price!==undefined && p.cost!==null ? price*Number(p.quantity)-Number(p.cost) : null;
    if(pnl===null) canMark=false; else total+=pnl;
    const card=element("article",undefined,"panel position "+sign(pnl));
    const top=element("header"); top.append(element("h3",p.symbol),element("span","SPOT DEMO","badge"));
    const dl=element("dl",undefined,"position-values");
    for(const [key,value,cls] of [
      ["Entry price",fmt(p.entry,8),""],["Current price",fmt(price,8),state.changes[p.symbol]],
      ["Take profit",p.target===null?"Not set":fmt(p.target,8),"positive"],
      ["Stop loss",p.stop===null?"Not set":fmt(p.stop,8),"negative"],
      ["Quantity",fmt(p.quantity,12),""],["Unrealized P&L (est.)",fmt(pnl),sign(pnl)]
    ]) { const group=element("div"); group.append(element("dt",key),element("dd",value,cls)); dl.append(group); }
    const actions=element("div",undefined,"position-actions");
    const button=element("button","Close Demo position","danger");
    button.disabled=!p.closable || !state.journal.close_enabled || state.busy || !state.account || Boolean(state.accountError);
    button.title=!state.journal.close_enabled?"Manual closing was disabled when the dashboard started.":
      !state.account||state.accountError?"Waiting for a fresh verified Binance Demo account connection.":
      !p.closable?"An active protection list or an unresolved order must be reviewed first.":"Open confirmation";
    if(button.disabled&&!state.busy) actions.append(element("p",button.title,"muted close-help"));
    button.onclick=()=>{state.closeSymbol=p.symbol; $("confirm-detail").textContent=p.symbol+" · "+fmt(p.quantity,12)+" coins in Tradebot’s journal"; $("confirm-close").showModal();};
    actions.append(button);
    if(p.protection_state) {
      const description=p.protection_state==="ACTIVE"?
        "Both exits confirmed at last check · "+p.protection_checked+" UTC · "+fmt(p.protected_quantity,12)+" coins protected":
        "Protection: "+p.protection_state.replaceAll("_"," ").toLowerCase()+" · "+p.protection_ref;
      actions.append(element("p",description,p.protection_state==="ACTIVE"?"muted":"warning"));
    }
    card.append(top,dl,actions); root.append(card);
  }
  status("unrealized",fmt(canMark?total:null),canMark?sign(total):"");
}
function protectionControls() {
  const root=$("protection-list"), entries=state.journal?.protections||[];
  root.hidden=!entries.length;
  root.replaceChildren();
  for(const entry of entries) {
    const row=element("div",undefined,"setting protection-row");
    row.append(element("span",entry.symbol+" · "+entry.state.replaceAll("_"," ")));
    const button=element("button","Check protection");
    button.onclick=async()=>{
      button.disabled=true;
      try {
        const r=await api("/api/protection-sync",{ref:entry.ref});
        note(entry.symbol+" protection: "+r.state.replaceAll("_"," "));
      } catch(err) {note(err.message);}
      finally {
        try{state.journal=await api("/api/journal");}catch(_err){}
        render();
      }
    };
    row.append(button);root.append(row);
  }
}
function render() {
  if(state.mode!=="demo") return;
  const j=state.journal,a=state.account, pair=$("pair").value;
  status("free",fmt(a?.available)); status("locked",fmt(a?.locked));
  status("realized",fmt(j?.realized),sign(j?.realized));
  status("price",fmt(marked(pair),8),state.changes[pair]);
  status("connection",a?(state.accountError?"Demo account data is stale":"Demo account connected"):state.accountError||"Connecting…");
  $("dot").className=a&&!state.accountError?"on":state.accountError?"off":"";
  status("auto-note",j?.auto_reason||"Loading settings…","muted");
  $("auto").setAttribute("aria-checked",String(j?.auto===true));
  $("auto").textContent=j?.auto===true ? "On" : "Off";
  $("auto").classList.toggle("enabled",j?.auto===true);
  $("auto").disabled=!j || (!j.auto && !j.auto_ready);
  $("auto").title=j?.auto_reason||"";
  status("close-note",j?.close_enabled?"Manual Demo closes enabled for this run. Each sell asks for confirmation.":"Manual Demo closes are disabled for this run.","muted");
  positions(); protectionControls();
  table("open-orders",["Pair","Side","Type","Status","Price","Filled / amount"],(a?.open_orders||[]).map(o=>[o.symbol,o.side,o.type,o.status,fmt(o.price,8),fmt(o.executedQty,12)+" / "+fmt(o.origQty,12)]),a?"No open orders on Binance Spot Demo.":"Account order data unavailable.");
  table("order-history",["Pair","Side","Status","Requested USDT","Recorded (UTC)"],(j?.orders||[]).map(o=>[o.symbol,o.side,o.status,fmt(o.requested),o.created]),j?"No Tradebot orders yet.":"Journal unavailable.");
  table("closed-trades",["Pair","Quantity sold","Proceeds USDT","Realized P&L USDT","Time"],(j?.closed||[]).map(o=>[o.symbol,fmt(o.quantity,12),fmt(o.proceeds),[fmt(o.pnl),sign(o.pnl)],new Date(o.time).toLocaleString()]),"No Tradebot sales recorded yet.");
  table("balances",["Asset","Available","Locked"],(a?.assets||[]).map(x=>[x.asset,fmt(x.free,12),fmt(x.locked,12)]),a?"No nonzero balances.":"Demo balances unavailable.");
  table("event-feed",["Time","Event","Result"],[...state.feed.map(([t,s,v,c])=>[t,s+" price",[v,c]]),
    ...(j?.orders||[]).slice(0,8).map(o=>[o.created,o.symbol+" "+o.side,o.status]),
    ...(j?.protections||[]).map(x=>["—",x.symbol+" protection",x.state+" · "+x.ref]),
    ...(j?.events||[])], "Waiting for updates.");
}
async function accountLoop() {
  if(state.mode==="demo") {
    const [j,a]=await Promise.allSettled([api("/api/journal"),api("/api/account")]);
    if(j.status==="fulfilled") state.journal=j.value;
    if(a.status==="fulfilled") state.account=a.value;
    state.accountError=a.status==="rejected"?a.reason.message:null;
    render();
  }
  setTimeout(accountLoop,15000);
}
let marketGen=0;
async function updateMarket() {
  if(state.mode!=="demo" || currentPage!=="market") return;
  const gen=++marketGen,pair=$("pair").value,interval=$("interval").value;
  try {
    const m=await api("/api/market?"+new URLSearchParams({symbol:pair,interval}));
    if(gen!==marketGen||state.mode!=="demo") return;
    state.market=m; state.chartAt=m.at;
    updateQuotes({[pair]:m.price}); plot();
    status("market-note","Candles updated "+new Date(m.at).toLocaleTimeString(),"muted");
  } catch(err) {
    if(gen===marketGen) status("market-note","Market update unavailable. Last chart may be stale.","warning");
  }
  render();
}
async function quoteLoop() {
  if(state.mode==="demo" && ["market","positions","account","events"].includes(currentPage)) {
    try {const q=await api("/api/quotes"); updateQuotes(q); } catch(_err) {}
    render();
  }
  setTimeout(quoteLoop,4500);
}
async function chartLoop() {await updateMarket(); setTimeout(chartLoop,12500);}
for(const id of ["pair","interval"]) $(id).addEventListener("change",()=>{
  state.market=null; plot(); status("market-note","Loading candles…","muted"); render(); updateMarket();
});
async function loadLive() {
  $("live-data").hidden=true;
  status("live-note","Checking for a read-only Live connection…","muted");
  try {
    const live=await api("/api/live-account");
    if(state.mode!=="live") return;
    if(!live.configured) {
      status("live-note","No Live API credentials configured. Demo data is not shown in this view.","muted");
      return;
    }
    status("connection","Live Spot · read-only");
    $("dot").className="on";
    $("subtitle").textContent="Live Spot account · Read-only";
    status("live-note","Live balances and open orders only. No Live order or trade controls.","muted");
    table("live-balances",["Asset","Available","Locked"],live.assets.map(a=>[a.asset,fmt(a.free,12),fmt(a.locked,12)]),"No nonzero balances.");
    table("live-orders",["Pair","Side","Type","Status","Price","Filled / amount"],live.open_orders.map(o=>[o.symbol,o.side,o.type,o.status,fmt(o.price,8),fmt(o.executedQty,12)+" / "+fmt(o.origQty,12)]),"No open Live Spot orders.");
    $("live-data").hidden=false;
  } catch(err) {
    if(state.mode==="live") status("live-note","Live account read failed: "+err.message,"warning");
  }
}
$("mode-select").value=state.mode;
$("mode-select").addEventListener("change", event=>{
  location.assign(event.target.value==="live"?"/account?mode=live":"/account");
});
if(livePage) {
  $("demo").hidden=true;
  $("live").hidden=false;
  $("mode").textContent="LIVE PREVIEW";
  $("subtitle").textContent="Binance Live Spot · Read-only";
  status("connection","Not connected");
  $("dot").className="off";
  loadLive();
}
$("auto").onclick=async()=>{
  const enable=state.journal?.auto!==true;
  const acknowledged=enable&&window.confirm(
    "Start the experimental ETH Spot Demo strategy? Only virtual funds will be used. It can place one protected 15 USDT entry per daily breakout while this dashboard process runs."
  );
  if(enable&&!acknowledged) return;
  $("auto").disabled=true;
  try {
    const reply=await api("/api/auto",{enabled:enable,acknowledged});
    Object.assign(state.journal,reply);
    note(reply.auto?"Automatic Demo entries are on.":"Automatic Demo entries are off. Existing exits stay in place.");
  } catch(err){note(err.message);}
  finally{render();}
};
$("confirm-close").addEventListener("close",async()=>{
  const dialog=$("confirm-close");
  if(dialog.returnValue!=="submit"||state.busy||!state.closeSymbol||state.mode!=="demo") return;
  const symbol=state.closeSymbol;
  state.busy=true; render();
  const id=state.closeIds[symbol] ||= Array.from(crypto.getRandomValues(new Uint8Array(12)),b=>b.toString(16).padStart(2,"0")).join("");
  try {
    const reply=await api("/api/close",{symbol,request_id:id});
    note("Demo close: "+reply.status+" · "+reply.reference);
    if(reply.status==="FILLED"||reply.status==="REJECTED"||reply.status==="EXPIRED") delete state.closeIds[symbol];
  } catch(err){note(err.message+" Reference: dash-close-"+id);}
  finally {
    try{state.journal=await api("/api/journal");}catch(_err){}
    state.busy=false;render();
  }
});
$("confirm-close").addEventListener("cancel",()=>{$("confirm-close").returnValue="cancel";});
if(!livePage){render(); accountLoop(); quoteLoop(); chartLoop();}
