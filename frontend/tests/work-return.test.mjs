import test from 'node:test';
import assert from 'node:assert/strict';
import { authUrl, operatorKey, workDestination } from '../lib/workReturn.mjs';

const routes = ['/dashboard','/pos','/kitchen','/account','/recipes'].map(href => ({ href }));
const staff = { id: 401, role:'staff' };
const kitchen = {id:402,role:'kitchen'};
const open = (user, path) => user.role === 'kitchen' && ['/recipes','/kitchen'].includes(path);
const destination = (user, search) => workDestination(user, search, routes, open, () => '/kitchen');
test('direct task entry survives sign-in and required password change', () => {
  for (const path of ['/after-hours','/reception-breakfast']) {
    const login = authUrl('/login', {pathname:path,search:''}, routes);
    assert.equal(login, '/login?next=' + encodeURIComponent(path));
    const change = destination({...staff,must_change_password:true}, login.slice(6));
    assert.equal(change, '/change-password?next=' + encodeURIComponent(path));
    assert.equal(destination(staff, change.slice(change.indexOf('?'))), path);
  }
});
test('station query survives direct URL and a role fallback never grants cashier navigation', () => {
  const login = authUrl('/login', {pathname:'/kitchen',search:'?station=cafe&view=active'}, routes);
  assert.equal(destination(kitchen, login.slice(6)), '/kitchen?station=cafe&view=active');
  assert.equal(destination(kitchen, '?next=/pos'), '/kitchen');
  assert.equal(destination(staff, '?next=/kitchen'), '/account');
  assert.equal(destination(kitchen, '?next=/after-hours'), '/kitchen');
  assert.equal(destination(staff, ''), '/account');
});
test('unrecognized, nested or ambiguous returns use the employee landing screen', () => {
  for (const target of ['//elsewhere.invalid','/after-hours?next=/pos','https://elsewhere.invalid',
    '/after-hours#p','/after-hours/anything','/login','/change-password','/unknown','/%2Fnot-local']) {
    assert.equal(destination(staff, '?next=' + encodeURIComponent(target)), '/account');
  }
  assert.equal(destination(staff, '?next=/after-hours&next=/reception-breakfast'), '/account');
});
test('the account precondition changes on either operator or session version', () => {
  assert.notEqual(operatorKey(staff), operatorKey(kitchen));
  assert.notEqual(operatorKey(staff), operatorKey({...staff,session_version:2}));
});
