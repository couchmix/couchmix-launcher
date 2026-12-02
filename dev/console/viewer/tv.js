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
function connectPads() {
    const ws = new WebSocket(endpoint("pads"));
    const states = new Map();
    let frame;
    function scan() {
        const active = new Set();
        for (const gp of Array.from(navigator.getGamepads?.() || [])) {
            if (!gp || gp.mapping !== "standard") continue;
            let slot = states.get(gp.index)?.slot;
            if (!slot) {
                const used = new Set(Array.from(states.values(), p => p.slot));
                slot = [1,2,3,4].find(n => !used.has(n));
            }
            if (!slot) continue;
            active.add(gp.index);
            const buttons = names.filter((n,i) => n && gp.buttons[i]?.pressed);
            const axes = [0,1,2,3].map(i => Math.round(Math.max(-1, Math.min(1, gp.axes[i] || 0)) * 32767));
            for (const i of [6,7]) axes.push(Math.round((gp.buttons[i]?.value || 0) * 32767));
            const report = JSON.stringify({op:"state",pad:slot,buttons,axes});
            if (states.get(gp.index)?.report !== report) {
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
        el("pads").textContent = "Connected gamepads: " + states.size;
        frame = requestAnimationFrame(scan);
    }
    ws.onopen = () => { frame = requestAnimationFrame(scan); };
    ws.onmessage = e => { status.textContent = JSON.parse(e.data).error; };
    ws.onclose = () => {
        cancelAnimationFrame(frame);
        setTimeout(connectPads,1500);
    };
}
connectPads();
