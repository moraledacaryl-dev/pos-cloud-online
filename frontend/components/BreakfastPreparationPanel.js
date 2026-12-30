'use client';
import {useEffect,useState} from 'react';
import {scopedKdsRequest} from '../lib/api';
const today=()=>new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Manila',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
export default function BreakfastPreparationPanel({station,scopeEnforced=false,allowSecondaryDrinks=false,operator=null}){
 const [day,setDay]=useState(today),[plan,setPlan]=useState(null),[tasks,setTasks]=useState([]),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const request=(path,init={})=>scopedKdsRequest(path,init,operator);
 const tomorrow=new Date(Date.parse(today()+'T00:00:00Z')+86400000).toISOString().slice(0,10);
 async function load(){try{const p=await request('/breakfast/preparation-plan?service_date='+day);setPlan(p);if(p.enabled)setTasks(await request('/breakfast/drink-tasks'));setError('')}catch(e){setError(e.message);if(scopeEnforced&&(e.status===403||e.status===409)){setPlan(null);setTasks([])}}}
 useEffect(()=>{load();const timer=setInterval(load,20000);return()=>clearInterval(timer)},[day]);
 async function update(id,status){setBusy(true);try{await request('/breakfast/drink-tasks/'+id+'/status',{method:'POST',body:JSON.stringify({status})});await load()}catch(e){setError(e.message);if(scopeEnforced&&(e.status===403||e.status===409)){setPlan(null);setTasks([])}}finally{setBusy(false)}}
 if(!plan?.enabled)return null;
 const showFood=plan.food&&(!station||station==='kitchen'||station==='expo'),showDrink=plan.drink&&(!station||station===plan.drink_station||station==='expo'||(allowSecondaryDrinks&&station==='kitchen'));
 if(!showFood&&!showDrink)return null;
 const totals={};for(const p of plan.plans){for(const name of [showFood&&p.meal_name,showDrink&&p.drink_name].filter(Boolean))totals[name]=(totals[name]||0)+1}
 return <section className="section stack"><div className="row wrap"><h2>Breakfast plan</h2><button className={day===today()?'primary':'secondary'} onClick={()=>setDay(today())}>Today</button><button className={day===tomorrow?'primary':'secondary'} onClick={()=>setDay(tomorrow)}>Tomorrow</button><button className="secondary" onClick={load}>Refresh</button></div><p className="muted">Planned only. Make and serve from actual tickets.</p>{error&&<p role="alert">{error}</p>}
 <div className="row wrap">{Object.entries(totals).map(([name,n])=><div className="card" key={name}><strong>{n} × {name}</strong></div>)}</div>{!plan.plans.length&&<p>No pending plans.</p>}
 {plan.plans.map(p=><div className="row wrap" key={p.id}><span>Guest {p.guest_slot}</span>{showFood&&<span>{p.meal_name} {p.note?'· '+p.note:''}</span>}{showDrink&&<span>{p.drink_name}</span>}</div>)}
 {showDrink&&<><h3>Actual breakfast drinks · Today</h3>{!tasks.length&&<p>No drink tickets.</p>}{tasks.map(t=><div key={t.id} className="card row wrap"><strong>{t.drink_name}</strong><span>{t.order_no} · Guest {t.guest_slot}</span><span>{t.status}</span>{t.status!=='served'&&<button disabled={busy} onClick={()=>update(t.id,({queued:'in_progress',in_progress:'ready',ready:'served'})[t.status])}>{{queued:'Start',in_progress:'ready',ready:'Served'}[t.status]}</button>}</div>)}</>}
 </section>
}
