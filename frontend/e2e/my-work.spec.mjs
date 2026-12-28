import { expect, test } from '@playwright/test';

async function fixture(page) {
  const state = { signed: true, temporary: false, outage: false, logoutFailure: false, logoutAttempts: 0, id: 201, calls: [],
    tasks: [{key:'breakfast',status:'ready'}, {key:'sales',status:'check_shift'}] };
  await page.route('**/api/**', route => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    const user = { id:state.id, username:'fixture-' + state.id, full_name:state.id === 201 ? 'Alex Rivera' : 'Sam Santos',
      role:'staff', permissions:[], must_change_password:state.temporary, session_version:3 };
    if (pathname === '/api/auth/me') return route.fulfill({status:state.signed ? 200 : 401,json:state.signed ? user : {}});
    if (pathname === '/api/auth/login') { state.signed = true; return route.fulfill({json:{user}}); }
    if (pathname === '/api/auth/change-password') { state.temporary=false; return route.fulfill({json:{user:{...user,must_change_password:false}}}); }
    if (pathname === '/api/auth/logout') {
      state.logoutAttempts++;
      if (state.logoutFailure) return route.fulfill({status:503,json:{detail:'Logout unavailable'}});
      state.signed=false; return route.fulfill({json:{ok:true}});
    }
    if (pathname === '/api/auth/refresh') return route.fulfill({status:401,json:{}});
    state.calls.push([pathname,request.method(),request.headers()['x-pos-operator']]);
    if (pathname === '/api/my-work') return route.fulfill({status:state.outage ? 503 : 200,json:{tasks:state.tasks}});
    if (pathname === '/api/reception-breakfast/plans') return route.fulfill({json:{service_date:'2026-12-28',shift:'Morning',session_id:12,rooms:[]}});
    if (pathname === '/api/after-hours/menu') return route.fulfill({json:{register:'Café',shift:'Night',session_id:12,business_date:'2026-12-28',items:[],tenders:['cash']}});
    return route.fulfill({status:404,json:{}});
  });
  return state;
}

for (const [name,width,height,scale] of [['desktop',1536,864,1.25],['tablet',768,1024,1],['phone',390,844,1]]) {
  test.describe(name, () => {
    test.use({viewport:{width,height},deviceScaleFactor:scale});
    test('named tasks open the original workflow and stop on refresh failure', async ({page}, info) => {
      const state = await fixture(page);
      await page.goto('/account');
      const breakfast=page.getByRole('link',{name:/Reception breakfast/});
      await expect(breakfast).toBeVisible();
      await expect(page.getByRole('link',{name:/After-hours sales/})).toHaveCount(0);
      await expect(page.getByText('Check shift',{exact:true})).toBeVisible();
      await expect(page.getByRole('navigation',{name:'POS sections'})).toHaveCount(0);
      expect(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
      expect((await breakfast.boundingBox()).height).toBeGreaterThanOrEqual(44);
      await info.attach('my-tasks-'+name,{body:await page.screenshot({animations:'disabled'}),contentType:'image/png'});
      await breakfast.click();
      await expect(page.getByText('No saved included breakfasts for today.')).toBeVisible();
      await page.getByRole('link',{name:'My POS tasks'}).click();
      await expect(breakfast).toBeVisible();
      state.outage=true;
      await page.getByRole('button',{name:'Refresh tasks'}).click();
      await expect(page.getByText('Tasks could not be checked. Try again.')).toBeVisible();
      await expect(breakfast).toHaveCount(0);
      state.outage=false; state.tasks=[{key:'sales',status:'ready'}];
      await page.getByRole('button',{name:'Refresh tasks'}).click();
      await page.getByRole('link',{name:/After-hours sales/}).click();
      await expect(page.getByRole('heading',{name:'Available items'})).toBeVisible();
      expect(state.calls.every(([,method,actor])=>method==='GET' && actor==='201.3')).toBe(true);
      state.id=202; state.tasks=[];
      await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
      await expect(page.getByText('Sam Santos')).toBeVisible();
      await expect(page.getByText('No tasks available')).toBeVisible();
      await expect(page.getByRole('heading',{name:'Available items'})).toHaveCount(0);
      await page.getByRole('button',{name:'Sign out'}).click();
      await expect(page).toHaveURL(/\/login$/);
    });
  });
}

test('first sign-in returns to the requested restricted workflow',async ({page})=>{
  const state=await fixture(page); state.signed=false; state.temporary=true;
  await page.goto('/reception-breakfast');
  await expect(page).toHaveURL(/\/login\?next=%2Freception-breakfast$/);
  await page.getByLabel('Username').fill('fixture');
  await page.getByLabel('Password',{exact:true}).fill('Fixture-Only-123');
  await page.getByRole('button',{name:'Sign in',exact:true}).click();
  await expect(page).toHaveURL(/\/change-password\?next=%2Freception-breakfast$/);
  await page.getByLabel('Temporary password',{exact:true}).fill('Fixture-Only-123');
  await page.getByLabel('New password',{exact:true}).fill('Test-Only-456!');
  await page.getByLabel('Confirm new password',{exact:true}).fill('Test-Only-456!');
  await page.getByRole('button',{name:'Save password & open POS'}).click();
  await expect(page).toHaveURL(/\/reception-breakfast$/);
  await expect(page.getByText('No saved included breakfasts for today.')).toBeVisible();
});

test('a session that expires mid-task returns to the original page without a submission', async ({page}) => {
  const state = await fixture(page);
  await page.goto('/reception-breakfast');
  await expect(page.getByText('No saved included breakfasts for today.')).toBeVisible();
  state.signed = false;
  await page.route('**/api/reception-breakfast/plans', route => route.fulfill({status:401,json:{}}));
  await page.getByRole('button',{name:'Refresh plans'}).click();
  await expect(page).toHaveURL(/\/login\?next=%2Freception-breakfast$/);
  expect(state.calls.every(([,method])=>method==='GET')).toBe(true);
});

for (const [path, ready] of [['/after-hours','Available items'], ['/reception-breakfast','No saved included breakfasts for today.']]) {
  test('failed sign out locks the restricted workspace and allows safe retry: ' + path, async ({page}) => {
    const state = await fixture(page);
    state.logoutFailure = true;
    await page.goto(path);
    await expect(page.getByText(ready,{exact:true})).toBeVisible();
    await page.getByRole('button',{name:'Sign out of POS',exact:true}).click();
    await expect(page.getByRole('alert').filter({hasText:'Sign out failed. Do not hand over this device.'})).toBeVisible();
    await expect(page.getByText(ready,{exact:true})).toHaveCount(0);
    await expect(page.getByRole('link',{name:'My POS tasks'})).toHaveCount(0);
    await expect(page).toHaveURL(new RegExp(path+'$'));
    expect(state.signed).toBe(true);
    expect(state.logoutAttempts).toBe(1);
    state.logoutFailure = false;
    await page.getByRole('button',{name:'Try signing out again'}).click();
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole('button',{name:'Sign in',exact:true})).toBeVisible();
    expect(state.signed).toBe(false);
    expect(state.logoutAttempts).toBe(2);
    expect(state.calls.every(([,method])=>method==='GET')).toBe(true);
  });
}


test('My POS tasks stay locked after failed sign out and focus recheck', async ({page}) => {
  const state = await fixture(page);
  state.logoutFailure = true;
  await page.goto('/account');
  await expect(page.getByRole('link',{name:/Reception breakfast/})).toBeVisible();
  await page.getByRole('button',{name:'Sign out',exact:true}).click();
  await expect(page.getByRole('alert').filter({hasText:'Sign out failed. Do not hand over this device.'})).toBeVisible();
  await expect(page.getByRole('link',{name:/Reception breakfast/})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Refresh tasks'})).toHaveCount(0);
  const before = state.calls.filter(([path])=>path==='/api/my-work').length;
  await page.evaluate(()=>window.dispatchEvent(new Event('pos:tasks-recheck')));
  await expect(page.getByRole('button',{name:'Try signing out again'})).toBeVisible();
  expect(state.calls.filter(([path])=>path==='/api/my-work').length).toBe(before);
  state.logoutFailure = false;
  await page.getByRole('button',{name:'Try signing out again'}).click();
  await expect(page).toHaveURL(/\/login$/);
  expect(state.signed).toBe(false);
  expect(state.logoutAttempts).toBe(2);
  expect(state.calls.every(([,method])=>method==='GET')).toBe(true);
});
