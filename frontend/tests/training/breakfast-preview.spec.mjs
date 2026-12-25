import { createHash, randomUUID } from 'node:crypto';
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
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
  return name;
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

// Silent 1s color-only test media. No owner narration, guest data or real media approval.
const revisionFixtures = ['AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAANhbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAA+gAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAAox0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAA+gAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAACAAAAAgAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAAPoAAAgAAABAAAAAAIEbWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAABAAAAAQABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAABr21pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAAW9zdGJsAAAAv3N0c2QAAAAAAAAAAQAAAK9hdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAACAAIABIAAAASAAAAAAAAAABFUxhdmM2MS4xOS4xMDEgbGlieDI2NAAAAAAAAAAAAAAAGP//AAAANWF2Y0MBZAAK/+EAGGdkAAqs2UlsBEAAAAMAQAAAAwIDxIllgAEABmjr48siwP34+AAAAAAQcGFzcAAAAAEAAAABAAAAFGJ0cnQAAAAAAAAXeAAAAAAAAAAYc3R0cwAAAAAAAAABAAAABAAAEAAAAAAUc3RzcwAAAAAAAAABAAAAAQAAAChjdHRzAAAAAAAAAAMAAAABAAAgAAAAAAEAAEAAAAAAAgAAEAAAAAAcc3RzYwAAAAAAAAABAAAAAQAAAAQAAAABAAAAJHN0c3oAAAAAAAAAAAAAAAQAAALKAAAADQAAAAwAAAAMAAAAFHN0Y28AAAAAAAAAAQAAA5EAAABhdWR0YQAAAFltZXRhAAAAAAAAACFoZGxyAAAAAAAAAABtZGlyYXBwbAAAAAAAAAAAAAAAACxpbHN0AAAAJKl0b28AAAAcZGF0YQAAAAEAAAAATGF2ZjYxLjcuMTAzAAAACGZyZWUAAAL3bWRhdAAAAq0GBf//qdxF6b3m2Ui3lizYINkj7u94MjY0IC0gY29yZSAxNjQgcjMxMDggMzFlMTlmOSAtIEguMjY0L01QRUctNCBBVkMgY29kZWMgLSBDb3B5bGVmdCAyMDAzLTIwMjMgLSBodHRwOi8vd3d3LnZpZGVvbGFuLm9yZy94MjY0Lmh0bWwgLSBvcHRpb25zOiBjYWJhYz0xIHJlZj0zIGRlYmxvY2s9MTowOjAgYW5hbHlzZT0weDM6MHgxMTMgbWU9aGV4IHN1Ym1lPTcgcHN5PTEgcHN5X3JkPTEuMDA6MC4wMCBtaXhlZF9yZWY9MSBtZV9yYW5nZT0xNiBjaHJvbWFfbWU9MSB0cmVsbGlzPTEgOHg4ZGN0PTEgY3FtPTAgZGVhZHpvbmU9MjEsMTEgZmFzdF9wc2tpcD0xIGNocm9tYV9xcF9vZmZzZXQ9LTIgdGhyZWFkcz0xIGxvb2thaGVhZF90aHJlYWRzPTEgc2xpY2VkX3RocmVhZHM9MCBucj0wIGRlY2ltYXRlPTEgaW50ZXJsYWNlZD0wIGJsdXJheV9jb21wYXQ9MCBjb25zdHJhaW5lZF9pbnRyYT0wIGJmcmFtZXM9MyBiX3B5cmFtaWQ9MiBiX2FkYXB0PTEgYl9iaWFzPTAgZGlyZWN0PTEgd2VpZ2h0Yj0xIG9wZW5fZ29wPTAgd2VpZ2h0cD0yIGtleWludD0yNTAga2V5aW50X21pbj00IHNjZW5lY3V0PTQwIGludHJhX3JlZnJlc2g9MCByY19sb29rYWhlYWQ9NDAgcmM9Y3JmIG1idHJlZT0xIGNyZj0yMy4wIHFjb21wPTAuNjAgcXBtaW49MCBxcG1heD02OSBxcHN0ZXA9NCBpcF9yYXRpbz0xLjQwIGFxPTE6MS4wMACAAAAAFWWIhAAS//73rd+BTcMrNWu33bdPwQAAAAlBmiNsQQ/+q4AAAAAIQZ5BeII/L6EAAAAIAZ5iakEPNSA=','AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAANhbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAA+gAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAAox0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAA+gAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAACAAAAAgAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAAPoAAAgAAABAAAAAAIEbWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAABAAAAAQABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAABr21pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAAW9zdGJsAAAAv3N0c2QAAAAAAAAAAQAAAK9hdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAACAAIABIAAAASAAAAAAAAAABFUxhdmM2MS4xOS4xMDEgbGlieDI2NAAAAAAAAAAAAAAAGP//AAAANWF2Y0MBZAAK/+EAGGdkAAqs2UlsBEAAAAMAQAAAAwIDxIllgAEABmjr48siwP34+AAAAAAQcGFzcAAAAAEAAAABAAAAFGJ0cnQAAAAAAAAXaAAAAAAAAAAYc3R0cwAAAAAAAAABAAAABAAAEAAAAAAUc3RzcwAAAAAAAAABAAAAAQAAAChjdHRzAAAAAAAAAAMAAAABAAAgAAAAAAEAAEAAAAAAAgAAEAAAAAAcc3RzYwAAAAAAAAABAAAAAQAAAAQAAAABAAAAJHN0c3oAAAAAAAAAAAAAAAQAAALIAAAADQAAAAwAAAAMAAAAFHN0Y28AAAAAAAAAAQAAA5EAAABhdWR0YQAAAFltZXRhAAAAAAAAACFoZGxyAAAAAAAAAABtZGlyYXBwbAAAAAAAAAAAAAAAACxpbHN0AAAAJKl0b28AAAAcZGF0YQAAAAEAAAAATGF2ZjYxLjcuMTAzAAAACGZyZWUAAAL1bWRhdAAAAq0GBf//qdxF6b3m2Ui3lizYINkj7u94MjY0IC0gY29yZSAxNjQgcjMxMDggMzFlMTlmOSAtIEguMjY0L01QRUctNCBBVkMgY29kZWMgLSBDb3B5bGVmdCAyMDAzLTIwMjMgLSBodHRwOi8vd3d3LnZpZGVvbGFuLm9yZy94MjY0Lmh0bWwgLSBvcHRpb25zOiBjYWJhYz0xIHJlZj0zIGRlYmxvY2s9MTowOjAgYW5hbHlzZT0weDM6MHgxMTMgbWU9aGV4IHN1Ym1lPTcgcHN5PTEgcHN5X3JkPTEuMDA6MC4wMCBtaXhlZF9yZWY9MSBtZV9yYW5nZT0xNiBjaHJvbWFfbWU9MSB0cmVsbGlzPTEgOHg4ZGN0PTEgY3FtPTAgZGVhZHpvbmU9MjEsMTEgZmFzdF9wc2tpcD0xIGNocm9tYV9xcF9vZmZzZXQ9LTIgdGhyZWFkcz0xIGxvb2thaGVhZF90aHJlYWRzPTEgc2xpY2VkX3RocmVhZHM9MCBucj0wIGRlY2ltYXRlPTEgaW50ZXJsYWNlZD0wIGJsdXJheV9jb21wYXQ9MCBjb25zdHJhaW5lZF9pbnRyYT0wIGJmcmFtZXM9MyBiX3B5cmFtaWQ9MiBiX2FkYXB0PTEgYl9iaWFzPTAgZGlyZWN0PTEgd2VpZ2h0Yj0xIG9wZW5fZ29wPTAgd2VpZ2h0cD0yIGtleWludD0yNTAga2V5aW50X21pbj00IHNjZW5lY3V0PTQwIGludHJhX3JlZnJlc2g9MCByY19sb29rYWhlYWQ9NDAgcmM9Y3JmIG1idHJlZT0xIGNyZj0yMy4wIHFjb21wPTAuNjAgcXBtaW49MCBxcG1heD02OSBxcHN0ZXA9NCBpcF9yYXRpbz0xLjQwIGFxPTE6MS4wMACAAAAAE2WIhAAS//73rd+BNoFa7fdt0/EAAAAJQZojbEEP/quAAAAACEGeQXiCPy+hAAAACAGeYmpBDzUg'];

test('approved fictional revision needs fresh video quiz and supervisor permission after owner-test unlock',async({page})=>{
  test.setTimeout(90000);
  const name=await openOwnerPractice(page,'cashier','Take a room breakfast');
  const root=dirname(process.env.TRAINING_PREVIEW_KEY_FILE), media=join(root,'approved-media');
  // This suite is run only by the fresh fictional owner-preview launcher.
  // Refuse an existing directory instead of touching any actual approved media.
  await mkdir(media);
  const lessonId='BF-CASHIER-01',title='Take a room breakfast';
  async function publish(index){
    const bytes=Buffer.from(revisionFixtures[index],'base64'),revision=createHash('sha256').update(bytes).digest('hex');
    await writeFile(join(media,'fixture.mp4'),bytes);
    await writeFile(join(media,'manifest.json'),JSON.stringify({[lessonId]:{approved:true,file:'fixture.mp4',sha256:revision}}));
    return revision;
  }
  async function studentQuiz(){
    await page.goto('/training');
    await page.getByRole('button',{name:new RegExp('^'+title)}).click();
    const dialog=page.getByRole('dialog',{name:'Lesson overview'});
    const video=dialog.locator('video');await video.waitFor();
    await video.evaluate(async e=>{if(e.readyState<1)await new Promise((resolve,reject)=>{e.addEventListener('loadedmetadata',resolve,{once:true});e.addEventListener('error',reject,{once:true});});await e.play();});
    await dialog.getByRole('button',{name:'I finished watching — questions'}).click();
    await dialog.getByRole('radio',{name:"Use only that guest's slot and leave the other available."}).check();
    await dialog.getByRole('radio',{name:'Review and use the current confirmed amount.'}).check();
    await dialog.getByRole('button',{name:'Check my answers'}).click();
    await expect(dialog.getByText('Questions passed. Ask your supervisor to open this practice.')).toBeVisible();
    await expect(dialog.getByRole('button',{name:'Start practice',exact:true})).toBeDisabled();
  }
  async function supervisorOpen(){
    await page.goto('/training/trainer');
    await page.getByLabel('Trainer access key').fill((await readFile(process.env.TRAINING_PREVIEW_KEY_FILE,'utf8')).trim());
    await page.getByRole('button',{name:'Open training results'}).click();
    const profile=page.locator('.trainer-person').filter({hasText:name});
    await expect(profile.getByText(/Take a room breakfast · Closed/)).toBeVisible();
    await profile.getByRole('button',{name:'Open owner-preview practice'}).first().click();
    await expect(profile.getByText(/Take a room breakfast · Open/)).toBeVisible();
  }
  async function openPassedLesson(){
    await page.goto('/training');await page.getByRole('button',{name:new RegExp('^'+title)}).click();
    const dialog=page.getByRole('dialog',{name:'Lesson overview'});
    await expect(dialog.getByRole('button',{name:'Start practice',exact:true})).toBeEnabled();
    await dialog.getByRole('button',{name:'Start practice',exact:true}).click();
    await expect(page.getByRole('complementary',{name:'Practice instructions'}).getByRole('heading',{name:title})).toBeVisible();
  }
  try{
    const first=await publish(0);await studentQuiz();await supervisorOpen();await openPassedLesson();
    const second=await publish(1);expect(second).not.toBe(first);
    await studentQuiz();await supervisorOpen();await openPassedLesson();
  }finally{await rm(media,{recursive:true,force:true});}
});
