// Only a known hub entry changes the room breadcrumb. No arbitrary return URL.
if (new URLSearchParams(location.search).get('from') === 'ramble') {
  const back = document.querySelector('[data-ramble-return]');
  if (back) {
    back.href = '/static/lab/ramble/';
    back.setAttribute('aria-label', '返回随手逛');
    const label = back.querySelector('[data-ramble-label]') || back;
    label.textContent = '随手逛';
  }
}
