// Built-in ambient wallpaper catalog for Hakoniwa space view.
// Users can also upload or generate custom wallpapers via /api/space/wallpaper.

const WALL_CATEGORIES = [
  { id: 'all', label: '全部' },
  { id: 'light', label: '晴昼光影' },
  { id: 'night', label: '夜色微光' },
  { id: 'minimal', label: '极简素笺' },
];

const WALL_THEMES = [
  { id: 'all', label: '全部氛围' },
  { id: 'light', label: '晴昼' },
  { id: 'night', label: '夜色' },
];

function svgDataUri(svg) {
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg.replace(/\s+/g, ' ').trim())}`;
}

const BUILTIN_WALLPAPERS = [
  {
    id: 'sunlit_morning',
    no: 'W01',
    name: '晴窗晨光 · 暖米与琥珀微光',
    cat: 'light',
    mcat: 'atmos',
    tag: '晴昼·晨光',
    orient: 'landscape',
    theme: 'light',
    src: svgDataUri(
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900">
        <defs>
          <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#fdf9f0"/>
            <stop offset="55%" stop-color="#f6ead7"/>
            <stop offset="100%" stop-color="#e8d9c0"/>
          </linearGradient>
          <radialGradient id="sun" cx="76%" cy="24%" r="48%">
            <stop offset="0%" stop-color="#f5b82e" stop-opacity="0.34"/>
            <stop offset="60%" stop-color="#f5b82e" stop-opacity="0.08"/>
            <stop offset="100%" stop-color="#f5b82e" stop-opacity="0"/>
          </radialGradient>
        </defs>
        <rect width="1600" height="900" fill="url(#bg)"/>
        <rect width="1600" height="900" fill="url(#sun)"/>
        <ellipse cx="420" cy="760" rx="540" ry="180" fill="#ffffff" opacity="0.35"/>
      </svg>`
    ),
  },
  {
    id: 'mist_pine',
    no: 'W02',
    name: '青松素笺 · 雾青与温润宣纸',
    cat: 'minimal',
    mcat: 'atmos',
    tag: '极简·素笺',
    orient: 'landscape',
    theme: 'light',
    src: svgDataUri(
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900">
        <defs>
          <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#f7f8f5"/>
            <stop offset="50%" stop-color="#e7efe9"/>
            <stop offset="100%" stop-color="#d5e2dc"/>
          </linearGradient>
          <radialGradient id="glow" cx="25%" cy="30%" r="50%">
            <stop offset="0%" stop-color="#2c7a64" stop-opacity="0.16"/>
            <stop offset="100%" stop-color="#2c7a64" stop-opacity="0"/>
          </radialGradient>
        </defs>
        <rect width="1600" height="900" fill="url(#bg)"/>
        <rect width="1600" height="900" fill="url(#glow)"/>
      </svg>`
    ),
  },
  {
    id: 'midnight_lamp',
    no: 'W03',
    name: '雨夜暗房 · 深炭与琥珀台灯',
    cat: 'night',
    mcat: 'cool',
    tag: '夜色·暗房',
    orient: 'landscape',
    theme: 'night',
    src: svgDataUri(
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900">
        <defs>
          <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#111419"/>
            <stop offset="55%" stop-color="#181d25"/>
            <stop offset="100%" stop-color="#1f252e"/>
          </linearGradient>
          <radialGradient id="lamp" cx="72%" cy="28%" r="45%">
            <stop offset="0%" stop-color="#f0b429" stop-opacity="0.28"/>
            <stop offset="55%" stop-color="#f0b429" stop-opacity="0.06"/>
            <stop offset="100%" stop-color="#f0b429" stop-opacity="0"/>
          </radialGradient>
        </defs>
        <rect width="1600" height="900" fill="url(#bg)"/>
        <rect width="1600" height="900" fill="url(#lamp)"/>
      </svg>`
    ),
  },
  {
    id: 'twilight_harbor',
    no: 'W04',
    name: '薄暮海风 · 靛蓝与暖橘天际',
    cat: 'night',
    mcat: 'cool',
    tag: '夜色·薄暮',
    orient: 'landscape',
    theme: 'night',
    src: svgDataUri(
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900">
        <defs>
          <linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#132036"/>
            <stop offset="58%" stop-color="#243b5a"/>
            <stop offset="100%" stop-color="#4e4656"/>
          </linearGradient>
          <radialGradient id="horizon" cx="50%" cy="88%" r="55%">
            <stop offset="0%" stop-color="#e89a5c" stop-opacity="0.34"/>
            <stop offset="100%" stop-color="#e89a5c" stop-opacity="0"/>
          </radialGradient>
        </defs>
        <rect width="1600" height="900" fill="url(#bg)"/>
        <rect width="1600" height="900" fill="url(#horizon)"/>
      </svg>`
    ),
  },
  {
    id: 'washi_paper',
    no: 'W05',
    name: '和纸暖笺 · 亚麻米白与浅金',
    cat: 'minimal',
    mcat: 'atmos',
    tag: '极简·和纸',
    orient: 'landscape',
    theme: 'light',
    src: svgDataUri(
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900">
        <defs>
          <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#faf6ee"/>
            <stop offset="100%" stop-color="#efe6d5"/>
          </linearGradient>
        </defs>
        <rect width="1600" height="900" fill="url(#bg)"/>
      </svg>`
    ),
  },
];

function themeOfWallpaper(w) {
  if (!w) return 'light';
  return w.theme === 'night' ? 'night' : 'light';
}

const getAllWallpapers = () => BUILTIN_WALLPAPERS.map((w) => ({ ...w }));

export { WALL_CATEGORIES, WALL_THEMES, themeOfWallpaper, getAllWallpapers };
