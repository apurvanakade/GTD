// Every page's JS: base.html loads this one module (deferred, after the page is parsed), which loads the rest in
// this order. Its import map stamps each module's URL with its file's mtime (js_modules() in gtd/core.py), so a page
// never mixes modules from two deploys. A module's names are its own: what another needs it imports; what other frames
// (top.*, an overlay's frame) or the browser tests call is set on `window` by the module that has it (net.js: toast,
// askingClaude, postsSettled, refreshNav; keys.js: capture; overlays.js: overlays; autosave.js: autosaved).
// move.js (the drop panel) and calendar.js are loaded by their pages (move_panel() in _task.html, calendar.html).
import './net.js';
import './lists.js';
import './filemenu.js';
import './misc.js';
import './keys.js';
import './smartadd.js';
import './fields.js';
import './filter.js';
import './overlays.js';
import './notes.js';
import './autosave.js';
import './chat.js';
