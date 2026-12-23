import { expect, test } from '@playwright/test';
import { ROLE_PERMISSION_FALLBACKS } from '../lib/permissions.js';

for (const [role, width] of [['kitchen', 1024], ['cafe', 768], ['kitchen', 390]]) {
  test(`${role} at ${width}px keeps independent ticket actions and partial correction safe`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const station = role === 'cafe' ? 'cafe' : 'kitchen';
    let first = { line_id: 17, order_id: 900, order_no: 'SAMPLE-900', item_name_snapshot: 'Sample Pasta', prep_station: station, kitchen_status: 'queued', quantity: 3 };
    const second = { line_id: 18, order_id: 901, order_no: 'SAMPLE-901', item_name_snapshot: 'Sample Soup', prep_station: station, kitchen_status: 'queued', quantity: 1 };
    let releaseStart;
    const waitingStart = new Promise(resolve => { releaseStart = resolve; });
    const writes = [];
    let partialRequests = 0;
    await page.route('**/api/**', async route => {
      const { pathname, searchParams } = new URL(route.request().url());
      if (pathname === '/api/kitchen/tickets') {
        const rows = [first, second].filter(row => !searchParams.get('station') || searchParams.get('station') === row.prep_station);
        return route.fulfill({ json: rows });
      }
      if (pathname === '/api/kitchen/lines/17/status') {
        const payload = route.request().postDataJSON(); writes.push(payload);
        if (payload.kitchen_status === 'in_progress' && !payload.ready_quantity) {
          await waitingStart; first = { ...first, kitchen_status: 'in_progress' }; return route.fulfill({ json: { ok: true } });
        }
        if (payload.item_readiness === 'partial') {
          partialRequests++;
          if (partialRequests === 1) return route.fulfill({ status: 422, json: { detail: 'Sample correction needed' } });
          first = { ...first, ready_quantity: payload.ready_quantity }; return route.fulfill({ json: { ok: true } });
        }
      }
      if (pathname === '/api/kitchen/stream') return route.fulfill({ contentType: 'text/event-stream', body: 'event: hello\ndata: {}\n\n' });
      return route.fulfill({ json: {
        '/api/auth/me': { id: 2, username: role, role, permissions: ROLE_PERMISSION_FALLBACKS[role] },
        '/api/kitchen/stream-ticket': { ticket: 'local-station-ticket' },
        '/api/sync/status': { database: { ok: true }, accounting_api: { ok: true } },
      }[pathname] ?? [] });
    });
    await page.goto('/kitchen?station=' + station);
    const firstLine = page.locator('.kds-line').filter({ hasText: 'Sample Pasta' });
    const secondLine = page.locator('.kds-line').filter({ hasText: 'Sample Soup' });
    const start = firstLine.getByRole('button', { name: 'Start', exact: true });
    await expect(start).toBeVisible();
    await start.click();
    await expect(start).toBeDisabled();
    await expect(firstLine.getByRole('button', { name: 'Ready', exact: true })).toBeDisabled();
    await expect(secondLine.getByRole('button', { name: 'Start', exact: true })).toBeEnabled();
    await start.evaluate(button => button.click());
    expect(writes).toHaveLength(1);
    releaseStart();
    await expect(firstLine.getByRole('button', { name: 'Ready', exact: true })).toHaveClass(/primary/);
    await firstLine.getByRole('button', { name: 'Partial', exact: true }).click();
    const modal = page.getByRole('dialog');
    const qty = modal.getByRole('spinbutton');
    await qty.fill('1');
    await modal.getByRole('button', { name: 'Save partial readiness' }).click();
    await expect(modal.getByText(/Sample correction needed/)).toBeVisible();
    await expect(qty).toHaveValue('1');
    await modal.getByRole('button', { name: 'Save partial readiness' }).click();
    await expect(modal).toHaveCount(0);
    await expect(firstLine.getByText('1/3 ready')).toBeVisible();
    expect(writes).toEqual([
      { kitchen_status: 'in_progress' },
      { kitchen_status: 'in_progress', item_readiness: 'partial', ready_quantity: 1 },
      { kitchen_status: 'in_progress', item_readiness: 'partial', ready_quantity: 1 },
    ]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width + 2);
  });
}
