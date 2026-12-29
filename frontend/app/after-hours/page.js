'use client';

import { taskRequest } from '../../lib/posTask';

import {useEffect,useRef,useState} from 'react';
import {logoutSession} from '../../lib/api';
import {clearLastReceipt,money,printReceipt} from '../../lib/receipt';
import {useCurrentUser} from '../../lib/useCurrentUser';
import {afterHoursPaymentFingerprint,matchesAfterHoursPayment,recordedAfterHoursPayment} from '../../lib/afterHoursPaymentRecovery.mjs';

const LABELS={cash:'Cash',gcash:'GCash',card:'Card',bank_transfer:'Bank transfer'};

function Workspace({user}){
  const key='after-hours.pending.v1.'+user.id;
  const [menu,setMenu]=useState(null),[cart,setCart]=useState({}),[pending,setPending]=useState(null),[order,setOrder]=useState(null);
  const [tender,setTender]=useState(''),[received,setReceived]=useState(''),[reference,setReference]=useState('');
  const [payment,setPayment]=useState(null),[recoveryFingerprint,setRecoveryFingerprint]=useState(null);
  const [query,setQuery]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [status,setStatus]=useState('Loading'),[blocked,setBlocked]=useState(false);const working=useRef(false);
  const [signOutState,setSignOutState]=useState('ready');
  function persist(value){sessionStorage.setItem(key,JSON.stringify(value));}
  function holdPayment(row){
    setOrder(row);setBlocked(true);setStatus('Payment requires review');
    setError('The recorded payment could not be matched to your saved request. Ask the authorized cashier or manager to review this order. Do not take payment again.');
  }
  function fingerprint(attempt,sessionId,orderId){return afterHoursPaymentFingerprint(attempt,{userId:user.id,sessionId,orderId});}
  async function load(){
    if(working.current)return;
    working.current=true;setBusy(true);setStatus('Loading');setMenu(null);setBlocked(false);setError('');
    try{
      const next=await taskRequest(user, '/after-hours/menu');
      let saved=JSON.parse(sessionStorage.getItem(key)||'null');
      if(saved&&saved.session_id!==next.session_id){
        if(saved.confirmed_paid===true){sessionStorage.removeItem(key);saved=null;setOrder(null);setPending(null);setPayment(null);setRecoveryFingerprint(null);setCart({});}
        else{
          setBlocked(true);setStatus('Previous shift sale requires review');
          setError('Ask the authorized cashier or manager to reconcile the saved sale in the original shift before starting a new sale. Do not take payment again.');
          return;
        }
      }
      setTender(next.tenders[0]||'');setRecoveryFingerprint(saved?.payment_fingerprint||null);
      if(saved?.order_id){
        const row=await taskRequest(user, '/after-hours/orders/'+saved.order_id);setOrder(row);setReceived(String(row.total_amount));
        if(saved.payment_fingerprint){
          // Recover exact paid evidence through the authorized route, not browser
          // storage. If no committed receipt exists, re-enter the original details.
          let attempt=row.status==='paid'?recordedAfterHoursPayment(row,saved.order_id):payment;
          if(attempt&&await fingerprint(attempt,next.session_id,saved.order_id)!==saved.payment_fingerprint)attempt=null;
          if(row.id!==saved.order_id||!['draft','paid'].includes(row.status)||
              (row.status==='paid'&&!attempt)|| (attempt&&!next.tenders.includes(attempt.tender))){holdPayment(row);return;}
          setPayment(attempt);
          if(attempt){setTender(attempt.tender);setReceived(attempt.amount_received);setReference(attempt.reference||'');}
          else setReference('');
        }else{
          setPayment(null);
          if(row.status==='paid')persist({order_id:row.id,session_id:next.session_id,confirmed_paid:true});
        }
      }else if(saved?.pending)setPending(saved.pending);
      setMenu(next);setStatus('Ready');
    }catch(e){setMenu(null);setStatus(e.status===403?'Access restricted':'Shift unavailable');setError(e.message||'Ask the authorized cashier or manager to check the current shift.');}
    finally{working.current=false;setBusy(false);}
  }
  useEffect(()=>{void load();},[]);
  function quantity(id,delta){setCart(prev=>({...prev,[id]:Math.min(100,Math.max(0,(prev[id]||0)+delta))}));}
  async function create(){
    if(working.current||!menu||blocked)return;
    working.current=true;setBusy(true);setError('');
    try{
      const body=pending||{client_request_id:crypto.randomUUID(),expected_session_id:menu.session_id,lines:Object.entries(cart).filter(([,q])=>q>0).map(([id,q])=>({catalog_item_id:Number(id),quantity:q}))};
      if(!body.lines.length)return;
      persist({pending:body,session_id:menu.session_id});setPending(body);
      const row=await taskRequest(user, '/after-hours/orders',{method:'POST',body:JSON.stringify(body)});
      persist({order_id:row.id,session_id:menu.session_id,confirmed_paid:row.status==='paid'});setOrder(row);setPending(null);setReceived(String(row.total_amount));
    }catch(e){setError((e.message||'Sale could not be saved.')+' Retry the same saved request; do not start another sale.');}
    finally{working.current=false;setBusy(false);}
  }
  async function pay(){
    if(working.current||!order||!tender||!menu||blocked)return;
    working.current=true;setBusy(true);setError('');
    const attempt=payment||{tender,amount_received:received,reference:reference.trim()||null};
    try{
      // Persist the exact request before making a network call. If storage fails,
      // don't send a payment whose response could be lost without recovery.
      const digest=await fingerprint(attempt,menu.session_id,order.id);
      if(!digest){setError('Enter a valid amount and the original payment reference, if required.');working.current=false;setBusy(false);return;}
      if(recoveryFingerprint&&digest!==recoveryFingerprint){setError('These details do not match the original payment. Do not collect payment again. Enter the original details or ask the authorized cashier or manager to review.');working.current=false;setBusy(false);return;}
      persist({order_id:order.id,session_id:menu.session_id,payment_fingerprint:digest});setPayment(attempt);setRecoveryFingerprint(digest);
    }catch{
      setError('Payment recovery could not be saved on this device. Do not accept payment again; ask the authorized cashier or manager to review this order.');
      setBlocked(true);setStatus('Payment requires review');working.current=false;setBusy(false);return;
    }
    try{
      const row=await taskRequest(user, '/after-hours/orders/'+order.id+'/pay',{method:'POST',body:JSON.stringify(attempt)});
      if(!matchesAfterHoursPayment(row,order.id,attempt)){holdPayment(row);return;}
      persist({order_id:row.id,session_id:menu.session_id,confirmed_paid:true});setOrder(row);setPayment(null);setRecoveryFingerprint(null);
    }catch(e){
      const latest=await taskRequest(user, '/after-hours/orders/'+order.id).catch(()=>null);
      if(latest?.status==='paid'&&!matchesAfterHoursPayment(latest,order.id,attempt)){holdPayment(latest);}
      else if(e.status===409||e.status===403){holdPayment(latest||order);}
      else{
        // A read-only receipt is not enough to approve an ambiguous POST: the
        // canonical same-request replay also verifies the receiving account.
        if(latest?.id===order.id)setOrder(latest);
        setError((e.message||'Payment could not be confirmed.')+' Verify the original payment request. Do not collect payment again.');
      }
    }finally{working.current=false;setBusy(false);}
  }
  function reset(){if(order?.status!=='paid')return;sessionStorage.removeItem(key);setOrder(null);setPending(null);setPayment(null);setRecoveryFingerprint(null);setCart({});setReference('');setReceived('');setError('');void load();}
  async function signOut(){
    if(working.current)return;
    working.current=true;setSignOutState('pending');
    try{
      await logoutSession();
      clearLastReceipt();
      window.location.replace('/login');
    }catch{
      working.current=false;
      setSignOutState('failed');
    }
  }
  if(signOutState!=='ready')return <section className="section stack">
    <h1>Sign out of POS</h1>
    {signOutState==='pending'?<p role="status">Signing out…</p>:<><p role="alert">Sign out failed. Do not hand over this device. Try again.</p>
      <button className="primary" type="button" onClick={signOut}>Try signing out again</button></>}
  </section>;
  return <div className="stack">
    <section className="section"><h1>After-hours sales</h1><strong>{user.full_name || user.username}</strong><p className="muted">{menu?menu.register+' · '+menu.shift+' · '+menu.business_date:'Named shift only'}</p>
      <p role="status">{status}</p>{blocked&&order?.order_no&&<p>Order: {order.order_no}</p>}{error&&<p role="alert" className="error-text">{error}</p>}
      <button className="secondary" disabled={busy} onClick={load}>Refresh shift</button>
    </section>
    {blocked?null:menu&&order?<section className="section stack"><h2>{recoveryFingerprint?'Verify original payment':order.status==='paid'?'Sale complete':'Review and pay'}</h2><p>{order.order_no}</p>
      {order.lines.map(line=><div className="row wrap" key={line.id}><span>{line.item_name_snapshot} × {line.quantity}</span><strong>{money(line.line_total)}</strong></div>)}
      <h2>{money(order.total_amount)}</h2>
      {payment?<><p>Payment outcome needs confirmation. Do not collect money again or change the payment method.</p>
      <p>{LABELS[payment.tender]||payment.tender} · {money(payment.amount_received)}</p>
      {payment.reference&&<p>Reference: {payment.reference}</p>}
      <button className="primary" disabled={busy} onClick={pay}>{busy?'Verifying…':'Verify original payment'}</button></>:order.status==='paid'?<div className="row wrap"><button type="button" className="primary" onClick={()=>printReceipt(order)}>Print Sales Invoice</button><button className="secondary" onClick={reset}>Next sale</button></div>:
      <>{recoveryFingerprint&&<p role="alert">Enter the original payment details to verify the saved request; do not collect money again.</p>}<label className="field">Payment method<select value={tender} onChange={e=>{setTender(e.target.value);setReference('');setReceived(String(order.total_amount));}}>{menu.tenders.map(t=><option value={t} key={t}>{LABELS[t]||t}</option>)}</select></label>
      <label className="field">Amount received<input inputMode="decimal" type="number" step="0.01" value={received} onChange={e=>setReceived(e.target.value)}/></label>
      {tender!=='cash'&&<label className="field">Transaction reference<input value={reference} onChange={e=>setReference(e.target.value)}/></label>}
      {tender==='cash'&&<p>Change: {money(Math.max(0,Number(received)-Number(order.total_amount)))}</p>}
      <button className="primary" disabled={busy||!tender||!received||Number(received)<Number(order.total_amount)||(tender!=='cash'&&(!reference.trim()||Number(received)!==Number(order.total_amount)))} onClick={pay}>{busy?'Saving…':recoveryFingerprint?'Verify original payment':'Confirm payment'}</button></>}
    </section>:menu&&pending?<section className="section stack"><h2>Saved sale request</h2><p>Recover the original sale before starting another.</p><button className="primary" disabled={busy} onClick={create}>Retry original sale</button></section>:menu&&<section className="section stack">
      <h2>Available items</h2><label className="field">Search menu<input value={query} onChange={e=>setQuery(e.target.value)}/></label>
      {menu.items.filter(i=>!query||[i.name,i.category].join(' ').toLowerCase().includes(query.toLowerCase())).map(item=><div className="card row wrap" key={item.id}><div><strong>{item.name}</strong><p className="muted">{money(item.price)}</p></div><div className="row"><button aria-label={'Remove '+item.name} disabled={!cart[item.id]||busy} onClick={()=>quantity(item.id,-1)}>−</button><span>{cart[item.id]||0}</span><button aria-label={'Add '+item.name} disabled={busy} onClick={()=>quantity(item.id,1)}>+</button></div></div>)}
      <button className="primary" disabled={busy||!Object.values(cart).some(q=>q>0)} onClick={create}>{busy?'Saving…':'Review sale and confirmed total'}</button>
    </section>}
    <div className="row wrap"><a className="button-link secondary" href="/account">My POS tasks</a><button className="secondary" type="button" disabled={busy} onClick={signOut}>Sign out of POS</button></div>
  </div>;
}

export default function AfterHoursPage(){const {user}=useCurrentUser();return user?.id?<Workspace key={user.id} user={user}/>:null;}
