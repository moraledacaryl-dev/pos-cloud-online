'use client';

import {useEffect,useRef,useState} from 'react';
import {logoutSession,request} from '../../lib/api';
import {money,printReceipt} from '../../lib/receipt';
import {useCurrentUser} from '../../lib/useCurrentUser';

const LABELS={cash:'Cash',gcash:'GCash',card:'Card',bank_transfer:'Bank transfer'};

function Workspace({user}){
  const key='after-hours.pending.v1.'+user.id;
  const [menu,setMenu]=useState(null),[cart,setCart]=useState({}),[pending,setPending]=useState(null),[order,setOrder]=useState(null);
  const [tender,setTender]=useState(''),[received,setReceived]=useState(''),[reference,setReference]=useState('');
  const [query,setQuery]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [status,setStatus]=useState('Loading');const working=useRef(false);
  function persist(value){sessionStorage.setItem(key,JSON.stringify(value));}
  async function load(){
    setStatus('Loading');
    try{
      const next=await request('/after-hours/menu');setMenu(next);setTender(next.tenders[0]||'');
      const saved=JSON.parse(sessionStorage.getItem(key)||'null');
      if(saved?.order_id){const row=await request('/after-hours/orders/'+saved.order_id);setOrder(row);setReceived(String(row.total_amount));}
      else if(saved?.pending)setPending(saved.pending);
      setStatus('Ready');
    }catch(e){setMenu(null);setStatus(e.status===403?'Access restricted':'Unavailable');setError(e.message||'Ask the owner to check the shift.');}
  }
  useEffect(()=>{void load();},[]);
  function quantity(id,delta){setCart(prev=>({...prev,[id]:Math.min(100,Math.max(0,(prev[id]||0)+delta))}));}
  async function create(){
    if(working.current||!menu)return;
    working.current=true;setBusy(true);setError('');
    try{
      const body=pending||{client_request_id:crypto.randomUUID(),lines:Object.entries(cart).filter(([,q])=>q>0).map(([id,q])=>({catalog_item_id:Number(id),quantity:q}))};
      if(!body.lines.length)return;
      persist({pending:body});setPending(body);
      const row=await request('/after-hours/orders',{method:'POST',body:JSON.stringify(body)});
      persist({order_id:row.id});setOrder(row);setPending(null);setReceived(String(row.total_amount));
    }catch(e){setError((e.message||'Sale could not be saved.')+' Retry the same saved request; do not start another sale.');}
    finally{working.current=false;setBusy(false);}
  }
  async function pay(){
    if(working.current||!order||!tender)return;
    working.current=true;setBusy(true);setError('');
    try{
      const row=await request('/after-hours/orders/'+order.id+'/pay',{method:'POST',body:JSON.stringify({tender,amount_received:received,reference:reference.trim()||null})});
      setOrder(row);
    }catch(e){
      const latest=await request('/after-hours/orders/'+order.id).catch(()=>null);
      if(latest?.status==='paid')setOrder(latest);
      else setError((e.message||'Payment could not be saved.')+' Check the same order before retrying.');
    }finally{working.current=false;setBusy(false);}
  }
  function reset(){if(order?.status!=='paid')return;sessionStorage.removeItem(key);setOrder(null);setPending(null);setCart({});setReference('');setReceived('');setError('');void load();}
  return <div className="stack">
    <section className="section"><h1>After-hours sales</h1><p className="muted">{menu?menu.register+' · '+menu.shift:'Named shift only'}</p>
      <p role="status">{status}</p>{error&&<p role="alert" className="error-text">{error}</p>}
      {!menu&&<button className="secondary" onClick={load}>Retry connection</button>}
    </section>
    {menu&&order?<section className="section stack"><h2>{order.status==='paid'?'Sale complete':'Review and pay'}</h2><p>{order.order_no}</p>
      {order.lines.map(line=><div className="row wrap" key={line.id}><span>{line.item_name_snapshot} × {line.quantity}</span><strong>{money(line.line_total)}</strong></div>)}
      <h2>{money(order.total_amount)}</h2>
      {order.status==='paid'?<div className="row wrap"><button type="button" className="primary" onClick={()=>printReceipt(order)}>Print Sales Invoice</button><button className="secondary" onClick={reset}>Next sale</button></div>:
      <><label className="field">Payment method<select value={tender} onChange={e=>{setTender(e.target.value);setReference('');setReceived(String(order.total_amount));}}>{menu.tenders.map(t=><option value={t} key={t}>{LABELS[t]||t}</option>)}</select></label>
      <label className="field">Amount received<input inputMode="decimal" type="number" step="0.01" value={received} onChange={e=>setReceived(e.target.value)}/></label>
      {tender!=='cash'&&<label className="field">Transaction reference<input value={reference} onChange={e=>setReference(e.target.value)}/></label>}
      {tender==='cash'&&<p>Change: {money(Math.max(0,Number(received)-Number(order.total_amount)))}</p>}
      <button className="primary" disabled={busy||!tender||!received||Number(received)<Number(order.total_amount)||(tender!=='cash'&&(!reference.trim()||Number(received)!==Number(order.total_amount)))} onClick={pay}>{busy?'Saving…':'Confirm payment'}</button></>}
    </section>:menu&&pending?<section className="section stack"><h2>Saved sale request</h2><p>Recover the original sale before starting another.</p><button className="primary" disabled={busy} onClick={create}>Retry original sale</button></section>:menu&&<section className="section stack">
      <h2>Available items</h2><label className="field">Search menu<input value={query} onChange={e=>setQuery(e.target.value)}/></label>
      {menu.items.filter(i=>!query||[i.name,i.category].join(' ').toLowerCase().includes(query.toLowerCase())).map(item=><div className="card row wrap" key={item.id}><div><strong>{item.name}</strong><p className="muted">{money(item.price)}</p></div><div className="row"><button aria-label={'Remove '+item.name} disabled={!cart[item.id]||busy} onClick={()=>quantity(item.id,-1)}>−</button><span>{cart[item.id]||0}</span><button aria-label={'Add '+item.name} disabled={busy} onClick={()=>quantity(item.id,1)}>+</button></div></div>)}
      <button className="primary" disabled={busy||!Object.values(cart).some(q=>q>0)} onClick={create}>{busy?'Saving…':'Review sale and confirmed total'}</button>
    </section>}
    <div className="row wrap"><p className="muted">Return to Operations by switching to the original tab.</p><button className="secondary" type="button" disabled={busy} onClick={async()=>{try{await logoutSession();}finally{window.location.replace('/login');}}}>Sign out of POS</button></div>
  </div>;
}

export default function AfterHoursPage(){const {user}=useCurrentUser();return user?.id?<Workspace key={user.id} user={user}/>:null;}
