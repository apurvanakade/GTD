// The keys: ⌘/ captures, Ctrl+↑ and ← → for overlays, the go-keys (GO, set by base.html's inline script before the
// modules run), / + f ? on the page; and capture().
export const typing = () => /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName) || document.activeElement.isContentEditable;
// ⌘/ (Ctrl+/) captures from anywhere, typing in a field or in an overlay too; Ctrl+↑ goes up a level (overlays.js);
// ← → walk an overlay's task list, unless typing. All work in a frame, for the page around it.
document.addEventListener('keydown', e => {
  if ((e.metaKey || e.ctrlKey) && e.key === '/') { e.preventDefault(); top.capture(); }
  if (e.ctrlKey && e.key === 'ArrowUp') { e.preventDefault(); top.overlays?.up(); }
  const by = {ArrowLeft: -1, ArrowRight: 1}[e.key];
  if (by && !typing() && !e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey && !document.querySelector('dialog[open]:not(.overlay)')) top.overlays?.walk(by);
});
document.addEventListener('keydown', e => {
  if (typing() || e.metaKey || e.ctrlKey || e.altKey) return;
  if (document.querySelector('dialog[open]') || document.body.matches('.embed')) return;  // Esc closes a dialog natively; a task's frame goes nowhere
  if (e.key === '/') { e.preventDefault(); capture(); }
  if (e.key === 'f') { e.preventDefault(); document.querySelector('.search input').select(); }
  if (e.key === '?') { e.preventDefault(); document.querySelector('.help-dialog').showModal(); }
  // ← → follow the page's own previous/next links (the review step's footer).
  const rel = {ArrowLeft: 'prev', ArrowRight: 'next'}[e.key];
  const step = rel && document.querySelector(`main a[rel=${rel}]`);
  if (step) location = step.href;
  if (GO[e.key]) location = GO[e.key];
});
// Capture goes to the Inbox page's own box, or elsewhere (or over an overlay) to the dialog. The dialog adds in the
// background, so whatever is open under it stays as it was.
export function capture() {
  const inline = !document.querySelector('dialog[open]') && document.querySelector('main .capture input[name=title]');
  if (inline) return inline.select();
  const dialog = document.querySelector('.capture-dialog');
  if (!dialog.open) dialog.showModal();
  dialog.querySelector('input[name=title]').select();  // the title first: Shift+Tab goes back to the category box
}
document.querySelector('.add-inbox')?.addEventListener('click', capture);
window.capture = capture;  // top.capture(): ⌘/ in a frame captures on the page around it
