import { mkdir } from 'node:fs/promises';
import { expect, test } from '@playwright/test';

for (const [name, width, height] of [['iPad landscape', 1024, 768], ['iPad portrait', 768, 1024], ['phone', 390, 844]]) {
  test(`kitchen recipe is read-only and dismissible on ${name}`, async ({ page }) => {
    const writes = [];
    const output = name === 'iPad landscape' ? process.env.TICKET_PREVIEWS : null;
    if (output) await mkdir(output, { recursive: true });
    const snapshot = async (file) => { if (output) await page.screenshot({path: `${output}/${file}.png`, animations: 'disabled', scale: 'device'}); };
    let recipeCalls = 0;
    await page.setViewportSize({ width, height });
    await page.route('**/api/**', async (route) => {
      const { pathname } = new URL(route.request().url());
      const method = route.request().method();
      if (method !== 'GET' && pathname !== '/api/kitchen/stream-ticket') writes.push(pathname);
      if (pathname === '/api/kitchen/stream') return route.fulfill({contentType:'text/event-stream', body:'event: hello\ndata: {}\n\n'});
      if (pathname === '/api/recipes/ticket/42') {
        recipeCalls++;
        return route.fulfill({ json: {
          service_steps: '1. Heat one labeled portion of prepared sauce.\n2. Toss with the pasta for this order.\n3. Plate, wipe the rim, then send to the pass.',
          service_ingredients: 'Cooked spaghetti | 160 g\nPrepared carbonara sauce | 1 pack\nParmesan | 5 g',
          prep_yield: '8 portions (sample)',
          prep_ingredients: 'All-purpose cream | 600 mL\nParmesan | 60 g\nGarlic | 12 g',
          prep_steps: '1. Prepare the sauce using the approved batch method.\n2. Portion into containers and record the actual yield.\n3. Label with the prep date and use-by date.',
          availability: 'available',
        } });
      }
      return route.fulfill({ json: {
        '/api/kitchen/stream-ticket': { ticket: 'local-fixture' },
        '/api/sync/status': { database: { ok: true }, accounting_api: { ok: true } },
        '/api/auth/me': { id: 1, username: 'kitchen-test', role: 'kitchen' },
        '/api/kitchen/tickets': [
          { line_id: 42, order_id: 8, order_no: 'DEMO-008', table_label: 'Table 4', order_type: 'dine_in', item_name_snapshot: 'Carbonara · Regular', prep_station: 'kitchen', kitchen_status: 'queued', quantity: 1, note: 'Serve together with the other mains' },
          { line_id: 43, order_id: 8, order_no: 'DEMO-008', table_label: 'Table 4', item_name_snapshot: 'Carbonara · Large', prep_station: 'kitchen', kitchen_status: 'queued', quantity: 1 },
          { line_id: 44, order_id: 9, order_no: 'DEMO-009', table_label: 'Table 6', order_type: 'dine_in', item_name_snapshot: 'Chicken Inasal', prep_station: 'kitchen', kitchen_status: 'in_progress', quantity: 2, age_minutes: 2 },
        ],
      }[pathname] ?? (pathname === '/api/recipes/ticket/43' ? { availability: 'unlinked' } : {}) });
    });
    if (output) await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor() { super(); setTimeout(() => this.dispatchEvent(new Event('hello')), 45); }
        close() {}
      };
    });
    await page.goto('/kitchen');
    if (output) { const collapse = page.getByRole('button', {name:'Collapse sidebar'}); if (await collapse.isVisible()) await collapse.click(); }
    const trigger = page.getByRole('button', { name: 'Recipe for Carbonara · Regular' });
    await expect(trigger).toBeVisible();
    expect(recipeCalls).toBe(0);
    if (output) await expect(page.getByText('Live updates connected', {exact:true})).toBeVisible();
    await snapshot('01 Kitchen tickets');
    await trigger.click();
    const panel = page.getByRole('dialog');
    await expect(panel).toBeVisible();
    await expect(panel.getByText(/Heat one labeled portion/)).toBeVisible();
    await expect(panel.getByText('Serve together with the other mains')).toBeVisible();
    await expect(panel.getByText('Cooked spaghetti')).toBeVisible();
    await expect(panel.getByText('All-purpose cream')).not.toBeVisible();
    await snapshot('02 Service recipe');
    const afterFirstOpen = recipeCalls;
    expect(afterFirstOpen).toBeGreaterThan(0);
    await panel.getByText('Preparation recipe', { exact: true }).click();
    await expect(panel.getByText('All-purpose cream')).toBeVisible();
    await expect(panel.getByText('8 portions (sample)', {exact:false})).toBeVisible();
    if (output) await panel.evaluate((node) => { node.scrollTop = node.scrollHeight; });
    await snapshot('03 Preparation expanded');
    const box = await panel.boundingBox();
    expect(box.x + box.width).toBeLessThanOrEqual(width + 1);
    expect(box.y + box.height).toBeLessThanOrEqual(height + 1);
    if (width > 600) {
      expect(box.x).toBeGreaterThan(200);
      await page.mouse.click(10, 100);
    } else {
      await page.mouse.click(10, 10);
    }
    await expect(panel).toHaveCount(0);
    await expect(trigger).toBeFocused();
    await page.getByRole('button', { name: 'Recipe for Carbonara · Large' }).click();
    await expect(panel.getByText(/No Inventory recipe is linked/)).toBeVisible();
    await expect(panel.getByText(/Heat one labeled portion/)).toHaveCount(0);
    await page.keyboard.press('Escape');
    await expect(panel).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Start', exact: true }).first()).toBeVisible();
    expect(writes).toEqual([]);
    expect(recipeCalls).toBe(afterFirstOpen);
  });
}
