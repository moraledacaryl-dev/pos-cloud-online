'use client';

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { fetchKitchenTickets, updateKitchenLineStatus } from '../../lib/api';
import { createKitchenStreamTicket, kitchenStreamUrl } from '../../lib/kdsStream';
import { badgeClass, kitchenStatusLabel, sourceLabel, statusBadgeClass, useGroupedKitchenTickets } from '../../lib/kitchen';
import BreakfastPreparationPanel from '../../components/BreakfastPreparationPanel';
import ActionModal from '../../components/ActionModal';
import TicketRecipeDrawer from '../../components/TicketRecipeDrawer';
import { useCurrentUser } from '../../lib/useCurrentUser';

const STATIONS = [
  { key: '', label: 'All' },
  { key: 'kitchen', label: 'Kitchen' },
  { key: 'cafe', label: 'Cafe' },
  { key: 'bar', label: 'Bar' },
  { key: 'expo', label: 'Expo' },
];

const VIEWS = [
  { key: 'active', label: 'Active', statuses: ['queued', 'acknowledged', 'in_progress'] },
  { key: 'held', label: 'Held', statuses: ['held'] },
  { key: 'ready', label: 'Ready', statuses: ['ready'] },
  { key: 'all_day', label: 'All Day', statuses: ['held', 'queued', 'acknowledged', 'in_progress', 'ready'] },
  { key: 'lines', label: 'Line View', statuses: ['held', 'queued', 'acknowledged', 'in_progress', 'ready'] },
];

function stationDefaults(initialStation) {
  if (initialStation === 'expo') return { station: 'expo', view: 'ready', title: 'Kitchen' };
  if (initialStation === 'bar') return { station: 'bar', view: 'active', title: 'Kitchen' };
  return { station: initialStation || '', view: 'active', title: 'Kitchen' };
}

function formatDuration(minutes) {
  if (minutes == null) return '-';
  const m = Number(minutes || 0);
  if (m >= 60) return `${Math.floor(m / 60)}h ${m % 60}m`;
  return `${m}m`;
}

function ticketAgeClass(minutes) {
  const age = Number(minutes || 0);
  if (age >= 25) return 'danger';
  if (age >= 15) return 'warn';
  return 'info';
}

function allDayRows(tickets) {
  const map = new Map();
  tickets.forEach((line) => {
    const key = `${line.prep_station || 'kitchen'}-${line.item_name_snapshot}`;
    const row = map.get(key) || { key, station: line.prep_station || 'kitchen', item: line.item_name_snapshot, held: 0, new: 0, started: 0, ready: 0, total: 0 };
    const qty = Number(line.quantity || 0);
    row.total += qty;
    if (line.kitchen_status === 'held') row.held += qty;
    else if (line.kitchen_status === 'ready') row.ready += qty;
    else if (line.kitchen_status === 'in_progress') row.started += qty;
    else row.new += qty;
    map.set(key, row);
  });
  return Array.from(map.values()).sort((a, b) => a.station.localeCompare(b.station) || a.item.localeCompare(b.item));
}

export default function KitchenPage({ initialStation = '', initialView = '' }) {
  const defaults = stationDefaults(initialStation);
  const [station, setStation] = useState(defaults.station);
  const [selectionInitialized, setSelectionInitialized] = useState(false);
  const [view, setView] = useState(initialView || defaults.view);
  const [tickets, setTickets] = useState([]);
  const [notice, setNotice] = useState('');
  const [ticketError, setTicketError] = useState(null);
  const [connectionState, setConnectionState] = useState('connecting');
  const [newTicketCount, setNewTicketCount] = useState(0);
  const [partialLine, setPartialLine] = useState(null);
  const [pendingLines, setPendingLines] = useState(new Set());
  const pendingLineRef = useRef(new Set());
  const [lineErrors, setLineErrors] = useState({});
  const [recipeLine, setRecipeLine] = useState(null);
  const recipeOpener = useRef(null);
  const { can, user, loaded } = useCurrentUser();
  const stationScope=Array.isArray(user?.kds_station_scope)?user.kds_station_scope:null;
  const allowedStations=useMemo(()=>stationScope===null?STATIONS:STATIONS.filter(item=>stationScope.includes(item.key)),[stationScope]);
  const [scopeDenied,setScopeDenied]=useState(false);
  const scopedOperator=stationScope===null?null:user;
  function blockStaleScope(error){
    if(stationScope!==null&&(error.status===403||(error.status===409&&error.message?.startsWith('Account changed.')))){
      setTickets([]);setTicketSelection(null);setRecipeLine(null);setScopeDenied(true);return true;
    }
    return false;
  }
  const canViewRecipe = can('recipes.view');
  const [soundEnabled, setSoundEnabled] = useState(false);
  const [lastRefreshAt, setLastRefreshAt] = useState(null);
  const seenRef = useRef(new Set());
  const audioRef = useRef(null);
  const streamRef = useRef(null);
  const requestedSelection = useRef(null);
  const requestSequence = useRef(0);
  const selectionKey = JSON.stringify([station, view]);
  useLayoutEffect(() => { requestedSelection.current = selectionKey; }, [selectionKey]);
  const [ticketSelection, setTicketSelection] = useState(null);

  const currentView = VIEWS.find((item) => item.key === view) || VIEWS[0];
  const statuses = currentView.statuses;

  useEffect(() => {
    if (typeof window === 'undefined' || !loaded || selectionInitialized || scopeDenied || !allowedStations.length) return;
    const params = new URLSearchParams(window.location.search);
    const requestedStation = params.get('station');
    const requestedView = params.get('view');
    if (allowedStations.some((item) => item.key === requestedStation)) setStation(requestedStation || '');
    else if (!initialStation && ['cafe','barista'].includes(String(user?.role || '').toLowerCase()) && allowedStations.some(item=>item.key==='cafe')) setStation('cafe');
    else if (!allowedStations.some(item=>item.key===station))setStation(allowedStations[0].key);
    if (VIEWS.some((item) => item.key === requestedView)) setView(requestedView);
    setSelectionInitialized(true);
  }, [loaded, user?.role, selectionInitialized, initialStation, scopeDenied, allowedStations, station]);

  useEffect(() => {
    try { setSoundEnabled(window.localStorage.getItem('pos_kds_sound_enabled_v1') === '1'); } catch { /* preference storage is optional */ }
  }, []);

  async function playAlert() {
    if (!soundEnabled || !audioRef.current) return;
    try {
      audioRef.current.currentTime = 0;
      await audioRef.current.play();
    } catch {
      setSoundEnabled(false);
      setNotice('Kitchen sound was blocked by the browser. Select Enable sound to turn alerts back on.');
    }
  }

  async function enableSound() {
    if (!audioRef.current) return;
    setNotice('');
    try {
      audioRef.current.currentTime = 0;
      await audioRef.current.play();
      audioRef.current.pause();
      audioRef.current.currentTime = 0;
      setSoundEnabled(true);
      try { window.localStorage.setItem('pos_kds_sound_enabled_v1', '1'); } catch { /* preference storage is optional */ }
      setNotice('Kitchen sound alerts enabled.');
    } catch {
      setSoundEnabled(false);
      setNotice('Kitchen sound could not be enabled in this browser.');
    }
  }

  async function loadTickets() {
    if (!selectionInitialized || scopeDenied || requestedSelection.current !== selectionKey) return;
    const requestId = ++requestSequence.current;
    const current = () => requestedSelection.current === selectionKey && requestSequence.current === requestId;
    try {
      const rows = await fetchKitchenTickets({ station: station || undefined, statuses },scopedOperator);
      if (!current()) return;
      if (!Array.isArray(rows)) throw new Error('Invalid ticket list.');
      const incoming = rows.filter((row) => !seenRef.current.has(row.line_id));
      rows.forEach((row) => seenRef.current.add(row.line_id));
      if (incoming.length && view === 'active') {
        setNewTicketCount((prev) => prev + incoming.length);
        await playAlert();
      }
      if (!current()) return;
      setTickets(rows);
      setTicketSelection(selectionKey);
      setLastRefreshAt(new Date());
      setTicketError(null);
    } catch (e) {
      if (current()) {
        if (blockStaleScope(e)) return;
        setTicketSelection(null);
        setTickets([]);
        setTicketError({ selectionKey, message: e.message });
      }
    }
  }

  useEffect(() => { loadTickets().catch(console.error); }, [station, view, soundEnabled, selectionInitialized, scopeDenied]);
  useEffect(() => {
    const timer = window.setInterval(() => loadTickets().catch(() => {}), 10000);
    return () => window.clearInterval(timer);
  }, [station, view, soundEnabled, selectionInitialized, scopeDenied]);

  useEffect(() => {
    if (!selectionInitialized || scopeDenied) return;
    let cancelled = false;
    let es = null;
    let reconnectTimer = null;

    const connect = async () => {
      setConnectionState('connecting');
      try {
        const grant = await createKitchenStreamTicket(station,scopedOperator);
        if (cancelled) return;
        es = new EventSource(kitchenStreamUrl(station, grant.ticket));
        streamRef.current = es;
        es.addEventListener('hello', () => setConnectionState('connected'));
        const refresh = () => {
          if (cancelled) return;
          setConnectionState('connected');
          loadTickets().catch(() => {});
        };
        ['ticket_created', 'ticket_updated', 'ticket_status_updated', 'ticket_finalized', 'ticket_line_updated', 'ticket_cancelled'].forEach((eventName) => es.addEventListener(eventName, refresh));
        es.addEventListener('stream_expiring', () => {
          es?.close();
          if (!cancelled) reconnectTimer = window.setTimeout(() => connect().catch(() => {}), 250);
        });
        es.onerror = () => {
          setConnectionState('disconnected');
          es?.close();
          if (!cancelled) reconnectTimer = window.setTimeout(() => connect().catch(() => {}), 1500);
        };
      } catch (e) {
        if(blockStaleScope(e))return;
        setConnectionState('disconnected');
        if (!cancelled) reconnectTimer = window.setTimeout(() => connect().catch(() => {}), 2000);
      }
    };

    connect().catch(() => {});
    return () => {
      cancelled = true;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      es?.close();
      streamRef.current = null;
    };
  }, [station, view, selectionInitialized, scopeDenied]);

  useEffect(() => {
    const onKey = (e) => {
      if (recipeLine) return;
      if (e.key.toLowerCase() === 'r') loadTickets().catch(() => {});
      if (e.key === '1') setView('active');
      if (e.key === '2') setView('held');
      if (e.key === '3') setView('ready');
      if (e.key === '4') setView('all_day');
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'p') {
        e.preventDefault();
        window.print();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [station, view, soundEnabled, recipeLine, selectionInitialized]);

  const ticketsLoaded = ticketSelection === selectionKey;
  const currentError = ticketError?.selectionKey === selectionKey ? ticketError : null;
  const visibleTickets = useMemo(() => ticketsLoaded ? tickets : [], [ticketsLoaded, tickets]);
  const grouped = useGroupedKitchenTickets(visibleTickets);
  const allDay = useMemo(() => allDayRows(visibleTickets), [visibleTickets]);

  async function pushStatus(lineId, payload, successMessage) {
    // Guard the same line immediately, even before React renders the disabled controls.
    if (pendingLineRef.current.has(lineId)) return { ok: false, message: 'This item is already saving. Wait for the result.' };
    pendingLineRef.current.add(lineId);
    setPendingLines(new Set(pendingLineRef.current));
    setLineErrors(previous => ({ ...previous, [lineId]: '' }));
    setNotice('');
    try {
      await updateKitchenLineStatus(lineId, payload,scopedOperator);
      setNotice(successMessage);
      await loadTickets();
      return { ok: true };
    } catch (e) {
      blockStaleScope(e);
      const message = `${e.message || 'Could not confirm this item update.'} Check the current item status, then retry if needed.`;
      setLineErrors(previous => ({ ...previous, [lineId]: message }));
      return { ok: false, message };
    } finally {
      pendingLineRef.current.delete(lineId);
      setPendingLines(new Set(pendingLineRef.current));
    }
  }

  async function handlePartialReady(row, value) {
    const quantity = Number(row.quantity || 0);
    const readyQuantity = Number(value || 0);
    if (!readyQuantity || readyQuantity <= 0 || readyQuantity >= quantity) {
      throw new Error(`Enter a quantity between 1 and ${Math.max(quantity - 1, 1)}.`);
    }
    const result = await pushStatus(row.line_id, { kitchen_status: 'in_progress', item_readiness: 'partial', ready_quantity: readyQuantity }, `${row.item_name_snapshot} partially ready.`);
    if (!result.ok) throw new Error(result.message);
  }

  function lineButtons(row) {
    const buttons = [];
    const pending = pendingLines.has(row.line_id);
    if (row.kitchen_status === 'held') {
      buttons.push(<button key="fire" disabled={pending} type="button" className="primary" onClick={() => pushStatus(row.line_id, { kitchen_status: 'queued' }, `${row.item_name_snapshot} fired.`)}>Fire</button>);
      return buttons;
    }
    if (['queued', 'acknowledged'].includes(row.kitchen_status)) {
      buttons.push(<button key="start" disabled={pending} type="button" className="primary" onClick={() => pushStatus(row.line_id, { kitchen_status: 'in_progress' }, `${row.item_name_snapshot} started.`)}>Start</button>);
      buttons.push(<button key="hold" disabled={pending} type="button" className="secondary" onClick={() => pushStatus(row.line_id, { kitchen_status: 'held' }, `${row.item_name_snapshot} held.`)}>Hold</button>);
    }
    if (row.kitchen_status === 'in_progress' && Number(row.quantity || 0) > 1) {
      buttons.push(<button key="partial" disabled={pending} type="button" className="secondary" onClick={() => setPartialLine(row)}>Partial</button>);
    }
    if (['queued', 'acknowledged', 'in_progress'].includes(row.kitchen_status)) {
      buttons.push(<button key="ready" disabled={pending} type="button" className={row.kitchen_status === 'in_progress' ? 'primary' : 'secondary'} onClick={() => pushStatus(row.line_id, { kitchen_status: 'ready' }, `${row.item_name_snapshot} ready.`)}>Ready</button>);
    }
    if (row.kitchen_status === 'ready') {
      buttons.push(<button key="serve" disabled={pending} type="button" className="primary" onClick={() => pushStatus(row.line_id, { kitchen_status: 'served' }, `${row.item_name_snapshot} served.`)}>Served</button>);
      buttons.push(<button key="recall" disabled={pending} type="button" className="secondary" onClick={() => pushStatus(row.line_id, { kitchen_status: 'in_progress' }, `${row.item_name_snapshot} recalled.`)}>Recall</button>);
    }
    return buttons;
  }

  function renderLine(line) {
    return (
      <div key={line.line_id} className={`kds-line status-${line.kitchen_status || 'queued'}`}>
        <div className={`kds-line-main${canViewRecipe ? ' has-recipe' : ''}`}>
          <strong>{Number(line.quantity || 1)}x</strong>
          <span>{line.item_name_snapshot}</span>
          {canViewRecipe && <button type="button" className="secondary ticket-recipe-trigger" aria-label={`Recipe for ${line.item_name_snapshot}`} onClick={(event) => { recipeOpener.current = event.currentTarget; setRecipeLine(line); }}>Recipe</button>}
        </div>
        {line.note && <div className="kds-line-note">{line.note}</div>}
        <div className="kds-line-meta">
          <span className={`badge ${statusBadgeClass(line.kitchen_status)}`}>{kitchenStatusLabel(line.kitchen_status)}</span>
          <span className="small muted">{line.prep_station || 'kitchen'}</span>
          {line.ready_quantity ? <span className="small muted">{line.ready_quantity}/{line.quantity} ready</span> : null}
        </div>
        <div className="kds-actions" aria-busy={pendingLines.has(line.line_id)}>{lineButtons(line)}</div>
        {pendingLines.has(line.line_id) && <p role="status" className="small muted">Saving this item…</p>}
        {lineErrors[line.line_id] && <p role="alert" className="error-text">{lineErrors[line.line_id]}</p>}
      </div>
    );
  }

  if (loaded && stationScope!==null && (!allowedStations.length || scopeDenied)) return <section className="section stack"><h1>Ticket station unavailable</h1><p role="alert">Ask the owner to check your assigned POS stations, then refresh this page.</p></section>;

  return (
    <div className={`kds-page${recipeLine ? ' recipe-open' : ''}`}>
      <audio ref={audioRef} src="/sounds/kds-alert.wav" preload="auto" />

      <section className="section kds-toolbar" aria-label="Ticket board controls">
        <div className="kds-topbar">
          <h1>{defaults.title}</h1>
          <div className="kds-top-actions">
            <span className={`badge ${connectionState === 'connected' ? 'success' : connectionState === 'connecting' ? 'warn' : 'danger'}`}>{connectionState === 'connected' ? 'Live updates connected' : connectionState === 'connecting' ? 'Connecting · polling active' : 'Live updates offline · polling active'}</span>
            <span className="small muted">Last refreshed {ticketsLoaded && lastRefreshAt ? lastRefreshAt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—'}</span>
            {ticketsLoaded && <span className={`badge ${newTicketCount ? 'warn' : 'info'}`}>{newTicketCount ? `${newTicketCount} new` : 'No new'}</span>}
            <button type="button" className="secondary" aria-pressed={soundEnabled} onClick={() => enableSound().catch(() => {})}>{soundEnabled ? 'Sound enabled' : 'Enable sound'}</button>
            <button type="button" className="secondary" onClick={() => { setNewTicketCount(0); loadTickets().catch(() => {}); }}>Refresh</button>
            <button type="button" className="secondary" onClick={() => window.print()}>Print</button>
          </div>
        </div>
        <div className="kds-controls">
          <div className="kds-filter-group">
            <span className="kds-filter-label" aria-hidden="true">Station</span>
            <div className="segmented kds-segmented" role="group" aria-label="Station">
              {allowedStations.map((item) => <button key={item.key || 'all'} type="button" className={`toggle-btn ${station === item.key ? 'on' : ''}`} aria-pressed={station === item.key} onClick={() => setStation(item.key)}>{item.label}</button>)}
            </div>
          </div>
          <div className="kds-filter-group">
            <span className="kds-filter-label" aria-hidden="true">View</span>
            <div className="segmented kds-segmented" role="group" aria-label="Ticket view">
              {VIEWS.map((item) => <button key={item.key} type="button" className={`toggle-btn ${view === item.key ? 'on' : ''}`} aria-pressed={view === item.key} onClick={() => setView(item.key)}>{item.label}</button>)}
            </div>
          </div>
        </div>
      </section>

      {selectionInitialized&&<BreakfastPreparationPanel station={station} scopeEnforced={stationScope!==null} allowSecondaryDrinks={stationScope!==null&&user?.role==='kitchen'} operator={scopedOperator}/>}

      {!!notice && <p className="notice-text">{notice}</p>}

      {!ticketsLoaded ? (
        <section className="section">
          {currentError ? (
            <p role="alert" className="error-text">Tickets unavailable. {currentError.message} Use Refresh to check again.</p>
          ) : <p role="status" className="muted">Loading tickets…</p>}
        </section>
      ) : view === 'all_day' ? (
        <section className="section kds-all-day">
          <div className="kds-section-head">
            <h2>All Day</h2>
            <span className="muted">{allDay.length} item groups</span>
          </div>
          <div className="kds-all-day-grid">
            {allDay.map((row) => (
              <article key={row.key} className="kds-all-day-row">
                <div><strong>{row.item}</strong><span>{row.station}</span></div>
                <div className="kds-all-day-counts">
                  <span>{row.total} total</span>
                  {!!row.held && <span>{row.held} held</span>}
                  {!!row.new && <span>{row.new} new</span>}
                  {!!row.started && <span>{row.started} started</span>}
                  {!!row.ready && <span>{row.ready} ready</span>}
                </div>
              </article>
            ))}
          </div>
          {!allDay.length && <p className="muted">No open kitchen items.</p>}
        </section>
      ) : view === 'lines' ? (
        <section className="section">
          <div className="kds-line-list">{visibleTickets.map(renderLine)}</div>
          {!visibleTickets.length && <p className="muted">No matching lines.</p>}
        </section>
      ) : (
        <section className="kds-ticket-grid">
          {grouped.map((ticket) => (
            <article key={ticket.key} className={`kds-ticket priority-${ticket.priority || 'normal'}${recipeLine?.order_id === ticket.order_id ? ' ticket-under-review' : ''}`}>
              <header className="kds-ticket-header">
                <div>
                  <h2>{ticket.order_no || `#${ticket.order_id}`}</h2>
                  <p>{sourceLabel(ticket)} · {ticket.table_label || 'No table'}{!ticket.is_room_breakfast && (' · '+(ticket.guest_name || 'Walk-in'))}</p>
                </div>
                <div className="kds-ticket-badges">
                  <span className={`badge ${badgeClass(ticket.priority)}`}>{ticket.priority || 'normal'}</span>
                  <span className={`badge ${ticketAgeClass(ticket.age_minutes)}`}>{formatDuration(ticket.age_minutes)}</span>
                </div>
              </header>
              <div className="kds-ticket-lines">{ticket.lines.map(renderLine)}</div>
            </article>
          ))}
          {!grouped.length && <section className="section"><p className="muted">No tickets in this view.</p></section>}
        </section>
      )}
      {recipeLine && canViewRecipe && <TicketRecipeDrawer key={recipeLine.line_id} line={recipeLine} operator={scopedOperator} onClose={() => { setRecipeLine(null); requestAnimationFrame(() => recipeOpener.current?.focus()); }} />}
      <ActionModal
        open={!!partialLine}
        title={`Mark ${partialLine?.item_name_snapshot || 'item'} partially ready`}
        description={`Enter the ready quantity. The full line contains ${partialLine?.quantity || 0}.`}
        fieldLabel="Ready quantity"
        inputType="number"
        min="1"
        max={Math.max(Number(partialLine?.quantity || 1) - 1, 1)}
        defaultValue={Math.max(Number(partialLine?.quantity || 1) - 1, 1)}
        required
        confirmLabel="Save partial readiness"
        tone="normal"
        onClose={() => setPartialLine(null)}
        onConfirm={(value) => handlePartialReady(partialLine, value)}
      />
    </div>
  );
}
