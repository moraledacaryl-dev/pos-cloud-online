import { expect, test } from '@playwright/test';
for (const role of ['cashier','manager','reception']) test(`Booking verification controls for ${role}`,async({page})=>{
  await page.setViewportSize({width:1024,height:768});
  const permissions=['dashboard.view','pos.use','orders.manage','room_charges.view','room_charges.manage'];
  if(role!=='cashier') permissions.push('room_charges.verify_booking','room_charges.post_settlement');
  if(role==='manager') permissions.push('settings.manage');
  await page.route('**/api/**',async route=>{
    const url=new URL(route.request().url());
    const pathname=url.pathname;
    const stayDate=url.searchParams.get('stay_date');
    let json=[];
    if(pathname==='/api/auth/me') json={id:77,role:role==='reception'?'cashier':role,username:'synthetic-'+role,permissions};
    else if(pathname==='/api/room-charges') { expect(stayDate).toMatch(/^\d{4}-\d{2}-\d{2}$/); json=[{id:1,posting_status:'pending_frontdesk_post',posting_uuid:'DEMO-42',room_number:'302',guest_label:'Demo Folio Guest',charge_amount:135,booking_date:stayDate,order_no:'DEMO-1'}]; }
    else if(pathname==='/api/room-charges/in-house-bookings') { expect(stayDate).toMatch(/^\d{4}-\d{2}-\d{2}$/); json=[{id:1,room_number:'302',guest_label:'Sample Guest',booking_status:'in_house',stay_date:stayDate,is_active:true}]; }
    return route.fulfill({status:200,json});
  });
  await page.goto('/room-charges');
  await expect(page.getByRole('heading',{name:'Room Charge Queue'})).toBeVisible();
  await expect(page.getByText('Sample Guest')).toBeVisible();
  await expect(page.getByText('Demo Folio Guest',{exact:false}).first()).toBeVisible();
  if(role==='cashier'){
    await expect(page.getByText('Add manual booking',{exact:true})).toHaveCount(0);
    await expect(page.getByRole('button',{name:'Edit',exact:true})).toHaveCount(0);
    await expect(page.getByRole('button',{name:'Update Status',exact:true})).toHaveCount(0);
    await expect(page.getByText('No matching guest? Ask Reception to confirm before charging.')).toBeVisible();
  }else{
    await expect(page.getByText('Add manual booking',{exact:true})).toBeVisible();
    await expect(page.getByRole('button',{name:'Edit',exact:true})).toBeVisible();
    await expect(page.getByRole('button',{name:'Update Status',exact:true})).toBeVisible();
  }
  await expect(page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).resolves.toBeTruthy();
  await page.screenshot({path:`test-results/test-booking-${role}.png`,fullPage:true});
});
