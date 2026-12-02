import RFB from "/novnc/core/rfb.js";

const el = id => document.getElementById(id);
const status = el("status");
const endpoint = name => new URL("/ws/" + name, location.href).href.replace(/^http/, "ws");
el("overscan").onchange = e => { el("safe").hidden = !e.target.checked; };

function connectDisplay() {
    const rfb = new RFB(el("display"), endpoint("video"));
    rfb.scaleViewport = true;
    rfb.addEventListener("connect", () => { status.textContent = ""; });
    rfb.addEventListener("disconnect", () => {
        status.textContent = "Display disconnected. Reconnecting…";
        setTimeout(connectDisplay, 1500);
    });
}
connectDisplay();

const names = ["a","b","x","y","lb","rb",null,null,"back","start","ls","rs","up","down","left","right","guide"];
const disconnected = new Set();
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
    let frame;
    function neutralizeHiddenPads() {
        if (!document.hidden || ws.readyState !== WebSocket.OPEN) return;
        for (const state of states.values()) {
            if (!state.report) continue;
            const neutral = JSON.stringify({op:"state", pad:state.slot, buttons:[], axes:[0,0,0,0,0,0]});
            if (state.report !== neutral) ws.send(neutral);
            state.report = neutral;
        }
    }
    function scan() {
        if (document.hidden) {
            frame = requestAnimationFrame(scan);
            return;
        }
        const active = new Set();
        let unmapped = 0;
        for (const gp of Array.from(navigator.getGamepads?.() || [])) {
            if (!gp) continue;
            if (gp.mapping !== "standard") {
                unmapped++;
                continue;
            }
            let slot = states.get(gp.index)?.slot;
            if (!slot) {
                const used = new Set(Array.from(states.values(), p => p.slot));
                slot = [1,2,3,4].find(n => !used.has(n));
            }
            if (!slot) continue;
            active.add(gp.index);
            const buttons = names.filter((n,i) => n && gp.buttons[i]?.pressed);
            const axes = [0,1,2,3].map(i => Math.round(Math.max(-1, Math.min(1, gp.axes[i] || 0)) * 32767));
            for (const i of [6,7]) axes.push(Math.round(Math.max(0, Math.min(1, gp.buttons[i]?.value || 0)) * 32767));
            const report = JSON.stringify({op:"state",pad:slot,buttons,axes});
            if (disconnected.has(slot)) {
                if (states.get(gp.index)?.report) ws.send(JSON.stringify({op:"disconnect",pad:slot}));
                states.set(gp.index, {slot, report:null});
                continue;
            }
            if (ws.bufferedAmount < 16384 && states.get(gp.index)?.report !== report) {
                ws.send(report);
                states.set(gp.index,{slot,report});
            }
        }
        for (const [idx,p] of states) {
            if (!active.has(idx)) {
                ws.send(JSON.stringify({op:"disconnect",pad:p.slot}));
                states.delete(idx);
            }
        }
        el("pads").textContent = "Connected gamepads: " + Array.from(states.values()).filter(p => p.report).length;
        if (unmapped) el("pads").textContent += " · Unsupported controller mapping (" + unmapped + ")";
        frame = requestAnimationFrame(scan);
    }
    ws.onopen = () => {
        document.addEventListener("visibilitychange", neutralizeHiddenPads);
        frame = requestAnimationFrame(scan);
    };
    ws.onmessage = e => { status.textContent = JSON.parse(e.data).error; };
    ws.onclose = () => {
        cancelAnimationFrame(frame);
        document.removeEventListener("visibilitychange", neutralizeHiddenPads);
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
    await session.ctx.close();
}
function connectAudio(session) {
    if (session !== audioSession) return;
    const ws = new WebSocket(endpoint("audio"));
    session.ws = ws;
    ws.binaryType = "arraybuffer";
    ws.onopen = () => {
        if (audioSession !== session) return;
        session.next = 0;
        el("audio").setAttribute("aria-pressed", "true");
        el("audio").textContent = "Mute audio";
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

el("audio").onclick = async () => {
    if (audioSession) return stopAudio(audioSession);
    const session = {ctx:new AudioContext({latencyHint:"interactive"}), next:0};
    audioSession = session;
    try {
        await session.ctx.resume();
        connectAudio(session);
    } catch (err) {
        status.textContent = err.message;
        await stopAudio(session);
    }
};
