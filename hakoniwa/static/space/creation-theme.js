// Low-specificity defaults aligned with borderless space: wallpaper or warm-paper shows through.
export function getCreationThemeCss(mode = 'dark') {
  const isLight = mode === 'light';
  const rootVars = isLight
    ? 'color-scheme:light;--hk-text:#1c1b19;--hk-muted:#57514a;--hk-accent:#9e4708;--hk-on-accent:#ffffff;--hk-surface:rgba(28,27,25,.06);--hk-field:#ffffff;--hk-line:rgba(28,27,25,.14)'
    : 'color-scheme:dark;--hk-text:#fff8ee;--hk-muted:#d8d0c4;--hk-accent:#f5cd73;--hk-on-accent:#211f1b;--hk-surface:rgba(18,17,16,.28);--hk-field:rgba(18,17,16,.36);--hk-line:rgba(255,248,238,.18)';
  return `:root{${rootVars}}
:where(*){box-sizing:border-box}
:where(html,body){margin:0;min-width:0;background:transparent;color:var(--hk-text);font:15px/1.65 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;overflow-wrap:anywhere}
:where(body){padding:12px 14px}
:where(main,section,form,div){min-width:0;max-width:100%}
:where(h1,h2,h3){line-height:1.3;font-weight:650;text-wrap:balance;margin:0 0 12px;letter-spacing:-.02em}
:where(h1){font-size:22px}:where(h2){font-size:18px}
:where(p){margin:6px 0 12px}
:where(label){display:block;margin:10px 0 4px;color:var(--hk-muted);font-size:13px;text-shadow:none}
:where(input,select,textarea,button){font:inherit;color:var(--hk-text);background:var(--hk-field);border:1px solid var(--hk-line);border-radius:10px;min-height:44px;max-width:100%;padding:9px 12px;text-shadow:none}
:where(input:not([type=checkbox]):not([type=radio]):not([type=range]),select,textarea){width:100%}
:where(input[type=checkbox],input[type=radio]){min-height:22px;width:22px;accent-color:var(--hk-accent);vertical-align:middle}
:where(input,textarea)::placeholder{color:var(--hk-muted);opacity:1}
:where(button){cursor:pointer;border-color:transparent;background:var(--hk-surface);font-weight:600}
:where(button:disabled){cursor:not-allowed;color:var(--hk-muted)}
:where(button.hk-primary){background:var(--hk-accent);color:var(--hk-on-accent)}
:where(a){color:var(--hk-accent)}
:where(:focus-visible){outline:2px solid var(--hk-accent);outline-offset:3px}
:where(output,time,.hk-number){font-variant-numeric:tabular-nums}
:where(.hk-muted,small){color:var(--hk-muted)}
:where(.hk-actions){display:flex;gap:10px;flex-wrap:wrap;margin-top:14px}
:where(img,svg,canvas){max-width:100%;height:auto}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}`;
}

const CREATION_THEME_SYNC_SCRIPT = `<script data-hakoniwa-creation-theme-sync>
window.addEventListener('message',function(e){
  if(e.source!==window.parent||!e.data||e.data.type!=='hk-creation-theme')return;
  var s=document.querySelector('style[data-hakoniwa-creation-theme]');
  if(s&&typeof e.data.css==='string')s.textContent=e.data.css;
});
</script>`;

function buildCreationTheme(mode = 'dark') {
  return `<style data-hakoniwa-creation-theme>\n${getCreationThemeCss(mode)}\n</style>${CREATION_THEME_SYNC_SCRIPT}`;
}

export const creationTheme = buildCreationTheme('dark');
export const getCreationTheme = (mode) => buildCreationTheme(mode);
