'use client';
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { attemptId, rememberAttempt, trainingApi } from './api';
import TrainingDialog from './TrainingDialog';
import { flushPracticeWorkspace } from './usePracticeWorkspace';

function Marked({ children }) {
  const parts = children.split(/(Special Request|Pay Now|Exact cash|Received|Applied|Room charge|Paid|Ready|Served|Hold|Save Draft|Count & close|Assign Table|In progress|Menu Availability|Save Offline Draft)/g);
  return parts.map((part, index) => index % 2 ? <strong key={index}>{part}</strong> : part);
}
export default function PracticeCoach() {
  const [task, setTask] = useState(null);
  const [free, setFree] = useState(false);
  const [resetOpen, setResetOpen] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [expanded, setExpanded] = useState(true);
  const [help, setHelp] = useState(false);
  const [note, setNote] = useState('');
  const [answer, setAnswer] = useState('');
  const [step, setStep] = useState(0);
  const [saved, setSaved] = useState('');
  const loaded = useRef(false);
  const draftQueue = useRef(Promise.resolve());
  function saveDraft(value) {
    const pending = draftQueue.current.catch(() => {}).then(() => trainingApi('/draft', value));
    draftQueue.current = pending;
    return pending;
  }
  const [leaveOpen, setLeaveOpen] = useState(false);
  async function load() {
    const data = await trainingApi('/me');
    if (data.free_practice?.id === attemptId()) {
      setFree(true);
      return;
    }
    if (!data.attempt || data.attempt.id !== attemptId()) throw new Error('This practice changed in another tab. Return to your course and open the task you want to continue.');
    setTask(data.attempt); setNote(data.attempt.note); setAnswer(data.attempt.answer); setStep(data.attempt.step); loaded.current = true;
  }
  useEffect(() => { load().catch(e => setError(e.message)); }, []);
  useEffect(() => {
    if (!loaded.current || task?.status !== 'active') return undefined;
    setSaved('Saving…');
    const timer = setTimeout(() => {
      saveDraft({ note, answer, step }).then(() => setSaved('Saved')).catch(e => { setSaved('Not saved'); setError(e.message); });
    }, 450);
    return () => clearTimeout(timer);
  }, [note, answer, step, task?.status]);
  useEffect(() => {
    if (!task?.steps.length || task.status !== 'active') return undefined;
    const instruction = task.steps[Math.min(step, task.steps.length - 1)];
    const nodes = [...document.querySelectorAll('.training-practice button, .training-practice a, .training-practice label')]
      .filter(node => !node.closest('.training-coach') && !node.closest('.training-native-dialog') && node.getBoundingClientRect().width > 0);
    const node = nodes.find(n => { const text = n.textContent.trim(); return text.length > 2 && text.length < 40 && instruction.includes(text); });
    node?.classList.add('training-target');
    return () => node?.classList.remove('training-target');
  }, [task, step]);
  async function act(action) {
    setBusy(true); setError('');
    try { if (task?.status === 'active') { await flushPracticeWorkspace(); await saveDraft({ note, answer, step }); } await action(); }
    catch (e) { setError(e.message); } finally { setBusy(false); }
  }
  if (free) return <aside className="training-free-bar" aria-label="Free Practice">
    <div><span className="practice-label">Free Practice</span><p>Sample data only · No grades</p></div>
    <nav aria-label="Free Practice actions">
      <Link href="/training">Back to Lessons</Link>
      <button type="button" disabled={busy} onClick={() => { setError(''); setResetOpen(true); }}>Reset practice</button>
    </nav>
    {resetOpen && <TrainingDialog label="Reset Free Practice" onClose={() => { if (!busy) setResetOpen(false); }}>
      <h2>Reset the sample workspace?</h2>
      <p>This replaces the sample orders and drawer activity. It never changes your lesson progress.</p>
      {error && <p className="training-error" role="alert">{error}</p>}
      <div className="training-dialog-actions">
        <button type="button" disabled={busy} onClick={() => setResetOpen(false)}>Keep practicing</button>
        <button type="button" className="training-primary" disabled={busy} onClick={() => act(async () => {
          const practice = await trainingApi('/free/reset', {});
          rememberAttempt(practice.id);
          window.location.assign(practice.route);
        })}>Reset sample data</button>
      </div>
    </TrainingDialog>}
  </aside>;
  const passed = task && ['passed', 'passed_with_help'].includes(task.status);
  return <aside className={`training-coach ${expanded ? 'expanded' : 'collapsed'}`} aria-label="Practice instructions">
    <header><span className="practice-label">Practice only</span><button aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? 'Hide instructions' : 'Show instructions'}</button></header>
    <div className="training-coach-body">
      <button className="training-back training-text-button" onClick={() => setLeaveOpen(true)}>← My course</button>
      {error && <p role="alert" className="training-error">{error}</p>}
      {!task && !error && <p role="status">Opening your task…</p>}
      {task && <>
        <p className="training-eyebrow">{task.mode === 'review' ? 'Knowledge check' : task.mode === 'guided' ? 'Guided practice' : task.mode === 'assisted' ? 'Practice' : 'Independent task'}</p><h1>{task.title}</h1>
        <section className="training-task"><h2>Your task</h2><p>{task.task}</p></section>
        {!passed && task.steps.length > 0 && <section className="training-current-step"><p className="training-eyebrow">Step {Math.min(step + 1, task.steps.length)} of {task.steps.length}</p><p><Marked>{task.steps[Math.min(step, task.steps.length - 1)]}</Marked></p><div className="training-step-controls"><button disabled={step === 0 || busy} onClick={() => setStep(Math.max(0, step - 1))}>Back</button><button disabled={step >= task.steps.length - 1 || busy} onClick={() => setStep(Math.min(task.steps.length - 1, step + 1))}>Next step</button></div></section>}
        {task.rule && <p className="training-rule"><Marked>{task.rule}</Marked></p>}
        {!passed && <>
          {task.problem && <details><summary>If something goes wrong</summary><p>{task.problem}</p></details>}
          {!task.prelesson && <fieldset className="training-question"><legend>{task.question}</legend>{task.choices.map(choice => <label key={choice.id} className={answer === choice.id ? 'chosen' : ''}><input type="radio" name="training-answer" value={choice.id} checked={answer === choice.id} onChange={() => setAnswer(choice.id)} /><span>{choice.text}</span></label>)}</fieldset>}
          <details><summary>Leave a note for your trainer</summary><label className="training-note">What would you like to review?<textarea maxLength={2000} rows={4} value={note} onChange={e => setNote(e.target.value)} /></label><p className="training-small">Your note is saved for review. It is not scored by keywords.</p></details>
          <div className="training-save-status" role="status">{saved}</div>
          <button className="training-primary training-check" disabled={busy || (!task.prelesson && !answer)} onClick={() => act(async () => setTask(await trainingApi('/check', {})))}>{busy ? 'Checking…' : 'Check my work'}</button>
          {!!task.result?.checks?.length && <section aria-live="polite" className="training-result"><h2>{task.result.passed ? 'Task complete' : 'A few things to check'}</h2><p>{task.result.feedback}</p><ul>{task.result.checks.filter(row => !row.passed).map((row, index) => <li key={index}>{row.message}</li>)}</ul></section>}
          <button className="training-text-button" onClick={() => (task.mode === 'independent' || task.prelesson) ? setHelp(true) : act(async () => setTask(await trainingApi('/hint', {})))}>Show the steps</button>
        </>}
        {passed && <section className="training-passed" role="status"><span aria-hidden="true">✓</span><h2>{task.status === 'passed_with_help' ? 'Completed with help' : task.kind === 'read' ? 'Knowledge check passed' : 'Task passed'}</h2><p>{task.status === 'passed_with_help' ? 'Your work is saved. Start a fresh independent task when you are ready to try without the steps.' : 'Your saved practice passed this check.'}</p><Link className="training-primary" href="/training">Return to my course</Link></section>}
        <footer className="training-coach-footer"><button onClick={() => setLeaveOpen(true)}>Return to my course</button></footer>
      </>}
    </div>
    {help && <TrainingDialog label="Show independent task steps" onClose={() => setHelp(false)}><h2>Would you like the steps?</h2><p>Your work will stay saved. This attempt will count as completed with help; you can try a fresh independent task afterward.</p><div className="training-dialog-actions"><button onClick={() => setHelp(false)}>Keep trying</button><button className="training-primary" onClick={() => { setHelp(false); act(async () => setTask(await trainingApi('/hint', {}))); }}>Show the steps</button></div></TrainingDialog>}
    {leaveOpen && <TrainingDialog label="Return to your course" onClose={() => setLeaveOpen(false)}><h2>Return to your course?</h2><p>Saved POS records stay in this attempt. Save any open POS form before leaving it.</p><div className="training-dialog-actions"><button onClick={() => setLeaveOpen(false)}>Stay here</button><button className="training-primary" onClick={() => act(async () => window.location.assign('/training'))}>Return to course</button></div></TrainingDialog>}
  </aside>;
}
