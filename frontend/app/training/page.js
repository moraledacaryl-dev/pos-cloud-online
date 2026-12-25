'use client';
import Link from 'next/link';
import TrainingDialog from '../../components/training/TrainingDialog';
import VideoPrelesson, { TrainingVideo } from '../../components/training/VideoPrelesson';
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
  const [videos, setVideos] = useState([]);
  const [library, setLibrary] = useState(false);
  const [videoSelection, setVideoSelection] = useState(null);
  async function refresh() {
    const course = await trainingApi('/catalogue'); setCatalogue(course);
    setForm(old => course.roles[old.role] ? old : {...old, role: Object.keys(course.roles)[0] || ''});
    try { setProfile(await trainingApi('/me')); } catch { setProfile(null); setVideos([]); setReady(true); return; }
    try { setVideos((await trainingApi('/videos')).videos); } catch { setVideos([]); }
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
      <button className="training-primary" disabled={busy || !Object.keys(catalogue.roles).length}>{busy ? 'Opening…' : newPerson ? 'Start my course' : 'Continue'}</button></form><button className="training-text-button" onClick={() => { setNewPerson(!newPerson); setError(''); }}>{newPerson ? 'I already have a practice profile' : 'This is my first visit'}</button></div>
      <aside><h3>Use the practice records.</h3><p>You will see fictional guests, orders and money. Keep real guest details and live passwords out of this application.</p><h3>You can stop and return.</h3><p>Saved work and earlier results stay here. Use the same practice name and passcode next time.</p></aside></section>}
    {catalogue?.breakfast_owner_preview && <p className="training-rule" role="status">Owner preview only. Breakfast practice needs a trainer to open it. Do not assign this preview to staff.</p>}
    {profile && <>
      <nav aria-label="Training mode" className="training-mode-nav">
        <button type="button" aria-pressed={!library} onClick={() => {setLibrary(false);setVideoSelection(null);}}>Lessons</button><button type="button" aria-pressed={library} onClick={() => {setLibrary(true);setSelected('');}}>Video library</button>
        <button type="button" disabled={busy} onClick={() => perform(async () => {
          const practice = await trainingApi('/free/open', {});
          rememberAttempt(practice.id);
          window.location.assign(practice.route);
        })}>Free Practice</button>
        <small>Explore with sample orders, no grades. Your lessons stay as they are.</small>
      </nav>
      <section className="training-progress"><div><strong>{completed.length} of {profile.total}</strong><span>tasks and checks completed</span></div><progress value={completed.length} max={profile.total} aria-label="Course progress" /><span>{profile.status}</span></section>
      {profile.reviews?.[0] && <section className="training-review-note"><h2>Trainer feedback</h2><p>{profile.reviews[0].note}</p><span>{profile.reviews[0].reviewer}</span></section>}
      {profile.attempt && <section className="training-continue"><div><span className="training-eyebrow">{profile.attempt.status === 'active' ? 'Your current task' : 'Last practice'}</span><h2>{profile.attempt.title}</h2><p>{profile.attempt.mode === 'review' ? 'Knowledge check' : profile.attempt.mode === 'independent' ? 'Independent task' : profile.attempt.mode === 'guided' ? 'Guided practice' : 'Practice with help available'}</p></div><button className="training-primary" disabled={busy} onClick={() => perform(async () => { const attempt = await trainingApi('/resume', { id: profile.attempt.id }); rememberAttempt(attempt.id); window.location.assign(attempt.route); })}>{profile.attempt.status === 'active' ? 'Continue task' : 'Review saved work'}</button></section>}
      {library ? <section className="training-video-library"><h2>Video library · {catalogue.roles[profile.learner.role]}</h2><p>Refresh your memory in your assigned duty. A library view never counts as a passed lesson.</p><div className="training-lessons">{!videos.length && <p>Video catalogue unavailable. Ask your trainer to reopen the course.</p>}{videos.map(video => <button type="button" key={video.lesson} className="training-lesson-card" disabled={!video.published} onClick={() => setVideoSelection(video)}><span className="module-letter">{video.module}</span><span><strong>{video.title}</strong><small>{video.reference ? 'Extra video · no grades' : video.published ? 'Watch demonstration' : 'Not published'}</small></span></button>)}</div></section> : <div className="training-course-layout"><nav aria-label="Course modules" className="training-modules"><button className={module === 'all' ? 'selected' : ''} onClick={() => setModule('all')}>All lessons <span>{lessons.length}</span></button>{Object.entries(catalogue.modules).filter(([id]) => lessons.some(l => l.module === id)).map(([id, title]) => { const rows = lessons.filter(l => l.module === id); return <button key={id} className={module === id ? 'selected' : ''} onClick={() => setModule(id)}><span className="module-letter" aria-hidden="true">{id}</span><span>{title}<small>{rows.filter(l => completed.includes(l.id)).length}/{rows.length} completed</small></span></button>; })}</nav>
      <section><div className="training-course-heading"><h2>{module === 'all' ? 'Your lessons' : catalogue.modules[module]}</h2><label className="training-search">Find a lesson<input type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder="Search payments, closing, rooms…" /></label></div><div className="training-lessons">{lessons.filter(row => (module === 'all' || row.module === module) && `${row.title} ${row.rule}`.toLowerCase().includes(search.toLowerCase())).map(row => <button key={row.id} className={`training-lesson-card ${completed.includes(row.id) ? 'completed' : ''}`} onClick={() => setSelected(row.id)}><span className="module-letter" aria-hidden="true">{row.module}</span><span><strong>{row.title}</strong><small>{status(activeHistory, row.id)}</small></span><span aria-hidden="true">{completed.includes(row.id) ? '✓' : '→'}</span></button>)}</div>{!lessons.some(row => (module === 'all' || row.module === module) && `${row.title} ${row.rule}`.toLowerCase().includes(search.toLowerCase())) && <p>No matching lessons. Try another word or clear the search.</p>}</section></div>}
      <section className="training-history"><button aria-expanded={showHistory} onClick={() => setShowHistory(!showHistory)}>{showHistory ? 'Hide practice history' : 'Practice history'}</button>{showHistory && <ul>{profile.history.map(row => <li key={row.id}><span><strong>{catalogue.lessons.find(l => l.id === row.lesson)?.title || row.lesson}</strong><small>{row.mode} · {row.status === 'passed' ? 'Passed' : row.status === 'passed_with_help' ? 'Completed with help' : 'In progress'}</small></span><button disabled={busy} onClick={() => perform(async () => { const attempt = await trainingApi('/resume', { id: row.id }); rememberAttempt(attempt.id); window.location.assign(attempt.route); })}>Open saved work</button></li>)}{!profile.history.length && <li>Your first practice will appear here.</li>}</ul>}</section>
      <footer className="training-footer"><button onClick={() => perform(async () => downloadEmployeeReport(await trainingApi('/report'), catalogue.lessons))}>Save my progress report</button><button onClick={() => perform(async () => { await trainingApi('/sign-out', {}); sessionStorage.removeItem('pos-training-attempt'); setProfile(null); setForm({ name: '', pin: '', role: 'cashier' }); })}>Sign out</button><Link href="/training/trainer">Trainer review</Link></footer>
    </>}
    {!profile && <footer className="training-footer"><Link href="/training/trainer">Trainer review</Link></footer>}
    {lesson && <TrainingDialog label="Lesson overview" onClose={() => setSelected('')}><section className="training-lesson-overview"><button className="training-close" onClick={() => setSelected('')} aria-label="Close lesson overview">×</button><p className="training-eyebrow">{catalogue.modules[lesson.module]}</p><h2>{lesson.title}</h2>{videos.find(v => v.lesson === lesson.id)?.published ? <VideoPrelesson key={lesson.id+":"+videos.find(v => v.lesson === lesson.id).revision} video={videos.find(v => v.lesson === lesson.id)} lesson={lesson} open={mode => perform(() => open(mode))} busy={busy} practiceUnlocked={!lesson.id.startsWith("BF-") || Boolean(profile?.breakfast_preview?.some(row=>row.lesson===lesson.id && row.unlocked && row.revision===videos.find(v=>v.lesson===lesson.id).revision))} refreshPermission={()=>perform(refresh)}/> : <><p className="training-small">{lesson.id.startsWith('BF-') ? 'Owner preview only. Ask your trainer to open practice; video is not approved for staff.' : 'Video not published. Legacy guided training remains available for trainer-led review.'}</p><p className="training-rule">{lesson.rule}</p><p>{lesson.problem}</p><div className="training-stages">{(lesson.kind === 'read' ? [['review', 'Knowledge check', 'Open the assigned screen, read the situation, and answer one work question.']] : MODES).map(([mode, title, text]) => { const unlocked = !lesson.id.startsWith('BF-') || profile?.breakfast_preview?.some(row => row.lesson === lesson.id && row.unlocked); const enabled = unlocked && (mode === 'review' || mode === 'guided' || mode === 'assisted' && done(activeHistory, lesson.id, 'guided') || mode === 'independent' && done(activeHistory, lesson.id, 'assisted')); return <article key={mode}><h3>{title}</h3><p>{text}</p><button disabled={!enabled || busy} className={enabled ? 'training-primary' : ''} onClick={() => perform(() => open(mode))}>{done(activeHistory, lesson.id, mode) ? 'Repeat' : 'Start'} {mode === 'review' ? 'knowledge check' : mode === 'guided' ? 'guided practice' : mode === 'assisted' ? 'practice' : 'independent task'}</button></article>; })}</div></>}{lesson.module === 'J' && <p>Complete your earlier independent tasks before starting the final shift.</p>}</section></TrainingDialog>}
    {videoSelection && <TrainingDialog label="Video library demonstration" onClose={() => setVideoSelection(null)}><section className="training-lesson-overview"><button className="training-close" onClick={() => setVideoSelection(null)} aria-label="Close video">×</button><h2>{videoSelection.title}</h2>{videoSelection.reference && <p>{videoSelection.note}</p>}<TrainingVideo video={videoSelection}/><p>Quick refresher only — return to the assigned lesson for scoring.</p></section></TrainingDialog>}
  </main>;
}
