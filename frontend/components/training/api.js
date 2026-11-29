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
function saveFile(text, name, type) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = document.createElement('a'); link.href = url; link.download = name; link.click();
  URL.revokeObjectURL(url);
}

export function downloadReport(value, name = 'POS-class-progress.json') {
  saveFile(JSON.stringify(value, null, 2), name, 'application/json');
}
export function downloadEmployeeReport(report, lessons) {
  const roles = { cashier: 'Cashier', kitchen: 'Kitchen & bar', manager: 'Shift supervisor' };
  const stages = { guided: 'Guided practice', assisted: 'Practice with help available', independent: 'Independent task', review: 'Knowledge check' };
  const status = row => row.status === 'passed' ? 'Passed' : row.status === 'passed_with_help' ? 'Completed with help' : 'In progress';
  const lines = ['HIDDEN OASIS POS TRAINING', report.learner.name + ' · ' + roles[report.learner.role], report.status,
    `${report.completed.length} of ${report.total} tasks and checks completed`, '', 'YOUR COURSE'];
  for (const lesson of lessons.filter(row => row.roles.includes(report.learner.role))) {
    lines.push(`${report.completed.includes(lesson.id) ? 'Complete' : 'To complete'} · ${lesson.title}`);
  }
  lines.push('', 'PRACTICE HISTORY');
  if (!report.history.length) lines.push('No practice attempts yet.');
  for (const row of report.history) {
    const title = lessons.find(lesson => lesson.id === row.lesson)?.title || row.lesson;
    lines.push(`${title} · ${stages[row.mode] || row.mode} · ${status(row)}`, `${row.started_at} · ${row.hints} help requests · ${row.checks} checks`);
    if (row.note) lines.push('Your note: ' + row.note);
  }
  if (report.reviews.length) {
    lines.push('', 'TRAINER FEEDBACK');
    for (const review of report.reviews) lines.push(`${review.reviewer} · ${review.decision === 'approved' ? 'Signed off' : 'More practice requested'}`, review.note);
  }
  lines.push('', 'Practice results only. Ask your trainer to review your work before live duty.');
  saveFile(lines.join('\n') + '\n', 'POS-training-progress.txt', 'text/plain;charset=utf-8');
}

export const practiceStorageKey = key => ENABLED ? `${key}:training:${attemptId()}` : key;
