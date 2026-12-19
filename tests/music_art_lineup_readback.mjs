import assert from 'node:assert/strict';
import { createTestServer, launchChromium } from './ux_r1_conn_talk_server.mjs';
const { srv } = createTestServer();
await new Promise(resolve => srv.listen(0, '127.0.0.1', resolve));
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  const oldRead = Promise.withResolvers(), readStarted = Promise.withResolvers();
  const roster = [{team:'a',name:'甲'},{team:'b',name:'乙'}];
  await page.route('**/api/music/song-art/lineups**', async route => {
    if (route.request().method() === 'GET') {
      readStarted.resolve();
      await oldRead.promise;
      return route.fulfill({ json:{ok:true,lineups:[],history:[]} });
    }
    assert.equal(route.request().postDataJSON().operation,'add');
    return route.fulfill({json:{ok:true,lineups:[roster]}});
  });
  await page.goto(`http://127.0.0.1:${srv.address().port}/shell-test`);
  await page.evaluate(async (roles) => {
    const { createLineupShelf } = await import('/static/space/music-art-lineups.js');
    const groups = roles.map((role,i) => ({
      label:'作品'+i, roles:[{...role,work:'作品'+i,unit:'团'+i}],
    }));
    const shelf = createLineupShelf({enabled:true,getGroups:()=>groups,onPick(){},refresh:()=>shelf.paint()});
    document.body.append(shelf.root);
    window.__lineupsFixture = shelf;
    shelf.ensure();
  }, roster);
  await readStarted.promise;
  await page.evaluate(roles => window.__lineupsFixture.save(roles), roster);
  const shelf = page.getByRole('group',{name:'收藏阵容',exact:true});
  await shelf.getByRole('button',{name:'甲 × 乙'}).waitFor();
  const older = page.waitForResponse(r => r.request().method() === 'GET' && r.url().includes('/lineups'));
  oldRead.resolve();
  await older;
  await page.evaluate(() => new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  assert.equal(await shelf.getByRole('button',{name:'甲 × 乙'}).count(),1);
  await page.close();
  for (const width of [390,1280]) {
    const retryPage=await browser.newPage({viewport:{width,height:840}});
    retryPage.setDefaultTimeout(2700);
    const requests=[], errors=[];
    if(width===390) await retryPage.addInitScript(() => localStorage.setItem('hk.space.music.cast-lineups.v1',JSON.stringify([[{team:'b',name:'乙'},{team:'a',name:'甲'}]])));
    retryPage.on('pageerror',error=>errors.push(String(error)));
    const waiting=Promise.withResolvers(), release=Promise.withResolvers();
    await retryPage.route('**/api/music/song-art/lineups**', async route => {
      requests.push(route.request().method());
      if(requests.length===1) return route.fulfill({status:503,json:{error:'synthetic'}});
      waiting.resolve();
      await release.promise;
      return route.fulfill({json:{ok:true,lineups:[roster],history:[]}});
    });
    await retryPage.goto(`http://127.0.0.1:${srv.address().port}/shell-test`);
    await retryPage.evaluate(async roles=>{
      const {openSongArtMenu}=await import('/static/space/music-art-popover.js');
      const castCatalog=roles.map((role,i)=>({label:'合成作品'+i,units:[{key:role.team,label:'合成团'+i,aliases:[],members:[{name:role.name,aliases:[]}]}]}));
      const layer=document.createElement('div');
      layer.className='hk-space-root';
      const anchor=document.createElement('button');
      anchor.textContent='合成曲绘入口';
      layer.append(anchor);
      document.body.append(layer);
      openSongArtMenu(anchor,()=>({song:{id:'fixture',title:'合成曲'},castCatalog,canRedraw:true,currentSubject:'cast',cast:{},onSetSubject:()=>{}}));
    },roster);
    await retryPage.getByRole('button',{name:/^角色：/}).press('Enter');
    const refresh=retryPage.getByRole('button',{name:'重试账号收藏'});
    await refresh.waitFor();
    assert.deepEqual(requests,['GET'],'render cannot automatically retry or write');
    if(width===390) assert.ok(await retryPage.getByRole('button',{name:/乙 × 甲 · 本机/}).isVisible());
    await refresh.focus();
    await retryPage.keyboard.press('Enter');
    await waiting.promise;
    await retryPage.keyboard.press('Space');
    assert.deepEqual(requests,['GET','GET'],'retry cannot be queued twice');
    release.resolve();
    const restored=retryPage.getByRole('button',{name:'甲 × 乙'});
    await restored.waitFor();
    assert.ok(await restored.evaluate(el=>el===document.activeElement),'the recovered lineup takes keyboard focus');
    assert.equal(await refresh.count(),0);
    assert.deepEqual(errors,[]);
    await retryPage.close();
  }
  console.log('music_art_lineup_readback OK');
} finally { await browser.close(); srv.close(); }
