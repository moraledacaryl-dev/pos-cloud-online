'use client';
import RestartTraining from "./RestartTraining";
import Link from 'next/link';
import TrainingDialog from '../../components/training/TrainingDialog';
import { useEffect, useState } from 'react';
import { ENABLED, trainingApi, rememberAttempt, downloadEmployeeReport } from '../../components/training/api';

const MODES = [['guided', '1. Learn the task', 'Follow the steps beside the POS screen.'],
  ['assisted', '2. Practise', 'Try a fresh task. Help is available when you need it.'],
  ['independent', '3. Try on your own', 'Complete another task without step-by-step help.']];
function done(history, id, mode) {
  return history?.some(row => row.lesson === id && (row.mode === mode || mode === 'independent' && row.mode === 'review') && row.status === 'passed' && !((mode === 'independent') && row.mode !== 'review' && row.hints));
}
function status(history, id) {
  if (history?.some(row => row.lesson === id && row.mode === 'review' && row.status === 'passed')) return 'Knowledge check passed';
  if (done(history, id, 'independent')) return 'Independent task passed';
  if (done(history, id, 'assisted')) return 'Ready to try independently';
  if (done(history, id, 'guided')) return 'Ready to practise';
  if (history?.some(row => row.lesson === id)) return 'In progress';
  return 'Not started';
}

export default function TrainingHome() {
  const [catalogue, setCatalogue] = useState(null);
  const [profile, setProfile] = useState(null);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [newPerson, setNewPerson] = useState(false);
  const [form, setForm] = useState({ name: '', pin: '', role: 'cashier' });
  const [selected, setSelected] = useState('');
  const [search, setSearch] = useState('');
  const [module, setModule] = useState('all');
  const [showHistory, setShowHistory] = useState(false);
  const [statusFilter, setStatusFilter] = useState('all');
  async function refresh() {
    const course = await trainingApi('/catalogue'); setCatalogue(course);
    try { setProfile(await trainingApi('/me')); } catch { setProfile(null); }
    setReady(true);
  }
  useEffect(() => { if (ENABLED) refresh().catch(e => { setError(e.message); setReady(true); }); }, []);
  async function perform(action) {
    setBusy(true); setError('');
    try { await action(); } catch (e) { setError(e.message); } finally { setBusy(false); }
  }
  async function open(mode) {
    const attempt = await trainingApi('/start', { lesson: selected, mode });
    rememberAttempt(attempt.id); window.location.assign(attempt.route);
  }
  const lessons = catalogue?.lessons.filter(row => row.roles.includes(profile?.learner.role)) || [];
  const lesson = lessons.find(row => row.id === selected);
  const completed = profile?.completed || [];
  const nextLesson = lessons.find(row => !completed.includes(row.id));
  const visibleLessons = lessons.filter(row => (module === 'all' || row.module === module) && `${row.title} ${row.rule}`.toLowerCase().includes(search.trim().toLowerCase()) && (statusFilter === 'all' || (statusFilter === 'passed' ? completed.includes(row.id) : !completed.includes(row.id))));
  const activeHistory = profile?.history.filter(row => row.version === catalogue?.version) || [];
  if (!ENABLED) return <main className="training-home"><h1>POS Training</h1><p>Open this course from the separate POS Training application.</p></main>;
  return <main className="training-home">
    <header className="training-header"><Link href="/training" className="training-brand"><span aria-hidden="true">HO</span><strong>POS Training</strong></Link><span className="practice-label">Practice only</span></header>
    <div className="training-intro"><p className="training-eyebrow">Hidden Oasis · Staff practice</p><h1>{profile ? `Your POS course` : 'Get ready for your shift.'}</h1><p>{profile ? `${profile.learner.name} · ${catalogue?.roles[profile.learner.role]}` : 'Learn the screen, practise the task, then try it on your own. Your work stays on this computer.'}</p></div>
    {error && <div role="alert" className="training-error">{error}<button onClick={() => setError('')} aria-label="Dismiss message">×</button></div>}
    {!ready && <p role="status">Opening your course…</p>}
    {ready && !catalogue && <button onClick={() => perform(refresh)}>Try opening the course again</button>}
    {ready && catalogue && !profile && <section className="training-entry"><div><h2>{newPerson ? 'Start a practice profile' : 'Continue your practice'}</h2><p>Use your practice name and a passcode of at least six characters. Your trainer can help if you forget it.</p><form onSubmit={e => { e.preventDefault(); perform(async () => { await trainingApi(newPerson ? '/enrol' : '/sign-in', newPerson ? form : { name: form.name, pin: form.pin }); await refresh(); }); }}>
      <label>Practice name<input required maxLength={60} value={form.name} autoComplete="username" onChange={e => setForm({ ...form, name: e.target.value })} /></label>
      {newPerson && <label>Your duty<select value={form.role} onChange={e => setForm({ ...form, role: e.target.value })}>{Object.entries(catalogue.roles).map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></label>}
      <label>Passcode<input type="password" required minLength={6} maxLength={64} autoComplete={newPerson ? 'new-password' : 'current-password'} value={form.pin} onChange={e => setForm({ ...form, pin: e.target.value })} /></label>
      <button className="training-primary" disabled={busy}>{busy ? 'Opening…' : newPerson ? 'Start my course' : 'Continue'}</button></form><button className="training-text-button" onClick={() => { setNewPerson(!newPerson); setError(''); }}>{newPerson ? 'I already have a practice profile' : 'This is my first visit'}</button></div>
      <aside><h3>Use the practice records.</h3><p>You will see fictional guests, orders and money. Keep real guest details and live passwords out of this application.</p><h3>You can stop and return.</h3><p>Saved work and earlier results stay here. Use the same practice name and passcode next time.</p></aside></section>}
    {profile && <>
      <section className="training-progress"><div><strong>{completed.length} of {profile.total}</strong><span>tasks and checks completed</span></div><progress value={completed.length} max={profile.total} aria-label="Course progress" /><span>{profile.status}</span></section>
      {profile.reviews?.[0] && <section className="training-review-note"><h2>Trainer feedback</h2><p>{profile.reviews[0].note}</p><span>{profile.reviews[0].reviewer}</span></section>}
      {profile.attempt?.status !== "active" && nextLesson && <section className="training-continue"><div><span className="training-eyebrow">Your next step</span><h2>{nextLesson.title}</h2><p>Learn the task, practise, then try on your own.</p></div><button className="training-primary" disabled={busy} onClick={() => setSelected(nextLesson.id)}>Start next lesson</button></section>}
      {profile.attempt && <section className="training-continue"><div><span className="training-eyebrow">{profile.attempt.status === 'active' ? 'Your current task' : 'Last practice'}</span><h2>{profile.attempt.title}</h2><p>{profile.attempt.mode === 'review' ? 'Knowledge check' : profile.attempt.mode === 'independent' ? 'Independent task' : profile.attempt.mode === 'guided' ? 'Guided practice' : 'Practice with help available'}</p></div><button className="training-primary" disabled={busy} onClick={() => perform(async () => { const attempt = await trainingApi('/resume', { id: profile.attempt.id }); rememberAttempt(attempt.id); window.location.assign(attempt.route); })}>{profile.attempt.status === 'active' ? 'Continue task' : 'Review saved work'}</button></section>}
      <div className="training-course-layout"><nav aria-label="Course modules" className="training-modules"><button className={module === 'all' ? 'selected' : ''} aria-current={module === 'all' ? 'page' : undefined} onClick={() => setModule('all')}>All lessons <span>{lessons.length}</span></button>{Object.entries(catalogue.modules).filter(([id]) => lessons.some(l => l.module === id)).map(([id, title]) => { const rows = lessons.filter(l => l.module === id); return <button key={id} className={module === id ? 'selected' : ''} aria-current={module === id ? 'page' : undefined} onClick={() => setModule(id)}><span className="module-letter" aria-hidden="true">{id}</span><span>{title}<small>{rows.filter(l => completed.includes(l.id)).length}/{rows.length} completed</small></span></button>; })}</nav>
      <section><div className="training-course-heading"><h2>{module === 'all' ? 'Your lessons' : catalogue.modules[module]}</h2><label className="training-search">Find a lesson<input type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder="Search payments, closing, rooms…" /></label></div><label className="training-status-filter">Show lessons<select aria-label="Show lessons" value={statusFilter} onChange={e => setStatusFilter(e.target.value)}><option value="all">All statuses</option><option value="remaining">Still to finish</option><option value="passed">Passed</option></select></label><p className="training-match-count" role="status">{visibleLessons.length} matching lessons</p><div className="training-lessons">{visibleLessons.map(row => <button key={row.id} className={`training-lesson-card ${completed.includes(row.id) ? 'completed' : ''}`} onClick={() => setSelected(row.id)}><span className="module-letter" aria-hidden="true">{row.module}</span><span><strong>{row.title}</strong><small>{status(activeHistory, row.id)}</small></span><span aria-hidden="true">{completed.includes(row.id) ? '✓' : '→'}</span></button>)}</div>{!visibleLessons.length && <p>No matching lessons. Try another word or clear the search.</p>}</section></div>
      <section className="training-history"><button aria-expanded={showHistory} onClick={() => setShowHistory(!showHistory)}>{showHistory ? 'Hide practice history' : 'Practice history'}</button>{showHistory && <ul>{profile.history.map(row => <li key={row.id}><span><strong>{catalogue.lessons.find(l => l.id === row.lesson)?.title || row.lesson}</strong><small>{row.mode} · {row.status === 'passed' ? 'Passed' : row.status === 'passed_with_help' ? 'Completed with help' : 'In progress'}</small></span><button disabled={busy} onClick={() => perform(async () => { const attempt = await trainingApi('/resume', { id: row.id }); rememberAttempt(attempt.id); window.location.assign(attempt.route); })}>Open saved work</button></li>)}{!profile.history.length && <li>Your first practice will appear here.</li>}</ul>}</section>
      <footer className="training-footer"><RestartTraining name={profile.learner.name} onRestart={async () => { await trainingApi("/restart", {confirmation:"RESTART"}); sessionStorage.removeItem("pos-training-attempt"); localStorage.removeItem("pos-training-attempt"); }}/><button onClick={() => perform(async () => downloadEmployeeReport(await trainingApi('/report'), catalogue.lessons))}>Save my progress report</button><button onClick={() => perform(async () => { await trainingApi('/sign-out', {}); sessionStorage.removeItem('pos-training-attempt'); setProfile(null); setForm({ name: '', pin: '', role: 'cashier' }); })}>Sign out</button><Link href="/training/trainer">Trainer review</Link></footer>
    </>}
    {!profile && <footer className="training-footer"><Link href="/training/trainer">Trainer review</Link></footer>}
    {lesson && <TrainingDialog label="Lesson overview" onClose={() => setSelected('')}><section className="training-lesson-overview"><button className="training-close" onClick={() => setSelected('')} aria-label="Close lesson overview">×</button><p className="training-eyebrow">{catalogue.modules[lesson.module]}</p><h2>{lesson.title}</h2><p className="training-rule">{lesson.rule}</p><p>{lesson.problem}</p><div className="training-stages">{(lesson.kind === 'read' ? [['review', 'Knowledge check', 'Open the assigned screen, read the situation, and answer one work question.']] : MODES).map(([mode, title, text]) => { const enabled = mode === 'review' || mode === 'guided' || mode === 'assisted' && done(activeHistory, lesson.id, 'guided') || mode === 'independent' && done(activeHistory, lesson.id, 'assisted'); return <article key={mode}><h3>{title}</h3><p>{text}</p><button disabled={!enabled || busy} className={enabled ? 'training-primary' : ''} onClick={() => perform(() => open(mode))}>{done(activeHistory, lesson.id, mode) ? 'Repeat' : 'Start'} {mode === 'review' ? 'knowledge check' : mode === 'guided' ? 'guided practice' : mode === 'assisted' ? 'practice' : 'independent task'}</button></article>; })}</div>{lesson.module === 'J' && <p>Complete your earlier independent tasks before starting the final shift.</p>}</section></TrainingDialog>}
  </main>;
}
