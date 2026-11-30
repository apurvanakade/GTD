// The calendar's grid (calendar.html, month and weeks): a day number opens the day dialog on that day, and a task
// dragged onto another day moves its due date, in place, saved in the background. Bound to the table, since a context
// filter redraws its days (applyFilter(), filter.js).
import {post} from './net.js';

const cal = document.querySelector('.cal');
cal.addEventListener('click', e => {
  const b = e.target.closest('.day');
  if (!b) return;
  const d = document.querySelector('.day-dialog'), f = d.querySelector('form');
  f.reset();
  f.due_date.value = b.dataset.date;
  f.due_date.dispatchEvent(new Event('input', {bubbles: true}));  // its preview follows
  d.querySelector('h2').textContent = `Add on ${b.dataset.label}`;
  d.showModal();
  f.elements.title.focus();
});
// A press beside a task would sweep a selection across the days. Not user-select: none, which stops the tasks dragging.
cal.addEventListener('selectstart', e => e.preventDefault());
let dragged = null;
cal.addEventListener('dragstart', e => {
  dragged = e.target.closest('a.ev');
  if (dragged) { dragged.classList.add('dragging'); e.dataTransfer.effectAllowed = 'move'; }
});
cal.addEventListener('dragover', e => {
  const td = e.target.closest('td');
  if (!dragged || !td) return;
  e.preventDefault();
  cal.querySelectorAll('td.drop').forEach(c => c !== td && c.classList.remove('drop'));
  td.classList.add('drop');
});
cal.addEventListener('drop', e => {
  const td = e.target.closest('td');
  if (!dragged || !td) return;
  e.preventDefault();
  if (td !== dragged.parentElement) {
    td.append(dragged);
    dragged.classList.toggle('overdue', td.dataset.date < cal.dataset.today);
    post(dragged.dataset.due, new URLSearchParams({due_date: td.dataset.date}));
  }
});
cal.addEventListener('dragend', () => {
  cal.querySelectorAll('td.drop').forEach(c => c.classList.remove('drop'));
  if (dragged) dragged.classList.remove('dragging');
  dragged = null;
});
