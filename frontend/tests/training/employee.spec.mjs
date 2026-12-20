import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
async function enrol(page,role='cashier') {
 const name='Learner '+randomUUID().slice(0,8);await page.goto('/training');
 await page.getByRole('button',{name:'This is my first visit'}).click();
 await page.getByLabel('Practice name',{exact:true}).fill(name);
 await page.getByLabel('Your duty').selectOption(role);
 await page.getByLabel('Passcode',{exact:true}).fill('Practice-123');
 await page.getByRole('button',{name:'Start my course'}).click();
 await expect(page.getByRole('heading',{name:'Your POS course'})).toBeVisible();return name;
}
async function start(page,title) {
 await page.getByRole('button',{name:new RegExp('^'+title)}).click();
 const dialog=page.getByRole('dialog',{name:'Lesson overview'});await expect(dialog).toBeVisible();
 await dialog.getByRole('button',{name:'Start guided practice',exact:true}).click();
 await expect(page.getByRole('complementary',{name:'Practice instructions'}).getByRole('heading',{name:title,exact:true})).toBeVisible();
}
async function business(page,path) {return page.evaluate(async path=>{const r=await fetch('/api'+path);if(!r.ok)throw new Error('Read failed '+r.status);return r.json();},path);}
test('course is readable, keyboard usable and role scoped',async({page},info)=>{
 await enrol(page);await expect(page.getByRole('button',{name:/^Void an unpaid order/})).toHaveCount(0);
 await page.screenshot({path:info.outputPath('cashier-course-desktop.png'),fullPage:true});
 const scan=await new AxeBuilder({page}).analyze();expect(scan.violations.filter(v=>['serious','critical'].includes(v.impact))).toEqual([]);
 await page.getByRole('button',{name:/^Take an exact cash payment/}).focus();await page.keyboard.press('Enter');
 const dialog=page.getByRole('dialog',{name:'Lesson overview'});await expect(dialog).toBeVisible();
 await expect(dialog.getByRole('button',{name:'Start independent task',exact:true})).toBeDisabled();
 await page.keyboard.press('Escape');await expect(dialog).not.toBeVisible();
 const saved=page.waitForEvent('download');await page.getByRole('button',{name:'Save my progress report',exact:true}).click();const report=await saved;
 expect(report.suggestedFilename()).toBe('POS-training-progress.txt');const text=await readFile(await report.path(),'utf8');expect(text).toContain('0 of 27 tasks and checks completed');expect(text).toContain('Take an exact cash payment');expect(text).not.toContain('Void an unpaid order');
});
test('a real exact-cash sale is required before the task passes',async({page},info)=>{
 await enrol(page);await start(page,'Take an exact cash payment');const coach=page.getByRole('complementary',{name:'Practice instructions'});
 await coach.getByRole('radio',{name:'The saved order is Paid and shows the correct tender and amount.'}).check();
 await coach.getByRole('button',{name:'Check my work',exact:true}).click();
 await expect(coach.getByRole('heading',{name:'A few things to check'})).toBeVisible();
 await expect(page.locator('.pos-spaces-screen')).toBeVisible();const orders=await business(page,'/orders');
 await page.locator('.queue-row').filter({hasText:orders[0].guest_name}).click();
 const reviewOrder = page.getByRole('button', { name: /^Review order/ });
 if (await reviewOrder.isVisible()) await reviewOrder.click();
 await page.locator('.order-cart-panel').getByRole('button', { name: /^Pay / }).click();
 await page.getByRole('button',{name:'Exact cash',exact:true}).click();await page.locator('.payment-terminal-modal .pos-pay-button').click();
 const receipt=page.getByRole('dialog',{name:'Sales invoice preview'});await expect(receipt).toBeVisible();await receipt.getByRole('button',{name:'Close',exact:true}).click();
 await coach.getByRole('button',{name:'Check my work',exact:true}).click();await expect(coach.getByRole('heading',{name:'Task passed',exact:true})).toBeVisible();
 const paid=(await business(page,'/orders'))[0];expect(paid.status).toBe('paid');expect(Number(paid.balance_due)).toBe(0);
 await page.screenshot({path:info.outputPath('cashier-paid-task.png'),fullPage:true});
 await coach.getByRole('link',{name:'Return to my course'}).click();
 await expect(page.getByRole('button',{name:/^Take an exact cash payment.*Ready to practise/})).toBeVisible();
});
test('unfinished form and trainer note survive returning to the course',async({page})=>{
 await enrol(page);await start(page,'Record additional cash placed in the drawer');
 await page.locator('details.admin-create-disclosure summary').click();await page.getByLabel('Amount',{exact:true}).fill('35.50');
 const coach=page.getByRole('complementary',{name:'Practice instructions'});await coach.getByText('Leave a note for your trainer',{exact:true}).click();
 await coach.getByLabel('What would you like to review?').fill('Please watch my first handover.');
 await coach.getByRole('button',{name:'Return to my course',exact:true}).click();
 await page.getByRole('dialog',{name:'Return to your course'}).getByRole('button',{name:'Return to course',exact:true}).click();
 await page.getByRole('button',{name:'Continue task',exact:true}).click();await page.locator('details.admin-create-disclosure summary').click();
 await expect(page.getByLabel('Amount',{exact:true})).toHaveValue('35.50');
 await coach.getByText('Leave a note for your trainer',{exact:true}).click();await expect(coach.getByLabel('What would you like to review?')).toHaveValue('Please watch my first handover.');
});
test('kitchen path opens actual station tickets and clear instructions',async({page},info)=>{
 await enrol(page,'kitchen');await expect(page.getByRole('button',{name:/^Take an exact cash payment/})).toHaveCount(0);
 await page.getByRole('button',{name:/^Read a kitchen or bar ticket/}).click();await page.getByRole('dialog',{name:'Lesson overview'}).getByRole('button',{name:'Start knowledge check',exact:true}).click();await expect(page.locator('body')).toContainText('Practice Club Sandwich');
 await page.screenshot({path:info.outputPath('kitchen-guided-task.png'),fullPage:true});
 const scan=await new AxeBuilder({page}).analyze();expect(scan.violations.filter(v=>['serious','critical'].includes(v.impact))).toEqual([]);
});
test('mobile course and lesson dialog fit the screen',async({page},info)=>{
 await page.setViewportSize({width:390,height:844});await enrol(page);
 expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(391);
 await page.screenshot({path:info.outputPath('cashier-course-mobile.png'),fullPage:true});
 await page.getByRole('button',{name:/^Take an exact cash payment/}).click();const dialog=page.getByRole('dialog',{name:'Lesson overview'});
 await expect(dialog).toBeVisible();expect((await dialog.boundingBox()).width).toBeLessThanOrEqual(390);await page.keyboard.press('Escape');
 await start(page,'Take an exact cash payment');await page.getByRole('button',{name:'Hide instructions',exact:true}).click();await page.getByRole('button',{name:'Show instructions',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Take an exact cash payment',exact:true})).toBeVisible();
});

test('a short knowledge check is completed once using the assigned record',async({page})=>{
 await enrol(page);
 await page.getByRole('button',{name:/^Check a payment before trying again/}).click();
 const dialog=page.getByRole('dialog',{name:'Lesson overview'});
 await expect(dialog.getByRole('button',{name:'Start independent task',exact:true})).toHaveCount(0);
 await dialog.getByRole('button',{name:'Start knowledge check',exact:true}).click();
 const coach=page.getByRole('complementary',{name:'Practice instructions'});
 await coach.getByRole('radio',{name:'Verify the tender and reference, then use the existing paid order.'}).check();
 await coach.getByRole('button',{name:'Check my work',exact:true}).click();
 await expect(coach.getByRole('heading',{name:'Knowledge check passed',exact:true})).toBeVisible();
});

test('partial readiness uses Start and Partial and retains the kitchen instruction',async({page},info)=>{
 await enrol(page,'kitchen');await start(page,'Report part of an item quantity ready');
 await expect(page.getByText('Live updates connected',{exact:true})).toBeVisible();
 const line=page.locator('.kds-line').filter({hasText:'Practice Club Sandwich'});
 await expect(line).toContainText('Sauce on the side; confirm with kitchen');
 await line.getByRole('button',{name:'Start',exact:true}).click();
 await line.getByRole('button',{name:'Partial',exact:true}).click();
 const dialog=page.getByRole('dialog',{name:/partially ready/});
 await dialog.getByLabel('Ready quantity',{exact:true}).fill('1');
 await dialog.getByRole('button',{name:'Save partial readiness',exact:true}).click();
 await expect(line).toContainText('1/');
 const coach=page.getByRole('complementary',{name:'Practice instructions'});
 await coach.getByRole('radio',{name:'One ready, with the remaining quantity still unfinished.'}).check();
 await coach.getByRole('button',{name:'Check my work',exact:true}).click();
 await expect(coach.getByRole('heading',{name:'Task passed',exact:true})).toBeVisible();
 await page.screenshot({path:info.outputPath('kitchen-partial-task-passed.png'),fullPage:true});
});
test('cash close accepts centavos, keeps denomination entries and saves the counted amount',async({page},info)=>{
 await enrol(page);await start(page,'Count and close the drawer');
 const sessions=await business(page,'/register-sessions');const counted=Number(sessions[0].closing_expected_cash);
 await page.getByRole('button',{name:'Count & close',exact:true}).click();
 const dialog=page.getByRole('dialog',{name:'Close register session',exact:true});
 await dialog.getByLabel('₱0.01',{exact:true}).fill('1');
 await expect(dialog.locator('.cashier-display-card').filter({hasText:'Counted'})).toContainText('₱0.01');
 await dialog.getByRole('button',{name:'Close session dialog'}).click();await page.getByRole('button',{name:'Count & close',exact:true}).click();
 await expect(dialog.getByLabel('₱0.01',{exact:true})).toHaveValue('1');
 await dialog.getByLabel('₱1.00',{exact:true}).fill(String(Math.floor(counted)));
 await dialog.getByLabel('₱0.01',{exact:true}).fill(String(Math.round(counted*100)%100));
 await dialog.getByLabel('Sign-off name',{exact:true}).fill('Practice cashier');await dialog.getByLabel('Sign-off role',{exact:true}).fill('Cashier');
 await dialog.getByRole('button',{name:'Close Session',exact:true}).click();await expect(dialog).not.toBeVisible();
 const coach=page.getByRole('complementary',{name:'Practice instructions'});
 await coach.getByRole('radio',{name:'No. Keep each tender separate.',exact:true}).check();await coach.getByRole('button',{name:'Check my work',exact:true}).click();
 await expect(coach.getByRole('heading',{name:'Task passed',exact:true})).toBeVisible();
 const closed=(await business(page,'/register-sessions'))[0];expect(closed.status).toBe('closed');expect(Number(closed.closing_actual_cash)).toBe(counted);
 await page.screenshot({path:info.outputPath('cash-close-task-passed.png'),fullPage:true});
});
