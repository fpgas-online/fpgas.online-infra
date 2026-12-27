# Checking the upstream network

**You have set up the router and want to see that each point works, before the first deploy and after it.** The
addresses are those of [the example site](../upstream-gateway.md#an-example-site).

You need a login on the gateway, and a computer that is really outside. Really outside means not on the site's network, not on its VPN, and
not on a list of addresses that the router always lets in. Such a list makes every check pass. The computer needs IPv6
for the IPv6 checks.

Keep tcp 22 closed until the first deploy: [why](ipv4.md#keep-ssh-closed-until-the-first-deploy).

> [!NOTE]
> An answer is shown here only once it has been seen through a real router. Rows marked **not seen yet** say in words
> what a good result looks like. These rows link the issue that tracks them: [infra issue 396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)
> for IPv4 and the gateway, [infra issue 387](https://github.com/fpgas-online/fpgas.online-infra/issues/387) for IPv6.

## Before the first deploy

### Ports, seen on the gateway

Watch the uplink on the gateway with `tcpdump`, and knock from outside. `tcpdump` sees a packet even if nothing on the
gateway answers it, so these checks work on a fresh Debian. Give the uplink its final IPv4 and IPv6 addresses first.

Outside you need `nc` from the package `netcat-openbsd`. If `nc` prints `invalid option`, it is another `nc` and sent
nothing. The commands here are for Linux. On the gateway: `sudo apt install tcpdump curl bind9-dnsutils`.

On the gateway (`eth-uplink` has its Debian name until the first deploy, see `ip -br address`):

```console
$ sudo tcpdump -ni eth-uplink 'tcp port 80 or tcp port 443 or port 8189 or tcp port 20722 or icmp6'
```

| Check | Outside, run | A good result on the gateway |
|---|---|---|
| tcp 80 forwarded | `nc -4 -vz -w 3 198.51.100.20 80` | a line for a connection attempt to port 80 of `192.0.2.10`. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |
| tcp 443 forwarded | `nc -4 -vz -w 3 198.51.100.20 443` | a line for a connection attempt to port 443 of `192.0.2.10`. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |
| tcp 8189 forwarded | `nc -4 -vz -w 3 198.51.100.20 8189` | a line for a connection attempt to port 8189 of `192.0.2.10`. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |
| udp 8189 forwarded | `echo x \| nc -4 -u -w 1 198.51.100.20 8189` | a line for a udp packet to port 8189 of `192.0.2.10`. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |
| A per-Pi port forwarded | `nc -4 -vz -w 3 198.51.100.20 20722` | a line for a connection attempt to port 20722 of `192.0.2.10`. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |
| tcp 443 over IPv6 (the same for 80 and one per-Pi port) | `nc -6 -vz -w 3 2001:db8:0:2100::1 443` | a line for a connection attempt to port 443 of `2001:db8:0:2100::1`. Not seen yet ([387](https://github.com/fpgas-online/fpgas.online-infra/issues/387)) |
| /56 routed to the gateway | `ping -6 -c 1 2001:db8:0:2102::7` | a line for a ping (an echo request) to `2001:db8:0:2102::7`. Not seen yet ([387](https://github.com/fpgas-online/fpgas.online-infra/issues/387)) |

`nc` and `ping` may report a failure, because nothing answers yet. Only the gateway's output counts here.

- **The source in the line** is the outside computer's address. If it is the router's, the router rewrites the source:
  see [The source address](ipv4.md#the-source-address).
- **A neighbour question for `2001:db8:0:2102::7`** in place of the ping: the router treats the prefix as its own LAN.
  It needs a route to `2001:db8:0:1::2`.
- **No line**: the packet did not reach the gateway. For the `ping` check, the router may also treat the prefix as its
  own LAN while a switch hides its question. Check the route first.
- **A per-Pi port that you do not pass on over IPv6** must be refused at once. If `nc` waits the full three seconds,
  the router drops it.

### The rest is closed

On the gateway, stop the first `tcpdump` and start:

```console
$ sudo tcpdump -ni eth-uplink 'tcp port 111 or tcp port 2049 or tcp port 10122'
```

10122 is the ssh port of switch 1's setup port when `setup_port` is 1. Add the setup port of every other switch
(20122 for switch 2, and so on). Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396) for IPv4, [387](https://github.com/fpgas-online/fpgas.online-infra/issues/387) for IPv6). From outside:

```console
$ for port in 22 111 2049 10122; do nc -4 -vz -w 3 198.51.100.20 $port; done
$ for port in 22 111 2049 10122; do nc -6 -vz -w 3 2001:db8:0:2100::1 $port; done
$ for port in 22 111 2049; do nc -6 -vz -w 3 2001:db8:0:1::2 $port; done
```

- The gateway must show **no line**. A line means that the router lets that port through.
- For port 22, a success from `nc` means that something answers. That is right only if you opened it on purpose. Over IPv4 it
  can be the router itself.
- Before the first deploy nothing answers on `2001:db8:0:2100::1`, so port 22 there always fails. Run that line again
  after the deploy.

### Names

From outside:

```console
$ dig +short A example.fpgas.online
198.51.100.20
$ dig +short AAAA example.fpgas.online
2001:db8:0:2100::1
```

Each prints the address of the [DNS table](ipv6-dns.md#dns). Seen at Welland, from a computer not on the site's
network, on 12 December 2026. For `gw.example.fpgas.online`, a `CNAME`, each command
first prints `example.fpgas.online.` and then the address.

### Port 80 for certificates

On the gateway, serve one file for as long as the check takes, then stop it with Ctrl-C:

```console
$ mkdir -p check/.well-known/acme-challenge
$ echo gateway > check/.well-known/acme-challenge/check
$ sudo python3 -m http.server 80 --bind :: --directory check
```

From outside, `curl -4 http://example.fpgas.online/.well-known/acme-challenge/check` should print the file's one word,
`gateway`. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)).

Over IPv6 this needs the address `2001:db8:0:2100::1`, which the first deploy sets. To check it earlier, add it for now
with `sudo ip address add 2001:db8:0:2100::1/128 dev lo`, use `curl -6`, and remove it with
`sudo ip address del 2001:db8:0:2100::1/128 dev lo`.

### Outgoing, on the gateway

`dig` is in the package `bind9-dnsutils`.

| Check | Command | A good result |
|---|---|---|
| Web | `curl -sS -o /dev/null -w '%{http_code}\n' https://ghcr.io/` | any number other than `000`. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |
| The Pis' DNS server | `dig +short @8.8.8.8 deb.debian.org` | at least one address. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |
| The same over tcp | `dig +tcp +short @8.8.8.8 deb.debian.org` | at least one address. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |
| Clock | `timedatectl` | the clock is synchronised. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |
| IPv6 | `ping -6 -c 1 deb.debian.org` | one packet received. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |

## After the first deploy

From outside. Run each command with `-4` and, if the site has IPv6, with `-6`.

| Check | Command | A good result |
|---|---|---|
| Port 80 | `curl -4 -sSI http://example.fpgas.online/` | `HTTP/1.1 301 Moved Permanently` and `Location: https://example.fpgas.online/`. Seen at Welland over both families, 12 December 2026 |
| Port 443 and the certificate | `curl -4 -sSL -o /dev/null -w '%{http_code}\n' https://example.fpgas.online/` | `200`, and no certificate error. Seen at Welland over both families, 12 December 2026 |
| A Pi's ssh port, with a Pi running on switch 2, port 7 | `ssh-keyscan -4 -p 20722 example.fpgas.online` | lines that hold the Pi's `ssh-` host keys. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |
| No password login on the gateway. **Run it at every site** | `ssh -4 -o ConnectTimeout=5 -o PubkeyAuthentication=no nobody@example.fpgas.online` | refused or timed out if port 22 is closed, else a refusal that offers only `publickey`. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |
| Low-delay camera | Open a board page in Chrome, and `chrome://webrtc-internals` in a second tab | a succeeded candidate pair with port 8189. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |

The first ssh connection asks to accept the host key: answer `yes`. If it asks for a password, close port 22 now.
Over IPv4 the answer can come from the router's own ssh. To see which machine it is, compare
`ssh-keyscan -4 -t ed25519 example.fpgas.online` with `/etc/ssh/ssh_host_ed25519_key.pub` on the gateway.

On the gateway:

| Check | Command | A good result |
|---|---|---|
| Renewal of certificates | `sudo certbot renew --dry-run` | every renewal succeeds. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)); the real renewals through Welland's router succeeded in October and November 2026, as the gateway's certbot log shows |
| Clock | `chronyc tracking` | the leap status is normal. Not seen yet ([396](https://github.com/fpgas-online/fpgas.online-infra/issues/396)) |

From a computer inside the site, if you chose a way for hairpin ([Clients inside the site](ipv4.md#clients-inside-the-site)):
open `https://example.fpgas.online/` and a board page.
