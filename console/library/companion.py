"""The phone page behind Settings' one-time AI account QR, and its API.

Served over LanDropServer's session-token HTTP transport under
`/drop/<token>` and `/drop/<token>/api/...`, only while Settings shows its
QR (lan_drop_start mode "ai_auth"). The LAN QR is for one thing (the
spec's locked v1 decision): linking a Claude / OpenAI Codex sign-in or an
API key into the console's studio. Making, remixing, tweaking, publishing
and launching games are the TV's, with a controller, and the LAN has no
way to ask for them. Sending a `.cmx` is LAN Drop's own page (mode "drop").
"""

import html
import json


# What the phone may POST, and nothing more: the AI account's link (and GET
# status, auth/login/<id>).
COMPANION_POST = ("auth/key", "auth/login/start", "auth/login/complete")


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

</div>
<script>
const BASE = location.pathname.replace(/\\/$/, "");
let state = null, activeLoginId = "";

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
    if (p.supports_cli_login && !p.linked) {{
      const b = document.createElement("button"); b.type = "button"; b.className = "btn secondary small";
      b.textContent = "Sign in";
      b.onclick = async () => {{
        setMsg("authMsg", "Starting " + (p.label || p.id) + " sign-in…");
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
    row.appendChild(actions); plist.appendChild(row);
  }});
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
  const res = await api("auth/login/complete", {{session_id: activeLoginId, code}});
  setMsg("authMsg", res.ok ? "Signed in!" : (res.detail || res.error), res.ok ? "ok" : "bad");
  await refresh();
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
                "providers": [
                    {k: p.get(k) for k in ("id", "label", "detail", "linked", "supports_cli_login")}
                    for p in (st.get("providers") or []) if isinstance(p, dict)
                ],
            },
        }

    if method == "GET" and api_path.startswith("auth/login/"):
        sid = api_path.split("/", 2)[2]
        res = library.studio.auth.get_login_session(sid)
        return (200 if res.get("ok") else 404), res

    if method == "POST" and api_path in COMPANION_POST:
        handler = {
            "auth/key": library.cmd_studio_link_key,
            "auth/login/start": library.cmd_studio_link_start,
            "auth/login/complete": library.cmd_studio_link_complete,
        }[api_path]
        res = handler(payload)
        return (200 if res.get("ok") else 400), res

    return 404, {"ok": False, "error": "not_found"}
