import { api, el } from '../lib.js';

// A requested download may still finish for the library after switching videos.
export function createWebSubtitleDownload({ playback, video, bindSubTrack, showHud, onApply }) {
  let pending = null;
  async function download(item, secondary, button) {
    const snapshot = playback();
    if (!snapshot || pending) return;
    const { info, seq } = snapshot;
    const request = Symbol('subtitle download');
    const current = () => {
      const now = playback();
      return now?.seq === seq && now.info === info;
    };
    pending = request;
    if (button) button.disabled = true;
    showHud('正在下载并挂载字幕…', 0);
    try {
      const prev = new Set((info.subtitles || []).map(x => x.index));
      const result = await api(`/api/cinema/sub/download/${encodeURIComponent(info.id)}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ subtitle_id: item.id }),
      });
      if (!current()) return;
      const updated = result.subtitles || [];
      info.subtitles = updated;
      const added = updated.find(x => !prev.has(x.index)) || updated.at(-1);
      if (!added) {
        showHud('字幕已下载到片库', 2000);
        return;
      }
      const track = bindSubTrack(el('track', {
        kind: 'subtitles', label: added.label, srclang: added.lang || 'und',
        src: `/api/cinema/sub/${encodeURIComponent(info.id)}/${encodeURIComponent(result.source || info.source)}/${added.index}.vtt`,
      }));
      video.append(track);
      setTimeout(() => {
        if (!current() || track.parentNode !== video) return;
        const index = Array.from(video.textTracks).indexOf(track.track);
        if (index >= 0) onApply(index, secondary);
      }, 120);
      showHud(secondary ? `已叠加次字幕：${added.label}` : `已切换字幕：${added.label}`, 2200);
    } catch (error) {
      if (current()) showHud(`下载失败：${error.message}`, 2800);
    } finally {
      if (pending === request) pending = null;
      if (button?.isConnected) button.disabled = false;
    }
  }
  return { download, reset: () => { pending = null; } };
}
