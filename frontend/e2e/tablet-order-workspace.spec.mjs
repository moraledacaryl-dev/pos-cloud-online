import { expect, test } from '@playwright/test';
import { todayISO } from '../lib/posWorkspace.mjs';
import { ROLE_PERMISSION_FALLBACKS } from '../lib/permissions.js';

const catalog = [
  ['Chicken Inasal', 'Mains', 245], ['Pork Mushroom Steak', 'Mains', 265],
  ['Creamy Carbonara', 'Pasta', 225], ['Garlic Shrimp Pasta', 'Pasta', 295],
  ['Garden Lemonade', 'Drinks', 125], ['Iced Café Latte', 'Coffee', 145],
  ['Banana French Toast', 'Breakfast', 175], ['Fudgy Brownie', 'Dessert', 85],
  ['Pork Sisig', 'Mains', 235], ['Classic Pancakes', 'Breakfast', 159],
  ['Family sharing platter with grilled vegetables and house-made calamansi dressing', 'Mains', 12500],
].map(([name, category, price], index) => ({
  id: 71 + index, external_sku_id: `TEST-${index}`, menu_item_name: name,
  display_name: name, sku_code: `TEST-${index}`, category_name: category,
  price, is_active: true, is_available: true,
}));

for (const [name, width, height, compact, role] of [
  ['cashier portrait', 820, 1024, true, 'cashier'],
  ['cashier landscape', 1024, 768, false, 'cashier'],
  ['phone', 390, 844, true, 'cashier'],
  ['iPad portrait', 768, 1024, true, 'kitchen_barista'],
  ['iPad landscape', 1024, 768, false, 'barista'],
  ['desktop at 125% effective viewport', 1536, 864, false, 'owner'],
]) {
  test(`POS order entry on ${name} as ${role}: one checkout and no overflow`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const mutations = [];
    // The combined work role has no permissive fallback: model an enabled,
    // explicit server grant combining Kitchen and Barista access for this fixture.
    const permissions = role === 'kitchen_barista'
      ? [...new Set([...ROLE_PERMISSION_FALLBACKS.kitchen, ...ROLE_PERMISSION_FALLBACKS.barista])]
      : ROLE_PERMISSION_FALLBACKS[role];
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
        '/api/auth/me': { id: 1, username: 'tablet-test', role, permissions, full_name: 'Tablet Test' },
        '/api/catalog/items': catalog,
        '/api/registers': [{ id: 1, name: 'Training register', code: 'TEST', default_order_type: 'dine_in' }],
        '/api/register-sessions': [{
          id: 1, register_id: 1, register_name: 'Training register with a deliberately long label',
          session_code: 'TEST-SHIFT-2026-12-27-LONG-CODE', business_date: todayISO(), status: 'open',
        }],
        '/api/system-settings/table-layout': {},
        '/api/system-settings/receipt-profile': {},
        '/api/sync/status': { database: { ok: true }, accounting_api: { ok: true } },
      };
      await route.fulfill({ json: replies[url.pathname] ?? [] });
    });

    await page.goto('/pos');
    await page.getByRole('button', { name: 'Start Order First' }).click();
    const catalogPanel = page.getByRole('region', { name: 'Menu items' });
    const cart = page.locator('#order-cart-panel');
    const review = page.getByRole('button', { name: /^Review order/ });
    await expect(catalogPanel).toBeVisible();
    const terminalStatus = page.getByRole('group', { name: 'Terminal status' });
    await expect(terminalStatus).toBeVisible();
    await expect(terminalStatus).toContainText('Training register with a deliberately long label');
    await expect(terminalStatus).toContainText('TEST-SHIFT-2026-12-27-LONG-CODE');
    await expect(terminalStatus.getByText('Online', { exact: true })).toBeVisible();
    const statusBox = await terminalStatus.boundingBox();
    expect(statusBox.x).toBeGreaterThanOrEqual(0);
    expect(statusBox.x + statusBox.width).toBeLessThanOrEqual(width);
    const dishTitles = await catalogPanel.locator('.item-card-body > strong').evaluateAll(
      (titles) => titles.map((title) => ({
        fullHeight: title.scrollHeight,
        visibleHeight: title.getBoundingClientRect().height,
      })),
    );
    expect(dishTitles).toHaveLength(catalog.length);
    expect(dishTitles.every(({ fullHeight, visibleHeight }) =>
      visibleHeight >= 16 && fullHeight - visibleHeight <= 1)).toBe(true);
    if (compact) {
      await expect(review).toBeVisible();
      await expect(cart).toBeHidden();
    } else {
      await expect(review).toBeHidden();
      await expect(cart).toBeVisible();
      await expect(cart.getByRole('button', { name: /^Pay / })).toBeDisabled();
    }

    for (const name of ['Chicken Inasal', 'Creamy Carbonara', 'Garden Lemonade']) {
      if (name === 'Creamy Carbonara') {
        const search = catalogPanel.getByPlaceholder('Search menu');
        await catalogPanel.getByRole('button', { name: 'Mains', exact: true }).click();
        await search.fill('Carbonara');
        await expect(catalogPanel.getByText('No matches in Mains.')).toBeVisible({ timeout: 3000 });
        await catalogPanel.getByRole('button', { name: 'Search all categories' }).click();
        await expect(search).toHaveValue('Carbonara');
        await expect(catalogPanel.getByRole('button', { name: /Creamy Carbonara/ })).toBeVisible();
        await search.fill('no such dish');
        await catalogPanel.getByRole('button', { name: 'Clear search' }).click();
        await expect(search).toHaveValue('');
      }
      await catalogPanel.getByRole('button', { name: new RegExp(name) }).click();
      const configurator = page.getByRole('dialog', { name: 'Configure menu item' });
      await configurator.getByRole('button', { name: 'Add to Order' }).click();
    }
    if (compact) {
      await expect(review).toHaveText(/3 items.*₱595\.00/);
      const dock = await review.boundingBox();
      expect(dock.y + dock.height).toBeLessThanOrEqual(height);
      await review.click();
      await expect(cart.getByRole('heading', { name: 'Current order' })).toBeFocused();
      await expect(catalogPanel).toBeHidden();
      await page.getByRole('button', { name: /Back to menu/ }).click();
      await expect(catalogPanel).toBeFocused();
      await expect(review).toHaveText(/3 items.*₱595\.00/);
      await review.click();
    }
    const tools = page.locator('.order-more-menu summary');
    await tools.click();
    await expect(page.getByRole('button', { name: 'Assign / Change Table' })).toBeVisible();
    await tools.click();
    await expect(terminalStatus).toBeVisible();
    await cart.getByRole('button', { name: 'Hold order' }).click();
    const assignment = page.getByRole('dialog', { name: 'Assign table' });
    await expect(assignment).toBeVisible();
    await assignment.getByRole('button', { name: 'Keep Ordering' }).click();
    await expect(cart.getByRole('button', { name: /Garden Lemonade/ })).toBeVisible();
    await expect(page.getByRole('button', { name: /^Pay(?: |$)/ })).toHaveCount(1);
    await expect(page.locator('body')).toHaveJSProperty('scrollWidth', width);
    await expect(cart.getByRole('button', { name: 'Pay ₱595.00' })).toBeEnabled();
    const paySize = await cart.getByRole('button', { name: 'Pay ₱595.00' }).boundingBox();
    expect(paySize?.height).toBeGreaterThanOrEqual(44);
    await cart.getByRole('button', { name: 'Pay ₱595.00' }).click();
    const payment = page.getByRole('dialog', { name: 'Payment', exact: true });
    await expect(payment).toBeVisible();
    await expect(payment.getByText('03 · Take payment')).toBeVisible();
    expect(mutations).toEqual([]);
  });
}
