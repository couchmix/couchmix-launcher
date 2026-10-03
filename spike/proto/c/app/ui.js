'use strict';
/* The slice's screens: library (with the attract animation), game page, the
   URL keyboard, Home over the paused game, and a toast. Everything comes in
   through window.couchmix (preload.js): supervisor messages ("sup"),
   couchmix-input messages ("input"), and the main process's ("main").

   The page never draws while a game is in front: at "launching" and
   "running" it stops its frame meter, its timers and every CSS animation
   (body.frozen), and the main process hides the window at "running".

   Logged through the main process, which stamps CLOCK_MONOTONIC:
     painted {state}       the first frame after each supervisor state event
                           (double rAF), as the bench's home_resume reads it
     visible_painted       the first frame after the window comes back
     focus_moved           every focus move, with the screen and both ends
     frames {tag, ...}     frame times while animating, every 3 s per tag:
                           attract, focus, dim, scroll, toast, hero
     screen, play_press, launch_press, resume_press, add_submit, ... */

const bridge = window.couchmix;
const Q = new URLSearchParams(location.search);
const OPAQUE = Q.get('opaque') === '1';
const METER = Q.get('meter') !== '0';
const GAME_IN_FRONT = ['launching', 'running'];
const COLS = 6;
const TILE = 236, TILE_H = 282, GAP_X = Math.floor((1728 - COLS * TILE) / (COLS - 1)), GAP_Y = 32;
const ROW = TILE_H + GAP_Y;
const ROWS_SHOWN = 2;
const TOAST_MS = 4000;
const ADD_TIMEOUT_MS = 10000;
const SCROLL_STEP = 330;

const REASONS = {
  hang: 'stopped responding', launch_timeout: 'took too long to start', oom: 'ran out of memory',
  trap: 'crashed', crashed: 'crashed', load_failed: 'could not be loaded', force_quit: 'was force quit',
  quit_timeout: 'did not quit in time and was stopped', malformed: 'is not a valid cartridge',
  cart_too_large: 'is too large', memory_over_budget: 'needs more memory than this console allows',
  repeated_failures: 'keeps failing, so it was blocked',
  abi_unsupported: 'was made for a newer version of wasmcart than this console runs',
  not_installed: "isn't installed", unplayable: "can't be played on this console",
};
const ERRORS = {
  offline: "This console isn't connected to the internet.",
  host_not_found: "Couldn't find that website. Check the address.",
  not_found: "There's no game at that address. Check the link.",
  not_a_cart: 'This address is a web page, not a cartridge.',
  no_space: 'Not enough free space. Uninstall a game to make room.',
  interrupted: 'The download was cut off. Resume picks up where it stopped.',
  invalid_cart: "This file isn't a cartridge this console can play.",
};
const ACTIVE_DL = ['connecting', 'downloading', 'verifying'];

const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
};

const S = {
  sup: false,
  state: 'idle',
  game: null,
  cart: null,
  hasLibrary: null,
  games: [],
  carts: [],
  downloads: {},
  storage: null,
  pads: [],
  padKeys: null,
  screen: 'library',
  items: [],
  libKey: null,
  libIdx: 0,
  libHeader: false,
  firstRow: 0,
  page: null, // the open item
  pageRec: null,
  pageIdx: 0,
  pageText: false,
  scroll: 0,
  kb: null,
  kbStart: 0,
  addDraft: null,
  addRestored: false,
  addPending: null,
  addError: null,
  addUrl: null,
  addOpened: 0,
  menuIdx: 0,
  pendingPaint: null,
  pending: {},
  blocked: new Set(),
};

function log(kind, fields) {
  bridge.log(kind, fields || {});
}

function send(cmd, fields) {
  bridge.send('sup', { cmd, ...(fields || {}) });
}

// ── frame meter: rAF deltas while anything animates ──
const anim = {}; // tag -> performance.now() when it ends
const meter = { on: false, last: 0, since: 0, data: {}, recent: [] };

function animate(tag, ms) {
  anim[tag] = Math.max(anim[tag] || 0, performance.now() + ms + 40);
  meterStart();
}

function attractOn() {
  return S.state === 'idle' && S.screen === 'library';
}

function tagNow(now) {
  for (const t of ['dim', 'focus', 'scroll', 'hero', 'toast']) if ((anim[t] || 0) > now) return t;
  return attractOn() ? 'attract' : null;
}

function meterStart() {
  if (!METER || meter.on || isFrozen()) return;
  meter.on = true;
  meter.last = 0;
  meter.since = performance.now();
  requestAnimationFrame(meterTick);
}

function meterStop() {
  meter.on = false;
  meterFlush();
}

function meterTick(ts) {
  if (!meter.on) return;
  const tag = tagNow(ts);
  if (meter.last && tag) {
    const d = ts - meter.last;
    (meter.data[tag] = meter.data[tag] || []).push(d);
    meter.recent.push(d);
    if (meter.recent.length > 240) meter.recent.shift();
  }
  meter.last = ts;
  if (ts - meter.since >= 3000) meterFlush();
  if (!tag) {
    meterStop();
    return;
  }
  requestAnimationFrame(meterTick);
}

function pct(xs, p) {
  return xs[Math.min(xs.length - 1, Math.max(0, Math.round((p / 100) * (xs.length - 1))))];
}

function meterFlush() {
  // The refresh interval, from what the display has been doing.
  const r = meter.recent.filter((d) => d > 5 && d < 50).sort((a, b) => a - b);
  const nominal = r.length >= 30 ? pct(r, 50) : 1000 / 60;
  const span = (performance.now() - meter.since) / 1000;
  for (const [tag, ds] of Object.entries(meter.data)) {
    if (ds.length < 2) continue;
    const s = ds.slice().sort((a, b) => a - b);
    let dropped = 0;
    for (const d of ds) dropped += Math.max(0, Math.round(d / nominal) - 1);
    const r1 = (x) => Math.round(x * 100) / 100;
    log('frames', { tag, n: ds.length, p50: r1(pct(s, 50)), p95: r1(pct(s, 95)), p99: r1(pct(s, 99)),
                    max: r1(s[s.length - 1]), dropped, nominal_ms: r1(nominal), span_s: r1(span) });
  }
  meter.data = {};
  meter.since = performance.now();
}

// ── timers: every one the page has, so a game in front stops them all ──
const timers = new Set();
function later(fn, ms) {
  const id = setTimeout(() => {
    timers.delete(id);
    fn();
  }, ms);
  timers.add(id);
  return id;
}
function cancel(id) {
  clearTimeout(id);
  timers.delete(id);
}

function isFrozen() {
  return GAME_IN_FRONT.includes(S.state);
}

function freeze() {
  meterStop();
  for (const id of timers) clearTimeout(id);
  timers.clear();
  toastQueue.length = 0;
  toastHide(true);
  for (const k of Object.keys(anim)) delete anim[k];
}

// ── toast ──
const toastQueue = [];
let toastTimer = null;

const afterGame = []; // toasts that came while a game was in front

// A toast now, or once the game is out of the way.
function notify(text) {
  if (isFrozen()) afterGame.push(text);
  else toast(text);
}

function toast(text) {
  if (isFrozen()) return;
  if (toastQueue[toastQueue.length - 1] === text || $('toast').textContent === text && toastTimer) return;
  toastQueue.push(text);
  if (!toastTimer) toastNext();
}

function toastNext() {
  const text = toastQueue.shift();
  if (!text) {
    toastTimer = null;
    return;
  }
  const t = $('toast');
  t.textContent = text;
  t.classList.add('on');
  animate('toast', 220);
  log('toast', { text });
  toastTimer = later(() => {
    t.classList.remove('on');
    animate('toast', 220);
    toastTimer = later(toastNext, 300);
  }, TOAST_MS);
}

function toastHide(now) {
  if (toastTimer) cancel(toastTimer);
  toastTimer = null;
  const t = $('toast');
  if (now) t.classList.remove('on');
}

// ── records ──
function displayName(rec) {
  for (const n of [rec.name, (rec.manifest || {}).name]) if (typeof n === 'string' && n.trim()) return n.trim();
  const url = rec.url || rec.normalized_url || '';
  let stem = decodeURIComponent(url.replace(/[?#].*$/, '').replace(/\/+$/, '').split('/').pop() || '');
  if (stem.toLowerCase().endsWith('.wasc')) stem = stem.slice(0, -5);
  return stem || 'Untitled game';
}

function stateOf(rec, dl) {
  const st = rec.state || 'not_installed';
  if (dl && ACTIVE_DL.includes(dl.state)) return 'downloading';
  if (st === 'downloading' && dl) {
    return { installed: 'installed', failed: 'failed', interrupted: 'failed', cancelled: 'not_installed' }[dl.state] || st;
  }
  return st;
}

function fmtSize(n) {
  if (typeof n !== 'number' || n < 0) return null;
  if (n < 1e3) return `${n} bytes`;
  if (n < 1e6) return `${Math.round(n / 1e3)} KB`;
  if (n < 1e9) return `${(n / 1e6).toFixed(1)} MB`;
  return `${(n / 1e9).toFixed(1)} GB`;
}

function fmtAgo(t) {
  const sec = typeof t === 'number' ? t : Date.parse(t) / 1000;
  if (!sec) return null;
  const d = Math.max(0, Date.now() / 1000 - sec);
  if (d < 60) return 'just now';
  const n = (x, unit) => `${x} ${unit}${x === 1 ? '' : 's'} ago`;
  if (d < 3600) return n(Math.floor(d / 60), 'minute');
  if (d < 86400) return n(Math.floor(d / 3600), 'hour');
  if (d < 2 * 86400) return 'yesterday';
  return `${Math.floor(d / 86400)} days ago`;
}

function sortGames(games) {
  const ep = (v) => (typeof v === 'number' ? v : Date.parse(v) / 1000 || 0);
  return games.slice().sort((a, b) => (ep(b.last_played) - ep(a.last_played)) || (ep(b.added) - ep(a.added)) ||
    displayName(a).toLowerCase().localeCompare(displayName(b).toLowerCase()));
}

// ── the library's items, each with art from the catalog ──
const norm = (s) => String(s || '').toLowerCase().replace(/[^a-z0-9]/g, '');
function hash(s) {
  let h = 2166136261;
  for (const c of String(s)) h = Math.imul(h ^ c.charCodeAt(0), 16777619);
  return h >>> 0;
}

function buildItems() {
  const items = [];
  if (S.hasLibrary) {
    for (const g of S.games) items.push({ kind: 'game', id: g.id, key: 'game:' + g.id, name: displayName(g), rec: g });
  }
  for (const c of S.carts) items.push({ kind: 'cart', id: c, key: 'cart:' + c, name: c.replace(/\.wasc$/i, '') });
  // Art: a name that matches a catalog title gets that cover; the rest probe
  // from a hash of their key, in a fixed order, so a game keeps its cover
  // while the set of games doesn't change.
  const used = new Set();
  const byName = new Map(CATALOG.map((c) => [norm(c.title), c]));
  for (const it of items) {
    const c = byName.get(norm(it.name));
    if (c && !used.has(c.key)) {
      it.art = c;
      used.add(c.key);
    }
  }
  // Games before dev carts: past 12 items, covers repeat.
  for (const it of items.filter((i) => !i.art).sort((a, b) => (a.key < b.key ? -1 : 1))
    .sort((a, b) => (a.kind === b.kind ? 0 : a.kind === 'game' ? -1 : 1))) {
    let k = hash(it.key) % CATALOG.length;
    for (let n = 0; n < CATALOG.length && used.has(CATALOG[k].key); n++) k = (k + 1) % CATALOG.length;
    it.art = CATALOG[k];
    used.add(CATALOG[k].key);
  }
  // Fewer than 12: the catalog's unused entries fill the grid as demos.
  for (const c of CATALOG) {
    if (items.length >= 12) break;
    if (!used.has(c.key)) items.push({ kind: 'demo', id: c.key, key: 'demo:' + c.key, name: c.title, art: c });
  }
  return items;
}

function itemBadge(it) {
  if (it.kind === 'cart') return ['Dev cart', ''];
  if (it.kind === 'demo') return ['Demo', ''];
  const dl = S.downloads[it.id];
  const st = stateOf(it.rec, dl);
  if (st === 'downloading') {
    if (dl && dl.state === 'downloading' && dl.total) return [`Downloading ${Math.floor((100 * (dl.got || 0)) / dl.total)}%`, 'busy'];
    return ['Downloading', 'busy'];
  }
  if (st === 'installed') return ['', ''];
  if (st === 'failed') return ['Download failed', 'bad'];
  if (st === 'unplayable') return ["Can't be played", 'bad'];
  return ['Not installed', ''];
}

function itemMeta(it) {
  const parts = [it.art.genre];
  if (it.kind === 'game') {
    const st = stateOf(it.rec, S.downloads[it.id]);
    parts.push({ installed: 'Ready to play', downloading: 'Downloading', failed: 'Download failed',
                 unplayable: "Can't be played" }[st] || 'Not installed');
    const ago = it.rec.last_played && fmtAgo(it.rec.last_played);
    if (ago) parts.push('Played ' + ago);
  } else if (it.kind === 'cart') {
    parts.push('Dev cart');
  } else {
    parts.push('Demo');
  }
  return parts.join('  ·  ');
}

// ── library ──
let gridKeys = '';
let heroArt = 0;
let heroKey = null;

function libIndex() {
  const i = S.items.findIndex((it) => it.key === S.libKey);
  if (i >= 0) S.libIdx = i;
  else S.libIdx = Math.max(0, Math.min(S.libIdx, S.items.length - 1));
  return S.libIdx;
}

function renderLibrary() {
  const items = (S.items = buildItems());
  const keys = items.map((it) => it.key).join('|');
  const grid = $('grid');
  if (keys !== gridKeys) {
    gridKeys = keys;
    for (const t of [...grid.querySelectorAll('.tile')]) t.remove();
    items.forEach((it, i) => {
      const t = el('div', 'tile');
      t.dataset.key = it.key;
      t.style.left = `${(i % COLS) * (TILE + GAP_X)}px`;
      t.style.top = `${Math.floor(i / COLS) * ROW}px`;
      const img = el('img');
      img.src = `covers/${it.art.key}.webp`;
      img.decoding = 'async';
      t.append(img, el('div', 'badge'), el('div', 'name'));
      grid.append(t);
    });
  }
  const tiles = grid.querySelectorAll('.tile');
  items.forEach((it, i) => {
    const [text, tone] = itemBadge(it);
    const b = tiles[i].querySelector('.badge');
    if (b.textContent !== text) b.textContent = text;
    b.className = 'badge ' + tone;
    const n = tiles[i].querySelector('.name');
    if (n.textContent !== it.name) n.textContent = it.name;
  });
  placeFocus(false);
  renderStatus();
}

function placeFocus(moved) {
  const tiles = $('grid').querySelectorAll('.tile');
  const i = libIndex();
  tiles.forEach((t, j) => t.classList.toggle('focused', j === i && !S.libHeader));
  $('add-btn').classList.toggle('focused', S.libHeader);
  const ring = $('ring');
  ring.style.opacity = S.libHeader ? '0' : '1';
  const x = (i % COLS) * (TILE + GAP_X), y = Math.floor(i / COLS) * ROW;
  ring.style.transform = `translate3d(${x}px, ${y}px, 0) scale(1.08)`;
  // Scroll by rows so the focused one is in view.
  const row = Math.floor(i / COLS);
  const rows = Math.ceil(S.items.length / COLS);
  if (row < S.firstRow) S.firstRow = row;
  if (row >= S.firstRow + ROWS_SHOWN) S.firstRow = row - ROWS_SHOWN + 1;
  S.firstRow = Math.max(0, Math.min(S.firstRow, Math.max(0, rows - ROWS_SHOWN)));
  $('grid').style.transform = `translate3d(0, ${-S.firstRow * ROW}px, 0)`;
  $('more-up').classList.toggle('on', S.firstRow > 0);
  $('more-down').classList.toggle('on', S.firstRow + ROWS_SHOWN < rows);
  renderHero(moved);
}

function setText(id, text) {
  const e = $(id);
  if (e.textContent !== text) e.textContent = text;
}

function renderHero(moved) {
  const it = S.items[S.libIdx];
  if (!it) return;
  setText('hero-title', it.name);
  setText('hero-sub', it.art.tagline);
  setText('hero-meta', itemMeta(it));
  if (heroKey === it.art.key) return;
  heroKey = it.art.key;
  const arts = document.querySelectorAll('.hero-art');
  heroArt ^= 1;
  arts[heroArt].style.backgroundImage = `url("covers/${it.art.key}.webp")`;
  arts[heroArt].classList.add('on');
  arts[heroArt ^ 1].classList.remove('on');
  $('hero-cover').src = `covers/${it.art.key}.webp`;
  if (moved) animate('hero', 320);
}

function renderStatus() {
  const parts = [];
  if (!S.sup) parts.push('waiting for the console...');
  const n = S.pads.filter((p) => Number.isInteger(p.slot)).length;
  parts.push(n ? `${n} controller${n === 1 ? '' : 's'}` : 'No controllers');
  if (S.storage && fmtSize(S.storage.free)) parts.push(`${fmtSize(S.storage.free)} free`);
  setText('status', parts.join('  ·  '));
}

function pressLibrary(action) {
  const items = S.items;
  let i = libIndex();
  const from = S.libHeader ? 'add' : items[i] && items[i].key;
  if (S.libHeader) {
    if (action === 'down') S.libHeader = false;
    else if (action === 'confirm') return openAdd();
    else return;
  } else if (action === 'left') {
    if (i % COLS > 0) i--;
  } else if (action === 'right') {
    if (i % COLS < COLS - 1 && i + 1 < items.length) i++;
  } else if (action === 'up') {
    if (i >= COLS) i -= COLS;
    else S.libHeader = true;
  } else if (action === 'down') {
    if (i + COLS < items.length) i += COLS;
    else if (Math.floor(i / COLS) < Math.floor((items.length - 1) / COLS)) i = items.length - 1;
  } else if (action === 'confirm') {
    if (items[i]) openGame(items[i]);
    return;
  } else if (action === 'y') {
    toast(padsSummary());
    return;
  } else {
    return;
  }
  S.libIdx = i;
  S.libKey = items[i] && items[i].key;
  const to = S.libHeader ? 'add' : S.libKey;
  if (to !== from) {
    log('focus_moved', { screen: 'library', from, to, action });
    animate('focus', 150);
    placeFocus(true);
  }
}

function padsSummary() {
  const pads = S.pads.filter((p) => Number.isInteger(p.slot)).sort((a, b) => a.slot - b.slot);
  if (!pads.length) return 'No controllers connected.';
  return pads.map((p) => `Player ${p.slot + 1}: ${p.name || 'Controller'}`).join('   ');
}

// ── game page ──
function pageActions() {
  const it = S.page;
  if (!it) return [];
  if (it.kind === 'cart') return [['Play', 'play'], ['Back', 'back']];
  if (it.kind === 'demo') return [['Back', 'back']];
  const rec = S.pageRec || it.rec;
  const st = stateOf(rec, S.downloads[it.id]);
  const out = [];
  if (st === 'installed') out.push([S.blocked.has(it.id) ? 'Play anyway' : 'Play', 'play']);
  else if (st === 'downloading') out.push(['Cancel download', 'cancel_download']);
  else if (st === 'failed') out.push(['Retry', 'download']);
  else if (st === 'not_installed') out.push(['Download', 'download']);
  out.push(['Back', 'back']);
  return out;
}

function pageWords(it, rec) {
  const a = it.art;
  const players = rec && Number.isInteger(rec.players) ? rec.players : a.players;
  const who = players > 1 ? `Up to ${players} players can join` : 'This one is for a single player';
  const parts = [
    ['About', a.about],
    ['How to play', `${who}. Each controller gets a player number when it connects, and its lights ` +
      'show which one. Move with the d-pad or the left stick, press A to choose and B to go back. ' +
      'Press Home at any time to pause the game and open the Home menu, where you can resume, ' +
      'quit to the library or force a stuck game to stop. Press Home again, or B in the menu, to ' +
      'go straight back to the game. A controller with no Home button opens the menu when you ' +
      'hold Start for two seconds.'],
  ];
  const save = rec && (rec.has_save || (rec.save && rec.save.state === 'saved'));
  parts.push(['Saves', (save ? 'There is save data for this game on this console. ' : 'Nothing is saved yet. ') +
    'The game saves on its own while you play, and again when you quit from the Home menu. ' +
    'Save data stays on the console if you uninstall the game, so downloading it again later ' +
    'picks up where you left off. If a save ever fails to write, the console tells you and keeps ' +
    'the one before it.']);
  const facts = [];
  if (it.kind === 'game') {
    const v = rec.version || (rec.manifest || {}).version;
    if (v) facts.push(`Version ${v}.`);
    const size = fmtSize(rec.size);
    if (size) facts.push(`It takes ${size} on the console.`);
    if (rec.url) facts.push(`It came from ${rec.url}.`);
    const d = rec.net_domains || rec.domains;
    facts.push(Array.isArray(d) && d.length ? `It may connect to ${d.join(', ')}.` : 'It plays offline.');
  } else if (it.kind === 'cart') {
    facts.push(`This is a development cartridge, ${it.id}, loaded from the console's dev cart folder. ` +
      'It has no manifest, so the art and words here are placeholders.');
  } else {
    facts.push('This is a demo tile that fills the library while it has fewer than twelve games. ' +
      'Add a game by its web address to take its place.');
  }
  parts.push(['Details', facts.join(' ')]);
  return parts;
}

function openGame(it) {
  S.page = it;
  S.pageRec = it.rec ? { ...it.rec } : null;
  S.pageIdx = 0;
  S.pageText = false;
  S.scroll = 0;
  S.libKey = it.key;
  setScreen('game');
  if (it.kind === 'game') sendGameCmd('game', it.id);
  log('game_open', { id: it.id, item: it.kind });
  fillText();
  $('g-cover').src = `covers/${it.art.key}.webp`;
  renderGame();
}

function fillText() {
  const text = $('g-text');
  text.textContent = '';
  for (const [h, p] of pageWords(S.page, S.pageRec)) text.append(el('h2', '', h), el('p', '', p));
}

function renderGame() {
  const it = S.page;
  if (!it) return;
  const rec = S.pageRec || it.rec || {};
  $('g-title').textContent = it.name;
  const meta = [it.art.genre];
  const players = Number.isInteger(rec.players) ? rec.players : it.art.players;
  meta.push(players > 1 ? `Up to ${players} players` : '1 player');
  if (fmtSize(rec.size)) meta.push(fmtSize(rec.size));
  if (rec.version) meta.push('Version ' + rec.version);
  $('g-meta').textContent = meta.join('  ·  ');
  // What state it's in.
  const st = $('g-status');
  const bar = $('g-bar');
  let tone = 'dim', text = '', frac = null;
  if (it.kind === 'cart') {
    tone = 'ok';
    text = 'Dev cart. Ready to play.';
  } else if (it.kind === 'demo') {
    text = 'Demo tile. Not in your library.';
  } else {
    const dl = S.downloads[it.id];
    const s = stateOf(rec, dl);
    if (s === 'installed') [tone, text] = ['ok', 'Ready to play.'];
    else if (s === 'downloading') {
      tone = 'busy';
      if (dl && dl.total) {
        frac = Math.min(1, (dl.got || 0) / dl.total);
        text = `Downloading ${fmtSize(dl.got || 0)} of ${fmtSize(dl.total)}`;
      } else text = dl && dl.state === 'verifying' ? 'Checking the cartridge...' : 'Downloading...';
    } else if (s === 'failed') {
      const e = (dl && dl.error) || rec.error || {};
      [tone, text] = ['bad', ERRORS[e.kind] || "The download didn't work."];
    } else if (s === 'unplayable') [tone, text] = ['bad', "This game can't run on this console."];
    else text = 'Not installed. Download it to play.';
  }
  st.className = tone;
  $('g-status-text').textContent = text;
  bar.classList.toggle('on', frac !== null);
  if (frac !== null) bar.firstChild.style.transform = `scaleX(${frac})`;
  // Buttons.
  const acts = pageActions();
  S.pageIdx = Math.max(0, Math.min(S.pageIdx, acts.length - 1));
  const box = $('g-actions');
  const labels = acts.map((a) => a[0]).join('|');
  if (box.dataset.labels !== labels) {
    box.dataset.labels = labels;
    box.textContent = '';
    for (const [label] of acts) box.append(el('div', 'btn', label));
  }
  [...box.children].forEach((b, j) => {
    b.classList.toggle('focused', j === S.pageIdx);
    b.classList.toggle('dimmed', S.pageText);
  });
  $('g-text-wrap').classList.toggle('focused', S.pageText);
  $('g-hint').textContent = S.pageText ? 'Up/Down: scroll   Left or B: back to the buttons'
    : 'A: select   Right: read more   B: back';
  renderScroll();
}

function renderScroll() {
  const wrap = $('g-text-wrap'), text = $('g-text');
  const max = Math.max(0, text.scrollHeight - wrap.clientHeight);
  S.scroll = Math.max(0, Math.min(S.scroll, max));
  text.style.transform = `translate3d(0, ${-S.scroll}px, 0)`;
  const thumb = $('g-thumb');
  const h = wrap.clientHeight;
  const frac = text.scrollHeight ? Math.min(1, h / text.scrollHeight) : 1;
  thumb.style.height = `${h}px`;
  thumb.style.display = frac < 1 ? 'block' : 'none';
  thumb.style.transform = `translate3d(0, ${max ? (S.scroll / max) * h * (1 - frac) : 0}px, 0) scaleY(${frac})`;
  $('g-fade').style.opacity = S.scroll < max ? '1' : '0';
}

function pressGame(action) {
  const acts = pageActions();
  if (S.pageText) {
    if (action === 'up' || action === 'down') {
      const before = S.scroll;
      S.scroll += action === 'down' ? SCROLL_STEP : -SCROLL_STEP;
      renderScroll();
      if (S.scroll !== before) {
        log('focus_moved', { screen: 'game', from: `text@${Math.round(before)}`, to: `text@${Math.round(S.scroll)}`, action });
        animate('scroll', 220);
      }
    } else if (action === 'left' || action === 'back') {
      S.pageText = false;
      log('focus_moved', { screen: 'game', from: 'text', to: acts[S.pageIdx] && acts[S.pageIdx][1], action });
      animate('focus', 150);
      renderGame();
    }
    return;
  }
  if (action === 'up' || action === 'down') {
    const j = S.pageIdx + (action === 'down' ? 1 : -1);
    if (j >= 0 && j < acts.length) {
      log('focus_moved', { screen: 'game', from: acts[S.pageIdx][1], to: acts[j][1], action });
      S.pageIdx = j;
      animate('focus', 150);
      renderGame();
    }
  } else if (action === 'right') {
    S.pageText = true;
    log('focus_moved', { screen: 'game', from: acts[S.pageIdx] && acts[S.pageIdx][1], to: 'text', action });
    animate('focus', 150);
    renderGame();
  } else if (action === 'back') {
    closeGame();
  } else if (action === 'confirm' && acts[S.pageIdx]) {
    gameAction(acts[S.pageIdx][1]);
  }
}

function closeGame() {
  S.page = null;
  S.pageRec = null;
  setScreen('library');
}

function gameAction(cmd) {
  const it = S.page;
  if (cmd === 'back') return closeGame();
  if (cmd === 'play') {
    if (it.kind === 'cart') {
      log('launch_press', { cart: it.id });
      send('launch', { cart: it.id });
    } else {
      log('play_press', { id: it.id, anyway: S.blocked.has(it.id) });
      if (S.blocked.has(it.id)) {
        S.blocked.delete(it.id);
        send('reset_failures', { game: it.id });
      }
      send('launch', { game: it.id });
    }
  } else if (cmd === 'download' || cmd === 'cancel_download') {
    log(cmd === 'download' ? 'download_press' : 'cancel_press', { id: it.id });
    if (cmd === 'download') delete S.downloads[it.id];
    sendGameCmd(cmd, it.id);
  }
}

function sendGameCmd(cmd, id) {
  send(cmd, { id });
  (S.pending[cmd] = S.pending[cmd] || []).push(id);
}

function replied(cmd) {
  const q = S.pending[cmd];
  return q && q.length ? q.shift() : null;
}

// ── add a game: the URL keyboard ──
let monoW = 26.5;

function openAdd() {
  S.kb = new OSK.Keyboard(S.addDraft || OSK.PREFILL);
  S.addRestored = Boolean(S.addDraft);
  S.kbStart = 0;
  S.addError = null;
  S.addPending = null;
  S.addOpened = performance.now();
  S.libHeader = false;
  setScreen('add');
  buildKeys();
  renderAdd();
  log('add_open', { draft: S.addRestored });
}

function closeAdd() {
  if (S.kb) S.addDraft = S.kb.text !== OSK.PREFILL ? S.kb.text : null;
  S.kb = null;
  setScreen('library');
}

function buildKeys() {
  const box = $('keys');
  if (box.querySelector('.key')) return;
  const gap = 14;
  const unit = (1728 - (OSK.COLS - 1) * gap) / OSK.COLS;
  const kh = (586 - (OSK.LAYOUT.length - 1) * gap) / OSK.LAYOUT.length;
  OSK.LAYOUT.forEach((row, r) => {
    for (const k of row) {
      const d = el('div', 'key');
      d.style.left = `${k.col * (unit + gap)}px`;
      d.style.top = `${r * (kh + gap)}px`;
      d.style.width = `${k.span * unit + (k.span - 1) * gap}px`;
      d.style.height = `${kh}px`;
      if (k.action === OSK.DONE) d.classList.add('done');
      k.el = d;
      box.append(d);
    }
  });
  const ctx = document.createElement('canvas').getContext('2d');
  ctx.font = '44px "DejaVu Sans Mono", monospace';
  monoW = ctx.measureText('0').width || monoW;
}

function renderAdd() {
  const kb = S.kb;
  if (!kb) return;
  const focus = kb.focused();
  for (const row of OSK.LAYOUT) {
    for (const k of row) {
      const cap = k.caption(kb.shift);
      if (k.el.textContent !== cap) k.el.textContent = cap;
      k.el.classList.toggle('small', cap.length > 1);
      k.el.classList.toggle('focused', k === focus);
      k.el.classList.toggle('shift-on', k.action === OSK.SHIFT && kb.shift);
    }
  }
  const ring = $('kring');
  ring.classList.toggle('off', !focus);
  if (focus) {
    const d = focus.el;
    ring.style.width = `${d.offsetWidth + 16}px`;
    ring.style.height = `${d.offsetHeight + 16}px`;
    ring.style.transform = `translate3d(${d.offsetLeft - 8}px, ${d.offsetTop - 8}px, 0)`;
  }
  $('field').classList.toggle('focused', !focus);
  // The field, scrolled so the caret is always in sight.
  const avail = Math.floor((1728 - 80 - 6) / monoW);
  const [start, end] = OSK.view(kb.text.length, kb.cursor, avail, S.kbStart);
  S.kbStart = start;
  $('field-a').textContent = kb.text.slice(start, kb.cursor);
  $('field-b').textContent = kb.text.slice(kb.cursor, end);
  $('field-more-l').classList.toggle('on', start > 0);
  $('field-more-r').classList.toggle('on', end < kb.text.length);
  const status = $('add-status');
  let tone = '', text = '';
  if (S.addPending) [tone, text] = ['busy', 'Adding...'];
  else if (S.addError) [tone, text] = ['bad', S.addError];
  else if (kb.shift) [tone, text] = ['accent', 'Shift is on: letters are capitals.'];
  else if (S.addRestored && !(kb.inputs || kb.typed || kb.pasted)) text = 'This is what you typed last time. Clear starts over.';
  status.className = tone;
  status.textContent = text;
}

function keyName(kb) {
  const k = kb.focused();
  return k ? k.label : 'field';
}

function pressAdd(action) {
  const kb = S.kb;
  if (action === 'back') {
    log('add_cancel', { took_s: Math.round(performance.now() - S.addOpened) / 1000, kept: kb.text !== OSK.PREFILL });
    closeAdd();
    return;
  }
  if (S.addPending) return;
  const before = kb.text;
  const moves = { up: [0, -1], down: [0, 1], left: [-1, 0], right: [1, 0] };
  if (moves[action]) {
    const from = keyName(kb);
    kb.move(...moves[action]);
    const to = keyName(kb);
    if (to !== from) {
      log('focus_moved', { screen: 'add', from, to, action });
      animate('focus', 150);
    }
  } else if (action === 'confirm') {
    if (kb.press() === 'submit') return submitAdd();
  } else if (action === 'start') {
    return submitAdd();
  } else if (action === 'x') kb.backspace();
  else if (action === 'delete') kb.delete();
  else if (action === 'y') kb.toggleShift();
  else if (action === 'lb' || action === 'rb') kb.caret(action === 'lb' ? -1 : 1);
  if (kb.text !== before) S.addError = null;
  renderAdd();
}

function typeText(text, paste) {
  if (S.screen !== 'add' || !S.kb || S.addPending || S.state !== 'idle') return;
  const n = S.kb.typeText(text, paste);
  if (paste) {
    log('paste', { chars: n });
    if (!n) S.addError = "There's nothing to paste.";
  }
  if (n) {
    S.kb.focusField();
    S.addError = null;
  }
  renderAdd();
}

function submitAdd() {
  const kb = S.kb;
  if (!kb.ready()) {
    S.addError = "Type the game's address first.";
    renderAdd();
    return;
  }
  const url = (S.addUrl = kb.value());
  log('add_submit', { url, took_s: Math.round(performance.now() - S.addOpened) / 1000,
                      inputs: kb.inputs, typed: kb.typed, pasted: kb.pasted });
  send('add', { url });
  S.addPending = performance.now();
  later(() => {
    if (S.addPending) {
      S.addPending = null;
      S.addError = "The console didn't answer. Try again.";
      renderAdd();
    }
  }, ADD_TIMEOUT_MS);
  renderAdd();
}

function onAdd(msg) {
  const pending = S.addPending;
  S.addPending = null;
  if (!msg.ok) {
    log('add_refused', { error: msg.error, reason: msg.reason, detail: msg.detail });
    S.addError = msg.reason === 'bad_scheme' ? 'Only addresses that start with https:// or http:// work.'
      : "That address didn't work. Check it and try again.";
    renderAdd();
    return;
  }
  log('add_reply', { id: msg.id, duplicate: Boolean(msg.duplicate) });
  if (S.addDraft && S.addDraft.trim() === S.addUrl) S.addDraft = null;
  if (S.screen !== 'add' || !msg.id || !pending) return;
  S.kb = null;
  S.addDraft = null;
  send('library');
  // The record arrives with the library reply; open its page then.
  S.openWhenListed = msg.id;
  setScreen('library');
  if (msg.duplicate) toast('That game is already in your library.');
  else if (msg.started === false) toast('Added. Choose Download to get it.');
}

// ── Home menu ──
const MENU = [['Resume', 'resume'], ['Quit to library', 'quit'], ['Force quit', 'force_quit']];

function renderHome() {
  let title = S.cart || 'The game';
  const g = S.games.find((x) => x.id === S.game);
  if (g) title = displayName(g);
  else if (S.cart) title = S.cart.replace(/\.wasc$/i, '');
  $('home-title').textContent = title;
  const box = $('home-items');
  if (!box.querySelector('.hitem')) for (const [label] of MENU) box.append(el('div', 'hitem', label));
  box.querySelectorAll('.hitem').forEach((h, j) => h.classList.toggle('focused', j === S.menuIdx));
  $('hring').style.transform = `translate3d(0, ${S.menuIdx * 80}px, 0)`;
}

function pressHome(action) {
  if (action === 'up' || action === 'down') {
    const j = (S.menuIdx + (action === 'down' ? 1 : -1) + MENU.length) % MENU.length;
    log('focus_moved', { screen: 'home', from: MENU[S.menuIdx][1], to: MENU[j][1], action });
    S.menuIdx = j;
    animate('focus', 150);
    renderHome();
  } else if (action === 'back') {
    log('resume_press', { source: 'back' });
    send('resume');
  } else if (action === 'confirm') {
    const cmd = MENU[S.menuIdx][1];
    if (cmd === 'resume') log('resume_press', { source: 'confirm' });
    send(cmd);
  }
}

// ── screens and state ──
function setScreen(name) {
  if (S.screen !== name) {
    S.screen = name;
    log('screen', { screen: name, id: name === 'game' && S.page ? S.page.id : null });
  }
  document.body.dataset.screen = name;
  if (name === 'library') renderLibrary();
  if (attractOn()) meterStart();
}

function setState(st, msg, fromStatus) {
  S.state = st;
  S.game = msg.game || null;
  S.cart = msg.cart || null;
  S.menuIdx = 0;
  const body = document.body;
  body.classList.toggle('frozen', isFrozen());
  body.classList.toggle('launching', st === 'launching');
  body.classList.toggle('paused', st === 'paused');
  body.classList.toggle('idle', st === 'idle');
  if (isFrozen()) {
    freeze();
    S.pendingPaint = null;
    if (st === 'launching') {
      const g = S.games.find((x) => x.id === S.game);
      $('launching').textContent = `Starting ${g ? displayName(g) : (S.cart || 'the game').replace(/\.wasc$/i, '')}...`;
    }
    return;
  }
  for (const text of afterGame.splice(0)) toast(text);
  if (st === 'paused') {
    renderHome();
    animate('dim', 280);
    // Restart the fade every time Home opens.
    const dim = $('dim');
    dim.style.animation = 'none';
    void dim.offsetWidth;
    dim.style.animation = '';
  } else {
    setScreen(S.screen);
  }
  if (!fromStatus) {
    S.pendingPaint = st;
    paintLog();
  }
  meterStart();
}

// "painted": two rAFs after the state change, so the frame with it has been
// handed to the compositor. That's the stand-in's convention (after flip()).
// It isn't the moment it reaches the screen: in the sim, labwc's
// presentation feedback for that frame came 15-35 ms later, and
// tools/presented.py gets the real time from a WAYLAND_DEBUG log.
let paintToken = 0;
function paintLog() {
  const token = ++paintToken;
  requestAnimationFrame(() => requestAnimationFrame(() => {
    if (token !== paintToken || !S.pendingPaint) return;
    log('painted', { state: S.pendingPaint });
    S.pendingPaint = null;
  }));
}

// The window was shown (at start, and on every Home): log its first frame.
let firstPaint = true;
function shownLog() {
  requestAnimationFrame(() => requestAnimationFrame(() => {
    log(firstPaint ? 'first_paint' : 'visible_painted', { state: S.state, screen: S.screen });
    firstPaint = false;
  }));
  if (!isFrozen()) meterStart();
}

// ── supervisor messages ──
function titleOf(msg) {
  const g = S.games.find((x) => x.id === (msg.game || msg.id));
  return g ? displayName(g) : (msg.cart || 'The game').replace(/\.wasc$/i, '');
}

function refreshLibrary() {
  if (S.hasLibrary === false) return;
  send('library');
  if (S.hasLibrary) send('storage');
}

function onSup(msg) {
  const ev = msg.event, rt = msg.reply_to;
  if (ev === 'connected') {
    S.sup = true;
    S.hasLibrary = null;
    send('list');
    send('status');
    refreshLibrary();
  } else if (ev === 'disconnected') {
    S.sup = false;
    if (S.addPending) S.addError = 'Lost touch with the console. Try again in a moment.';
    S.addPending = null;
    S.pending = {};
    S.downloads = {};
  } else if (ev === 'state') {
    setState(msg.state, msg, false);
  } else if (ev === 'pad_lost') {
    notify(`${msg.slot !== undefined && msg.slot !== null ? `Player ${msg.slot + 1}'s controller` : 'A controller'} disconnected. Reconnect it, then Resume.`);
  } else if (ev === 'terminated' || ev === 'rejected') {
    const reason = msg.reason;
    if (reason === 'repeated_failures' && msg.game) {
      S.blocked.add(msg.game);
      notify(`${titleOf(msg)} keeps failing, so it wasn't started. Choose Play anyway to try again.`);
    } else if (reason && !['quit', 'exited'].includes(reason)) {
      // A game that ended: the state goes idle right after this.
      notify(`${titleOf(msg)} ${REASONS[reason] || reason}.`);
    }
    send('list');
    refreshLibrary();
  } else if (ev === 'download') {
    onDownload(msg);
  } else if (ev === 'library_changed') {
    refreshLibrary();
  } else if (rt === 'list' && msg.ok) {
    S.carts = Array.isArray(msg.carts) ? msg.carts : [];
  } else if (rt === 'status' && msg.ok) {
    if (msg.state !== S.state) setState(msg.state, msg, true);
  } else if (rt === 'library') {
    onLibrary(msg);
  } else if (rt === 'game') {
    onGame(msg);
  } else if (rt === 'add') {
    onAdd(msg);
  } else if (rt === 'storage') {
    if (msg.ok) S.storage = msg;
  } else if (rt === 'download' || rt === 'cancel_download') {
    const id = replied(rt);
    if (!msg.ok) toast(msg.error === 'busy' ? 'Another game is downloading. Wait for it to finish.' : (msg.detail || "That didn't work. Try again."));
    else if (id) refreshLibrary();
  } else if (rt === 'launch' && !msg.ok) {
    log('launch_refused', { reason: msg.reason, detail: msg.detail });
    if (!msg.reason) toast(msg.detail || msg.error || "The game didn't start.");
  } else if (rt && !msg.ok && !['home', 'resume', 'status', 'mark'].includes(rt)) {
    toast(msg.detail || msg.error || "That didn't work.");
  }
  render();
}

function onLibrary(msg) {
  if (!msg.ok) {
    if (String(msg.error).includes('unknown command')) {
      if (S.hasLibrary !== false) log('library_unsupported');
      S.hasLibrary = false;
    }
    return;
  }
  const first = !S.hasLibrary;
  S.hasLibrary = true;
  if (first) send('storage');
  const games = msg.games || msg.library || [];
  S.games = sortGames(games.filter((g) => g && typeof g === 'object' && g.id));
  for (const g of S.games) {
    const dl = g.download;
    if (dl && ACTIVE_DL.includes(dl.state) && !(S.downloads[g.id] && ACTIVE_DL.includes(S.downloads[g.id].state))) {
      S.downloads[g.id] = { id: g.id, ...dl };
    } else if (g.state && g.state !== 'downloading' && S.downloads[g.id] && ACTIVE_DL.includes(S.downloads[g.id].state)) {
      delete S.downloads[g.id];
    }
  }
  if (S.openWhenListed) {
    const id = S.openWhenListed;
    S.openWhenListed = null;
    const it = buildItems().find((x) => x.kind === 'game' && x.id === id);
    if (it && S.screen === 'library' && S.state === 'idle') {
      S.items = buildItems();
      openGame(it);
    }
  }
}

function onGame(msg) {
  const asked = replied('game');
  if (!msg.ok) return;
  const rec = msg.game && typeof msg.game === 'object' ? msg.game : msg;
  const id = rec.id || asked;
  if (S.page && S.page.kind === 'game' && S.page.id === id) {
    S.pageRec = rec;
    fillText(); // the full record knows the version
  }
}

function onDownload(msg) {
  const prev = S.downloads[msg.id];
  S.downloads[msg.id] = msg;
  const st = msg.state;
  if (['installed', 'failed', 'cancelled', 'interrupted'].includes(st) && (!prev || prev.state !== st)) {
    refreshLibrary();
    if (!(S.screen === 'game' && S.page && S.page.id === msg.id)) {
      if (st === 'installed') toast(`${titleOf(msg)} is ready to play.`);
      else if (st !== 'cancelled') toast(`${titleOf(msg)} didn't download.`);
    }
  }
}

// ── couchmix-input messages ──
function onInput(msg) {
  if (msg.event === 'pads') {
    const pads = Array.isArray(msg.pads) ? msg.pads : [];
    const keys = new Set(pads.map((p) => p.key));
    if (S.padKeys) {
      for (const p of pads) {
        if (!S.padKeys.has(p.key) && Number.isInteger(p.slot)) toast(`Player ${p.slot + 1} joined: ${p.name || 'Controller'}`);
      }
    }
    S.padKeys = keys;
    S.pads = pads;
    renderStatus();
  } else if (msg.event === 'disconnected') {
    S.pads = [];
    S.padKeys = null;
    renderStatus();
  } else if (msg.event === 'press' && msg.action && msg.action !== 'home') {
    press(msg.action, `pad${msg.slot}`);
  }
}

function press(action, source) {
  if (action === 'home') {
    // The keyboard's Home. Pads go through couchmix-input, which tells the
    // supervisor itself.
    log('home_press', { source, state: S.state });
    if (GAME_IN_FRONT.includes(S.state)) send('home');
    else if (S.state === 'paused') send('resume');
    return;
  }
  if (isFrozen()) return; // the game owns every other input
  if (S.state === 'paused') return pressHome(action);
  if (S.screen === 'game') return pressGame(action);
  if (S.screen === 'add') return pressAdd(action);
  return pressLibrary(action);
}

function render() {
  if (isFrozen()) return;
  renderStatus();
  if (S.state === 'paused') renderHome();
  if (S.screen === 'library') renderLibrary();
  else if (S.screen === 'game') renderGame();
  else if (S.screen === 'add') renderAdd();
}

// ── keyboard ──
// By key value, not code: a virtual keyboard (wtype, a remote) brings its own
// keymap, so its codes say nothing about which key it meant.
const KEYS = {
  ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right', Enter: 'confirm',
  Escape: 'back', BrowserBack: 'back', GoBack: 'back', F1: 'home', Home: 'home',
  Backspace: 'x', Delete: 'delete', PageUp: 'lb', PageDown: 'rb', Select: 'confirm',
};

document.addEventListener('keydown', (e) => {
  const mods = e.ctrlKey || e.metaKey || e.altKey;
  if (S.screen === 'add' && S.kb && S.state === 'idle') {
    if (mods && e.key.toLowerCase() === 'v') return; // the paste event brings the text
    if (e.key === 'Home' || e.key === 'End') {
      e.key === 'Home' ? S.kb.caretHome() : S.kb.caretEnd();
      renderAdd();
      e.preventDefault();
      return;
    }
    if (!mods && e.key.length === 1) {
      typeText(e.key, false);
      e.preventDefault();
      return;
    }
  }
  const action = KEYS[e.key];
  if (action) {
    e.preventDefault();
    press(action, 'keyboard');
  }
});

document.addEventListener('paste', (e) => {
  typeText((e.clipboardData && e.clipboardData.getData('text')) || '', true);
  e.preventDefault();
});

// ── start ──
function fit() {
  document.documentElement.style.zoom = String(window.innerHeight / 1080);
}
window.addEventListener('resize', () => {
  fit();
  if (S.screen === 'add') renderAdd();
});
fit();
if (OPAQUE) document.body.classList.add('opaque');
document.body.dataset.screen = 'library';
renderLibrary();
bridge.listen((src, msg) => {
  if (src === 'sup') onSup(msg);
  else if (src === 'input') onInput(msg);
  else if (src === 'main' && msg.event === 'shown') shownLog();
  else if (src === 'main' && msg.event === 'hello') {
    S.sup = Boolean(msg.sup);
    if (msg.state) setState(msg.state, msg, true);
    renderStatus();
  }
});
meterStart();
