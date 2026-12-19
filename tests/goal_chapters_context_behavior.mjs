import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';
const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:30796';
const root=new URL('../hakoniwa/static/',import.meta.url);
const browser=await launchChromium();
try{
 const page=await browser.newPage({viewport:{width:process.argv.includes('--desktop')?1280:390,height:844}});
 page.setDefaultTimeout(3500);
 const errors=[];
 page.on('pageerror',error=>errors.push(error.message));
 await page.route('**/*',async route=>{
  const u=new URL(route.request().url());
  if(u.origin!==base)return route.abort();
  if(u.pathname==='/synthetic-goal-chapters')return route.fulfill({contentType:'text/html',body:`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/space/space.css"><script type="module">
    import {createGoalsChaptersSection} from '/static/space/goals-chapters.js';
    const section=createGoalsChaptersSection();
    document.body.append(section.root); await section.refresh();
  </script>`});
  if(u.pathname==='/api/c/goals')return route.fulfill({json:{items:[{id:7,title:'日语口语',area:'学习',status:'进行中'},{id:8,title:'周末骑车',area:'生活',status:'进行中'}]}});
  if(u.pathname==='/api/c/goal_logs')return route.fulfill({json:{items:[
    {goal_id:7,note:'今天练了一轮简短自我介绍',on_date:'2026-12-06'},
    {goal_id:7,note:'【转折点】第一次主动问路',on_date:'2026-11-29'},
    {goal_id:7,note:'【顿悟】句子可以先说结论',on_date:'2026-11-26'},
    {goal_id:7,note:'【停下来想想】休息后重来',on_date:'2026-11-25'},
    {goal_id:7,note:'把例句读三遍',on_date:'2026-11-24'},
  ]}});
  if(u.pathname==='/api/c/life_events')return route.fulfill({json:{items:[
   {kind:'里程碑',title:'日语口语第一次过关',on_date:'2026-12-02'},
   {kind:'里程碑',title:'收到新相机',on_date:'2026-12-03'},
   {kind:'学业',title:'提交开题报告',on_date:'2026-12-04'},
  ]}});
  if(u.pathname==='/api/c/excerpts')return route.fulfill({json:{items:[{tags:'学习,表达',text:'把话讲得再短一点',on_date:'2026-12-05'}]}});
  if(u.pathname.startsWith('/api/'))return route.fulfill({json:{items:[]}});
  if(u.pathname.startsWith('/static/')){
   if(live)return route.continue();
   const f=new URL(u.pathname.slice('/static/'.length),root);
   if(f.href.startsWith(root.href)&&fs.existsSync(f))return route.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f,'utf8')});
  }
  return route.fulfill({status:404});
 });
 await page.goto(base+'/synthetic-goal-chapters');
 await page.getByRole('button',{name:/日语口语/}).click();
 const dialog=page.getByRole('dialog');
 await dialog.getByText('今天练了一轮简短自我介绍',{exact:false}).waitFor();
 assert.equal(await dialog.getByText('收到新相机',{exact:false}).count(),0,'a generic milestone is not progress for every goal');
 const summary=dialog.locator('summary').filter({hasText:/可能相关/});
 await summary.waitFor();
 assert.equal(await dialog.getByText('提交开题报告',{exact:false}).isVisible(),false,'suggested context is separate from recorded progress');
 await summary.press('Enter');
 for(const text of ['日语口语第一次过关','提交开题报告','把话讲得再短一点'])await dialog.getByText(text,{exact:false}).waitFor();
 const toggler=dialog.getByRole('button',{name:'只看关键节点（3）'});
 await toggler.waitFor();
 const draft=dialog.getByRole('textbox',{name:'记录目标进展'});
 await draft.fill('这个未提交草稿必须留着');
 await toggler.press('Enter');
 assert.equal(await toggler.getAttribute('aria-pressed'),'true');
 assert.equal(await toggler.evaluate(el=>el===document.activeElement),true);
 assert.equal(await draft.inputValue(),'这个未提交草稿必须留着');
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),await page.evaluate(()=>window.innerWidth));
 for(const text of ['第一次主动问路','句子可以先说结论','休息后重来'])await dialog.getByText(text,{exact:false}).waitFor();
 assert.equal(await dialog.getByText('今天练了一轮简短自我介绍',{exact:false}).count(),0);
 assert.equal(await dialog.getByText('把例句读三遍',{exact:false}).count(),0);
 assert.equal(await summary.evaluate(el=>el.parentElement.open),true);
 await dialog.getByText('提交开题报告',{exact:false}).waitFor();
 await toggler.press('Enter');
 await dialog.getByText('把例句读三遍',{exact:false}).waitFor();
 assert.equal(await toggler.getAttribute('aria-pressed'),'false');
 await dialog.getByRole('button',{name:'关闭档案'}).click();
 await page.getByRole('button',{name:/周末骑车/}).click();
 await dialog.getByText('这个目标还没有历史章节记录。',{exact:true}).waitFor();
 assert.equal(await dialog.locator('summary').count(),0);
 assert.equal(await dialog.getByRole('button',{name:/只看关键节点/}).count(),0);
 assert.deepEqual(errors,[]);
 console.log('Goal chapters: only recorded key moments, with draft and disclosure preserved');
}finally{await browser.close();}
