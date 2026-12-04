// Task and project lists: filing rows (fileTasks()), smart add's suggestions on rows, bands' and fold-outs' state,
// drag to reorder or onto a nav tab, tick-off in place, and a click on a row opening it.
import {post, refreshNav, toast} from './net.js';

// Files task rows at `url` with `data`: /tasks/move (a drop on the drop panel or a project's row, move.js; a pick in a
// row's File to menu, filemenu.js, or its suggestion, below) or /tasks/to/<tab> (a drop on a nav tab, below). Moved rows leave the
// list, the nav's dots follow and the move's messages (a dated next action went to the calendar) show as toasts.
// The rows leave by their task ids, from the page as it is now, since smart add may have redrawn one (readTask())
// since it was picked up. With `reload` the page is redrawn instead: it posts `reload`, so the messages wait for the
// redrawn page. A move redraws any page where it asks (Waiting: a waiting step stays waiting), for a target whose tasks
// the page also lists (`data-stays`: H0 on Next), or with no drop panel (the Agenda, a project page, Search: a filed
// row may stay, changed).
// A band's count (Someday's, `details.band > summary > b`) after rows left it or were ticked off in place: its open
// rows. A band left with no row hides. Only the given rows' bands, so Done's (closed rows) never recount.
export const bandsOf = rows => new Set([...rows].map(li => li.closest('details.band')).filter(Boolean));
export function recount(bands) {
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
export async function fileTasks(url, rows, data = {}, reload = moveReloads(data)) {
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
// Smart add's suggestion on a task row, beside its title: "→ Kitchen" (why, as its tooltip), which one click accepts,
// filing the row as a drop there does, and × which turns it down. Nothing moves until a click. Kept for this tab
// (sessionStorage) until taken, turned down, or the row is filed another way (fileTasks(): a drag or the File to
// menu; a nav tab) or ticked off.
const SUGGESTED = 'gtd-suggested';  // {task id: {to, place, reason}}
const suggested = () => { try { return JSON.parse(sessionStorage.getItem(SUGGESTED)) || {}; } catch { return {}; } };
export function keepSuggested(id, s) {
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
export function showSuggested() {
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
// Done's and Someday's bands: remember which you opened or folded, per page. Only a click is saved: a band that starts open fires
// 'toggle' too, which would freeze today's default.
const foldKey = d => `fold:${location.pathname}:${d.dataset.band}`;
export const restoreBands = () => document.querySelectorAll('details.band').forEach(d => {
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
export function keepPeeks() {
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
// Drag ⠿ to reorder a list: a project's steps, the tasks of Inbox, Next (each band), Waiting and Someday, or the projects
// on the Projects tab; the new order is saved in the background. Shift-selected rows (move.js) go as a
// block, if they're all in this list. Delegated, since a context filter redraws the lists (applyFilter(), filter.js).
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
    else if (ids.join() !== before.map(li => li.dataset.id).join()) {
      const saved = post(list.dataset.reorder, new URLSearchParams({ids: ids.join(',')}));
      list.dispatchEvent(new CustomEvent('reordered', {detail: saved}));  // Site info's contexts recolor (filter.js)
    }
    dragged = from = before = null;
  });
})();
// What can be dragged out of its list (move.js's drop panel, the nav): an open task row (it has a tick-off button)
// or a project card's folded-out step; a selected one takes every selected one with it (shift-click, move.js).
export function movableTask(li) {
  return li?.matches('main ul.tasks > li.task[data-id]') && !!li.querySelector(':scope > form.done')
    || !!li?.matches('main ul.tasks > li.task > ul.steps > li[data-id]');
}
export function draggedTasks(li) {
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
// A click anywhere on a row opens it, as its title link would. Its buttons, links, fields, grip and folded-out
// steps keep their own jobs, a click that ends a text selection selects, and a shift-click selects the row (move.js).
document.addEventListener('click', e => {
  const step = e.target.closest('.task .steps > li');  // a folded-out step: a click beside its link opens it too
  if (step && !e.button && !e.shiftKey && !e.target.closest('a, button, .grip') && !String(getSelection())) {
    const a = step.querySelector('a');
    if (a) { if (e.metaKey || e.ctrlKey) window.open(a.href); else a.click(); }
    return;
  }
  const li = e.target.closest('li.task');
  if (!li || e.button || e.shiftKey || e.target.closest('a, button, input, select, textarea, label, form, .grip, .steps, .balance')
      || String(getSelection())) return;
  const a = li.querySelector(':scope > .title, :scope > .name > .title');
  if (!a) return;
  if (e.metaKey || e.ctrlKey) window.open(a.href); else a.click();  // a record opens in its overlay (overlays.js)
});
