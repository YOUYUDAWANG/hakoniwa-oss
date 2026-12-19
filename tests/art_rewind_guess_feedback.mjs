import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const live = process.argv.includes('--live');
const baseline = process.argv.includes('--baseline');
const base = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:40841';
const root = new URL('../hakoniwa/static/', import.meta.url);
const browser = await launchChromium();
try {
  for (const [width,theme] of [[390,'dark'],[390,'light'],[1280,'dark'],[1280,'light']]) {
    const page = await browser.newPage({viewport:{width,height:844},colorScheme:'light'});
    const paths=[], errors=[];
    page.on('pageerror',err=>errors.push(err.message));
    await page.addInitScript(theme => { localStorage.setItem('hk.space.appearance',theme); Math.random=()=>0.9999; },theme);
    await page.route('**/*', route => {
      const req=route.request(), u=new URL(req.url());
      if (u.origin!==base || req.method()!=='GET') return route.abort();
      if (u.pathname.startsWith('/api/')) {
        paths.push(u.pathname);
        if (u.pathname==='/api/music/song-art/gallery') return live?route.continue():route.fulfill({status:401,json:{}});
        return route.abort();
      }
      if (u.pathname.startsWith('/static/')) {
        if (live) return route.continue();
        const f=new URL(u.pathname.slice(8),root);
        if (f.href.startsWith(root.href)&&fs.existsSync(f)&&fs.statSync(f).isFile()) {
          return route.fulfill({body:fs.readFileSync(f),contentType:f.pathname.endsWith('.js')?'text/javascript':f.pathname.endsWith('.css')?'text/css':'text/html'});
        }
      }
      return route.abort();
    });
    await page.goto(base+'/static/lab/art-rewind/index.html');
    await page.waitForFunction(()=>document.querySelector('#art').naturalWidth>0);
    assert.equal(await page.locator('html').getAttribute('data-space-appearance'),theme);
    const ax = await page.locator('main').ariaSnapshot();
    assert.match(ax,/img.*等待揭晓歌名的曲绘/);
    const round = await page.locator('#number').textContent();
    assert.deepEqual(paths,[]);
    await page.getByRole('button',{name:'用我的近期曲绘'}).click();
    const login=page.getByRole('link',{name:'登录箱庭',exact:true});
    await login.waitFor();
    assert.equal(await page.locator('#number').textContent(),round);
    const contrast=await login.evaluate(link=>{
      const lum=color=>color.match(/\d+/g).slice(0,3).map(v=>Number(v)/255)
        .map(v=>v<=0.04045?v/12.92:((v+0.055)/1.055)**2.4)
        .reduce((sum,v,i)=>sum+v*[0.2126,0.7152,0.0722][i],0);
      const bg=lum(getComputedStyle(document.body).backgroundColor);
      const [a,b]=[lum(getComputedStyle(link).color),bg].sort((a,b)=>a-b);
      return (b+0.05)/(a+0.05);
    });
    await page.getByRole('button',{name:'沿河的午后',exact:true}).press('Enter');
    assert.equal(await page.locator('#prompt').textContent(),'雾过站台');
    const wrong=await page.locator('#verdict').textContent();
    if (baseline) {
      assert.equal(wrong,'原来是这一首。');
      assert.match(ax,/figure/);
      if(theme==='dark')assert.ok(contrast<4.5);
      console.log(width,theme,contrast.toFixed(2), 'baseline:' ,ax.split('\n').find(line=>line.includes('figure'))?.trim());
    } else {
      assert.equal(wrong,'没猜中。');
      assert.doesNotMatch(ax,/figure|暂时读不到|重试这张/);
      assert.ok(contrast>=4.5,`sign-in contrast ${contrast}`);
      assert.match(await login.evaluate(el=>getComputedStyle(el).textDecorationLine),/underline/);
      await page.locator('#next').press('Enter');
      await page.getByRole('button',{name:'沿河的午后',exact:true}).press('Enter');
      assert.equal(await page.locator('#verdict').textContent(),'猜对了。');
      await page.locator('#next').press('Enter');
      await page.locator('#flip').press('Enter');
      assert.equal(await page.locator('#verdict').textContent(),'翻到了这一首。');
      assert.deepEqual(paths,['/api/music/song-art/gallery']);
      assert.deepEqual(errors,[]);
      console.log(width,theme,contrast.toFixed(2),'wrong, correct, neutral flip; no phantom figure in accessibility tree');
    }
    await page.close();
  }
} finally { await browser.close(); }
