/* R3U Scalper demo engine: the bot's paper mode, running inside the browser.
   Same rules as strategy.py / backtest.py. No API key, no orders, no account.
   It answers the dashboard's /api/* calls itself, so the normal dashboard shows the demo. */
(function(){
"use strict";
const BASECFG = __CONFIG__;
const TFM = {"1m":1,"2m":2,"3m":3,"5m":5,"10m":10,"15m":15,"30m":30};
const NATIVE = ["1m","3m","5m","15m","30m"];
const VOL_WINDOW_MAX = 600;
// Rough PHP prices to start the made-up series. Practice only.
const START_PX = {BTCPHP:5.6e6,ETHPHP:2.1e5,XRPPHP:128,SOLPHP:11500,DOGEPHP:21,ADAPHP:52,LINKPHP:1300,AVAXPHP:2200,BNBPHP:52000,SHIBPHP:0.0014};
const MANILA_MS = 8*3600e3;
const NaN_ = NaN;

/* ---------- settings (remembered in this browser only) ---------- */
const KEY = "r3u_demo_v1";
let SET = {balance:10000, timeframe:"5m", coins:BASECFG.coins.slice(0,6), speed:"10", source:"auto"};
try{ const s = JSON.parse(localStorage.getItem(KEY)||"null"); if(s) SET = Object.assign(SET, s); }catch(e){}
const saveSet = ()=>{ try{ localStorage.setItem(KEY, JSON.stringify(SET)); }catch(e){} };

/* ---------- indicators (port of strategy.py) ---------- */
function ema(v,n){const o=new Array(v.length).fill(NaN_);if(v.length<n)return o;const k=2/(n+1);let p=0;for(let i=0;i<n;i++)p+=v[i];p/=n;o[n-1]=p;for(let i=n;i<v.length;i++){p=v[i]*k+p*(1-k);o[i]=p}return o}
function rsi(c,n){const o=new Array(c.length).fill(NaN_);if(c.length<=n)return o;let g=0,l=0;for(let i=1;i<=n;i++){const d=c[i]-c[i-1];g+=Math.max(d,0);l+=Math.max(-d,0)}let ag=g/n,al=l/n;o[n]=al===0?100:100-100/(1+ag/al);for(let i=n+1;i<c.length;i++){const d=c[i]-c[i-1];ag=(ag*(n-1)+Math.max(d,0))/n;al=(al*(n-1)+Math.max(-d,0))/n;o[i]=al===0?100:100-100/(1+ag/al)}return o}
function boll(c,n,k){const lo=new Array(c.length).fill(NaN_),mid=lo.slice(),up=lo.slice();for(let i=n-1;i<c.length;i++){let m=0;for(let j=i-n+1;j<=i;j++)m+=c[j];m/=n;let s=0;for(let j=i-n+1;j<=i;j++)s+=(c[j]-m)**2;const sd=Math.sqrt(s/n);mid[i]=m;lo[i]=m-k*sd;up[i]=m+k*sd}return [lo,mid,up]}
function macd(c,f,sl,sg){const a=ema(c,f),b=ema(c,sl),line=a.map((x,i)=>Number.isNaN(x)||Number.isNaN(b[i])?NaN_:x-b[i]);const first=line.findIndex(v=>!Number.isNaN(v));const sig=new Array(c.length).fill(NaN_);
  if(first>=0){const part=ema(line.slice(first),sg);for(let i=0;i<part.length;i++)sig[first+i]=part[i]}return [line,sig,line.map((x,i)=>Number.isNaN(x)||Number.isNaN(sig[i])?NaN_:x-sig[i])]}
function avgBefore(v,n){const o=new Array(v.length).fill(NaN_);let run=0;for(let i=0;i<v.length;i++){if(i>=n){o[i]=run/n;run-=v[i-n]}run+=v[i]}return o}
function atr(h,l,c,n){const o=new Array(c.length).fill(NaN_);if(c.length<=n)return o;const tr=[h[0]-l[0]];for(let i=1;i<c.length;i++)tr.push(Math.max(h[i]-l[i],Math.abs(h[i]-c[i-1]),Math.abs(l[i]-c[i-1])));let p=0;for(let i=1;i<=n;i++)p+=tr[i];p/=n;o[n]=p;for(let i=n+1;i<c.length;i++){p=(p*(n-1)+tr[i])/n;o[i]=p}return o}
function indicators(cs,cfg){
  const s=cfg.strategy, I={o:cs.map(x=>x.o),h:cs.map(x=>x.h),l:cs.map(x=>x.l),c:cs.map(x=>x.c),qv:cs.map(x=>x.qv)};
  I.ema_fast=ema(I.c,s.ema_fast); I.ema_slow=ema(I.c,s.ema_slow); I.rsi=rsi(I.c,s.rsi_period);
  [I.bb_lower,I.bb_mid,I.bb_upper]=boll(I.c,s.bb_period,s.bb_std); I.atr=atr(I.h,I.l,I.c,s.atr_period);
  [I.macd,I.macd_signal,I.macd_hist]=macd(I.c,s.macd_fast??12,s.macd_slow??26,s.macd_signal??9); I.vol_avg=avgBefore(I.qv,s.volume_period??20);
  const perDay=Math.max(1,Math.floor(1440/cfg._tf)), win=Math.min(perDay,VOL_WINDOW_MAX), scale=perDay/win;
  I.vol24=new Array(cs.length).fill(NaN_); let run=0;
  for(let i=0;i<cs.length;i++){run+=I.qv[i];if(i>=win)run-=I.qv[i-win];if(i>=win-1)I.vol24[i]=run*scale}
  return I;
}
function warmup(cfg){const s=cfg.strategy,win=Math.min(Math.floor(1440/cfg._tf),VOL_WINDOW_MAX);return Math.max(s.ema_slow+s.trend_slope_bars,s.bb_period,s.atr_period+1,win)+1}
const g6=x=>Number(x).toLocaleString("en-US",{maximumSignificantDigits:6});
const c0=x=>Number(x).toLocaleString("en-US",{maximumFractionDigits:0});
const c2=x=>Number(x).toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:2});
function explain(I,i,cfg){
  const s=cfg.strategy,f=cfg.fees,r=cfg.risk,checks=[];
  const add=(name,ok,detail)=>{checks.push({name,ok:!!ok,detail});return !!ok};
  const vals=[I.ema_slow[i],I.ema_fast[i],I.rsi[i],I.bb_lower[i],I.atr[i],I.vol24[i],I.macd_hist[i],i>0?I.macd_hist[i-1]:NaN_,I.vol_avg[i]];
  if(vals.some(v=>Number.isNaN(v))||i<s.trend_slope_bars){add("Enough history",false,"Not enough candles yet to measure the trend.");return [checks,null]}
  const close=I.c[i];
  const liq=add("Enough trading",I.vol24[i]>=r.min_24h_volume_quote,`About ${c0(I.vol24[i])} traded in 24h (minimum ${c0(r.min_24h_volume_quote)}).`);
  const slope=I.ema_slow[i]-I.ema_slow[i-s.trend_slope_bars], fa=I.ema_fast[i]>I.ema_slow[i];
  const trend=add("Uptrend",close>I.ema_slow[i]&&fa&&slope>0,`Price ${g6(close)} vs slow average ${g6(I.ema_slow[i])}; fast average ${g6(I.ema_fast[i])} ${fa?"above":"below"} slow; slow average ${slope>0?"rising":"falling"}.`);
  const rok=add("Pullback (RSI)",I.rsi[i]<=s.rsi_max,`RSI ${I.rsi[i].toFixed(1)} (needs ${s.rsi_max} or lower).`);
  const band=add("Touched lower band",I.l[i]<=I.bb_lower[i],`Candle low ${g6(I.l[i])} vs lower Bollinger Band ${g6(I.bb_lower[i])}.`);
  let green=true; if(s.require_green_candle) green=add("Buyers stepped in",close>I.o[i],`Candle closed ${close>I.o[i]?"up":"down"} (${g6(I.o[i])} to ${g6(close)}).`);
  let mom=true; if(s.use_macd!==false){const h0=I.macd_hist[i-1],h1=I.macd_hist[i];const f4=x=>(x>=0?"+":"")+Number(x.toPrecision(4));
    mom=add("MACD turning up",h1>h0,`MACD histogram ${f4(h1)} vs ${f4(h0)} one candle before: momentum ${h1>h0?"turning up":"still falling"}.`)}
  const vr=I.vol_avg[i]>0?I.qv[i]/I.vol_avg[i]:0; let vok=true;
  if(s.use_volume!==false){const nv=s.volume_mult??1;vok=add("Volume confirms",vr>=nv,`This candle traded ${c0(I.qv[i])}, ${vr.toFixed(1)}x the average of the last ${s.volume_period??20} candles (needs ${nv}x).`)}
  const a=I.atr[i], entry=close, sl=entry-s.sl_atr*a, tp=entry+s.tp_atr*a, slp=(entry-sl)/entry*100, tpp=(tp-entry)/entry*100;
  const need=Math.max(s.min_tp_pct,f.maker_pct*2*s.min_tp_fee_multiple);
  const rk=add("Stop not too wide",slp<=s.max_sl_pct,`Stop would be ${slp.toFixed(2)}% below entry (max ${s.max_sl_pct}%).`);
  const room=add("Target beats fees",tpp>=need,`Target ${tpp.toFixed(2)}% above entry; fees need at least ${need.toFixed(2)}%.`);
  if(!(liq&&trend&&rok&&band&&green&&mom&&vok&&rk&&room)) return [checks,null];
  const ex=[];if(s.use_macd!==false)ex.push("MACD momentum turning up");if(s.use_volume!==false)ex.push(`volume ${vr.toFixed(1)}x normal`);
  const reason=`Uptrend (price above its ${s.ema_slow}-candle average) with a pullback: RSI ${I.rsi[i].toFixed(1)}, price dipped to the lower Bollinger Band and the candle closed up${ex.length?", with "+ex.join(" and "):""}. Volatility (ATR) ${(a/entry*100).toFixed(2)}% sets the target +${tpp.toFixed(2)}% at ${g6(tp)} and the stop -${slp.toFixed(2)}% at ${g6(sl)}.`;
  return [checks,{entry,tp,sl,atr:a,reason,rsi:I.rsi[i],tp_pct:tpp,sl_pct:slp}];
}
function positionSize(eq,cash,entry,sl,cfg){const r=cfg.risk,share=eq*r.per_trade_pct/100,rpu=(entry-sl)/entry,byRisk=rpu>0?(eq*r.max_risk_per_trade_pct/100)/rpu:0;return Math.max(0,Math.min(share,r.max_trade_quote,byRisk,cash))}
const bars=(cfg,min)=>Math.max(1,Math.round(min/cfg._tf));
const nz=v=>Number.isNaN(v)?null:v;

/* ---------- prices ---------- */
function rng(seed){return function(){seed|=0;seed=seed+0x6D2B79F5|0;let t=Math.imul(seed^seed>>>15,1|seed);t=t+Math.imul(t^t>>>7,61|t)^t;return((t^t>>>14)>>>0)/4294967296}}
function gauss(r){let u=0,v=0;while(!u)u=r();while(!v)v=r();return Math.sqrt(-2*Math.log(u))*Math.cos(2*Math.PI*v)}
function makeSim(sym,tfm,n,t0,seed){
  // Made-up prices: calm and trending stretches, with pullbacks. Not real market data.
  const r=rng(seed), out=[]; let p=START_PX[sym]||100, left=0, mu=0;
  const sig=0.0011*Math.sqrt(tfm), dayValue=(8+r()*40)*1e6;
  for(let k=0;k<n;k++){
    if(left<=0){left=Math.floor((80+r()*500)/Math.sqrt(tfm));const m=r();mu=(m<0.45?0.00011:m<0.7?0:-0.0001)*tfm}
    left--;
    const o=p; let h=o,l=o,x=o;
    for(let j=0;j<4;j++){x*=Math.exp(mu/4+sig/2*gauss(r));h=Math.max(h,x);l=Math.min(l,x)}
    h*=1+Math.abs(gauss(r))*sig*0.3; l*=1-Math.abs(gauss(r))*sig*0.3; p=x;
    out.push({t:t0+k*tfm*60000,o,h,l,c:x,qv:dayValue/(1440/tfm)*(0.5+r())});
  }
  return out;
}
function extendSim(c,sym,tfm,n,seed){const last=c[c.length-1];const more=makeSim(sym,tfm,n+1,last.t,seed);const k=last.c/more[0].o;return more.slice(1).map(x=>({t:x.t,o:x.o*k,h:x.h*k,l:x.l*k,c:x.c*k,qv:x.qv}))}
function aggregate(rows,n){const ms=n*60000,out=[];let cur=null;for(const r of rows){const b=Math.floor(r.t/ms)*ms;if(!cur||cur.t!==b){if(cur)out.push(cur);cur={t:b,o:r.o,h:r.h,l:r.l,c:r.c,qv:r.qv}}else{cur.h=Math.max(cur.h,r.h);cur.l=Math.min(cur.l,r.l);cur.c=r.c;cur.qv+=r.qv}}if(cur)out.push(cur);return out}
async function coinsKlines(sym,tf,limit,endTime){
  let u=`https://api.pro.coins.ph/openapi/quote/v1/klines?symbol=${encodeURIComponent(sym)}&interval=${tf}&limit=${limit}`;
  if(endTime)u+="&endTime="+endTime;
  const ctl=new AbortController(); const to=setTimeout(()=>ctl.abort(),8000);
  try{const r=await ORIG_FETCH(u,{signal:ctl.signal});if(!r.ok)throw new Error("HTTP "+r.status);const j=await r.json();
    return j.map(x=>({t:+x[0],o:+x[1],h:+x[2],l:+x[3],c:+x[4],qv:+x[7]}));}finally{clearTimeout(to)}
}
async function realCandles(sym,tf){
  const n=TFM[tf], now=Date.now();
  let rows;
  if(NATIVE.includes(tf)) rows=await coinsKlines(sym,tf,1000);
  else { rows=[]; let end; for(let k=0;k<3;k++){const pg=await coinsKlines(sym,"1m",1000,end);if(!pg.length)break;rows=pg.concat(rows.filter(r=>r.t>pg[pg.length-1].t));end=pg[0].t-1;if(pg.length<1000)break} rows=aggregate(rows,n); }
  return rows.filter(r=>r.t+n*60000<=now);       // closed candles only
}

/* ---------- the paper bot ---------- */
const ORIG_FETCH = window.fetch.bind(window);
let E=null;      // engine state
function newEngine(){
  const cfg=JSON.parse(JSON.stringify(BASECFG)); cfg.timeframe=SET.timeframe; cfg._tf=TFM[SET.timeframe]; cfg.paper_balance_quote=+SET.balance||10000;
  return {cfg,coins:{},times:[],cursor:0,cash:cfg.paper_balance_quote,start:cfg.paper_balance_quote,pending:{},pos:{},cool:{},
    trades:[],decisions:[],equity:[],day:null,dayStart:cfg.paper_balance_quote,dayPnl:0,halted:null,paused:false,
    source:"sim",sourceNote:"",following:false,ready:false,gen:Date.now(),
    list:(SET.coins.length?SET.coins:BASECFG.coins.slice(0,6)).slice(),autoPick:!!SET.autoPick,suggested:{},dismissed:{},lastScan:0,ranked:[],scanNote:null};
}
function dec(t,symbol,action,reason,price,extra){E.decisions.push(Object.assign({t,symbol,action,price:price??null,reason},extra||{}));if(E.decisions.length>600)E.decisions.splice(0,E.decisions.length-600)}
function rebuildTimes(){const s=new Set();for(const k in E.coins)for(const c of E.coins[k].c)s.add(c.t);E.times=[...s].sort((a,b)=>a-b);for(const k in E.coins){const m=new Map();E.coins[k].c.forEach((c,i)=>m.set(c.t,i));E.coins[k].idx=m}}
function lastPx(sym){const C=E.coins[sym];return C.c[C.cur??0].c}
function equityNow(){let e=E.cash;for(const s in E.pos)e+=E.pos[s].qty*lastPx(s);for(const s in E.pending)e+=E.pending[s].reserved;return e}
const mday=t=>Math.floor((t+MANILA_MS)/86400000);

function exitReason(p,kind,px){const chg=((px/p.entry-1)*100);const sg=(chg>=0?"+":"")+chg.toFixed(2);
  if(kind==="target")return `Price reached the target ${g6(p.tp)} (${sg}% from entry), so the bot took the profit.`;
  if(kind==="stop")return `Price fell to the stop ${g6(p.sl)}; the bot sold at ${g6(px)} (${sg}%) to keep the loss small.`;
  return `The trade went nowhere for ${E.cfg.strategy.max_hold_minutes} minutes (no target, no stop), so the bot sold at ${g6(px)} (${sg}%) to free the money.`}
function closeTrade(sym,p,px,kind,t,feeRate){
  const gross=p.qty*px,f=gross*feeRate; E.cash+=gross-f; const pnl=gross-f-p.cost; E.dayPnl+=pnl; delete E.pos[sym];
  const why=exitReason(p,kind,px);
  E.trades.push({symbol:sym,mode:"paper",entry_time:p.opened,exit_time:t,entry:p.entry,exit:px,qty:p.qty,tp:p.tp,sl:p.sl,cost:p.cost,pnl,pnl_pct:pnl/p.cost*100,fees:p.fee+f,exit_kind:kind,entry_reason:p.reason,exit_reason:why});
  if(pnl<0)E.cool[sym]=t+E.cfg.risk.cooldown_minutes_after_loss*60000;
  dec(t,sym,"SELL",`${why} Result ${(pnl>=0?"+":"")+c2(pnl)} after ${c2(p.fee+f)} fees.`,px,{pnl,kind});
}
function step(){
  const cfg=E.cfg,r=cfg.risk,s=cfg.strategy,fee=cfg.fees, maker=fee.maker_pct/100,taker=fee.taker_pct/100,slip=fee.stop_slippage_pct/100;
  const t=E.times[E.cursor]; if(t==null)return false;
  const d=mday(t); if(d!==E.day){E.day=d;E.dayStart=equityNow();E.dayPnl=0;if(E.halted&&!E.paused)E.halted=null}
  const tfms=cfg._tf*60000, closeT=t+tfms;      // decisions happen when the candle closes
  const timeout=bars(cfg,s.entry_timeout_minutes), maxHold=bars(cfg,s.max_hold_minutes), wu=warmup(cfg);
  let halted=null;
  if(E.paused)halted="You paused new trades.";
  else if(E.dayStart&&E.dayPnl<=-E.dayStart*r.daily_loss_limit_pct/100)halted=`Daily loss limit reached (${c2(E.dayPnl)}, limit ${r.daily_loss_limit_pct}%). No new trades until tomorrow (Manila time).`;
  if(halted&&halted!==E.halted)dec(closeT,"-","PAUSE",halted); E.halted=halted;
  for(const sym of Object.keys(E.coins)){
    const C=E.coins[sym], i=C.idx.get(t); if(i==null)continue; C.cur=i; const k=C.c[i];
    if(E.pending[sym]){const o=E.pending[sym];o.age++;
      if(k.l<o.price){const f=o.reserved*maker;E.cash-=f;const qty=o.reserved/o.price;delete E.pending[sym];
        const p=E.pos[sym]={qty,entry:o.price,tp:o.tp,sl:o.sl,opened:closeT,cost:o.reserved+f,fee:f,reason:o.reason,held:0};
        dec(closeT,sym,"BOUGHT",`Buy filled: ${g6(qty)} at ${g6(o.price)}. Target sell at ${g6(o.tp)} (+${((o.tp/o.price-1)*100).toFixed(2)}%), stop at ${g6(o.sl)} (${((o.sl/o.price-1)*100).toFixed(2)}%).`,o.price,{tp:o.tp,sl:o.sl});
        if(k.l<=o.sl)closeTrade(sym,p,o.sl*(1-slip),"stop",closeT,taker);
        continue;}
      if(o.age>=timeout){E.cash+=o.reserved;delete E.pending[sym];
        dec(closeT,sym,"CANCEL",`Nobody sold at ${g6(o.price)} or lower within ${s.entry_timeout_minutes} minutes, so the buy order was cancelled. The bot does not chase the price.`,o.price)}}
    if(E.pos[sym]){const p=E.pos[sym];p.held++;
      if(k.l<=p.sl)closeTrade(sym,p,Math.min(p.sl,k.o)*(1-slip),"stop",closeT,taker);
      else if(k.h>p.tp)closeTrade(sym,p,p.tp,"target",closeT,maker);
      else if(p.held>=maxHold)closeTrade(sym,p,k.c*(1-slip),"time",closeT,taker);
      continue;}
    if(i<wu||E.pending[sym]||!E.list.includes(sym))continue;
    const [checks,sig]=explain(C.I,i,cfg); if(!sig)continue;
    const votes=checks.map(c=>({name:c.name,ok:c.ok,detail:c.detail}));
    const skip=why=>dec(closeT,sym,"SKIP",`Setup found, but ${why}`,sig.entry,{setup:sig.reason,votes:votes.concat({name:"Risk rules",ok:false,detail:why[0].toUpperCase()+why.slice(1)})});
    if(halted){skip(halted[0].toLowerCase()+halted.slice(1));continue}
    if((E.cool[sym]||0)>closeT){skip("this coin is cooling down after a loss.");continue}
    if(Object.keys(E.pos).length+Object.keys(E.pending).length>=r.max_open_trades){skip(`the bot already has ${r.max_open_trades} trades open (your limit).`);continue}
    const amt=positionSize(equityNow(),E.cash,sig.entry,sig.sl,cfg);
    if(amt<100){skip(`the order would be too small (${c2(amt)} PHP).`);continue}
    E.cash-=amt; const qty=amt/sig.entry;
    const reason=`${sig.reason} Limit buy ${g6(qty)} at ${g6(sig.entry)} (about ${c2(amt)} PHP, at the best bid or lower).`;
    E.pending[sym]={price:sig.entry,qty,tp:sig.tp,sl:sig.sl,placed:closeT,reserved:amt,reason,age:0};
    dec(closeT,sym,"BUY ORDER",reason,sig.entry,{tp:sig.tp,sl:sig.sl,votes:votes.concat({name:"Risk rules",ok:true,detail:`${Object.keys(E.pos).length+Object.keys(E.pending).length-1} of ${r.max_open_trades} trades open before this one, daily loss limit not reached.`})});
  }
  if(SC.enabled&&closeT-(E.lastScan||0)>=SC.every_minutes*60000)runScan(closeT);
  E.equity.push({t:closeT,equity:equityNow(),cash:E.cash}); if(E.equity.length>4000)E.equity.splice(0,E.equity.length-4000);
  E.cursor++; return true;
}

/* ---------- coin scanner (port of scanner.py) ---------- */
const SC=Object.assign({enabled:true,every_minutes:30,candidates:15,min_trades_24h:300,min_score:60,suggest_top:3,auto_pick:false,swap_margin:10,max_swaps_per_scan:1,dismiss_hours:24},BASECFG.scanner||{});
const clamp=(x,a=0,b=1)=>Math.max(a,Math.min(b,x));
async function bookSpread(sym){const ctl=new AbortController();const to=setTimeout(()=>ctl.abort(),6000);
  try{const r=await ORIG_FETCH(`https://api.pro.coins.ph/openapi/quote/v1/ticker/bookTicker?symbol=${encodeURIComponent(sym)}`,{signal:ctl.signal});const j=await r.json();const b=+j.bidPrice,a=+j.askPrice;return b>0&&a>=b?(a-b)/b*100:null}finally{clearTimeout(to)}}
function scoreRow(sym,st,I,i){
  const cfg=E.cfg,r=cfg.risk,s=cfg.strategy,f=cfg.fees;
  const row={symbol:sym,score:0,ok:false,verdict:"unknown",tags:[],vol24:st.vol24,trades24:st.trades24,change24:st.change24,spread:st.spread,price:st.last,rsi:null,atr_pct:null,parts:{}};
  let why=null;
  if(st.vol24<r.min_24h_volume_quote)why=`only ${c0(st.vol24)} traded in 24h (minimum ${c0(r.min_24h_volume_quote)})`;
  else if(st.trades24!=null&&st.trades24<SC.min_trades_24h)why=`only ${c0(st.trades24)} trades in 24h (minimum ${c0(SC.min_trades_24h)})`;
  else if(st.spread!=null&&st.spread>r.max_spread_pct)why=`buy/sell gap ${st.spread.toFixed(2)}% (limit ${r.max_spread_pct}%)`;
  else if(i<s.trend_slope_bars||[I.ema_slow[i],I.rsi[i],I.atr[i]].some(Number.isNaN))why="not enough price history yet";
  if(why){row.reason="Skipped: "+why+".";row.tags=[/trade/.test(why)?"too thin":"skipped"];return row}
  const close=I.c[i],slow=I.ema_slow[i],fast=I.ema_fast[i],slope=slow-I.ema_slow[i-s.trend_slope_bars],rs=I.rsi[i],ap=I.atr[i]/close*100,ch=st.change24||0,tr=st.trades24,spread=st.spread??0;
  let liq=st.vol24>0?15*clamp(Math.log10(st.vol24/r.min_24h_volume_quote)/Math.log10(50)):0; liq+=tr?10*clamp(Math.log10(tr/SC.min_trades_24h)/Math.log10(20)):5;
  const above=close>slow,stacked=fast>slow,rising=slope>0,trend=10*above+10*stacked+10*rising;
  let mom=ch>0&&ch<=10?10*clamp(ch/3):ch>10?6:0; mom+=rs>=45&&rs<=65?10:rs>=35&&rs<=72?5:0;
  const need=Math.max(s.min_tp_pct,f.maker_pct*2*s.min_tp_fee_multiple),ratio=ap*s.tp_atr/need,wild=ap*s.sl_atr>s.max_sl_pct;
  const room=wild?0:15*clamp(ratio),spr=10*clamp(1-spread/r.max_spread_pct),total=Math.round(liq+trend+mom+room+spr);
  const verdict=trend>=20&&ch>0?"bullish":trend===0||(!above&&ch<0)?"bearish":"mixed", tags=[verdict];
  if(st.vol24>=10*r.min_24h_volume_quote)tags.push("high volume"); if(tr&&tr>=5*SC.min_trades_24h)tags.push("busy");
  if(st.spread!=null&&st.spread<=r.max_spread_pct/3)tags.push("tight spread"); if(ratio>=1&&!wild)tags.push("moves enough"); if(wild)tags.push("too wild"); if(ch>10||rs>72)tags.push("overheated");
  const reason=`${verdict[0].toUpperCase()+verdict.slice(1)}: price is ${above?"above":"below"} its ${s.ema_slow}-candle average, which is ${rising?"rising":"falling"}; ${(ch>=0?"+":"")+ch.toFixed(1)}% in 24h, RSI ${rs.toFixed(0)}. ${c0(st.vol24)} traded${tr?` in ${c0(tr)} trades`:""} in 24h${st.spread!=null?`, buy/sell gap ${st.spread.toFixed(2)}%`:""}. Moves about ${ap.toFixed(2)}% per candle, ${wild?"too jumpy for the stop-loss limit.":ratio>=1?"enough for a target that beats fees.":"a bit small for a target that beats fees."}`;
  Object.assign(row,{score:total,ok:!wild,verdict,tags,reason:wild?"Not suggested: "+reason:reason,rsi:+rs.toFixed(1),atr_pct:+ap.toFixed(3),
    parts:{liquidity:Math.round(liq),trend,momentum:Math.round(mom),room:Math.round(room),spread:Math.round(spr)}});
  return row;
}
function suggestionsNow(t){const out=[];for(const r of E.ranked){if(out.length>=SC.suggest_top)break;if(r.ok&&r.score>=SC.min_score&&!E.list.includes(r.symbol)&&(E.dismissed[r.symbol]||0)<=t)out.push(r)}return out}
function runScan(t){
  E.lastScan=t; const cfg=E.cfg, perDay=Math.max(1,Math.floor(1440/cfg._tf)), rows=[];
  for(const sym in E.coins){const C=E.coins[sym],i=C.idx.get(E.times[Math.min(E.cursor,E.times.length-1)])??C.cur??0,I=C.I;
    const v=I.vol24[i]; const st={vol24:Number.isNaN(v)?0:v,trades24:C.tradeSize&&!Number.isNaN(v)?Math.round(v/C.tradeSize):null,
      change24:i>=perDay?(I.c[i]/I.c[i-perDay]-1)*100:null,last:I.c[i],spread:C.spread??null};
    rows.push(scoreRow(sym,st,I,i))}
  E.ranked=rows.sort((a,b)=>b.score-a.score||b.vol24-a.vol24);
  const sugg=suggestionsNow(t);
  for(const r of sugg)if(!E.suggested[r.symbol]){E.suggested[r.symbol]=t;
    dec(t,r.symbol,"SUGGEST",`Scanner suggests ${r.symbol} (${r.score}/100). ${r.reason}`+(E.autoPick?"":" Add it on the Scanner tab, or tick auto-pick to let the bot swap coins by itself."))}
  for(const s in E.suggested)if(!sugg.find(r=>r.symbol===s))delete E.suggested[s];
  let note=null;
  if(E.autoPick&&sugg.length){
    const by={};E.ranked.forEach(r=>by[r.symbol]=r); const sc=x=>by[x]&&by[x].ok?by[x].score:0;
    const busy=new Set([...Object.keys(E.pos),...Object.keys(E.pending)]), weak=E.list.slice().sort((a,b)=>sc(a)-sc(b)); let swaps=0; const used=new Set();
    for(const cand of sugg){if(swaps>=SC.max_swaps_per_scan)break;
      const out=weak.find(w=>!busy.has(w)&&!used.has(w));
      if(!out){note=`Auto-pick wanted to add ${cand.symbol}, but every coin it could replace has an open trade. It tries again after those trades close.`;break}
      if(cand.score-sc(out)<SC.swap_margin)break;
      used.add(out); swaps++; E.list=E.list.map(c=>c===out?cand.symbol:c); delete E.suggested[cand.symbol];
      const o=by[out]; dec(t,cand.symbol,"SWAP",`Auto-pick swapped ${out} out and ${cand.symbol} in. ${cand.symbol} scored ${cand.score}/100: ${cand.reason} ${o?`${out} scored ${o.score}/100 (${o.reason})`:`${out} could not be scored right now`} It was the weakest coin in your list with no open trade.`)}
    if(swaps){SET.coins=E.list.slice();saveSet();if(window.R3U_PAINT_COINS)window.R3U_PAINT_COINS()}
    if(note&&note!==E.lastNote)dec(t,"-","NOTE",note); E.lastNote=note;
  }
  E.scanNote=note;
}
function scanAct(b){
  if(!E||!E.ready)return {error:"The demo is still loading."};
  const t=E.times[Math.min(E.cursor,E.times.length-1)]||Date.now(), sym=String(b.symbol||"");
  if(b.action==="auto_pick"){E.autoPick=!!b.value;SET.autoPick=E.autoPick;saveSet();
    dec(t,"-","NOTE",E.autoPick?"You ticked auto-pick: the bot now swaps the weakest coin in your list for its top suggestion by itself, and never drops a coin with an open trade.":"You unticked auto-pick: the bot only suggests coins and waits for you to add them.");
    if(E.autoPick)E.lastScan=0;}
  else if(b.action==="add"&&E.coins[sym]&&!E.list.includes(sym)){E.list.push(sym);delete E.suggested[sym];
    dec(t,sym,"LIST",`You added ${sym}. The bot watches it for setups from the next candle, inside your usual budget and limits.`)}
  else if(b.action==="remove"&&E.list.includes(sym)&&E.list.length>1){E.list=E.list.filter(c=>c!==sym);
    dec(t,sym,"LIST",`You removed ${sym} from the list. `+(E.pos[sym]||E.pending[sym]?"Its open trade keeps its target and stop until it closes.":"No new trades in it."))}
  else if(b.action==="dismiss"){E.dismissed[sym]=t+SC.dismiss_hours*3600e3;delete E.suggested[sym]}
  else return {error:"Nothing to change."};
  SET.coins=E.list.slice();saveSet();if(window.R3U_PAINT_COINS)window.R3U_PAINT_COINS();
  return {queued:b};
}
function scannerView(){
  if(!E.lastScan)return null; const t=E.times[Math.min(E.cursor,E.times.length-1)];
  return {updated:Date.now(),timeframe:E.cfg.timeframe,quote:"PHP",coins:E.list.slice(),open:[...Object.keys(E.pos),...Object.keys(E.pending)],auto_pick:E.autoPick,
    every_minutes:SC.every_minutes,next_scan:null,min_score:SC.min_score,swap_margin:SC.swap_margin,
    suggestions:suggestionsNow(t).map(r=>Object.assign({},r,{since:E.suggested[r.symbol]||t})),ranked:E.ranked,note:E.scanNote,scanned:E.ranked.length,universe:Object.keys(E.coins).length};
}

/* ---------- what the dashboard reads ---------- */
function snapshot(sym){
  const C=E.coins[sym],i=C.cur??0,I=C.I,[checks,sig]=explain(I,i,E.cfg),lo=Math.max(0,i-149),sl=a=>a.slice(lo,i+1).map(nz);
  return {t:C.c[i].t,price:I.c[i],rsi:nz(I.rsi[i]),ema_fast:nz(I.ema_fast[i]),ema_slow:nz(I.ema_slow[i]),bb_lower:nz(I.bb_lower[i]),bb_mid:nz(I.bb_mid[i]),
    atr:nz(I.atr[i]),vol24:nz(I.vol24[i]),checks,passed:checks.filter(c=>c.ok).length,total:checks.length,signal:sig,
    candles:C.c.slice(lo,i+1).map(c=>[c.t,c.o,c.h,c.l,c.c]),ema_fast_line:sl(I.ema_fast),ema_slow_line:sl(I.ema_slow),bb_lower_line:sl(I.bb_lower),bb_mid_line:sl(I.bb_mid),
    bb_upper_line:sl(I.bb_upper),rsi_line:sl(I.rsi),macd_line:sl(I.macd),macd_signal_line:sl(I.macd_signal),macd_hist_line:sl(I.macd_hist),vol_line:sl(I.qv),vol_avg_line:sl(I.vol_avg),
    macd_hist:nz(I.macd_hist[i]),vol_ratio:I.vol_avg[i]>0?+(I.qv[i]/I.vol_avg[i]).toFixed(2):null,
    bid:I.c[i],ask:I.c[i],spread_pct:C.spread??null,
    state:E.pos[sym]?(E.list.includes(sym)?"in trade":"leaving list (trade still open)"):E.pending[sym]?"order waiting":!E.list.includes(sym)?"not in your list":sig?"ready":"watching"};
}
function apiAll(){
  if(!E||!E.ready)return {status:null,signals:null,trades:[],decisions:[],equity:[],backtests:[],paused_by_you:false};
  const cfg=E.cfg, coins={}; for(const s in E.coins)if(E.list.includes(s)||E.pos[s]||E.pending[s])coins[s]=snapshot(s);
  const positions={}; for(const s in E.pos){const p=E.pos[s],px=lastPx(s);positions[s]=Object.assign({},p,{price:px,upnl:p.qty*px-p.cost})}
  const eq=equityNow(), EQ=E.equity, step=Math.max(1,Math.ceil(EQ.length/1500));
  return {status:{updated:Date.now(),mode:"paper",timeframe:cfg.timeframe,quote:"PHP",coins:E.list.slice(),auto_pick:E.autoPick,equity:eq,cash:E.cash,
      day:"",day_pnl:E.dayPnl,day_start_equity:E.dayStart,halted_reason:E.halted,start_balance:E.start,positions,pending:E.pending,
      risk:cfg.risk,strategy:cfg.strategy,fees:cfg.fees,paused_by_you:E.paused},
    signals:{updated:Date.now(),timeframe:cfg.timeframe,coins},trades:E.trades.slice(-1000),decisions:E.decisions.slice(-400),
    equity:EQ.filter((_,i)=>i%step===0||i===EQ.length-1),backtests:[],paused_by_you:E.paused,scanner:scannerView()};
}
const J=(o,st=200)=>new Response(JSON.stringify(o),{status:st,headers:{"Content-Type":"application/json"}});
window.fetch=function(u,opt){
  const url=String(u&&u.url||u), m=url.match(/\/api\/(\w+)/);
  if(!m||/^https?:\/\/(?!127\.0\.0\.1|localhost)/.test(url)&&!url.startsWith(location.origin))return ORIG_FETCH(u,opt);
  const p=m[1];
  if(p==="hello")return Promise.resolve(J({ok:true,needs_pin:false}));
  if(p==="all")return Promise.resolve(J(apiAll()));
  if(p==="pause"){if(E){E.paused=true}return Promise.resolve(J({paused:true}))}
  if(p==="resume"){if(E){E.paused=false;E.halted=null}return Promise.resolve(J({paused:false}))}
  if(p==="backtest")return Promise.resolve(J(null));
  if(p==="chart"){const sym=(url.match(/symbol=([A-Z0-9]+)/)||[])[1];return Promise.resolve(E&&E.ready&&E.coins[sym]?J(snapshot(sym)):J({error:"no chart for this coin yet"},404))}
  if(p==="timeframe"){let b={};try{b=JSON.parse(opt&&opt.body||"{}")}catch(e){}
    if(!TFM[b.timeframe])return Promise.resolve(J({error:"Pick 1, 2, 3, 5, 10, 15 or 30 minutes."},400));
    SET.timeframe=b.timeframe;saveSet();const sel=document.getElementById("dmtf");if(sel)sel.value=b.timeframe;
    setTimeout(()=>setup(),0);
    return Promise.resolve(J({requested:b.timeframe,note:`Switching the demo to ${b.timeframe} candles. It reloads prices and starts a fresh practice run with your pretend balance. On your PC, the real bot keeps open trades with their target and stop-loss.`}))}
  if(p==="scanner"){let b={};try{b=JSON.parse(opt&&opt.body||"{}")}catch(e){}return Promise.resolve(J(scanAct(b)))}
  return Promise.resolve(J({error:"not in demo"},404));
};
window.confirm=()=>true;        // the page's own confirm box doesn't work inside some viewers

/* ---------- running ---------- */
const SPEEDS={"0":0,"1":1,"10":10,"60":60,"max":400};   // candles per second
let acc=0,lastTick=performance.now(),lastDraw=0,busy=false;
async function setup(){
  busy=true; E=newEngine(); const cfg=E.cfg, tfm=cfg._tf, wu=warmup(cfg), syms=BASECFG.coins.slice();   // whole market for the scanner; trades only E.list
  ui.status("Loading prices…");
  let real=false;
  if(SET.source!=="sim"){
    try{const got=await Promise.all(syms.map(s=>realCandles(s,SET.timeframe).then(c=>[s,c])));
      const ok=got.filter(([,c])=>c.length>wu+20);
      if(ok.length){real=true;for(const [s,c] of ok)E.coins[s]={c,I:indicators(c,cfg)};
        await Promise.all(Object.keys(E.coins).map(s=>bookSpread(s).then(v=>{E.coins[s].spread=v}).catch(()=>{})));
        E.list=E.list.filter(s=>E.coins[s]); if(!E.list.length)E.list=Object.keys(E.coins).slice(0,6);
        const miss=got.filter(([,c])=>c.length<=wu+20).map(([s])=>s);
        E.sourceNote=miss.length?` (${miss.join(", ")}: not enough Coins.ph history, left out)`:""}
    }catch(e){real=false}
  }
  if(!real){
    // history starts 30 days back, so the replay stays in the past for a long while
    const n=wu+Math.max(600,Math.round(2*1440/tfm)), back=(wu+Math.round(30*1440/tfm))*tfm*60000, t0=Math.floor((Date.now()-back)/(tfm*60000))*tfm*60000;
    syms.forEach((s,j)=>{const c=makeSim(s,tfm,n,t0,1234+j*97+tfm);const r=rng(99+j);E.coins[s]={c,I:indicators(c,cfg),seed:1234+j*97+tfm,spread:+(0.03+r()*0.15).toFixed(3),tradeSize:3000+r()*9000}});
    E.source="sim"; E.sourceNote="";
  } else E.source="coins";
  rebuildTimes();
  // skip the warm-up candles: no trade is possible before the averages exist
  const first=Object.values(E.coins)[0]; E.cursor=Math.max(0,E.times.indexOf(first.c[Math.min(wu,first.c.length-1)].t)-1);
  for(const s in E.coins){const C=E.coins[s];C.cur=Math.max(0,(C.idx.get(E.times[E.cursor])??wu)-0)}
  E.equity.push({t:E.times[E.cursor],equity:E.start,cash:E.start});
  dec(E.times[E.cursor],"-","START",`Demo started with ${c2(E.start)} PHP of pretend money on ${cfg.timeframe} candles, trading ${E.list.length} coins and scanning ${Object.keys(E.coins).length}. `+
    (E.source==="coins"?"Prices are real Coins.ph candles, replayed fast, then followed live.":"Prices are made up for practice, because this page can't reach Coins.ph."));
  E.ready=true; busy=false; ui.refresh(); if(window.load)window.load();
}
async function follow(){            // real prices: fetch the newest closed candles
  if(E.following)return; E.following=true;
  try{for(const s in E.coins){const C=E.coins[s];const nw=await realCandles(s,E.cfg.timeframe);const lastT=C.c[C.c.length-1].t;
      const add=nw.filter(x=>x.t>lastT); if(add.length){C.c.push(...add);C.I=indicators(C.c,E.cfg)}}
    rebuildTimes();}catch(e){}
  E.following=false; E.nextFollow=Date.now()+20000;
}
function tick(){
  const now=performance.now(), dt=Math.min(1,(now-lastTick)/1000); lastTick=now;
  if(!E||!E.ready||busy)return;
  acc+=dt*(SPEEDS[SET.speed]||0); let n=Math.floor(acc); acc-=n; let did=0;
  while(n-->0){
    if(E.cursor>=E.times.length){
      if(E.source==="sim"){for(const s in E.coins){const C=E.coins[s];C.c.push(...extendSim(C.c,s,E.cfg._tf,500,(C.seed+=1)));C.I=indicators(C.c,E.cfg)}rebuildTimes();}
      else { if(!E.following&&Date.now()>(E.nextFollow||0))follow(); break; }
    }
    if(step())did++; else break;
  }
  if(did&&now-lastDraw>700){lastDraw=now;ui.refresh();if(window.load)window.load()}
  else if(now-lastDraw>3000){lastDraw=now;ui.refresh()}
}
setInterval(tick,100);

/* ---------- control bar ---------- */
const ui={
  status(msg){const el=document.getElementById("dmsrc");if(el)el.textContent=msg},
  refresh(){
    if(!E)return; const t=E.times[Math.min(E.cursor,E.times.length-1)];
    const live=E.source==="coins"&&E.cursor>=E.times.length;
    this.status(E.source==="coins"?(live?"Real Coins.ph prices · following live, new candle every "+E.cfg.timeframe:"Real Coins.ph prices · replaying the last few days fast")+E.sourceNote
      :"Made-up practice prices (this page can't reach Coins.ph from here)");
    const c=document.getElementById("dmclock"); if(c&&t)c.textContent=(live?"Live · ":"Replay time · ")+new Date(t).toLocaleString(undefined,{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});
  }
};
function buildBar(){
  const css=`.demo{max-width:1440px;margin:12px auto 0;padding:0 24px}.demo .dbox{display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center;padding:14px 16px;border-radius:16px;background:var(--panel);border:1px solid var(--line);backdrop-filter:blur(14px)}
  .demo label{font-size:12px;color:var(--muted);display:flex;flex-direction:column;gap:4px}.demo input,.demo select{font:inherit;font-size:16px;color:var(--text);background:var(--panel2);border:1px solid var(--line2);border-radius:10px;padding:8px 10px;min-height:40px}
  .demo input{width:130px}.seg{display:inline-flex;background:var(--panel2);border:1px solid var(--line);border-radius:12px;padding:3px}.seg button{all:unset;cursor:pointer;padding:8px 12px;border-radius:9px;color:var(--muted);font-weight:600;font-size:13px;min-height:24px}
  .seg button.on{background:rgba(var(--ov),.1);color:var(--text)}.seg button.lock{opacity:.55}.seg button:focus-visible,.demo .go:focus-visible{outline:2px solid var(--cyan)}
  .demo .go{all:unset;cursor:pointer;padding:10px 16px;border-radius:12px;background:linear-gradient(135deg,var(--cyan),#6a8bff);color:#061018;font-weight:700;font-size:13px}
  .demo .coinsel{display:flex;flex-wrap:wrap;gap:6px}.demo .coinsel button{all:unset;cursor:pointer;font-size:12px;padding:6px 10px;border-radius:999px;border:1px solid var(--line2);color:var(--muted)}.demo .coinsel button.on{color:var(--text);background:rgba(70,230,200,.12);border-color:rgba(70,230,200,.4)}
  .demo .note{flex-basis:100%;font-size:12.5px;color:var(--muted);line-height:1.5}.demo .note b{color:var(--text)}#dmlive{display:none;flex-basis:100%;font-size:13px;padding:10px 12px;border-radius:12px;background:rgba(255,184,77,.1);border:1px solid rgba(255,184,77,.35);color:var(--text)}
  @media(max-width:760px){.demo{padding:0 12px}.demo input{width:110px}}`;
  const st=document.createElement("style");st.textContent=css;document.head.appendChild(st);
  const wrap=document.createElement("div");wrap.className="demo";
  wrap.innerHTML=`<div class="dbox">
    <div class="seg" role="group" aria-label="Trading mode"><button class="on" id="dmdemo" aria-pressed="true">Demo</button><button class="lock" id="dmlivebtn" aria-pressed="false">Actual trade 🔒</button></div>
    <label>Pretend balance (PHP)<input id="dmbal" type="number" min="500" step="500" inputmode="numeric"></label>
    <label>Candles<select id="dmtf">${Object.keys(TFM).map(k=>`<option>${k}</option>`).join("")}</select></label>
    <label>Prices<select id="dmsrcsel"><option value="auto">Coins.ph if reachable</option><option value="sim">Made-up practice prices</option></select></label>
    <div class="seg" role="group" aria-label="Speed" id="dmspeed">${[["0","⏸"],["1","1×"],["10","10×"],["60","60×"],["max","Max"]].map(([k,l])=>`<button data-s="${k}" aria-label="${k==="0"?"Pause replay":"Speed "+l}">${l}</button>`).join("")}</div>
    <button class="go" id="dmreset">Apply and start over</button>
    <div class="coinsel" id="dmcoins">${BASECFG.coins.map(c=>`<button data-c="${c}">${c.replace("PHP","")}</button>`).join("")}</div>
    <div id="dmlive"><b>Actual trading is locked here.</b> Real orders only come from the bot on your own PC, after you put your Coins.ph key in its .env file and type LIVE to confirm. This page never sees a key and never places an order.</div>
    <div class="note"><b>Demo mode:</b> pretend money, no account, no API key, no orders. Same rules as the real bot. <span id="dmsrc"></span> · <span id="dmclock"></span></div>
  </div>`;
  const hdr=document.querySelector("header"); hdr.parentNode.insertBefore(wrap,hdr.nextSibling);
  const $=id=>document.getElementById(id);
  $("dmbal").value=SET.balance; $("dmtf").value=SET.timeframe; $("dmsrcsel").value=SET.source;
  const paintSpeed=()=>[...$("dmspeed").children].forEach(b=>b.classList.toggle("on",b.dataset.s===SET.speed));
  const paintCoins=()=>[...$("dmcoins").children].forEach(b=>b.classList.toggle("on",SET.coins.includes(b.dataset.c)));
  paintSpeed(); paintCoins();
  $("dmspeed").onclick=e=>{const s=e.target.dataset.s;if(s==null)return;SET.speed=s;saveSet();paintSpeed()};
  $("dmcoins").onclick=e=>{const c=e.target.dataset.c;if(!c)return;scanAct({action:SET.coins.includes(c)?"remove":"add",symbol:c});paintCoins();if(window.load)window.load()};
  window.R3U_PAINT_COINS=paintCoins;
  $("dmlivebtn").onclick=()=>{const b=$("dmlive");b.style.display=b.style.display==="block"?"none":"block"};
  $("dmreset").onclick=()=>{SET.balance=Math.max(500,+$("dmbal").value||10000);SET.timeframe=$("dmtf").value;SET.source=$("dmsrcsel").value;saveSet();setup()};
  document.title="R3U Scalper · Demo";
}
window.R3U_DEMO_START=function(){buildBar();setup()};
})();
