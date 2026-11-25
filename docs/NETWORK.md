# Game networking

Implemented in the repository on 2026-10-17 (migrated from `slirp4netns` to
`pasta` from `passt` on 2026-11-24). `.cmx` cartridges use ordinary IPv4 TCP,
UDP and DNS through a private network namespace, nftables and `pasta`:
the manifest declares the endpoints, the player grants that exact set, and
the firewall admits the public addresses resolved for those endpoints.
Games need no proxy settings or Couchmix networking SDK. An unapproved
cartridge, and every built-in runtime adapter other than Moonlight, retains
the offline jail. Console-owned Moonlight PC streaming
([MILESTONE_023.md](MILESTONE_023.md)) uses a separate single-host
`lan_stream` firewall mode described below.

This replaces the network proposal in [milestone 021](MILESTONE_021.md).
The implementation and remaining validation work are described
separately below; source code alone does not establish Pi performance or
failure behavior under load.

## Architecture

```mermaid
flowchart LR
    UI[Launcher: review endpoints]
    SUP[Supervisor: committed grant and game lifetime]
    POLICY[Python DNS and policy worker]
    ADMIN[Python namespace helper]
    TRANSPORT[pasta: host network]
    REMOTE[Approved remote servers]

    subgraph JAIL[Game network namespace]
        GAME[Native game]
        DNS[127.0.0.53:53 sockets]
        FW[nftables: default deny]
        TAP[cmx0 TAP interface]
        GAME <-->|Ordinary DNS| DNS
        GAME <-->|Ordinary TCP and UDP| FW
        FW <--> TAP
    end

    UI <-->|set_network and durable reply| SUP
    SUP -->|Per-launch endpoint snapshot| POLICY
    POLICY -->|Start, update and revoke| ADMIN
    POLICY -->|Start and stop| TRANSPORT
    DNS <-->|Passed UDP and TCP descriptors| POLICY
    ADMIN -->|Atomic firewall updates| FW
    TAP <-->|Owner userns + netns| TRANSPORT
    TRANSPORT <-->|Ordinary host sockets| REMOTE
```

The firewall enforces destination policy. `pasta` (from the `passt` package)
attaches to the helper's owning user and network namespaces to create and
configure the `cmx0` TAP interface (`10.0.2.100/24`, gateway `10.0.2.2`,
MTU 65520, template `--interface lo`) and supplies transport while keeping
host-side sockets and a minimal environment (`PATH`, `LANG`). `pasta`
self-sandboxes with `pivot_root` into an empty tmpfs and its own seccomp filter
(retaining effective `CAP_SYS_ADMIN` and `CAP_NET_BIND_SERVICE` inside the
game's outer user namespace—spanning all of the game's namespaces, with no
host-root privileges); `--no-netns-quit` prevents it from holding an open
`/proc/<helper>/ns` directory descriptor across `pivot_root`, and it receives no
game files, saves or API socket.
Automatic port forwarding (`-t none -T none -u none -U none`), host-loopback
and guest-address remapping (`--map-host-loopback none --map-guest-addr none
--no-map-gw`), local-traffic splicing (`--no-splice`), DHCP/NDP/RA, IPv6 and
ICMP echo are all disabled.
[pasta manual (587980c)](https://passt.top/passt/tree/passt.1?id=587980c).

The Python helper joins the network namespace's owning user namespace,
then the network namespace. It installs nftables rules through
`libnftables.so.1` in-process, brings loopback up and binds the DNS sockets.
It then keeps only `CAP_NET_ADMIN` in that user namespace and installs a
seccomp filter that denies further namespace changes, exec, process creation
and other unnecessary operations. Its private socket accepts sequenced, typed
updates and revocation commands; the game cannot send it commands or supply
nftables source text.

The DNS/policy worker and its disposable resolver processes are trusted
host processes running as the console user. They have resource limits and,
when launched with scopes enabled, a separate systemd scope. They do not
currently have a filesystem sandbox. The namespace helper also retains
the host filesystem view. Treat this code, dnspython and the host resolver
configuration as part of the trusted implementation; `pasta`'s filesystem
confinement does not extend to them.

The game retains its own bubblewrap capability and seccomp restrictions.
It gets no `CAP_NET_ADMIN`, `CAP_NET_RAW`, TUN device, namespace descriptor,
helper channel or host-network socket. Linux checks nftables and TUN
administration against the network namespace's owning user namespace, so
runtime setup needs no host root privileges. Image setup loads the required
kernel modules beforehand.
[Kernel netfilter checks](https://github.com/torvalds/linux/blob/v6.17/net/netfilter/nfnetlink.c#L613-L628),
[netlink capability checks](https://github.com/torvalds/linux/blob/v6.17/net/netlink/af_netlink.c#L790-L851),
[TUN implementation](https://github.com/torvalds/linux/blob/v6.17/drivers/net/tun.c#L2597-L2606).

## Manifest and consent

```json
{"net":{"endpoints":[
  {"host":"scores.example.com","port":443,"proto":"tcp"},
  {"host":"relay.example.com","port":7777,"proto":"udp"}
]}}
```

Installation, manifest loading and development tools share
`network_policy.py`. Each endpoint contains exactly `host`, `port` and
`proto`; at most 16 entries are accepted. Ports are integers from 1 to
65535, and transports are `tcp` or `udp`. Hostnames use Python's IDNA 2003
codec followed by strict ASCII label validation. The parser lowercases
names, removes a trailing root dot, validates existing A-labels, deduplicates
endpoints and sorts them. It rejects wildcards, literal IP spellings, URL
syntax, single-label names, `.local` and `.localhost`.

The policy hash covers the canonical endpoint set, policy version 1 and
the `public-internet` scope. Records and library summaries carry
`endpoints`, `network_policy_hash`, `network` (`null`, `allow` or `deny`)
and `network_grant_hash`. A changed endpoint set invalidates the choice;
reordering it does not. Historical approvals without a matching hash
become unasked. The old `domains` field remains empty for compatibility.

The launcher displays every requested host, port and transport before first
play. Long lists have multiple pages. The choices are Allow connections,
Play offline and Back; Game info can change the saved answer. Consent is
console-wide per game, independent of save profiles.

```json
{"cmd":"set_network","id":"game-id","allow":true,
 "expected_policy_hash":"sha256:..."}
```

The store rejects a stale hash as `policy_changed`. It keeps pending choices
outside the committed record and acknowledges success after writing the
file, renaming it and syncing the game directory and its parent. Revision
and policy checks prevent a stale completion from changing the current
grant. The launcher waits for a matching successful reply before launching;
the supervisor rejects launch while a choice is pending.

Launch revalidates the manifest and snapshots only a matching committed
grant. Allowing an already-running game returns `running`: quit and launch
again. Denying a running game tears down its session before persisting and
acknowledging the choice. If storage fails after revocation, that run stays
offline and the reply reports that the choice was not saved.

## DNS and destination permissions

The helper binds UDP and TCP at `127.0.0.53:53` in the game namespace and
passes both sockets to the host-side worker. A read-only `/etc/resolv.conf`
points the game there. The worker uses dnspython, with at most two
disposable resolver processes using the host DNS configuration.

```mermaid
sequenceDiagram
    participant G as Game
    participant D as DNS and policy worker
    participant R as Resolver subprocess
    participant A as Namespace helper
    participant F as nftables
    G->>D: A query for scores.example.com
    D->>D: Match declared hostname
    D->>R: Resolve absolute name without search suffixes
    R-->>D: IPv4 addresses and A/CNAME TTLs
    D->>D: Filter unsafe addresses; retain unexpired leases
    D->>A: Allowed IP, port, transport and remaining lifetime
    A->>F: Atomic timed-set replacement
    F-->>A: Applied
    A-->>D: Generation and sequence acknowledgement
    D-->>G: DNS answer with bounded TTL
    G->>F: Ordinary connection to an admitted tuple
```

Only declared hostnames receive lookups. Undeclared names, non-IN classes
and unsupported question types receive REFUSED without an upstream query.
AAAA questions for declared names receive an empty answer. CNAME resolution
does not authorize clients to query the target name separately.

Address filtering removes private, loopback, link-local, CGNAT, multicast,
documentation and other special-use IPv4 ranges. It also excludes the
console's own addresses and directly connected non-default prefixes from
the host route snapshot. Safe addresses from a mixed answer can still be
used. The firewall separately rejects its fixed special-use ranges,
including `pasta`'s private gateway (`10.0.2.2`). The policy is deliberately
conservative, including all of `192.0.0.0/24`.
[IANA IPv4 special-use registry](https://www.iana.org/assignments/iana-ipv4-special-registry).

Each answer creates address leases with the minimum A/CNAME TTL, capped at
60 seconds. The worker refreshes answers when ten seconds or less remain.
Old addresses remain admitted until their existing leases expire, even if
a refresh returns a different set. Shared tuples use the longest remaining
lease among their approved hostnames. Zero-TTL and unsafe answers add no
lease; existing unexpired leases are not extended by a failed refresh.
The helper subtracts IPC transit time before installing kernel timeouts.
A DNS response is sent only after the firewall update succeeds.

Initial resolution has a four-second total budget, within the ten-second
session startup timeout. Names not resolved in that budget are retried
after launch. A DNS failure leaves the affected endpoint unavailable; it
does not broaden access or prevent the rest of the game from starting.

The resulting permission is the union of approved numeric IP/port/transport
tuples. A game can use an admitted address directly, including one from its
own cache. The firewall cannot distinguish TLS SNI or HTTP Host values on
a shared CDN address, and an approved server can relay traffic elsewhere.
TLS stays end to end; certificate verification belongs to the game.

This implementation supports IPv4 TCP and UDP. `cmx0` uses `pasta`'s 65520 MTU
because `pasta` drops IPv4 fragments coming from the TAP device rather than
reassembling them; the host kernel handles real wire-MTU fragmentation on
`pasta`'s outbound host sockets. IPv6 is
disabled and rejected by the firewall. Dynamic undeclared peers, extra
ports, LAN discovery and inbound hosting have no permission. An unmodified
ENet client can use an approved server/port, but that does not grant arbitrary
P2P access. Upstream `pasta` preserves the guest's UDP source port when binding
its host socket rather than choosing a new ephemeral host port: a game can hold
chosen host UDP ports `>= 1024` for up to 180 seconds, and if another console
process already holds that exact UDP port exclusively on the host, the flow's
host bind fails and datagrams on that source port are dropped until the game
uses another source port. External DNS requires its own approved tuple. DoH may fit inside
approved HTTPS traffic, but learning an address does not admit it.

## Firewall and session lifetime

The helper installs an `inet couchmix` table before `pasta` creates the `cmx0`
TAP interface or default route. Input, output and forwarding default to drop. An IPv4
session gate precedes loopback and conntrack rules. Local IPv4 loopback
remains available; external traffic uses separate timed TCP and UDP
destination sets.

An admitted new flow gets the session's conntrack mark. Subsequent original
packets and reply traffic need that mark and the active gate. Related
traffic is limited to ICMP errors for admitted connections. Automatic
conntrack helpers are disabled. TCP established idle timeout is 300 seconds;
UDP idle timeout is 30 seconds. The admission rule limits tracked admitted
flows to 64. This does not impose a total kernel conntrack-table memory cap.

DNS expiry stops new flows to expired addresses. Existing flows remain
usable while the session is active; a DNS change cannot move them to a new
address. A UDP flow is a conntrack tuple, so reusing the same addresses and
ports before its idle expiry retains that flow's permission.

Revocation clears the active gate, flushes conntrack, stops the DNS worker
and kills and reaps `pasta` and the helper. Removing an address entry alone
would leave established flows alive. No session is restarted automatically.
The worker watches host link, IPv4 address and route changes through netlink
and checks its snapshot every five seconds; a changed snapshot closes the
session instead of rebuilding access in place.

Home leaves the network session running. Cooperative pause can leave game
network threads running too; it does not pause a remote match. Quit, exit,
crash, cancelled launch and supervisor shutdown close the session. Worker
control-socket EOF, helper control-socket EOF, a game pidfd, resolver and
`pasta` parent-death signals (`PR_SET_PDEATHSIG`, effective when AppArmor is
not confining `pasta`), and systemd user-scope teardown (`kill --kill-whom=all`
when scopes are enabled) cover process loss. On AppArmor-enforcing hosts, exec
into the `pasta` profile clears `PR_SET_PDEATHSIG` and may reject cross-profile
`killpg` signals, so scoped runs rely on systemd scope teardown and `_stop()`
treats `PermissionError` as non-fatal. On supervisor
restart, stale network scopes are reaped before stale game scopes.

The supervisor sets up networking on a launch thread, outside its lock and
watchdog loop. A setup failure closes partial networking and releases the
game offline. A runtime worker/helper/transport failure also disconnects
the run. If teardown cannot be confirmed, the supervisor kills the game
to remove its namespace. Network events record these transitions, and the
launcher reports loss of connectivity with a toast. Reconnecting requires
a fresh launch; there is no setup retry dialog.

The standalone runner behaves differently on setup failure: it reports
`network_setup_failed`, exits 64 and kills/reaps the held jail before
releasing its descriptors. It does not silently continue an explicitly
network-enabled CLI run offline. Both paths keep bubblewrap behind
`--block-fd` during setup; closing that descriptor also releases the barrier,
so failure cleanup must precede release.

## Resource limits and observability

When the caller enables scopes, each session uses a separate
`couchmix-network-*.scope` with `MemoryMax=128M`, `MemorySwapMax=0`,
`TasksMax=16` and `CPUWeight=25`. The direct runner does not create this
scope. The top network worker sets soft limits of `RLIMIT_NOFILE=256`,
`RLIMIT_AS=128 MiB` and hard `RLIMIT_CORE=0` while preserving hard-limit
headroom (`1024` fds, `512 MiB` address space) for spawning `pasta`. Resolver
and helper processes clamp both soft and hard limits to `256` fds and `128 MiB`;
`pasta` raises its soft limits to `RLIMIT_NOFILE=1024`, `RLIMIT_AS=512 MiB`
(for its ~196 MiB static demand-paged `.bss`; measured idle RSS is ~15–26 MiB,
and `MemoryMax=128M` applies when systemd scopes are enabled) and locks core
dumps off.

DNS accepts at most 16 TCP clients, 32 pending requests and two resolver
processes. Wire messages are capped at 4096 bytes, resolver time at three
seconds, and DNS TCP request lifetime at five seconds. Each hostname keeps
at most 64 address leases; the backend accepts at most 1024 destination
tuples. These are implemented limits, not measured Pi capacity targets.

The worker emits one-second aggregate counts for DNS queries, refused
queries, resolution failures, current address grants and pending lookups.
`NetworkSession.stats()` reads them, but the supervisor and
`couchmix-dev stats` do not yet expose them. Supervisor logs record network
state and error detail. Byte counts, per-flow diagnostics, sampled packet
denials and bandwidth shaping are not implemented.

## Moonlight PC streaming (`lan_stream`)

Console-owned Moonlight PC streaming ([MILESTONE_023.md](MILESTONE_023.md))
runs `moonlight-qt` inside bubblewrap `--unshare-net` using
`NetworkSession(mode="lan_stream")` and `LanStreamBackend`
(`python3 -m runner.network --lan-worker` and
`python3 -m runner.network_linux --lan-helper`), rather than `--share-net` or
the cartridge DNS/endpoint worker:

- **Moonlight-only eligibility:** `manifest.py` refuses the console-only
  `couchmix-moonlight` runtime in `.cmx` manifests, and `jail.py` / `store.py`
  reserve `mode="lan_stream"` exclusively for `couchmix-moonlight`
  (`source.kind == "moonlight"`). Every other built-in runtime adapter remains
  offline.
- **Single-host IPv4 validation:** `validate_lan_stream_host` accepts only a
  single canonical unicast IPv4 literal for the paired Sunshine PC and rejects
  loopback (`127.0.0.0/8`), `0.0.0.0/8`, link-local (`169.254.0.0/16`),
  multicast, broadcast, reserved (`240.0.0.0/4`), the `pasta` gateway
  (`10.0.2.2`), and the TAP address (`10.0.2.100`).
- **Default-deny firewall without DNS or loopback:** `lan_stream_rules` loads an
  in-namespace `libnftables` `ip couchmix` table with policy `drop` on `input`,
  `output` and `forward`. Only `cmx0` traffic to and from that single Sunshine
  IPv4 on `lan_stream_ports(https_port, http_port)` is admitted — default TCP
  `{47984, 47989, 48010}` (`{https_port, http_port, http_port + 21}`) and UDP
  `{47998, 47999, 48000, 48010}` (`{http_port + 9, http_port + 10,
  http_port + 11, http_port + 21}`), capped at 64 concurrent flows. No DNS
  proxy sockets (`127.0.0.53:53`), `/etc/resolv.conf`, loopback rules, other
  LAN hosts or public internet addresses are exposed. Host IPv4 route changes on
  netlink revoke the ruleset and tear down the stream.

## Code and deployment

| File or area | Responsibility |
|---|---|
| `console/runner/network_policy.py` | Shared endpoint validation, canonicalization and grant identity |
| `console/runner/network_grant.py` | Explicit developer endpoint grants and exact-set matching |
| `console/runner/network.py` | `public-internet` session worker (managed DNS, address leases) and Moonlight `lan_stream` worker, route monitoring and resource limits |
| `console/runner/network_linux.py` | Python namespace helper, ctypes/libnftables rules (`public-internet` and `lan_stream`), DNS descriptor handoff and `pasta` transport lifecycle |
| `console/runner/jail.py`, `run.py` | Launch barrier, resolver file, `lan_stream` enforcement and standalone-runner lifecycle |
| Supervisor and library | Committed permissions, launch snapshots, revocation and recovery |
| Launcher | Endpoint display, paged consent and durable permission acknowledgement |
| Pi setup, image and Docker | Packages, kernel prerequisites and TUN availability |

The image installs `passt` (`pasta`), nftables/libnftables, dnspython and iproute2
alongside the existing bubblewrap and seccomp dependencies. Pi setup
arranges boot-time loading of `tun`, `nf_tables`, `nf_conntrack`, `nft_ct`,
`nf_conncount`, `nft_connlimit` and `nf_conntrack_netlink`. It does not change
the host firewall, routes or forwarding. Docker's development jail options
expose `/dev/net/tun` and relax Docker's outer namespace restrictions; the
game's own sandbox still applies.

Development mode grants no network permission by itself. Repeat
`--allow-network HOST:PORT/PROTO` for every declared endpoint with
`python3 -m runner.run`, `couchmix-dev run` or `couchmix-dev push --launch`.
The canonical grant must equal the entire manifest endpoint set. Omitting
the flag launches offline. A dev-tool grant lasts for that invocation,
including watch rebuilds, and is not saved in project settings. There is
no development-only LAN exception.

## Validation and remaining work

The Linux integration checks below are **historical pre-`pasta` validation**
recorded on 2026-10-17 against the earlier `slirp4netns` transport; they have
not yet been re-run end to end against `pasta` on a TUN-capable host. The
fixtures create synthetic remote addresses inside the container; the networking
implementation runs as UID 1000. These checks exercised the kernel firewall and
`slirp4netns` with real packets, without internet access or changes to the
host's network configuration.

| Check | Verified behavior |
|---|---|
| Full worker and jail | Actual `Jail` and `NetworkSession`; ordinary `getaddrinfo`, TCP and UDP; managed DNS over UDP and TCP; undeclared names refused without upstream forwarding; undeclared ports and gateway traffic denied; existing TCP/UDP and DNS stopped by revocation; worker descendants reaped while the game remains alive |
| Linux backend | Owner-namespace entry and TAP descriptor handoff; DNS socket handoff; TCP/UDP transport; 64-flow cap; expired permissions deny new flows while existing flows continue; game attempts to open a raw socket, access TUN or administer nftables denied; explicit revocation and controller-EOF cleanup |

The check scripts were removed on 2026-10-29. The record below stands.

The root fixture constructs the disposable container's synthetic remote
namespace, route and upstream DNS server. It starts the real jail and
session as UID 1000. The test omits the graphics shim, compositor, systemd
scope and supervisor/launcher flow.

Repository unit tests also cover policy parsing, retained and shared DNS
leases, mixed safe/unsafe answers, firewall publication, committed grants,
launcher consent and developer flags.

Functional hardware checks passed on the Pi on 2026-10-17, using kernel
`6.18.50+rpt-rpi-2712`, bubblewrap 0.12.0 and slirp4netns 1.2.1. Sources
were copied to a temporary directory; the running console was not updated.

- The full-worker fixture passed inside an outer bubblewrap network and
  filesystem sandbox, with synthetic servers and DNS isolated from the
  Pi's host routes and resolver. The game and networking worker ran as
  UID 1000. TCP/UDP, managed DNS, endpoint denial, live-flow revocation and
  descendant cleanup passed.
- The Pi smoke test passed over
  the Pi's real network, with a separate user systemd scope. It checked
  HTTP to `example.com:80`, UDP DNS to `one.one.one.one:53`, direct access
  to an approved numeric address, and denial of undeclared names, ports,
  addresses and the slirp gateway. AAAA answers were empty, IPv6 was
  disabled, and native IPv6 and mapped-address bypass attempts failed.
  Revocation stopped new TCP connections, existing UDP traffic and DNS
  while the game stayed alive. All five networking processes were reaped,
  and the network scope disappeared.

Both checks omitted the graphics/audio shim, compositor and launcher.
They establish functional behavior on the hardware, not performance under
load or a complete console release check. Temporary test sources and
fixtures were removed afterward.

The release checks still need to cover:

- The complete supervisor, library and launcher launch path on the Pi and
  Docker, plus connectivity changes while a game runs.
- Pending DNS requests during revocation and component death at each setup
  and play stage. Extend the controller-EOF checks to whole-process failure
  and confirm descriptor, namespace and scope cleanup.
- DNS and connection floods, conntrack pressure, large transfers and paused
  games while checking Home latency and watchdog responsiveness.
- Pi/ROCK 5C latency, UDP loss, occupied-UDP-source-port behavior, throughput
  and CPU against an unrestricted baseline, plus TUN-enabled `NetworkSession`
  checks for allowed TCP/UDP traffic, denied traffic and teardown after worker
  loss. Add worker/helper filesystem confinement and evaluate further syscall
  restrictions without breaking the required namespace and resolver work.
- Expose network counters to the launcher and developer tools. Add byte
  accounting before choosing a bandwidth cap.

IPv6 requires equivalent address policy and tests. LAN/P2P access for
cartridges needs a separate permission contract; console-owned Moonlight PC
streaming uses the single-host `lan_stream` mode above. `pasta` (from `passt`)
replaced `slirp4netns` as
the unprivileged transport with automatic forwarding, host-loopback/gateway
mapping and local-traffic splicing disabled; live hardware load and latency
checks on Pi 5 and ROCK 5C remain to be recorded. A veth/NAT implementation would
instead require a privileged broker and host-rule cleanup. The explicit
proxy alternative reduces the transport surface but requires game support.
[pasta manual (587980c)](https://passt.top/passt/tree/passt.1?id=587980c),
[nftables manual](https://netfilter.org/projects/nftables/manpage.html).

## Switch and Steam

Nintendo's public documentation describes parental controls for
communication in specific games and online-service membership requirements.
It does not document the underlying general socket restrictions or a
per-game hostname allowlist. Avoid inferring its closed implementation.
[Nintendo controls](https://www.nintendo.com/en-gb/Support/Parental-Controls/How-to-Set-Up-Adjust-or-Remove-Parental-Controls-on-Nintendo-Switch-1494771.html).

Valve states that its Linux runtime container, pressure-vessel, does not
establish a security boundary between games and the desktop. Steam
Datagram Relay authenticates, encrypts and rate-limits traffic routed
through that service; it does not establish a universal firewall for a
native game's other sockets. Steam's client download-speed setting is
separate from game traffic.
[Valve runtime](https://github.com/ValveSoftware/steam-runtime/blob/master/doc/possible-designs.md),
[Steam Datagram Relay](https://partner.steamgames.com/doc/features/multiplayer/steamdatagramrelay),
[download limit](https://help.steampowered.com/en/faqs/view/163c-7c89-406e-2f63).
