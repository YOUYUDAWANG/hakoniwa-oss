import { build } from 'esbuild';
// 整页对话（新对话页）一个包：只在打开 #/space/talk 时由 ask-view.js 动态 import，不进启动时的依赖链。
// 旧整页对话的包（src/chat.tsx → agent-ui/chat.js）2026-11-16 随旧页删掉了（计划阶段 7.1，用户点选「删掉」，年轮 ref）。
await build({
  entryPoints: ['src/ask.tsx'],
  bundle: true,
  format: 'esm',
  target: 'es2022',
  minify: true,
  sourcemap: false,
  outfile: '../hakoniwa/static/agent-ui/ask.js',
  legalComments: 'external',
});
// Step 6.2：Core Profile 分层画像 + 主动性度量 React 19 渐进组件，仅在成长页点击展开时按需动态 import。
await build({
  entryPoints: ['src/profile-insights.tsx'],
  bundle: true,
  format: 'esm',
  target: 'es2022',
  minify: true,
  sourcemap: false,
  outfile: '../hakoniwa/static/agent-ui/profile-insights.js',
  legalComments: 'external',
});
