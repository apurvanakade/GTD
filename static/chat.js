import {asking} from './net.js';
import {keepPeeks} from './lists.js';

// The chat bubble (gtd/chat.py): ✻ at the bottom right opens a chat with Claude, which changes the data as asked. A
// turn streams back as JSON lines: Claude's words, each change it made (a link to the record), errors. The window is
// a manual popover. A modal dialog (an overlay, Site info) makes everything outside it inert, so while one is open
// the window moves into the topmost (onTop()), and back out when it closes. What it shows is kept in localStorage (the
// last LINES), and whether it's open in sessionStorage, so the reload that shows a change keeps it as it was. The
// conversation itself is the server's: ↺ starts a new one.
const LINES = 60;
const chat = document.querySelector('.chat'), bubble = document.querySelector('.chat-bubble');
const kept = () => { try { return JSON.parse(localStorage.getItem('gtd-chat')) || []; } catch { return []; } };
const keep = lines => localStorage.setItem('gtd-chat', JSON.stringify(lines.slice(-LINES)));
if (chat) {
  const log = chat.querySelector('.log'), form = chat.querySelector('form'), box = form.elements.text;
  const isOpen = () => !!sessionStorage.getItem('chat-open');
  const down = () => log.scrollTop = log.scrollHeight;
  const draw = ({kind, text, href}) => {
    const li = Object.assign(document.createElement('li'), {className: kind});
    li.append(href ? Object.assign(document.createElement('a'), {href, textContent: text}) : text);
    log.append(li);
    down();
    return li;
  };
  const say = line => { keep([...kept(), line]); return draw(line); };
  // Into the topmost open modal dialog, else the body; shown there if open (moving it hides it). Focus stays in it.
  const onTop = () => {
    const host = [...document.querySelectorAll('dialog[open]')].filter(d => d.matches(':modal')).at(-1) || document.body;
    const typing = chat.contains(document.activeElement);
    if (chat.parentElement !== host) host.append(chat);
    if (isOpen() && !chat.matches(':popover-open')) { chat.showPopover(); down(); }
    if (typing) box.focus();
  };
  new MutationObserver(onTop).observe(document.body, {subtree: true, childList: true, attributes: true, attributeFilter: ['open']});
  const show = () => {
    sessionStorage.setItem('chat-open', '1');
    bubble.hidden = true;
    onTop();
    box.focus();
  };
  const hide = () => { chat.hidePopover(); bubble.hidden = false; sessionStorage.removeItem('chat-open'); };
  kept().forEach(draw);
  bubble.addEventListener('click', show);
  chat.querySelector('.chat-close').addEventListener('click', hide);
  chat.addEventListener('keydown', e => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); hide(); } });
  chat.querySelector('.chat-new').addEventListener('click', async () => {
    await fetch('/chat/new', {method: 'POST', headers: {'X-Requested-With': 'fetch'}});
    keep([]);
    log.replaceChildren();
    box.focus();
  });
  // Enter sends; Shift+Enter is a new line.
  box.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
  });
  // The page under it shows a change: the top overlay's frame reloads, the ones below and the page as each closes
  // (overlays.js reloads what's below a changed frame); with none open, the page reloads.
  const showChanges = () => {
    const frames = document.querySelectorAll('dialog.overlay iframe');
    if (!frames.length) return keepPeeks(), location.reload();
    frames.forEach(f => f.dataset.changed = '1');
    frames[frames.length - 1].contentWindow.location.reload();
  };
  let working = false;
  form.addEventListener('submit', e => {
    e.preventDefault();
    const text = box.value.trim();
    if (!text || working) return;
    working = true;
    box.value = '';
    say({kind: 'you', text});
    const wait = draw({kind: 'wait', text: '…'});
    const opened = [...document.querySelectorAll('dialog.overlay iframe')].at(-1);
    const body = new FormData();
    body.set('text', text);
    body.set('page', location.pathname + location.search);
    if (opened) body.set('open', opened.contentWindow.location.pathname);  // walked to (‹ ›) since it opened, maybe
    asking((async () => {
      let changed = false;
      try {
        const r = await fetch('/chat', {method: 'POST', headers: {'X-Requested-With': 'fetch'}, body});
        if (!r.ok) throw new Error(r.status);
        const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
        let rest = '';
        for (;;) {
          const {value, done} = await reader.read();
          if (done) break;
          const lines = (rest + value).split('\n');
          rest = lines.pop();
          for (const line of lines.filter(Boolean)) {
            const ev = JSON.parse(line);
            if (ev.type === 'done') continue;
            changed ||= ev.type === 'change';  // so a turn cut off after a change still shows it
            if (ev.type === 'fresh') wait.before(say({kind: 'note', text: 'New chat: the last one was over an hour ago.'}));
            else wait.before(say({kind: ev.type, text: ev.text, href: ev.href}));
          }
        }
      } catch {
        wait.before(say({kind: 'error', text: 'Lost touch with the app.'}));
      } finally {
        wait.remove();
        working = false;
      }
      if (changed) showChanges();
    })());
  });
  if (sessionStorage.getItem('chat-open')) show();
}
