import { test, expect } from '@playwright/test';

for (const width of [390,1024]) test(`Recorded net sales and order metrics remain readable at ${width}px`,async({page})=>{
  await page.setViewportSize({width,height:844});
  const requests=[];
  await page.route('**/api/**',route=>{
    const path = new URL(route.request().url()).pathname;
    requests.push(route.request().method());
    let body=[];
    if(path==='/api/auth/me') body={id:99,username:'synthetic',full_name:'Sample cashier',role:'cashier',is_active:true};
    if(path==='/api/dashboard/summary') body={sales_today:1200,cash_today:400,open_sessions:1,orders_open:2,catalog_count:20,pending_sync:0,z_report:{business_date:'2026-12-24',net_sales:1000,order_count:4,refund_total:200,voided_count:1}};
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
  });
  await page.goto('/dashboard');
  await expect(page.getByRole('region',{name:"Today's sales"})).toContainText('₱1,000.00');
  const metrics=page.getByRole('region',{name:'Daily sales indicators'});
  await expect(metrics.getByRole('link',{name:/Average order/})).toContainText('₱250.00');
  await expect(metrics.getByRole('link',{name:/Refunds on these orders/})).toContainText('₱200.00');
  await expect(metrics.getByRole('link',{name:/Voided orders/})).toContainText('1');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
  expect(requests.every(method=>method==='GET')).toBe(true);
});
