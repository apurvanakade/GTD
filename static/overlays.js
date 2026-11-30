import {changed, post} from './net.js';
import {keepPeeks} from './lists.js';

// Every task, project, horizon and reference item opens in an overlay over the page it was clicked on, its page in a
// frame (?embed=overlay), so closing it is going back. Overlays stack: a step opened from its project's overlay sits on
// top of it, and a record already open below is gone back to rather than opened twice. ⌘/Ctrl-click opens a new tab,
// where /tasks/<id> (or /projects/<id>…) opens its list with it open (?task=<id>, as a reminder's tap does). Closing
// (×, Esc, a click beside it) saves what's typed first, and reloads what's under it (the overlay below, else the page)
// if the record changed (changed() in net.js, from the frame), so it shows the change. A task opened from a task list has ‹ ›
// (← →), which walk that list as it stood when opened, wherever the task gets filed meanwhile.
// A frame holding a record's page (an overlay) takes the height of the page in it, growing as notes do.
function fitFrame(frame) {
  let watch = null;
  const fit = () => {
    watch?.disconnect();
    const doc = frame.contentDocument, html = doc?.documentElement;
    if (!html || doc.URL === 'about:blank') return;  // its first, empty document: the CSS height holds until the page loads
    watch = new ResizeObserver(() => frame.style.height = html.offsetHeight + 'px');
    watch.observe(html);
  };
  frame.addEventListener('load', fit);
  fit();  // loaded before this ran (?task=<id>)
}
// Everything typed in a frame's page saved: the box being typed in leaves it (saving it), title and notes through
// autosave. False on a conflict, to be settled in the frame first; true with nothing loaded.
async function frameSaved(frame) {
  const w = frame.contentWindow;
  w?.document.activeElement?.blur?.();
  await w?.postsSettled?.();  // a tick or a filing still on its way
  return w?.autosaved?.() ?? true;
}
// The record a link opens ("/projects/4"), or nothing for any other link.
const RECORD = /^\/(tasks|projects|horizons|reference)\/\d+$/;
export const recordOf = href => {
  const u = new URL(href, location);
  return u.origin === location.origin && !u.search && RECORD.test(u.pathname) && u.pathname;
};
// The task list a link's row is in, as paths in page order: a task row's is every task row on its page (Next's bands
// run on, folded ones too), skipping those ticked off in place; another list's (a project row's folded steps, a
// review list) is its own items.
const listOf = a => {
  const li = a.closest('li');
  if (!li) return [];
  const links = li.matches('.task') ? a.ownerDocument.querySelectorAll('li.task:not(.gone) > .name > a.title')
    : li.parentElement.querySelectorAll(':scope > li > a');
  return [...new Set([...links].map(x => recordOf(x.href)))].filter(p => /^\/tasks\//.test(p));
};
if (frameElement) {
  document.addEventListener('submit', changed, true);
  // A button with data-close (a task's or project's ✕ delete for good) posts in the background, then closes its overlay,
  // back to what's under it (reloaded, as changed). Bubbling, so autosave's hold (it prevents, saves, resubmits) runs first.
  document.addEventListener('submit', async e => {
    const by = e.submitter;
    if (e.defaultPrevented || !by?.matches('[data-close]')) return;
    e.preventDefault();
    if (await post(by.formAction, new FormData(e.target, by))) frameElement.closest('dialog')?.querySelector('.close')?.click();
  });
  // Esc in the frame closes its overlay, unless a dialog or popover in it (a project's ✓ Done) takes it; a toast doesn't.
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !document.querySelector('dialog[open], :popover-open:not(.flashes)')) frameElement.closest('dialog')?.querySelector('.close')?.click();
  });
}
// A record's link opens its overlay, in a frame too (on the page around it). Not from a notes editor, where a plain
// click places the caret and ⌘/Ctrl-click opens it (notes.js).
document.addEventListener('click', e => {
  const a = e.target.closest('a[href]'), path = a && recordOf(a.href);
  if (!path || a.closest('.md-editor') || !top.overlays || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  top.overlays.open(path, listOf(a));
});
// top.overlays: every frame's page (and notes.js, keys.js) opens, walks and goes up through the top page's.
window.overlays = document.body.matches('.embed') ? null : (() => {
  const stack = [];  // {dialog, frame, path}, bottom first
  let closing = false;
  // Draws o's ‹ ›: hidden unless its task is in its list and has company, disabled at the list's ends.
  const draw = o => {
    const at = o.list.indexOf(o.path), walk = o.dialog.querySelector('.walk'), [back, on] = walk.children;
    walk.hidden = at < 0 || o.list.length < 2;
    back.disabled = at === 0;
    on.disabled = at === o.list.length - 1;
  };
  const setList = (o, list) => {  // a record open below is gone back to, not opened twice, so it isn't walked to
    o.list = list.filter(p => p === o.path || !stack.some(x => x.path === p));
    draw(o);
  };
  const adopt = (dialog, list) => {
    const frame = dialog.querySelector('iframe'), o = {dialog, frame, path: new URL(frame.src).pathname, list: []};
    dialog.insertAdjacentHTML('beforeend', '<span class="walk" hidden><button type="button" class="icon" title="Previous (left arrow)" aria-label="Previous">‹</button><button type="button" class="icon" title="Next (right arrow)" aria-label="Next">›</button></span>');
    const [back, on] = dialog.querySelector('.walk').children;
    back.addEventListener('click', () => walk(-1));
    on.addEventListener('click', () => walk(1));
    fitFrame(frame);
    dialog.addEventListener('cancel', e => { e.preventDefault(); close(); });
    dialog.querySelector('.close').addEventListener('click', () => close());
    stack.push(o);
    dialog.showModal();
    dialog.focus();  // itself, not ×: a page just loaded would show ×'s focus ring (style.css .overlay:focus)
    if (list) return setList(o, list);
    // Opened with the page (?task=<id>): the list of the row naming it, on the page, or in the overlay below once in.
    const below = stack.at(-2)?.frame;
    const find = () => {
      const a = (below ? below.contentDocument : document)?.querySelector(`li a[href="${o.path}"]`);
      if (a) setList(o, listOf(a));
    };
    below?.addEventListener('load', find, {once: true});
    find();
  };
  // ?task=<id>, ?project=<id>… no longer names what's open.
  const forget = path => {
    const [, kind, id] = path.match(/^\/(\w+?)s?\/(\d+)$/), url = new URL(location);
    if (url.searchParams.get(kind) === id) { url.searchParams.delete(kind); history.replaceState(null, '', url); }
  };
  // The top overlay on to the next or previous task of its list, once what's typed in it is saved.
  const walk = async by => {
    const o = stack.at(-1);
    if (!o || closing || !o.list.includes(o.path)) return;
    const at = o.list.indexOf(o.path), to = o.list[at + by];
    if (!to) return;
    closing = true;
    const saved = await frameSaved(o.frame);
    closing = false;
    if (!saved) return;
    if (o.frame.contentWindow.location.pathname !== o.path) o.list.splice(at, 1);  // filed to Reference: the task is gone
    forget(o.path);
    o.path = to;
    o.frame.contentWindow.location.replace(to + '?embed=overlay');  // not a step in the browser's history
    draw(o);
  };
  const open = (path, list) => {
    const at = stack.findIndex(o => o.path === path);
    if (at >= 0) return closeTo(at + 1);  // already open below: back to it
    const dialog = Object.assign(document.createElement('dialog'), {className: 'overlay', tabIndex: -1});
    dialog.innerHTML = '<button type="button" class="close icon" title="Close (Esc)" aria-label="Close">×</button><iframe title="Overlay"></iframe>';
    dialog.querySelector('iframe').src = path + '?embed=overlay';
    document.body.append(dialog);
    adopt(dialog, list);
  };
  // The top overlay, once what's typed in it is saved; false if it stays (a conflict).
  const close = async () => {
    const o = stack.at(-1);
    if (!o || closing) return false;
    closing = true;
    const saved = await frameSaved(o.frame);
    closing = false;
    if (!saved) return false;
    stack.pop();
    o.dialog.close();
    o.dialog.remove();
    forget(o.path);
    if (o.frame.dataset.changed) {
      const below = stack.at(-1);
      if (below) { below.frame.dataset.changed = '1'; below.frame.contentWindow.location.reload(); }
      else { keepPeeks(); location.reload(); }
    }
    return true;
  };
  const closeTo = async n => { while (stack.length > n) if (!await close()) return false; return true; };
  // Ctrl+↑: from the top overlay to its record's parent (its <link rel=up>): a step's project, opened in its place
  // unless it's the overlay below; a list or Horizons card, gone to with every overlay closed.
  const up = async () => {
    const o = stack.at(-1);
    if (!o) return;
    const doc = () => o.frame.contentDocument;
    if (doc()?.readyState !== 'complete' || doc().URL === 'about:blank')  // pressed before its page is in
      await new Promise(done => o.frame.addEventListener('load', done, {once: true}));
    const href = doc()?.querySelector('link[rel=up]')?.href;
    const path = href && recordOf(href);
    if (path) { if (await close() && stack.at(-1)?.path !== path) open(path); return; }
    if (!await closeTo(0) || !href) return;
    const u = new URL(href);
    if (u.pathname + u.search !== location.pathname + location.search) location = href;
  };
  document.querySelectorAll('dialog.overlay').forEach(d => adopt(d));  // ?project=<id>, ?task=<id>…, bottom first
  return {open, up, walk};
})();
