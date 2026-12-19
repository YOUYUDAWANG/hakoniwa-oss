// Run via HAKONIWA_TEST_MAIL_BROWSER=1 pytest tests/test_mail_single_done.py.
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';
import assert from 'node:assert/strict';

let raw = '';
for await (const chunk of process.stdin) raw += chunk;
const {detail, list, width} = JSON.parse(raw);
const base = 'http://127.0.0.1:30164';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
  <div id="toast-host" popover="manual"></div><div id="root"></div>
  <script type="module">
    import {createMailView} from '/static/space/mail-view.js';
    const mail = createMailView();
    document.getElementById('root').append(mail.root);
    mail.openMessageById(${JSON.stringify(detail.thread.target_msg_id)}, ${JSON.stringify(detail.thread.account)});
  </script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage({viewport:{width,height:860}, reducedMotion:'reduce'});
  page.setDefaultTimeout(5000);
  const writes = [];
  page.on('pageerror', err => console.error(err.message));
  await page.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), p = url.pathname;
    if (url.origin !== base) return route.abort();
    if (p === '/') return route.fulfill({contentType:'text/html',body:html});
    if (req.method() !== 'GET') {
      writes.push({p, body:req.postDataJSON()});
      return route.fulfill({json:{ok:true}});
    }
    if (p === '/api/mailbox/threads') return route.fulfill({json:list});
    if (p.startsWith('/api/mailbox/threads/')) {
      if (url.searchParams.get('message_id') !== detail.thread.target_msg_id
        || url.searchParams.get('account') !== detail.thread.account) return route.abort();
      return route.fulfill({json:detail});
    }
    if (p.startsWith('/api/')) return route.fulfill({json:{}});
    if (!p.startsWith('/static/')) return route.abort();
    try {
      await route.fulfill({contentType:'text/javascript',body:await readFile('hakoniwa'+p)});
    } catch { await route.abort(); }
  });
  await page.goto(base);
  const summary = await page.locator('.sp-mail-summary-text').innerText();
  const due = await page.locator('.sp-mail-summary-due').allInnerTexts();
  const done = page.getByRole('button', {name:'标为已处理', exact:true});
  if (!detail.thread.action) {
    assert.equal(await done.count(), 0);
    assert.deepEqual(writes, []);
    console.log(JSON.stringify({summary,due}));
  } else {
    const text = await page.locator('.sp-mail-state-bar.is-action').innerText();
    const sent = page.waitForRequest(req=>req.url().endsWith('/api/mail/info/done'));
    await done.click();
    await sent;
    assert.deepEqual(writes.map(w=>w.p), ['/api/mail/info/done']);
    console.log(JSON.stringify({text,summary,due,body:writes[0].body}));
  }
} finally {
  await browser.close();
}
