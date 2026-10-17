# Explicit proxy alternative

Alternative design, 2026-10-17. The recommended transparent design is in
[Game networking](NETWORK.md). This records the explicit-proxy option
from milestone 021's network door. It is not implemented: games currently
run offline. It requires games or their networking libraries to support a proxy.

Keep each game in its own network namespace. Give an approved game a
loopback proxy whose sockets belong to that namespace, but whose process
runs outside the game. The supervisor owns permission and lifetime; a
separate worker checks destinations and relays traffic. The runner sets
up the namespace and proxy environment. The game's shim has no network
enforcement role.

The first implementation supports outbound TCP through SOCKS5 and HTTP
CONNECT. UDP uses the same policy and a later SOCKS5 UDP implementation
described below. Ordinary HTTP proxy forwarding, LAN access, incoming
connections and arbitrary peer-to-peer connections are outside this design.

## What permission means

A grant permits connections to public addresses resolved for an exact
declared hostname, port and transport. It does not grant the entire
internet, the household LAN, the console's own services or other declared
hosts on undeclared ports.

This is a connection-destination restriction. An opaque tunnel cannot
enforce a website's identity: a game can request an approved CDN hostname
and then send another hostname's TLS SNI or HTTP Host on that shared IP.
An approved server can also relay traffic elsewhere. Port 443 does not
prove that the traffic is HTTPS. TLS and certificate verification remain
the game's responsibility; Couchmix does not decrypt it. HTTP CONNECT
explicitly becomes a tunnel after success
([RFC 9110](https://httpwg.org/specs/rfc9110.html#CONNECT)).

Enforcing web origins would need a separate HTTP request broker that owns
TLS, redirects and request authority. That would be a different game API.
The consent screen must describe permission to connect to listed servers
without promising that they cannot relay traffic or share an address.

## Components and ownership

```mermaid
flowchart LR
    UI[Launcher] <-->|Permission commands and state| SUP[Supervisor]
    SUP -->|Immutable grant and launch ID| NET[Network worker]
    SUP -->|Create and release| JAIL
    HELPER[Temporary namespace helper] -->|SCM_RIGHTS: bound sockets| NET
    SUP -->|Pinned namespace descriptors| HELPER

    subgraph JAIL[Game network namespace: loopback only]
        GAME[Native game]
        SOCKS[127.0.0.1:1080]
        HTTP[127.0.0.1:1081]
        GAME -->|SOCKS5| SOCKS
        GAME -->|HTTP CONNECT| HTTP
    end

    SOCKS <-->|Accepted socket belongs to game namespace| NET
    HTTP <-->|Accepted socket belongs to game namespace| NET
    NET -->|Authorized names only| DNS[Host resolver]
    NET <-->|Validated public IP and port| SERVER[Remote server]
```

The supervisor creates one `NetworkSession` per network-enabled launch.
It passes a fixed policy to one worker over an inherited Unix socketpair.
Neither a pathname in the game's filesystem nor a game-supplied session
ID selects a grant. The listener identifies the launch.

The worker runs as the console user, in its own process group and systemd
scope. Its event loop owns parsing, upstream sockets, flow control and
counters. It never performs work on the supervisor's watchdog loop or
while holding the supervisor's lock. It has no library-write authority,
no saves, no session D-Bus, display or audio socket. Restrict its mount
view to the interpreter, libraries and resolver configuration it needs;
retain the host network namespace so it can open upstream sockets. Close
unneeded inherited descriptors and deny namespace changes after setup.

The supervisor launches the namespace helper directly, outside the worker's
mount/user sandbox and seccomp restrictions. It runs only during setup, accepts descriptors from the
supervisor and binds fixed loopback listeners. It parses no game traffic
and opens no upstream connections. No helper needs sudo, host network
administration or a new root service. `couchmix-system` continues to own
Wi-Fi and Ethernet configuration; it does not decide game permissions.

## Manifest and consent

Keep the existing manifest shape and 16-endpoint cap:

```json
{"net":{"endpoints":[
  {"host":"scores.example.com","port":443,"proto":"tcp"},
  {"host":"relay.example.com","port":7777,"proto":"udp"}
]}}
```

Move endpoint parsing from `library/validate.py` into a shared runner
module. Installation, development carts, launch and proxy requests must
use the same canonicalization. Store lowercase ASCII IDNA A-labels,
remove one trailing root dot, deduplicate, and sort by `(proto, host,
port)`. Use one pinned IDNA profile, IDNA2008 with nontransitional UTS #46
and STD3 rules, for Unicode input. Display A-labels in consent. Require
valid DNS labels and at least two labels; reject whitespace, underscores,
unknown endpoint fields, URL syntax, IP spellings, wildcards, `.local`,
`.localhost` and single-label search-domain names. Ports are integers
1–65535, excluding booleans. Transport is `tcp` or `udp`.

Define `network_policy_hash` as SHA-256 of a deterministic JSON encoding
of `{version:1, scope:"public-internet", endpoints:[...]}`. Preserve the
existing `network` field (`null`, `allow`, `deny`) and add
`network_grant_hash`. These hashes prevent stale consent; they are not
authentication credentials. Any endpoint-set or policy-version change
resets consent. Reordering or duplicate declarations do not. Historical
approvals without a matching hash become unasked.

Library summaries and full records include endpoints and the policy hash.
The launcher stops using the obsolete `domains` field for this feature.
Before first play, show the game, all requested host/port/transport tuples,
and Allow connections / Play offline / Back. Keep offline playable;
say that online features may be unavailable. Permissions remain
console-wide per game, as current records are, while saves remain per profile.

```json
{"cmd":"set_network","id":"game-id","allow":true,
 "expected_policy_hash":"sha256:..."}
```

The supervisor rechecks the hash, writes the decision durably through the
store's writer, and acknowledges only a successful write receipt covering
the file and parent-directory syncs. The current writer's generic callback
is insufficient: it can run after an earlier write failed. Keep pending
decisions separate from committed grants and serialize them by per-game
revision; recheck revision and policy under the supervisor lock at completion.
Launch uses committed grants only. The launcher
waits for that acknowledgement before sending `launch`. A stale hash
returns `policy_changed` and refreshes the question. Launch revalidates the
installed manifest and requires a matching grant; a missing or stale
grant launches offline, with that outcome visible in launch state.

Allowing access while a game runs takes effect on its next launch.
Denying access revokes the current session: stop accepting requests,
cancel pending DNS/connect work, close TCP and UDP sockets, and persist
the denial before acknowledging. Late completions carry a generation and
must not reopen a revoked session. If the worker fails to acknowledge
closure within one second, kill its scope and confirm exit. A failed
permission write leaves the current run offline and reports that the
choice could not be saved. The UI must not claim durable revocation then.

## Bringing the proxy into the namespace

Keep `--unshare-net`, `--disable-userns`, the seccomp policy and the
game's lack of capabilities. No veth, NAT or host route enters the jail.

```mermaid
sequenceDiagram
    participant S as Supervisor
    participant B as Bubblewrap
    participant H as Namespace helper
    participant N as Network worker
    participant G as Game
    S->>S: Snapshot approved policy and launch ID
    S->>B: Start with info FD and block FD
    B-->>S: Child PID and namespace identifiers
    S->>S: Pin network namespace and its owning user namespace
    S->>H: Pass namespace FDs and private handoff socket
    H->>H: Enter owning user namespace, then network namespace
    H->>N: Pass bound loopback sockets with SCM_RIGHTS
    H-->>S: Exit after closing its copies
    N-->>S: Ready for this launch and policy hash
    S->>B: Release startup barrier
    B->>G: Execute game with proxy environment
    G->>N: Request an authorized destination
```

Read the namespace identifiers as well as `child-pid` from bubblewrap's
info FD. Open and pin the child's network namespace while the child is
blocked, verify its namespace identifier and process identity, and use
`NS_GET_USERNS` to obtain the network namespace's actual owner. Verify
the expected ownership and reject the host network namespace. A fresh,
single-threaded helper enters that owning user namespace and then the
network namespace, binds the listeners, passes their descriptors back,
and exits without another exec.

Joining the game's final user namespace is insufficient. Bubblewrap's
`--disable-userns` creates a nested user namespace; the network namespace
can belong to its parent. The entry checks depend on that owner, not just
matching Unix user IDs. This sequence follows the
[setns rules](https://man7.org/linux/man-pages/man2/setns.2.html) and
[bubblewrap 0.12.0 setup](https://github.com/containers/bubblewrap/blob/v0.12.0/bubblewrap.c).
Prove it on both the pinned Pi image and Docker before implementing proxy
protocols. The info message precedes completion of sandbox setup; worker
readiness alone is not proof that bubblewrap has completed setup.
The helper waits for loopback configuration and tolerates binding races
and concurrent bubblewrap exit within the shared setup deadline.

The game must inherit neither namespace descriptors nor any host-network
socket. The supervisor closes its listener copies after worker handoff.
On setup failure, kill and reap the blocked jail before closing its block
FD. Bubblewrap's block FD releases on EOF too: after a supervisor crash,
a game could briefly start offline before recovery reaps it. The barrier
is startup coordination, not the network security boundary. Worker
control EOF closes the proxy and all upstream connections. Failure never
falls back to the host network namespace.

Use a three-second network-setup deadline, separate from the game's
first-frame deadline. A setup failure reports `network_setup_failed` with
Retry and Play offline, and does not increment the game's crash count.

## Destination checks

Every new upstream connection follows this order:

1. Parse a bounded request and canonicalize its hostname.
2. Match the exact `(proto, host, port)` against the immutable grant.
3. Resolve that absolute name through the host resolver, without search
   suffix expansion. An unauthorized name must cause no DNS query.
4. Filter every address candidate. Permit public unicast only; reject
   special-use ranges, loopback, link-local, private addresses, CGNAT,
   multicast and the console's own addresses and directly connected
   non-default network prefixes, including public IPv6 LAN prefixes.
5. Connect using the validated numeric sockaddr. Do not hand the hostname
   to another API that could resolve it again. Check the connected peer.

Ship reviewed address tables derived from the
[IANA IPv4](https://www.iana.org/assignments/iana-ipv4-special-registry)
and [IPv6](https://www.iana.org/assignments/iana-ipv6-special-registry)
registries. Normalize mapped IPv4 addresses before classification.
Initially reject translation/tunneling prefixes, including NAT64, rather
than accepting embedded private IPv4 destinations. This leaves some
IPv6-only networks unsupported. Do not rely solely on the host Python
version's `is_private` or `is_global` classification.

Use numeric addresses only after authorization and validation. A CNAME
target does not become another approved request name. Pin an established
connection to its chosen address; resolve and validate again for a new
connection. Start without a cross-connection DNS cache. Run blocking
resolver calls in at most two disposable processes, with three-second
deadlines and no unbounded queue. Timed-out calls must actually terminate.

Trusted interface/route snapshots come from the host, not the game.
Invalidate in-flight work and close upstream sessions when local address
or route policy changes, then rebuild that snapshot before reconnecting.
Host routing and the resolver are trusted configuration; this design does
not authenticate DNS or protect against an administrator redirecting routes.

## Protocols and compatibility

The TCP worker exposes two listeners, avoiding protocol sniffing:

| Listener | Accepted requests | Refusals |
|---|---|---|
| `127.0.0.1:1080` | SOCKS5 no-auth, CONNECT with DOMAINNAME | IP destinations, BIND, unsupported commands/authentication |
| `127.0.0.1:1081` | HTTP/1.1 CONNECT with `hostname:port` authority | Other methods, bodies, malformed or conflicting authority |

This is a SOCKS5 subset, not a claim of full RFC conformance. A policy
denial returns SOCKS `0x02` or HTTP 403; unsupported commands return the
protocol's corresponding failure. Send success only after the upstream
connection succeeds. Preserve tunnel bytes already read beyond the
handshake. Relay arbitrary bytes with bounded buffers, backpressure and
TCP half-close handling. Neither proxy retries application requests.

Use a maintained HTTP/1.1 parser, pinned in the image. Limit headers to
8 KiB and 32 fields, require exactly one valid Host consistent with the
CONNECT authority, and reject Transfer-Encoding and Content-Length on
CONNECT. A successful response has neither framing header. Never switch
to blind forwarding after an ordinary HTTP request: persistent HTTP proxy
connections require authorization of every request and correct message
framing. Absolute-form forwarding stays deferred
([RFC 9112](https://httpwg.org/specs/rfc9112.html#request-target)).

For an approved launch, set `ALL_PROXY` and `all_proxy` to
`socks5h://127.0.0.1:1080`, and `https_proxy` / `HTTPS_PROXY` to
`http://127.0.0.1:1081`. Leave `http_proxy` unset until ordinary HTTP
forwarding exists. Clear inherited proxy and no-proxy variables, reserve
their upper/lowercase forms in the manifest, and apply runtime values
after developer overrides. Offline launches have none of these variables.

Proxy variables configure compatible libraries; they do not intercept
socket calls. libcurl can use these settings and resolve names at the
SOCKS proxy ([libcurl environment](https://curl.se/libcurl/c/libcurl-env.html)).
Other engines may need explicit proxy configuration. Raw SDL_net TCP,
ENet UDP, QUIC and existing peer-to-peer clients do not gain support just
because an environment variable exists. Publish working examples against
the shipped libraries. A game using direct sockets still has only
loopback and cannot bypass the proxy.

## UDP extension

Add SOCKS5 UDP ASSOCIATE for client/server games using fixed declared
public endpoints. Allocate a fresh loopback relay socket through the
namespace helper for each association, at most eight concurrently and
256 over a launch. Never reuse its relay port within that launch: draining
a socket cannot exclude a late packet from the previous association.
Rate-limit allocation requests and refuse when the lifetime budget is
exhausted. Every association belongs to the same immutable launch policy.
This extension retains pinned namespace descriptors with the supervisor
and needs bounded helper invocations after startup.

The association request names the client's local UDP endpoint, not its
remote permission. Permit its RFC-defined zero address/port form. Pin the
client source port on its first valid datagram if necessary. Authorize
each datagram's hostname, port and `udp` transport; reject literal remote
IP requests. Keep one connected host UDP socket per association/endpoint,
pinning its validated remote IP and accepting replies only from that peer.
Encode replies with the standard SOCKS source header.

Close the association with its TCP control connection. Drop unsupported
SOCKS fragments, unauthorized destinations, unexpected sources and
oversized packets. These association and fragmentation rules follow
[RFC 1928](https://www.rfc-editor.org/rfc/rfc1928). Set an initial
1,200-byte application-payload cap and 30-second idle mapping timeout;
new mappings resolve and validate again. Rate-limit both packets and bytes.
Do not buffer a backlog for a paused game. Dynamic peers, server-directed
port changes and LAN discovery require a separate future permission model.

## Lifetime, limits and diagnostics

The supervisor-worker channel carries bounded JSON records: `start`
(launch ID, generation, policy, limits), `ready`, `revoke`, `closed`,
`stats` and `error`. SCM_RIGHTS descriptor messages use a separate private
`SOCK_SEQPACKET` handoff channel. Validate descriptor count, socket type,
bound address and launch identity. The game never receives either channel.

Worker death or control-channel EOF closes listeners, upstream sockets
and triggers teardown of DNS work. Resolver children inherit only their
query/result descriptors, never listeners, upstream sockets, namespace FDs
or supervisor control. Set a parent-death SIGKILL with a parent-race check;
the supervisor also kills and reaps the worker's whole scope/process group
on worker failure. A scope leader's death alone does not kill its children.
A running game may continue offline; report that networking
stopped and require a game restart to enable it again. Do not transparently
restart a proxy for a live game. Supervisor startup reaps stale network
scopes alongside stale game scopes. Record run IDs and scope names, not
reusable PIDs alone. The Docker path uses the same worker lifecycle with
explicit process-group cleanup where systemd is absent.

Home keeps the proxy running outside the game's process group. A remote
match continues while the local game pauses, and networking threads may
still run during cooperative pause. TCP applies backpressure when the
game stops reading; UDP queues are bounded and excess traffic is dropped.
Quit closes the network session immediately, then follows the existing
local-save shutdown path. Saving to disk must not depend on online access.

Initial budgets below are proposed tuning values, to measure on the Pi:

| Resource | Per-launch budget |
|---|---|
| Worker scope | 128 MiB including resolver children; 16 tasks; CPUWeight 50 |
| Descriptors | Worker RLIMIT_NOFILE 256, set before work; bounded helper/resolver FD inheritance and per-session accounting |
| TCP | 32 active tunnels, 16 additional handshakes, 64 KiB buffer per direction |
| Connection work | Two DNS operations, eight connects, no unbounded waiting queue |
| Deadlines | Handshake 5 s; DNS 3 s; connect 5 s; TCP idle 5 minutes |
| UDP extension | Eight associations, 32 total remote mappings, 1,200-byte payload |
| Traffic | 4 MiB/s aggregate TCP; UDP 1 MiB/s and 2,000 packets/s, each direction |
| Diagnostics | One-second aggregate counters; repeated refusals sampled |

TCP bandwidth limits delay reads; UDP limits drop packets. Bound token
bucket bursts and kernel socket buffers as well as application buffers.
Exhaustion refuses new work without killing the game or delaying Home.

Log launch ID, canonical endpoint, outcome/reason, durations, bytes and
peak connections. Never log payloads, URLs, headers or credentials. Use
the existing bounded run logs; rate-limit denied-name records so a game
cannot fill the SD card. Add network counters to `couchmix-dev stats`.

Development carts remain offline by default. Add repeatable
`--allow-endpoint host:port/proto` to `couchmix-dev run` and `couchmix-run`;
require a matching validated manifest declaration and an explicit
development launch. Grants last for that run/watch session and never
transfer to a library game. The supervisor verifies developer mode for
these requests. A local-server exception belongs in a separate, explicit
development-only policy; production never enables it through DNS.

## Work and acceptance

| Change | Files / responsibility |
|---|---|
| Shared policy and endpoint parsing | New `spike/runner/network_policy.py`; `runner/manifest.py`, `library/validate.py` |
| Namespace setup and descriptor handoff | New `spike/runner/netns.c`; `runner/jail.py` |
| Worker and bounded protocol handlers | New `spike/network/`; own executable and resource scope |
| Launch/revoke/recovery | `supervisor/couchmix_supervisor.py`, new `NetworkSession` adapter |
| Durable consent and public records | `library/store.py` |
| Endpoint display and consent acknowledgement | Launcher `library_ui.py`, `console.py`, QML dialog |
| Packaging, standalone runner and dev tooling | Pi steps, `image/`, sim images, `runner/run.py`, `dev/` |

Build in this order: prove namespace handoff with the real sandbox;
implement canonical policy and consent; implement TCP and lifecycle;
verify real-client compatibility and resource budgets; then add UDP.
During the TCP phase, show UDP endpoints as unsupported and leave them
disabled; changing the supported policy version requires consent again.
Do not change milestone 021's offline status until the end-to-end path passes.

Required acceptance cases:

- A denied, unasked or stale grant opens no proxy; direct sockets cannot
  reach a public server, LAN address or host service in any permission state.
- Denied names cause no DNS query. Mixed public/private DNS answers,
  rebinding, mapped IPv4, translation prefixes, local global IPv6 and
  route changes never select a forbidden destination.
- Canonical equivalents keep consent; any changed authority resets it.
  A stale UI answer or failed durable write cannot grant access.
- Revocation closes existing tunnels and pending work. A late DNS result
  cannot reopen one. Killing the worker or supervisor at every launch
  stage leaves no usable old session or leaked host socket.
- Malformed/partial SOCKS and HTTP messages, pipelined tunnel bytes,
  slow handshakes, FD floods and stalled DNS preserve bounds and Home latency.
- HTTPS certificate errors still reach the game. Test libcurl HTTPS,
  WSS, explicit custom TCP, and a raw-socket game that correctly fails.
  Demonstrate and document the shared-IP authority limitation.
- UDP tests cover zero-form association setup, per-datagram authorization,
  source pinning, reply filtering, fragments, relay-port exhaustion and TCP teardown.
- Pause/resume, unplugging Ethernet, changing Wi-Fi, game restarts and
  forced kills leave bounded memory, logs and descriptors on Pi and Docker.

## Switch and Steam comparison

Nintendo documents parental controls that restrict communication in
selected games. Its public documentation does not describe the underlying
per-game socket enforcement or establish an endpoint allowlist model.
Online membership requirements are another service entitlement, separate
from a general network firewall.
[Nintendo controls](https://www.nintendo.com/en-gb/Support/Parental-Controls/How-to-Set-Up-Adjust-or-Remove-Parental-Controls-on-Nintendo-Switch-1494771.html),
[online membership](https://www.nintendo.com/au/support/articles/nintendo-switch-online-faq/).

Valve explicitly says pressure-vessel, its Linux runtime container, does
not establish a security boundary between games and the desktop. Steam
Families controls game availability and Steam features such as chat;
those controls do not establish a per-game egress firewall.
[Valve runtime design](https://github.com/ValveSoftware/steam-runtime/blob/master/doc/possible-designs.md),
[Steam Families](https://help.steampowered.com/en/faqs/view/054C-3167-DD7F-49D4).

Games using Steam Datagram Relay get authenticated, encrypted and
rate-limited relay traffic; hosted-server tickets authorize specific
client/server access. Those guarantees apply to the relay service, not
all sockets a native game could open.
[Steam Datagram Relay](https://partner.steamgames.com/doc/features/multiplayer/steamdatagramrelay).
Steam's download-speed limit governs client downloads, not a universal
multiplayer bandwidth limit.
[Steam download settings](https://help.steampowered.com/en/faqs/view/163c-7c89-406e-2f63).

Couchmix therefore needs its own explicit authority boundary for untrusted
native carts. Neither a networking SDK nor an LD_PRELOAD shim can provide
that boundary by itself.
