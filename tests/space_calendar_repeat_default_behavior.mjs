import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:30796';
const html=`<!doctype html><meta charset="utf-8"><button id="new">合成日程</button>
<script type="module">
import {createCalendarView} from '/static/space/calendar-view.js';
const view=createCalendarView();document.body.append(view.root);
document.querySelector('#new').onclick=()=>view.openNewEvent('2027-01-31');
</script>`;
const browser=await launchChromium();
try {
 const page=await browser.newPage();
 const writes=[];
 await page.route('**/*',async route=>{
   const u=new URL(route.request().url());
   if(u.origin!==base)return route.abort();
   if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname.startsWith('/api/')) {
     if(route.request().method()!=='GET')writes.push(route.request().method());
     return route.fulfill({json:{}});
   }
   if(u.pathname.startsWith('/static/')&&u.pathname.endsWith('.js')){
     const f=path.resolve(root,u.pathname.slice('/static/'.length));
     if(f.startsWith(root)&&fs.existsSync(f))return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
   }
   return route.fulfill({status:404});
 });
 await page.goto(base);
 await page.getByRole('button',{name:'合成日程'}).click();
 const dialog=page.locator('dialog.sp-cal-dialog');
 const start=dialog.locator('input[type=date]').first();
 const until=dialog.getByLabel('重复到哪天为止');
 await dialog.getByLabel('重复',{exact:true}).selectOption('weekly');
 assert.equal(await until.inputValue(),'2027-04-30','three months from the 31st stays in the target month');
 await start.fill('2027-11-30');
 assert.equal(await until.inputValue(),'2028-02-29','the untouched default follows the new date across a leap year');
 await until.fill('2028-01-07');
 await start.fill('2027-12-02');
 assert.equal(await until.inputValue(),'2028-01-07','do not replace a user-selected end date');
 await page.keyboard.press('Escape');
 assert.deepEqual(writes,[]);
 console.log('space_calendar_repeat_default_behavior OK');
} finally {await browser.close();}
