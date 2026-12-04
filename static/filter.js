import {freshPage, post, postFetch, toast} from './net.js';
import {restoreBands, showSuggested} from './lists.js';
import {markReading} from './smartadd.js';
import {typing} from './keys.js';
import {contextName, sameName} from './fields.js';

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
  let stale = false;  // a rename, delete or reorder: the rows under the overlay no longer hold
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
  // A context's color is its place in the order counted from the bottom (ctx_class(), gtd/core.py, CONTEXT_COLORS):
  // a reorder recolors the @s here at once, and the page once the order is saved and the overlay closes.
  list?.addEventListener('reordered', e => {
    const ats = [...list.querySelectorAll('li .at')];
    ats.forEach((at, i) => { at.className = `at c-${(ats.length - 1 - i) % 6}`; });
    stale = true;
    renaming = Promise.all([renaming, e.detail]);
  });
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
  const openMenu = () => {
    if (!menu) return;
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
  // The chip is the menu's popovertarget, so a press on it doesn't light-dismiss the open menu and its click closes it
  // natively; a click opening it is left to openMenu(), which places it and focuses a context.
  document.addEventListener('click', e => {
    if (e.target.closest('.ctx-open') && !menu?.matches(':popover-open')) { e.preventDefault(); openMenu(); }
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
