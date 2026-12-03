import RFB from "/novnc/core/rfb.js";
import {createInput} from "./input.js";

const el = id => document.getElementById(id);
const icons = {
    home: "M3 10.5 12 3l9 7.5M5.5 9v11h5v-6h3v6h5V9",
    reload: "M20 10a8 8 0 1 0-1.8 7.7M20 4v6h-6",
    reset: "M4 8h16M9 8V5h6v3M6 8l1 12h10l1-12M10 11v6m4-6v6",
    sound: "M3 9h4l5-4v14l-5-4H3zM15 8c3 2 3 6 0 8m3-11c5 4 5 10 0 14",
    pad: "M7.5 7h9A4.5 4.5 0 0 1 21 11.5v1.8a3.7 3.7 0 0 1-6.7 2.2L13.3 14h-2.6l-1 1.5A3.7 3.7 0 0 1 3 13.3v-1.8A4.5 4.5 0 0 1 7.5 7zM8 9.8v3.4M6.3 11.5h3.4M15.5 10.5h.01M17.5 12.5h.01",
    camera: "M3 8h4l2-3h6l2 3h4v11H3zM15.5 13a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0z",
    overscan: "M8 4H4v4m12-4h4v4M4 16v4h4m12-4v4h-4M8 8h8v8H8z",
    terminal: "M3 5h18v14H3zM6 9l3 3-3 3m6 0h4",
    expand: "M4 9V4h5m6 0h5v5M4 15v5h5m11-5v5h-5",
    sliders: "M4 8h4m4 0h8M4 16h9m4 0h3M8 5v6m8 2v6",
    close: "M6 6l12 12M18 6 6 18",
};
for (const button of document.querySelectorAll("[data-icon]")) {
    button.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="' + icons[button.dataset.icon] + '"/></svg>';
}

for (const [id, label] of [["home", "Home"], ["reload", "Reload"], ["logs", "Logs"]]) {
    const caption = document.createElement("span");
    caption.className = "caption";
    caption.textContent = label;
    el(id).append(caption);
}

const toolbar = el("toolbar");
let toolbarTimer;
function showToolbar() {
    toolbar.classList.remove("quiet");
    clearTimeout(toolbarTimer);
    toolbarTimer = setTimeout(() => toolbar.classList.add("quiet"), 2500);
}
document.addEventListener("pointermove", showToolbar, {passive: true});
document.addEventListener("pointerdown", showToolbar, {passive: true});
toolbar.addEventListener("focusin", showToolbar);
el("display").addEventListener("pointerdown", () => { el("hud").open = false; });
showToolbar();

// The CLI opens this tab with a browser-only key in the URL fragment.
const link = new URLSearchParams(location.hash.slice(1));
let access = link.get("access"), resume = null;
async function authorize() {
    if (link.has("launch")) {
        const response = await fetch("/api/login", {
            method: "POST", headers: {"X-Couchmix-Launch": link.get("launch")}, cache: "no-store",
        });
        if (response.ok) access = (await response.json()).access;
    }
    try {
        if (access) sessionStorage.setItem("couchmix.tv.access", access);
        access = sessionStorage.getItem("couchmix.tv.access");
        resume = sessionStorage.getItem("couchmix.tv.resume");
        if (access && location.hash) history.replaceState(null, "", location.pathname + location.search);
    } catch { /* With storage disabled, keep the manual link usable across refreshes. */ }
    return /^[0-9a-f]{64}$/.test(access || "");
}
let viewerToken = null;
let rfb;
let retryVideo;
const focusGame = () => rfb?.focus();
function endpoint(name) {
    const url = new URL("/ws/" + name, location.href);
    url.protocol = "ws:";
    if (viewerToken && ["video", "audio", "pads"].includes(name)) url.searchParams.set("viewer", viewerToken);
    if (name === "viewer" && resume) url.searchParams.set("resume", resume);
    return url.href;
}
let connectionMessage = el("status").textContent;
let toastTimer;
function connectionStatus(message) {
    connectionMessage = message;
    if (!toastTimer) el("status").textContent = message;
}
function toast(message, duration = 3200) {
    clearTimeout(toastTimer);
    toastTimer = null;
    el("status").textContent = message || connectionMessage;
    if (message) toastTimer = setTimeout(() => {
        toastTimer = null;
        el("status").textContent = connectionMessage;
    }, duration);
}
const input = createInput({endpoint, toast});

function connectVideo() {
    if (!viewerToken) return;
    const display = rfb = new RFB(el("display"), endpoint("video"));
    display.scaleViewport = true;
    display.compressionLevel = 1;
    display.qualityLevel = 9;
    display.addEventListener("connect", () => {
        if (rfb !== display) return;
        connectionStatus("");
        focusGame();
    });
    display.addEventListener("disconnect", () => {
        if (rfb !== display) return;
        rfb = null;
        connectionStatus("Display disconnected. Reconnecting…");
        retryVideo = setTimeout(connectVideo, 1500);
    });
}

function setViewer(token, standby) {
    toolbar.inert = !token;
    toolbar.hidden = standby;
    el("standby").hidden = !standby;
    el("glance").hidden = standby;
    if (!token) {
        releaseFrame();
        input.setActive(false, !standby);
        el("glance").textContent = "Connecting…";
        el("glance").classList.remove("live");
        el("metrics").textContent = "";
        displayMode(null);
    }
    if (viewerToken === token) return;
    viewerToken = token;
    clearTimeout(retryVideo);
    const previous = rfb;
    rfb = null;
    previous?.disconnect();
    if (token) {
        input.setActive(true);
        showToolbar();
        connectVideo();
        refreshStats();
    } else {
        releaseFrame();
        el("hud").open = false;
        showLogs(false);
    }
}
function connectViewer() {
    const ws = new WebSocket(endpoint("viewer"), ["couchmix", access]);
    ws.onmessage = ({data}) => {
        const state = JSON.parse(data);
        if (state.focus) {
            window.focus();
            focusGame();
            return;
        }
        if (state.active && state.resume) {
            resume = state.resume;
            try { sessionStorage.setItem("couchmix.tv.resume", resume); } catch { /* Optional. */ }
        }
        setViewer(state.active ? state.token : null, !state.active);
        if (!state.active) {
            connectionStatus("");
            toast("");
        }
    };
    el("takeover").onclick = () => {
        if (ws.readyState === WebSocket.OPEN) {
            input.prepareTakeover();
            ws.send(JSON.stringify({takeover: true}));
        }
    };
    ws.onclose = () => {
        setViewer(null, false);
        connectionStatus("Connecting to console…");
        toast("");
        setTimeout(connectViewer, 1200);
    };
}

// A pointer-operated HUD action hands the keyboard back to noVNC. Keyboard
// navigation within the toolbar and log drawer keeps its normal focus order.
document.addEventListener("click", event => {
    if (event.detail && event.target.closest("button,summary") && !event.target.closest("#standby")) {
        focusGame();
    }
});
el("pad-slot").addEventListener("change", focusGame);
el("keyboard-mode").addEventListener("change", focusGame);

let lines = [];
function renderLogs() {
    const log = el("log-lines");
    const atEnd = log.scrollHeight - log.clientHeight - log.scrollTop < 12;
    log.textContent = lines.length ? lines.join("\n") : "Waiting for output…";
    if (atEnd) log.scrollTop = log.scrollHeight;
}
function showLogs(open) {
    el("drawer").hidden = !open;
    el("logs").setAttribute("aria-expanded", String(open));
    if (open) {
        renderLogs();
        el("log-lines").scrollTop = el("log-lines").scrollHeight;
    }
}
el("logs").onclick = () => showLogs(el("drawer").hidden);
el("close-logs").onclick = () => { showLogs(false); focusGame(); };

let frameTimer;
function releaseFrame() {
    clearTimeout(frameTimer);
    el("held-frame")?.remove();
}
window.addEventListener("resize", releaseFrame);
function holdFrame() {
    releaseFrame();
    const source = el("display").querySelector("canvas");
    if (!source?.width || !source.height || !rfb) return;
    const frame = document.createElement("canvas");
    frame.id = "held-frame";
    frame.setAttribute("aria-hidden", "true");
    frame.width = source.width;
    frame.height = source.height;
    frame.getContext("2d").drawImage(source, 0, 0);
    const rect = source.getBoundingClientRect();
    Object.assign(frame.style, {left: rect.left + "px", top: rect.top + "px",
                                width: rect.width + "px", height: rect.height + "px"});
    el("display").append(frame);
    // Release even if the host disappears halfway through replacing a cart.
    frameTimer = setTimeout(releaseFrame, 8000);
}

let pillTimer;
function buildEvent(event) {
    const pill = el("build-state");
    const card = el("build-error");
    if (event.state === "log") {
        lines.push(...event.lines);
        lines = lines.slice(-300);
        if (!el("drawer").hidden) renderLogs();
        return;
    }
    if (event.state !== "reloading" && event.state !== "reloaded") releaseFrame();
    clearTimeout(pillTimer);
    pill.hidden = true;
    switch (event.state) {
        case "history_reset":
            lines = [];
            renderLogs();
            card.hidden = true;
            break;
        case "building":
            pill.textContent = "Building…";
            pill.hidden = false;
            break;
        case "reloading":
            holdFrame();
            pill.textContent = "Reloading…";
            pill.hidden = false;
            break;
        case "reloaded":
            // The supervisor observed the new frame. Allow its RFB update
            // to arrive over the separate video stream before uncovering it.
            clearTimeout(frameTimer);
            frameTimer = setTimeout(releaseFrame, 150);
            card.hidden = true;
            pill.textContent = "Reloaded in " + event.duration_s.toFixed(1) + "s";
            pill.hidden = false;
            pillTimer = setTimeout(() => { pill.hidden = true; }, 2400);
            break;
        case "build_error":
        case "crashed":
            el("error-title").textContent = event.state === "crashed" ? "Game crashed" : "Build failed";
            el("error-location").textContent = [event.file, event.line].filter(Boolean).join(":");
            if (/^(?:vscode|cursor):\/\/file\//.test(event.editor_url || "")) {
                el("error-location").href = event.editor_url;
                el("error-location").title = "Open in editor";
            } else {
                el("error-location").removeAttribute("href");
                el("error-location").removeAttribute("title");
            }
            el("error-message").textContent = event.message;
            el("error-snippet").textContent = [event.snippet, event.log_tail].filter(Boolean).join("\n\n");
            card.hidden = false;
            if (event.building) {
                pill.textContent = "Building…";
                pill.hidden = false;
            }
            break;
        case "idle":
            card.hidden = true;
            break;
    }
}
function connectBuildEvents() {
    const ws = new WebSocket(endpoint("dev"), ["couchmix", access]);
    ws.onopen = () => { lines = []; renderLogs(); };
    ws.onmessage = ({data}) => buildEvent(JSON.parse(data));
    ws.onclose = () => { releaseFrame(); el("build-state").hidden = true; setTimeout(connectBuildEvents, 1200); };
}
el("dismiss-error").onclick = () => { el("build-error").hidden = true; focusGame(); };

for (const [id, read, message] of [
    ["copy-error", () => ["error-title", "error-location", "error-message", "error-snippet"]
        .map(id => el(id).textContent).filter(Boolean).join("\n"), "Error copied"],
    ["copy-logs", () => lines.join("\n"), "Logs copied"],
]) {
    if (!navigator.clipboard?.writeText) el(id).hidden = true;
    else el(id).onclick = () => action(el(id), async () => {
        await navigator.clipboard.writeText(read());
        toast(message);
    });
}

async function api(name, params) {
    const options = {cache: "no-store", headers: {"X-Couchmix-Viewer": viewerToken}};
    if (params !== undefined) {
        options.method = "POST";
        options.headers = {"Content-Type": "application/json", "X-Couchmix-Viewer": viewerToken};
        if (params !== null) options.body = JSON.stringify(params);
    }
    const response = await fetch("/api/" + name, options);
    if (!response.ok) {
        const problem = await response.json().catch(() => ({}));
        throw new Error(problem.error || response.statusText);
    }
    return response;
}
async function action(button, callback) {
    button.disabled = true;
    try {
        await callback();
    } catch (error) {
        toast(error.message, 6500);
    } finally {
        button.disabled = false;
    }
}
for (const [id, name, success] of [
    ["home", "home", ""], ["reset", "reset-save", "Save reset"], ["reload", "reload", "Reload requested"],
]) {
    el(id).onclick = () => action(el(id), async () => { await api(name, {}); toast(success); });
}
el("overscan").onclick = () => {
    el("safe").hidden = !el("safe").hidden;
    el("overscan").setAttribute("aria-pressed", String(!el("safe").hidden));
};
el("fullscreen").onclick = () => action(el("fullscreen"), async () => {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
});
document.addEventListener("fullscreenchange", () => {
    el("fullscreen").setAttribute("aria-pressed", String(Boolean(document.fullscreenElement)));
});
if (!document.fullscreenEnabled) el("fullscreen").hidden = true;

const resolution = el("resolution");
let changingMode = false;
function displayMode(mode) {
    const height = /^\d+x(\d+)$/.exec(mode)?.[1];
    resolution.textContent = mode === "3840x2160" ? "4K" : height ? height + "p" : "···";
    resolution.disabled = !height;
    resolution.dataset.next = mode === "1920x1080" ? "4k" : "1080p";
    resolution.setAttribute("aria-label", resolution.dataset.next === "4k" ? "Switch to 4K" : "Switch to 1080p");
}
resolution.onclick = () => action(resolution, async () => {
    changingMode = true;
    try {
        const mode = resolution.dataset.next;
        const reply = await (await api("display", {mode})).json();
        displayMode(reply.mode);
    } finally {
        changingMode = false;
    }
});

async function capture() {
    return (await api("screenshot")).blob();
}
el("screenshot").onclick = () => action(el("screenshot"), async () => {
    const url = URL.createObjectURL(await capture());
    const link = document.createElement("a");
    link.href = url;
    link.download = "couchmix.png";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast("Screenshot downloaded");
});
if (window.ClipboardItem && navigator.clipboard?.write) {
    el("copy").onclick = () => action(el("copy"), async () => {
        // Start the clipboard write during the gesture, before the capture arrives.
        await navigator.clipboard.write([new ClipboardItem({"image/png": capture()})]);
        toast("Screenshot copied");
    });
} else el("copy").hidden = true;

function showTVPush(state) {
    el("push-tv").hidden = state === "offline";
    el("push-tv").disabled = state === "pushing";
    el("push-result").textContent = {pushing:"Pushing…", pushed:"Pushed", failed:"Push failed. Check the dev terminal."}[state] || "";
}
el("push-tv").onclick = async () => {
    showTVPush("pushing");
    try { showTVPush((await (await api("push-tv", null)).json()).state); }
    catch (error) { showTVPush("failed"); toast(error.message); }
};

let statsOwner = null;
async function refreshStats() {
    if (!viewerToken || statsOwner === viewerToken || document.hidden) return;
    const owner = statsOwner = viewerToken;
    try {
        const s = await (await api("stats")).json();
        if (owner !== viewerToken) return;
        const fps = s.fps == null ? null : Math.round(s.fps);
        const memory = s.memory?.current;
        const glance = [fps === null ? null : fps + " fps", memory == null ? null : Math.round(memory / 1e6) + " MB"];
        el("glance").textContent = glance.filter(Boolean).join(" · ") || s.state || "Console ready";
        el("glance").classList.toggle("live", s.state === "running");
        el("metrics").textContent = [s.state, fps === null ? null : fps + " FPS",
            s.p99_ms == null ? null : s.p99_ms.toFixed(1) + " ms p99",
            memory == null ? null : Math.round(memory / 1048576) + " MiB", s.screen?.mode].filter(Boolean).join(" · ");
        if (!changingMode) displayMode(s.screen?.mode);
    } catch {
        if (owner !== viewerToken) return;
        el("glance").textContent = "Stats unavailable";
        el("glance").classList.remove("live");
        el("metrics").textContent = "Game statistics unavailable";
    } finally {
        if (statsOwner === owner) statsOwner = null;
    }
    if (el("hud").open && viewerToken) {
        try { showTVPush((await (await api("push-tv")).json()).state); }
        catch { showTVPush("offline"); }
    }
}
el("hud").ontoggle = refreshStats;
setInterval(refreshStats, 1000);
if (await authorize().catch(() => false)) {
    connectBuildEvents();
    connectViewer();
} else {
    connectionStatus("Open the TV link from your Couchmix terminal.");
}
