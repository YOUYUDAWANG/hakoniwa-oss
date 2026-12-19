import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:41915';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-music.css"><link rel="stylesheet" href="/static/space/space-music-ideas.css">
<button id="anchor">曲绘灵感</button>
<script type="module">
import {openArtIdeaMenu} from '/static/space/music-art-idea-popover.js';
window.rolls=[];window.jobs=0;
const roles=[{team:'合成组合甲',name:'合成角色甲',work:'合成作品甲'},{team:'合成组合乙',name:'合成角色乙',work:'合成作品乙'}];
document.querySelector('#anchor').onclick=e=>openArtIdeaMenu(e.currentTarget,{
  hasSourceArt:true,
  getIdea:(mode,opts)=>{
    rolls.push({mode,...opts});
    return mode==='mystery' ? {blind:true} : {
      blind:false,name:opts.lockedPremise||'合成的一幕',note:'只用于浏览器验收',
      roles:opts.locked.length ? opts.locked : roles,
      style:[opts.lockedStyle||'paper','合成纸面风格'],
    };
  },
  onDraw:async()=>{jobs++;return {ok:false};},
});
</script>`;
const browser=await launchChromium();
try{
  for(const width of [390,1280]){
    const page=await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});
    page.setDefaultTimeout(4500);
    const errors=[],bad=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url());
      if(u.origin!==origin)return route.abort();
      if(u.pathname==='/fixture')return route.fulfill({contentType:'text/html',body:html});
      if(u.pathname==='/api/music/autocontinue' || u.pathname.startsWith('/api/music/sessions/')){
        return route.fulfill({json:{on:false}});
      }
      if(req.method()!=='GET'||!u.pathname.startsWith('/static/')||!/\.(js|css)$/.test(u.pathname)){
        bad.push(u.pathname);return route.abort();
      }
      if(live)return route.continue();
      const mime=u.pathname.endsWith('.css')?'text/css':'text/javascript';
      try{return await route.fulfill({contentType:mime,body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});}
      catch{return route.abort();}
    });
    await page.goto(origin+'/fixture');
    await page.getByRole('button',{name:'曲绘灵感'}).click();
    const dialog=page.getByRole('dialog',{name:'曲绘灵感'});
    const role=dialog.getByRole('button',{name:/合成角色甲/});
    const pressKeepsNode=async (locator,expected)=>{
      await locator.evaluate(el=>{window.sameButton=el;});
      await locator.press('Space');
      assert.equal(await locator.getAttribute('aria-pressed'),String(expected));
      assert.ok(await locator.evaluate(el=>el===window.sameButton&&document.activeElement===el),'pinning must not replace or blur the control');
    };
    await pressKeepsNode(role,true);
    await pressKeepsNode(role,false);
    await pressKeepsNode(role,true);
    await pressKeepsNode(dialog.getByRole('button',{name:/合成纸面风格/}),true);
    await pressKeepsNode(dialog.getByRole('button',{name:/合成的一幕/}),true);
    const reroll=dialog.getByRole('button',{name:'再抽一个'});
    await reroll.press('Enter');
    const kept=await page.evaluate(()=>rolls.at(-1));
    assert.deepEqual([kept.locked.map(x=>x.name),kept.lockedStyle,kept.lockedPremise],[['合成角色甲'],'paper','合成的一幕']);
    await dialog.getByRole('button',{name:'恢复全随机'}).press('Enter');
    assert.ok(await reroll.evaluate(el=>document.activeElement===el),'focus returns to reroll when reset vanishes');
    await dialog.getByRole('button',{name:'平行世界',exact:true}).press('Enter');
    const style=dialog.getByRole('button',{name:'保画风 · 换跨作角色'});
    await pressKeepsNode(style,true);
    await dialog.getByRole('button',{name:'命运盲盒',exact:true}).press('Enter');
    await dialog.getByText('成图后才揭晓').waitFor();
    assert.equal(await dialog.getByRole('button',{name:/合成角色/}).count(),0);
    assert.equal(await page.evaluate(()=>jobs),0,'browsing and pinning cannot submit generation');
    assert.deepEqual(bad,[]);assert.deepEqual(errors,[]);
    await page.close();
    console.log('CURVE_IDEA_PIN_FOCUS',width);
  }
}finally{await browser.close();}
