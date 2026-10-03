'use strict';
// The URL keyboard: spike/launcher/osk.py ported line for line, minus the
// bench's plan(). Pure logic; ui.js draws it. Focus is a row and a goal
// column; row FIELD (-1) is the text field above the grid. Wide keys span
// columns, and up/down keep the goal column. Both directions wrap.

const OSK = (() => {
  const PREFILL = 'https://';
  const MAX_LEN = 2048;
  const COLS = 12;
  const FIELD = -1;
  const SHIFT = 'shift', DELETE = 'delete', CLEAR = 'clear', DONE = 'done';
  const SCHEME = /^[A-Za-z][A-Za-z0-9+.-]*:\/\//;

  class Key {
    constructor(label, span = 1, action = null) {
      this.label = label;
      this.span = span;
      this.action = action; // null: the key types its label
      this.col = 0;
    }
    text(shift) {
      if (this.action) return '';
      return shift && this.label.length === 1 ? this.label.toUpperCase() : this.label;
    }
    caption(shift) {
      return this.action ? this.label : this.text(shift);
    }
  }

  const chars = (s) => [...s].map((c) => new Key(c));
  const LAYOUT = [
    chars('1234567890-_'),
    chars('qwertyuiop/:'),
    chars('asdfghjkl.~?'),
    chars('zxcvbnm=&%#+'),
    [new Key('github.com/', 3), new Key('/releases/download/', 3), new Key('/raw/', 2),
     new Key('.wasc', 2), new Key('.com'), new Key('.io')],
    [new Key('@'), new Key('Shift', 3, SHIFT), new Key('Delete', 3, DELETE), new Key('Clear', 2, CLEAR),
     new Key('Add game', 3, DONE)],
  ];
  for (const row of LAYOUT) {
    let c = 0;
    for (const k of row) {
      k.col = c;
      c += k.span;
    }
    if (c !== COLS) throw new Error('row spans ' + c);
  }

  function keyAt(row, col) {
    for (const k of LAYOUT[row]) if (k.col <= col && col < k.col + k.span) return k;
    return LAYOUT[row][LAYOUT[row].length - 1];
  }

  // What a keyboard or paste may put in a URL: no whitespace or controls.
  function clean(s) {
    return [...s].filter((ch) => !/\s/.test(ch) && !/[\u0000-\u001f\u007f-\u009f]/.test(ch)).join('');
  }

  class Keyboard {
    constructor(text = PREFILL) {
      this.text = text;
      this.cursor = text.length;
      this.shift = false;
      this.row = 0;
      this.goal = 0;
      this.inputs = 0;
      this.typed = 0;
      this.pasted = 0;
    }

    focused() {
      return this.row === FIELD ? null : keyAt(this.row, this.goal);
    }

    move(dx, dy) {
      this.inputs++;
      if (dy) {
        const rows = LAYOUT.length + 1;
        this.row = ((this.row + 1 + dy) % rows + rows) % rows - 1;
      } else if (this.row === FIELD) {
        this.cursor = Math.max(0, Math.min(this.text.length, this.cursor + dx));
      } else {
        const row = LAYOUT[this.row];
        const i = row.indexOf(this.focused());
        const k = row[((i + dx) % row.length + row.length) % row.length];
        this.goal = k.col + Math.floor(k.span / 2);
      }
    }

    focusField() {
      this.row = FIELD;
    }

    press() {
      this.inputs++;
      const k = this.focused();
      if (k === null || k.action === DONE) return 'submit';
      if (k.action === SHIFT) this.shift = !this.shift;
      else if (k.action === DELETE) this._backspace();
      else if (k.action === CLEAR) this.clear();
      else this.insert(k.text(this.shift));
      return null;
    }

    toggleShift() {
      this.inputs++;
      this.shift = !this.shift;
    }

    backspace() {
      this.inputs++;
      this._backspace();
    }

    _backspace() {
      if (this.cursor) {
        this.text = this.text.slice(0, this.cursor - 1) + this.text.slice(this.cursor);
        this.cursor--;
      }
    }

    delete() {
      this.text = this.text.slice(0, this.cursor) + this.text.slice(this.cursor + 1);
    }

    caret(dx) {
      this.inputs++;
      this.cursor = Math.max(0, Math.min(this.text.length, this.cursor + dx));
    }

    caretHome() { this.cursor = 0; }
    caretEnd() { this.cursor = this.text.length; }

    clear() {
      this.text = PREFILL;
      this.cursor = PREFILL.length;
    }

    // A shortcut starting with the "/" or "." the text already ends with
    // doesn't double it; a single key always types.
    insert(s) {
      const before = this.text.slice(0, this.cursor);
      if (s.length > 1 && before && '/.'.includes(s[0]) && before.endsWith(s[0])) s = s.slice(1);
      s = s.slice(0, MAX_LEN - this.text.length);
      this.text = before + s + this.text.slice(this.cursor);
      this.cursor += s.length;
      this._dropPrefill();
    }

    typeText(s, paste = false) {
      s = clean(s.slice(0, 4 * MAX_LEN));
      if (!s) return 0;
      if (paste) this.pasted += s.length;
      else this.typed += s.length;
      s = s.slice(0, MAX_LEN - this.text.length);
      this.text = this.text.slice(0, this.cursor) + s + this.text.slice(this.cursor);
      this.cursor += s.length;
      this._dropPrefill();
      return s.length;
    }

    // "https://https://..." after typing or pasting a whole URL over the
    // prefill: drop the prefill once another scheme follows it.
    _dropPrefill() {
      if (this.text.toLowerCase().startsWith(PREFILL) && SCHEME.test(this.text.slice(PREFILL.length))) {
        this.text = this.text.slice(PREFILL.length);
        this.cursor = Math.max(0, this.cursor - PREFILL.length);
      }
    }

    value() {
      return this.text.trim();
    }

    ready() {
      const v = this.value();
      const m = v.match(SCHEME);
      return Boolean(m ? v.slice(m[0].length) : v);
    }
  }

  // Which characters a field `avail` characters wide shows: [start, end).
  // The text only scrolls when the caret would leave the field.
  function view(n, cursor, avail, start = 0) {
    start = Math.max(0, Math.min(start, cursor, n));
    let used = cursor - start;
    while (start < cursor && used > avail) {
      used--;
      start++;
    }
    let end = cursor;
    while (end < n && used + 1 <= avail) {
      used++;
      end++;
    }
    while (start > 0 && used + 1 <= avail) {
      start--;
      used++;
    }
    return [start, end];
  }

  return { PREFILL, COLS, FIELD, SHIFT, DELETE, CLEAR, DONE, LAYOUT, Keyboard, view };
})();
