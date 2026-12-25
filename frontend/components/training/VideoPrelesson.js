'use client';
import { useEffect, useState } from 'react';
import { trainingApi } from './api';

export function TrainingVideo({ video, onEnded }) {
  const [failed, setFailed] = useState(false);
  return <div className="training-video-frame">
    <video key={video.revision} controls playsInline preload="metadata" onEnded={onEnded}
      onError={() => setFailed(true)} aria-label={video.title + ' demonstration'}
      src={'/api/training/' + (video.reference ? 'companion/' : 'video/') + encodeURIComponent(video.lesson) + '?rev=' + encodeURIComponent(video.revision)} />
    {failed && <p role="alert">This video could not be opened. Ask your trainer to check the approved local media package.</p>}
    <p className="training-small">Sample app demonstration only. Player controls include full screen. No live guest, payment or inventory information should appear.</p>
  </div>;
}
export default function VideoPrelesson({ video, lesson, open, busy, practiceUnlocked = true, refreshPermission }) {
  const [state, setState] = useState(null);
  const [ended, setEnded] = useState(false);
  const [answers, setAnswers] = useState({});
  const [note, setNote] = useState('');
  const [error, setError] = useState('');
  const [working, setWorking] = useState(false);
  const [showVideo, setShowVideo] = useState(true);
  const path = '/prelesson/' + encodeURIComponent(video.lesson);
  useEffect(() => { trainingApi(path).then(setState).catch(e => setError(e.message)); }, [path, video.revision]);
  async function act(action) {
    setWorking(true); setError('');
    try { await action(); } catch (e) { setError(e.message); } finally { setWorking(false); }
  }
  return <section className="training-prelesson">
    <p className="training-eyebrow">Watch → Check understanding → Practice → Feedback</p>
    {error && <p role="alert" className="training-error">{error}</p>}
    {!state && !error && <p role="status">Opening pre-lesson…</p>}
    {showVideo && <><h3>1. Watch the real app workflow</h3><TrainingVideo video={video} onEnded={() => setEnded(true)} /></>}
    {state && !state.acknowledged && <button className="training-primary" disabled={!ended || working} onClick={() => act(async () => {setState(await trainingApi(path + '/acknowledge', { revision: video.revision }));setShowVideo(false);})}>I finished watching — questions</button>}
    {state && !!state.acknowledged && !state.passed && <><h3>2. Check understanding</h3><p>Answer both situations. The check is scored separately from the practical task.</p>
      <form onSubmit={e => {e.preventDefault();act(async () => {const result = await trainingApi(path + '/check', { revision: video.revision, answers });setNote(result.feedback);if(result.passed) {setState({...state,passed:1});setShowVideo(false);}});}}>
        {state.questions.map(row => <fieldset className="training-question" key={row.id}><legend>{row.question}</legend>{row.choices.map(choice => <label key={choice.id}><input type="radio" name={'question-' + row.id} checked={answers[row.id] === choice.id} onChange={() => setAnswers({...answers,[row.id]:choice.id})}/><span>{choice.text}</span></label>)}</fieldset>)}
        <button className="training-primary" disabled={working || state.questions.some(row => !answers[row.id])}>Check my answers</button>
      </form></>}
    {note && <p role="status">{note}</p>}
    {state?.passed ? <><h3>3. Independent practice</h3><p>Open a fresh sample task. The video closes and the coach does not reveal the answers. Your saved actions determine the result.</p><>{!practiceUnlocked&&<><p role="status">Questions passed. Ask your supervisor to open this practice.</p>{refreshPermission&&<button disabled={working||busy} onClick={refreshPermission}>Check permission</button>}</>}</><button className="training-primary" disabled={working || busy || !practiceUnlocked} onClick={() => open(lesson.kind === 'read' ? 'review' : 'independent')}>Start {lesson.kind === 'read' ? 'independent review' : 'practice'}</button></> : null}
    {state?.acknowledged ? <button className="training-text-button" type="button" onClick={() => setShowVideo(v => !v)}>{showVideo ? 'Close video' : 'Watch again'}</button> : null}
    <p className="training-small">Watching acknowledgment records your declaration only; it does not certify attention or competency. The trainer reviews practice evidence separately.</p>
  </section>;
}
