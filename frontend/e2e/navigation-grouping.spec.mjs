import { expect, test } from '@playwright/test';
import { ROLE_PERMISSION_FALLBACKS } from '../lib/permissions.js';

const ownerLinks = {
  Service: ['/dashboard', '/pos', '/breakfast', '/kitchen', '/orders', '/room-charges'],
  Drawer: ['/registers', '/sessions', '/cash-movements'],
  Menu: ['/catalog', '/recipes'],
  Review: ['/sync', '/audit'],
  Setup: ['/customer-display?setup=1&channel=main', '/settings', '/users'],
};
const cashierLinks = {
  Service: ['/dashboard', '/pos', '/breakfast', '/orders', '/room-charges'],
  Drawer: ownerLinks.Drawer,
  Menu: ownerLinks.Menu,
};
const kitchenLinks = { Service: ['/kitchen'], Menu: ['/recipes'] };
const dualLinks = { Service: ownerLinks.Service, Drawer: ownerLinks.Drawer, Menu: ownerLinks.Menu };

for (const [role, width, height, initialRoute, expected, active] of [
  ['owner', 1536, 864, '/dashboard', ownerLinks, 'Dashboard'],
  ['cashier', 768, 1024, '/dashboard', cashierLinks, 'Dashboard'],
  ['kitchen', 1024, 768, '/bar', kitchenLinks, 'Kitchen'],
  ['kitchen_barista', 1024, 768, '/expo', dualLinks, 'Kitchen'],
]) {
  test(`grouped POS navigation preserves ${role}'s links and alias state at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height });
    const permissions = role === 'kitchen_barista'
      ? [...new Set([...ROLE_PERMISSION_FALLBACKS.kitchen, ...ROLE_PERMISSION_FALLBACKS.barista])]
      : ROLE_PERMISSION_FALLBACKS[role];
    const writes = [];
    await page.route('**/api/**', async route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === '/api/kitchen/stream-ticket') return route.fulfill({ json: { ticket: 'synthetic-ticket' } });
      if (pathname === '/api/kitchen/stream') return route.fulfill({ contentType: 'text/event-stream', body: 'event: hello\ndata: {}\n\n' });
      if (route.request().method() !== 'GET') {
        writes.push(pathname);
        return route.fulfill({ status: 405, json: {} });
      }
      return route.fulfill({ json: {
        '/api/auth/me': { id: 1, username: role, full_name: 'Synthetic review', role, permissions },
        '/api/sync/status': { database: { ok: true }, accounting_api: { ok: true } },
      }[pathname] ?? [] });
    });
    await page.goto(initialRoute);
    if (width <= 1000) await page.getByRole('button', { name: 'Open navigation menu' }).click();
    const nav = page.getByRole('navigation', { name: 'POS sections' });
    await expect(nav).toBeVisible();
    await expect(nav.getByRole('link', { name: active, exact: true })).toHaveAttribute('aria-current', 'page');
    const internalLinks = () => nav.locator('a[href^="/"]').evaluateAll(links => links.map(link => link.getAttribute('href')));
    await expect.poll(internalLinks).toEqual(Object.values(expected).flat());
    for (const [section, links] of Object.entries(expected)) {
      const group = nav.getByRole('group', { name: section, exact: true });
      await expect(group).toBeVisible();
      expect(await group.locator('a').evaluateAll(nodes => nodes.map(node => node.getAttribute('href')))).toEqual(links);
    }
    for (const groupName of Object.keys(ownerLinks).filter(name => !Object.hasOwn(expected, name))) {
      await expect(nav.getByRole('group', { name: groupName, exact: true })).toHaveCount(0);
    }
    if (width <= 1000) {
      // Check the visible mobile drawer itself. A generic page Axe pass
      // can miss text inside a drawer that starts closed.
      const drawer = page.locator('.sidebar.mobile-open');
      await expect(drawer).toBeVisible();
      const contrast = await drawer.evaluate((menu) => {
        const lum = color => {
          const channels = color.match(/[0-9.]+/g).slice(0, 3).map(Number).map(value => {
            const srgb = value / 255;
            return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
          });
          return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
        };
        const bg = getComputedStyle(menu).backgroundColor;
        const againstDarkestAndLightest = foreground => Math.min(...[bg, 'rgb(37, 40, 61)'].map(background => {
          const a = lum(foreground), b = lum(background);
          return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
        }));
        return {
          bg,
          labels: [...menu.querySelectorAll('.nav-group-label, nav a:not(.active), .brand h2, .sidebar-user-copy strong')].map(el => againstDarkestAndLightest(getComputedStyle(el).color)),
        };
      });
      expect(contrast.bg).toBe('rgb(29, 32, 50)');
      expect(Math.min(...contrast.labels)).toBeGreaterThanOrEqual(4.5);
    }
    await page.screenshot({ path: testInfo.outputPath(`pos-nav-${role}-${width}.png`), animations: 'disabled' });
    if (role === 'owner') {
      await page.getByRole('button', { name: 'Collapse sidebar' }).click();
      await expect(nav.getByRole('link', { name: 'Room Charges', exact: true })).toHaveAttribute('href', '/room-charges');
      await expect(nav.getByRole('link', { name: 'Customer Display Setup', exact: true })).toHaveAttribute('href', '/customer-display?setup=1&channel=main');
      await expect.poll(internalLinks).toEqual(Object.values(expected).flat());
      await page.getByRole('button', { name: 'Expand sidebar' }).click();
    } else if (role === 'cashier') {
      await nav.getByRole('link', { name: 'Recipes', exact: true }).click();
      await expect(page).toHaveURL(/\/recipes$/);
      await expect(page.getByRole('button', { name: 'Open navigation menu' })).toHaveAttribute('aria-expanded', 'false');
    } else if (role === 'kitchen') {
      await page.goto('/kitchen-board');
      await expect(nav.getByRole('link', { name: 'Kitchen', exact: true })).toHaveAttribute('aria-current', 'page');
      await expect.poll(internalLinks).toEqual(Object.values(expected).flat());
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width + 2);
    expect(writes).toEqual([]);
  });
}
