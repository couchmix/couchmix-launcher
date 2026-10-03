'use strict';
/*
 * Milestone 004, slice C: the launcher as an Electron app.
 *
 *   electron spike/proto/c/app [--results DIR] [--socket PATH] [--input-socket PATH]
 *            [--windowed WxH] [--opaque] [--no-meter]
 *
 * This main process owns the window and the two sockets: the supervisor's
 * (couchmix.sock) and couchmix-input's (couchmix-input.sock). It relays
 * every message from either to the page, and the page's commands back, as
 * JSON lines. The page (index.html, ui.js) is sandboxed with context
 * isolation and sees only the bridge in preload.js.
 *
 * While a game is in front the launcher must draw nothing, and labwc never
 * tells a client it's covered, so this process follows the supervisor's
 * state itself: at "launching" the page stops every animation, rAF loop and
 * timer; at "running" the window is hidden (unmapped); at "paused" or
 * "idle" it's shown again and the page draws the Home menu or the library.
 * A CDP lifecycle freeze can't be undone in Electron, so it isn't used.
 *
 * The window is transparent, so the Home menu sits over the paused game's
 * last frame with a dim that fades in; --opaque draws the library under it
 * instead.
 *
 * Log: <results>/launcher.jsonl, the stand-in launcher's format, with "t" on
 * CLOCK_MONOTONIC (libuv's hrtime), the clock the supervisor and bench use.
 * The page's records (painted, focus_moved, frames, ...) are stamped here
 * when they arrive.
 */

const { app, BrowserWindow, ipcMain, screen, session } = require('electron');
const fs = require('fs');
const net = require('net');
const os = require('os');
const path = require('path');

const APP_ID = 'couchmix-launcher';
const GAME_IN_FRONT = ['launching', 'running'];

function mono() {
  return Number(process.hrtime.bigint()) / 1e9;
}

function parseArgs(argv) {
  const rt = process.env.XDG_RUNTIME_DIR || '/tmp';
  const o = {
    results: path.join(os.homedir(), 'couchmix', 'results'),
    socket: path.join(rt, 'couchmix.sock'),
    inputSocket: path.join(rt, 'couchmix-input.sock'),
    windowed: null,
    opaque: false,
    meter: true,
  };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    const val = () => argv[++i];
    if (a === '--results') o.results = val();
    else if (a === '--socket') o.socket = val();
    else if (a === '--input-socket') o.inputSocket = val();
    else if (a === '--windowed') o.windowed = val();
    else if (a === '--opaque') o.opaque = true;
    else if (a === '--no-meter') o.meter = false;
  }
  return o;
}

const opts = parseArgs(process.argv.slice(1));
fs.mkdirSync(opts.results, { recursive: true });
const logFd = fs.openSync(path.join(opts.results, 'launcher.jsonl'), 'a');

function log(kind, fields = {}, t = mono()) {
  const rec = { t, kind, ...fields };
  rec.t = t;
  rec.kind = kind;
  try {
    fs.writeSync(logFd, JSON.stringify(rec) + '\n');
  } catch (e) {
    // A full disk mustn't take the launcher down.
  }
}

// Seconds since this process was exec'd, from its start time in
// /proc/self/stat (clock ticks since boot) and /proc/uptime: Electron's own
// startup happens before this script runs.
function sinceExec() {
  try {
    const stat = fs.readFileSync('/proc/self/stat', 'utf8');
    const start = Number(stat.slice(stat.lastIndexOf(')') + 2).split(' ')[19]) / 100;
    const up = Number(fs.readFileSync('/proc/uptime', 'utf8').split(' ')[0]);
    return Math.round((up - start) * 100) / 100;
  } catch (e) {
    return null;
  }
}

log('launcher_start', { stack: 'electron', electron: process.versions.electron,
                        chrome: process.versions.chrome, pid: process.pid, since_exec_s: sinceExec(),
                        opaque: opts.opaque, meter: opts.meter });

// ── Chromium switches, before the app is ready ──
// Raspberry Pi's chromium wrapper always adds --use-angle=gles; upstream
// Electron doesn't. The Ozone platform is also on the unit's command line,
// which is read earlier than this.
app.commandLine.appendSwitch('use-angle', 'gles');
app.commandLine.appendSwitch('ozone-platform', 'wayland');
app.commandLine.appendSwitch('disable-background-networking');
app.commandLine.appendSwitch('disable-component-update');
app.commandLine.appendSwitch('class', APP_ID);
// The Wayland app_id comes from the desktop file's name.
app.setDesktopName(APP_ID + '.desktop');
app.setName(APP_ID);
// Off the SD card's hot path, but kept across restarts (the GPU shader cache
// helps the next start).
app.setPath('userData', path.join(process.env.XDG_CACHE_HOME || path.join(os.homedir(), '.cache'),
                                  'couchmix-launcher-c'));

// ── JSON-lines sockets, reconnecting forever ──
class Line {
  constructor(name, file, onMsg) {
    this.name = name;
    this.file = file;
    this.onMsg = onMsg;
    this.sock = null;
    this.up = false;
    this.connect();
  }

  connect() {
    const s = net.createConnection(this.file);
    let buf = '';
    s.setEncoding('utf8');
    s.on('connect', () => {
      this.sock = s;
      this.up = true;
      this.onMsg({ event: 'connected', socket: true });
    });
    s.on('data', (data) => {
      buf += data;
      let i;
      while ((i = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, i);
        buf = buf.slice(i + 1);
        let msg;
        try {
          msg = JSON.parse(line);
        } catch (e) {
          continue;
        }
        if (msg && typeof msg === 'object' && !Array.isArray(msg)) this.onMsg(msg);
      }
    });
    s.on('error', () => {});
    s.on('close', () => {
      const was = this.up;
      this.sock = null;
      this.up = false;
      if (was) this.onMsg({ event: 'disconnected', socket: true });
      setTimeout(() => this.connect(), 500);
    });
  }

  send(msg) {
    if (!this.sock) return false;
    if (msg.t === undefined) msg.t = mono();
    this.sock.write(JSON.stringify(msg) + '\n');
    return true;
  }
}

let win = null;
let pageReady = false;
const toPage = []; // messages that came before the page could take them
let state = null; // the supervisor's
// The first show waits for the supervisor's state, so a launcher restarted
// under a running game doesn't flash over it; without a supervisor it shows
// after STATE_WAIT_MS anyway.
const STATE_WAIT_MS = 1000;
let waitedForState = false;
let shown = false;
let readyToShow = false;

function relay(src, msg) {
  if (pageReady && win && !win.isDestroyed()) win.webContents.send('msg', src, msg);
  else toPage.push([src, msg]);
}

function supMsg(msg) {
  if (msg.event === 'connected') sup.send({ cmd: 'status' });
  if (msg.event === 'state' || (msg.reply_to === 'status' && msg.ok && msg.state)) {
    // The page hears about the state first, so it has stopped (or has its
    // next screen ready) by the time the window goes or comes back.
    relay('sup', msg);
    applyState(msg.state);
    return;
  }
  relay('sup', msg);
}

function inputMsg(msg) {
  if (msg.event === 'press') {
    log('pad_button', { action: msg.action, slot: msg.slot, repeat: msg.repeat, focused: shown && win && win.isFocused() });
    if (msg.action === 'home') {
      // couchmix-input already asked the supervisor to pause or resume.
      log('home_press', { source: `pad${msg.slot}`, state, sent: msg.sent });
    }
  }
  if (msg.event === 'release') return; // nothing acts on one
  relay('input', msg);
}

const sup = new Line('sup', opts.socket, supMsg);
const input = new Line('input', opts.inputSocket, inputMsg);

function applyState(st) {
  const prev = state;
  state = st;
  if (st !== prev) log('state', { state: st });
  if (!win || win.isDestroyed()) return;
  if (st === 'running') {
    if (shown) {
      win.hide();
      shown = false;
      log('window_hidden', { state: st });
    }
  } else if (!GAME_IN_FRONT.includes(st)) {
    showWindow();
  }
}

function showWindow() {
  if (shown || !readyToShow || GAME_IN_FRONT.includes(state)) return;
  if (state === null && !waitedForState) return;
  // Fullscreen only now: a window made with fullscreen: true is mapped on
  // Wayland straight away, show: false or not.
  if (!opts.windowed && !win.isFullScreen()) win.setFullScreen(true);
  win.show();
  shown = true;
  log('window_shown', { state });
  relay('main', { event: 'shown' });
}

function createWindow() {
  const size = screen.getPrimaryDisplay().size;
  const [w, h] = opts.windowed ? opts.windowed.split('x').map(Number) : [size.width, size.height];
  win = new BrowserWindow({
    width: w,
    height: h,
    x: 0,
    y: 0,
    frame: false,
    show: false,
    transparent: !opts.opaque,
    backgroundColor: opts.opaque ? '#12141c' : '#00000000',
    autoHideMenuBar: true,
    title: 'Couchmix',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      spellcheck: false,
      backgroundThrottling: true,
    },
  });
  win.setMenu(null);
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  win.webContents.on('will-navigate', (e) => e.preventDefault());
  win.on('focus', () => log('focus_gained', { state }));
  win.on('blur', () => log('focus_lost', { state }));
  // Electron's ready-to-show doesn't always come for a window that has never
  // been mapped (it didn't after a kill -9 and restart), so the page saying
  // it has built its first screen counts too.
  win.once('ready-to-show', () => {
    log('ready_to_show', { state });
    pageCanShow();
  });
  win.webContents.on('did-finish-load', () => log('page_loaded'));
  win.webContents.on('render-process-gone', (_e, d) => {
    log('renderer_gone', { reason: d.reason, code: d.exitCode });
    app.exit(1); // systemd restarts the whole launcher
  });
  win.loadFile(path.join(__dirname, 'index.html'), {
    query: { opaque: opts.opaque ? '1' : '0', meter: opts.meter ? '1' : '0' },
  });
}

// ── the bridge ──
function pageCanShow() {
  readyToShow = true;
  showWindow();
}

ipcMain.on('ready', (e) => {
  if (!win || e.sender !== win.webContents) return;
  pageReady = true;
  setImmediate(pageCanShow);
  win.webContents.send('msg', 'main', { event: 'hello', sup: sup.up, input: input.up, state });
  for (const [src, msg] of toPage.splice(0)) win.webContents.send('msg', src, msg);
});

ipcMain.on('send', (e, to, msg) => {
  if (!win || e.sender !== win.webContents) return;
  if (!msg || typeof msg !== 'object' || typeof msg.cmd !== 'string') return;
  const line = to === 'sup' ? sup : to === 'input' ? input : null;
  const ok = line ? line.send(msg) : false;
  if (!ok) win.webContents.send('msg', 'main', { event: 'send_failed', to, cmd: msg.cmd });
});

ipcMain.on('log', (e, kind, fields) => {
  if (!win || e.sender !== win.webContents || typeof kind !== 'string') return;
  log(kind, fields && typeof fields === 'object' ? fields : {});
});

setTimeout(() => {
  waitedForState = true;
  if (win && !win.isDestroyed()) showWindow();
}, STATE_WAIT_MS);

app.whenReady().then(() => {
  session.defaultSession.setPermissionRequestHandler((_wc, _p, cb) => cb(false));
  createWindow();
  // Once the GPU process is up: is it V3D through ANGLE, or software?
  setTimeout(() => {
    app.getGPUInfo('basic').then((info) => {
      const aux = info.auxAttributes || {};
      log('gpu', { status: app.getGPUFeatureStatus(), gl_renderer: aux.glRenderer, gl_version: aux.glVersion,
                   gl_implementation: aux.glImplementationParts, display_type: aux.displayType });
    }).catch((e) => log('gpu', { status: app.getGPUFeatureStatus(), error: String(e) }));
  }, 2000);
});

app.on('child-process-gone', (_e, d) => log('child_gone', { type: d.type, reason: d.reason, code: d.exitCode }));
app.on('window-all-closed', () => app.quit());
process.on('SIGTERM', () => app.quit());
