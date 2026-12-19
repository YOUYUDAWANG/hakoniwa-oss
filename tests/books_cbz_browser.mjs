import assert from 'node:assert/strict';
import { launchChromium } from './_playwright_helper.mjs';

const PNG_1PX = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+2W5QAAAAASUVORK5CYII=',
  'base64',
);

function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i += 1) {
    c ^= buf[i];
    for (let k = 0; k < 8; k += 1) c = (c >>> 1) ^ (0xedb88320 & -(c & 1));
  }
  return (c ^ 0xffffffff) >>> 0;
}

function buildStoredZip(files) {
  const chunks = [], centrals = [];
  let offset = 0;
  for (const [name, data] of files) {
    const nameBuf = Buffer.from(name, 'utf8');
    const crc = crc32(data);
    const lfh = Buffer.alloc(30);
    lfh.writeUInt32LE(0x04034b50, 0);
    lfh.writeUInt16LE(20, 4);
    lfh.writeUInt32LE(crc, 14);
    lfh.writeUInt32LE(data.length, 18);
    lfh.writeUInt32LE(data.length, 22);
    lfh.writeUInt16LE(nameBuf.length, 26);
    chunks.push(lfh, nameBuf, data);

    const cdh = Buffer.alloc(46);
    cdh.writeUInt32LE(0x02014b50, 0);
    cdh.writeUInt16LE(20, 4);
    cdh.writeUInt16LE(20, 6);
    cdh.writeUInt32LE(crc, 16);
    cdh.writeUInt32LE(data.length, 20);
    cdh.writeUInt32LE(data.length, 24);
    cdh.writeUInt16LE(nameBuf.length, 28);
    cdh.writeUInt32LE(offset, 42);
    centrals.push(cdh, nameBuf);
    offset += 30 + nameBuf.length + data.length;
  }
  const cdBuf = Buffer.concat(centrals);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(files.length, 8);
  eocd.writeUInt16LE(files.length, 10);
  eocd.writeUInt32LE(cdBuf.length, 12);
  eocd.writeUInt32LE(offset, 16);
  return Buffer.concat([...chunks, cdBuf, eocd]);
}

const cbzBytes = buildStoredZip([
  ['002.png', PNG_1PX],
  ['010.png', PNG_1PX],
  ['001.png', PNG_1PX],
]);

const browser = await launchChromium();
try {
  const page = await browser.newPage({ locale: 'zh-CN' });
  const book = { id: 9, title: '物語上', extension: 'cbz', readable: true, series: { key: 'mono', title: '物語', volume: 1 } };
  const nextBook = { id: 10, title: '物語下', extension: 'epub', readable: true, series: { key: 'mono', title: '物語', volume: 2 } };
  const errors = [], writes = [], marks = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await page.route('**/*', async (route) => {
    const req = route.request(), path = new URL(req.url()).pathname;
    if (path === '/') {
      return route.fulfill({
        contentType: 'text/html',
        body: `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/space/space-books.css"><body><script type="module">
          import { openReader } from '/static/space/books-reader.js';
          window.__openedNext = [];
          window.reader = await openReader({ book: ${JSON.stringify(book)}, onOpenBook: (b) => window.__openedNext.push(b.id) });
          window.addEventListener('keydown', (e) => window.reader?.key?.(e));
        </script>`,
      });
    }
    if (path.startsWith('/static/')) return route.fulfill({ path: 'hakoniwa' + path });
    if (path.endsWith('/file')) return route.fulfill({ contentType: 'application/vnd.comicbook+zip', body: cbzBytes });
    if (path.endsWith('/reading') && req.method() === 'PUT') {
      writes.push(req.postDataJSON());
      return route.fulfill({ json: { ok: true } });
    }
    if (path.endsWith('/bookmarks') && req.method() === 'POST') {
      const bookmark = { id: 1, ...req.postDataJSON() }; marks.push(bookmark);
      return route.fulfill({ json: { bookmark } });
    }
    return route.fulfill({ json: { book, state: { cfi: 'cbz:1' }, bookmarks: marks, next_volume: nextBook } });
  });

  await page.goto('http://127.0.0.1:44119/');
  await page.locator('.bk-cbz-spread img').first().waitFor({ timeout: 6000 });
  assert.equal(await page.locator('foliate-view').count(), 0);
  await page.getByText('1 / 3').first().waitFor({ timeout: 3000 });
  await page.getByRole('button', { name: '跳到第 3 页' }).click();
  await page.getByText('3 / 3').first().waitFor({ timeout: 3000 });
  await page.getByRole('button', { name: '回到第 1 页' }).waitFor({ timeout: 3000 });
  await page.getByRole('button', { name: /下一卷 · 第 2 卷/ }).click({ timeout: 3000 });
  assert.deepEqual(await page.evaluate(() => window.__openedNext), [10]);
  await page.getByRole('button', { name: '回到第 1 页' }).click();
  await page.getByText('1 / 3').first().waitFor({ timeout: 3000 });
  await page.keyboard.press('ArrowLeft'); // RTL 翻到第 2 页
  await page.getByText('2 / 3').first().waitFor({ timeout: 3000 });
  await page.getByRole('button', { name: '添加书签' }).click();
  await page.getByRole('button', { name: '移除书签' }).waitFor({ timeout: 3000 });
  assert.equal(marks[0].cfi, 'cbz:2');
  await page.getByRole('button', { name: '版式', exact: true }).click();
  await page.getByRole('button', { name: '双页对开', exact: true }).click();
  await page.getByRole('button', { name: '‹ 书架', exact: true }).click();
  await page.waitForFunction(() => !document.querySelector('.bk-cbz'));
  await page.waitForTimeout(200);
  assert.equal(writes.at(-1).cfi, 'cbz:2');
  assert.deepEqual(errors, []);
  console.log('CBZ E2E OK');
} finally {
  await browser.close();
}
