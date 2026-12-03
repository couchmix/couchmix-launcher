// Keys are physical locations so the virtual controller layout also works on
// non-US keyboards. Arrows mirror WASD unless a second keyboard player joins.
const firstPlayer = {
    KeyW: 'up', KeyS: 'down', KeyA: 'left', KeyD: 'right',
    KeyZ: 'a', Space: 'a', KeyX: 'b', KeyC: 'x', KeyV: 'y',
    Enter: 'start', Tab: 'back', Escape: 'guide',
};
const arrows = {ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right'};
const secondPlayer = {...arrows, KeyI: 'a', KeyO: 'b', KeyP: 'x', BracketLeft: 'y',
    ShiftRight: 'start', Backspace: 'back'};
const solo = {...firstPlayer, ...arrows};
const buttonNames = ['a', 'b', 'x', 'y', 'lb', 'rb', null, null, 'back', 'start',
    'ls', 'rs', 'up', 'down', 'left', 'right', 'guide'];
const neutralAxes = [0, 0, 0, 0, 0, 0];
const keyboardOne = Symbol('keyboard pad');
const keyboardTwo = Symbol('split pad');
const muteKey = 'couchmix.tv.muted';
const el = id => document.getElementById(id);

function readMuted() {
    try { return localStorage.getItem(muteKey) === 'true'; }
    catch { return false; }
}

function playPCM(session, data) {
    if (!data.byteLength || data.byteLength % 4) return;
    const ctx = session.ctx;
    if (ctx.state !== 'running' || session.next - ctx.currentTime > .15) return;
    const frames = data.byteLength / 4;
    const pcm = new DataView(data);
    const buffer = ctx.createBuffer(2, frames, 48000);
    for (let ch = 0; ch < 2; ch++) {
        const channel = buffer.getChannelData(ch);
        for (let i = 0; i < frames; i++) channel[i] = pcm.getInt16(i * 4 + ch * 2, true) / 32768;
    }
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(ctx.destination);
    if (session.next < ctx.currentTime) session.next = ctx.currentTime + .025;
    source.start(session.next);
    session.next += buffer.duration;
}

function audioControl(endpoint, toast) {
    const button = el('audio');
    let active = false;
    let muted = readMuted();
    let session = null;
    function showMute() {
        const enabled = active && !muted && session?.ctx.state === 'running';
        button.setAttribute('aria-pressed', String(enabled));
        button.dataset.muted = String(!enabled);
        button.setAttribute('aria-label', enabled ? 'Mute audio' : muted ? 'Unmute audio' : 'Enable audio');
    }
    function stop() {
        if (!session) return;
        const old = session;
        session = null;
        clearTimeout(old.retry);
        old.ws?.close();
        old.ctx.close().catch(() => {});
        showMute();
    }
    function connect(current) {
        if (session !== current) return;
        const ws = current.ws = new WebSocket(endpoint('audio'));
        ws.binaryType = 'arraybuffer';
        current.next = 0;
        ws.onmessage = ({data}) => { if (session === current) playPCM(current, data); };
        ws.onclose = () => {
            if (session === current) current.retry = setTimeout(() => connect(current), 1000);
        };
    }
    function syncAudio() {
        showMute();
        if (active && session?.ctx.state === 'running' && !session.ws) connect(session);
    }
    function resume() {
        if (muted) return;
        try {
            if (!session) {
                session = {ctx: new AudioContext({latencyHint: 'interactive'}), next: 0};
                session.ctx.addEventListener('statechange', syncAudio);
            }
            const current = session;
            // A gamepad press can leave resume pending under browser autoplay
            // policy. A later DOM gesture retries on the same context.
            current.ctx.resume().then(() => {
                if (session === current) syncAudio();
            }).catch(() => { if (session === current && !current.ws) stop(); });
        } catch (error) { toast(error.message); }
    }
    function unlock() {
        if (active && session?.ctx.state !== 'running') resume();
    }
    function gesture(event) {
        if (!event.isTrusted || button.contains(event.target)) return;
        unlock();
    }
    for (const type of ['pointerdown', 'click', 'keydown']) window.addEventListener(type, gesture, true);
    button.addEventListener('click', () => {
        if (!active) return;
        const turnOff = !muted && session?.ctx.state === 'running';
        if (muted !== turnOff) {
            muted = turnOff;
            try { localStorage.setItem(muteKey, String(muted)); } catch { /* Private storage can be unavailable. */ }
        }
        if (muted) stop();
        else unlock();
        showMute();
    });
    window.addEventListener('storage', event => {
        if (event.key !== muteKey && event.key !== null) return;
        muted = readMuted();
        showMute();
        if (muted) stop();
        else unlock();
    });
    showMute();
    return {
        unlock,
        // Safari needs resume() in the takeover click's synchronous stack.
        // The new tab opens its capture stream only after it owns the viewer.
        prepareTakeover: resume,
        setActive(value, reconnecting) {
            active = value;
            if (!active && reconnecting && session) {
                // Keep Safari's gesture-unlocked context across a guest restart.
                clearTimeout(session.retry);
                const ws = session.ws;
                session.ws = null;
                if (ws) { ws.onclose = null; ws.onmessage = null; ws.close(); }
            } else if (!active) stop();
            else unlock();
            syncAudio();
        },
    };
}

export function createInput({endpoint, toast}) {
    const audio = audioControl(endpoint, toast);
    const display = el('display');
    const keyboard = el('keyboard');
    const keyboardMode = el('keyboard-mode');
    const splitButton = el('split-keyboard');
    const pads = el('pads');
    const selector = el('pad-slot');
    const toggle = el('pad-toggle');
    const slots = new Map();
    const disconnected = new Set();
    try {
        const preference = sessionStorage.getItem('couchmix.tv.keyboard');
        if (['on', 'off', 'auto'].includes(preference)) keyboardMode.value = preference;
    } catch { /* Optional. */ }
    function rememberMode() {
        try { sessionStorage.setItem('couchmix.tv.keyboard', keyboardMode.value); } catch { /* Optional. */ }
    }
    const held = new Set();
    let virtual = false, split = false, active = false, padPressed = false;
    let hinted = false;
    let ws = null, retry, frame;

    function assign(device) {
        if (!slots.has(device)) {
            const used = new Set(Array.from(slots.values(), state => state.slot));
            const slot = [1, 2, 3, 4].find(n => !used.has(n));
            if (!slot) return null;
            slots.set(device, {slot, report: null});
        }
        return slots.get(device);
    }
    function disconnect(state) {
        if (state?.report && ws?.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({op: 'disconnect', pad: state.slot}));
        }
        if (state) state.report = null;
    }
    function remove(device) {
        disconnect(slots.get(device));
        slots.delete(device);
    }
    function send(device, buttons, axes, release = false) {
        const state = assign(device);
        if (!state || ws?.readyState !== WebSocket.OPEN) return;
        if (disconnected.has(state.slot)) { disconnect(state); return; }
        const report = JSON.stringify({op: 'state', pad: state.slot, buttons, axes});
        if (state.report !== report && (release || ws.bufferedAmount < 16384)) {
            ws.send(report);
            if (!state.report && typeof device === 'number') toast(`Player ${state.slot} connected`);
            if (!hinted && device === keyboardOne && keyboardMode.value === 'auto') {
                hinted = true;
                toast('WASD or arrows move · Space is A · Esc is Home', 2000);
            }
            state.report = report;
        }
    }
    function keys(mapping) {
        return [...new Set(Array.from(held, code => mapping[code]).filter(Boolean))];
    }
    function reportKeyboard() {
        if (virtual) send(keyboardOne, keys(split ? firstPlayer : solo), neutralAxes);
        if (split) send(keyboardTwo, keys(secondPlayer), neutralAxes);
    }
    function releaseKeyboard() {
        if (held.size) { held.clear(); reportKeyboard(); }
    }
    function keyInput(event) {
        if (!active || !virtual || !(solo[event.code] || (split && secondPlayer[event.code]))) return;
        if (event.type === 'keydown') {
            if (event.isComposing || event.metaKey || event.altKey || event.ctrlKey ||
                !(display.contains(event.target) || event.target === document.body)) return;
            // Let the browser move focus without giving noVNC the chance to
            // consume Shift+Tab on its canvas.
            if ((event.code === 'Tab' && event.shiftKey && !(split && held.has('ShiftRight'))) ||
                (event.code === 'Escape' && document.fullscreenElement)) {
                event.stopImmediatePropagation();
                return;
            }
            held.add(event.code);
        } else if (!held.delete(event.code)) return;
        event.preventDefault();
        event.stopImmediatePropagation(); // The same key must not reach noVNC.
        reportKeyboard();
    }
    window.addEventListener('keydown', keyInput, true);
    window.addEventListener('keyup', keyInput, true);
    let focused = document.hasFocus();
    function releaseControllers() {
        held.clear();
        padPressed = false;
        if (active) for (const [device, state] of slots) {
            if (state.report) send(device, [], neutralAxes, true);
        }
    }
    window.addEventListener('blur', () => { focused = false; releaseControllers(); });
    window.addEventListener('focus', () => { focused = true; });
    display.addEventListener('focusout', releaseKeyboard);
    document.addEventListener('fullscreenchange', releaseKeyboard);
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) releaseControllers();
    });

    function showKeyboard() {
        keyboard.setAttribute('aria-pressed', String(virtual));
        if (splitButton) {
            splitButton.setAttribute('aria-pressed', String(split));
            splitButton.disabled = !virtual;
        }
    }
    function setVirtual(enabled) {
        if (enabled === virtual) return;
        if (enabled && !assign(keyboardOne)) {
            keyboardMode.value = 'off';
            toast('Unplug a controller to make room for the keyboard pad.');
            return;
        }
        held.clear();
        virtual = enabled;
        if (virtual) reportKeyboard();
        else {
            split = false;
            remove(keyboardTwo);
            remove(keyboardOne);
        }
        showKeyboard();
    }
    keyboard.addEventListener('click', () => {
        if (!active) return;
        keyboardMode.value = virtual ? 'off' : 'on';
        setVirtual(!virtual);
        rememberMode();
    });
    keyboardMode.addEventListener('change', () => {
        rememberMode();
        if (active && keyboardMode.value !== 'auto') setVirtual(keyboardMode.value === 'on');
        if (active && keyboardMode.value === 'auto' && split) {
            held.clear();
            split = false;
            remove(keyboardTwo);
            reportKeyboard();
            showKeyboard();
        }
    });
    splitButton?.addEventListener('click', () => {
        if (!active || !virtual) return;
        if (!split && !assign(keyboardTwo)) {
            toast('Unplug a controller to make room for a second keyboard player.');
            return;
        }
        held.clear();
        split = !split;
        if (split) { keyboardMode.value = 'on'; rememberMode(); }
        if (!split) remove(keyboardTwo);
        reportKeyboard();
        showKeyboard();
    });
    function showSlotToggle() {
        toggle.textContent = disconnected.has(Number(selector.value)) ? 'Reconnect' : 'Disconnect';
    }
    selector.addEventListener('change', showSlotToggle);
    toggle.addEventListener('click', () => {
        if (!active) return;
        const slot = Number(selector.value);
        if (disconnected.has(slot)) disconnected.delete(slot);
        else disconnected.add(slot);
        showSlotToggle();
    });

    function scan() {
        frame = requestAnimationFrame(scan);
        if (document.hidden || !focused) return;
        const gamepads = Array.from(navigator.getGamepads?.() || []).filter(Boolean);
        const supported = gamepads.filter(pad => pad.mapping === 'standard');
        for (const device of slots.keys()) {
            if (typeof device === 'number' && !supported.some(p => p.index === device)) remove(device);
        }
        if (keyboardMode.value === 'auto') {
            if (!supported.length) setVirtual(true);
            else if (virtual) {
                const claimed = supported.find(pad => pad.buttons.some(button => button?.pressed))
                    || supported.find(pad => slots.has(pad.index)); // Switching from manual co-op.
                const state = slots.get(keyboardOne);
                if (!state || state.slot !== 1) setVirtual(false);
                else if (claimed) {
                    // Keep the same SDL device. Disconnecting P1 here would pause
                    // the game; release keyboard buttons before the first pad report.
                    releaseKeyboard();
                    remove(claimed.index);
                    slots.delete(keyboardOne);
                    slots.set(claimed.index, state);
                    virtual = false;
                    showKeyboard();
                    if (state.report) toast('Player 1 connected');
                }
            }
        }
        reportKeyboard();
        let pressed = false, unmapped = 0;
        for (const pad of gamepads) {
            pressed ||= pad.buttons?.some(button => button?.pressed);
            if (pad.mapping !== 'standard') { unmapped++; continue; }
            // While the keyboard owns P1 in Auto, the first physical button
            // chooses P1 even if several idle controllers are already visible.
            if (virtual && keyboardMode.value === 'auto') continue;
            const buttons = buttonNames.filter((name, i) => name && pad.buttons[i]?.pressed);
            const axes = [0, 1, 2, 3].map(i => Math.round(Math.max(-1, Math.min(1, pad.axes[i] || 0)) * 32767));
            for (const i of [6, 7]) axes.push(Math.round(Math.max(0, Math.min(1, pad.buttons[i]?.value || 0)) * 32767));
            send(pad.index, buttons, axes);
        }
        if (pressed && !padPressed) audio.unlock();
        padPressed = pressed;
        const connected = Array.from(slots.values()).filter(state => state.report).length;
        const labels = [`${connected} ${connected === 1 ? 'controller' : 'controllers'}`];
        if (virtual) labels.push(`Keyboard on player ${slots.get(keyboardOne)?.slot}`);
        if (split) labels.push(`Split keys on player ${slots.get(keyboardTwo)?.slot}`);
        if (unmapped) labels.push(`Unsupported controller mapping (${unmapped})`);
        const label = labels.join(' · ');
        if (pads.textContent !== label) pads.textContent = label;
    }
    function connect() {
        const connection = ws = new WebSocket(endpoint('pads'));
        connection.onmessage = ({data}) => {
            if (ws === connection) toast(JSON.parse(data).error);
        };
        connection.onclose = () => {
            if (ws !== connection) return;
            ws = null;
            held.clear();
            for (const state of slots.values()) state.report = null;
            retry = setTimeout(connect, 1500);
        };
    }
    showKeyboard();
    showSlotToggle();
    return {
        prepareTakeover: audio.prepareTakeover,
        setActive(value, reconnecting = false) {
            audio.setActive(value, reconnecting);
            if (active === value) return;
            active = value;
            if (active) {
                if (keyboardMode.value === 'on') setVirtual(true);
                connect();
                frame = requestAnimationFrame(scan);
            } else {
                cancelAnimationFrame(frame);
                clearTimeout(retry);
                held.clear();
                slots.clear();
                disconnected.clear();
                padPressed = false;
                virtual = split = false;
                showKeyboard();
                showSlotToggle();
                const old = ws;
                ws = null;
                old?.close(); // The guest releases every slot owned by this stream.
                pads.textContent = '';
            }
        },
    };
}
