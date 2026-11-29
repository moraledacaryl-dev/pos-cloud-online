'use client';
import { useEffect, useRef } from 'react';
export default function TrainingDialog({ label, onClose, children }) {
  const ref = useRef(null);
  useEffect(() => {
    const previous = document.activeElement;
    const dialog = ref.current;
    dialog.showModal();
    return () => { dialog.close(); previous?.focus(); };
  }, []);
  return <dialog ref={ref} className="training-native-dialog" aria-label={label} onCancel={event => { event.preventDefault(); onClose(); }}>{children}</dialog>;
}
