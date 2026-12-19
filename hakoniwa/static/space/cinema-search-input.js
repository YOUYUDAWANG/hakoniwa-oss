// 放映厅片名搜索：保留 Enter 的显式链接入口，只对确认后的片名防抖搜索。
export function bindCinemaSearchInput(input, { isDirectLink, runSearch, openBring, onDraft, onDirectLink, onEscape }) {
  let timer = 0;
  let composing = false;
  function schedule() {
    clearTimeout(timer);
    if (isDirectLink(input.value.trim())) onDirectLink?.();
    else {
      onDraft();
      timer = setTimeout(runSearch, 320);
    }
  }
  input.addEventListener('compositionstart', () => {
    composing = true;
    clearTimeout(timer);
    onDraft(true);
  });
  input.addEventListener('compositionend', () => {
    if (!composing) return;
    composing = false;
    schedule();
  });
  input.addEventListener('input', (e) => {
    if (!composing && !e.isComposing) schedule();
  });
  input.addEventListener('keydown', (e) => {
    if (composing || e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Enter') {
      clearTimeout(timer);
      const value = input.value.trim();
      if (isDirectLink(value)) void openBring(value);
      else void runSearch();
    }
    if (e.key === 'Escape' && input.value) {
      e.stopPropagation();
      input.value = '';
      onEscape();
    }
  });
  return () => {
    composing = false;
    clearTimeout(timer);
  };
}
