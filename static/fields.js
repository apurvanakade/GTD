// Forms and their fields: File to and Step, a task page's save on change, ⌘Enter, contexts, the category and @
// offers, the 📅 pickers and × clears, and the date boxes' previews.
import {changed, post, postFetch, toast} from './net.js';

// A field marked data-submit (the project page's outcome) saves its form as soon as it's changed (below). A
// form[data-background] (the Vision card's area lines) saves in the background instead, as it's left (a textarea: Enter
// is a new line).
document.addEventListener('submit', e => {
  if (!('background' in e.target.dataset)) return;
  e.preventDefault();
  document.activeElement?.blur();
});
// An add line (add_form() in _task.html) is in use while anything is typed or picked in it, or while a press on its
// fields is under way (the press may take focus from the title first): .in-use, which with :focus-within shows its
// fields and ⏎ (style.css). Set as it's typed in, picked in, pressed and reset, and as the page is shown (the browser
// may have restored what was typed).
let pressed = null;
const inUse = f => f.classList.toggle('in-use', f === pressed || !!f.querySelector('.contexts :checked')
  || [...f.querySelectorAll('[name=title], input[name=category], textarea')].some(b => b.value));
const addLine = e => e.target.closest?.('form.add');
['input', 'change'].forEach(k => document.addEventListener(k, e => { const f = addLine(e); if (f) inUse(f); }));
document.addEventListener('reset', e => { const f = addLine(e); if (f) setTimeout(() => inUse(f)); });
document.addEventListener('pointerdown', e => {
  pressed = e.target.closest?.('form.add > :is(.add-more, .task-fields)')?.parentElement ?? null;
  if (pressed) inUse(pressed);
}, true);
['pointerup', 'pointercancel'].forEach(k => document.addEventListener(k, () => {
  const f = pressed;
  pressed = null;
  if (f) inUse(f);
}, true));
const allInUse = () => document.querySelectorAll('form.add').forEach(inUse);
allInUse();
addEventListener('pageshow', allInUse);
// A task add form's File to and Step (filing_fields() in _task.html): Step offers only what File to allows, as the
// server renders it: a project's next, waiting, later; H0's next, waiting, someday; none for the inbox (or a new
// one's "＋ New…", a project). A changed kind takes the step a move would (db._fit_step()): waiting stays, someday
// stays H0's, anything else is a project's later or H0's next, so next is never picked for you. A someday or waiting
// step leaves Repeats off, and a someday's date is its tickler. A task page reloads on a pick, rendered so already.
// The steps (STEPS) and those that don't repeat (NO_REPEAT) are gtd/forms.py's, rendered as body[data-filing].
const {steps: STEPS, noRepeat: NO_REPEAT} = JSON.parse(document.body.dataset.filing);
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
    recur.disabled = NO_REPEAT.includes(s);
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
export let fieldsSaved = Promise.resolve();  // the background saves, one after another; autosaved() (autosave.js) waits for them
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
// A task add form's title box (title_box() in _task.html), a task a line: Enter adds, as ⌘Enter does; Shift+Enter
// starts another line, as a pasted list does. It grows with its lines, and shrinks back once added (reset).
document.addEventListener('keydown', e => {
  const f = e.target.form;
  if (e.key !== 'Enter' || e.shiftKey || e.metaKey || e.ctrlKey || e.altKey || e.isComposing || !e.target.matches('textarea[name=title]')) return;
  e.preventDefault();
  f.requestSubmit(f.querySelector('button:not([type=button]):not([type=reset]), input[type=submit]'));
});
const fit = box => {  // one line: its own height
  box.style.height = '';
  if (box.scrollHeight > box.clientHeight) box.style.height = box.scrollHeight + box.offsetHeight - box.clientHeight + 'px';
};
document.addEventListener('input', e => { if (e.target.matches?.('textarea[name=title]')) fit(e.target); });
document.addEventListener('reset', e => e.target.querySelectorAll?.('textarea[name=title]').forEach(box => { box.style.height = ''; }));
addEventListener('pageshow', () => document.querySelectorAll('textarea[name=title]').forEach(box => box.value && fit(box)));
document.addEventListener('keydown', e => {  // Enter in such a box saves it the same way, without a reload
  const el = e.target;
  if (e.key === 'Enter' && el.form && 'saveOnChange' in el.form.dataset && el.matches('input:not(.big)')) { e.preventDefault(); el.blur(); }
});
// Contexts: one word, starting with a letter, as CONTEXT in gtd/forms.py; spaces typed in a box become hyphens.
export const contextName = raw => { const n = raw.trim().replace(/^@/, '').replace(/\s+/g, '-'); return /^\p{L}[\p{L}\p{N}_-]*$/u.test(n) ? n : null; };
export const sameName = (a, b) => a.toLowerCase() === b.toLowerCase();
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
    if (!el.matches?.('[name=title]') || !(el.form?.querySelector('.marks') || el.form && 'saveOnChange' in el.form.dataset)) return null;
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
