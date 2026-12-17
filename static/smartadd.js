import {asking, freshPage, postFetch, refreshNav, toast} from './net.js';
import {bandsOf, recount, restoreBands} from './lists.js';

const BANDS = '[data-filtered], .someday-bands';  // what holds a page's bands

// Smart add (with an API key only). A task is added at once, as typed; then /tasks/<id>/read reads its title in
// plain words ("pay rent on the 1st every month") and sets what it says on the task: dates, repeat, reminder,
// category, contexts. Its row is then redrawn in place from the page as it now is (nothing else on the page
// changes: a line being typed stays; read into another band, Next's context or Someday's category, the bands are), or
// taken away if the page no longer lists it (a Next task that got a date), with a word on where it went. Where the title says the task goes is only suggested, saved and drawn on its row (row() in _task.html).
// Asked for the tasks the page names (body[data-read]: added by a form that reloaded it) and by the forms that
// add in the background (the capture dialog, the popup). keepalive: the answer is set even if the page is left.
// On the calendar's grid (month and weeks), where a task is an `a.ev` in its day, not a row, the grid's days are
// redrawn from the fresh page instead (the table itself stays, and with it the listeners calendar.js binds to it),
// since the task may have moved to another day; the grid is the calendar's own view of it, so no "Read: …" toast.
// A row redrawn while it waits (another task's redraw, the context filter's) is marked again (markReading()).
// Read one at a time (queue), so a mind sweep of many lines holds one of the server's threads, not all of them; the
// popup's all at once (`now`), each sent before the window closes.
const reading = new Set();  // the ids of the tasks being read
const readRows = id => document.querySelectorAll(`li.task[data-id="${id}"], table.cal a.ev[data-id="${id}"]`);
export const markReading = () => reading.forEach(id => readRows(id).forEach(el => el.classList.add('reading')));
let queue = Promise.resolve();
function readTask(id, now = false) {
  reading.add(id);
  markReading();
  if (now) readOne(id);
  else queue = queue.then(() => readOne(id));
}
async function readOne(id) {
  const grid = document.querySelector('table.cal > tbody[data-filtered]');
  const rows = () => readRows(id);
  let read = null;
  try {
    read = await (await asking(postFetch(`/tasks/${id}/read`, undefined, {keepalive: true}))).json();
  } catch {}  // offline, or it failed: it stays as typed
  let shown = rows().length > 0;
  if ((read?.changed || read?.suggestion) && (shown || grid)) {
    try {
      const fresh = await freshPage();
      if (grid) {
        const days = fresh.querySelector('table.cal > tbody[data-filtered]');
        if (days) grid.innerHTML = days.innerHTML;
      } else {
        const now = [...fresh.querySelectorAll(`li.task[data-id="${id}"]`)], bands = bandsOf(rows());
        const band = li => li?.closest('details.band')?.dataset.band;
        const holder = rows()[0]?.closest(BANDS);
        if (holder && [...rows()].some((li, i) => now[i] && band(li) !== band(now[i]))) {
          // Read into another band (a context on Next, a category on Someday): the bands are redrawn.
          const i = [...document.querySelectorAll(BANDS)].indexOf(holder);
          holder.innerHTML = fresh.querySelectorAll(BANDS)[i].innerHTML;
          restoreBands();
        } else {
          rows().forEach((li, i) => now[i] ? li.replaceWith(document.importNode(now[i], true)) : li.remove());
          recount(bands);
        }
        shown = now.length > 0;
      }
    } catch {}  // only the row is stale
    refreshNav();
  }
  reading.delete(id);
  markReading();  // the others', if this redraw dropped their mark
  rows().forEach(li => li.classList.remove('reading'));
  // What it did, linked (read_said()): whenever it changed the task, and for a suggestion only where no row shows it.
  const told = read?.changed || read?.suggestion && !shown && !grid;
  const say = [...(told ? [read.said] : []), ...(read?.flashes || [])];
  if (say.length) (top.toast || toast)(say);  // in a frame, on the page around it, so a reload of the frame keeps it
}
(document.body.dataset.read || '').split(' ').filter(Boolean).forEach(id => readTask(id));
document.querySelector('.capture-dialog form')?.addEventListener('submit', async e => {
  if (e.submitter?.formMethod === 'dialog') return;  // Cancel
  e.preventDefault();
  const f = e.target;
  try {
    const r = await postFetch(f.action, new URLSearchParams(new FormData(f)));
    f.reset();
    f.closest('dialog').close();
    const {flashes, reads} = await r.json();
    toast(flashes);
    reads.forEach(id => readTask(id));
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
      const {flashes, warned, reads} = await r.json();
      toast(flashes);
      reads.forEach(id => readTask(id, true));  // set even once the window has closed (keepalive)
      if (!warned) window.close();  // else it stays, or the warning would go with it
    } catch { return location.reload(); }
    f.reset();
    linked();
    title.focus();
  });
})(document.querySelector('form.capture.popup'));
