export const ENABLED = process.env.NEXT_PUBLIC_POS_TRAINING === '1';
export function attemptId() {
  return typeof window === 'undefined' ? '' : sessionStorage.getItem('pos-training-attempt') || '';
}
export function rememberAttempt(id) { sessionStorage.setItem('pos-training-attempt', id); }
export async function trainingApi(path, body, extraHeaders = {}) {
  const response = await fetch('/api/training' + path, {
    method: body === undefined ? 'GET' : 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'HiddenOasisPOSTraining',
      'X-POS-Training-Attempt': attemptId(), ...extraHeaders },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Check the entered details and try again.');
  return data;
}
export function downloadReport(value, name = 'POS-training-progress.json') {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: 'application/json' }));
  const link = document.createElement('a'); link.href = url; link.download = name; link.click();
  URL.revokeObjectURL(url);
}

export const practiceStorageKey = key => ENABLED ? `${key}:training:${attemptId()}` : key;
