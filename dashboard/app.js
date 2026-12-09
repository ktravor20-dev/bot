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
const chartPage=["market","positions"].includes(currentPage);
document.body.classList.toggle("reference",["positions","closed"].includes(currentPage));
if(currentPage==="positions") {
  const container=$("position-market"), chart=document.querySelector("#market .chart-panel");
  chart.id="position-chart";
  const overview=document.createElement("section");
  overview.className="panel trading-summary position-overview";
  overview.setAttribute("aria-label","Positions overview");
  // All markup below is a constant; account and market values use textContent.
  overview.innerHTML='<h2>Positions overview</h2><div><span>Tracked positions</span><strong id="chart-count">—</strong></div><div><span>Market data</span><strong>Binance Spot Demo</strong><span>Updates every few seconds</span></div>';
  container.append(chart,overview);
}
const state = {mode:livePage?"live":"demo", journal:null, account:null, sellLimits:{}, quotes:{}, quoteTimes:{}, changes:{}, market:null, chartAt:0,
               busy:false, closeSymbol:null, closeIds:{}, notice:null};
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
function money(value) {return number(value)===null ? "—" : fmt(value)+" USDT";}
function status(id, val, cls="") { $(id).textContent=val; $(id).className=cls; }
const FEEDBACK = {success:["✓","Success"],warning:["!","Needs attention"],error:["×","Not completed"],
                  info:["•","Update"],pending:["…","Working on it"]};
function note(message, severity="info") {
  const box=$("toast"), [icon,label]=FEEDBACK[severity]||FEEDBACK.info;
  box.className="panel feedback feedback-"+severity;
  box.querySelector(".feedback-title").textContent=icon+" "+label;
  box.querySelector(".feedback-message").textContent=message;
  box.hidden=false;
  clearTimeout(state.notice);
  if(severity!=="pending") state.notice=setTimeout(()=>{box.hidden=true;},14000);
}
$("dismiss-feedback").onclick=()=>{$("toast").hidden=true; clearTimeout(state.notice);};
function protectionFeedback(state) {
  return ({
    ACTIVE:["success","Binance confirmed that both the take-profit and stop-loss are active."],
    EXIT_FILLED:["success","Binance confirmed that the protected sell filled."],
    NO_ENTRY:["info","The buy did not fill. No position was opened."],
    ENTRY_PENDING:["info","The buy has not filled yet, so the exits are not active."],
    REJECTED:["error","Binance refused this linked order. No position was opened."],
    NEEDS_ATTENTION:["warning","Binance did not confirm both exits. Check this order in Binance Demo."],
    CHECK_DELAYED:["warning","Binance did not return a complete update. Last confirmed exits are shown."]
  })[state]||["warning","Binance has not confirmed all order details yet."];
}
function sellFeedback(state) {
  return ({
    FILLED:["success","Binance Demo filled the sell. If only an unsellable balance remains, it appears under Small leftovers, not Open positions."],
    PARTIALLY_FILLED:["warning","Only part of the sell filled. The rest may still be open."],
    NEW:["info","Binance accepted the sell. It has not filled yet."],
    PENDING_NEW:["info","The sell is waiting to become active."],
    EXPIRED:["warning","The sell expired. Check Positions for what remains."],
    EXPIRED_IN_MATCH:["warning","The sell expired. Check Positions for what remains."],
    CANCELED:["warning","The sell was canceled. Check Positions for what remains."],
    REJECTED:["error","Binance refused the sell. No sell went through."],
    EXITS_CANCELED_SELL_FAILED:["error","Binance canceled the exits but the sell failed. Check the still-open position in Binance Demo now."]
  })[state]||["warning","The sell result is not confirmed. Check Events before trying again."];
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
    if(!response.ok) {
      const err=Error(result.error||"Tradebot could not complete the request.");
      err.uncertain=result.uncertain===true;
      throw err;
    }
    return result;
  } catch(err) {
    if(err.name==="AbortError" || err instanceof TypeError || err instanceof SyntaxError) {
      const failure=Error("Could not get a reply. Check the connection and Events.");
      failure.uncertain=data!==undefined;
      throw failure;
    }
    throw err;
  } finally {clearTimeout(timer);}
}
function table(id, headers, rows, empty) {
  const root=$(id);
  root.replaceChildren();
  if(!rows.length && id!=="closed-trades") {root.append(element("p",empty,"empty muted")); return;}
  const t=element("table"), head=element("thead"), hr=element("tr"), body=element("tbody");
  for(const label of headers){ const cell=element("th",label); cell.scope="col"; hr.append(cell); }
  head.append(hr);
  if(!rows.length) {
    const tr=element("tr"),cell=element("td",empty,"empty muted");
    cell.colSpan=headers.length;
    cell.classList.add("table-empty");
    tr.append(cell);body.append(tr);
  }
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
  const pos=state.journal?.positions?.find(p=>p.symbol===state.market?.symbol);
  if(pos) for(const [key,label] of [["entry","Entry"],["target","TP"],["stop","SL"]]) {
    const level=number(pos[key]);
    if(level===null||level<min||level>max) continue;
    const group=svg("g",{class:"chart-level "+key});
    group.append(svg("line",{x1:left,y1:y(level),x2:right,y2:y(level)}),
                 svg("text",{x:right-34,y:y(level)-4},label));
    root.append(group);
  }
}
function updateQuotes(quotes) {
  for(const [symbol, raw] of Object.entries(quotes)) {
    const n=Number(raw), old=state.quotes[symbol];
    if(!Number.isFinite(n)||n<=0) continue;
    if(old===undefined || n!==old) {
      state.changes[symbol]=old===undefined?"":sign(n-old);
    }
    state.quotes[symbol]=n;
    state.quoteTimes[symbol]=Date.now();
  }
}
function marked(symbol) {return state.quoteTimes[symbol] && Date.now()-state.quoteTimes[symbol] < 20000 ? state.quotes[symbol] : undefined;}
function unsellableAmount(symbol,qty) {
  const n=number(qty),m=number(state.sellLimits[symbol]?.min_qty);
  return n!==null && m!==null && n>0 && n<m;
}
function leftoverPosition(p) {
  return unsellableAmount(p.symbol,p.quantity) && !p.closing &&
    (!p.protection_state || ["REJECTED","NO_ENTRY","EXIT_FILLED","MANUALLY_CLOSED"].includes(p.protection_state));
}
function renderLeftovers(items) {
  const panel=$("leftover-panel"),root=$("leftover-list");
  panel.hidden=!items.length || currentPage!=="positions";
  root.replaceChildren();
  $("leftover-count").textContent="Small leftovers ("+items.length+")";
  for(const p of items) {
    const row=element("div",undefined,"setting leftover-row"), label=element("div");
    label.append(element("strong",p.symbol+" · "+fmt(p.quantity,12)+" "+p.symbol.slice(0,-4)),
      element("p","Binance minimum: "+fmt(state.sellLimits[p.symbol].min_qty,12)+" "+p.symbol.slice(0,-4),"muted"));
    row.append(label);
    if(p.symbol==="BTCUSDT"&&p.closable&&!p.protected_close){
      const combine=element("button","Combine with available Demo BTC");
      combine.disabled=state.busy||!state.journal.close_enabled;
      combine.onclick=reviewRemainder;
      row.append(combine);
    } else row.append(element("span","Too small to sell","badge"));
    root.append(row);
  }
}
function positions() {
  const root=$("position-list");
  root.replaceChildren();
  const all=state.journal?.positions||[];
  const list=all.filter(p=>!leftoverPosition(p));
  renderLeftovers(all.filter(leftoverPosition));
  if(currentPage==="positions") {
    status("tracked-count",state.journal?list.length+" open · Spot Demo":"Tradebot positions only");
    status("chart-count",state.journal?String(list.length):"—");
  }
  if(!list.length) root.append(element("p",state.journal?"No open Tradebot trades.":"Loading Tradebot positions…","panel empty muted"));
  let total=0, canMark=Boolean(state.journal);
  for(const p of all) {
    const price=marked(p.symbol), pnl=price!==undefined && p.cost!==null ? price*Number(p.quantity)-Number(p.cost) : null;
    if(pnl===null) canMark=false; else total+=pnl;
    if(leftoverPosition(p)) continue;
    const card=element("article",undefined,"panel position "+sign(pnl));
    const top=element("header"), heading=element("div");
    heading.append(element("h3",p.symbol),element("span","SPOT · BUY"));
    const limits=state.sellLimits[p.symbol];
    const belowLot=limits && Number(p.quantity)<Number(limits.min_qty);
    const badge=belowLot?"LEFTOVER":p.closing?"CLOSING":p.protection_state==="ACTIVE"?"PROTECTED":p.protection_state==="CHECK_DELAYED"?"CHECK DELAYED":p.protection_state?"CHECK EXITS":"OPEN";
    top.append(heading,element("span",badge,"badge"));
    const summary=element("div",undefined,"position-pnl");
    summary.append(element("span","Unrealized P&L (est.)"),element("strong",money(pnl),sign(pnl)));
    const basis=number(p.entry), stop=number(p.stop), target=number(p.target);
    const covered=number(p.protected_quantity);
    const delayed=p.protection_state==="CHECK_DELAYED";
    const notSet=p.protection_state?"Not confirmed":"Not set";
    const staleLabel=delayed?"Last confirmed":"";
    const protectedAmount=covered!==null?Math.min(covered, Number(p.quantity)):null;
    const distance=basis>0 && stop!==null ? 100*(basis-stop)/basis : null;
    const stopResult=protectedAmount!==null&&basis>0&&stop!==null ? protectedAmount*(stop-basis) : null;
    const targetResult=protectedAmount!==null&&basis>0&&target!==null ? protectedAmount*(target-basis) : null;
    const dl=element("dl",undefined,"position-values");
    for(const [key,value,cls,detail] of [
      ["Entry price",fmt(basis,8),""],["Current price",fmt(price,8),state.changes[p.symbol]],
      ["Stop-loss",stop===null?notSet:fmt(stop,8),"negative",stop!==null?staleLabel:""],
      ["Take-profit",target===null?notSet:fmt(target,8),"positive",target!==null?staleLabel:""],
      ["Position size at entry",money(p.entry_notional),"",fmt(p.quantity,12)+" coins held"],
      ["Stop distance from entry",distance===null?"—":fmt(Math.abs(distance),2)+"% "+(distance>=0?"below":"above"),""],
      ["Estimated "+(stopResult!==null&&stopResult>0?"gain":"loss")+" at stop",money(stopResult),sign(stopResult),stopResult!==null?"Before fees and slippage":""],
      ["Estimated "+(targetResult!==null&&targetResult<0?"loss":"profit")+" at target",money(targetResult),sign(targetResult),targetResult!==null?"Before fees and slippage":""]
    ]) {
      const group=element("div"), valueNode=element("dd",value,cls);
      group.append(element("dt",key),valueNode);
      if(detail) group.append(element("span",detail,"metric-note"));
      dl.append(group);
    }
    const actions=element("div",undefined,"position-actions");
    const controls=element("div",undefined,"actions");
    const chartLink=element("a","View chart");
    chartLink.href="/positions?pair="+encodeURIComponent(p.symbol)+"#position-chart";
    if(currentPage==="positions") chartLink.onclick=event=>{
      event.preventDefault();
      $("pair").value=p.symbol;
      state.market=null;plot();updateMarket();
      history.replaceState(null,"",chartLink.href);
      $("position-chart").scrollIntoView({block:"start"});
    };
    controls.append(chartLink);
    const button=element("button","Close Demo position","danger");
    button.disabled=Boolean(belowLot) || !p.closable || !state.journal.close_enabled || state.busy || !state.account || Boolean(state.accountError);
    button.title=belowLot?"Too small to sell. Binance Demo requires at least "+fmt(limits.min_qty,12)+" "+p.symbol.slice(0,-4)+
      " for a market sell. This remainder is still in your account.":
      !state.journal.close_enabled?"Manual closing was disabled when the dashboard started.":
      !state.account||state.accountError?"Waiting for a fresh verified Binance Demo account connection.":
      !p.closable?"An active protection list or an unresolved order must be reviewed first.":"Open confirmation";
    if(button.disabled&&!state.busy) actions.append(element("p",button.title,"muted close-help"));
    if(belowLot) {
      button.textContent="Below sell minimum";
      if(p.symbol==="BTCUSDT" && p.closable && !p.protected_close) {
        const combine=element("button","Combine with available Demo BTC");
        combine.disabled=state.busy || !state.journal.close_enabled;
        combine.onclick=reviewRemainder;
        controls.append(combine);
      }
    }
    button.onclick=()=>{
      state.closeSymbol=p.symbol;
      $("confirm-detail").textContent=p.symbol+" · "+fmt(p.quantity,12)+" coins in Tradebot’s journal";
      $("confirm-risk").hidden=!p.protected_close;
      $("confirm-close").showModal();
    };
    controls.append(button); actions.append(controls);
    if(p.protection_state) {
      const description=p.protection_state==="ACTIVE"?
        "Both exits confirmed automatically · "+p.protection_checked+" UTC · "+fmt(p.protected_quantity,12)+" coins protected":
        delayed ? ("Latest Binance check was delayed. Retrying automatically. "+
          (p.stop===null?"Exit status is not yet confirmed.":"Showing the exits last confirmed at "+p.protection_checked+" UTC.")) :
        "Binance did not confirm both exits. Check this position before changing its orders.";
      actions.append(element("p",description,p.protection_state==="ACTIVE"?"muted":"warning"));
    }
    card.append(top,summary,dl,actions); root.append(card);
  }
  status("unrealized",fmt(canMark?total:null),canMark?sign(total):"");
}
function protectionOverview() {
  const root=$("protection-list");
  const shown=new Set((state.journal?.positions||[]).map(p=>p.protection_ref));
  const entries=(state.journal?.protections||[]).filter(entry=>!shown.has(entry.ref) &&
      !["NO_ENTRY","EXIT_FILLED","REJECTED","MANUALLY_CLOSED"].includes(entry.state));
  root.hidden=!entries.length;
  root.replaceChildren();
  for(const entry of entries) {
    const row=element("div",undefined,"setting protection-row");
    const label=entry.state==="CHECK_DELAYED"?"Binance check delayed; retrying automatically.":
      entry.state==="NEEDS_ATTENTION"?"Unable to confirm both exits. Tradebot will recheck automatically.":
      "Waiting for Binance to confirm the entry and exits.";
    row.append(element("strong",entry.symbol),element("span",label,"muted"));
    root.append(row);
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
  status("allocation-cap",a&&!state.accountError&&a.entry_cap!==null ? "Up to "+money(a.entry_cap) : "—");
  $("auto").setAttribute("aria-checked",String(j?.auto===true));
  $("auto").textContent=j?.auto===true ? "On" : "Off";
  $("auto").classList.toggle("enabled",j?.auto===true);
  $("auto").disabled=!j || (!j.auto && !j.auto_ready);
  $("auto").title=j?.auto_reason||"";
  $("auto-gate").hidden=!j || j.auto || j.auto_ready;
  if(j && !j.auto && !j.auto_ready) {
    status("auto-gate","When both exits are verified on a Demo test buy, come back here to turn the trial on.","warning");
  }
  status("close-note",j?.close_enabled?"Manual Demo closes enabled for this run. Each sell asks for confirmation.":"Manual Demo closes are disabled for this run.","muted");
  positions(); protectionOverview();
  table("open-orders",["Pair","Side","Type","Status","Price","Filled / amount"],(a?.open_orders||[]).map(o=>[o.symbol,o.side,o.type,o.status,fmt(o.price,8),fmt(o.executedQty,12)+" / "+fmt(o.origQty,12)]),a?"No open orders on Binance Spot Demo.":"Account order data unavailable.");
  table("order-history",["Pair","Side","Status","Requested USDT","Recorded (UTC)"],(j?.orders||[]).map(o=>[o.symbol,o.side,o.status,fmt(o.requested),o.created]),j?"No Tradebot orders yet.":"Journal unavailable.");
  table("closed-trades",["Closed","Pair","Entry","Exit","Net P&L","Close reason"],(j?.closed||[]).map(o=>[
    new Date(o.time).toLocaleString(),o.symbol,fmt(o.entry,8),fmt(o.exit,8),
    [money(o.pnl),sign(o.pnl)],Number(o.external_quantity)>0?o.reason+" · P&L on Tradebot BTC only":
      o.reason+(unsellableAmount(o.symbol,o.remainder_after_sell)?" · small leftover held":"")
  ]),"No Tradebot trades have closed yet. Binance Demo exits will appear here after Tradebot records their fills.");
  table("balances",["Asset","Available","Locked"],(a?.assets||[]).map(x=>[x.asset,fmt(x.free,12),fmt(x.locked,12)]),a?"No nonzero balances.":"Demo balances unavailable.");
  const eventLabels={success:"Success",warning:"Needs attention",error:"Not completed",info:"Update"};
  table("event-feed",["When","Pair","Event","Result"],(j?.events||[]).map(e=>[
    e.at ? (e.recorded?"Logged ":"")+new Date(e.at).toLocaleString() : "—",
    e.symbol, e.title==="Sell filled · position remains"&&unsellableAmount(e.symbol,e.remainder)?
      "Trade ended · small leftover":e.title, (eventLabels[e.level]||"Update")+": "+e.detail
  ]),"No trading activity yet. Buys, sells, closes, and order problems will appear here.");
  const eventRows=$("event-feed").querySelectorAll("tbody tr");
  for(const [i,event] of (j?.events||[]).entries()) {
    if(eventRows[i]) eventRows[i].classList.add("event-"+event.level);
  }
}
async function journalLoop() {
  if(state.mode==="demo") {
    try {
      state.journal=await api("/api/journal");
      if(chartPage&&state.market) plot();
      render();
    } catch(_err) {}
  }
  setTimeout(journalLoop,5000);
}
async function accountLoop() {
  if(state.mode==="demo") {
    try {
      state.account=await api("/api/account");
      state.accountError=null;
    } catch(err) {state.accountError=err.message;}
    render();
  }
  setTimeout(accountLoop,15000);
}
let marketGen=0;
async function updateMarket() {
  if(state.mode!=="demo" || !chartPage) return;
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
async function sellLimitsLoop() {
  if(state.mode!=="demo" || !["positions","closed","events"].includes(currentPage)) return;
  let delay=300000;
  try {state.sellLimits=await api("/api/sell-limits"); render();}
  catch(_err) {delay=8000;}
  setTimeout(sellLimitsLoop,delay);
}
async function quoteLoop() {
  if(state.mode==="demo" && ["market","positions","account"].includes(currentPage)) {
    try {const q=await api("/api/quotes"); updateQuotes(q); } catch(_err) {}
    render();
  }
  setTimeout(quoteLoop,4500);
}
async function chartLoop() {await updateMarket(); setTimeout(chartLoop,12500);}
const initialPair=new URLSearchParams(location.search).get("pair");
if([...$("pair").options].some(o=>o.value===initialPair)) $("pair").value=initialPair;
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
    "Start the experimental six-pair Spot Demo strategy? Only virtual funds will be used. New buys require a confirmed hourly setup and both exits. Up to 15 USDT per entry and 3 concurrent positions."
  );
  if(enable&&!acknowledged) return;
  $("auto").disabled=true;
  note(enable?"Turning automatic Demo trading on…":"Turning automatic Demo trading off…","pending");
  try {
    const reply=await api("/api/auto",{enabled:enable,acknowledged});
    Object.assign(state.journal,reply);
    note(reply.auto?"Automatic Demo entries are on.":"Automatic Demo entries are off. Existing exits stay in place.","success");
  } catch(err){note(err.message,err.uncertain?"warning":"error");}
  finally{render();}
};
$("confirm-close").addEventListener("close",async()=>{
  const dialog=$("confirm-close");
  if(dialog.returnValue!=="submit"){
    if(state.closeSymbol) note("Position left open. No sell was sent.","info");
    state.closeSymbol=null;
    return;
  }
  if(state.busy||!state.closeSymbol||state.mode!=="demo") return;
  const symbol=state.closeSymbol;
  state.busy=true; render();
  note("Checking the position and sending the Demo close…","pending");
  const id=state.closeIds[symbol] ||= Array.from(crypto.getRandomValues(new Uint8Array(12)),b=>b.toString(16).padStart(2,"0")).join("");
  try {
    const reply=await api("/api/close",{symbol,request_id:id});
    const [severity,message]=sellFeedback(reply.status);
    note(message,severity);
    if(reply.status==="FILLED"||reply.status==="REJECTED"||reply.status==="EXPIRED") delete state.closeIds[symbol];
  } catch(err){
    note(err.message+(err.uncertain?" Reference: dash-close-"+id:""),err.uncertain?"warning":"error");
  }
  finally {
    try{state.journal=await api("/api/journal");}catch(_err){}
    state.busy=false;render();
  }
});
let remainderQuote=null;
function clearRemainder() {
  remainderQuote=null;
  $("remainder-dialog").returnValue="cancel";
}
async function reviewRemainder(){
  if(state.busy) return;
  state.busy=true;
  note("Checking the smallest combined BTC sell…","pending");
  render();
  try{
    const q=await api("/api/remainder-preview",{symbol:"BTCUSDT"});
    remainderQuote=q;
    $("remainder-info").textContent="Tradebot leftover: "+fmt(q.tracked,12)+" BTC. Add "+
      fmt(q.extra,12)+" BTC from your free Demo balance. Total to sell: "+fmt(q.quantity,12)+
      " BTC (about "+money(q.estimate_usdt)+")."+
      (q.eligible?"":" You don’t have enough free BTC for this sale.");
    $("remainder-send").disabled=!q.eligible;
    $("remainder-dialog").returnValue="cancel";
    $("toast").hidden=true;
    $("remainder-dialog").showModal();
  } catch(err){note(err.message,"error");}
  finally{state.busy=false;render();}
}
$("remainder-dialog").addEventListener("close",async()=>{
  const quote=remainderQuote, verdict=$("remainder-dialog").returnValue;
  clearRemainder();
  if(verdict!=="send"||!quote?.eligible){note("No BTC sale was sent.","info");return;}
  state.busy=true;
  note("Checking and sending the combined BTC Demo sell…","pending");
  const id=Array.from(crypto.getRandomValues(new Uint8Array(12)),b=>b.toString(16).padStart(2,"0")).join("");
  try {
    const outcome=await api("/api/remainder-sell",{symbol:"BTCUSDT",confirmed:true,
      approved_qty:quote.quantity,request_id:id});
    const [severity,message]=sellFeedback(outcome.status);
    note(message,severity);
  } catch(err){note(err.message+(err.uncertain?" Reference: dash-remainder-"+id:""),err.uncertain?"warning":"error");}
  finally{
    try{state.journal=await api("/api/journal");}catch(_err){}
    state.busy=false;render();
  }
});
$("confirm-close").addEventListener("cancel",()=>{$("confirm-close").returnValue="cancel";});
async function watchLoop() {
  if(livePage||currentPage!=="market")return;
  try{
    const feed=await api("/api/watch");
    const live=feed.pairs.filter(p=>p.fresh).length;
    $("watch-status").textContent=feed.connected?live+"/"+feed.pairs.length+" fresh Demo feeds":"Binance Demo feed reconnecting";
    table("watch-rows",["Pair","Bid","Ask","Latest completed hourly candle","Signal"],
      feed.pairs.map(p=>[p.symbol,fmt(p.bid,8),fmt(p.ask,8),
        p.candle_close_ms?new Date(p.candle_close_ms+1).toLocaleString():"—",p.signal]),"Waiting for market data…");
  }catch(_err){$("watch-status").textContent="Market watch temporarily unavailable";}
  setTimeout(watchLoop,1000);
}
if(!livePage){render(); journalLoop(); accountLoop(); sellLimitsLoop(); quoteLoop(); chartLoop(); watchLoop();}
