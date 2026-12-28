import { test, expect } from '@playwright/test';

test('owner can enable breakfast drinks only for a kitchen employee', async ({ page }) => {
  const roles = [
    { id: 1, code: 'owner', name: 'Owner' },
    { id: 2, code: 'manager', name: 'Manager' },
    { id: 3, code: 'cashier', name: 'Cashier' },
    { id: 4, code: 'kitchen', name: 'Kitchen' },
    { id: 5, code: 'cafe', name: 'Café' },
    { id: 6, code: 'barista', name: 'Barista' },
  ];
  const writes = [];
  await page.route('**/api/**', async route => {
    const { pathname } = new URL(route.request().url());
    if (route.request().method() !== 'GET') {
      writes.push(pathname);
      return route.fulfill({ status: 403, json: {} });
    }
    return route.fulfill({ json: {
      '/api/auth/me': { id: 1, username: 'synthetic-owner', role: 'owner', permissions: ['*'] },
      '/api/auth/roles': roles,
      '/api/auth/users': [],
      '/api/integrations/staff/identities': [],
      '/api/integrations/staff/user-links': [],
      '/api/sync/status': { database: { ok: true }, accounting_api: { ok: true } },
    }[pathname] ?? [] });
  });
  await page.goto('/users');
  await page.getByText('Add a POS user', { exact: true }).click();
  await page.getByLabel('Primary Role').selectOption('kitchen');
  const cafe = page.getByRole('button', { name: 'Café · Breakfast drinks only', exact: true });
  const barista = page.getByRole('button', { name: 'Barista · Breakfast drinks only', exact: true });
  await expect(cafe).toBeEnabled();
  await expect(barista).toBeEnabled();
  await expect(page.getByRole('button', { name: 'Kitchen', exact: true })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Manager', exact: true })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Cashier', exact: true })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Owner', exact: true })).toBeDisabled();
  await cafe.click();
  await expect(cafe).toHaveAttribute('aria-pressed', 'true');
  await cafe.click();
  await expect(cafe).toHaveAttribute('aria-pressed', 'false');
  expect(writes).toEqual([]);
});

test('owner enrolls a linked staff identity without receiving a password', async ({ page }) => {
  let enrolled = false;
  const writes = [];
  await page.route('**/api/**', async route => {
    const { pathname } = new URL(route.request().url());
    if (pathname === '/api/auth/users/enroll-staff' && route.request().method() === 'POST') {
      writes.push(route.request().postDataJSON());
      enrolled = true;
      return route.fulfill({ json: { id: 28, username: 'synth-28', role: 'staff', staff_identity_id: 18, linked: true, must_change_password: true, credential_delivery: 'owner_reset', requires_owner_reset: true } });
    }
    if (route.request().method() !== 'GET') return route.fulfill({ status: 403, json: {} });
    const identity = { id: 18, employee_code: 'SYNTH-28', display_name: 'Fictional Staff', active: true, linked_user_id: enrolled ? 28 : null };
    return route.fulfill({ json: {
      '/api/auth/me': { id: 1, username: 'synthetic-owner', role: 'owner', permissions: ['*'] },
      '/api/auth/roles': [{ id: 5, code: 'staff', name: 'Staff (login only)' }],
      '/api/auth/users': enrolled ? [{id:28, username:'synth-28',full_name:'Fictional Staff',role:'staff',is_active:true,must_change_password:true}] : [],
      '/api/integrations/staff/identities': [identity],
      '/api/integrations/staff/user-links': enrolled ? [{user_id:28,staff_identity_id:18,staff_identity:identity}] : [],
      '/api/sync/status': { database: { ok: true }, accounting_api: { ok: true } },
    }[pathname] ?? [] });
  });
  await page.goto('/users');
  await expect(page.getByRole('heading', { name: 'Create linked staff login' })).toBeVisible();
  await page.getByRole('combobox', { name: 'Staff', exact: true }).selectOption('18');
  await page.getByRole('combobox', { name: 'Work role', exact: true }).selectOption('staff');
  await page.getByRole('button', { name: 'Create linked login', exact: true }).click();
  await expect(page.getByText('Linked login created. Set a temporary password in Edit when staff start.')).toBeVisible();
  await expect(page.getByRole('combobox', { name: 'Staff', exact: true }).locator('option[value="18"]')).toHaveCount(0);
  await expect(page.getByLabel('Generated temporary password')).toHaveCount(0);
  expect(writes).toEqual([{staff_identity_id:18,role:'staff',breakfast_drinks:false,credential_delivery:'owner_reset'}]);
});

test('login-only staff sees account page and no POS checkout', async ({ page }) => {
  await page.route('**/api/**', async route => {
    const { pathname } = new URL(route.request().url());
    return route.fulfill({ json: {
      '/api/my-work': {tasks: []},
      '/api/auth/me': {id: 28, username: 'synthetic-worker', role: 'staff', permissions: []},
      '/api/sync/status': {database:{ok:true},accounting_api:{ok:true}},
    }[pathname] ?? [] });
  });
  await page.goto('/login');
  await expect(page).toHaveURL(/\/account$/);
  await expect(page.getByRole('heading',{name:'My POS tasks'})).toBeVisible();
  await expect(page.getByText('No tasks available')).toBeVisible();
  await expect(page.getByRole('link',{name:/Reception breakfast|After-hours sales/})).toHaveCount(0);
  await expect(page.getByRole('link',{name:'POS',exact:true})).toHaveCount(0);
  await page.goto('/pos');
  await expect(page.getByRole('heading',{name:'Access Restricted'})).toBeVisible();
});

test('owner edits a linked employee work role from Settings without changing role-wide access', async ({ page }) => {
  const writes = [];
  let role = 'kitchen';
  const links = [{user_id: 28, staff_identity_id: 18, staff_identity: { id: 18, display_name: 'Fictional Worker', active: true }}];
  const profiles = {kitchen:{tickets:true,terminal:false,recipes:true},barista:{tickets:true,terminal:true,recipes:true},cafe:{tickets:true,terminal:true,recipes:true}};
  await page.route('**/api/**', async route => {
    const {pathname} = new URL(route.request().url());
    if (pathname === '/api/auth/users/28/work-role' && route.request().method() === 'PUT') {
      writes.push(route.request().postDataJSON()); role = writes.at(-1).role;
      return route.fulfill({ json: {id:28,role,updated:true} });
    }
    if (route.request().method() !== 'GET') return route.fulfill({status:403,json:{}});
    return route.fulfill({json: {
      '/api/auth/me': {id:1,username:'fictional-owner',role:'owner',permissions:['*']},
      '/api/auth/users': [{id:28,role,is_active:true,username:'synth-28'},{id:1,role:'owner',is_active:true}],
      '/api/integrations/staff/user-links': links,
      '/api/system-settings': {accounting_sync:{},ui_preferences:{},receipt_profile:{}},
      '/api/system-settings/role-access': {roles:profiles,can_edit:true},
      '/api/sync/status': {database:{ok:true},accounting_api:{ok:true}},
    }[pathname] ?? []});
  });
  await page.goto('/settings');
  const section = page.locator('section').filter({has:page.getByRole('heading',{name:'Staff work roles',exact:true})});
  await expect(section.getByRole('heading',{name:'Staff work roles'})).toBeVisible();
  await section.getByLabel('Employee').selectOption('28');
  await expect(section.getByLabel('Work role')).toHaveValue('kitchen');
  const save = section.getByRole('button',{name:'Save staff work role'});
  await expect(save).toBeDisabled();
  await section.getByLabel('Work role').selectOption('kitchen_barista');
  await save.click();
  await expect(section.getByText('Work role saved. Staff may need to sign in again.')).toBeVisible();
  await expect(save).toBeDisabled();
  await section.getByLabel('Work role').selectOption('barista');
  await save.click();
  await expect(save).toBeDisabled();
  expect(writes).toEqual([{role:'kitchen_barista'},{role:'barista'}]);
});
