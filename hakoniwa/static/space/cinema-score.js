// 片库简介可能同时附带多个站的评分。动画优先 Bangumi（并列豆瓣）不回退 IMDb；非动画优先 IMDb + 豆瓣。
export function displayScore({ score, rating, is_anime, douban } = {}) {
  const sources = String(score ?? '').split('·').map(s => s.trim()).filter(Boolean);
  let primary = '';
  let imdb = '';
  let other = '';
  for (const source of sources) {
    if (/^tmdb\b/i.test(source)) continue;
    const bgm = source.match(/^Bangumi\s+(\d+(?:\.\d+)?)$/i);
    if (bgm && Number(bgm[1]) > 0) {
      primary = '★ ' + bgm[1];
      break;
    }
    if (/^IMDb\b/i.test(source) && /\d/.test(source)) {
      if (!is_anime) imdb = source;
    } else if (!other && /\d/.test(source)) {
      other = /^\d/.test(source) ? '来源未知 ' + source : source;
    }
  }
  if (!primary) {
    primary = imdb || (is_anime ? '' : other);
  }
  const parts = [];
  if (primary) parts.push(primary);
  if (douban && Number(douban.score) > 0 && !primary.includes('豆瓣')) {
    parts.push(`豆瓣 ${Number(douban.score).toFixed(1)}`);
  }
  if (parts.length) return parts.join(' · ');
  if (is_anime) return '';
  return Number.isFinite(Number(rating)) && rating > 0 ? 'Emby 社区 ' + Number(rating).toFixed(1) : '';
}

export function episodeScoreBadge(el, ep) {
  if (ep.ep_rating?.score > 0) {
    const sc = Number(ep.ep_rating.score);
    return el('span', {
      class: `sp-cin-ep-score num${sc >= 9 ? ' is-hi' : ''}`,
      title: `IMDb ${sc.toFixed(1)}${ep.ep_rating.votes ? ` · ${ep.ep_rating.votes.toLocaleString()} 人评` : ''}`,
    }, `IMDb ${sc.toFixed(1)}`);
  }
  if (ep.ep_buzz?.hot) {
    return el('span', {
      class: 'sp-cin-ep-score is-hi',
      title: `Bangumi 热议集 · ${ep.ep_buzz.comments} 条讨论`,
    }, '热议');
  }
  return null;
}

export function buildEpisodeScoreStrip(el, episodes, scope) {
  const rated = episodes.filter((ep) => ep.ep_rating && Number(ep.ep_rating.score) > 0);
  const buzzed = episodes.filter((ep) => ep.ep_buzz && Number(ep.ep_buzz.comments) > 0);
  const useRatings = rated.length >= 2;
  const useBuzz = !useRatings && buzzed.length >= 4;
  if (!useRatings && !useBuzz) return null;

  const defaultHint = useRatings ? `IMDb · ${rated.length} 集有分` : '';
  const preview = el('span', { class: 'sp-cin-epstrip-hover num' }, defaultHint);
  const headLeft = [];
  if (useRatings) {
    const avg = rated.reduce((s, e) => s + Number(e.ep_rating.score), 0) / rated.length;
    const peak = rated.reduce((best, e) => (!best || e.ep_rating.score > best.ep_rating.score ? e : best), null);
    headLeft.push(el('span', { class: 'sp-cin-epstrip-title' }, '本季口碑'));
    headLeft.push(el('span', { class: 'sp-cin-epstrip-avg num' }, `均分 ${avg.toFixed(1)}`));
    if (peak) {
      const epNum = String(peak.episode ?? '').padStart(2, '0');
      headLeft.push(el('span', { class: `sp-cin-epstrip-peak num${peak.ep_rating.score >= 9 ? ' is-hi' : ''}` },
        `最高 E${epNum} ${Number(peak.ep_rating.score).toFixed(1)}`));
    }
  } else {
    const hotCount = buzzed.filter((e) => e.ep_buzz.hot).length;
    headLeft.push(el('span', { class: 'sp-cin-epstrip-title' }, '本季讨论走势 · Bangumi'));
    if (hotCount > 0) headLeft.push(el('span', { class: 'sp-cin-epstrip-peak is-hi num' }, `${hotCount} 集热议`));
  }

  const maxComments = useBuzz ? Math.max(1, ...buzzed.map((e) => Number(e.ep_buzz.comments))) : 1;
  const bars = episodes.map((ep, idx) => {
    const num = Number.isInteger(ep.episode) ? ep.episode : idx + 1;
    const code = `E${String(num).padStart(2, '0')}`;
    let ratio = 0.14;
    let tier = 'is-none';
    let tip = `${code} ${ep.name || ''} · 暂无评分`;
    if (useRatings && ep.ep_rating?.score > 0) {
      const sc = Number(ep.ep_rating.score);
      ratio = 0.18 + ((Math.min(10, Math.max(5.5, sc)) - 5.5) / 4.5) * 0.82;
      tier = sc >= 9 ? 'is-peak' : sc >= 8.5 ? 'is-high' : sc >= 7.5 ? 'is-mid' : 'is-low';
      tip = `${code} ${ep.name || ''} · IMDb ${sc.toFixed(1)}${ep.ep_rating.votes ? ` · ${ep.ep_rating.votes.toLocaleString()} 人评` : ''}`;
    } else if (useBuzz && ep.ep_buzz?.comments > 0) {
      ratio = 0.18 + (Number(ep.ep_buzz.comments) / maxComments) * 0.82;
      tier = ep.ep_buzz.hot ? 'is-peak' : 'is-low';
      tip = `${code} ${ep.name || ''} · ${ep.ep_buzz.comments} 条讨论${ep.ep_buzz.hot ? ' · 热议集' : ''}`;
    }
    return el('button', {
      type: 'button',
      class: `sp-cin-epbar ${tier}`,
      title: tip,
      onclick: () => {
        const target = scope.querySelector(`[data-ep-id="${CSS.escape(String(ep.id))}"]`);
        if (target) target.scrollIntoView({ behavior: 'smooth', block: 'center' });
      },
      onmouseenter: () => { preview.textContent = tip; },
      onmouseleave: () => { preview.textContent = defaultHint; },
    },
      el('span', { class: 'sp-cin-epbar-fill', style: `height:${Math.max(4, Math.round(28 * ratio))}px` }),
      el('span', { class: 'sp-cin-epbar-num num' }, (episodes.length <= 26 || num === 1 || num % 5 === 0) ? String(num) : ''));
  });

  return el('div', { class: 'sp-cin-epstrip' },
    el('div', { class: 'sp-cin-epstrip-head' }, el('div', { class: 'sp-cin-epstrip-meta' }, ...headLeft), preview),
    el('div', { class: 'sp-cin-epstrip-bars' }, ...bars));
}
