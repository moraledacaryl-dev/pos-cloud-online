'use client';
import {useEffect,useMemo,useRef,useState} from 'react';
import Link from 'next/link';
import {request,fetchRegisterSessions,fetchAccountingAccounts,fetchInHouseBookings,fetchOrder,payOrder} from '../../lib/api';
import {useCurrentUser} from '../../lib/useCurrentUser';

const peso=v=>Number(v||0).toLocaleString('en-PH',{style:'currency',currency:'PHP'});
const PLAN_CHANGED='Breakfast plan changed. Refresh before sending. No reservation was created.';
const QUOTE_CHANGED='Breakfast price changed. Refresh and review before sending. No reservation was created.';
const blank=(slot,kind)=>({guest_slot:slot,charge_kind:kind,catalog_item_id:'',note:'',modifiers:[]});
function Upgrades({item,value,onChange}) {
 const groups=Array.isArray(item?.modifiers)?item.modifiers.filter(g=>g&&g.id&&Array.isArray(g.options)):[];
 return groups.map(group=><fieldset key={group.id} style={{border:0,margin:0,padding:0}}>
  <legend className="small muted">{group.name || group.label || 'Upgrade'}</legend>
  {group.options.map(o=>{const checked=!!value.find(g=>String(g.id)===String(group.id))?.labels?.includes(o.label);return <label key={o.label} className="field-inline">
   <input type="checkbox" checked={checked} onChange={e=>{
    const prior=value.find(g=>String(g.id)===String(group.id))?.labels||[];
    const labels=e.target.checked?(group.mode==='multi'?[...prior,o.label]:[o.label]):prior.filter(l=>l!==o.label);
    onChange([...value.filter(g=>String(g.id)!==String(group.id)),...(labels.length?[{id:String(group.id),labels}]:[])]);
   }}/>{o.label} (+{peso(o.price_delta)})
  </label>})}
 </fieldset>);
}
function upgradeCost(item,mods){return (mods||[]).reduce((sum,g)=>sum+(g.labels||[]).reduce((s,label)=>s+Number(item?.modifiers?.find(x=>String(x.id)===String(g.id))?.options?.find(x=>x.label===label)?.price_delta||0),0),0)}
export default function BreakfastPage(){
 const {user,can}=useCurrentUser();
 const [loaded,setLoaded]=useState(null),[sessions,setSessions]=useState([]),[accounts,setAccounts]=useState([]),[folios,setFolios]=useState([]);
 const [bookingId,setBookingId]=useState(''),[sessionId,setSessionId]=useState(''),[choices,setChoices]=useState([]),[extras,setExtras]=useState([]);
 const [pending,setPending]=useState(null),[order,setOrder]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const [tender,setTender]=useState('cash'),[received,setReceived]=useState(''),[reference,setReference]=useState(''),[accountId,setAccountId]=useState(''),[folioId,setFolioId]=useState('');
 const running=useRef(false);
 const storageKey=user?.id?'breakfast.pending.v1.'+user.id:null;
 const selected=loaded?.allowances?.find(x=>String(x.booking_id)===bookingId);
 const menu=useMemo(()=>new Map((loaded?.catalog||[]).map(x=>[String(x.catalog_item_id),x])),[loaded]);
 const additionalPrice=Number(selected?.additional_price);
 const validPrice=selected?.additional_price!=null&&Number.isFinite(additionalPrice)&&additionalPrice>=0;
 const total=choices.reduce((s,c)=>s+(c.charge_kind==='included'?0:additionalPrice)+upgradeCost(menu.get(String(c.catalog_item_id)),c.modifiers),0)+extras.reduce((s,e)=>s+Number(e.quantity||0)*(Number(menu.get(String(e.catalog_item_id))?.price||0)+upgradeCost(menu.get(String(e.catalog_item_id)),e.modifiers)),0);
 const [lookupError,setLookupError]=useState('');
 const [checking,setChecking]=useState(true);
 async function load(){
  setLookupError('');
  setChecking(true);
  try{const data=await request('/breakfast/choices');setLoaded(data);const ss=await fetchRegisterSessions({status:'open'});setSessions((ss||[]).filter(x=>x.business_date===data.service_date));const aa=await fetchAccountingAccounts().catch(()=>[]);setAccounts(Array.isArray(aa)?aa:[]);const ff=await fetchInHouseBookings({stay_date:data.service_date}).catch(()=>[]);setFolios(Array.isArray(ff)?ff:[]);}
  catch(e){setLookupError(e.message||'Breakfast is unavailable. Ask Reception to confirm the booking.');}
  finally{setChecking(false);}
 }
 useEffect(()=>{if(user?.id&&can('orders.manage')){load();try{let saved=JSON.parse(sessionStorage.getItem(storageKey)||'null');if(saved?.pending){setPending(saved.pending);setBookingId(String(saved.pending.booking_id));setSessionId(String(saved.pending.register_session_id));setChoices(saved.pending.choices||[]);setExtras(saved.pending.extras||[]);}if(saved?.order_id)fetchOrder(saved.order_id).then(setOrder).catch(()=>setError('Check Orders for the original breakfast ticket before starting again.'));}catch{setError('Check the original breakfast order before starting again.');}}},[user?.id]);
 function persist(value){if(storageKey)sessionStorage.setItem(storageKey,JSON.stringify(value));}
 function selectBooking(value){setBookingId(value);setChoices([]);setExtras([]);}
 function plannedChoice(slot,kind){const p=selected?.plans?.find(x=>x.guest_slot===slot&&x.status==='planned');return p?{...blank(slot,kind),catalog_item_id:String(p.catalog_item_id),drink_choice:p.drink_choice,note:p.note,plan_revision:p.revision}:blank(slot,kind);}
 function toggleSlot(slot,kind='included'){setChoices(xs=>xs.some(x=>x.guest_slot===slot)?xs.filter(x=>x.guest_slot!==slot):[...xs,plannedChoice(slot,kind)].sort((a,b)=>a.guest_slot-b.guest_slot));}
 function addAdditional(){const occupied=new Set([...selected.used_slots,...choices.map(x=>x.guest_slot)]);let slot=selected.included_count+1;while(occupied.has(slot))slot++;if(slot>100)return setError('Ask a manager to review the guest count.');setChoices(xs=>[...xs,plannedChoice(slot,'additional')]);}
 function upd(slot,key,val){setChoices(xs=>xs.map(x=>x.guest_slot===slot?{...x,[key]:val,...(key==='catalog_item_id'?{modifiers:[]}: {})}:x))}
 function updExtra(idx,key,val){setExtras(xs=>xs.map((x,i)=>i===idx?{...x,[key]:val,...(key==='catalog_item_id'?{modifiers:[]}: {})}:x))}
 async function place(){
  if(running.current)return;running.current=true;setBusy(true);setError('');
  try {
   const payload=pending||{client_request_id:crypto.randomUUID(),register_session_id:Number(sessionId),booking_id:Number(bookingId),service_date:loaded.service_date,expected_additional_price:String(selected.additional_price),
    choices:choices.map(c=>({...c,catalog_item_id:Number(c.catalog_item_id)})),extras:extras.map(e=>({...e,catalog_item_id:Number(e.catalog_item_id),quantity:Number(e.quantity)}))};
   persist({pending:payload});setPending(payload);
   const result=await request('/breakfast/orders',{method:'POST',body:JSON.stringify(payload)});
   setOrder(result);setPending(null);persist({order_id:result.id});setReceived(String(result.total_amount||0));
  } catch(e){if(e.status===409&&[QUOTE_CHANGED,PLAN_CHANGED].includes(e.message)){persist(null);setPending(null);if(e.message===PLAN_CHANGED)setChoices([]);await load();setError(e.message);}else setError((e.message||'Breakfast request could not finish.')+' Retry the same request to avoid duplicate meals.');}finally{running.current=false;setBusy(false);}
 }
 const matchingFolios=folios.filter(f=>f.source==='accounting_booking_sync'&&f.beds24_booking_id===order?.breakfast_booking_key&&f.stay_date===order?.business_date&&f.is_active);
 async function settle(){
  if(running.current||!order)return;running.current=true;setBusy(true);setError('');
  try{
   const line={tender_type:tender,amount_applied:Number(order.total_amount)};
   if(tender==='cash'){line.amount_received=Number(received);line.accounting_financial_account_id=order.register_accounting_financial_account_id;}
   if(['gcash','card','bank_transfer'].includes(tender)){line.reference_no=reference;line.accounting_financial_account_id=Number(accountId);}
   if(tender==='room_charge'){line.room_charge_booking_snapshot_id=Number(folioId);line.room_charge_service_type='signed_from_cafe';line.room_charge_service_date=order.business_date;}
   setOrder(await payOrder(order.id,{payments:[line]}));
  }catch(e){
   const latest=await fetchOrder(order.id).catch(()=>null);
   if(latest&&['paid','folio_pending'].includes(latest.status))setOrder(latest);
   else setError(e.message||'Check the original payment before retrying.');
  }finally{running.current=false;setBusy(false);}
 }
 function reset(){if(storageKey)sessionStorage.removeItem(storageKey);setOrder(null);setPending(null);setChoices([]);setExtras([]);setBookingId('');setTender('cash');setReference('');setAccountId('');setFolioId('');setError('');load();}
 const settled=order&&['paid','folio_pending'].includes(order.status);
 const valid=selected&&validPrice&&sessionId&&choices.length>0&&choices.every(c=>c.catalog_item_id&&(!loaded?.planning_enabled||c.drink_choice))&&extras.every(e=>e.catalog_item_id&&Number(e.quantity)>0&&Number.isInteger(Number(e.quantity)));
 const payReady=order&&(tender==='cash'?Number(received)>=Number(order.total_amount):tender==='room_charge'?!!folioId:!!reference.trim()&&!!accountId);
 return <div className="stack">
 <section className="section"><div className="row wrap" style={{justifyContent:'space-between'}}><div><h1>Room Breakfast</h1><p className="muted">Pick a guest, choose their meal, send it to the kitchen.</p></div><Link href="/pos">Regular POS</Link></div>
 {error&&<div className="card warn" role="alert">{error}</div>}
 {lookupError&&<div className="card warn" role="alert">{lookupError} {!loaded&&!order&&!pending&&<p>Breakfast must be connected and Reception must confirm the service date.</p>} {!order&&!pending&&<button type="button" className="secondary" disabled={checking||busy} onClick={load}>Retry connection</button>}</div>}
 {checking&&!order&&!pending&&<p role="status">Checking breakfast and open registers…</p>}
 </section>
 {order?<section className="section"><h2>{order.order_no}</h2><p>Kitchen ticket saved. {settled?'No further payment is needed here.':'Review the confirmed amount due.'}</p><strong style={{fontSize:28}}>{peso(order.total_amount)}</strong>
 {settled?<div className="row wrap"><span className="badge">{order.status==='folio_pending'?'Room charge awaiting front desk':'Complete'}</span><button className="primary" onClick={reset}>Next breakfast order</button></div>:<div className="stack">
  <label className="field">Payment method<select value={tender} onChange={e=>{setTender(e.target.value);setReference('');setAccountId('');setFolioId('')}}><option value="cash">Cash</option><option value="gcash">GCash</option><option value="card">Card</option><option value="bank_transfer">Bank transfer</option><option value="room_charge">Charge verified guest room</option></select></label>
  {tender==='cash'?<label className="field">Cash received<input type="number" min={Number(order.total_amount)} step="0.01" value={received} onChange={e=>setReceived(e.target.value)}/><span className="small muted">Change: {peso(Math.max(0,Number(received)-Number(order.total_amount)))}</span></label>:tender==='room_charge'?<label className="field">Verified booking<select value={folioId} onChange={e=>setFolioId(e.target.value)}><option value="">Choose the same verified booking</option>{matchingFolios.map(f=><option key={f.id} value={f.id}>{f.room_number} · {f.guest_label||f.guest_name}</option>)}</select></label>:<><label className="field">Payment reference<input value={reference} onChange={e=>setReference(e.target.value)}/></label><label className="field">Receiving account<select value={accountId} onChange={e=>setAccountId(e.target.value)}><option value="">Choose actual account</option>{accounts.filter(a=>['bank','ewallet','e_wallet'].includes(String(a.account_type||a.type||'').toLowerCase())).map(a=><option key={a.id} value={a.id}>{a.name||a.account_name}</option>)}</select></label></>}
  <button className="primary" disabled={busy||!payReady} onClick={settle}>{busy?'Saving…':'Confirm payment'}</button></div>}
 </section>:pending?<section className="section"><h2>Saved breakfast request</h2><p>Do not make another ticket. Retry this same request to recover the original order.</p><button className="primary" disabled={busy} onClick={place}>Retry original breakfast request</button></section>:loaded&&<>
 <section className="section"><h2>1 · Choose booking</h2><div className="form-grid"><label className="field">Open register<select value={sessionId} onChange={e=>setSessionId(e.target.value)}><option value="">Choose open register</option>{sessions.map(s=><option key={s.id} value={s.id}>{s.register_name||s.session_code}</option>)}</select></label><label className="field">Room / booking<select value={bookingId} onChange={e=>selectBooking(e.target.value)}><option value="">Choose confirmed booking</option>{loaded.allowances.map(a=><option key={a.booking_id} value={a.booking_id}>{a.room_name||'Room'} · Booking {a.booking_id} · {a.included_remaining} included left</option>)}</select></label></div>
 {selected&&<p className="muted">{selected.included_remaining} of {selected.included_count} included meals available · {selected.service_date}</p>}</section>
 {selected&&<section className="section"><h2>2 · Choose guests and meals</h2><div className="row wrap">{selected.available_included_slots.map(slot=><button key={slot} type="button" className={choices.some(c=>c.guest_slot===slot)?'primary':'secondary'} onClick={()=>toggleSlot(slot)}>Guest {slot} · Included{selected.plans?.some(p=>p.guest_slot===slot&&p.status==='planned')?' · Planned':''}</button>)}{selected.plans?.filter(p=>p.status==='planned'&&p.guest_slot>selected.included_count&&!selected.used_slots.includes(p.guest_slot)).map(p=><button key={p.guest_slot} type="button" className={choices.some(c=>c.guest_slot===p.guest_slot)?'primary':'secondary'} onClick={()=>toggleSlot(p.guest_slot,'additional')}>Guest {p.guest_slot} · Additional · Planned</button>)}<button className="secondary" type="button" disabled={!validPrice} onClick={addAdditional}>+ Additional breakfast · {validPrice?peso(additionalPrice):'Price unavailable'}</button></div>
 {choices.map(c=><div className="card stack" key={c.guest_slot} style={{marginTop:10}}><div className="row wrap" style={{justifyContent:'space-between'}}><strong>Guest {c.guest_slot} · {c.charge_kind==='included'?'Included · ₱0':`Additional · ${peso(additionalPrice)}`}</strong><button className="secondary" onClick={()=>setChoices(xs=>xs.filter(x=>x.guest_slot!==c.guest_slot))}>Remove</button></div><label className="field">Meal<select aria-label={`Meal for guest ${c.guest_slot}`} value={c.catalog_item_id} onChange={e=>upd(c.guest_slot,'catalog_item_id',e.target.value)}><option value="">Select breakfast meal</option>{loaded.catalog.filter(x=>x.breakfast).map(x=><option key={x.catalog_item_id} value={x.catalog_item_id}>{x.name}</option>)}</select></label>{loaded.planning_enabled&&<label className="field">Included drink<select aria-label={`Drink for guest ${c.guest_slot}`} value={c.drink_choice||''} onChange={e=>upd(c.guest_slot,'drink_choice',e.target.value)}><option value="">Choose one drink</option><option value="brewed_coffee">Brewed coffee</option><option value="sikwate">Sikwate</option></select></label>}<Upgrades item={menu.get(String(c.catalog_item_id))} value={c.modifiers} onChange={v=>upd(c.guest_slot,'modifiers',v)}/><label className="field">Guest note<textarea rows={2} style={{minHeight:60}} aria-label={`Note for guest ${c.guest_slot}`} value={c.note} maxLength={500} onChange={e=>upd(c.guest_slot,'note',e.target.value)} placeholder="e.g. No butter, egg well done"/></label></div>)}
 <button className="secondary" onClick={()=>setExtras(xs=>[...xs,{catalog_item_id:'',quantity:1,note:'',modifiers:[]}])}>+ Add-on / extra item</button>
 {extras.map((e,i)=><div className="card stack" key={i}><label className="field">Add-on<select aria-label={`Add-on item ${i+1}`} value={e.catalog_item_id} onChange={ev=>updExtra(i,'catalog_item_id',ev.target.value)}><option value="">Select add-on</option>{loaded.catalog.filter(x=>!x.breakfast).map(x=><option key={x.catalog_item_id} value={x.catalog_item_id}>{x.name} · {peso(x.price)}</option>)}</select></label><label className="field">Quantity<input type="number" min="1" step="1" value={e.quantity} onChange={ev=>updExtra(i,'quantity',ev.target.value)}/></label><Upgrades item={menu.get(String(e.catalog_item_id))} value={e.modifiers} onChange={v=>updExtra(i,'modifiers',v)}/><label className="field">Note<input maxLength={500} value={e.note} onChange={ev=>updExtra(i,'note',ev.target.value)}/></label><button className="secondary" onClick={()=>setExtras(xs=>xs.filter((_,j)=>j!==i))}>Remove add-on</button></div>)}
 </section>}
 {selected&&<section className="section"><h2>3 · Send breakfast</h2><p>Estimated charge: <strong>{peso(total)}</strong>. The server confirms current add-on prices before payment.</p><button className="primary" disabled={busy||!valid} onClick={place}>{busy?'Sending…':'Send to kitchen'}</button></section>}
 </>}
 </div>;
}
