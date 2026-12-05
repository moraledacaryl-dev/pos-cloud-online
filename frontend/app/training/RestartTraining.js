"use client";
import { useEffect, useRef, useState } from "react";

export default function RestartTraining({ name, onRestart }) {
  const [open, setOpen] = useState(false);
  const [confirmation, setConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const dialog = useRef(null);
  const trigger = useRef(null);
  useEffect(() => {
    if (!open) return;
    const node = dialog.current;
    const button = trigger.current;
    node?.showModal();
    return () => { node?.close(); button?.focus(); };
  }, [open]);
  return <>
    <button ref={trigger} type="button" className="training-text-button" onClick={() => { setConfirmation(""); setError(""); setOpen(true); }}>Start over from the beginning</button>
    <dialog ref={dialog} className="course-restart-dialog" aria-label="Restart all my training" onCancel={event => { event.preventDefault(); if (!busy) setOpen(false); }}>
      <form onSubmit={async event => {
        event.preventDefault(); if (busy || confirmation !== "RESTART") return;
        setBusy(true); setError("");
        try { await onRestart(); window.location.replace("/training"); }
        catch (cause) { setError((cause).message || "Training could not restart. Your saved work has been kept."); setBusy(false); }
      }}>
        <h2>Restart all your training?</h2>
        <p><strong>{name}</strong>, your lessons, checks and unfinished training return to the beginning. Your login and assigned role stay the same. Other learners are unaffected.</p>
        <p>The previous run is archived. Fresh lessons use new fictional practice records.</p>
        <label>Type RESTART to confirm<input autoComplete="off" spellCheck={false} value={confirmation} onChange={event => setConfirmation(event.target.value)} disabled={busy} /></label>
        {error && <p role="alert">{error}</p>}
        <div className="course-restart-actions"><button type="button" disabled={busy} onClick={() => setOpen(false)}>Keep my progress</button><button className="training-primary" disabled={busy || confirmation !== "RESTART"}>{busy ? "Restarting…" : "Restart my training"}</button></div>
      </form>
    </dialog>
  </>;
}
