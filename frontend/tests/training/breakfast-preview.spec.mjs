import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { expect, test } from '@playwright/test';

test.skip(process.env.POS_TRAINING_BREAKFAST_PREVIEW !== '1', 'Explicit owner-preview process only');

async function openOwnerPractice(page, role, title) {
  const name = 'Owner preview ' + role + ' ' + randomUUID().slice(0, 8);
  await page.goto('/training');
  await expect(page.getByText(/Owner preview only\. Breakfast practice/)).toBeVisible();
  await page.getByRole('button',{name:'This is my first visit'}).click();
  await page.getByLabel('Practice name',{exact:true}).fill(name);
  await page.getByLabel('Your duty').selectOption(role);
  await page.getByLabel('Passcode',{exact:true}).fill('Practice-123');
  await page.getByRole('button',{name:'Start my course'}).click();
  await page.getByRole('button',{name:new RegExp('^'+title)}).click();
  const lesson = page.getByRole('dialog',{name:'Lesson overview'});
  await expect(lesson.getByRole('button',{name:'Start guided practice',exact:true})).toBeDisabled();
  await page.keyboard.press('Escape');
  await page.goto('/training/trainer');
  await page.getByLabel('Trainer access key').fill((await readFile(process.env.TRAINING_PREVIEW_KEY_FILE,'utf8')).trim());
  await page.getByRole('button',{name:'Open training results'}).click();
  const profile=page.locator('.trainer-person').filter({hasText:name});
  await profile.getByRole('button',{name:'Open owner-preview practice'}).first().click();
  await expect(profile.getByText(/· Open/).first()).toBeVisible();
  await page.goto('/training');
  await page.getByRole('button',{name:new RegExp('^'+title)}).click();
  await page.getByRole('dialog',{name:'Lesson overview'}).getByRole('button',{name:'Start guided practice',exact:true}).click();
  await expect(page.getByRole('complementary',{name:'Practice instructions'}).getByRole('heading',{name:title})).toBeVisible();
}

test('cashier owner preview uses actual included/extra checkout and authorizes one payment',async({page},info)=>{
  await page.setViewportSize({width:1600,height:1000});
  await openOwnerPractice(page,'cashier','Take a room breakfast');
  await page.getByLabel('Open register').selectOption({index:1});
  await page.getByLabel('Room / booking').selectOption({index:1});
  await page.getByRole('button',{name:'Guest 1 · Included'}).click();
  await page.getByLabel('Meal for guest 1').selectOption({label:'Practice Pancakes'});
  await page.getByLabel('Note for guest 1').fill('No butter');
  await page.getByRole('button',{name:/\+ Additional breakfast/}).click();
  await page.getByLabel('Meal for guest 3').selectOption({label:'Practice Pancakes'});
  await page.getByLabel('Note for guest 3').fill('No syrup');
  const guest3=page.locator('.card').filter({hasText:'Guest 3 · Additional'});
  await guest3.getByLabel(/Extra egg/).check();
  await page.getByRole('button',{name:'+ Add-on / extra item'}).click();
  await page.getByLabel('Add-on item 1').selectOption({label:'Practice Coffee · ₱80.00'});
  await expect(page.getByText(/Estimated charge:/)).toContainText('₱340.00');
  await page.getByRole('button',{name:'Send to kitchen'}).click();
  await expect(page.getByText('Kitchen ticket saved.',{exact:false})).toBeVisible();
  await page.getByRole('button',{name:'Confirm payment'}).click();
  await expect(page.getByText('Complete',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'Next breakfast order'}).click();
  await page.getByLabel('Room / booking').selectOption({index:1});
  await expect(page.getByText(/1 of 2 included meals available/)).toBeVisible();
  const coach=page.getByRole('complementary',{name:'Practice instructions'});
  await coach.getByRole('radio',{name:"Use only that guest's slot and leave the other available."}).check();
  await coach.getByRole('button',{name:'Check my work',exact:true}).click();
  await expect(coach.getByRole('heading',{name:'Task passed',exact:true})).toBeVisible();
  await page.screenshot({path:info.outputPath('breakfast-cashier-owner-preview.png'),fullPage:true});
});

test('kitchen tablet owner preview shows guest-specific notes and independent handoff',async({page},info)=>{
  await page.setViewportSize({width:1024,height:768});
  await openOwnerPractice(page,'kitchen',"Cook each guest's breakfast");
  const coach=page.getByRole('complementary',{name:'Practice instructions'});
  await coach.getByRole('button',{name:'Hide instructions'}).click();
  await page.locator('.kds-controls').getByRole('button',{name:'Kitchen',exact:true}).click();
  const first=page.locator('.kds-line').filter({hasText:'Guest 1 · No butter'});
  await expect(first).toBeVisible();
  await first.getByRole('button',{name:'Start',exact:true}).click();
  await expect(first.getByText('Started',{exact:true})).toBeVisible();
  await first.getByRole('button',{name:'Ready',exact:true}).click();
  await page.locator('.kds-controls').getByRole('button',{name:'Ready',exact:true}).click();
  await expect(first).toBeVisible();
  await first.getByRole('button',{name:'Served',exact:true}).click();
  await page.locator('.kds-controls').getByRole('button',{name:'Active',exact:true}).click();
  await expect(page.getByText(/Guest 2 · Egg well done/)).toBeVisible();
  await coach.getByRole('button',{name:'Show instructions'}).click();
  await coach.getByRole('radio',{name:'No, only Guest 2.'}).check();
  await coach.getByRole('button',{name:'Check my work',exact:true}).click();
  await expect(coach.getByRole('heading',{name:'Task passed',exact:true})).toBeVisible();
  await page.screenshot({path:info.outputPath('breakfast-kitchen-tablet-owner-preview.png'),fullPage:true});
});
