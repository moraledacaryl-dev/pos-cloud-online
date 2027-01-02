import {expect,test} from '@playwright/test';

async function fixture(page, role, stations){
  const requests=[];
  let deny=false;
  await page.route('**/api/**',route=>{
    const {pathname,searchParams}=new URL(route.request().url());
    if(pathname==='/api/auth/me')return route.fulfill({json:{id:101,username:'fictional-prep',role,permissions:['kitchen.view','recipes.view'],kds_station_scope:stations}});
    if(pathname==='/api/kitchen/tickets'){
      const station=searchParams.get('station');requests.push({kind:'tickets',station});
      expect(route.request().headers()['x-pos-operator']).toBe('101.1');
      if(deny || !stations.includes(station||''))return route.fulfill({status:403,json:{detail:'Station not assigned'}});
      return route.fulfill({json:[{line_id:station==='cafe'?2:1,order_id:1,order_no:'FIXTURE-1',item_name_snapshot:station==='cafe'?'Fixture coffee':'Fixture meal',prep_station:station,kitchen_status:'queued',quantity:1}]});
    }
    if(pathname==='/api/kitchen/stream-ticket'){
      const station=route.request().postDataJSON().station;requests.push({kind:'stream',station});
      expect(route.request().headers()['x-pos-operator']).toBe('101.1');
      if(!stations.includes(station||''))return route.fulfill({status:403,json:{detail:'Station not assigned'}});
      return route.fulfill({json:{ticket:'fixture-ticket-opaque'}});
    }
    if(pathname==='/api/kitchen/stream')return route.fulfill({contentType:'text/event-stream',body:'event: hello\ndata: {}\n\n'});
    return route.fulfill({json:pathname.startsWith('/api/breakfast/')?{enabled:false}:[]});
  });
  await page.setViewportSize({width:390,height:844});
  return {requests,deny:()=>{deny=true;}};
}

test('strict Kitchen deep link cannot load Cafe and does not expose other station tabs',async({page})=>{
  const f=await fixture(page,'kitchen',['kitchen']);
  await page.goto('/kitchen?station=cafe');
  await expect(page.getByText('Fixture meal',{exact:true})).toBeVisible();
  const stations=page.getByRole('group',{name:'Station',exact:true});
  await expect(stations.getByRole('button')).toHaveCount(1);
  await expect(stations.getByRole('button',{name:'Kitchen',exact:true})).toHaveAttribute('aria-pressed','true');
  expect(f.requests.every(r=>r.station==='kitchen')).toBe(true);
});

test('strict dual role has two named stations; revoked scope removes stale ticket and stops navigation',async({page})=>{
  const f=await fixture(page,'kitchen_barista',['kitchen','cafe']);
  await page.goto('/kitchen?station=cafe');
  await expect(page.getByText('Fixture coffee',{exact:true})).toBeVisible();
  const stations=page.getByRole('group',{name:'Station',exact:true});
  await expect(stations.getByRole('button')).toHaveCount(2);
  await stations.getByRole('button',{name:'Kitchen',exact:true}).click();
  await expect(page.getByText('Fixture meal',{exact:true})).toBeVisible();
  expect(f.requests.every(r=>['kitchen','cafe'].includes(r.station))).toBe(true);
  f.deny();
  await page.getByRole('button',{name:'Refresh',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Ticket station unavailable'})).toBeVisible();
  await expect(page.getByText('Fixture meal',{exact:true})).toHaveCount(0);
});

test('strict account without a reviewed named station cannot fetch board or stream',async({page})=>{
  const f=await fixture(page,'kitchen',[]);
  await page.goto('/kitchen');
  await expect(page.getByRole('heading',{name:'Ticket station unavailable'})).toBeVisible();
  expect(f.requests).toEqual([]);
});

test('tablet Kitchen only shows an empty queue after a successful ticket read',async({page})=>{
  await fixture(page,'kitchen',['kitchen']);
  await page.setViewportSize({width:820,height:1024});
  let state='outage';
  await page.route('**/api/kitchen/tickets*',route=>{
    expect(route.request().method()).toBe('GET');
    expect(new URL(route.request().url()).searchParams.get('station')).toBe('kitchen');
    if(state==='outage')return route.fulfill({status:503,json:{detail:'Fictional station outage'}});
    if(state==='invalid')return route.fulfill({json:{items:[]}});
    if(state==='empty')return route.fulfill({json:[]});
    return route.fallback();
  });
  await page.goto('/kitchen');
  await expect(page.getByText(/Fictional station outage/)).toBeVisible();
  const empty=page.getByText('No tickets in this view.',{exact:true});
  await expect(empty).toHaveCount(0,{timeout:1500});
  await expect(page.getByText('No new',{exact:true})).toHaveCount(0);
  const retry=page.getByRole('button',{name:'Refresh',exact:true});
  state='ok';
  await retry.click();
  await expect(page.getByText('Fixture meal',{exact:true})).toBeVisible();
  state='invalid';
  await retry.click();
  await expect(page.getByRole('alert').filter({hasText:/Tickets unavailable/})).toBeVisible();
  await expect(empty).toHaveCount(0);
  await expect(page.getByText('Fixture meal',{exact:true})).toHaveCount(0);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
  state='empty';
  await retry.click();
  await expect(empty).toBeVisible();
  await expect(page.getByText(/Tickets unavailable/)).toHaveCount(0);
});

test('switching stations on tablet waits for that station and view before showing empty totals',async({page})=>{
  await fixture(page,'kitchen_barista',['kitchen','cafe']);
  await page.setViewportSize({width:1024,height:768});
  let release;
  const waiting=new Promise(resolve=>{release=resolve;});
  await page.route('**/api/kitchen/tickets*',async route=>{
    const query=new URL(route.request().url()).searchParams;
    if(query.get('station')!=='cafe')return route.fallback();
    await waiting;
    return route.fulfill({json:[]});
  });
  await page.goto('/kitchen?station=kitchen');
  await expect(page.getByText('Fixture meal',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'Cafe',exact:true}).click();
  await expect(page.getByText('Loading tickets…')).toBeVisible();
  await expect(page.getByText('Fixture meal',{exact:true})).toHaveCount(0);
  await expect(page.getByText('No tickets in this view.')).toHaveCount(0);
  await expect(page.getByText('Last refreshed —',{exact:true})).toBeVisible();
  release();
  await expect(page.getByText('No tickets in this view.')).toBeVisible();
  for(const [label,message] of [['All Day','No open kitchen items.'],['Line View','No matching lines.']]){
    await page.getByRole('button',{name:label,exact:true}).click();
    await expect(page.getByText(message,{exact:true})).toBeVisible();
  }
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
});
