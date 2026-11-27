"""LAN-only QR Phone Companion web app and JSON API router for Couchmix.

Served over LanDropServer's hardened session-token HTTP transport under
`/drop/<token>` and `/drop/<token>/api/...`, giving the phone a cohesive
Couchmix-branded UI for:
  - Linking Claude / OpenAI Codex / API Key into `couchmix-studio`
  - Creating & remixing Godot 4.7 games via text or voice (Web Speech API)
  - Live tweaking while playing on the TV
  - One-tap publishing to the configured SQLite catalog
  - Sending `.cmx` game files directly
"""

import html
import json


def render_companion_page(*, mode="create", context=None, max_upload_bytes=1 << 30):
    ctx = context if isinstance(context, dict) else {}
    init_mode = mode if mode in ("create", "remix", "tweak", "publish", "ai_auth", "drop") else "create"
    init_json = json.dumps({
        "mode": init_mode,
        "game_id": ctx.get("game_id") or "",
        "game_name": ctx.get("game_name") or "",
        "project_id": ctx.get("project_id") or "",
        "max_upload_mb": max(1, int(max_upload_bytes // (1024 * 1024))),
    })
    title = html.escape(ctx.get("title") or "Couchmix Companion")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>{title}</title>
<style>
:root {{
  --bg: #12151c; --panel: #1b212d; --panel2: #242c3b; --text: #f4f6fa;
  --muted: #9aa6bc; --accent: #ff5a2c; --sky: #38bdf8; --ok: #34d399; --bad: #fb7185;
  --radius: 16px;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  background: radial-gradient(circle at top right, #232a3a, var(--bg) 58%);
  color: var(--text); min-height: 100vh; padding: 16px 14px 48px;
}}
.wrap {{ max-width: 560px; margin: 0 auto; }}
header {{ display: flex; align-items: center; justify-content: space-between; margin-bottom: 14px; }}
.brand {{ font-weight: 800; font-size: 20px; letter-spacing: -0.02em; }}
.brand span {{ color: var(--accent); }}
.pill {{
  font-size: 12px; font-weight: 700; padding: 5px 10px; border-radius: 999px;
  background: var(--panel2); color: var(--muted);
}}
.pill.ok {{ color: var(--ok); }}
.tabs {{
  display: grid; grid-template-columns: repeat(5, 1fr); gap: 6px;
  background: var(--panel); padding: 6px; border-radius: 14px; margin-bottom: 14px;
}}
.tab {{
  border: 0; background: transparent; color: var(--muted); font-weight: 700;
  font-size: 12px; padding: 9px 4px; border-radius: 10px; cursor: pointer;
}}
.tab.active {{ background: var(--accent); color: #fff; }}
.card {{
  background: rgba(27, 33, 45, 0.9); border: 1px solid rgba(255,255,255,0.08);
  border-radius: var(--radius); padding: 16px; margin-bottom: 12px;
}}
h2 {{ margin: 0 0 8px; font-size: 18px; }}
p.sub {{ margin: 0 0 12px; color: var(--muted); font-size: 13px; line-height: 1.4; }}
label {{ display: block; font-size: 12px; font-weight: 700; color: var(--muted); margin: 10px 0 6px; }}
input, textarea, select {{
  width: 100%; border-radius: 12px; border: 1px solid rgba(255,255,255,0.12);
  background: var(--panel2); color: var(--text); padding: 11px 12px; font-size: 15px;
}}
textarea {{ min-height: 92px; resize: vertical; }}
.chips {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 6px; }}
.chip {{
  border: 1px solid rgba(255,255,255,0.14); background: var(--panel2); color: var(--text);
  border-radius: 999px; padding: 7px 12px; font-size: 13px; font-weight: 600; cursor: pointer;
}}
.chip.sel {{ background: var(--accent); border-color: var(--accent); color: #fff; }}
.btn {{
  width: 100%; border: 0; border-radius: 12px; padding: 13px 14px; font-weight: 800;
  font-size: 15px; cursor: pointer; margin-top: 12px; background: var(--accent); color: #fff;
}}
.btn.secondary {{ background: var(--panel2); color: var(--text); }}
.btn.small {{ width: auto; padding: 8px 12px; font-size: 13px; margin-top: 0; }}
.row {{ display: flex; gap: 8px; align-items: center; justify-content: space-between; }}
.status-box {{
  background: var(--panel2); border-radius: 12px; padding: 12px; margin-top: 10px; font-size: 14px;
}}
.bar {{ height: 8px; border-radius: 99px; background: rgba(255,255,255,0.1); overflow: hidden; margin-top: 8px; }}
.bar > i {{ display: block; height: 100%; background: var(--accent); width: 0%; transition: width .25s; }}
.prov {{
  display: flex; align-items: center; justify-content: space-between;
  padding: 10px 12px; background: var(--panel2); border-radius: 12px; margin-bottom: 8px;
}}
.code-box {{
  font-family: ui-monospace, SFMono-Regular, monospace; font-size: 20px; font-weight: 800;
  letter-spacing: 0.1em; color: var(--sky); padding: 8px 0;
}}
.msg {{ font-size: 13px; margin-top: 8px; color: var(--sky); min-height: 18px; }}
.msg.bad {{ color: var(--bad); }}
.msg.ok {{ color: var(--ok); }}
.hidden {{ display: none !important; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">couch<span>mix</span></div>
    <div id="aiPill" class="pill">Checking AI…</div>
  </header>

  <nav class="tabs">
    <button class="tab" data-tab="create">Create</button>
    <button class="tab" data-tab="tweak">Tweak</button>
    <button class="tab" data-tab="publish">Publish</button>
    <button class="tab" data-tab="ai_auth">AI</button>
    <button class="tab" data-tab="drop">File</button>
  </nav>

  <section id="jobBanner" class="card hidden">
    <div class="row">
      <strong id="jobTitle">Building game…</strong>
      <button id="cancelJobBtn" class="btn secondary small" type="button">Cancel</button>
    </div>
    <div id="jobMsg" class="sub" style="margin:6px 0 0;">Starting…</div>
    <div class="bar"><i id="jobBar"></i></div>
    <button id="playBuiltBtn" class="btn hidden" type="button">Play on TV</button>
  </section>

  <section id="pane-create" class="card">
    <h2 id="createHeading">Make a Godot Game</h2>
    <p id="createSub" class="sub">Describe your couch game. Your console builds, self-tests, and launches it on the TV.</p>
    <label for="promptInput">Game idea</label>
    <textarea id="promptInput" placeholder="4-player lava sumo arena with jetpacks and bouncy walls"></textarea>
    <div class="row" style="margin-top:8px;">
      <button id="voiceBtn" class="btn secondary small" type="button">Speak idea</button>
      <span id="remixBadge" class="pill hidden"></span>
    </div>
    <label>Players</label>
    <div id="playerChips" class="chips"></div>
    <label>Starter template</label>
    <div id="tplChips" class="chips"></div>
    <label for="titleInput">Title (optional)</label>
    <input id="titleInput" placeholder="Auto-generated from your idea">
    <button id="createBtn" class="btn" type="button">Build &amp; Play on TV</button>
    <div id="createMsg" class="msg"></div>
  </section>

  <section id="pane-tweak" class="card hidden">
    <h2>Live Tweak on TV</h2>
    <p class="sub">Send a follow-up change to the same AI thread, repack, and hot-reload on the TV.</p>
    <label for="tweakProject">Studio game</label>
    <select id="tweakProject"></select>
    <label for="tweakPrompt">What should change?</label>
    <textarea id="tweakPrompt" placeholder="Make player 2 faster, lower gravity, and add glowing powerups"></textarea>
    <button id="tweakBtn" class="btn" type="button">Apply Tweak &amp; Reload TV</button>
    <div id="tweakMsg" class="msg"></div>
  </section>

  <section id="pane-publish" class="card hidden">
    <h2>One-Tap Publish</h2>
    <p class="sub">Share your verified source-included Godot cartridge so other Couchmix consoles can play and remix it.</p>
    <label for="pubGame">Choose installed game</label>
    <select id="pubGame"></select>
    <label for="pubTitle">Title</label>
    <input id="pubTitle" placeholder="Game title">
    <label for="pubDesc">Short description</label>
    <textarea id="pubDesc" placeholder="What makes it fun on the couch?"></textarea>
    <button id="pubBtn" class="btn" type="button">Publish to Catalog</button>
    <div id="pubMsg" class="msg"></div>
  </section>

  <section id="pane-ai_auth" class="card hidden">
    <h2>Connect AI Account</h2>
    <p class="sub">Credentials stay on your console in an isolated studio account. Never shared with games.</p>
    <div id="providerList"></div>
    <div id="loginBox" class="status-box hidden">
      <div id="loginInstr"></div>
      <div style="margin:8px 0;"><a id="loginLink" href="#" target="_blank" rel="noopener" style="color:var(--sky);font-weight:700;">Open sign-in page</a></div>
      <div id="loginCode" class="code-box hidden"></div>
      <div id="loginPasteWrap" class="hidden">
        <label for="loginPaste">Paste verification code</label>
        <input id="loginPaste" placeholder="Paste code here">
        <button id="loginSubmitBtn" class="btn small" style="margin-top:8px;" type="button">Confirm code</button>
      </div>
    </div>
    <label for="apiProv">Or attach an API key</label>
    <select id="apiProv">
      <option value="claude">Claude (Anthropic API key)</option>
      <option value="codex">OpenAI Codex (OpenAI API key)</option>
      <option value="openrouter">OpenRouter API key</option>
    </select>
    <label for="apiKeyInput">API Key</label>
    <input id="apiKeyInput" type="password" autocomplete="off" placeholder="sk-...">
    <button id="saveKeyBtn" class="btn" type="button">Save API Key on Console</button>
    <div id="authMsg" class="msg"></div>
  </section>

  <section id="pane-drop" class="card hidden">
    <h2>Send a Godot Cartridge</h2>
    <p class="sub">Upload a <code>.cmx</code> Godot 4 cartridge directly to your console over LAN.</p>
    <input id="fileInput" type="file" accept=".cmx">
    <button id="uploadBtn" class="btn" type="button">Upload to Console</button>
    <div id="dropMsg" class="msg"></div>
  </section>
</div>
<script>
const INIT = {init_json};
const BASE = location.pathname.replace(/\\/$/, "");
let state = null, selPlayers = 2, selTemplate = "arena_3d", activeLoginId = "", builtGameId = "";

function setMsg(id, text, cls="") {{
  const el = document.getElementById(id);
  el.textContent = text || "";
  el.className = "msg " + cls;
}}

function switchTab(name) {{
  const tabName = name === "remix" ? "create" : name;
  document.querySelectorAll(".tab").forEach(b => b.classList.toggle("active", b.dataset.tab === tabName));
  ["create","tweak","publish","ai_auth","drop"].forEach(k => {{
    document.getElementById("pane-" + k).classList.toggle("hidden", k !== tabName);
  }});
}}
document.querySelectorAll(".tab").forEach(b => b.onclick = () => switchTab(b.dataset.tab));

async function api(path, body) {{
  const opts = body !== undefined
    ? {{ method: "POST", headers: {{"Content-Type": "application/json"}}, body: JSON.stringify(body) }}
    : {{ method: "GET" }};
  const r = await fetch(BASE + "/api/" + path, opts);
  return await r.json();
}}

function renderChips() {{
  const pc = document.getElementById("playerChips");
  pc.innerHTML = "";
  [1,2,3,4].forEach(n => {{
    const b = document.createElement("button");
    b.type = "button"; b.className = "chip" + (selPlayers === n ? " sel" : "");
    b.textContent = n + (n === 1 ? " Player" : " Players");
    b.onclick = () => {{ selPlayers = n; renderChips(); }};
    pc.appendChild(b);
  }});
  const tc = document.getElementById("tplChips");
  tc.innerHTML = "";
  ((state && state.studio && state.studio.templates) || []).forEach(t => {{
    const b = document.createElement("button");
    b.type = "button"; b.className = "chip" + (selTemplate === t.id ? " sel" : "");
    b.textContent = t.name;
    b.onclick = () => {{ selTemplate = t.id; renderChips(); }};
    tc.appendChild(b);
  }});
}}

function renderStatus() {{
  if (!state) return;
  const st = state.studio || {{}};
  const pill = document.getElementById("aiPill");
  if (st.linked) {{
    pill.textContent = "AI: " + (st.active_provider || "linked");
    pill.className = "pill ok";
  }} else {{
    pill.textContent = "AI not linked";
    pill.className = "pill";
  }}
  renderChips();

  // Providers list
  const plist = document.getElementById("providerList");
  plist.innerHTML = "";
  (st.providers || []).forEach(p => {{
    const row = document.createElement("div"); row.className = "prov";
    row.innerHTML = `<div><strong>${{p.label}}</strong><div class="sub" style="margin:2px 0 0;">${{p.detail}}</div></div>`;
    const actions = document.createElement("div"); actions.className = "row";
    if (p.supports_cli_login && !p.linked) {{
      const b = document.createElement("button"); b.type = "button"; b.className = "btn secondary small";
      b.textContent = "Sign in";
      b.onclick = async () => {{
        setMsg("authMsg", "Starting " + p.label + " sign-in…");
        const res = await api("auth/login/start", {{provider: p.id}});
        if (!res.ok) return setMsg("authMsg", res.detail || res.error, "bad");
        activeLoginId = res.session_id;
        const box = document.getElementById("loginBox"); box.classList.remove("hidden");
        document.getElementById("loginInstr").textContent = res.instructions || "";
        const link = document.getElementById("loginLink");
        link.href = res.auth_url || "#"; link.classList.toggle("hidden", !res.auth_url);
        const code = document.getElementById("loginCode");
        code.textContent = res.user_code || ""; code.classList.toggle("hidden", !res.user_code);
        document.getElementById("loginPasteWrap").classList.toggle("hidden", !res.needs_code);
        setMsg("authMsg", "Complete sign-in on your phone.", "ok");
      }};
      actions.appendChild(b);
    }}
    if (p.linked) {{
      const u = document.createElement("button"); u.type = "button"; u.className = "btn secondary small";
      u.textContent = "Unlink";
      u.onclick = async () => {{
        const res = await api("auth/unlink", {{provider: p.id}});
        setMsg("authMsg", res.ok ? p.label + " unlinked." : (res.detail || res.error), res.ok ? "ok" : "bad");
        await refresh();
      }};
      actions.appendChild(u);
    }}
    row.appendChild(actions); plist.appendChild(row);
  }});

  // Studio projects dropdown for Tweak
  const tw = document.getElementById("tweakProject");
  const prevTw = tw.value || INIT.project_id;
  tw.innerHTML = "";
  (st.recent_projects || []).forEach(p => {{
    const o = document.createElement("option"); o.value = p.project_id; o.textContent = p.title;
    if (o.value === prevTw) o.selected = true;
    tw.appendChild(o);
  }});

  // Installed games dropdown for Publish
  const pg = document.getElementById("pubGame");
  const prevPg = pg.value || INIT.game_id;
  pg.innerHTML = "";
  (state.games || []).filter(g => g.state === "installed").forEach(g => {{
    const o = document.createElement("option"); o.value = g.id; o.textContent = g.name;
    if (o.value === prevPg) o.selected = true;
    pg.appendChild(o);
  }});
  if (pg.value && !document.getElementById("pubTitle").value) {{
    const found = (state.games || []).find(g => g.id === pg.value);
    if (found) document.getElementById("pubTitle").value = found.name || "";
  }}

  // Active build banner
  const job = st.active_job;
  const jb = document.getElementById("jobBanner");
  if (job) {{
    jb.classList.remove("hidden");
    document.getElementById("jobTitle").textContent = (job.title || "Building game") + " — " + (job.stage || "");
    document.getElementById("jobMsg").textContent = job.error || job.message || "";
    document.getElementById("jobBar").style.width = Math.round((job.progress || 0) * 100) + "%";
    document.getElementById("cancelJobBtn").classList.toggle("hidden", !job.active);
    builtGameId = job.game_id || "";
    document.getElementById("playBuiltBtn").classList.toggle("hidden", !(job.stage === "ready" && builtGameId));
  }} else {{
    jb.classList.add("hidden");
  }}
}}

async function refresh() {{
  try {{
    state = await api("status");
    renderStatus();
  }} catch (e) {{}}
}}

document.getElementById("createBtn").onclick = async () => {{
  const prompt = document.getElementById("promptInput").value.trim();
  const title = document.getElementById("titleInput").value.trim();
  if (!prompt) return setMsg("createMsg", "Type or speak a game idea first.", "bad");
  setMsg("createMsg", "Sending to console…");
  const isRemix = INIT.mode === "remix" && INIT.game_id;
  const res = isRemix
    ? await api("studio/remix", {{game_id: INIT.game_id, prompt, title: title || undefined, players: selPlayers, auto_launch: true}})
    : await api("studio/create", {{prompt, template: selTemplate, players: selPlayers, title: title || undefined, auto_launch: true}});
  if (!res.ok) return setMsg("createMsg", res.detail || res.error, "bad");
  setMsg("createMsg", "Building on your console — watch the TV!", "ok");
  await refresh();
}};

document.getElementById("tweakBtn").onclick = async () => {{
  const project_id = document.getElementById("tweakProject").value;
  const prompt = document.getElementById("tweakPrompt").value.trim();
  if (!project_id || !prompt) return setMsg("tweakMsg", "Pick a game and describe your tweak.", "bad");
  const res = await api("studio/tweak", {{project_id, prompt, auto_launch: true}});
  setMsg("tweakMsg", res.ok ? "Applying tweak…" : (res.detail || res.error), res.ok ? "ok" : "bad");
  await refresh();
}};

document.getElementById("pubBtn").onclick = async () => {{
  const game_id = document.getElementById("pubGame").value;
  const title = document.getElementById("pubTitle").value.trim();
  const description = document.getElementById("pubDesc").value.trim();
  if (!game_id) return setMsg("pubMsg", "Select an installed game first.", "bad");
  setMsg("pubMsg", "Publishing verified cartridge…");
  const res = await api("games/publish", {{game_id, title: title || undefined, description: description || undefined}});
  setMsg("pubMsg", res.ok ? "Published to Couchmix Catalog!" : (res.detail || res.error), res.ok ? "ok" : "bad");
  await refresh();
}};

document.getElementById("saveKeyBtn").onclick = async () => {{
  const provider = document.getElementById("apiProv").value;
  const api_key = document.getElementById("apiKeyInput").value.trim();
  if (!api_key) return setMsg("authMsg", "Paste an API key first.", "bad");
  const res = await api("auth/key", {{provider, api_key}});
  if (res.ok) document.getElementById("apiKeyInput").value = "";
  setMsg("authMsg", res.ok ? "Account linked on console!" : (res.detail || res.error), res.ok ? "ok" : "bad");
  await refresh();
}};

document.getElementById("loginSubmitBtn").onclick = async () => {{
  const code = document.getElementById("loginPaste").value.trim();
  if (!activeLoginId || !code) return;
  const res = await api("auth/login/complete", {{session_id: activeLoginId, code}});
  setMsg("authMsg", res.ok ? "Signed in!" : (res.detail || res.error), res.ok ? "ok" : "bad");
  await refresh();
}};

document.getElementById("cancelJobBtn").onclick = async () => {{
  await api("studio/cancel", {{}});
  await refresh();
}};

document.getElementById("playBuiltBtn").onclick = async () => {{
  if (builtGameId) await api("games/launch", {{game_id: builtGameId}});
}};

document.getElementById("uploadBtn").onclick = async () => {{
  const inp = document.getElementById("fileInput");
  if (!inp.files || !inp.files[0]) return setMsg("dropMsg", "Pick a .cmx file first.", "bad");
  const fd = new FormData(); fd.append("file", inp.files[0]);
  setMsg("dropMsg", "Uploading…");
  const r = await fetch(BASE + "/upload", {{method: "POST", body: fd}});
  const res = await r.json();
  setMsg("dropMsg", res.ok ? "Installed on console!" : (res.error || "Upload failed"), res.ok ? "ok" : "bad");
}};

// Optional browser voice input via Web Speech API
const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
const vbtn = document.getElementById("voiceBtn");
if (!SpeechRec) {{
  vbtn.classList.add("hidden");
}} else {{
  vbtn.onclick = () => {{
    const rec = new SpeechRec(); rec.lang = "en-US";
    vbtn.textContent = "Listening…";
    rec.onresult = (e) => {{
      const txt = e.results[0][0].transcript;
      const box = document.getElementById("promptInput");
      box.value = (box.value ? box.value + " " : "") + txt;
    }};
    rec.onend = () => {{ vbtn.textContent = "Speak idea"; }};
    rec.start();
  }};
}}

if (INIT.mode === "remix" && INIT.game_name) {{
  document.getElementById("createHeading").textContent = "Remix " + INIT.game_name;
  const b = document.getElementById("remixBadge");
  b.textContent = "Remixing: " + INIT.game_name; b.classList.remove("hidden");
}}
switchTab(INIT.mode || "create");
refresh();
setInterval(refresh, 2000);
</script>
</body>
</html>"""


def handle_companion_api(method, api_path, body_bytes, library):
    """Route `/drop/<token>/api/<api_path>` requests directly to Library/Studio/Catalog.

    Returns (http_status: int, payload: dict).
    """
    payload = {}
    if method == "POST":
        try:
            payload = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
            if not isinstance(payload, dict):
                return 400, {"ok": False, "error": "bad_json", "detail": "JSON object required"}
        except (UnicodeDecodeError, ValueError):
            return 400, {"ok": False, "error": "bad_json", "detail": "Invalid JSON body"}

    if method == "GET" and api_path == "status":
        st = library.cmd_studio_status({})
        games = library.cmd_library({}).get("games") or []
        return 200, {
            "ok": True,
            "studio": st,
            "games": games,
            "catalog_configured": library.catalog.is_configured(),
        }

    if method == "GET" and api_path.startswith("auth/login/"):
        sid = api_path.split("/", 2)[2]
        res = library.studio.auth.get_login_session(sid)
        return (200 if res.get("ok") else 404), res

    if method == "POST":
        if api_path == "auth/key":
            res = library.cmd_studio_link_key(payload)
            return (200 if res.get("ok") else 400), res
        if api_path == "auth/login/start":
            res = library.cmd_studio_link_start(payload)
            return (200 if res.get("ok") else 400), res
        if api_path == "auth/login/complete":
            res = library.cmd_studio_link_complete(payload)
            return (200 if res.get("ok") else 400), res
        if api_path == "auth/unlink":
            res = library.cmd_studio_unlink(payload)
            return (200 if res.get("ok") else 400), res
        if api_path == "studio/create":
            res = library.cmd_studio_create(payload)
            return (200 if res.get("ok") else 400), res
        if api_path == "studio/remix":
            res = library.cmd_studio_remix(payload)
            return (200 if res.get("ok") else 400), res
        if api_path == "studio/tweak":
            res = library.cmd_studio_tweak(payload)
            return (200 if res.get("ok") else 400), res
        if api_path == "studio/cancel":
            res = library.cmd_studio_cancel(payload)
            return (200 if res.get("ok") else 400), res
        if api_path == "games/publish":
            res = library.cmd_catalog_publish(payload)
            return (200 if res.get("ok") else 400), res
        if api_path == "games/launch":
            gid = payload.get("game_id")
            if not gid or gid not in library.games:
                return 404, {"ok": False, "error": "no_such_game"}
            library.sup.request_studio_launch(gid)
            return 200, {"ok": True, "game_id": gid}

    return 404, {"ok": False, "error": "not_found"}
