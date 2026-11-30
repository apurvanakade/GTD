// A record page's title and notes save themselves: 2 s after the last keystroke, on leaving the field, and on
// leaving or hiding the page. Each save sends the text the page last saw (base_*) next to the change; if someone
// else changed that field since, the server answers 409 with its text and you pick: theirs, mine, or a merge
// (notes get git-style conflict markers, the title stays yours). Coming back to the tab picks up edits made elsewhere.
// The server leaves title and notes to this: any other submit of the form (a select, ✓, ▶) saves them here first,
// and Enter in the title just saves.
// autosaved() saves every form's now (an overlay calls it in its frame before closing or moving on) and waits for the other
// fields' background save (fields.js): true once all is saved.
import {changed, toast} from './net.js';
import {fieldsSaved} from './fields.js';

const savers = [];
export function autosaved() { return Promise.all([fieldsSaved, ...savers.map(s => s())]).then(([, ...ok]) => ok.every(Boolean)); }
document.querySelectorAll("form[data-autosave]").forEach(form => {
  const url = form.dataset.autosave, status = form.querySelector(".autosave");
  const fields = ["title", "notes"].map(n => form.elements[n]).filter(Boolean);
  const norm = s => (s ?? "").replace(/\r\n?/g, "\n").trim();
  const base = Object.fromEntries(fields.map(f => [f.name, f.value]));
  let timer = null, inflight = null, pending = null, again = false, conflict = false, refused = false;  // pending: what inflight sent

  const dirty = (seen = base) => fields.filter(f => norm(f.value) !== norm(seen[f.name]) && (f.name !== "title" || f.value.trim()));
  const set = (f, v) => (f.setText ? f.setText(v) : (f.value = v));

  // Resolves true once everything typed is saved, false on a conflict or a failure (retried). A save asked for while
  // one is on its way waits for it (hiding the page too), so it sends that one's text as its base and can't conflict
  // with it; leaving the page, it can't wait (leave()). Refused for good (a 4xx: the record was deleted meanwhile), it
  // says so and stops, resolving true, so an overlay can still close.
  function save(keepalive = false, leaving = false) {
    clearTimeout(timer);
    if (conflict) return Promise.resolve(false);
    if (refused) return Promise.resolve(true);
    if (inflight && leaving) return leave();
    if (inflight) { again = true; return inflight.then(() => save(keepalive)); }
    const send = dirty();
    if (!send.length) return Promise.resolve(true);
    const sent = Object.fromEntries(send.map(f => [f.name, f.value]));
    const body = new URLSearchParams(sent);
    send.forEach(f => body.append("base_" + f.name, base[f.name]));
    status.textContent = "Saving…";
    pending = sent;
    inflight = fetch(url, { method: "POST", body, keepalive })
      .then(async r => {
        if (r.status === 409) { showConflict(await r.json()); return false; }
        if (r.status >= 400 && r.status < 500) { refuse(r.status); return true; }
        if (!r.ok) throw new Error(r.status);
        Object.assign(base, sent);
        changed();  // in a task's overlay, the page under it reloads on closing
        status.textContent = "Saved";
        return true;
      })
      .catch(() => { status.textContent = "Not saved · retrying"; timer = setTimeout(save, 3000); return false; })
      .finally(() => { inflight = pending = null; if (again) { again = false; save(); } });
    return inflight;
  }

  // The page is going while a save is on its way: a save waiting for it would never be sent, so what's typed since goes
  // now (keepalive), with the text on its way as its base.
  function leave() {
    const seen = { ...base, ...pending }, send = dirty(seen);
    if (send.length) {
      const body = new URLSearchParams(Object.fromEntries(send.map(f => [f.name, f.value])));
      send.forEach(f => body.append("base_" + f.name, seen[f.name]));
      fetch(url, { method: "POST", body, keepalive: true }).catch(() => {});
    }
    return Promise.resolve(true);
  }

  savers.push(() => save());

  function refuse(code) {
    refused = true;
    const why = code === 404 ? "Not saved: it was deleted elsewhere." : `Not saved (error ${code}).`;
    status.textContent = why;
    (top.toast || toast)([why]);  // on the page around an overlay, so it's seen once the overlay closes
  }

  form.addEventListener("submit", async e => {
    if (form.dataset.saved) return;  // saved just now: let it go
    e.preventDefault();
    const by = e.submitter;
    if (!await save() || by?.hidden) return;  // a conflict stops it to be settled first; Enter only meant save
    form.dataset.saved = "1";
    setTimeout(() => {  // a task later: during this submit event a new one is ignored
      form.requestSubmit(by);
      delete form.dataset.saved;  // that one went through; the next submit saves first again
    });
  });

  function load(theirs) {
    fields.forEach(f => { base[f.name] = theirs[f.name]; set(f, theirs[f.name]); });
  }

  function showConflict(theirs) {
    conflict = true;
    clearTimeout(timer);
    status.innerHTML = 'Changed elsewhere: <button type="button" data-pick="theirs">load theirs</button>'
      + ' · <button type="button" data-pick="mine">keep mine</button>'
      + ' · <button type="button" data-pick="merge">merge</button>';
    status.onclick = e => {
      const pick = e.target.dataset?.pick;
      if (!pick) return;
      status.onclick = null;
      conflict = false;
      if (pick === "theirs") { load(theirs); status.textContent = "Loaded theirs"; return; }
      Object.assign(base, theirs);  // mine now overwrites theirs knowingly
      const notes = form.elements.notes;
      if (pick === "merge" && notes && norm(notes.value) !== norm(theirs.notes)) {
        set(notes, merge(notes.value, theirs.notes));  // saves like any edit
        status.textContent = "Merged · fix the marked lines";
        return;
      }
      save();
    };
  }

  // Git-style conflict markers around the lines that differ (shared leading/trailing lines kept once).
  function merge(mine, theirs) {
    const a = mine.split("\n"), b = theirs.split("\n");
    let p = 0, s = 0;
    while (p < a.length && p < b.length && a[p] === b[p]) p++;
    while (s < a.length - p && s < b.length - p && a[a.length - 1 - s] === b[b.length - 1 - s]) s++;
    return [
      ...a.slice(0, p),
      "<<<<<<< mine", ...a.slice(p, a.length - s),
      "=======", ...b.slice(p, b.length - s),
      ">>>>>>> theirs", ...a.slice(a.length - s),
    ].join("\n");
  }

  // Edits made elsewhere: a field you haven't touched just updates; one you have asks.
  function refresh() {
    if (conflict || inflight || document.hidden) return;
    fetch(url).then(r => r.json()).then(theirs => {
      const mine = dirty();
      const changed = fields.filter(f => norm(theirs[f.name]) !== norm(base[f.name]));
      if (changed.some(f => mine.includes(f))) return showConflict(theirs);
      changed.forEach(f => { base[f.name] = theirs[f.name]; set(f, theirs[f.name]); });
      if (changed.length) status.textContent = "Updated from elsewhere";
    }).catch(() => {});
  }

  form.addEventListener("input", e => {
    if (!fields.includes(e.target) || conflict) return;
    status.textContent = "";
    clearTimeout(timer);
    timer = setTimeout(save, 2000);
  });
  form.addEventListener("focusout", () => save());
  addEventListener("pagehide", () => save(true, true));
  addEventListener("pageshow", e => { if (e.persisted) refresh(); });
  addEventListener("focus", refresh);
  document.addEventListener("visibilitychange", () => { if (document.hidden) save(true); else refresh(); });
});
window.autosaved = autosaved;  // an overlay calls it in its frame (overlays.js frameSaved())
