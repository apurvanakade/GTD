// The page's talk with the server: background POSTs (postFetch(), post()), fresh copies of the page (freshPage()),
// redraws after a save (refreshProjects(), refreshNav()), the ✻ while Claude is asked (asking()), messages (toast())
// and changed(), which marks an overlay's record changed.
// Every POST the JS makes in the background: marked as a fetch (fetched() in gtd/core.py), so the answer is for the JS. An
// answer that isn't ok throws; one that made a project redraws the page's project lists (projectsSaved()).
export async function postFetch(url, body, {keepalive = false} = {}) {
  const r = await fetch(url, {method: 'POST', headers: {'X-Requested-With': 'fetch'}, body, keepalive});
  if (!r.ok) throw new Error(r.status);
  projectsSaved(r);
  return r;
}
// A fresh copy of this page, parsed, to redraw parts of it in place (refreshProjects(), readTask(), applyFilter()).
// Marked as a fetch, so it doesn't use up what a page shows once (reads() in gtd/smart_add.py). Throws on an answer that isn't
// ok. Never older than a copy already handed out: one overtaken by a copy asked for later, which came back first, is
// that copy instead, so a slow answer can't redraw over a newer one.
let freshAsked = 0, freshest = {n: 0, doc: null};
export async function freshPage() {
  const n = ++freshAsked;
  const r = await fetch(location.href, {headers: {'X-Requested-With': 'fetch'}});
  if (!r.ok) throw new Error(r.status);
  const doc = new DOMParser().parseFromString(await r.text(), 'text/html');
  if (freshest.n > n) return freshest.doc;
  freshest = {n, doc};
  return doc;
}
// A background save (tick-off, drag, filing): its response once saved, else false. If it fails, reload so the page
// shows what was really saved.
// Marked changed before it's sent, and tracked (postsSettled()), so an overlay closed at once still waits for it and
// reloads what's under it.
const posting = new Set();
export function postsSettled() { return Promise.allSettled([...posting]); }
export function post(url, body) {
  changed();
  const p = postFetch(url, body).catch(() => { location.reload(); return false; });
  posting.add(p);
  p.finally(() => posting.delete(p));
  return p;
}
// A background save that made a project (X-Projects-Changed, set by gtd/core.py) leaves every project list on the page
// stale: the dropdowns (project_select()) and the drop panel (places('panel')), each marked data-projects with
// its kind, and the File to menu (places('menu'), filemenu.js). Redraw the marked ones from a fresh copy of the page, in place
// (scripts keep their references), each select keeping its pick; drop the menu's cached copy, so its next opening
// fetches it again.
function projectsSaved(r) { if (r.headers.has('X-Projects-Changed')) refreshProjects(); }
export const fileMenu = {html: null};  // the File to menu's HTML, fetched once (filemenu.js); refreshProjects() drops it
async function refreshProjects() {
  fileMenu.html = null;
  try {
    const fresh = await freshPage();
    const kinds = {};  // kind → its fresh lists, in page order, matched to the page's in that order
    fresh.querySelectorAll('[data-projects]').forEach(el => (kinds[el.dataset.projects] ??= []).push(el));
    for (const el of document.querySelectorAll('[data-projects]')) {
      const from = kinds[el.dataset.projects]?.shift();
      if (!from) continue;
      const pick = el.value;
      el.innerHTML = from.innerHTML;
      if (el.tagName === 'SELECT') el.value = [...el.options].some(o => o.value === pick) ? pick : '';
    }
  } catch {}  // only the lists go stale
}
// While Claude is asked (smart add, Suggest, the review's summary), a small ✻ turns at the window's top left
// (`.asking`, a manual popover, so it shows above any open overlay); it goes once every question is answered. A frame
// asks the page around it to show it, and lets go when it's left (a frame's promise never settles once it is).
// asking(promise) returns the promise.
let questions = 0;
function askingClaude() {  // shows the ✻; returns the function that lets go of it (once)
  let mark = document.querySelector('body > .asking'), done = false;
  if (!mark) {
    mark = Object.assign(document.createElement('span'), {className: 'asking', textContent: '✻', title: 'Asking Claude…'});
    mark.setAttribute('role', 'status');
    mark.setAttribute('aria-label', 'Asking Claude…');
    mark.popover = 'manual';
    document.body.append(mark);
  }
  if (!questions++) mark.showPopover();
  return () => { if (!done && (done = true) && !--questions) mark.hidePopover(); };
}
export function asking(promise) {
  let around = null;
  try { if (top !== window) around = top.askingClaude; } catch {}
  const done = (around || askingClaude)();
  promise.then(done, done);
  if (around) addEventListener('pagehide', done, {once: true});
  return promise;
}
// A message goes as soon as it's pointed at, so it's never in the way; one with links (smart add's) stays while
// pointed at, so they can be clicked (style.css pauses its fade), and goes once one is.
document.addEventListener('mouseover', e => { const f = e.target.closest('.flashes'); if (f && !f.querySelector('a')) f.remove(); });
document.addEventListener('click', e => e.target.closest('.flashes a') && e.target.closest('.flashes').remove());
// Messages from a background save, shown like the server's. A message is a string, or a list of parts {text, href?}:
// a part with an href is a link (a record's opens its overlay).
export function toast(messages) {
  document.querySelectorAll('body > .flashes').forEach(f => f.remove());
  if (!messages?.length) return;
  const box = Object.assign(document.createElement('div'), {className: 'flashes'});
  box.setAttribute('role', 'status');
  for (const m of messages) {
    const p = Object.assign(document.createElement('p'), {className: 'flash'});
    if (typeof m === 'string') p.textContent = m;
    else p.append(...m.map(part => part.href ? Object.assign(document.createElement('a'), {href: part.href, textContent: part.text}) : part.text));
    box.append(p);
  }
  // A manual popover joins the top layer above any open dialog (Site info, an overlay), so the message is never under one.
  // It's removed once faded, so it leaves the top layer (and `:popover-open`) with its fade.
  box.popover = 'manual';
  box.addEventListener('animationend', () => box.remove());
  document.body.append(box);
  box.showPopover();
}
// The nav's dots after a change made in place (tick-off, a row dragged to another project).
// /nav renders it alone, without knowing the page, so the current tab keeps its own highlight.
let navAsked = 0;
export async function refreshNav() {
  try {
    if (!document.querySelector('nav')) return;
    const mine = ++navAsked;
    const fresh = new DOMParser().parseFromString(await (await fetch('/nav')).text(), 'text/html').querySelector('nav');
    const old = document.querySelector('nav');  // now, not before the fetch: an earlier refresh may have replaced it
    if (!fresh || !old || mine !== navAsked) return;  // a later refresh is on its way, with fresher counts
    fresh.querySelectorAll('a').forEach(a => a.classList.toggle('on', !!old.querySelector(`a.on[href="${a.getAttribute('href')}"]`)));
    old.replaceWith(fresh);
  } catch {}  // only the dots go stale
}
// The record in this frame (an overlay) changed: closing it reloads what's under it (overlays.js).
export function changed() { if (frameElement) frameElement.dataset.changed = '1'; }
// Called across frames: a frame's page asks the page around it (top.toast, top.askingClaude), and an overlay waits for
// its frame's background saves (postsSettled(), overlays.js). refreshNav() for the browser tests.
Object.assign(window, {toast, askingClaude, postsSettled, refreshNav});
