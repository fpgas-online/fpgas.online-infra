# IPv6 direct access to the Welland Pis

Date: 2026-09-06
Status: draft v2 (threat model, ports, egress and reverse-DNS settled by Tim
2026-09-06; remaining questions in §6)
Scope: the Welland site (tweed + the two Netgear switches). PS1 has no IPv6
prefix today and stays on the jump/DNAT path; every formula below is
parameterised so PS1 can follow when it gets a prefix.

Note: this copy describes the site's upstream gateway only by what it must do.
Its own configuration is managed outside this repo.

Builds on: `2026-08-14-vlan-per-port-network-design.md` (per-port VLANs,
addressing, `forward` default drop) and the `jump` role (restricted
`pi@tweed` hop account).

## 1. Goal

Someone with IPv6 connectivity types

```console
$ ssh pi@pi-sw2-p14.welland.fpgas.online
```

and lands on the Pi on switch 2 port 14 without a jump host, with the host
key verifiable from DNS, while:

- only ssh, http and https on the Pi are reachable from the internet (the
  Pis will soon serve a board status page on 80/443);
- a Pi cannot send mail, scan, or otherwise reach the internet except on an
  explicit allow-list (http, https, plus DNS and NTP to tweed), while a user
  on it can still fetch and install things;
- Pis stay isolated from each other at both address families;
- forward and reverse names exist in the public `fpgas.online` zone and in
  tweed's local dnsmasq, with `ipv4.` / `ipv6.` variants whose meaning is
  unambiguous and cannot produce ssh host-key conflicts.

**Threat model (Tim, 2026-09-06).** Anyone in the world may log in to a Pi,
and to the restricted jump account on tweed, with the shared, published
password; no account setup. The Pis reset on power cycle, so damage to a Pi
is bounded. The firewall's job is therefore *not* to keep strangers out of
the Pis — it is to stop a stranger on a Pi (who has passwordless sudo)
from using it against the rest of the internet or the rest of the fleet,
and to keep the fleet usable when someone misbehaves.

## 2. What already exists (verified 2026-09-06)

Most of the addressing work is done. This section is the evidence, so the
plan does not redo it.

**Addressing is deterministic and readable.** `ansible/filter_plugins/
port_vlans.py` derives, for switch `s`, port `p`:

| Item | Formula | sw2 p14 |
|---|---|---|
| VLAN | `2000 + 100*s + p` | 2214 |
| IPv4 | `10.21.s.p` | 10.21.2.14 |
| IPv6 | `2404:e80:a137:21{s:02d}::{p}` | 2404:e80:a137:2102::14 |
| hostname | `pi-sw{s}-p{p}` | pi-sw2-p14 |
| tweed iface | `v{VLAN}` | v2214 |
| ssh DNAT port (v4) | `{s}{p:02d}22` | 21422 |

The decimal digits of the switch and port are written *as digits* into the
hex groups (`::14`, not `::e`), so IPv4, IPv6, VLAN and hostname all read
the same. This is the same convention used for the rest of the
site (`10.A.B.C` → `{prefix}AB::C`), and it holds
because ports are ≤ 52 < 100. Existing test: `tests/test_port_vlans.py`.

**Pis already have a global IPv6 address.** `roles/pxe/templates/
ports.conf.j2` gives each port a single-address DHCPv6 range (M=1, A=0,
`off-link`), `roles/vlan-ports/templates/vlan.network.j2` gives tweed
`2404:e80:a137:210s::ffff/64` per VLAN and a `/128` host route per Pi, and
the trunk carries `2404:e80:a137:2100::1/56`.

**The /56 is routed to tweed from the internet.** The upstream gateway routes
`2404:e80:a137:2100::/56` to tweed, checked from an external IPv6 host. Two
hosts stand between the internet and a Pi's sshd: the upstream gateway, which
must be told to let traffic for the /56 through, and tweed's `forward` chain
(`policy drop`; accepts only established, dnat, and `v*`/`eth-local` ->
uplink). Both need a change. Limits on what a Pi may send out belong on tweed
(§3.2).

**IPv4 port forwards do not exist.** The upstream gateway forwards none of
tweed's per-port ssh ports, so the `ssh pi@fpgas.mithis.com -p 13422` path the
docs describe is dead, and tweed's per-port DNAT rules currently have nothing
feeding them.

**The web front for `*.welland.fpgas.online`** is on the upstream gateway. It
proxies plain HTTP for the wildcard to tweed, including ACME challenges. HTTPS
is passed through by server name, and works only for the names listed
explicitly: wildcard HTTPS to tweed does not work today.

**tweed's TLS today.** Debian certbot 4.0.0 (`/usr/bin/certbot`, no snap on
the 2026-08-30 install), two lineages (`welland.fpgas.online`,
`tinytapeout.fpgas.online`), ECDSA, production ACME, `authenticator =
webroot`, webroot `/var/www/html`. `00-http-default.conf` is a catch-all
`:80` vhost that serves the ACME webroot for any `Host` and redirects the
rest to https. dnsmasq is 2.91 (authoritative mode available). nginx listens
on `0.0.0.0`/`[::]` 80 and 443.

**PowerDNS on ns1 uses the BIND backend** (`powerdns_launch: "bind"`), whose
documentation says "DNS Update: No" and "the HTTP API is unable to process
changes for this backend … effectively read-only". DNSSEC and secondary
zones: yes. So there is no off-the-shelf DNS-01 plugin path; any DNS-01
would need a bespoke hook that edits zone files on ns1.

**Let's Encrypt limits** (docs, 2026-09-06): "A single certificate can
include up to 100 identifiers"; "Up to 50 certificates can be issued per
registered domain … every 7 days"; "Up to 300 new orders … every 3 hours";
renewals "would be exempt from the New Orders per Account and New
Certificates per Registered Domain rate limits"; "Up to 5 certificates can
be issued per exact same set of identifiers every 7 days". Validation
"will always prefer the IPv6 addresses for the initial connection" and
retries IPv4 only on a network-level timeout of the first request.

**Public DNS.** `fpgas.online` is served by ns1.rollernet.us /
ns2.rollernet.us (public slaves) from the PowerDNS hidden master
`ns1.mithis.com` (mithro/hetzner-ansible; zone data is a git repo at
`/etc/powerdns/zones` on ns1, `fpgas.hosts` + `templates/generate.sh`). The
zone is DNSSEC-signed (DS `4307 13 2 …`). Today:

```
welland.fpgas.online       A 87.121.95.37   AAAA 2404:e80:a137:2100::1
tinytapeout.fpgas.online   CNAME welland.fpgas.online
```

`welland.mithis.com` is delegated to the upstream gateway's dnsmasq (authoritative mode,
unsigned); `ipv4.tweed.welland.mithis.com` / `ipv6.tweed…` already exist and
show the site convention: `ipv4.` may carry *private* addresses
(10.21.0.1, 10.99.21.2).

**Internal DNS.** tweed's dnsmasq serves `pi-sw2-p14.fpgas.welland.mithis.com`
(A + AAAA, PTRs implied) from `host-record` lines in `ports.conf`; that
domain is not delegated publicly (`NS fpgas.welland.mithis.com` → empty).

**Reverse DNS for the prefix.** `2404:e80:a137:9921::2` reverses to
`2404-e80-a137-9921--2.v6.dyn.launtel.au.` — Launtel's generic name; the
`/48` reverse is not delegated to us.

**Pi sshd.** `fixpi/files/etc/ssh/sshd_config.d/password.conf` sets
`PasswordAuthentication yes` with a shared vaulted password (by design, see
§1); the `pi` user has passwordless sudo; the NFS root is shared, so **every
Pi presents the same host key** (pre-generated by `fixpi/tasks/netboot.yml`).
tweed itself is key-only (`ssh_password_auth: false`) and the `jump` role
authorises keys only — the desired password login on the jump account is a
gap to close (§3.5).

**Firewall gaps against the goal.** `roles/firewall/templates/
nftables.conf.j2` (per-port branch): `forward` allows *all* protocols
`v*` → uplink (a Pi can reach tcp/25 over IPv6 today); the `input` chain
accepts ssh/http/https from any source, and `internal_networks` only matches
`10.21.0.0/16` — a Pi speaking to tweed over IPv6 is not "internal". The
`output` chain is empty (fine: tweed's own egress is not in scope).

## 3. Design

### 3.1 Addressing: keep, and pin the invariant

No address changes. Add to `tests/test_port_vlans.py` an invariant test: for
every entry, `str(port)` appears verbatim as the IPv6 interface-ID, the IPv4
last octet and the hostname suffix, and `str(switch)` as the IPv6 subnet
digit, the IPv4 third octet and the VLAN hundreds digit; and reject any
`access_ports > 99` (readability breaks past two digits). The gateway
service (`fpgas.online-gw`, `boards.py`) gains `address6()` beside
`address()` using the identical formula, with a test that pins the two repos
to the same examples.

Document the reading rule once in `docs.fpgas.online/setup/network.md` (the
port already carries the table; add the IPv6 column's "digits, not hex"
note).

### 3.2 Reachability: open tcp/22 inbound over IPv6 only

In the per-port branch of `nftables.conf.j2`, `forward` becomes:

```
set pi_inbound_ports { type inet_service; elements = { {{ pi_inbound_ports | join(', ') }} } }
set pi_egress_tcp    { type inet_service; elements = { {{ pi_egress_tcp | join(', ') }} } }

chain forward {
  type filter hook forward priority 0; policy drop;
  ct state established,related accept
  ct state invalid drop

  # Isolation FIRST, before any protocol accept: Pi <-> Pi and quarantine -> Pi
  # are dropped and counted whatever the protocol (ICMP included).
  iifname "v*" oifname "v*" counter drop
  iifname "{{ eth_local }}" oifname "v*" counter drop

  # PMTUD must work across the gateway (error types only; no echo from the
  # internet to a Pi). ND is link-local and is never forwarded.
  meta l4proto icmpv6 icmpv6 type { destination-unreachable, packet-too-big,
        time-exceeded, parameter-problem } accept
  meta l4proto icmp icmp type { destination-unreachable, time-exceeded,
        parameter-problem } accept
  # Pis may ping out (the reply comes back as established)
  iifname "v*" oifname "{{ eth_uplink }}" meta l4proto icmpv6 icmpv6 type echo-request accept
  iifname "v*" oifname "{{ eth_uplink }}" meta l4proto icmp icmp type echo-request accept

  # --- inbound to a Pi: IPv6 only, allow-listed ports, abuse-limited per /64 ---
  iifname "{{ eth_uplink }}" oifname "v*" ip6 daddr {{ pib_network6_base }}00::/56 \
        tcp dport @pi_inbound_ports ct state new \
        meter pi_in6_per_src { ip6 saddr & ffff:ffff:ffff:ffff:: limit rate {{ pi_inbound_rate }} burst {{ pi_inbound_burst }} packets } accept
  # IPv4 inbound stays DNAT-only (unchanged prerouting rules)
  ct status dnat accept

  # --- outbound from a Pi: allow-list, per-Pi new-connection budget,
  #     everything else logged (rate-limited) and dropped ---
  iifname "v*" oifname "{{ eth_uplink }}" tcp dport @pi_egress_tcp ct state new \
        meter pi_out_per_pi { iifname limit rate {{ pi_egress_rate }} burst {{ pi_egress_burst }} packets } accept
  iifname "v*" oifname "{{ eth_uplink }}" limit rate 10/minute log prefix "pi-egress-drop "
  iifname "v*" oifname "{{ eth_uplink }}" counter drop
}
```

Ordering matters and is the point of the first two rules: the previous
draft had the ICMP accepts above the `v*` → `v*` drop, which would have let
Pis ping each other and let the internet ping Pis. The `log` rule carries
the `limit` itself and is separate from the `counter drop`, so a scanning Pi
cannot flood `journalctl -k`. The old `{{ eth_local }}` → uplink accept is
gone on purpose: the VLAN 1 quarantine pool loses internet access, which is
what quarantine should mean.

with sets and knobs rendered from inventory:

```yaml
# group_vars/all/firewall.yml (new)
pi_inbound_ports: [22]              # forwarded to the Pi itself; 80/443 are
                                    # intercepted on tweed instead (§3.7)
pi_egress_tcp:    [80, 443]         # apt, pip, git-over-https, curl; see note on 22
pi_inbound_rate:  "30/minute"       # new connections per source /64, all Pis
pi_inbound_burst: 60
pi_egress_rate:   "60/minute"       # new outbound connections per Pi (meter keyed on iifname)
pi_egress_burst:  120
```

Notes:

- The inbound rule matches the `/56` explicitly rather than `oifname "v*"`
  alone, so a future non-Pi VLAN on tweed is not opened by accident.
- The meters are **abuse limiters, not brute-force protection** — there is
  nothing to brute-force when the password is published. Inbound is keyed
  on the source `/64` (`ip6 saddr & ffff:ffff:ffff:ffff::`) so one client
  cannot exhaust a Pi's sshd (`MaxStartups`) for everyone else; outbound is
  keyed on the Pi's own interface so one Pi cannot be turned into a port
  scanner or SYN flood source over the allowed ports. Both rates are
  inventory knobs; the defaults are sized so `apt install` / `pip install`
  (a few dozen connections) never trip them. Only *new* connections count.
- **Why no tcp/22 outbound.** A stranger with root on a Pi and ssh egress
  could brute-force other people's ssh servers from our addresses, and no
  one should put a private key on a shared-password host anyway; fetching
  code works over https. It is a one-line inventory change if a real need
  appears.
- UDP egress is not allowed at all (DNS and NTP go to tweed via `input`, see
  below). QUIC (udp/443) is deliberately out; apt and pip do not need it.
- Mail (25/465/587), IRC, and everything else is blocked by the default
  drop, not by an enumerated deny-list, so new spam vectors are blocked by
  construction. The log line exists so a misbehaving Pi is visible in
  `journalctl -k`.
- `ct state invalid drop` before the accepts: today invalid packets can
  reach a `v*` interface via `policy drop` only at the end.
- **Residual risk, accepted.** Because anyone can be root on a Pi and both
  inbound 80/443 and outbound 80/443 are open, a Pi can be turned into an
  HTTP relay (a proxy listening on the Pi's port 80, or `ssh -D` through
  the Pi). The egress allow-list, the per-Pi new-connection budget, the
  log line and reset-on-power-cycle bound this; they do not prevent it.
  Fully preventing it would mean no outbound internet at all, which
  conflicts with "install packages".

`input` changes:

```
chain input {
  ...
  iif "lo" accept
  ct state established,related accept
  ct state invalid drop
  meta l4proto { icmp, icmpv6 } accept
  # tweed's own public services (unchanged set, now rate-limited for ssh).
  # The transit /30 (Ansible, the upstream gateway) and the Pi networks are exempt from the
  # meter so a converge or a burst of -J hops is never throttled.
  tcp dport { http, https } accept
  # authoritative DNS for the delegated reverse zone (§3.4): queries from
  # anywhere, rate-limited per source; AXFR only from the secondaries
  udp dport 53 meter dns_per_src6 { ip6 saddr & ffff:ffff:ffff:ffff:: limit rate 60/second burst 120 packets } accept
  udp dport 53 meter dns_per_src4 { ip saddr limit rate 60/second burst 120 packets } accept
  ip6 saddr @dns_secondaries tcp dport 53 accept
  ip  saddr {{ eth_uplink_static_gateway }}/30 tcp dport ssh accept
  ip  saddr {{ pib_network }}.0.0/16 tcp dport ssh accept
  ip6 saddr {{ pib_network6_base }}00::/56 tcp dport ssh accept
  tcp dport ssh ct state new meter ssh_gw_per_src6 { ip6 saddr & ffff:ffff:ffff:ffff:: limit rate 6/minute burst 12 packets } accept
  tcp dport ssh ct state new meter ssh_gw_per_src4 { ip saddr limit rate 6/minute burst 12 packets } accept
  # services tweed offers the Pis, from the Pi networks only
  iifname { "v*", "{{ eth_local }}" } ip  saddr {{ pib_network }}.0.0/16          jump pi_services
  iifname { "v*", "{{ eth_local }}" } ip6 saddr {{ pib_network6_base }}00::/56    jump pi_services
  iifname { "v*", "{{ eth_local }}" } ip6 saddr fe80::/10                         jump pi_services   # DHCPv6/RS
  ...drop
}
chain pi_services {
  udp dport { 53, 67, 68, 69, 123, 546, 547, 6666 } accept   # DNS DHCP TFTP NTP DHCPv6 netconsole
  tcp dport { 53, 111, 2049, 1935, 8000, ... } accept         # DNS rpcbind NFS RTMP pistat (final list: Phase 1)
}
```

The snippets above (sets, both meters with the `/64` mask, the `fib saddr .
iif oif missing` reverse-path check and the rate-limited log/drop) were
parsed with `nft -c -f` (nftables 1.1.x, Debian 13) on 2026-09-06 and load
cleanly; the rendered template gets the same check in CI (§3.8).

**Enumerating `pi_services` is on the netboot critical path** (TFTP, rpcbind,
NFS, and with NFSv3 also mountd/statd/lockd, which sit on dynamic ports
unless pinned). The current `internal_networks` chain is a single blanket
accept with one counter, so counters cannot produce a port list. Phase 1
gets the list from three concrete sources, in this order:

1. `ss -lntup` on tweed: every listener bound to `0.0.0.0`/`::`/`10.21.0.1`
   is a candidate; each is mapped to a role (dnsmasq, nfsd, rpcbind,
   rpc.mountd, rpc.statd, nginx-rtmp, gunicorn/pistat, netconsole listener).
2. A temporary `iifname "v*" ct state new limit rate 50/minute log prefix
   "pi-in-new "` rule left in place across one full fleet PoE cycle, so
   every port the boot chain touches is observed, not inferred.
3. `conntrack -L -s 10.21.0.0/16` after the fleet has been up an hour, for
   anything long-lived the boot log missed.

NFSv3 dynamic ports are pinned in `/etc/nfs.conf` (`[mountd] port`,
`[statd] port`, `[lockd] port`) before the blanket accept is replaced, and
the rollback gate for Phase 1 is "a PoE-cycled Pi PXE-boots to
`multi-user.target` and `verify-pi.yml` passes". Until that gate passes the
old `internal_networks` blanket accept stays in the file, below
`pi_services`, so a missed port degrades to today's behaviour instead of a
non-booting fleet.

### 3.3 Isolation: keep, and add source validation

Per-port VLANs plus `/32`+`/128` host routes already make each Pi a
point-to-point segment with tweed (proxy-ARP for v4, off-link RA for v6).
Two additions, both generated from `port_vlan_map`:

1. **Ingress source validation.** A Pi on `v2214` may only originate
   `10.21.2.14` and `2404:e80:a137:2102::14`. nftables: `iifname "v*" fib
   saddr . iif oif missing counter drop` in a chain at `hook prerouting
   priority raw` (works for both families because the `/32` and `/128` host
   routes exist; the kernel exempts DHCP's `0.0.0.0` and link-local/multicast
   IPv6 so DHCPv6 and ND survive). Because every switch-2 VLAN carries the
   same `…2102::ffff/64`, RPF alone is only strict for the assigned `/128`s,
   so add a verdict map `iifname . ip6 saddr` / `iifname . ip saddr` of the
   explicit pairs, generated from `port_vlan_map`, that accepts the pair and
   counts anything else per port. Stops a compromised Pi spoofing a
   neighbour or tweed.
2. **Explicit `v*` → `v*` drop with a counter** (above), so the isolation
   test in `network.md` can assert a counter increment, not just silence.

Nothing changes on the switches; the VLAN scheme is untouched.

### 3.4 DNS

**Names.** For each configured port, under `welland.fpgas.online`:

| Name | Public zone (PowerDNS) | tweed dnsmasq |
|---|---|---|
| `pi-sw2-p14` | `AAAA 2404:e80:a137:2102::14`, `SSHFP …` — **no A record** | `A 10.21.2.14`, `AAAA …::14` |
| `ipv6.pi-sw2-p14` | `AAAA …::14`, `SSHFP …` | `AAAA …::14` |
| `ipv4.pi-sw2-p14` | `A 87.121.95.37` (public; ssh needs `-p 21422`, http goes via tweed's proxy), `SSHFP …` | `A 10.21.2.14` |
| PTR `…2102::14` | tweed is authoritative for the delegated zone (see below) | same records |
| PTR `10.21.2.14` | never public | `pi-sw2-p14.welland.fpgas.online` |

Rationale for the `ipv4.` decision (this is the "care" the request asked
for):

- Putting the private `10.21.2.14` in the *public* `A` record (the
  site's convention for `ipv4.tweed…`) makes an IPv4-only client hang
  on an unroutable address, and with a bare dual-stack name it makes
  `ssh pi-sw2-p14…` from such a client hang *after* the AAAA fails.
- Putting the *public* `87.121.95.37` in the bare name's `A` record is the
  actual host-key trap: port 22 there is the upstream gateway, not the Pi. An IPv4-only
  user doing `ssh pi-sw2-p14…` would learn the upstream gateway's key under the Pi's name
  and get `HOST IDENTIFICATION HAS CHANGED` the day they connect over IPv6.
  So the bare public name is **AAAA-only**: it means "the Pi, over IPv6",
  nothing else, and can never resolve to a different sshd.
- The only possible public IPv4 ssh path is DNAT: the upstream gateway → tweed
  `10.99.21.2:<s><pp>22` → Pi:22. tweed's half exists (the per-port
  prerouting rules); **the upstream half does not** (§2). So `ipv4.pi-sw2-p14`
  points at the *public* address, the docs and board pages print the port with
  it, and the upstream gateway gains one forward for every configured port (88
  today; the same `tools/gen_public_zone.py` run emits the list, §3.4 "Where
  the records live"). If Tim would rather not carry 88 forwards there, the
  fallback is that `ipv4.` names serve http(s) only and IPv4 ssh users take
  the jump account — nothing else in this design changes.
  For http/https the same `ipv4.` name works on the normal ports through
  the upstream gateway's `*.welland.fpgas.online` route to tweed's nginx, once the SNI map
  is fixed (§3.7).
- Both ssh paths terminate on the same sshd, so the host key is the same and
  there is no conflict. OpenSSH stores non-22 entries as `[host]:port`,
  and `CheckHostIP` has defaulted to `no` since 8.5, so the same public IPv4
  fronting many names is harmless too. Inside the network (or through
  `-J pi@welland.fpgas.online`, which resolves on tweed), the bare name
  resolves to the private A + AAAA via dnsmasq, same key again.
- **SSHFP.** All Pis share one host-key set, so one SSHFP RRset is
  generated by reading `{{ nfs_root }}/root/etc/ssh/ssh_host_*_key.pub`
  (`ssh-keygen -r`) — no scanning, and it is regenerated by the same
  converge that rebuilds the root. `fpgas.online` is DNSSEC-signed, so
  `ssh -o VerifyHostKeyDNS=yes` validates them. This is the reason the
  records go into PowerDNS rather than a delegated, unsigned dnsmasq zone.

**Where the records live.**

- *Public:* generated by a new `tools/gen_public_zone.py` in
  fpgas.online-infra (`uv run`, reads the same `switches:`/`tt_boards`
  inventory via `ansible-inventory --list`, emits an RFC 1035 fragment
  `welland-pis.fpgas.online.inc` and an SSHFP fragment). Delivery into ns1's
  `/etc/powerdns/zones` git repo (the `$INCLUDE` point in the `fpgas.online`
  zone and how `templates/generate.sh` bumps the serial are confirmed on ns1
  in Phase 0) via the existing hetzner-ansible tooling. Not delegating
  `welland.fpgas.online` to tweed keeps DNSSEC, keeps the web names
  resolvable when tweed is down, and avoids opening udp/tcp 53 on tweed to
  the world.
- *Internal:* `ports.conf.j2` already emits `host-record` per port. Change
  `pib_domain` to `welland.fpgas.online`; keep
  `pi-sw2-p14.fpgas.welland.mithis.com` as an extra name on the same
  record for one release, then drop it. dnsmasq generates the PTR from the
  first name of a `host-record`, and *every* `host-record` sharing an
  address adds another PTR, so the `ipv4.`/`ipv6.` variants must not be
  `host-record`s: emit them as `address=/ipv4.pi-sw2-p14.welland.fpgas.online/10.21.2.14`
  and `address=/ipv6.…/2404:e80:a137:2102::14`, which answer A-only /
  AAAA-only and create no PTR. Add a `dhcp-option=option:domain-search` /
  `option6:domain-search` for the new domain (there is none today, only
  `ntp-server`), adjust `resolv.conf.j2`'s `search`, and
  `streaming_frontend_aliases` (Django `ALLOWED_HOSTS`).
- *Public reverse:* **assumed delegated to tweed** (Tim: design as if the
  reverse delegation to the gateway exists even if it does not yet). The
  zone for the fleet's `/56` is `1.2.7.3.1.a.0.8.e.0.4.0.4.2.ip6.arpa`
  (`2404:0e80:a137:21xx`). tweed serves it authoritatively from the same
  dnsmasq that already knows every Pi, using dnsmasq's authoritative mode —
  the same mechanism the upstream gateway uses to serve `welland.mithis.com` publicly:

  ```
  auth-server=ns.welland.fpgas.online,{{ eth_uplink }}   # answer authoritatively on the uplink
  auth-zone=welland.fpgas.online,{{ pib_network6_base }}00::/56   # PTRs for the /56 from host-records
  auth-sec-servers=ns1.mithis.com,ns1.rollernet.us,ns2.rollernet.us
  auth-peer=<address of ns1.mithis.com>                   # AXFR allowed from the hidden master
  ```

  dnsmasq synthesises the `ip6.arpa` zone from the `host-record`s, so a PTR
  exists for exactly the addresses the forward records name, from one
  source of truth. `ns1.mithis.com` (PowerDNS) is configured as a
  *secondary* of tweed for the reverse zone and notifies rollernet as it
  does for every other zone, so the public NS set is the usual dual-stack
  one and tweed needs no IPv4 port 53 forwarded. The `input` chain opens
  udp/53 to the world (rate-limited) and tcp/53 to the secondaries only
  (`@dns_secondaries`). The delegation itself (Launtel → rollernet or → tweed
  directly) is outside this repo; the design works with either, since the
  data path is tweed → PowerDNS → rollernet regardless.

  The *forward* records deliberately stay in PowerDNS rather than being
  slaved from tweed: PowerDNS can live-sign zones it is primary for, not
  zones it slaves, and DNSSEC on the forward names is what makes SSHFP
  usable. Reverse PTRs gain nothing from signing, so tweed-primary is fine
  there. (If a single source is preferred later, dnsmasq can also be primary
  for `welland.fpgas.online` with PowerDNS as unsigned secondary — the
  trade is losing `VerifyHostKeyDNS`.)

### 3.5 Pi and jump-account sshd: open by design, kept usable

- **Pi sshd keeps `PasswordAuthentication yes` for everyone.** The shared
  password is the product: anyone can log in and drive the FPGA without an
  account, and a power cycle wipes whatever they did. `password.conf` gains
  only responsiveness settings so one abusive client cannot wedge sshd for
  the next user:

  ```
  PasswordAuthentication yes
  LoginGraceTime 30
  MaxStartups 10:30:60
  ClientAliveInterval 300
  ClientAliveCountMax 2
  ```

  No `Match` blocks: a `Match` in an `sshd_config.d` drop-in leaks into the
  rest of Debian's `sshd_config` (`UsePAM`, `Subsystem` follow the
  `Include`) and fails `sshd -t`, which on a shared root locks out every Pi.
  Phase 2 still adds `sshd -t` inside the nspawn root as a gate before any
  PoE cycle. Port forwarding stays enabled on the Pis: users legitimately
  `-L` to a board's own Ethernet on `eth-fpga`, and since every user is
  root, `PermitOpen` would be theatre; the gateway egress policy (§3.2) is
  what actually bounds a forwarded connection.
- **Jump account on tweed gets the same password.** The `jump` role today
  authorises keys only and tweed is globally key-only. Add an sshd drop-in
  `Match User {{ jump_user }}` with `PasswordAuthentication yes` (a `Match`
  is safe here because the drop-in already is a `Match` block, appended
  after the globals as the existing `50-jump.conf` does), set the vaulted
  `pi_pw` on the account, and — because on tweed users are *not* root and
  tweed's own egress is unfiltered — restrict what the account may forward
  to: `PermitOpen` generated from `port_vlan_map` (`10.21.s.p:22` and
  `[2404:e80:a137:210s::p]:22` for every port, plus the `ipv4.`/bare
  names' private addresses) so `ssh -J pi@welland.fpgas.online` reaches Pis
  and nothing else, and an nftables `output` rule `meta skuid "pi"` that
  only permits those same destinations, as defence in depth. `ssh -D`
  through the jump account thus cannot reach the internet at all.
- **Only sshd is reached directly; the status page is reached via tweed.**
  `fpgas-tt` (8765), pistat, camera, serial bridges all bind `0.0.0.0`/`::`
  today; they stay reachable from tweed only because the forward chain
  admits 22 alone and 80/443 are intercepted on tweed (§3.7). Add a
  `verify-pi` assertion that `ss -ltn` shows no listener on 80 other than
  the status-page service once it exists.
- **DHCPv6 identity.** Pis boot with a tmpfs overlay; the NetworkManager
  DUID must be stable across reboots or the single-address range is held by
  a stale lease for up to 12 h. Phase 1 verifies the DUID source
  (`/etc/machine-id` is shared and read-only, which is stable) and, if it
  is not stable, sets `ipv6.dhcp-duid=ll` in the NM profile baked into the
  root. Same check for `dhcp-range` lease time (shorter v6 lease is a cheap
  mitigation).
- **No SLAAC/privacy addresses**: RA has A=0; assert exactly one global
  address per Pi in `verify-pi`.

### 3.6 Consumers of the new names

- `fpgas.online-gw` `boards.py`: `address6()`, `public_hostname()`,
  `ipv4_hostname()` + port; API exposes the public names (never the private
  addresses, per its invariant).
- `fpgas.online-site` board pages and `docs.fpgas.online`: print

  ```console
  $ ssh pi@pi-sw2-p14.welland.fpgas.online              # IPv6
  $ ssh -p 21422 pi@ipv4.pi-sw2-p14.welland.fpgas.online # IPv4 via DNAT
  $ ssh -J pi@welland.fpgas.online pi@pi-sw2-p14         # any, via the jump account
  ```

- `fpgas.online-test-designs` `verify_hardware.py`: the Welland `HOSTS`
  table still uses `10.21.0.1NN` legacy addresses; switch it to the public
  names (direct over IPv6 where the runner has it, jump otherwise).
- `fpgas-online.github.io` "How it works": add the IPv6 sentence.

### 3.7 Board status pages and HTTPS certificates

Each Pi will soon serve a small http status page on its port 80. The Pi
cannot hold a certificate (read-only shared root, tmpfs overlay, 100+
names), so **all Pi-facing TLS terminates on tweed**, and tweed is made the
HTTP front for the Pis at both address families:

**Interception on tweed.** A `nat prerouting` rule redirects web traffic
addressed to any Pi to tweed's own nginx:

```
chain prerouting_web {
  type nat hook prerouting priority dstnat; policy accept;
  iifname "{{ eth_uplink }}" ip6 daddr {{ pib_network6_base }}00::/56 tcp dport { 80, 443 } redirect
}
```

so `http://pi-sw2-p14.welland.fpgas.online/` (AAAA = the Pi) lands on
tweed's nginx, which proxies to `http://10.21.2.14:80`. The `forward`
allow-list for Pis shrinks to `22`; 80/443 never reach the Pi directly and
the Pi's port 80 is reachable from tweed only (as 8765 is). This is what
makes one certificate store, one access log and one ACME path serve every
family and every name. (It also means a user cannot expose their own TLS
service on the Pi's 443 — they get http on 80, proxied, with TLS added by
tweed.)

**One nginx vhost per certificate bundle** on tweed, generated from
`port_vlan_map`: `server_name` lists the bundle's names explicitly, the
`location /` extracts `s` and `p` from `$host`
(`~^(ipv4\.|ipv6\.)?pi-sw(?<s>\d)-p(?<p>\d{1,2})\.welland\.fpgas\.online$`)
and `proxy_pass http://10.21.$s.$p:80`. Plain http is left working (no
forced redirect) because the status page is not sensitive and the Pi has
no https of its own; `welland.fpgas.online`'s HSTS header is not applied to
these names.

**Certificates: http-01 bundles, not a wildcard.** Reasons, in order:

1. A `*.welland.fpgas.online` wildcard would cover `pi-sw2-p14.welland…`
   but **not** `ipv4.pi-sw2-p14.welland…` or `ipv6.…` — those are two
   labels below the zone, and a wildcard matches one label. Covering them
   needs 88 per-Pi wildcards (`*.pi-sw2-p14.welland…`) or explicit SANs,
   so the wildcard buys nothing.
2. Wildcards require DNS-01, and the hidden master's BIND backend has
   neither RFC 2136 nor a writable API (§2). DNS-01 would mean a bespoke
   ssh hook that edits zone files on ns1, bumps the serial, reloads and
   waits for rollernet to pick it up — new moving parts on a second host,
   for every renewal.
3. http-01 already works on tweed for two names via exactly the path the
   Pi names will use: the upstream gateway's `*.welland.fpgas.online` HTTP proxy →
   tweed's catch-all `:80` vhost → `/var/www/html`. `ipv4.` names arrive
   that way over IPv4. Bare and `ipv6.` names have only an AAAA, so Let's
   Encrypt connects over IPv6 to the Pi's address, which the redirect above
   lands on the same webroot. Whether a Pi is plugged in is irrelevant —
   tweed answers.

Bundling: three names per port (bare, `ipv4.`, `ipv6.`) and a 100-name cap
per certificate give **33 ports per lineage**, chunked deterministically by
(switch, port) order — `welland-pis-1` … `welland-pis-3` for 88 ports, a
fourth when switch 3 arrives — so adding a port re-issues one bundle, not
all. Rate limits are not a concern: 3–4 new certificates against a 50/week
budget, renewals exempt, 300 orders/3 h. The one to respect is "5 per exact
same set of identifiers per week": the Ansible task compares the rendered
name list with `certbot certificates --cert-name` output and runs
`certbot certonly --webroot -w /var/www/html --cert-name welland-pis-N
--expand -d …` only when the set changed. Renewal is certbot's existing
timer.

**What the upstream gateway must do** (outside this repo):

- let the internet reach `2404:e80:a137:2100::/56` on tcp 22, 80 and 443, and
  tweed's own `2404:e80:a137:2100::1` on 80 and 443;
- forward the generated IPv4 ports `<s><pp>22` to tweed (§3.4), if the IPv4
  ssh path is wanted;
- pass HTTPS for `*.welland.fpgas.online` through to tweed by server name.
  Verify with `openssl s_client -servername foo.welland.fpgas.online`
  returning tweed's certificate.

### 3.8 Firewall deployment safety

The `firewall` role both notifies `reload nftables` and unconditionally
`state: restarted`s the unit on every converge. `nft -f` itself is one
transaction, so a bad file does not fail open; the hazard is
`systemctl restart`, whose `ExecStop=nft flush ruleset` runs before an
`ExecStart` that then fails (recorded open item). Change to: render to a
temp path → `nft -c -f` (syntax check, also run on the CI-rendered file) →
`nft -f` atomically, keeping the previous file as `/etc/nftables.conf.prev`
→ no restart. Add `verify-server` assertions: `chain forward` has
`policy drop`, contains `pi-egress-drop`, and no `accept` without a port
match on `iifname "v*" oifname` uplink. Tidy the dead
`firewall_internal_networks: [10.21.0.0/24]` in `host_vars/fpgas.online.yml`
(the template never reads it) in the same PR.

## 4. Verification

Unit / CI (no hardware):

- `tests/test_port_vlans.py` invariant test (§3.1); gw repo mirror test.
- Render `nftables.conf.j2` for the test inventory and `nft -c -f` it in the
  QEMU server phase (already exercises the per-port branch).
- `tools/gen_public_zone.py` golden-file test: sw2 p14 → the exact RRs in
  §3.4; `named-checkzone`-style parse with `pdnsutil check-zone` in the
  hetzner-ansible flow.

On hardware (extends `network.md` "Verifying isolation"):

1. From an IPv6 host outside Welland: `ssh pi@pi-sw2-p14.welland.fpgas.online`
   works with the shared password; `curl -6 http://pi-sw2-p14…/` and
   `curl -6 https://pi-sw2-p14…/` are answered by tweed's nginx (a 502
   until the status page ships, with a valid certificate for the name, not
   a timeout); `curl https://ipv4.pi-sw2-p14…/` over IPv4 gets the same
   certificate through the upstream gateway;
   `nc -6 -z …::14 8765` and `25` time out; the inbound meter drops the
   excess of a `for i in $(seq 100)` connection storm while a second client
   from another /64 still gets in. `ssh -J pi@welland.fpgas.online
   pi@pi-sw2-p14` works with the password; `ssh -D 1080 pi@welland.fpgas.online`
   followed by a proxied fetch of an internet host fails (`PermitOpen`).
2. From a Pi: `sudo apt update`, `pip download requests` and
   `git clone https://github.com/…` succeed; `nc -6 -z aspmx.l.google.com 25`,
   `ssh -T git@github.com`, `nc -6 -zu 1.1.1.1 53`,
   `ping6 2404:e80:a137:2101::7` (another Pi) all fail; the
   `pi-egress-drop` counter and the `v*→v*` counter increment; a
   `for i in $(seq 200); do curl -m1 https://example.com & done` storm is
   throttled by `pi_out_per_pi` without affecting a neighbouring Pi.
3. `verify-pi`: exactly one global v6 = formula, default route via `fe80::`
   on eth0, `dig -x` of own v6 and v4 → own FQDN, hostname FQDN is
   `pi-sw2-p14.welland.fpgas.online`.
4. `dig +dnssec SSHFP pi-sw2-p14.welland.fpgas.online` → AD bit set and
   matches `ssh-keygen -r` on the root; `ssh -o VerifyHostKeyDNS=yes` shows
   "Matching host key fingerprint found in DNS". `dig -x
   2404:e80:a137:2102::14 @ns1.rollernet.us` → `pi-sw2-p14.welland.fpgas.online`
   and the same answer from `@2404:e80:a137:2100::1` directly; AXFR of the
   reverse zone from a non-secondary is refused.
5. Reboot a Pi (PoE cycle): it gets the same v6 within 2 minutes (DUID
   check, §3.5).

## 5. Phases (each a PR; hardware steps flagged)

**Phase 0 — the outside pieces (Tim; outside this repo)**
Upstream gateway: the changes listed in §3.7 (IPv4 forwards subject to
decision 1). ns1: where in the `fpgas.online` zone file an `$INCLUDE` can go,
how `generate.sh` bumps the serial, and adding the reverse zone as a secondary
of tweed. Launtel: static `/48` confirmation and the rDNS delegation (assumed
granted for design purposes). Opening the /56 upstream is the gate for every
hardware check in §4.

**Phase 1 — gateway firewall (infra, hardware verify)**
Rewrite the per-port branch of `nftables.conf.j2` per §3.2/§3.3/§3.8,
`firewall.yml` sets and rate knobs, `verify-server` assertions, safe apply.
Deploy, run hardware checks 1–2. Rollback = `nft -f` the previous rendered
file (kept as `/etc/nftables.conf.prev`).

**Phase 1b — jump account password + forwarding restriction (infra)**
`Match User pi` password drop-in, vaulted password on the account,
generated `PermitOpen`, `meta skuid` output rule. Check 1's `-J` / `-D`
items.

**Phase 2 — Pi sshd responsiveness + DHCPv6 identity (infra, NFS root rebuild + PoE cycle)**
`password.conf` limits, `sshd -t` gate in the nspawn root, DUID
verification/fix, `verify-pi` assertions (check 3, 5).

**Phase 3 — internal DNS domain switch (infra)**
`pib_domain: welland.fpgas.online`, `ipv4.`/`ipv6.` host-records, alias
retention, `ALLOWED_HOSTS`, resolv search. Rebuild root (hostname FQDN),
PoE cycle.

**Phase 4 — public DNS (infra + hetzner-ansible)**
Forward: `tools/gen_public_zone.py`, SSHFP from the root's keys, delivery
playbook. Reverse: dnsmasq `auth-*` stanzas in the `pxe` role, `input`
chain 53 rules and `@dns_secondaries`, PowerDNS secondary zone on ns1.
Check 4.

**Phase 5 — status-page path and consumers**
tweed `prerouting_web` redirect, generated per-bundle nginx vhosts, the
`welland-pis-N` http-01 lineages with the changed-set guard (§3.7); gw
`address6()`; site connect box; docs (`network.md`, `welland.md`,
`gateway.md`, and retire the dead `fpgas.mithis.com -p 13422` text);
`verify_hardware.py` hosts; GitHub Pages text.

**Phase 6 — retire**
Drop the `fpgas.welland.mithis.com` alias names; decide whether the
`fpgas.mithis.com -p NNN22` IPv4 forwards stay (they are the `ipv4.` path,
so probably yes).

## 6. Decisions

Settled by Tim on 2026-09-06:

- Shared-password login on the Pis **and** the jump account is a feature;
  the firewall bounds what a logged-in stranger can do, it does not gate
  who logs in.
- Inbound to Pis: `22, 80, 443` (status pages are coming).
- Egress: users must be able to fetch and install from the internet; mail
  and similar must be impossible → `tcp 80, 443` out, default drop.
- Reverse DNS: design as if the reverse zone is delegated to tweed.

Investigated 2026-09-06 (§2, §3.7):

- The upstream gateway forwards **no** IPv4 ports to tweed today; the `ipv4.`
  ssh path needs 88 generated forwards. Designed in, with the http(s)-only
  fallback stated in §3.4.
- Certificates: http-01 bundles of ≤ 33 ports on tweed, with 80/443 to Pi
  addresses intercepted on tweed. Not a wildcard, not DNS-01 (BIND
  backend on ns1 cannot take updates, and a wildcard would not cover the
  `ipv4.`/`ipv6.` names anyway).
- The upstream gateway filters the /56, and does not pass wildcard HTTPS to
  tweed. Both are Phase 0 items.

Still open:

1. **Carry 88 IPv4 forwards on the upstream gateway** for `ssh -p <s><pp>22
   ipv4.pi-…` (designed), or make `ipv4.` names http(s)-only and send IPv4
   ssh users through the jump account?
2. **Egress tcp/22**: excluded (§3.2 note). Say if git-over-ssh from a Pi
   is wanted badly enough to accept the outbound-brute-force exposure.
3. **A second IPv6 prefix**: single-homed on Launtel only (designed).
   Dual-prefixing Pis would break "exactly one address".

## 7. Risks

- **Stale DHCPv6 lease after reboot** (§3.5) — verify before Phase 2 ships;
  fallback `dhcp-duid=ll` or a short v6 lease.
- **The upstream gateway is a second policy point.** It decides what the
  internet may send to the /56 at all; tweed's `forward` chain decides again.
  Both must agree (22/80/443 to the /56) and both must be checked when either
  changes.
- **Fail-open on firewall apply** — fixed by §3.8 before Phase 1 is
  deployed to tweed.
- **Shared host key** — one leak of the NFS root's private key impersonates
  every Pi. Acceptable for a demo fleet today; per-port keys (per-Pi
  directory on tweed, bind-mounted by hostname at boot) are a possible
  Phase 7 and would also make SSHFP per name.
- **Rate limiters and shared sources** — a classroom behind one IPv6 /64
  opening 30 sessions a minute is plausible; both meters are inventory
  knobs, not constants, and the log line shows when they bite.
- **Pi as an HTTP relay** (§3.2 residual risk) — root for everyone plus
  80/443 in and out means a Pi can proxy web traffic for a stranger. Bounded
  by the egress allow-list, the per-Pi connection budget, logging and the
  power-cycle reset; not prevented. If it is abused in practice the knob is
  `pi_egress_rate`, and the nuclear option is an explicit allow-list of
  destination hosts (deb.debian.org, pypi.org, github.com…) resolved by a
  periodic job into an nftables set.
- **Public authoritative DNS on tweed** — a new internet-facing service on
  the gateway; dnsmasq's auth mode is small and already in production on
  the upstream gateway for `welland.mithis.com`, queries are rate-limited per source and
  AXFR is restricted, but it is one more thing to keep patched.

## Sources

- `ansible/filter_plugins/port_vlans.py`, `tests/test_port_vlans.py`
- `ansible/roles/firewall/templates/nftables.conf.j2`, `tasks/main.yml`,
  `tasks/verify/main.yml`
- `ansible/roles/pxe/templates/ports.conf.j2`, `dnsmasq-base.conf.j2`
- `ansible/roles/vlan-ports/templates/*.j2`, `ansible/roles/netif/templates/*.j2`
- `ansible/roles/jump/`, `ansible/roles/fixpi/files/etc/ssh/sshd_config.d/password.conf`,
  `ansible/roles/fixpi/tasks/netboot.yml` (host keys), `userconf.yml`
- `ansible/inventory/host_vars/fpgas.online.yml` (uplink, `pib_network6_base`,
  `pib_domain`, `switches:`)
- fpgas.online-docs `docs/setup/network.md`, `gateway.md`, `sites/welland.md`
- fpgas.online-gw `origin/impl-api:src/fpgas_online_gw/boards.py`
- mithro/hetzner-ansible `inventory/group_vars/dns_servers/powerdns.yml`,
  `docs/dns-server.md`, `roles/zone_migration/`
- Live probes from an external IPv6 host, 2026-09-06.
- tweed (read-only, 2026-09-06): `certbot certificates`,
  `/etc/letsencrypt/renewal/welland.fpgas.online.conf`,
  `/etc/nginx/sites-enabled/{00-http-default,welland.fpgas.online}.conf`,
  `nft list chain inet filter {input,forward}`, `ss -lntp`,
  `dnsmasq --version` (2.91).
- Let's Encrypt docs: <https://letsencrypt.org/docs/rate-limits/>,
  <https://letsencrypt.org/docs/ipv6-support/>; PowerDNS BIND backend:
  <https://doc.powerdns.com/authoritative/backends/bind.html>.
