import { build } from 'esbuild';
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import zlib from 'node:zlib';

const STATIC = path.resolve('../hakoniwa/static');
const DIST = path.join(STATIC, 'dist');

await fs.rm(DIST, { recursive: true, force: true });
await fs.mkdir(DIST, { recursive: true });

// 1. Code-split main app + all lazy posture chunks with content hashes
const jsRes = await build({
  entryPoints: { app: path.join(STATIC, 'app.js') },
  outdir: DIST,
  bundle: true,
  splitting: true,
  format: 'esm',
  target: 'es2022',
  minify: true,
  entryNames: '[name]-[hash]',
  chunkNames: 'c/[name]-[hash]',
  metafile: true,
  external: ['/static/*'],
});

const appOut = Object.keys(jsRes.metafile.outputs).find((k) => /\/dist\/app-[^/]+\.js$/.test(k));
const appJs = `/static/dist/${path.basename(appOut)}`;

// 2. Bundle critical boot CSS into TWO hashed immutable files split at the space-clear.css barrier
//    so lazy pre-clear sheets (space-music.css, space-story.css) always insert AFTER space.css and BEFORE space-clear.css.
const bootCssSources = [
  'ui/tokens.css',
  'ui/components.css',
  'app.css',
  'os-music.css',
  'space/space.css',
  'space/desk-grok-hub.css',
  'space/space-music-chrome.css',
  'space/space-talk.css',
];
const bootClearCssSources = [
  'space/space-clear.css',
  'space/space-spine.css',
  'space/space-motion.css',
  'space/space-decide.css',
  'space/space-brief-popup.css',
  'space/space-launchpad.css',
];
const buildCssBundle = async (name, sources) => {
  const entry = path.join(DIST, `_${name}.css`);
  await fs.writeFile(entry, sources.map((rel) => `@import "../${rel}";`).join('\n'));
  const res = await build({
    entryPoints: { [name]: entry },
    outdir: DIST,
    bundle: true,
    minify: true,
    entryNames: '[name]-[hash]',
    metafile: true,
    external: ['/static/*', 'https://*'],
  });
  await fs.rm(entry, { force: true });
  const re = new RegExp(`/dist/${name}-[^/]+\\.css$`);
  const out = Object.keys(res.metafile.outputs).find((k) => re.test(k));
  return { out, url: `/static/dist/${path.basename(out)}`, res };
};
const { out: bootCssOut, url: bootCss, res: bootCssRes } = await buildCssBundle('boot', bootCssSources);
const { out: bootClearCssOut, url: bootClearCss, res: bootClearCssRes } = await buildCssBundle('boot-clear', bootClearCssSources);

// 3. Minify & content-hash each lazy posture CSS
const postureCssFiles = [
  '/static/space/space-music.css',
  '/static/space/space-story.css',
  '/static/space/space-music-immersion.css',
  '/static/space/space-music-ideas.css',
  '/static/space/space-calendar.css',
  '/static/space/space-mail.css',
  '/static/space/space-review.css',
  '/static/space/space-settings.css',
  '/static/space/space-gallery.css',
  '/static/space/space-cinema.css',
  '/static/space/space-growth.css',
  '/static/space/space-goals.css',
  '/static/space/space-prism.css',
  '/static/space/space-whispers.css',
  '/static/space/ai-resources.css',
  '/static/space/space-t3.css',
  '/static/space/workshop-desk.css',
  '/static/space/workshop-session.css',
  '/static/space/space-atelier.css',
  '/static/space/space-books.css',
];
const cssMap = {};
const trackedRelPaths = new Set();

for (const inputPath of [
  ...Object.keys(jsRes.metafile.inputs),
  ...Object.keys(bootCssRes.metafile.inputs),
  ...Object.keys(bootClearCssRes.metafile.inputs),
]) {
  const abs = path.resolve(inputPath);
  const rel = path.relative(STATIC, abs).split(path.sep).join('/');
  if (rel && !rel.startsWith('..') && !rel.startsWith('dist/')) trackedRelPaths.add(rel);
}

for (const webPath of postureCssFiles) {
  const rel = webPath.replace(/^\/static\//, '');
  const srcPath = path.join(STATIC, rel);
  try {
    const out = await build({
      entryPoints: [srcPath],
      bundle: true,
      minify: true,
      write: false,
      metafile: true,
      external: ['/static/*', 'https://*'],
    });
    const buf = out.outputFiles[0].contents;
    const hash = crypto.createHash('sha256').update(buf).digest('hex').slice(0, 10);
    const name = `${path.basename(rel, '.css')}-${hash}.css`;
    await fs.writeFile(path.join(DIST, name), buf);
    cssMap[webPath] = `/static/dist/${name}`;
    for (const ip of Object.keys(out.metafile?.inputs || {})) {
      const r = path.relative(STATIC, path.resolve(ip)).split(path.sep).join('/');
      if (r && !r.startsWith('..') && !r.startsWith('dist/')) trackedRelPaths.add(r);
    }
  } catch (e) {
    console.warn(`skip css ${webPath}: ${e.message}`);
  }
}

// 4. Compute exact per-source SHA-256 fingerprints so server.py auto-falls back if any source changes without rebuild
const inputs = {};
for (const rel of [...trackedRelPaths].sort()) {
  const buf = await fs.readFile(path.join(STATIC, rel));
  inputs[rel] = crypto.createHash('sha256').update(buf).digest('hex').slice(0, 16);
}

// 5. Record full output closure (all entry/chunk JS + boot/lazy CSS) so http_core verifies every split chunk before serving dist
const outputFiles = new Set();
for (const outPath of [
  ...Object.keys(jsRes.metafile.outputs),
  ...Object.keys(bootCssRes.metafile.outputs),
  ...Object.keys(bootClearCssRes.metafile.outputs),
]) {
  const rel = path.relative(DIST, path.resolve(outPath)).split(path.sep).join('/');
  if (rel && !rel.startsWith('..')) outputFiles.add(rel);
}
for (const webUrl of Object.values(cssMap)) {
  const rel = String(webUrl).replace(/^\/static\/dist\//, '');
  if (rel && !rel.startsWith('..')) outputFiles.add(rel);
}
const files = [...outputFiles].sort();
let totalDistBytes = 0;
for (const rel of files) {
  const st = await fs.stat(path.join(DIST, rel));
  if (!st.isFile() || st.size <= 0) {
    throw new Error(`dist closure verification failed: missing or empty ${rel}`);
  }
  totalDistBytes += st.size;
}

const manifest = { appJs, bootCss, bootClearCss, css: cssMap, files, inputs };
await fs.writeFile(path.join(DIST, 'manifest.json'), JSON.stringify(manifest, null, 2));

const appBuf = await fs.readFile(appOut);
const cssBuf = await fs.readFile(bootCssOut);
const clearCssBuf = await fs.readFile(bootClearCssOut);
const chunks = Object.keys(jsRes.metafile.outputs).filter((k) => k.endsWith('.js'));
console.log(JSON.stringify({
  appJs,
  appRawKB: +(appBuf.length / 1024).toFixed(1),
  appGzKB: +(zlib.gzipSync(appBuf).length / 1024).toFixed(1),
  bootCss,
  bootCssRawKB: +(cssBuf.length / 1024).toFixed(1),
  bootCssGzKB: +(zlib.gzipSync(cssBuf).length / 1024).toFixed(1),
  bootClearCss,
  bootClearCssRawKB: +(clearCssBuf.length / 1024).toFixed(1),
  bootClearCssGzKB: +(zlib.gzipSync(clearCssBuf).length / 1024).toFixed(1),
  totalJsChunks: chunks.length,
  lazyCssCount: Object.keys(cssMap).length,
  totalClosureFiles: files.length,
  totalDistKB: +(totalDistBytes / 1024).toFixed(1),
  trackedInputs: Object.keys(inputs).length,
}, null, 2));
