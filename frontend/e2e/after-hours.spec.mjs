import { expect, test } from '@playwright/test';

test('named after-hours fixture uses scoped sale and payment routes at phone width', async ({page})=>{
  const requests=[];
  const order={id:301,order_no:'FIXTURE-SALE',status:'draft',total_amount:'50.00',lines:[{id:1,item_name_snapshot:'Fixture snack',quantity:1,line_total:'50.00'}]};
  let allowed=true;
  await page.route('**/api/**',async route=>{
    const {pathname}=new URL(route.request().url());
    const method=route.request().method();
    if(pathname==='/api/auth/me')return route.fulfill({json:{id:101,username:'fictional-security',role:'staff',permissions:[]}});
    if(pathname==='/api/after-hours/menu')return route.fulfill({status:allowed?200:403,json:allowed?{register:'Fixture register',shift:'Night',session_id:501,business_date:'2026-12-28',items:[{id:201,name:'Fixture snack',category:'Chiller',price:'50.00'}],tenders:['cash']}:{}});
    if(pathname==='/api/after-hours/orders'&&method==='POST'){requests.push({path:pathname,body:route.request().postDataJSON()});return route.fulfill({json:order});}
    if(pathname==='/api/after-hours/orders/301/pay'&&method==='POST'){requests.push({path:pathname,body:route.request().postDataJSON()});return route.fulfill({json:{...order,status:'paid',receipt_profile:{},payment_breakdown:[{tender_type:'cash',amount_received:'50.00',reference_no:null}]}});}
    return route.fulfill({status:404,json:{detail:'Unexpected route'}});
  });
  await page.setViewportSize({width:390,height:844});
  await page.goto('/after-hours');
  await expect(page.getByRole('heading',{name:'After-hours sales'})).toBeVisible();
  await expect(page.getByRole('navigation',{name:'POS sections'})).toHaveCount(0);
  await page.getByRole('button',{name:'Add Fixture snack'}).click();
  await page.getByRole('button',{name:'Review sale and confirmed total'}).click();
  await expect(page.getByRole('heading',{name:'Review and pay'})).toBeVisible();
  await page.getByRole('button',{name:'Confirm payment'}).click();
  await expect(page.getByRole('heading',{name:'Sale complete'})).toBeVisible();
  await expect(page.getByRole('button',{name:'Print Sales Invoice'})).toBeVisible();
  expect(requests).toHaveLength(2);
  expect(requests[0].body.lines).toEqual([{catalog_item_id:201,quantity:1}]);
  expect(Object.keys(requests[0].body).sort()).toEqual(['client_request_id','expected_session_id','lines']);
  expect(requests[0].body.expected_session_id).toBe(501);
  expect(requests[1].body).toEqual({tender:'cash',amount_received:'50.00',reference:null});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2)).toBe(true);
  allowed=false;
  await page.getByRole('button',{name:'Next sale'}).click();
  await expect(page.getByRole('status')).toHaveText('Access restricted');
  await expect(page.getByRole('button',{name:'Confirm payment'})).toHaveCount(0);
});

test('saved after-hours request cannot silently move to the next shift',async({page})=>{
  let session=501;
  const sends=[];
  await page.route('**/api/**',route=>{
    const {pathname}=new URL(route.request().url());
    if(pathname==='/api/auth/me')return route.fulfill({json:{id:102,username:'fictional-security',role:'staff',permissions:[]}});
    if(pathname==='/api/after-hours/menu')return route.fulfill({json:{register:'Fixture register',shift:'Night',session_id:session,business_date:session===501?'2026-12-28':'2026-12-29',items:[{id:201,name:'Fixture snack',category:'Chiller',price:'50.00'}],tenders:['cash']}});
    if(pathname==='/api/after-hours/orders'){
      sends.push(route.request().postDataJSON());
      return route.fulfill({status:503,json:{detail:'Fixture response lost'}});
    }
    return route.fulfill({status:404,json:{detail:'Unexpected route'}});
  });
  await page.goto('/after-hours');
  await page.getByRole('button',{name:'Add Fixture snack'}).click();
  await page.getByRole('button',{name:'Review sale and confirmed total'}).click();
  await expect(page.locator('.error-text[role="alert"]')).toContainText('Retry the same saved request');
  session=502;
  await page.getByRole('button',{name:'Refresh shift'}).click();
  await expect(page.getByText('Previous shift sale requires review',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Retry original sale'})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Confirm payment'})).toHaveCount(0);
  expect(sends).toHaveLength(1);
  expect(sends[0].expected_session_id).toBe(501);
});


const orderFixture={id:301,order_no:'FIXTURE-SALE',status:'draft',total_amount:'50.00',lines:[{id:1,item_name_snapshot:'Fixture snack',quantity:1,line_total:'50.00'}]};

async function recoveryFixture(page, scenario){
  const attempts=[];
  let current=orderFixture;
  await page.route('**/api/**', route=>{
    const {pathname}=new URL(route.request().url());
    const method=route.request().method();
    if(pathname==='/api/auth/me')return route.fulfill({json:{id:103,username:'fictional-security',role:'staff',permissions:[]}});
    if(pathname==='/api/after-hours/menu')return route.fulfill({json:{register:'Fixture register',shift:'Night',session_id:501,business_date:'2026-12-29',items:[{id:201,name:'Fixture snack',category:'Chiller',price:'50.00'}],tenders:['cash','gcash']}});
    if(pathname==='/api/after-hours/orders'&&method==='POST')return route.fulfill({json:orderFixture});
    if(pathname==='/api/after-hours/orders/301'&&method==='GET')return route.fulfill({json:current});
    if(pathname==='/api/after-hours/orders/301/pay'&&method==='POST'){
      const body=route.request().postDataJSON(); attempts.push(body);
      const receipt={...orderFixture,status:'paid',receipt_profile:{},payment_breakdown:[{tender_type:body.tender,amount_received:body.amount_received,reference_no:body.reference}]};
      if(attempts.length===1){
        if(scenario==='different'){
          current={...receipt,payment_breakdown:[{tender_type:'cash',amount_received:'100.00',reference_no:null}]};
          return route.fulfill({status:409,json:{detail:'This sale already has a different recorded payment.'}});
        }
        if(scenario==='paid')current=receipt;
        return route.fulfill({status:503,json:{detail:'Fixture payment response lost'}});
      }
      current=receipt;return route.fulfill({json:receipt});
    }
    return route.fulfill({status:404,json:{detail:'Unexpected route'}});
  });
  await page.setViewportSize({width:390,height:844});
  await page.goto('/after-hours');
  await page.getByRole('button',{name:'Add Fixture snack'}).click();
  await page.getByRole('button',{name:'Review sale and confirmed total'}).click();
  await page.getByLabel('Payment method').selectOption('gcash');
  await page.getByLabel('Transaction reference').fill('FIXTURE-REFERENCE');
  await page.getByRole('button',{name:'Confirm payment'}).click();
  return attempts;
}

test('lost paid response verifies immutable original through canonical replay, including after reload',async({page})=>{
  const attempts=await recoveryFixture(page,'paid');
  await expect(page.getByRole('heading',{name:'Verify original payment'})).toBeVisible();
  await expect(page.getByRole('button',{name:'Next sale'})).toHaveCount(0);
  await expect(page.getByLabel('Payment method')).toHaveCount(0);
  const cached=await page.evaluate(()=>sessionStorage.getItem('after-hours.pending.v1.103'));
  expect(JSON.parse(cached).payment_fingerprint).toMatch(/^[a-f0-9]{64}$/);
  expect(cached).not.toContain('FIXTURE-REFERENCE');
  expect(cached).not.toContain('50.00');
  await page.reload();
  await expect(page.getByRole('heading',{name:'Verify original payment'})).toBeVisible();
  await page.getByRole('button',{name:'Verify original payment'}).click();
  await expect(page.getByRole('heading',{name:'Sale complete'})).toBeVisible();
  expect(attempts).toEqual([{tender:'gcash',amount_received:'50.00',reference:'FIXTURE-REFERENCE'},{tender:'gcash',amount_received:'50.00',reference:'FIXTURE-REFERENCE'}]);
  const confirmed=await page.evaluate(()=>JSON.parse(sessionStorage.getItem('after-hours.pending.v1.103')));
  expect(confirmed).toEqual({order_id:301,session_id:501,confirmed_paid:true});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2)).toBe(true);
});

test('conflicting paid receipt cannot be silently confirmed or retried, even after reload',async({page})=>{
  const attempts=await recoveryFixture(page,'different');
  await expect(page.getByText('Payment requires review',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Next sale'})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Print Sales Invoice'})).toHaveCount(0);
  await page.reload();
  await expect(page.getByText('Payment requires review',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Verify original payment'})).toHaveCount(0);
  expect(attempts).toHaveLength(1);
});

test('reload with unposted payment requires matching original details; different reference never reaches POST',async({page})=>{
  const attempts=await recoveryFixture(page,'draft');
  await expect(page.getByRole('heading',{name:'Verify original payment'})).toBeVisible();
  await page.reload();
  await expect(page.getByRole('heading',{name:'Verify original payment'})).toBeVisible();
  await page.getByLabel('Payment method').selectOption('gcash');
  await page.getByLabel('Transaction reference').fill('FIXTURE-WRONG');
  await page.getByRole('button',{name:'Verify original payment'}).click();
  await expect(page.locator('.error-text[role="alert"]')).toContainText('do not match the original payment');
  expect(attempts).toHaveLength(1);
  await page.getByLabel('Transaction reference').fill('FIXTURE-REFERENCE');
  await page.getByRole('button',{name:'Verify original payment'}).click();
  await expect(page.getByRole('heading',{name:'Sale complete'})).toBeVisible();
  expect(attempts).toHaveLength(2);
  expect(attempts[1]).toEqual(attempts[0]);
});
