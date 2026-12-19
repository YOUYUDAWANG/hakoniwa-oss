// Scope focus to the settings drawer without taking transport keys outside it.
export function restoreCinemaInspectorFocus(inspector, previous) {
  if (inspector.hidden) return;
  const key = previous.dataset?.focusKey || previous.textContent;
  const candidates = [...inspector.querySelectorAll('button,input[data-focus-key]')];
  const matches = candidates.filter((control) => (control.dataset.focusKey || control.textContent) === key && !control.disabled);
  const target = matches.length === 1 ? matches[0] : inspector.querySelector('[role="tab"][aria-selected="true"]');
  target?.focus({ preventScroll: true });
  if (previous instanceof HTMLInputElement && target instanceof HTMLInputElement) {
    target.setSelectionRange(previous.selectionStart, previous.selectionEnd);
  }
}

export function stepCinemaInspectorTab(current, key) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(key)) return false;
  const tabs = [...(current.closest('[role="tablist"]')?.querySelectorAll('[role="tab"]') || [])];
  const index = tabs.indexOf(current);
  if (index < 0) return false;
  const next = key === 'Home' ? 0 : key === 'End' ? tabs.length - 1
    : (index + (key === 'ArrowLeft' ? -1 : 1) + tabs.length) % tabs.length;
  tabs[next].focus({ preventScroll: true });
  return true;
}
