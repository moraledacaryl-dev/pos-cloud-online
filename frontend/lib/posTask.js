import {request} from './api';
import {operatorKey} from './workReturn.mjs';

export async function taskRequest(user, path, init = {}) {
  // The precondition stays with the original UI, including session refresh retries.
  try {
    return await request(path, {...init, headers:{...init.headers, 'X-POS-Operator':operatorKey(user)}});
  } catch (error) {
    if (error.status === 401 || (error.status === 409 && error.message?.startsWith('Account changed.'))) {
      window.dispatchEvent(new Event('pos:operator-changed'));
    }
    throw error;
  }
}
