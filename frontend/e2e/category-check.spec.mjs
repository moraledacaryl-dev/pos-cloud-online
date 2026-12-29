import { expect, test } from '@playwright/test';

for (const width of [390, 1536]) test('Owner checks POS receipt evidence on demand at '+width, async ({page}) => {
  await page.setViewportSize({width, height:864});
  let reads = 0;
  const methods = [];
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    methods.push(route.request().method());
    if (path === '/api/auth/me') return route.fulfill({json:{
      id:99,username:'fixture',role:'owner',permissions:['sync.view'],is_active:true,
    }});
    if (path === '/api/sync/status') return route.fulfill({json:{category_check_enabled:true}});
    if (path === '/api/sync/category-check') {
      reads++;
      if (reads === 3) return route.fulfill({status:503,json:{}});
      return route.fulfill({json:{
        sale_day:'2026-12-28',observed_at:'2026-12-28T04:00:00Z',
        receipts:{chiller:reads === 1 ? {cash:2,gcash:1,with_refund:1} : null,ice_cream:null},
        holds:reads === 1 ? {} : {duplicate_reference:1},
      }});
    }
    return route.fulfill({json:[]});
  });
  await page.goto('/sync');
  const panel = page.getByRole('region',{name:'POS receipt checks'});
  const check = panel.getByRole('button');
  await expect(check).toBeVisible();
  expect(reads).toBe(0);
  await check.click();
  await expect(panel).toContainText('Cash 2 · GCash 1 · With refund 1');
  await expect(panel).toContainText('No matching POS receipts');
  expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth+1)).toBe(true);
  await check.click();
  await expect(panel).toContainText('Counts held');
  await expect(panel).not.toContainText('Cash 2');
  await check.click();
  await expect(panel).toContainText('Check unavailable');
  await expect(panel).not.toContainText('Counts held');
  expect(methods.every(method => method === 'GET')).toBe(true);
});
