"""The phone page behind Settings' one-time AI account QR, and its API.

Served over LanDropServer's session-token HTTP transport under
`/drop/<token>` and `/drop/<token>/api/...`, only while Settings shows its
QR (lan_drop_start mode "ai_auth"). The LAN QR is for one thing (the
spec's locked v1 decision): linking a Claude / OpenAI Codex / Google
Antigravity sign-in or an API key into the console's studio. Google
Antigravity's sign-in runs through T3 (studio.antigravity): the console
downloads agy first if it has to (the page shows the progress), then the
phone opens Google's link and pastes the code the Antigravity page shows.
Unlinking is the TV's (Settings), never the LAN's. Making, remixing, tweaking, publishing
and launching games are the TV's, with a controller, and the LAN has no
way to ask for them. Sending a `.cmx` is LAN Drop's own page (mode "drop").
"""

import html
import json


# What the phone may POST, and nothing more: the AI account's link (and GET
# status, auth/login/<id>).
COMPANION_POST = ("auth/key", "auth/login/start", "auth/login/complete", "auth/login/cancel")
# What a provider row may tell the phone.
_PROVIDER_KEYS = ("id", "label", "detail", "linked", "supports_cli_login", "t3_managed", "sign_in_label", "signed_in")
# A T3-managed provider's setup: install progress, never anything secret.
_SETUP_KEYS = ("installed", "installed_version", "phase", "session_id")
_INSTALL_KEYS = ("phase", "downloaded_bytes", "total_bytes", "version", "message")
# A sign-in session as the phone sees it.
_SESSION_KEYS = ("ok", "session_id", "provider", "state", "phase", "auth_url", "user_code", "needs_code",
                 "instructions", "message", "error", "code_error", "detail", "install")


def render_companion_page(*, mode="ai_auth", context=None, max_upload_bytes=1 << 30):
    ctx = context if isinstance(context, dict) else {}
    del mode, max_upload_bytes  # one page: the AI account's link
    title = html.escape(ctx.get("title") or "Couchmix: Connect AI Account")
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

  <section id="pane-ai_auth" class="card">
    <h2>Connect AI Account</h2>
    <p class="sub">Credentials stay on your console and are never shared with games. AI agents run in a sandbox, away from your other files.</p>
    <div id="providerList"></div>
    <div id="loginBox" class="status-box hidden">
      <div id="loginInstr"></div>
      <div style="margin:8px 0;"><a id="loginLink" href="#" target="_blank" rel="noopener" style="color:var(--sky);font-weight:700;">Open sign-in page</a></div>
      <div id="loginProgress" class="sub hidden"></div>
      <div id="loginCode" class="code-box hidden"></div>
      <div id="loginPasteWrap" class="hidden">
        <label for="loginPaste">Paste verification code</label>
        <input id="loginPaste" placeholder="Paste code here" autocomplete="off" autocapitalize="off" spellcheck="false">
        <button id="loginSubmitBtn" class="btn small" style="margin-top:8px;" type="button">Confirm code</button>
      </div>
      <button id="loginCancelBtn" class="btn secondary small" style="margin-top:10px;" type="button">Cancel sign-in</button>
    </div>
    <label for="apiProv">Or attach an API key</label>
    <select id="apiProv">
      <option value="claude">Claude (Anthropic API key)</option>
      <option value="codex">OpenAI Codex (OpenAI API key)</option>
      <option value="openrouter">OpenRouter API key</option>
      <option value="antigravity">Google Antigravity (Gemini API key)</option>
    </select>
    <label for="apiKeyInput">API Key</label>
    <input id="apiKeyInput" type="password" autocomplete="off" placeholder="sk-...">
    <button id="saveKeyBtn" class="btn" type="button">Save API Key on Console</button>
    <div id="authMsg" class="msg"></div>
  </section>

</div>
<script>
const BASE = location.pathname.replace(/\\/$/, "");
let state = null, activeLoginId = "", loginTimer = null;

function setMsg(id, text, cls="") {{
  const el = document.getElementById(id);
  el.textContent = text || "";
  el.className = "msg " + cls;
}}

async function api(path, body) {{
  const opts = body !== undefined
    ? {{ method: "POST", headers: {{"Content-Type": "application/json"}}, body: JSON.stringify(body) }}
    : {{ method: "GET" }};
  const r = await fetch(BASE + "/api/" + path, opts);
  return await r.json();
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
  const plist = document.getElementById("providerList");
  plist.innerHTML = "";
  (st.providers || []).forEach(p => {{
    const row = document.createElement("div"); row.className = "prov";
    const info = document.createElement("div");
    const name = document.createElement("strong"); name.textContent = p.label || p.id;
    const detail = document.createElement("div"); detail.className = "sub"; detail.style.margin = "2px 0 0";
    detail.textContent = p.detail || "";
    info.appendChild(name); info.appendChild(detail); row.appendChild(info);
    const actions = document.createElement("div"); actions.className = "row";
    const signedIn = p.t3_managed ? p.signed_in : p.linked;
    if (p.supports_cli_login && !signedIn) {{
      const b = document.createElement("button"); b.type = "button"; b.className = "btn secondary small";
      b.textContent = p.sign_in_label || "Sign in";
      b.onclick = async () => {{
        b.disabled = true;
        setMsg("authMsg", "Starting " + (p.label || p.id) + " sign-in…");
        const res = await api("auth/login/start", {{provider: p.id}});
        b.disabled = false;
        if (!res.ok) return setMsg("authMsg", res.detail || res.error, "bad");
        activeLoginId = res.session_id;
        document.getElementById("loginPaste").value = "";
        showLogin(res);
        setMsg("authMsg", "Complete sign-in on your phone.", "ok");
        pollLogin();
      }};
      actions.appendChild(b);
    }}
    row.appendChild(actions); plist.appendChild(row);
  }});
}}

function mb(n) {{ return (n / 1048576).toFixed(n >= 10485760 ? 0 : 1) + " MB"; }}

function showLogin(s) {{
  const box = document.getElementById("loginBox"); box.classList.remove("hidden");
  document.getElementById("loginInstr").textContent = s.instructions || "";
  const link = document.getElementById("loginLink");
  link.href = s.auth_url || "#"; link.classList.toggle("hidden", !s.auth_url);
  const code = document.getElementById("loginCode");
  code.textContent = s.user_code || ""; code.classList.toggle("hidden", !s.user_code);
  document.getElementById("loginPasteWrap").classList.toggle("hidden", !s.needs_code || s.state !== "pending");
  const prog = document.getElementById("loginProgress");
  let line = "";
  const inst = s.install || null;
  if (s.phase === "installing" && inst) {{
    const what = {{downloading: "Downloading", extracting: "Unpacking", verifying: "Checking"}}[inst.phase] || "Preparing";
    line = what + " Google Antigravity" + (inst.version ? " " + inst.version : "") + "…";
    if (inst.downloaded_bytes) line += " " + mb(inst.downloaded_bytes) + (inst.total_bytes ? " of " + mb(inst.total_bytes) : "");
  }} else if (s.phase === "verifying") {{
    line = s.message || "Checking your account…";
  }}
  prog.textContent = line; prog.classList.toggle("hidden", !line);
  document.getElementById("loginCancelBtn").classList.toggle("hidden", s.state !== "pending");
  if (s.code_error) setMsg("authMsg", s.code_error, "bad");
  if (s.state === "linked") {{ setMsg("authMsg", "Signed in!", "ok"); box.classList.add("hidden"); }}
  if (s.state === "failed") setMsg("authMsg", s.error || "Sign-in failed.", "bad");
}}

function pollLogin() {{
  if (loginTimer) clearTimeout(loginTimer);
  if (!activeLoginId) return;
  loginTimer = setTimeout(async () => {{
    try {{
      const s = await api("auth/login/" + encodeURIComponent(activeLoginId));
      if (s && s.ok) {{
        showLogin(s);
        if (s.state === "pending") return pollLogin();
        activeLoginId = ""; await refresh(); return;
      }}
    }} catch (e) {{}}
    pollLogin();
  }}, 1500);
}}

async function refresh() {{
  try {{
    state = await api("status");
    renderStatus();
  }} catch (e) {{}}
}}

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
  const btn = document.getElementById("loginSubmitBtn"); btn.disabled = true;
  setMsg("authMsg", "Checking the code…");
  const res = await api("auth/login/complete", {{session_id: activeLoginId, code}});
  btn.disabled = false;
  if (res.state) showLogin(res);
  if (res.ok) document.getElementById("loginPaste").value = "";
  setMsg("authMsg", res.ok ? "Signed in!" : (res.detail || res.error), res.ok ? "ok" : (res.state === "pending" && !res.code_error ? "" : "bad"));
  await refresh();
}};

document.getElementById("loginCancelBtn").onclick = async () => {{
  if (!activeLoginId) return;
  const res = await api("auth/login/cancel", {{session_id: activeLoginId}});
  activeLoginId = "";
  document.getElementById("loginBox").classList.add("hidden");
  setMsg("authMsg", res.ok ? "Sign-in cancelled." : (res.detail || res.error), res.ok ? "" : "bad");
}};

refresh();
setInterval(refresh, 2000);
</script>
</body>
</html>"""


def handle_companion_api(method, api_path, body_bytes, library):
    """`/drop/<token>/api/<api_path>` from the AI account QR's page: the
    account's status and its link (a sign-in, or an API key), nothing
    else. Returns (http_status: int, payload: dict)."""
    payload = {}
    if method == "POST":
        try:
            payload = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
            if not isinstance(payload, dict):
                return 400, {"ok": False, "error": "bad_json", "detail": "JSON object required"}
        except (UnicodeDecodeError, ValueError):
            return 400, {"ok": False, "error": "bad_json", "detail": "Invalid JSON body"}

    if method == "GET" and api_path == "status":
        st = library.studio.status()
        return 200, {
            "ok": True,
            "studio": {
                "linked": bool(st.get("linked")),
                "active_provider": st.get("active_provider"),
                "providers": [_public_provider(p) for p in (st.get("providers") or []) if isinstance(p, dict)],
            },
        }

    if method == "GET" and api_path.startswith("auth/login/"):
        sid = api_path.split("/", 2)[2]
        res = library.studio.auth.get_login_session(sid)
        return (200 if res.get("ok") else 404), _public_session(res)

    if method == "POST" and api_path == "auth/login/cancel":
        res = library.studio.auth.cancel_login(str(payload.get("session_id") or ""))
        return (200 if res.get("ok") else 404), res

    if method == "POST" and api_path in COMPANION_POST:
        handler = {
            "auth/key": library.cmd_studio_link_key,
            "auth/login/start": library.cmd_studio_link_start,
            "auth/login/complete": library.cmd_studio_link_complete,
        }[api_path]
        res = handler(payload)
        if api_path.startswith("auth/login/"):
            res = _public_session(res)
        return (200 if res.get("ok") else 400), res

    return 404, {"ok": False, "error": "not_found"}


def _public_provider(p):
    out = {k: p.get(k) for k in _PROVIDER_KEYS if k in p or k in _PROVIDER_KEYS[:5]}
    setup = p.get("setup")
    if isinstance(setup, dict):
        out["setup"] = {k: setup.get(k) for k in _SETUP_KEYS}
        if isinstance(setup.get("install"), dict):
            out["setup"]["install"] = {k: setup["install"].get(k) for k in _INSTALL_KEYS}
    return out


def _public_session(res):
    """A sign-in reply for the phone: the session's own fields and the
    account list (as status shows it), nothing else."""
    if not isinstance(res, dict):
        return {"ok": False, "error": "bad_reply"}
    out = {k: res[k] for k in _SESSION_KEYS if k in res}
    if isinstance(out.get("install"), dict):
        out["install"] = {k: out["install"].get(k) for k in _INSTALL_KEYS}
    auth = res.get("auth")
    if isinstance(auth, dict):
        out["auth"] = {
            "linked": bool(auth.get("linked")),
            "active_provider": auth.get("active_provider"),
            "providers": [_public_provider(p) for p in (auth.get("providers") or []) if isinstance(p, dict)],
        }
    if "error" in res and "error" not in out:
        out["error"] = res["error"]
    return out
