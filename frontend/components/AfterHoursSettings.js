'use client';

import {useEffect,useState} from 'react';
import {fetchAccountingAccounts,request} from '../lib/api';
import {useCurrentUser} from '../lib/useCurrentUser';

const TYPES={cash:['cash_drawer'],gcash:['ewallet','e_wallet'],card:['bank'],bank_transfer:['bank']};
const LABELS={cash:'Cash',gcash:'GCash',card:'Card',bank_transfer:'Bank transfer'};

function OwnerSettings(){
  const [data,setData]=useState(null),[policy,setPolicy]=useState(null),[accounts,setAccounts]=useState([]);
  const [query,setQuery]=useState(''),[busy,setBusy]=useState(false),[message,setMessage]=useState(''),[error,setError]=useState('');
  async function load(){
    try{const result=await request('/after-hours/settings');setData(result);setPolicy(result.policy);setError('');}
    catch(e){setError(e.message||'After-hours settings unavailable.');}
    try{const rows=await fetchAccountingAccounts();setAccounts(Array.isArray(rows)?rows:[]);}
    catch{setAccounts([]);}
  }
  useEffect(()=>{void load();},[]);
  const set=(key,value)=>setPolicy(p=>({...p,[key]:value}));
  const toggle=(key,id)=>setPolicy(p=>({...p,[key]:p[key].includes(id)?p[key].filter(x=>x!==id):[...p[key],id]}));
  async function save(){
    if(busy||!data||!policy)return;
    setBusy(true);setError('');setMessage('');
    try{const updated=await request('/after-hours/settings',{method:'PUT',body:JSON.stringify({expected_revision:data.revision,policy})});
      setData(d=>({...d,...updated}));setPolicy(updated.policy);setMessage('After-hours configuration saved.');}
    catch(e){setError(e.message||'Unable to save.');}finally{setBusy(false);}
  }
  return <section className="section">
    <h2>After-hours sales</h2>
    <p className="muted">Select the named employees, sale items, approved tender accounts and recurring named register shift. This does not grant cashier permissions.</p>
    {error&&<p role="alert" className="error-text">{error}</p>}
    {message&&<p role="status" className="success-text">{message}</p>}
    {data&&policy&&<>
      <p className="muted">{data.runtime_enabled?'Runtime gate available; enable only after protected release and named shift review.':'Runtime held off — configuration only.'}</p>
      <label className="field-inline"><input type="checkbox" checked={policy.enabled} disabled={!data.runtime_enabled||busy} onChange={e=>set('enabled',e.target.checked)}/>Enable approved after-hours sales</label>
      <div className="form-grid">
        <label className="field">Start (Manila)<input type="time" value={(policy.start||'').slice(0,5)} onChange={e=>set('start',e.target.value||null)}/></label>
        <label className="field">End (Manila)<input type="time" value={(policy.end||'').slice(0,5)} onChange={e=>set('end',e.target.value||null)}/></label>
        <label className="field">Register<select value={policy.register_id||''} onChange={e=>setPolicy(p=>({...p,register_id:Number(e.target.value)||null,shift_name:null,tender_accounts:{}}))}><option value="">Select register</option>{data.registers.map(r=><option key={r.id} value={r.id}>{r.name}</option>)}</select></label>
        <label className="field">Recurring shift name<input value={policy.shift_name||''} maxLength={80} onChange={e=>set('shift_name',e.target.value||null)} placeholder="Exact name used when opening the shift"/></label>
      </div>
      <p className="muted">Use the same approved shift name each day. An authorized cashier or manager must close and reconcile the old drawer and open the new business-date shift; Security cannot open or close sessions.</p>
      <h3>Authorized employees</h3>
      {data.users.length===0&&<p className="muted">No eligible linked login-only employees.</p>}
      {data.users.map(u=><label className="field-inline" key={u.id}><input type="checkbox" checked={policy.user_ids.includes(u.id)} onChange={()=>toggle('user_ids',u.id)}/>{u.name}</label>)}
      <h3>Sale menu ({policy.item_ids.length} selected)</h3>
      <label className="field">Find items<input value={query} onChange={e=>setQuery(e.target.value)} placeholder="Chiller, beer, noodles…"/></label>
      <div className="stack" style={{maxHeight:280,overflowY:'auto'}}>
        {data.items.filter(i=>!query||[i.name,i.category].join(' ').toLowerCase().includes(query.toLowerCase())).map(i=><label className="field-inline" key={i.id}><input type="checkbox" checked={policy.item_ids.includes(i.id)} onChange={()=>toggle('item_ids',i.id)}/>{i.name} {i.category?'· '+i.category:''}</label>)}
      </div>
      <h3>Receiving accounts</h3>
      {!accounts.length&&<p className="muted">Accounting account list unavailable. No unverified destinations may be saved.</p>}
      <div className="form-grid">{Object.keys(TYPES).map(tender=><label className="field" key={tender}>{LABELS[tender]}<select value={policy.tender_accounts[tender]||''} onChange={e=>setPolicy(p=>{const next={...p.tender_accounts};if(e.target.value)next[tender]=Number(e.target.value);else delete next[tender];return {...p,tender_accounts:next};})}><option value="">Not allowed</option>{accounts.filter(a=>a.is_active===true&&a.currency==='PHP'&&TYPES[tender].includes(a.account_type)).map(a=><option key={a.id} value={a.id}>{a.name||a.account_name}</option>)}</select></label>)}</div>
      <div className="row wrap"><button type="button" className="primary" disabled={busy} onClick={save}>{busy?'Saving…':'Save after-hours configuration'}</button><button type="button" className="secondary" disabled={busy} onClick={load}>Reload</button></div>
    </>}
  </section>;
}

export default function AfterHoursSettings(){
  const {user}=useCurrentUser();
  return user?.role==='owner' ? <OwnerSettings key={user.id}/> : null;
}
