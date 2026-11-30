// Every page's JS (base.html loads it after the page); GO, the go-keys' targets, is set inline before it.
// Every POST the JS makes in the background: marked as a fetch (fetched() in gtd/core.py), so the answer is for the JS. An
// answer that isn't ok throws; one that made a project redraws the page's project lists (projectsSaved()).
async function postFetch(url, body, {keepalive = false} = {}) {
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
async function freshPage() {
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
function postsSettled() { return Promise.allSettled([...posting]); }
function post(url, body) {
  changed();
  const p = postFetch(url, body).catch(() => { location.reload(); return false; });
  posting.add(p);
  p.finally(() => posting.delete(p));
  return p;
}
// A background save that made a project (X-Projects-Changed, set by gtd/core.py) leaves every project list on the page
// stale: the dropdowns (project_select()) and the drop panel (project_targets()), each marked data-projects with
// its kind, and the File to menu (file_menu(), below). Redraw the marked ones from a fresh copy of the page, in place
// (scripts keep their references), each select keeping its pick; drop the menu's cached copy, so its next opening
// fetches it again.
function projectsSaved(r) { if (r.headers.has('X-Projects-Changed')) refreshProjects(); }
let fileMenuHtml = null;  // the File to menu's HTML, fetched once (below); refreshProjects() drops it
async function refreshProjects() {
  fileMenuHtml = null;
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
// Files task rows at `url` with `data`: /tasks/move (a drop on the drop panel or a project's row, move.js; a pick in a
// row's File to menu or its suggestion, below) or /tasks/to/<tab> (a drop on a nav tab, below). Moved rows leave the
// list, the nav's dots follow and the move's messages (a dated next action went to the calendar) show as toasts.
// The rows leave by their task ids, from the page as it is now, since smart add may have redrawn one (readTask())
// since it was picked up. With `reload` the page is redrawn instead: it posts `reload`, so the messages wait for the
// redrawn page. A move redraws any page where it asks (Waiting: a waiting step stays waiting), for a target whose tasks
// the page also lists (`data-stays`: H0 on Next), or with no drop panel (the Agenda, a project page, Search: a filed
// row may stay, changed).
// A band's count (Someday's, `details.band > summary > b`) after rows left it or were ticked off in place: its open
// rows. A band left with no row hides. Only the given rows' bands, so Done's (closed rows) never recount.
const bandsOf = rows => new Set([...rows].map(li => li.closest('details.band')).filter(Boolean));
function recount(bands) {
  bands.forEach(d => {
    const n = d.querySelector(':scope > summary > b');
    if (n) n.textContent = d.querySelectorAll('li.task:not(.gone)').length;
    d.hidden = !d.querySelector('li.task');
  });
}
const moveReloads = data => {
  const panel = document.querySelector('.drop-panel');
  return !panel || 'reload' in panel.dataset || data.project_id === panel.dataset.stays;
};
async function fileTasks(url, rows, data = {}, reload = moveReloads(data)) {
  const ids = [...new Set([...rows].map(li => li.dataset.id))];
  const form = new URLSearchParams(data);
  ids.forEach(id => form.append('id', id));
  if (reload) form.set('reload', '1');
  const r = await post(url, form);
  if (!r) return;
  ids.forEach(id => keepSuggested(id));  // filed (or done): smart add's suggestion is spent
  if (reload) return keepPeeks(), location.reload();  // the Projects tab's fold-outs stay open
  const now = [...document.querySelectorAll('main ul.tasks:not([data-projects-list]) > li.task[data-id]')]
    .filter(li => ids.includes(li.dataset.id));
  const bands = bandsOf(now);
  now.forEach(li => li.remove());
  recount(bands);
  refreshNav();
  if (r.status !== 204) try { toast((await r.json()).flashes); } catch {}  // saved: only a message is lost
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
function asking(promise) {
  let around = null;
  try { if (top !== window) around = top.askingClaude; } catch {}
  const done = (around || askingClaude)();
  promise.then(done, done);
  if (around) addEventListener('pagehide', done, {once: true});
  return promise;
}
// Smart add's suggestion on a task row, beside its title: "→ Kitchen" (why, as its tooltip), which one click accepts,
// filing the row as a drop there does, and × which turns it down. Nothing moves until a click. Kept for this tab
// (sessionStorage) until taken, turned down, or the row is filed another way (fileTasks(): a drag or the File to
// menu; a nav tab) or ticked off.
const SUGGESTED = 'gtd-suggested';  // {task id: {to, place, reason}}
const suggested = () => { try { return JSON.parse(sessionStorage.getItem(SUGGESTED)) || {}; } catch { return {}; } };
function keepSuggested(id, s) {
  const all = suggested();
  if (s) all[id] = s; else delete all[id];
  try { sessionStorage.setItem(SUGGESTED, JSON.stringify(all)); } catch {}
}
function suggest(name, s) {
  const box = Object.assign(document.createElement('span'), {className: 'suggested'});
  const chip = Object.assign(document.createElement('button'), {type: 'button', className: 'suggestion',
    title: s.reason || '', textContent: `→ ${s.place}`});
  chip.dataset.to = s.to;
  box.append(chip, Object.assign(document.createElement('button'), {type: 'button', className: 'icon unsuggest',
    title: 'No', ariaLabel: 'Turn the suggestion down', textContent: '×'}));
  name.append(' ', box);
}
// Its suggestions still open, on every open row of theirs the page shows (once each); a closed task's row
// (Done's, `.check`) offers none.
function showSuggested() {
  for (const [id, s] of Object.entries(suggested()))
    document.querySelectorAll(`li.task[data-id="${id}"]:not(:has(> .check)) .name`).forEach(name => { if (!name.querySelector('.suggested')) suggest(name, s); });
}
showSuggested();
document.addEventListener('click', e => {
  const chip = e.target.closest?.('button.suggestion'), no = e.target.closest?.('button.unsuggest');
  const li = (chip || no)?.closest('li.task');
  if (!li) return;
  keepSuggested(li.dataset.id);
  if (no) return document.querySelectorAll(`li.task[data-id="${li.dataset.id}"] .suggested`).forEach(s => s.remove());
  fileTasks('/tasks/move', [li], {project_id: chip.dataset.to});
});
// A task row's → (file_to_button() in _task.html) opens the File to menu under it: the drop panel's places
// (file_menu(), fetched once per page from /tasks/file-to, again after refreshProjects()), its own place marked and
// not offered. Typing filters them; ↑ ↓ and Enter pick, as a click does; "＋ New project…" asks for the name first.
// A pick files the row, or every shift-selected row with it (as a drag of a selected row does). Esc or a click
// elsewhere closes it (a popover, so in the top layer, over an overlay too).
(() => {
  let menu = null, rows = [], button = null;
  const load = async () => {  // dropped by refreshProjects() while on its way: fetched again, with the new project
    for (;;) {
      const html = fileMenuHtml ??= fetch('/tasks/file-to').then(r => r.ok ? r.text() : Promise.reject());
      try { const menu = await html; if (fileMenuHtml === html) return menu; }
      catch { if (fileMenuHtml === html) fileMenuHtml = null; return null; }
    }
  };
  document.addEventListener('pointerover', e => { if (e.target.closest?.('button.file-to')) load(); });  // ready by the click
  const targets = () => [...menu.querySelectorAll('.file-target:not([hidden], :disabled)')];
  const light = t => {  // the place Enter picks, kept in view in the list (not scrollIntoView, which may scroll the page)
    menu.querySelectorAll('.file-target.on').forEach(o => o.classList.remove('on'));
    if (!t) return;
    t.classList.add('on');
    const list = menu.querySelector('.file-list'), at = t.getBoundingClientRect(), box = list.getBoundingClientRect();
    if (at.top < box.top) list.scrollTop -= box.top - at.top + 24;  // and its group's heading
    else if (at.bottom > box.bottom) list.scrollTop += at.bottom - box.bottom;
  };
  const filter = () => {
    const q = menu.querySelector('.file-filter').value.trim().toLowerCase();
    menu.querySelectorAll('.file-target').forEach(t => t.hidden = q ? t.matches('.new') || !t.textContent.toLowerCase().includes(q) : false);
    menu.querySelectorAll('section').forEach(s => s.hidden = !s.querySelector('.file-target:not([hidden])'));
    light(q ? targets()[0] : null);
  };
  const place = () => {  // under the button, its right edge on the button's; above it when there's more room there
    const b = button.getBoundingClientRect(), gap = 4, edge = 8;
    const below = innerHeight - b.bottom - gap - edge, above = b.top - gap - edge, up = below < 260 && above > below;
    menu.style.maxHeight = (up ? above : below) + 'px';
    menu.style.left = Math.max(edge, Math.min(b.right - menu.offsetWidth, innerWidth - menu.offsetWidth - edge)) + 'px';
    menu.style.top = up ? '' : b.bottom + gap + 'px';
    menu.style.bottom = up ? innerHeight - b.top + gap + 'px' : '';
  };
  const pick = t => {
    if (!t || t.disabled) return;
    if (t.matches('.new')) {  // the name first, in the box under it
      menu.querySelectorAll('section.naming').forEach(s => s.classList.remove('naming'));
      t.closest('section').classList.add('naming');
      return t.nextElementSibling.focus({preventScroll: true});
    }
    const data = {project_id: t.dataset.project};
    if (t.matches('.new-name')) Object.assign(data, {project_id: t.previousElementSibling.dataset.project, new_project: t.value.trim()});
    const url = menu.querySelector('.file-menu-body').dataset.move, moving = rows;
    menu.hidePopover();
    fileTasks(url, moving, data);
  };
  const open = async b => {
    const li = b.closest('li[data-id]');
    const fresh = await load();
    if (!fresh) return;
    if (!menu) {
      menu = Object.assign(document.createElement('div'), {className: 'file-menu', popover: 'auto'});
      menu.setAttribute('role', 'menu');
      document.body.append(menu);
      menu.addEventListener('toggle', e => { if (e.newState === 'closed') button?.setAttribute('aria-expanded', 'false'); });
      menu.addEventListener('click', e => pick(e.target.closest('.file-target')));
      menu.addEventListener('input', e => { if (e.target.matches('.file-filter')) filter(); });
      menu.addEventListener('keydown', e => {
        if (e.key === 'Escape') return button?.focus({preventScroll: true});  // the popover closes itself
        if (e.target.matches('.new-name')) {
          if (e.key === 'Enter' && e.target.value.trim()) { e.preventDefault(); pick(e.target); }
          return;
        }
        const all = targets(), at = all.indexOf(menu.querySelector('.file-target.on'));
        const by = {ArrowDown: 1, ArrowUp: -1}[e.key];
        if (by) { e.preventDefault(); light(all[(at + by + all.length) % all.length] ?? null); }
        if (e.key === 'Enter') { e.preventDefault(); pick(all[at]); }
      });
    }
    menu.innerHTML = fresh;
    const here = menu.querySelector(`.file-target[data-project="${CSS.escape(b.dataset.at)}"]`);
    if (b.dataset.at && here) { here.disabled = true; here.classList.add('current'); here.title = 'It’s here'; }
    rows = li.classList.contains('selected') ? [...document.querySelectorAll('main li.selected[data-id]')].filter(r => r.querySelector('button.file-to')) : [li];
    button = b;
    b.setAttribute('aria-expanded', 'true');
    menu.showPopover();
    place();
    menu.querySelector('.file-list').scrollTop = 0;
    menu.querySelector('.file-filter').focus({preventScroll: true});
  };
  // A second click on its own → closes it: light dismiss closes it before the click, so the press notes it was open.
  let wasOpen = false;
  document.addEventListener('pointerdown', e => {
    wasOpen = !!menu?.matches(':popover-open') && e.target.closest?.('button.file-to') === button;
  }, true);
  document.addEventListener('click', e => {
    const b = e.target.closest('button.file-to');
    if (!b) return;
    if (wasOpen) { wasOpen = false; if (menu.matches(':popover-open')) menu.hidePopover(); return; }
    open(b);
  });
  ['resize', 'scroll'].forEach(k => addEventListener(k, () => { if (menu?.matches(':popover-open')) place(); }, {passive: true}));
})();
// The nav slides away while you scroll down and comes back when you scroll up, reach the top, or point at the top
// edge. Touch scrolling (iPad) drives it too; the clamp ignores Safari's rubber band.
(() => {
  if (!document.querySelector('nav')) return;  // in a frame: no nav
  let last = scrollY;
  // Shown throughout a drag, since its tabs are drop targets (below).
  // --nav-h: the shown nav's height, so a sticky panel below it (Review's step list) can stick under it.
  const navH = () => document.querySelector('nav')?.offsetHeight ?? 0;  // looked up each time: refreshNav() replaces it
  const show = on => {
    document.documentElement.style.setProperty('--nav-h', navH() + 'px');
    document.body.classList.toggle('nav-hidden', !on && !document.body.classList.contains('dragging-nav'));
  };
  show(true);
  addEventListener('scroll', () => {
    const y = Math.max(0, Math.min(scrollY, document.documentElement.scrollHeight - innerHeight));
    if (Math.abs(y - last) < 4) return;
    show(y < last || y <= navH());
    last = y;
  }, {passive: true});
  addEventListener('mousemove', e => { if (e.clientY < 40) show(true); });
  document.addEventListener('focusin', e => { if (e.target.closest('nav')) show(true); });
})();
const typing = () => /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName) || document.activeElement.isContentEditable;
// ⌘/ (Ctrl+/) captures from anywhere, typing in a field or in an overlay too; Ctrl+↑ goes up a level (overlays, below);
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
// The review's ✓ on a project or someday task (form.reviewed): saved in the background and marked in place, so the
// list neither reloads, scrolls nor reorders. A plain one turns blue (.seen, reviewed now); a blue one undoes that,
// back to the review before. The answer says how it reads; the step list's count follows.
document.addEventListener('submit', async e => {
  const f = e.target;
  if (!f.matches?.('form.reviewed')) return;
  e.preventDefault();
  const r = await post(f.action, new FormData(f));
  if (!r) return;
  const {seen, ago} = await r.json(), tick = f.querySelector('button');
  if (seen === tick.classList.contains('seen')) return;
  tick.classList.toggle('seen', seen);
  tick.title = tick.ariaLabel = seen ? 'Reviewed this week (click to undo)' : 'Mark reviewed';
  f.closest('li').querySelector('.date[title="Last reviewed"]').textContent = ago;
  const link = document.querySelector('.review-steps a[aria-current=step]'), card = f.closest('li.step');
  let n = link.querySelector('.n');
  const left = (n ? +n.textContent : 0) + (seen ? -1 : 1);
  card.querySelector(':scope > p.empty')?.remove();  // the card's "Nothing to do." follows the count
  if (!left) {
    n?.remove();
    const empty = Object.assign(document.createElement('p'), {className: 'empty', textContent: 'Nothing to do.'});
    return card.querySelector(':scope > p.hint').after(empty);
  }
  if (!n) link.append(n = Object.assign(document.createElement('span'), {className: 'n'}));
  n.textContent = left;
});
// The weekly review's summary (_review_summary.html, with an API key only): none yet this week (data-load), it is
// asked for once the page is in and put in place; its ↻ has it written again. No answer leaves the page as it is.
(() => {
  const ask = async fresh => {
    try {
      const r = await asking(postFetch('/review/summary', new URLSearchParams(fresh ? {fresh: 1} : {})));
      if (r.status !== 200) return false;
      document.querySelector('.review-summary').outerHTML = await r.text();
      return true;
    } catch { return false; }  // offline, or it failed
  };
  if (document.querySelector('.review-summary[data-load]')) ask(false);
  document.addEventListener('click', async e => {
    const again = e.target.closest?.('.review-summary .regenerate');
    if (!again) return;
    again.disabled = true;
    if (!await ask(true)) { again.disabled = false; toast(['No summary.']); }
  });
})();
// Done's and Someday's bands: remember which you opened or folded, per page. Only a click is saved: a band that starts open fires
// 'toggle' too, which would freeze today's default.
const foldKey = d => `fold:${location.pathname}:${d.dataset.band}`;
const restoreBands = () => document.querySelectorAll('details.band').forEach(d => {
  try { const v = localStorage.getItem(foldKey(d)); if (v !== null) d.open = v === '1'; } catch {}
});
// Opened as loaded, not by a click: no slide or drop-in (style.css) until the page has painted.
document.documentElement.classList.add('bands-restored');
restoreBands();
requestAnimationFrame(() => requestAnimationFrame(() => document.documentElement.classList.remove('bands-restored')));
document.addEventListener('click', e => {
  const summary = e.target.closest('details.band > summary');
  if (!summary || e.target.closest('a')) return;
  const d = summary.parentElement;
  try { localStorage.setItem(foldKey(d), d.open ? '0' : '1'); } catch {}
});
// Capture goes to the Inbox page's own box, or elsewhere (or over an overlay) to the dialog. The dialog adds in the
// background, so whatever is open under it stays as it was.
function capture() {
  const inline = !document.querySelector('dialog[open]') && document.querySelector('main .capture input[name=title]');
  if (inline) return inline.select();
  const dialog = document.querySelector('.capture-dialog');
  if (!dialog.open) dialog.showModal();
  dialog.querySelector('input[name=title]').select();  // the title first: Shift+Tab goes back to the category box
}
document.querySelector('.add-inbox')?.addEventListener('click', capture);
// Smart add (with an API key only). A task is added at once, as typed; then /tasks/<id>/read reads its title in
// plain words ("pay rent on the 1st every month") and sets what it says on the task: dates, repeat, reminder,
// category, contexts. Its row is then redrawn in place from the page as it now is (nothing else on the page
// changes: a line being typed stays), or taken away if the page no longer lists it (a Next task that got a date),
// with a word on where it went. Where the title says the task goes is only suggested, on its row (suggest()).
// Asked for the tasks the page names (body[data-read]: added by a form that reloaded it) and by the forms that
// add in the background (the capture dialog, the popup). keepalive: the answer is set even if the page is left.
// On the calendar's grid (month and weeks), where a task is an `a.ev` in its day, not a row, the grid's days are
// redrawn from the fresh page instead (the table itself stays, and with it the listeners calendar.html binds to it),
// since the task may have moved to another day; the grid is the calendar's own view of it, so no "Read: …" toast.
// A row redrawn while it waits (another task's redraw, the context filter's) is marked again (markReading()).
const reading = new Set();  // the ids of the tasks being read
const readRows = id => document.querySelectorAll(`li.task[data-id="${id}"], table.cal a.ev[data-id="${id}"]`);
const markReading = () => reading.forEach(id => readRows(id).forEach(el => el.classList.add('reading')));
async function readTask(id) {
  const grid = document.querySelector('table.cal > tbody[data-filtered]');
  const rows = () => readRows(id);
  reading.add(id);
  markReading();
  let read = null;
  try {
    read = await (await asking(postFetch(`/tasks/${id}/read`, undefined, {keepalive: true}))).json();
  } catch {}  // offline, or it failed: it stays as typed
  let shown = rows().length > 0;
  if (read?.changed && (shown || grid)) {
    try {
      const fresh = await freshPage();
      if (grid) {
        const days = fresh.querySelector('table.cal > tbody[data-filtered]');
        if (days) grid.innerHTML = days.innerHTML;
      } else {
        const now = [...fresh.querySelectorAll(`li.task[data-id="${id}"]`)], bands = bandsOf(rows());
        rows().forEach((li, i) => now[i] ? li.replaceWith(document.importNode(now[i], true)) : li.remove());
        recount(bands);
        shown = now.length > 0;
      }
    } catch {}  // only the row is stale
    refreshNav();
  }
  reading.delete(id);
  markReading();  // the others', if this redraw dropped their mark
  rows().forEach(li => li.classList.remove('reading'));
  if (read?.suggestion) keepSuggested(id, read.suggestion);
  showSuggested();
  // What it did, linked (read_said()): whenever it changed the task, and for a suggestion only where no row shows it.
  const told = read?.changed || read?.suggestion && !shown && !grid;
  const say = [...(told ? [read.said] : []), ...(read?.flashes || [])];
  if (say.length) (top.toast || toast)(say);  // in a frame, on the page around it, so a reload of the frame keeps it
}
(document.body.dataset.read || '').split(' ').filter(Boolean).forEach(readTask);
document.querySelector('.capture-dialog form')?.addEventListener('submit', async e => {
  if (e.submitter?.formMethod === 'dialog') return;  // Cancel
  e.preventDefault();
  const f = e.target;
  try {
    const r = await postFetch(f.action, new URLSearchParams(new FormData(f)));
    f.reset();
    f.closest('dialog').close();
    const {flashes, read} = await r.json();
    toast(flashes);
    if (read) readTask(read);
  } catch { return location.reload(); }
  refreshNav();
});
// The bookmarklet's popup (capture.html): adds in the background and closes; opened some other way, it stays to add
// more, or if something typed couldn't be read. "Bookmark link" makes a title optional (the page's is used). Esc closes it.
(f => {
  if (!f) return;
  const title = f.elements.title, link = f.elements.link;
  const linked = () => {
    title.required = !link?.checked;
    title.placeholder = link?.checked ? f.elements.page_title.value || link.value : "What's on your mind?";
  };
  link?.addEventListener('change', linked);
  linked();
  document.addEventListener('keydown', e => { if (e.key === 'Escape') window.close(); });
  f.addEventListener('submit', async e => {
    e.preventDefault();
    try {
      const r = await postFetch(f.action, new URLSearchParams(new FormData(f)));
      const {flashes, warned, read} = await r.json();
      toast(flashes);
      if (read) readTask(read);  // set even once the window has closed (keepalive)
      if (!warned) window.close();  // else it stays, or the warning would go with it
    } catch { return location.reload(); }
    f.reset();
    linked();
    title.focus();
  });
})(document.querySelector('form.capture.popup'));
// Any dialog closes on a click beside it, on the backdrop, as with Esc: its 'cancel' event, so a dialog that saves
// first (an overlay) closes its own way. Pressed and let go there, so a text selection ending outside doesn't.
(() => {
  const beside = e => e.target.matches('dialog') && (r => e.clientX < r.left || e.clientX > r.right
    || e.clientY < r.top || e.clientY > r.bottom)(e.target.getBoundingClientRect());
  let down = null;
  document.addEventListener('pointerdown', e => { down = beside(e) ? e.target : null; });
  document.addEventListener('click', e => {
    if (!down || down !== e.target || !beside(e)) return;
    if (down.dispatchEvent(new Event('cancel', {cancelable: true}))) down.close();
    down = null;
  });
})();
// A field marked data-submit (the project page's outcome)
// saves its form as soon as it's changed. A form[data-background]
// (the Vision card's area lines) saves in the background instead, as it's left (a textarea: Enter is a new line).
document.addEventListener('submit', e => {
  if (!('background' in e.target.dataset)) return;
  e.preventDefault();
  document.activeElement?.blur();
});
// A task add form's File to and Step (filing_fields() in _task.html): Step offers only what File to allows, as the
// server renders it: a project's next, waiting, later; H0's next, waiting, someday; none for the inbox (or a new
// one's "＋ New…", a project). A changed kind takes the step a move would (db._fit_step()): waiting stays, someday
// stays H0's, anything else is a project's later or H0's next, so next is never picked for you. A someday or waiting
// step leaves Repeats off, and a someday's date is its tickler. A task page reloads on a pick, rendered so already.
const STEPS = {project: ['next', 'waiting', 'later'], h0: ['next', 'waiting', 'someday'], inbox: []};
const stepKind = v => v === 'h0' ? 'h0' : /^(\d+|__new__)$/.test(v) ? 'project' : 'inbox';
function fitStep(f, moved) {
  const to = f.elements.project_id, step = f.elements.step;
  if (!(to instanceof HTMLSelectElement) || !(step instanceof HTMLSelectElement)) return;
  const ok = STEPS[stepKind(to.value)];
  if (moved) step.value = ok.includes(step.value) && (step.value === 'waiting' || ok === STEPS.h0 && step.value === 'someday')
    ? step.value : ok === STEPS.h0 ? 'next' : 'later';
  for (const o of step.options) o.hidden = o.disabled = !ok.includes(o.value);
  step.disabled = step.closest('label').hidden = !ok.length;
  const s = step.disabled ? '' : step.value, recur = f.elements.recur;
  if (recur) {
    recur.disabled = ['someday', 'waiting'].includes(s);
    recur.title = recur.disabled ? `Not while ${s}` : '';
  }
  const word = f.querySelector('.due-word');
  if (word) word.textContent = s === 'someday' ? 'Tickler' : 'Due';
}
document.addEventListener('change', e => {
  const to = e.target, f = to.form;
  if (!f || 'saveOnChange' in f.dataset || to.name !== 'project_id' || !(to instanceof HTMLSelectElement)) return;
  const was = to.dataset.kind ?? stepKind([...to.options].find(o => o.defaultSelected)?.value ?? '');
  to.dataset.kind = stepKind(to.value);
  fitStep(f, to.dataset.kind !== was);
});
document.addEventListener('change', e => {
  const f = e.target.form;
  if (e.target.name === 'step' && f && !('saveOnChange' in f.dataset)) fitStep(f);
});
document.addEventListener('reset', e => {  // back to its preset
  delete e.target.elements.project_id?.dataset.kind;
  setTimeout(() => fitStep(e.target));
});
// A task page (form[data-save-on-change]) saves each field once it's changed: its selects reload the page, since what
// it shows depends on them; its text boxes (category, due, repeats, remind; on Enter or on leaving) save in the background.
// Title and notes are autosave.js's; "＋ New project…" waits for its name; a box whose 📅 picker is open waits for it.
let fieldsSaved = Promise.resolve();  // the background saves, one after another; autosaved() (autosave.js) waits for them
document.addEventListener('change', e => {
  const el = e.target, f = el.form;
  if (!f) return;
  if (el.matches('[data-submit]')) return f.requestSubmit();
  if ('background' in f.dataset) return post(f.action, new FormData(f));  // form[data-background]: saved in place
  if (!('saveOnChange' in f.dataset) || !el.name || ['title', 'notes'].includes(el.name)) return;
  if (el.value === '__new__' || el.closest('.date-field.picking')) return;
  if (el.tagName === 'SELECT' || el.name === 'new_project') return f.requestSubmit();
  const body = new URLSearchParams();
  for (const name of ['category', 'due_date', 'recur', 'remind_at']) {
    const box = f.elements[name];
    if (box && !box.disabled) body.set(name, box.value);  // a disabled box (Repeats while someday or waiting) keeps its rule
  }
  fieldsSaved = fieldsSaved.then(async () => {  // after the one before, so an older save can't land last
    try {
      const r = await postFetch(f.action, body);
      changed();
      const {flashes, saved} = await r.json();
      for (const [name, value] of Object.entries(saved)) {  // how it read: "3pm" posted again later would read differently
        const box = f.elements[name];
        if (box.value === body.get(name) && box.value !== value) { box.value = value; box.dispatchEvent(new Event('input')); }
      }
      return toast(flashes);
    } catch {}
    location.reload();
  });
});
// ⌘Enter (Ctrl+Enter) submits the form it's typed in, as its first submit button would (a task page's hidden Save, an
// add line's ⏎, a dialog's Add). Not from the notes, where it cycles a line's list state (notes.js). A task page's
// box saves first.
document.addEventListener('keydown', e => {
  const f = e.target.closest?.('form');
  if (e.key !== 'Enter' || !(e.metaKey || e.ctrlKey) || e.altKey || e.shiftKey || !f || e.target.closest('.md-editor')) return;
  e.preventDefault();
  if ('saveOnChange' in f.dataset) e.target.blur?.();  // its change saves the box in the background
  f.requestSubmit(f.querySelector('button:not([type=button]):not([type=reset]), input[type=submit]'));
});
document.addEventListener('keydown', e => {  // Enter in such a box saves it the same way, without a reload
  const el = e.target;
  if (e.key === 'Enter' && el.form && 'saveOnChange' in el.form.dataset && el.matches('input:not(.big)')) { e.preventDefault(); el.blur(); }
});
// An area's balance slider (its page, H2's rows): its word follows the drag, and letting go saves it in the background.
// An unset one sits at 0, so letting go there fires no `change`: that's a choice too, so it's the release that counts.
document.querySelectorAll('.balance').forEach(b => {
  const input = b.querySelector('input'), words = JSON.parse(b.dataset.words);
  let saved = b.classList.contains('unset') ? null : input.value;
  const show = () => { b.classList.remove('unset'); b.querySelector('output').textContent = words[+input.value + 3]; };
  const save = () => {
    if (input.value === saved) return;
    saved = input.value;
    show();
    post(b.dataset.url, new URLSearchParams({balance: saved}));
  };
  input.addEventListener('input', show);
  input.addEventListener('change', save);
  input.addEventListener('pointerdown', () => document.addEventListener('pointerup', save, {once: true}));
});
// Contexts: one word, starting with a letter, as CONTEXT in gtd/forms.py; spaces typed in a box become hyphens.
const contextName = raw => { const n = raw.trim().replace(/^@/, '').replace(/\s+/g, '-'); return /^\p{L}[\p{L}\p{N}_-]*$/u.test(n) ? n : null; };
const sameName = (a, b) => a.toLowerCase() === b.toLowerCase();
// A task's contexts (context_picker() in _task.html): a click saves in the background. A name typed in the box turns
// on the context of that name, or a new one; so does a @mark ending the title, peeled off once the title is left (or
// on Enter), not on autosave's pause, so a half-typed name makes no context.
const turnOnContext = (f, name) => {
  let pick = [...f.querySelectorAll('[name=context]')].find(c => sameName(c.value, name));
  if (!pick) {
    const label = document.createElement('label');
    pick = Object.assign(document.createElement('input'), {type: 'checkbox', name: 'context', value: name});
    label.append(pick, '@' + name);
    f.elements.new_context.before(label);
  }
  pick.checked = true;
};
document.addEventListener('change', e => {
  const el = e.target, f = document.querySelector('form.contexts');
  if (!f || el.name !== 'title' || !el.form || !('saveOnChange' in el.form.dataset)) return;
  let m, marks = 0;
  while ((m = el.value.match(/\s+@(\p{L}[\p{L}\p{N}_-]*)\s*$/u))) {
    turnOnContext(f, m[1]);
    el.value = el.value.slice(0, m.index);
    marks++;
  }
  if (marks) post(f.action, new FormData(f));
});
document.addEventListener('submit', e => {
  if (!e.target.matches('form.contexts')) return;
  e.preventDefault();
  const box = e.target.elements.new_context;
  box.blur();  // its change saves it
  box.focus();
});
document.addEventListener('change', e => {
  const f = e.target.closest('form.contexts');
  if (!f) return;
  const box = f.elements.new_context;
  if (e.target === box) {
    const name = contextName(box.value);
    if (!name) { if (box.value.trim()) toast(['A context is one word, starting with a letter.']); return; }
    turnOnContext(f, name);
    box.value = '';
  }
  post(f.action, new FormData(f));
});
// Site info (the ? overlay): its contexts. A tick filters the working lists (the `contexts` cookie, read by gtd/core.py) at
// once: what the filter decides on a filtered page (each [data-filtered]) is redrawn in place from a fresh copy of it,
// under the overlay, so nothing else repaints. A filtered list's header says what's showing, and its × clears it. A
// name saves when left, a name another context has asks first, as a merge; ✕ asks first.
(() => {
  const dialog = document.querySelector('.help-dialog');
  if (!dialog) return;  // in a frame
  const list = dialog.querySelector('.context-list'), showAll = dialog.querySelector('h3 .ctx-clear');
  // Elsewhere than a filtered page the cookie is enough. Row events are delegated, so the new rows need no wiring; what
  // the JS adds to rows (smart add's suggestions and `.reading`) is put back. Of several quick ticks the latest is
  // drawn (freshPage()). A failed fetch reloads, so the screen never shows the wrong filter.
  const applyFilter = async () => {
    if (!document.querySelector('[data-filtered]')) return;
    try {
      const fresh = (await freshPage()).querySelectorAll('[data-filtered]');
      document.querySelectorAll('[data-filtered]').forEach((el, i) => { el.innerHTML = fresh[i].innerHTML; });
      restoreBands();
      showSuggested();
      markReading();
    } catch { location.reload(); }
  };
  let stale = false;  // a rename or delete: the rows under the overlay no longer hold
  const setFilter = ids => { document.cookie = `contexts=${ids.join('-')}; path=/; max-age=31536000; SameSite=Lax`; };
  const menu = document.querySelector('.ctx-menu'), picks = () => [...(menu?.querySelectorAll('.ctx-pick') ?? [])];
  const saveFilter = () => {  // Site info's ticks hold the filter; the context menu mirrors them
    const ids = [...(list?.querySelectorAll('li:has(input[type=checkbox]:checked)') ?? [])].map(li => li.dataset.id);
    setFilter(ids);
    showAll.hidden = !ids.length;
    picks().forEach(p => p.setAttribute('aria-checked', ids.includes(p.dataset.id)));
    if (menu) menu.querySelector('.ctx-all').hidden = !ids.length;
  };
  // Closing with a name box still being typed in saves it first: Esc or a click beside it leaves the box (its change
  // starts the rename) before the dialog closes, since Chromium fires the box's own change only after 'close'.
  // Then the redraw waits for that save.
  let renaming = Promise.resolve();
  dialog.addEventListener('cancel', () => { if (dialog.contains(document.activeElement)) document.activeElement.blur(); });
  dialog.addEventListener('close', async () => { await renaming; if (stale) location.reload(); });
  const clearFilter = () => {
    list?.querySelectorAll('input[type=checkbox]').forEach(c => { c.checked = false; });
    saveFilter();
    applyFilter();
  };
  showAll.addEventListener('click', clearFilter);
  // The context menu (base.html): the chip's popover, so the list stays in view as it thins. A click on a context, or
  // its digit, turns it on or off; 0 or "Show all" clears; ↑ ↓ move; Esc, a click elsewhere or the chip again closes.
  // The chip is redrawn with the list, so the menu is placed by whichever chip is there now.
  const chip = () => document.querySelector('.ctx-open');
  const place = () => {  // under the chip, its right edge on the chip's
    const b = chip()?.getBoundingClientRect();
    if (!b) return;
    menu.style.left = Math.max(8, Math.min(b.right - menu.offsetWidth, innerWidth - menu.offsetWidth - 8)) + 'px';
    menu.style.top = b.bottom + 4 + 'px';
  };
  const toggle = p => {
    list.querySelector(`li[data-id="${p.dataset.id}"] input[type=checkbox]`).checked = p.getAttribute('aria-checked') !== 'true';
    saveFilter();
    applyFilter().then(() => { if (menu.matches(':popover-open')) place(); });
  };
  let wasOpen = false;  // light dismiss closes it before the chip's click, so the press notes it was open
  document.addEventListener('pointerdown', e => { wasOpen = !!menu?.matches(':popover-open') && !!e.target.closest?.('.ctx-open'); }, true);
  const openMenu = () => {
    if (!menu || wasOpen) { wasOpen = false; return; }
    if (menu.matches(':popover-open')) return menu.hidePopover();
    menu.showPopover();
    place();
    (picks().find(p => p.getAttribute('aria-checked') === 'true') ?? picks()[0]).focus({preventScroll: true});
  };
  if (menu) {
    menu.addEventListener('click', e => {
      const p = e.target.closest('.ctx-pick');
      if (p) toggle(p);
      if (e.target.closest('.ctx-all')) { clearFilter(); picks()[0].focus({preventScroll: true}); }
    });
    menu.addEventListener('keydown', e => {
      e.stopPropagation();  // its keys aren't the page's go-keys
      if (e.key === 'Escape' || e.key === '@') { e.preventDefault(); menu.hidePopover(); return chip()?.focus({preventScroll: true}); }
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const all = [...menu.querySelectorAll('button:not([hidden])')], at = all.indexOf(document.activeElement);
      const by = {ArrowDown: 1, ArrowUp: -1}[e.key];
      if (by) { e.preventDefault(); all[(at + by + all.length) % all.length].focus({preventScroll: true}); }
      if (e.key === '0') { clearFilter(); picks()[0]?.focus({preventScroll: true}); }
      const p = /^[1-9]$/.test(e.key) && picks()[e.key - 1];
      if (p) { p.focus({preventScroll: true}); toggle(p); }
    });
    ['resize', 'scroll'].forEach(k => addEventListener(k, () => { if (menu.matches(':popover-open')) place(); }, {passive: true}));
  }
  document.addEventListener('click', e => {
    if (e.target.closest('.ctx-open')) openMenu();
    if (e.target.closest('.ctx-filter .ctx-clear')) clearFilter();
  });
  // @ opens it, from the page (not while typing or with a dialog open: the go-keys' rules).
  document.addEventListener('keydown', e => {
    if (e.key !== '@' || !menu || typing() || e.metaKey || e.ctrlKey || e.altKey || document.querySelector('dialog[open]')) return;
    e.preventDefault();
    openMenu();
  });
  if (!list) return;
  const nameBox = li => li.querySelector('input[name=context_name]');
  list.addEventListener('change', async e => {
    const li = e.target.closest('li'), box = e.target;
    if (box.type === 'checkbox') { saveFilter(); applyFilter(); return; }
    const name = contextName(box.value);
    const other = name && [...list.children].find(o => o !== li && sameName(nameBox(o).value, name));
    if (other && !confirm(`@${nameBox(other).value} already exists. Merge @${box.defaultValue} into it? Its tasks move over.`)) {
      box.value = box.defaultValue;
      return;
    }
    let row;
    stale = true;  // set now: the dialog's close handler may already be waiting on this save
    try {
      const saving = postFetch(`/contexts/${li.dataset.id}/rename`, new URLSearchParams({name: box.value}));
      renaming = saving.catch(() => {});
      row = await (await saving).json();
    } catch { return location.reload(); }
    toast(row.flashes);
    box.value = box.defaultValue = row.name;
    if (String(row.id) === li.dataset.id) return;
    const into = list.querySelector(`[data-id="${row.id}"]`), tick = c => c.querySelector('input[type=checkbox]');
    tick(into).checked ||= tick(li).checked;  // merged: a filter on it follows
    into.querySelector('.count').textContent = row.open || '';
    li.remove();
    saveFilter();
  });
  list.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.name === 'context_name') e.target.blur(); });
  list.addEventListener('click', async e => {
    const li = e.target.closest('.delete')?.closest('li');
    if (!li || !confirm(`Delete @${nameBox(li).value}? Its tasks stay, just without it.`)) return;
    if (!await post(`/contexts/${li.dataset.id}/delete`)) return;
    li.remove();
    saveFilter();
    stale = true;
  });
})();
// Two boxes offer what's been typed before, best first (names starting so, then a word in them starting so, then
// containing it): ↑ ↓ move, Tab, Enter or a click takes one, Esc leaves it as typed. A name typed in full offers nothing,
// so Enter adds the task.
// - @ at the end of a task's title (a line showing the marks' hint: split_title() in gtd/forms.py; a task's own page): the
//   contexts so far. Taking one leaves the caret after it.
// - A task's category box (category_input() in _task.html): every category used, on any task. Taking one moves on to
//   the title. A category added here is offered from then on, without a reload.
(() => {
  const contexts = document.body.dataset.contexts.split(' ').filter(Boolean);
  const categories = JSON.parse(document.body.dataset.categories || '[]');
  const box = Object.assign(document.createElement('div'), {className: 'suggest ctx-suggest', hidden: true});
  let input = null, offer = null, items = [], active = 0;
  const hide = () => { box.hidden = true; items = []; };
  const lower = s => s.toLowerCase();
  const best = (names, q) => {
    const starts = n => lower(n).startsWith(q), word = n => lower(n).split(/\s+/).some(w => w.startsWith(q));
    return [...names.filter(starts), ...names.filter(n => !starts(n) && word(n)),
            ...names.filter(n => !starts(n) && !word(n) && lower(n).includes(q))].slice(0, 8);
  };
  // What an input offers: {q, names, show (a name as listed), take (puts a name in)}, or null.
  const offers = el => {
    if (el.matches?.('input[name=category]')) {
      const q = lower(el.value.trim());
      return q && {q, names: categories, show: n => n, take: n => {
        el.value = n;
        el.dispatchEvent(new Event('input', {bubbles: true}));
        (el.form?.elements.title ?? el).focus();  // leaving the box: a task page saves it
      }};
    }
    if (!el.matches?.('input[name=title]') || !(el.form?.querySelector('.marks') || el.form && 'saveOnChange' in el.form.dataset)) return null;
    const m = el.value.match(/\s@([\p{L}\p{N}_-]*)$/u);
    return m && {q: lower(m[1]), names: contexts, show: n => '@' + n, take: n => {
      el.value = el.value.replace(/@[\p{L}\p{N}_-]*$/u, `@${n} `);
      el.focus();
    }};
  };
  const show = () => {
    box.replaceChildren(...items.map((n, i) => Object.assign(document.createElement('a'), {textContent: offer.show(n), className: i === active ? 'on' : ''})));
    (input.closest('dialog') ?? document.body).append(box);  // over a modal's top layer too
    const r = input.getBoundingClientRect();
    Object.assign(box.style, {left: r.left + 'px', top: r.bottom + 4 + 'px', width: Math.max(Math.min(r.width, 240), 160) + 'px'});
    box.hidden = false;
  };
  const take = i => {
    const n = items[i];
    hide();
    offer.take(n);
  };
  document.addEventListener('input', e => {
    const o = offers(e.target);
    if (!o || o.names.some(n => lower(n) === o.q)) return hide();
    input = e.target;
    offer = o;
    active = 0;
    items = best(o.names, o.q);
    items.length ? show() : hide();
  });
  document.addEventListener('keydown', e => {  // before anything else that wants these keys: Enter submits, Esc closes
    if (box.hidden) return;
    const move = {ArrowDown: 1, ArrowUp: items.length - 1}[e.key];
    if (move) active = (active + move) % items.length;
    else if (e.key === 'Tab' || e.key === 'Enter') take(active);
    else if (e.key === 'Escape') hide();
    else return;
    e.preventDefault();
    e.stopImmediatePropagation();
    if (move) show();
  }, true);
  box.addEventListener('pointerdown', e => {
    const a = e.target.closest('a');
    if (!a) return;
    e.preventDefault();  // the box keeps its focus
    take([...box.children].indexOf(a));
  });
  document.addEventListener('focusout', e => { if (e.target === input) hide(); });
  const learn = el => {  // a category just used is offered next time, tidied as db.category_name() stores it
    const n = el?.value.trim().replace(/\s+/g, ' ').replace(/:+$/, '').trim().replace(/(^| )(.)/g, (_, s, c) => s + c.toUpperCase());
    if (n && !categories.some(c => lower(c) === lower(n))) categories.unshift(n);
  };
  document.addEventListener('submit', e => { if (e.submitter?.formMethod !== 'dialog') learn(e.target.elements?.category); }, true);  // not on Cancel
  document.addEventListener('change', e => { if (e.target.matches?.('input[name=category]') && e.target.form && 'saveOnChange' in e.target.form.dataset) learn(e.target); });
})();
// A message goes as soon as it's pointed at, so it's never in the way; one with links (smart add's) stays while
// pointed at, so they can be clicked (style.css pauses its fade), and goes once one is.
document.addEventListener('mouseover', e => { const f = e.target.closest('.flashes'); if (f && !f.querySelector('a')) f.remove(); });
document.addEventListener('click', e => e.target.closest('.flashes a') && e.target.closest('.flashes').remove());
// Messages from a background save, shown like the server's. A message is a string, or a list of parts {text, href?}:
// a part with an href is a link (a record's opens its overlay).
function toast(messages) {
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
// 📅 opens the native date picker; its pick lands in the text box beside it. On a touch screen the native input
// itself lies over 📅 (style.css), since iPad Safari doesn't always open showPicker(): the tap opens it.
// A mouse press on 📅 keeps the focus in the box, so what's typed there saves when the box is left, picked or not.
// On a touch screen the tap lands on the picker input and leaves the box: its change waits for the pick (`picking`),
// and a picker closed without a pick saves the box itself (the picker's blur).
// The picker starts on the box's date (and time, for the Remind box) when it holds one, else today.
const startPick = field => {
  field.classList.add('picking');
  const picker = field.querySelector('.picker'), v = field.querySelector('input[name]').value.replace(' ', 'T');
  picker.value = (picker.type === 'date' ? /^\d{4}-\d\d-\d\d$/ : /^\d{4}-\d\d-\d\dT\d\d:\d\d$/).test(v) ? v : '';
  return picker;
};
document.addEventListener('mousedown', e => { if (e.target.closest('.date-field .pick')) e.preventDefault(); });
document.addEventListener('pointerdown', e => {
  const field = e.target.closest('.date-field .picker')?.parentElement;
  if (field) startPick(field);
});
document.addEventListener('focusout', e => {  // the touch picker closed: a box still waiting saves now
  const field = e.target.matches?.('.date-field .picker') && e.target.closest('.date-field.picking');
  if (!field) return;
  setTimeout(() => {
    if (!field.classList.contains('picking')) return;  // a pick arrived and saved it
    field.classList.remove('picking');
    field.querySelector('input[name]').dispatchEvent(new Event('change', {bubbles: true}));
  });
});
document.addEventListener('click', e => {
  const b = e.target.closest('.date-field .pick');
  if (!b) return;
  const picker = startPick(b.parentElement);
  b.parentElement.classList.remove('picking');  // the box kept its focus: nothing waits
  picker.showPicker();
});
document.addEventListener('focusin', e => { if (e.target.matches('.date-field input[name]')) e.target.parentElement.classList.remove('picking'); });
document.addEventListener('change', e => {
  if (!e.target.matches('.date-field .picker')) return;
  const field = e.target.closest('.date-field'), text = field.querySelector('input[name]');
  field.classList.remove('picking');
  text.value = e.target.value.replace('T', ' ');  // "2026-10-30 17:00", as the Remind box shows it
  text.dispatchEvent(new Event('input', {bubbles: true}));  // so the box's preview follows
  text.dispatchEvent(new Event('change', {bubbles: true}));  // and a task page saves it
});
// × empties its box (clear_button() in _task.html): the preview follows, and a task page saves it, as typing would. A
// mouse press on it keeps the focus where it is, so a box being typed in isn't saved first, then cleared.
document.addEventListener('mousedown', e => { if (e.target.closest('.date-field .clear')) e.preventDefault(); });
document.addEventListener('click', e => {
  const text = e.target.closest('.date-field .clear')?.parentElement.querySelector('input[name]');
  if (!text || text.disabled) return;
  text.value = '';
  text.dispatchEvent(new Event('input', {bubbles: true}));
  text.dispatchEvent(new Event('change', {bubbles: true}));
  text.focus();
});
// The task page's Due, Repeats and Remind boxes: the hint beside each shows how it reads, live (/parse/<kind>). A
// repeat's next date follows the Due box too. An untouched Remind box keeps "sent" (or nothing) instead.
for (const hint of document.querySelectorAll('.hint.when')) {
  const box = hint.closest('label').querySelector('input[name]'), kind = hint.dataset.parse, shown = box.value;
  const due = box.form.elements.due_date;
  let asked = 0, wait;
  const show = () => {
    clearTimeout(wait);
    const q = box.value.trim(), n = ++asked;
    if (!q || (kind === 'remind' && box.value === shown)) { hint.textContent = (box.value && hint.dataset.sent) || ''; return; }
    const url = `/parse/${kind}?q=${encodeURIComponent(q)}` + (kind === 'recur' ? '&due=' + encodeURIComponent(due.value) : '');
    wait = setTimeout(async () => {
      try {
        const r = await (await fetch(url)).json();
        if (n === asked) hint.textContent = !r.reads ? 'not understood' : '→ ' + r.reads + (r.past ? ' · already passed' : '');
      } catch {}  // offline: the hint just doesn't follow
    }, 150);
  };
  box.addEventListener('input', show);
  box.form.addEventListener('reset', () => setTimeout(show));  // an add form, emptied after adding
  if (kind === 'recur') due.addEventListener('input', show);
  if (kind !== 'remind') show();  // what a saved date or rule means, from the start
}
// A project row's ▸ folds its steps out below it; "Expand all" does every row.
const peek = (b, open) => {
  b.setAttribute('aria-expanded', open);
  b.textContent = open ? '▾' : '▸';
  b.closest('li').classList.toggle('open', open);
};
document.addEventListener('click', e => {
  const b = e.target.closest('button.peek'), all = e.target.closest('button.peek-all');
  if (b) peek(b, b.getAttribute('aria-expanded') !== 'true');
  if (!all) return;
  const open = all.textContent === 'Expand all';
  document.querySelectorAll('button.peek').forEach(b => peek(b, open));
  all.textContent = open ? 'Collapse all' : 'Expand all';
});
// What's folded out survives the reload a closing overlay makes when its record changed (overlays' close()), so
// closing still goes back to the view it was opened over. Kept for that one reload only.
const PEEKS = 'peeks:' + location.pathname;
function keepPeeks() {
  const open = [...document.querySelectorAll('li.open > button.peek')].map(b => b.closest('li').dataset.id);
  try { sessionStorage.setItem(PEEKS, JSON.stringify(open)); } catch {}
}
(() => {
  let open = null;
  try { open = JSON.parse(sessionStorage.getItem(PEEKS)); sessionStorage.removeItem(PEEKS); } catch {}
  if (!open?.length) return;
  document.documentElement.classList.add('peeks-restored');
  requestAnimationFrame(() => requestAnimationFrame(() => document.documentElement.classList.remove('peeks-restored')));
  open.forEach(id => { const b = document.querySelector(`li[data-id="${id}"] > button.peek`); if (b) peek(b, true); });
  const all = document.querySelector('button.peek-all');
  if (all && !document.querySelector('button.peek[aria-expanded="false"]')) all.textContent = 'Collapse all';
})();
// Light / dark toggle (in the nav, which refreshNav() replaces, so delegated); the pick overrides the system setting and is remembered.
document.addEventListener('click', e => {
  if (!e.target.closest('.theme-toggle')) return;
  const root = document.documentElement;
  const dark = root.dataset.theme ? root.dataset.theme === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
  root.dataset.theme = dark ? 'light' : 'dark';
  try { localStorage.theme = root.dataset.theme; } catch (e) {}
});
// The running timer's clocks: the pill's (since the entry started) and a task page's (its total, from the seconds at load).
const hms = s => `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
const loaded = Date.now();
const clocks = [...document.querySelectorAll('.running-timer .clock[data-start], .task-timer .clock[data-seconds]')];
if (clocks.length) setInterval(() => clocks.forEach(c => {
  const s = c.dataset.start ? (Date.now() - c.dataset.start) / 1000 : +c.dataset.seconds + (Date.now() - loaded) / 1000;
  c.textContent = hms(Math.max(0, Math.floor(s)));
}), 1000);
// Drag ⠿ to reorder a list: a project's steps, the tasks of Inbox, Next (each band), Waiting and Someday, or the projects
// on the Projects tab; the new order is saved in the background. Shift-selected rows (move.js) go as a
// block, if they're all in this list. Delegated, since a context filter redraws the lists (applyFilter above).
// Rows dropped on the drop panel (move.js) or a nav tab (below) leave instead.
(() => {
  let dragged = null, from = null, before = null, out = false;  // dragged: the rows on the move, in page order
  // Dropped on the drop panel or the nav, the rows leave: the list's order isn't saved, and stays as it was. A drop
  // fires only where a dragover was taken, so any drop there was taken.
  document.querySelector('.drop-panel')?.addEventListener('drop', () => { out = true; });
  // Only a list's own rows count, not the steps a project row folds out.
  const rows = list => [...list.children].filter(li => li.dataset.id);
  const listUnder = e => e.target.closest?.('ul[data-reorder]');
  // Only the grip starts a drag, so titles stay links; a row ticked off in place stays put. It's the row's own child,
  // or in its `.head` (Horizons' goals and areas, `ul.tree`).
  document.addEventListener('pointerdown', e => { if (listUnder(e)) { const g = e.target.closest('li:not(.gone) > .grip, li:not(.gone) > .head > .grip'); if (g) g.closest('li').draggable = true; } });
  document.addEventListener('pointerup', e => listUnder(e)?.querySelectorAll('li[draggable]').forEach(li => li.removeAttribute('draggable')));
  document.addEventListener('dragstart', e => {
    const list = listUnder(e), li = list && e.target.closest('li[draggable]');
    if (li?.parentElement !== list) return;  // a project card's folded-out step only moves out (move.js)
    const picked = li.classList.contains('selected') ? [...document.querySelectorAll('main li.task.selected')] : [li];
    if (picked.some(r => r.parentElement !== list)) return;  // a selection across lists only moves out (move.js)
    dragged = picked;
    from = list;
    before = rows(list);
    out = false;
    dragged.forEach(r => r.classList.add('dragging'));
    e.dataTransfer.effectAllowed = 'move';
  });
  document.addEventListener('dragover', e => {
    const list = listUnder(e);
    if (!dragged || !list || list !== from) return;
    // A project's next actions are pinned on top: they reorder among themselves, its other steps below them; a
    // block of both doesn't move.
    const pinned = li => 'pinned' in li.dataset, pin = pinned(dragged[0]);
    if (dragged.some(r => pinned(r) !== pin)) return;
    const over = rows(list).find(li => li.contains(e.target));
    if (!over || pinned(over) !== pin) return;
    e.preventDefault();
    if (dragged.includes(over)) return;
    const r = over.getBoundingClientRect();
    if (e.clientY < r.top + r.height / 2) over.before(...dragged); else over.after(...dragged);
  });
  document.addEventListener('drop', e => {
    if (e.target.closest?.('nav')) out = true;
    else if (listUnder(e)) e.preventDefault();
  });
  // Let go where nothing takes it (dropEffect none: Esc, or off the list), the drag is cancelled: the order is put back.
  document.addEventListener('dragend', e => {
    if (!dragged) return;
    const list = from, ids = rows(list).map(li => li.dataset.id);
    dragged.forEach(r => { r.classList.remove('dragging'); r.removeAttribute('draggable'); });
    if (out || e.dataTransfer.dropEffect === 'none') list.append(...before);
    else if (ids.join() !== before.map(li => li.dataset.id).join()) post(list.dataset.reorder, new URLSearchParams({ids: ids.join(',')}));
    dragged = from = before = null;
  });
})();
// What can be dragged out of its list (move.js's drop panel, the nav): an open task row (it has a tick-off button)
// or a project card's folded-out step; a selected one takes every selected one with it (shift-click, move.js).
function movableTask(li) {
  return li?.matches('main ul.tasks > li.task[data-id]') && !!li.querySelector(':scope > form.done')
    || !!li?.matches('main ul.tasks > li.task > ul.steps > li[data-id]');
}
function draggedTasks(li) {
  return li.classList.contains('selected') ? [...document.querySelectorAll('main li.selected')].filter(movableTask) : [li];
}
// Drop on a nav tab, and the dragged rows go where the tab means. Tasks (any task list's rows, the Projects tab's
// folded-out steps, a calendar task) go to its `data-drop` (/tasks/to/<tab>, task_to_tab() in gtd/tasks.py): Timer times
// it, Inbox sends it back, Next and Waiting make it that step (in its project, if any), Someday an H0 someday task,
// Done completes it, Reference files it there. A project row (the Projects tab) goes only to Done
// (`data-project-drop`, Done lists both kinds), closed as done with its open steps (/projects/<id>/done). The
// page's own tab takes nothing. Throughout the drag the nav shows (body.dragging-nav) and the tab under the pointer
// lights.
(() => {
  if (!document.querySelector('nav')) return;  // in a frame
  const body = document.body;
  let drag = null;  // {rows, project}: project, a project row's drag
  const unmark = () => document.querySelectorAll('nav a.over').forEach(a => a.classList.remove('over'));
  const target = e => {
    const a = drag && e.target.closest?.('nav a');
    if (!a || a.classList.contains('on')) return null;
    if (drag.project) return 'projectDrop' in a.dataset ? {a, project: true} : null;
    const tab = a.dataset.drop;
    return tab && !(tab === 'timer' && drag.rows.length > 1) ? {a, tab} : null;
  };
  document.addEventListener('dragstart', e => {
    const el = e.target.closest?.('li[draggable], a.ev[data-id]');
    if (!el) return;
    if (el.matches('main ul[data-projects-list] > li')) drag = {rows: [el], project: true};
    else if (el.matches('.cal a.ev')) drag = {rows: [el]};
    else if (movableTask(el)) drag = {rows: draggedTasks(el)};
    else return;
    body.classList.add('dragging-nav');
    body.classList.remove('nav-hidden');
  });
  document.addEventListener('dragover', e => {
    if (!drag) return;
    const t = target(e);
    unmark();
    if (t) { e.preventDefault(); t.a.classList.add('over'); }
  });
  document.addEventListener('drop', e => {
    const t = target(e);
    if (!t) return;
    e.preventDefault();
    t.project ? projectsDone(drag.rows) : tasksTo(drag.rows, t.tab);
  });
  document.addEventListener('dragend', () => { unmark(); body.classList.remove('dragging-nav'); drag = null; });
  const projectsDone = async rows => {
    for (const li of rows) if (!await post(`/projects/${li.dataset.id}/done`, new URLSearchParams())) return;
    rows.forEach(li => li.remove());
    refreshNav();
  };
  // A task list's rows leave it in place (fileTasks()), its flashes toasted. Anything else redraws the page, the
  // flashes waiting for it: the Projects tab's steps (their project's ⚠ may change; the fold-outs stay open), the
  // calendar's tasks (they may stay, recolored), the timer (its pill).
  const tasksTo = (rows, tab) => fileTasks(`/tasks/to/${tab}`, rows, {},
    tab === 'timer' || !rows.every(li => li.matches('main ul.tasks > li.task')));
})();
// Search suggests fuzzy title matches as you type; Enter or a click opens the highlighted one.
// With no suggestions, Enter falls back to the full-text results page.
(() => {
  const form = document.querySelector('.search');
  if (!form) return;  // in a frame: no search bar
  const input = form.querySelector('input'), box = form.querySelector('.suggest');
  let items = [], active = 0, seq = 0, timer;
  const esc = s => s.replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]);
  const show = () => {
    box.innerHTML = items.map((s, i) => `<a href="${esc(s.url)}" class="${i === active ? 'on' : ''}"><span>${esc(s.title)}</span>`
      + `<span class="meta">${esc([s.meta, s.kind].filter(Boolean).join(' · '))}</span></a>`).join('');
    box.hidden = !items.length;
  };
  input.addEventListener('input', () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const mine = ++seq, q = input.value.trim();
      let found = [];
      try { found = q ? await (await fetch(`${form.action}/suggest?q=${encodeURIComponent(q)}`)).json() : []; } catch {}
      if (mine !== seq) return;  // a later keystroke already asked again
      items = found; active = 0; show();
    }, 80);
  });
  input.addEventListener('keydown', e => {
    if (e.key === 'Escape') { clearTimeout(timer); seq++; items = []; show(); input.blur(); }  // an answer on its way is dropped
    if (!items.length || box.hidden) return;  // none shown (a click elsewhere hid them): Enter searches the full text
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      active = (active + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length;
      show();
    }
    if (e.key === 'Enter') { e.preventDefault(); box.querySelector('a.on').click(); }  // a record opens in its overlay
  });
  input.addEventListener('focus', () => { if (items.length) box.hidden = false; });
  document.addEventListener('pointerdown', e => { if (!form.contains(e.target)) box.hidden = true; });
})();
// A time entry saves once focus leaves its row with a time changed, never mid-typing, so start and end
// can be fixed together. An end before the start isn't sent; the row is marked until it's fixed.
document.addEventListener('focusout', e => {
  const f = e.target.closest('form.entry');
  if (!f || f.contains(e.relatedTarget)) return;
  const [start, end] = [f.elements.start, f.elements.end];
  if (start.value === start.defaultValue && end.value === end.defaultValue) return;
  const bad = !start.value || (end.value && end.value < start.value);
  f.classList.toggle('bad', bad);
  if (!bad) f.requestSubmit();
});
// Tick off a task in place instead of reloading the page; its Agenda heading's or Someday band's count drops (recount())
// and the nav's dots are refetched.
// The struck-out row turns into a done row: a ✓ and Revive instead of its buttons, so a click opens it and can't
// finish it twice.
document.addEventListener('submit', async e => {
  const f = e.target;
  if (!f.classList.contains('done')) return;
  e.preventDefault();
  if (f.querySelector('button').disabled) return;
  f.querySelector('button').disabled = true;  // a second click while it's on its way does nothing
  if (!await post(f.action)) return;
  const li = f.closest('li');
  keepSuggested(li.dataset.id);  // done: smart add's suggestion is spent
  li.querySelectorAll('.suggested').forEach(s => s.remove());
  li.classList.add('gone');
  li.draggable = false;
  f.replaceWith(Object.assign(document.createElement('span'), {className: 'check', title: 'Done', textContent: '✓'}));
  li.querySelectorAll('form').forEach(x => x.remove());
  const revive = Object.assign(document.createElement('form'), {method: 'post', className: 'row-btn',
    action: f.action.replace(/complete$/, 'revive')});
  revive.append(Object.assign(document.createElement('button'), {title: 'Bring it back', textContent: 'Revive'}));
  li.append(revive);
  const n = li.closest('ul.agenda')?.previousElementSibling?.querySelector(':scope.agenda-head > b');  // its Agenda heading's count
  if (n) n.textContent = Math.max(0, n.textContent - 1);
  recount(bandsOf([li]));
  // Its timer, if running, was stopped with it (complete_task()); a done task gets no stopped pill either.
  document.querySelectorAll(`.running-timer a[href="/tasks/${li.dataset.id}"]`).forEach(a => a.closest('.running-timer').remove());
  refreshNav();
});
// The nav's dots after a change made in place (tick-off, a row dragged to another project).
// /nav renders it alone, without knowing the page, so the current tab keeps its own highlight.
let navAsked = 0;
async function refreshNav() {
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
// A click anywhere on a row opens it, as its title link would. Its buttons, links, fields, grip and folded-out
// steps keep their own jobs, a click that ends a text selection selects, and a shift-click selects the row (move.js).
document.addEventListener('click', e => {
  const step = e.target.closest('.task .steps > li');  // a folded-out step: a click beside its link opens it too
  if (step && !e.button && !e.shiftKey && !e.target.closest('a, button, .grip') && !String(getSelection())) {
    const a = step.querySelector('a');
    if (a) { if (e.metaKey || e.ctrlKey) open(a.href); else a.click(); }
    return;
  }
  const li = e.target.closest('li.task');
  if (!li || e.button || e.shiftKey || e.target.closest('a, button, input, select, textarea, label, form, .grip, .steps, .balance')
      || String(getSelection())) return;
  const a = li.querySelector(':scope > .title, :scope > .name > .title');
  if (!a) return;
  if (e.metaKey || e.ctrlKey) open(a.href); else a.click();  // a record opens in its overlay (below)
});
// Every task, project, horizon and reference item opens in an overlay over the page it was clicked on, its page in a
// frame (?embed=overlay), so closing it is going back. Overlays stack: a step opened from its project's overlay sits on
// top of it, and a record already open below is gone back to rather than opened twice. ⌘/Ctrl-click opens a new tab,
// where /tasks/<id> (or /projects/<id>…) opens its list with it open (?task=<id>, as a reminder's tap does). Closing
// (×, Esc, a click beside it) saves what's typed first, and reloads what's under it (the overlay below, else the page)
// if the record changed (changed(), from the frame), so it shows the change. A task opened from a task list has ‹ ›
// (← →), which walk that list as it stood when opened, wherever the task gets filed meanwhile.
function changed() { if (frameElement) frameElement.dataset.changed = '1'; }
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
const recordOf = href => {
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
