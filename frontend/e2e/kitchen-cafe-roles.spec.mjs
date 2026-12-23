import { expect, test } from '@playwright/test';
import { ROLE_PERMISSION_FALLBACKS } from '../lib/permissions.js';

for (const role of ['kitchen', 'cafe']) {
  test(`${role} launch and ticket access on tablet`, async ({ page }) => {
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.route('**/api/**', async (route) => {
      const { pathname, searchParams } = new URL(route.request().url());
      if (pathname === '/api/kitchen/tickets' && searchParams.get('station') === 'cafe') {
        return route.fulfill({ json: [{ line_id: 7, order_id: 9, order_no: 'CAFE-9',
          item_name_snapshot: 'Iced Coffee', prep_station: 'cafe', kitchen_status: 'queued', quantity: 1 }] });
      }
      if (pathname === '/api/kitchen/stream') {
        return route.fulfill({ contentType: 'text/event-stream', body: 'event: hello\ndata: {}\n\n' });
      }
      return route.fulfill({ json: {
        '/api/auth/me': { id: 2, username: role, role, permissions: ROLE_PERMISSION_FALLBACKS[role] },
        '/api/kitchen/stream-ticket': { ticket: 'local-station-ticket' },
        '/api/sync/status': { database: { ok: true }, accounting_api: { ok: true } },
      }[pathname] ?? [] });
    });
    await page.goto('/pos');
    if (role === 'kitchen') {
      await expect(page.getByRole('heading', { name: 'Access Restricted' })).toBeVisible();
      await page.getByRole('link', { name: 'Open my workspace' }).click();
      await expect(page).toHaveURL(/\/kitchen$/);
      await expect(page.getByRole('link', { name: 'POS', exact: true })).toHaveCount(0);
    } else {
      await expect(page.getByRole('heading', { name: 'Open a Session' })).toBeVisible();
      const shortcut = page.getByRole('link', { name: /Café tickets/ });
      await expect(shortcut).toHaveAttribute('href', '/kitchen?station=cafe');
      await expect(shortcut).toHaveAttribute('target', '_blank');
      await page.goto('/kitchen?station=cafe');
      await expect(page.getByText('Iced Coffee')).toBeVisible();
    }
  });
}

test('owner can edit Barista workspace access from Settings without changing another role', async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  const saved = { kitchen: { tickets: true, terminal: false, recipes: true },
    cafe: { tickets: true, terminal: true, recipes: true },
    barista: { tickets: true, terminal: true, recipes: true } };
  const writes = [];
  await page.route('**/api/**', async (route) => {
    const { pathname } = new URL(route.request().url());
    if (pathname === '/api/system-settings/role-access' && route.request().method() === 'GET') {
      return route.fulfill({json: { roles: saved, can_edit: true }});
    }
    if (pathname === '/api/system-settings/role-access/barista' && route.request().method() === 'PUT') {
      const access = route.request().postDataJSON();
      writes.push(access);
      return route.fulfill({json: { role: 'barista', access }});
    }
    const fixture = pathname === '/api/auth/me' ? { id: 1, username: 'training-owner', role: 'owner', permissions: ['*'] }
      : pathname === '/api/sync/status' ? { database: { ok: true }, accounting_api: { ok: true } } : {};
    return route.fulfill({json: fixture});
  });
  await page.goto('/settings');
  const barista = page.getByRole('group', { name: 'Barista', exact: true });
  await barista.getByRole('checkbox', { name: /POS terminal/ }).uncheck();
  await barista.getByRole('button', { name: 'Save Barista access' }).click();
  await expect(page.getByText(/Barista access saved/)).toBeVisible();
  await expect(page.getByRole('group', { name: 'Café', exact: true }).getByRole('checkbox', { name: /POS terminal/ })).toBeChecked();
  expect(writes).toEqual([{ tickets: true, terminal: false, recipes: true }]);
});

test('café station never accepts stale All results after switching', async ({page}) => {
  const requested = [];
  await page.route('**/api/**', async route => {
    const {pathname, searchParams}=new URL(route.request().url());
    if(pathname==='/api/kitchen/tickets'){
      const station=searchParams.get('station');
      requested.push(station);
      if(!station) await new Promise(resolve=>setTimeout(resolve,800));
      return route.fulfill({json:[{line_id:station==='cafe'?7:8, order_id:9,order_no:'SYNTHETIC-9',
          item_name_snapshot:station==='cafe'?'Iced Coffee':'Kitchen Pasta',prep_station:station==='cafe'?'cafe':'kitchen',
          kitchen_status:'queued',quantity:1}]});
    }
    if(pathname==='/api/kitchen/stream') return route.fulfill({contentType:'text/event-stream',body:'event: hello\ndata: {}\n\n'});
    return route.fulfill({json: {
      '/api/auth/me':{id:2,username:'cafe',role:'cafe',permissions:ROLE_PERMISSION_FALLBACKS.cafe},
      '/api/kitchen/stream-ticket':{ticket:'local-station-ticket'},
      '/api/sync/status':{database:{ok:true},accounting_api:{ok:true}},
    }[pathname]??[]});
  });
  await page.goto('/kitchen');
  await expect(page.getByText('Iced Coffee')).toBeVisible();
  expect(requested.every(station=>station==='cafe')).toBeTruthy();
  await page.getByRole('button',{name:'All',exact:true}).click();
  await expect.poll(()=>requested.includes(null)).toBeTruthy();
  await page.getByRole('button',{name:'Cafe',exact:true}).click();
  await expect(page.getByText('Iced Coffee')).toBeVisible();
  await page.waitForTimeout(1100);
  await expect(page.getByText('Kitchen Pasta')).toHaveCount(0);
});
