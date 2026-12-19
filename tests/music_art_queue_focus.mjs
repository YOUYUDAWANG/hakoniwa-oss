import assert from 'node:assert/strict';
import { createTestServer, launchChromium } from './ux_r1_conn_talk_server.mjs';
const { srv } = createTestServer();
await new Promise(resolve => srv.listen(0,'127.0.0.1',resolve));
const browser=await launchChromium();
try {
  const page=await browser.newPage();
  await page.goto(`http://127.0.0.1:${srv.address().port}/shell-test`);
  const result=await page.evaluate(async () => {
    const { createArtQueueStrip } = await import('/static/space/music-art-queue-strip.js');
    const queue=createArtQueueStrip(()=>{});
    document.body.append(queue.root);
    const entries=[{id:'a',label:'甲',state:'storyboarding',count:1},{id:'b',label:'乙',state:'queued',count:1}];
    const update = rows => queue.update(rows,'',()=>{});
    update(entries);
    const head=queue.root.querySelector('.spm-pop-q-head');
    head.click();
    const rows=queue.root.querySelectorAll('.spm-pop-q-row');
    const focused=rows[1].querySelector('button');
    focused.focus();
    update([{...entries[0],state:'queued'},{...entries[1],state:'running'}]);
    const stable=queue.root.querySelectorAll('.spm-pop-q-row')[1]===rows[1]&&document.activeElement===focused;
    update([entries[0]]);
    return { stable, fallback:document.activeElement===head };
  });
  assert.deepEqual(result,{stable:true,fallback:true});
  console.log('music_art_queue_focus OK');
} finally { await browser.close(); srv.close(); }
