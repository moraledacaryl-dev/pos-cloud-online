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
async function openTrainingCheckout(page) {
 await expect(page.locator('.pos-spaces-screen')).toBeVisible();
 const [order]=await business(page,'/orders');
 await page.locator('.queue-row').filter({hasText:order.guest_name}).click();
 const review=page.getByRole('button',{name:/^Review order/});
 if(await review.isVisible()) await review.click();
 await page.locator('.order-cart-panel').getByRole('button',{name:/^Pay /}).click();
 const payment=page.getByRole('dialog',{name:'Payment',exact:true});
 await expect(payment).toBeVisible();
 return {order,payment};
}
test('the cash-change lesson applies typed cash automatically and records the amount received',async({page})=>{
 await enrol(page);await start(page,'Take cash and give the correct change');
 const coach=page.getByRole('complementary',{name:'Practice instructions'});
 await coach.getByRole('button',{name:'Next step',exact:true}).click();
 await coach.getByRole('button',{name:'Next step',exact:true}).click();
 await expect(coach.getByText(/automatically up to the order total/)).toBeVisible();
 await coach.getByRole('radio',{name:'The full cash amount handed over.'}).check();
 const {order,payment}=await openTrainingCheckout(page);
 const total=Number(order.total_amount);
 const received=payment.getByLabel('Received',{exact:true});
 const applied=payment.getByLabel('Applied',{exact:true});
 const pay=payment.getByRole('button',{name:'Pay Now',exact:true});
 await received.fill('100');
 await expect(applied).toHaveValue('100');
 await expect(pay).toBeDisabled();
 await received.fill('2000');
 await expect(applied).toHaveValue(String(total));
 await expect(payment.getByText('Change due',{exact:true})).toBeVisible();
 await expect(payment.getByText(`₱${(2000-total).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2})}`,{exact:true})).toBeVisible();
 await pay.click();
 const receipt=page.getByRole('dialog',{name:'Sales invoice preview'});
 await receipt.getByRole('button',{name:'Close',exact:true}).click();
 await coach.getByRole('button',{name:'Check my work',exact:true}).click();
 await expect(coach.getByRole('heading',{name:'Task passed',exact:true})).toBeVisible();
});
test('the split-payment lesson requires the visible GCash reference and records the chosen account',async({page})=>{
 await enrol(page,'manager');await start(page,'Split one bill between cash and GCash');
 const coach=page.getByRole('complementary',{name:'Practice instructions'});
 const reference=(await coach.textContent()).match(/PR-[0-9A-F]{8}/)?.[0];
 expect(reference).toBeTruthy();
 await coach.getByRole('radio',{name:'To the assigned GCash receiving account.'}).check();
 const {payment}=await openTrainingCheckout(page);
 await payment.getByLabel('Received',{exact:true}).fill('100');
 await payment.getByText('Split payment',{exact:true}).click();
 await payment.getByRole('button',{name:/^GCash ₱/}).click();
 const digital=payment.getByRole('region',{name:'Payment 2',exact:true});
 const required=digital.getByLabel('Transaction reference (required)',{exact:true});
 const pay=payment.getByRole('button',{name:'Pay Now',exact:true});
 await expect(required).toHaveAccessibleDescription('Enter the GCash reference for this payment.');
 await expect(payment.locator('.checkout-live-totals')).toContainText('Remaining');
 await expect(pay).toBeDisabled();
 await required.fill('  ');
 await page.keyboard.press('Control+Enter');
 await expect(payment.getByRole('alert')).toContainText('Enter the GCash transaction reference');
 await required.fill(reference);
 await digital.getByText('Settlement routing',{exact:true}).click();
 await digital.getByLabel('Settlement Account',{exact:true}).fill('2');
 const cash=payment.getByRole('region',{name:'Payment 1',exact:true});
 await cash.getByLabel('Applied',{exact:true}).fill('99');
 await expect(pay).toBeDisabled();
 await cash.getByRole('button',{name:/^Apply .*100.* to this payment$/}).click();
 await expect(cash.getByLabel('Applied',{exact:true})).toHaveValue('100.00');
 await expect(cash.getByLabel('Received',{exact:true})).toHaveValue('100');
 await expect(required).toHaveValue(reference);
 await expect(pay).toBeEnabled();
 await pay.click();
 const receipt=page.getByRole('dialog',{name:'Sales invoice preview'});
 await receipt.getByRole('button',{name:'Close',exact:true}).click();
 await coach.getByRole('button',{name:'Check my work',exact:true}).click();
 await expect(coach.getByRole('heading',{name:'Task passed',exact:true})).toBeVisible();
});
test('the room-charge lesson confirms the booked guest before sending the isolated folio',async({page})=>{
 await enrol(page);await start(page,'Send an order to a guest folio');
 const coach=page.getByRole('complementary',{name:'Practice instructions'});
 await coach.getByRole('radio',{name:'No. It is a guest balance awaiting folio posting.'}).check();
 const {order,payment}=await openTrainingCheckout(page);
 await payment.getByRole('combobox',{name:/^Tender/}).selectOption('room_charge');
 await payment.getByRole('button',{name:'Apply order total',exact:true}).click();
 const finalize=payment.getByRole('button',{name:'Finalize / Send to Folio',exact:true});
 await expect(finalize).toBeDisabled();
 await expect(payment.getByText('Supervisor folio details',{exact:true})).toHaveCount(0);
 await payment.getByRole('searchbox',{name:'Find an in-house room or guest'}).fill('201');
 await payment.getByRole('button',{name:/^Room 201 · /}).click();
 await expect(payment.getByText('Booking confirmed for this charge',{exact:true})).toBeVisible();
 await expect(payment.getByText(`Room 201 · ${order.guest_name}`,{exact:true})).toBeVisible();
 await finalize.click();
 await page.getByRole('dialog',{name:'Sales invoice preview'}).getByRole('button',{name:'Close',exact:true}).click();
 await coach.getByRole('button',{name:'Check my work',exact:true}).click();
 await expect(coach.getByRole('heading',{name:'Task passed',exact:true})).toBeVisible();
 const saved=await business(page,`/orders/${order.id}`);
 expect(saved.status).toBe('folio_pending');
 expect(Number(saved.paid_amount)).toBe(0);
 expect(Number(saved.payment_breakdown[0].amount_received)).toBe(0);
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
 // Find the assigned order in the practice workspace and wait for evidence
 // from the actual order search rather than relying on background page load.
 const order=page.getByRole('button',{name:/^View details for order POS-/});
 await expect(order).toHaveCount(1);
 const number=(await order.innerText()).trim();
 const searchResponse=page.waitForResponse(response=>{
   const url=new URL(response.url());
   return url.pathname==='/api/orders' && url.searchParams.get('q')===number
     && response.request().method()==='GET' && response.ok();
 });
 await page.getByPlaceholder('Search order, guest, table, note').fill(number);
 await searchResponse;
 await order.click();
 await expect(page.getByRole('region',{name:'Selected order details'})).not.toContainText('Select an order to inspect');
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

test('Free Practice records a pretend payment, resets it, and preserves the lesson', async ({page}) => {
 await enrol(page);
 await start(page, 'Take an exact cash payment');
 const before = await page.evaluate(async () => (await fetch('/api/training/me')).json());
 const lessonId = before.attempt.id;
 await page.goto('/training');
 await page.getByRole('button',{name:'Free Practice',exact:true}).click();
 const free = page.getByRole('complementary',{name:'Free Practice',exact:true});
 await expect(free.getByText('Sample data only · No grades')).toBeVisible();
 await expect(page.getByRole('button',{name:'Check my work',exact:true})).toHaveCount(0);
 const orders = async () => page.evaluate(async () => {
  const id = sessionStorage.getItem('pos-training-attempt');
  const response = await fetch('/api/orders',{headers:{'X-POS-Training-Attempt':id}});
  return response.json();
 });
 const [sample] = await orders();
 await page.locator('.queue-row').filter({hasText:sample.guest_name}).click();
 const review=page.getByRole('button',{name:/^Review order/});
 if(await review.isVisible()) await review.click();
 await page.locator('.order-cart-panel').getByRole('button',{name:/^Pay /}).click();
 const payment=page.getByRole('dialog',{name:'Payment',exact:true});
 await payment.getByRole('button',{name:'Exact cash',exact:true}).click();
 await payment.getByRole('button',{name:'Pay Now',exact:true}).click();
 await page.getByRole('dialog',{name:'Sales invoice preview'}).getByRole('button',{name:'Close',exact:true}).click();
 expect((await orders())[0].status).toBe('paid');
 const oldId = await page.evaluate(() => sessionStorage.getItem('pos-training-attempt'));
 await free.getByRole('button',{name:'Reset practice',exact:true}).click();
 await page.getByRole('dialog',{name:'Reset Free Practice'}).getByRole('button',{name:'Keep practicing'}).click();
 expect((await orders())[0].status).toBe('paid');
 await free.getByRole('button',{name:'Reset practice',exact:true}).click();
 await page.getByRole('button',{name:'Reset sample data',exact:true}).click();
 // The reset deliberately navigates. Wait through that context replacement,
 // and require a real new attempt rather than treating a transient null as success.
 await expect.poll(async () => {
  try {
   const current = await page.evaluate(() => sessionStorage.getItem('pos-training-attempt'));
   return typeof current === 'string' && current.length > 0 && current !== oldId;
  } catch (error) {
   if (String(error.message).includes('Execution context was destroyed')) return false;
   throw error;
  }
 }).toBe(true);
 await expect(free).toBeVisible();
 expect((await orders())[0].status).not.toBe('paid');
 await free.getByRole('link',{name:'Back to Lessons'}).click();
 await expect(page.getByRole('heading',{name:'Your POS course'})).toBeVisible();
 const after = await page.evaluate(async () => (await fetch('/api/training/me')).json());
 expect(after.history).toEqual(before.history);
 expect(after.attempt.id).toBe(lessonId);
 expect(after.completed).toEqual(before.completed);
 await page.getByRole('button',{name:'Continue task',exact:true}).click();
 await expect(page.getByRole('complementary',{name:'Practice instructions'})).toBeVisible();
});

test('Free Practice on a small tablet opens the real station board without a lesson', async ({page}) => {
 await page.setViewportSize({width:834,height:1112});
 await enrol(page,'kitchen');
 await page.getByRole('button',{name:'Free Practice',exact:true}).click();
 const free = page.getByRole('complementary',{name:'Free Practice',exact:true});
 await expect(free).toBeVisible();
 await expect(page).toHaveURL(/\/kitchen$/);
 await expect(page.getByRole('button',{name:'Check my work',exact:true})).toHaveCount(0);
 const stationLine = page.locator('.kds-line').filter({hasText:'Practice Club Sandwich'}).first();
 await expect(page.getByText('Live updates connected',{exact:true})).toBeVisible();
 const startTicket = stationLine.getByRole('button',{name:'Start',exact:true});
 await expect(startTicket).toBeVisible();
 await startTicket.click();
 await expect(stationLine.getByRole('button',{name:'Ready',exact:true})).toBeVisible();
 const frame = await free.boundingBox();
 expect(frame.width).toBeLessThanOrEqual(834);
 await free.getByRole('link',{name:'Back to Lessons'}).click();
 await expect(page.getByRole("progressbar",{name:"Course progress"})).toBeVisible();
 const profile = await page.evaluate(async () => (await fetch('/api/training/me')).json());
 expect(profile.history).toEqual([]);
 expect(profile.completed).toEqual([]);
});
