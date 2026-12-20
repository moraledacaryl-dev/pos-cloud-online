import { expect, test } from '@playwright/test';
import { todayISO } from '../lib/posWorkspace.mjs';

const catalog = [{
  id: 71, external_sku_id: 'TEST-01', menu_item_name: 'Garden Lemonade',
  display_name: 'Garden Lemonade', sku_code: 'TEST-01', category_name: 'Drinks',
  price: 125, is_active: true, is_available: true,
}];

for (const [name, width, height, compact] of [
  ['phone', 390, 844, true],
  ['iPad portrait', 768, 1024, true],
  ['iPad landscape', 1024, 768, false],
]) {
  test(`POS order entry on ${name}: one checkout and no overflow`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const mutations = [];
    await page.route('**/api/**', async (route) => {
      const method = route.request().method();
      const url = new URL(route.request().url());
      // Existing customer-display preview only; reply locally and never forward it.
      if (method === 'PUT' && url.pathname === '/api/customer-display/main') {
        await route.fulfill({ json: {} });
        return;
      }
      if (method !== 'GET') {
        mutations.push(method + ' ' + url.pathname);
        await route.fulfill({ status: 405, json: {} });
        return;
      }
      const replies = {
        '/api/auth/me': { id: 1, username: 'tablet-test', role: 'owner', full_name: 'Tablet Test' },
        '/api/catalog/items': catalog,
        '/api/registers': [{ id: 1, name: 'Training register', code: 'TEST', default_order_type: 'dine_in' }],
        '/api/register-sessions': [{
          id: 1, register_id: 1, register_name: 'Training register',
          session_code: 'TEST-SHIFT', business_date: todayISO(), status: 'open',
        }],
        '/api/system-settings/table-layout': {},
        '/api/system-settings/receipt-profile': {},
        '/api/sync/status': {},
      };
      await route.fulfill({ json: replies[url.pathname] ?? [] });
    });

    await page.goto('/pos');
    await page.getByRole('button', { name: 'Start Order First' }).click();
    const catalogPanel = page.getByRole('region', { name: 'Menu items' });
    const cart = page.locator('#order-cart-panel');
    const review = page.getByRole('button', { name: /^Review order/ });
    await expect(catalogPanel).toBeVisible();
    if (compact) {
      await expect(review).toBeVisible();
      await expect(cart).toBeHidden();
    } else {
      await expect(review).toBeHidden();
      await expect(cart).toBeVisible();
      await expect(cart.getByRole('button', { name: /^Pay / })).toBeDisabled();
    }

    await catalogPanel.getByRole('button', { name: /Garden Lemonade/ }).click();
    const configurator = page.getByRole('dialog', { name: 'Configure menu item' });
    await configurator.getByRole('button', { name: 'Add to Order' }).click();
    if (compact) {
      await expect(review).toHaveText(/1 · ₱125\.00/);
      await review.click();
      await expect(cart.getByRole('heading', { name: 'Current order' })).toBeFocused();
      await expect(catalogPanel).toBeHidden();
    }
    await expect(cart.getByRole('button', { name: /Garden Lemonade/ })).toBeVisible();
    await expect(page.getByRole('button', { name: /^Pay(?: |$)/ })).toHaveCount(1);
    await expect(page.locator('body')).toHaveJSProperty('scrollWidth', width);
    await expect(cart.getByRole('button', { name: 'Pay ₱125.00' })).toBeEnabled();
    const paySize = await cart.getByRole('button', { name: 'Pay ₱125.00' }).boundingBox();
    expect(paySize?.height).toBeGreaterThanOrEqual(44);
    await cart.getByRole('button', { name: 'Pay ₱125.00' }).click();
    await expect(page.getByRole('dialog', { name: 'Payment', exact: true })).toBeVisible();
    expect(mutations).toEqual([]);
  });
}
