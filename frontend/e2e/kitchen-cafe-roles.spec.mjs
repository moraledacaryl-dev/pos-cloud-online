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


// The station choices are presentation filters, not new role grants. Verify
// the same routes and filter values in the compact toolbar without ticket writes.
for (const [role, width, height, routePath, defaultStation, defaultView] of [
  ['kitchen', 390, 844, '/kitchen?station=kitchen', 'Kitchen', 'Active'],
  ['kitchen_barista', 768, 1024, '/kitchen?station=cafe', 'Cafe', 'Active'],
  ['barista', 1024, 768, '/bar', 'Bar', 'Active'],
  ['owner', 1536, 864, '/expo', 'Expo', 'Ready'],
]) {
  test(`KDS toolbar ${role} at ${width} × ${height}: filters and aliases unchanged`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height });
    const permissions = role === 'kitchen_barista'
      ? [...new Set([...ROLE_PERMISSION_FALLBACKS.kitchen, ...ROLE_PERMISSION_FALLBACKS.barista])]
      : ROLE_PERMISSION_FALLBACKS[role];
    const requests = [];
    const writes = [];
    await page.route('**/api/**', async (route) => {
      const { pathname, searchParams } = new URL(route.request().url());
      if (pathname === '/api/kitchen/stream-ticket') return route.fulfill({ json: { ticket: 'synthetic-ticket' } });
      if (pathname === '/api/kitchen/stream') return route.fulfill({ contentType: 'text/event-stream', body: 'event: hello\ndata: {}\n\n' });
      if (route.request().method() !== 'GET') {
        writes.push(pathname);
        return route.fulfill({ status: 405, json: {} });
      }
      if (pathname === '/api/kitchen/tickets') {
        const station = searchParams.get('station');
        const statuses = searchParams.getAll('statuses');
        requests.push({ station, statuses });
        return route.fulfill({ json: [{
          line_id: 91, order_id: 801, order_no: 'SAMPLE-KDS-801', table_label: 'Sample table',
          item_name_snapshot: 'Sample family sharing platter with vegetables and calamansi dressing',
          note: 'Check the special instruction before starting preparation.',
          quantity: 12, prep_station: station || 'kitchen', kitchen_status: statuses[0] || 'queued',
        }] });
      }
      const fixture = {
        '/api/auth/me': { id: 2, username: role, role, permissions },
        '/api/sync/status': { database: { ok: true }, accounting_api: { ok: true } },
      };
      return route.fulfill({ json: fixture[pathname] ?? [] });
    });
    await page.goto(routePath);
    const toolbar = page.getByRole('region', { name: 'Ticket board controls' });
    await expect(toolbar).toBeVisible();
    const stations = toolbar.getByRole('group', { name: 'Station', exact: true });
    const views = toolbar.getByRole('group', { name: 'Ticket view', exact: true });
    await expect(stations.getByRole('button', { name: defaultStation, exact: true })).toHaveAttribute('aria-pressed', 'true');
    await expect(views.getByRole('button', { name: defaultView, exact: true })).toHaveAttribute('aria-pressed', 'true');
    await expect(stations.getByRole('button')).toHaveCount(5);
    await expect(views.getByRole('button')).toHaveCount(5);
    await expect(page.getByText('Sample family sharing platter with vegetables and calamansi dressing')).toBeVisible();
    await expect(page.getByText('Check the special instruction before starting preparation.')).toBeVisible();
    await expect(page.getByRole('button', { name: /^Recipe for Sample family sharing platter/ })).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath(`kds-toolbar-${role}-${width}.png`), animations: 'disabled' });
    for (const button of [...await stations.getByRole('button').all(), ...await views.getByRole('button').all()]) {
      const box = await button.boundingBox();
      expect(box).not.toBeNull();
      expect(box.height).toBeGreaterThanOrEqual(44);
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(width + 1);
    }
    for (const [label, value] of [['All', null], ['Kitchen', 'kitchen'], ['Cafe', 'cafe'], ['Bar', 'bar'], ['Expo', 'expo']]) {
      const choice = stations.getByRole('button', { name: label, exact: true });
      // Native button keyboard activation must also keep the selected state.
      await choice.focus();
      await choice.press('Enter');
      await expect(choice).toHaveAttribute('aria-pressed', 'true');
      await expect(stations.locator('button[aria-pressed="true"]')).toHaveCount(1);
      await expect.poll(() => requests.some((item) => item.station === value)).toBeTruthy();
    }
    for (const [label, expected] of [
      ['Active', ['queued', 'acknowledged', 'in_progress']],
      ['Held', ['held']],
      ['Ready', ['ready']],
      ['All Day', ['held', 'queued', 'acknowledged', 'in_progress', 'ready']],
      ['Line View', ['held', 'queued', 'acknowledged', 'in_progress', 'ready']],
    ]) {
      const choice = views.getByRole('button', { name: label, exact: true });
      await choice.click();
      await expect(choice).toHaveAttribute('aria-pressed', 'true');
      await expect(views.locator('button[aria-pressed="true"]')).toHaveCount(1);
      await expect.poll(() => requests.some((item) => item.station === 'expo' &&
        item.statuses.join(',') === expected.join(','))).toBeTruthy();
    }
    await expect(toolbar.getByRole('button', { name: 'Enable sound' })).toBeVisible();
    await expect(toolbar.getByRole('button', { name: 'Refresh' })).toBeVisible();
    await expect(toolbar.getByRole('button', { name: 'Print' })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width + 2);
    expect(writes).toEqual([]);
  });
}

for (const stations of [['kitchen'], ['cafe'], ['kitchen','cafe'], []]) {
  test('dual terminal links match assigned stations '+(stations.join('+')||'none'), async ({page})=>{
    await page.setViewportSize({width:1024,height:768});
    await page.route('**/api/**', route=>{
      const { pathname } = new URL(route.request().url());
      return route.fulfill({json: {
        '/api/auth/me': {id:22, username:'fictional-dual', role:'kitchen_barista',
          permissions: ROLE_PERMISSION_FALLBACKS.cafe, ticket_stations:stations},
        '/api/sync/status': { database:{ok:true}, accounting_api:{ok:true} },
      }[pathname] ?? []});
    });
    await page.goto('/pos');
    await expect(page.getByRole('heading',{name:'Open a Session'})).toBeVisible();
    for (const [station,label] of [['kitchen',/Kitchen tickets/],['cafe',/Café tickets/]]) {
      const link=page.getByRole('link',{name:label});
      if (stations.includes(station)) {
        await expect(link).toBeVisible();
        await expect(link).toHaveAttribute('href','/kitchen?station='+station);
      } else await expect(link).toHaveCount(0);
    }
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(1024);
  });
}
