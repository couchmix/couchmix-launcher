import RFB from "/novnc/core/rfb.js";

const el = id => document.getElementById(id);
const status = el("status");
const endpoint = name => new URL("/ws/" + name, location.href).href.replace(/^http/, "ws");
el("overscan").onchange = e => { el("safe").hidden = !e.target.checked; };

const toolbar = el("toolbar");
let hideToolbar;
function showToolbar() {
    toolbar.classList.remove("quiet");
    clearTimeout(hideToolbar);
    hideToolbar = setTimeout(() => toolbar.classList.add("quiet"), 2500);
}
document.addEventListener("pointermove", showToolbar, {passive: true});
document.addEventListener("pointerdown", showToolbar, {passive: true});
showToolbar();

let rfb;
function connectDisplay() {
    rfb = new RFB(el("display"), endpoint("video"));
    rfb.scaleViewport = true;
    rfb.addEventListener("connect", () => {
        status.textContent = "";
        if (!toolbar.contains(document.activeElement)) rfb.focus();
    });
    rfb.addEventListener("disconnect", () => {
        status.textContent = "Display disconnected. Reconnecting…";
        setTimeout(connectDisplay, 1500);
    });
}
connectDisplay();

function connectBuildEvents() {
    const ws = new WebSocket(endpoint("dev"));
    const pill = el("build-state");
    const card = el("build-error");
    let hidePill;
    ws.onmessage = ({data}) => {
        const event = JSON.parse(data);
        clearTimeout(hidePill);
        pill.hidden = true;
        switch (event.state) {
            case "building":
                pill.textContent = "Building…";
                pill.hidden = false;
                break;
            case "reloaded":
                card.hidden = true;
                pill.textContent = typeof event.duration_s === "number"
                    ? `Reloaded in ${event.duration_s.toFixed(1)}s` : "Reloaded";
                pill.hidden = false;
                hidePill = setTimeout(() => { pill.hidden = true; }, 2400);
                break;
            case "build_error":
                el("error-location").textContent = [event.file, event.line].filter(Boolean).join(":");
                el("error-message").textContent = event.message || "Check the dev terminal for details.";
                el("error-snippet").textContent = event.snippet || "";
                card.hidden = false;
                break;
            default:
                card.hidden = true;
        }
    };
    ws.onclose = () => {
        clearTimeout(hidePill);
        pill.hidden = true;
        setTimeout(connectBuildEvents, 1500);
    };
}
el("dismiss-error").onclick = () => {
    el("build-error").hidden = true;
    rfb?.focus();
};
connectBuildEvents();

const names = ["a","b","x","y","lb","rb",null,null,"back","start","ls","rs","up","down","left","right","guide"];
const keyboardButtons = {
    ArrowUp:"up", KeyW:"up", ArrowDown:"down", KeyS:"down", ArrowLeft:"left", KeyA:"left",
    ArrowRight:"right", KeyD:"right", KeyZ:"a", Space:"a", KeyX:"b", KeyC:"x", KeyV:"y",
    Enter:"start", Escape:"guide",
};
const neutralAxes = [0,0,0,0,0,0];
const keyboardPad = Symbol("keyboard");
const disconnected = new Set();
let keyboardEnabled = false;
function updatePadToggle() {
    el("pad-toggle").textContent = disconnected.has(Number(el("pad-slot").value)) ? "Reconnect" : "Disconnect";
}
el("pad-slot").onchange = updatePadToggle;
el("pad-toggle").onclick = () => {
    const slot = Number(el("pad-slot").value);
    if (disconnected.has(slot)) disconnected.delete(slot);
    else disconnected.add(slot);
    updatePadToggle();
};

function connectPads() {
    const ws = new WebSocket(endpoint("pads"));
    const states = new Map();
    const heldKeys = new Set();
    let frame;
    let padPressed = false;
    function slotFor(device) {
        if (!states.has(device)) {
            const used = new Set(Array.from(states.values(), state => state.slot));
            const slot = [1,2,3,4].find(n => !used.has(n));
            if (!slot) return null;
            states.set(device, {slot, report:null});
        }
        return states.get(device);
    }
    function sendState(device, buttons, axes) {
        if (ws.readyState !== WebSocket.OPEN) return;
        const state = slotFor(device);
        if (!state) return;
        if (disconnected.has(state.slot)) {
            if (state.report) ws.send(JSON.stringify({op:"disconnect", pad:state.slot}));
            state.report = null;
            return;
        }
        const report = JSON.stringify({op:"state", pad:state.slot, buttons, axes});
        if (state.report !== report && ws.bufferedAmount < 16384) {
            ws.send(report);
            state.report = report;
        }
    }
    function remove(device) {
        const state = states.get(device);
        if (state?.report && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({op:"disconnect", pad:state.slot}));
        states.delete(device);
    }
    function reportKeyboard() {
        if (keyboardEnabled && ws.readyState === WebSocket.OPEN) {
            sendState(keyboardPad, [...new Set(Array.from(heldKeys, code => keyboardButtons[code]))], neutralAxes);
        }
    }
    function releaseKeyboard() {
        heldKeys.clear();
        reportKeyboard();
    }
    function keyboardInput(event) {
        if (!keyboardEnabled || !keyboardButtons[event.code]) return;
        if (event.type === "keydown") {
            if (event.metaKey || event.altKey || event.ctrlKey || event.isComposing ||
                    !(el("display").contains(event.target) || event.target === document.body)) return;
            heldKeys.add(event.code);
        } else if (!heldKeys.delete(event.code)) return;
        // Intercept mapped keys before noVNC sends them to the guest a second time.
        event.preventDefault();
        event.stopImmediatePropagation();
        reportKeyboard();
    }
    el("keyboard").onclick = () => {
        if (!keyboardEnabled && !slotFor(keyboardPad)) {
            status.textContent = "Unplug a controller to make room for the keyboard pad.";
            return;
        }
        keyboardEnabled = !keyboardEnabled;
        el("keyboard").setAttribute("aria-pressed", String(keyboardEnabled));
        heldKeys.clear();
        if (!keyboardEnabled) remove(keyboardPad);
        else reportKeyboard();
        status.textContent = "";
        rfb?.focus();
    };
    function neutralizeHiddenPads() {
        if (!document.hidden || ws.readyState !== WebSocket.OPEN) return;
        heldKeys.clear();
        for (const state of states.values()) {
            if (!state.report) continue;
            const neutral = JSON.stringify({op:"state", pad:state.slot, buttons:[], axes:neutralAxes});
            if (state.report !== neutral) ws.send(neutral);
            state.report = neutral;
        }
    }
    function scan() {
        frame = requestAnimationFrame(scan);
        if (document.hidden) return;
        let unmapped = 0, pressed = false;
        const pads = Array.from(navigator.getGamepads?.() || []).filter(Boolean);
        // Free departed slots before assigning new devices in the same frame.
        for (const device of states.keys()) {
            if (device !== keyboardPad && !pads.some(gp => gp.index === device && gp.mapping === "standard")) remove(device);
        }
        reportKeyboard();
        for (const gp of pads) {
            pressed ||= gp.buttons.some(button => button?.pressed);
            if (gp.mapping !== "standard") {
                unmapped++;
                continue;
            }
            const buttons = names.filter((n,i) => n && gp.buttons[i]?.pressed);
            const axes = [0,1,2,3].map(i => Math.round(Math.max(-1, Math.min(1, gp.axes[i] || 0)) * 32767));
            for (const i of [6,7]) axes.push(Math.round(Math.max(0, Math.min(1, gp.buttons[i]?.value || 0)) * 32767));
            sendState(gp.index, buttons, axes);
        }
        if (pressed && !padPressed) unlockAudio();
        padPressed = pressed;
        const connected = Array.from(states.values()).filter(state => state.report).length;
        let label = "Connected gamepads: " + connected;
        if (states.get(keyboardPad)?.report) label += " · Keyboard on pad " + states.get(keyboardPad).slot;
        if (unmapped) label += " · Unsupported controller mapping (" + unmapped + ")";
        if (el("pads").textContent !== label) el("pads").textContent = label;
    }
    ws.onopen = () => {
        document.addEventListener("visibilitychange", neutralizeHiddenPads);
        window.addEventListener("blur", releaseKeyboard);
        el("display").addEventListener("focusout", releaseKeyboard);
        window.addEventListener("keydown", keyboardInput, true);
        window.addEventListener("keyup", keyboardInput, true);
        frame = requestAnimationFrame(scan);
    };
    ws.onmessage = e => { status.textContent = JSON.parse(e.data).error; };
    ws.onclose = () => {
        cancelAnimationFrame(frame);
        document.removeEventListener("visibilitychange", neutralizeHiddenPads);
        window.removeEventListener("blur", releaseKeyboard);
        el("display").removeEventListener("focusout", releaseKeyboard);
        window.removeEventListener("keydown", keyboardInput, true);
        window.removeEventListener("keyup", keyboardInput, true);
        setTimeout(connectPads,1500);
    };
}
connectPads();

async function control(name, params = {}) {
    try {
        const response = await fetch("/api/" + name, {
            method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(params)
        });
        if (!response.ok) {
            const problem = await response.json().catch(() => ({}));
            throw new Error(problem.error || response.statusText);
        }
        status.textContent = "";
    } catch (err) {
        status.textContent = err.message;
    }
}
el("home").onclick = () => control("home");
el("reset").onclick = () => control("reset-save");
el("resolution").onchange = e => control("display", {mode:e.target.value});

const screenshot = el("screenshot");
screenshot.onclick = async () => {
    screenshot.disabled = true;
    try {
        const response = await fetch("/api/screenshot", {cache:"no-store"});
        if (!response.ok) {
            const problem = await response.json().catch(() => ({}));
            throw new Error(problem.error || response.statusText);
        }
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a");
        link.href = url;
        link.download = "couchmix.png";
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        status.textContent = "";
    } catch (err) {
        status.textContent = err.message;
    } finally {
        screenshot.disabled = false;
    }
};

const pushTV = el("push-tv");
function showTVPush(state) {
    pushTV.hidden = state === "offline";
    pushTV.disabled = state === "pushing";
    el("push-result").textContent = {pushing:"Pushing…", pushed:"Pushed", failed:"Push failed. Check the dev terminal."}[state] || "";
}
pushTV.onclick = async () => {
    showTVPush("pushing");
    try {
        const r = await fetch("/api/push-tv", {method:"POST"});
        showTVPush(r.ok ? (await r.json()).state : "failed");
    } catch {
        showTVPush("offline");
    }
};

let fetchingStats = false;
async function refreshStats() {
    if (fetchingStats || document.hidden || !el("hud").open) return;
    fetchingStats = true;
    try {
        const tv = await fetch("/api/push-tv", {cache:"no-store"});
        showTVPush(tv.ok ? (await tv.json()).state : "offline");
    } catch {
        showTVPush("offline");
    }
    try {
        const response = await fetch("/api/stats", {cache:"no-store"});
        if (!response.ok) throw new Error();
        const s = await response.json();
        const fields = [s.state];
        if (s.fps != null) fields.push(s.fps.toFixed(1) + " FPS");
        if (s.p99_ms != null) fields.push(s.p99_ms.toFixed(1) + " ms p99");
        if (s.memory?.current != null) fields.push(Math.round(s.memory.current / 1048576) + " MiB");
        if (s.screen?.mode) {
            fields.push(s.screen.mode);
            const modes = {"3840x2160":"4k", "1920x1080":"1080p"};
            el("resolution").value = modes[s.screen.mode] || "";
        }
        el("metrics").textContent = fields.filter(Boolean).join(" · ");
    } catch {
        el("metrics").textContent = "Game statistics unavailable";
    } finally {
        fetchingStats = false;
    }
}
el("hud").ontoggle = refreshStats;
setInterval(refreshStats, 1000);

let audioSession;
async function stopAudio(session) {
    if (!session || session !== audioSession) return;
    audioSession = null;
    clearTimeout(session.retry);
    session.ws?.close();
    el("audio").setAttribute("aria-pressed", "false");
    el("audio").textContent = "Enable audio";
    await session.ctx.close().catch(() => {});
}
function connectAudio(session) {
    if (session !== audioSession) return;
    const ws = new WebSocket(endpoint("audio"));
    session.ws = ws;
    ws.binaryType = "arraybuffer";
    el("audio").setAttribute("aria-pressed", "true");
    el("audio").textContent = "Mute audio";
    ws.onopen = () => {
        if (audioSession === session) session.next = 0;
    };
    ws.onmessage = ({data}) => {
        if (audioSession !== session || !data.byteLength || data.byteLength % 4) return;
        const ctx = session.ctx;
        if (session.next - ctx.currentTime > .15) return;
        const frames = data.byteLength / 4;
        const pcm = new DataView(data);
        const buffer = ctx.createBuffer(2, frames, 48000);
        for (let ch = 0; ch < 2; ch++) {
            const out = buffer.getChannelData(ch);
            for (let i = 0; i < frames; i++) out[i] = pcm.getInt16(i * 4 + ch * 2, true) / 32768;
        }
        const source = ctx.createBufferSource();
        source.buffer = buffer;
        source.connect(ctx.destination);
        if (session.next < ctx.currentTime) session.next = ctx.currentTime + .025;
        source.start(session.next);
        session.next += buffer.duration;
    };
    ws.onclose = () => {
        if (session !== audioSession) return;
        el("audio").textContent = "Reconnecting audio…";
        session.retry = setTimeout(() => connectAudio(session), 1000);
    };
}

let muted = false;
function unlockAudio() {
    if (muted || audioSession?.ctx.state === "running") return;
    let session = audioSession;
    try {
        if (!session) {
            session = {ctx:new AudioContext({latencyHint:"interactive"}), next:0};
            audioSession = session;
        }
        // Some browsers leave resume() pending after a gamepad press. Retry
        // on the next trusted DOM gesture, using the same AudioContext.
        session.ctx.resume().then(() => {
            if (session === audioSession && !session.ws && session.ctx.state === "running") {
                connectAudio(session);
            }
        }).catch(() => {
            if (session === audioSession && !session.ws) stopAudio(session);
        });
    } catch (err) {
        status.textContent = err.message;
    }
}
function gestureAudio(event) {
    if (!event.target.closest?.("#audio")) unlockAudio();
}
window.addEventListener("click", gestureAudio, true);
window.addEventListener("keydown", gestureAudio, true);
el("audio").onclick = () => {
    if (el("audio").getAttribute("aria-pressed") === "true") {
        muted = true;
        stopAudio(audioSession);
    } else {
        muted = false;
        unlockAudio();
    }
};
