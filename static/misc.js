// The rest, each on its own: the nav's autohide, the review's ✓ and summary, a dialog's backdrop, the balance
// sliders, the theme toggle, the timer's clocks, search's suggestions and a time entry's save.
import {asking, post, postFetch, toast} from './net.js';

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
