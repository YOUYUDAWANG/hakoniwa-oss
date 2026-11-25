import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);

export function loadChromium() {
  const home = process.env.HOME || '';
  const tries = [
    'playwright-core',
    'playwright',
    path.join(home, '.agent-autoloop/hands/node_modules/playwright-core'),
  ];
  const bunCache = path.join(home, '.bun/install/cache');
  if (fs.existsSync(bunCache)) {
    for (const d of fs.readdirSync(bunCache).filter((x) => /^playwright(-core)?@/.test(x)).sort().reverse()) {
      tries.push(path.join(bunCache, d));
    }
  }
  const t3Versions = path.join(home, '.t3/runtime/versions');
  if (fs.existsSync(t3Versions)) {
    for (const v of fs.readdirSync(t3Versions).sort().reverse()) {
      tries.push(path.join(t3Versions, v, 'node_modules/playwright-core'));
    }
  }
  for (const t of tries) {
    try { return require(t).chromium; } catch { /* next */ }
  }
  throw new Error('找不到 playwright-core，无法在浏览器里运行测试');
}

export function findChromeExecutable() {
  const candidates = [
    process.env.CHROME_PATH,
    process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH,
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/usr/bin/google-chrome',
    '/usr/bin/google-chrome-stable',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
  ].filter(Boolean);
  return candidates.find((p) => fs.existsSync(p));
}

export function launchChromium(extra = {}) {
  const executablePath = findChromeExecutable();
  const isLinux = process.platform === 'linux';
  return loadChromium().launch({
    headless: true,
    ...(executablePath ? { executablePath } : {}),
    ...(isLinux ? { args: ['--no-sandbox', '--disable-dev-shm-usage'] } : {}),
    ...extra,
  });
}
