// 选源页读的是所有片名的近期登记，不是某轮委托的完整清单。
// 仅同一记录的本次片库核对可说明入库；转存、播放和是否仍在执行各需独立证据。
export function cinemaJobStatus(job, refresh) {
  if (job.status === 'failed') return ['提交失败', job.message].filter(Boolean).join(' · ');
  if (job.status === 'duplicate') return '来源返回重复 · 入库未核实';
  if (job.status === 'submitted') return '已提交请求 · 入库未核实';
  const hits = Number.isSafeInteger(job.id) && job.id > 0 && Array.isArray(refresh?.details)
    ? refresh.details.filter(d => d?.id === job.id) : [];
  const hit = hits.length === 1 ? hits[0] : null;
  const checked = hit && !refresh.error && !hit.error && hit.verified !== false && !hit.skipped_generic
    && hit.recognized !== false && hit.title === job.title && hit.status === job.status
    && hit.tmdb_id === job.tmdb_id;
  if (job.status === 'in_library') return checked ? '本次核到已入库' : '上次登记已入库 · 本次未核实';
  if (job.status === 'offline') return checked ? '本次核到尚未入库' : '上次登记未入库 · 本次未核实';
  return '状态未核实';
}
