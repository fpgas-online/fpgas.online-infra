# What runs on a gateway, service by service

**You operate a site's gateway and want to know which service does what, which Ansible role installs it and which setting matters, so that you can find the cause of a fault or the place for a change.** The list of roles in the order `site.yml` applies them is on [The gateway host](../gateway.md#what-runs-on-the-gateway); this page has the detail.

## Boot and storage

- **dnsmasq** (`pxe`, `dnsmasq.service`) provides DHCP, TFTP and DNS on the Pi network. It runs `no-resolv` with an explicit upstream, so it is the network's resolver. It binds with `bind-dynamic` rather than `bind-interfaces`, so it survives the per-port VLAN interfaces that mostly have no carrier (welland's gateway had 88 on 6 October 2026, [Netboot and the NFS root](../netboot.md#the-boot-chain)). Its lease database is pinned to an absolute path. The `pxe` role writes its files in `/etc/dnsmasq.d/`:
  `base.conf` (the core options: the interface, `bind-dynamic`, the upstream) and `rpi.conf` (the Raspberry Pi
  boot options) on every gateway; `ports.conf` on a per-port gateway (one with a
  `switches:` list); `pibs.conf` and `switch.conf` on a legacy MAC-table one. On a per-port gateway it removes
  the legacy MAC-table files `pibs.conf` and `switch.conf`, and `local.conf`, a hand-written file from before
  the VLANs that no template makes: `local.conf` carries `bind-interfaces`, and dnsmasq refuses to start with
  both that and `bind-dynamic`. If
  dnsmasq will not start, look in the directory for a file the role did not write
  (`roles/pxe/tasks/main.yml`).
  On a per-port gateway it also writes `lease-events.conf`: dnsmasq runs `/usr/local/sbin/fpgas-lease-event` (as
  `nobody`) on every lease event and renewal. Each one goes to the site as a lease record
  (MQTT topic `fpgas/<fleet_site>/gw/lease` on the fleet broker; site and broker in `/etc/fpgas/lease-events.conf`).
  dnsmasq also runs it for each netboot file it has sent to a port, and the main ones (firmware, `config.txt`,
  `cmdline.txt`, kernel, initramfs) go out on `fpgas/<fleet_site>/gw/netboot`. The site's switches page says from them how far booting got on
  a port whose device never registers. The script never waits for the broker: it leaves the record on
  `/run/fpgas-gateway-publish.sock`, and the service `fpgas-gateway-publish` publishes it. With the broker down the
  service drops the oldest records rather than queue them without end, and says so in its journal.
  The verify play leaves a record of the kind `check` there and waits until it is back from the broker; the site
  ignores that kind.
  The same
  role installs `dnsmasq-utils`, `mosquitto-clients` and `/usr/local/sbin/fpgas-release-port-lease`, which
  releases one port's leases (`dhcp_release`, `dhcp_release6`) and checks the lease file. The site's account may run
  it, and only it through that rule, by `/etc/sudoers.d/fpgas-lease-release`. While that account also has
  `NOPASSWD:ALL` the rule is a rail against mistakes, not a security boundary
  (`roles/pxe/tasks/lease_events.yml`).
- **nfs-kernel-server and rpcbind** (`nfs`) export the read-only NFS roots, with `host=` in `/etc/default/nfs-kernel-server` set to the local NIC address (`eth_local_address`, `roles/nfs/tasks/main.yml`) so the export is not offered on the uplink.
- **chrony** (`pxe`, `chrony.service`) serves NTP to the Pi LAN: `/etc/chrony/conf.d/fpgas-lan.conf` allows `<pib_network>.0.0/16` (welland: `10.21.0.0/16`). dnsmasq advertises the gateway as the time source with `dhcp-option ntp-server`. The Pis can reach the internet, apart from a few refused ports and addresses ([What a board can reach](https://docs.fpgas.online/en/latest/user/board-network.html)). They are given no time server there (`roles/pxe/tasks/main.yml`), so without a LAN time source their clocks never leave the `fake-hwclock` date (rebuild record, entry C2-2).
- **netconsole-recv** (`netconsole`, `netconsole-recv.service`) stores the kernel log each Pi sends while it boots, one file per address in `/var/log/netconsole/`: [When a Pi does not boot](../netboot/not-booting.md).
- **apt-cacher-ng** behind nginx (`apt_cache`) is the site's package cache, where it is enabled.
- **The image pipeline.** `img` pulls the CI-built root image into the NFS root, and `fixpi` writes the site layer into it: [What is in the NFS root](../netboot/root.md).

## Network and logins

- **netif** (`systemd-networkd.service`) gives the two NICs their `eth-local` and `eth-uplink` names via MAC-matched systemd `.link` files and moves the uplink from `ifupdown` to systemd-networkd. It reboots once if a NIC still carries its installer-era name.
- **nftables** (`firewall`, `nftables.service`) carries the whole isolation policy; the role also installs `nmap` for probing it (`roles/firewall/tasks/main.yml`). See [Checking isolation](../network/isolation.md).
- **lldpd** (`lldp`, `lldpd.service`) advertises the gateway on every attached link and records what the switches advertise back, so the cabling can be confirmed rather than assumed (`lldpcli show neighbors`).
- **The per-port VLAN interfaces** (`vlan_ports`) are systemd-networkd `.netdev` and `.network` files, one pair per switch port, on the `eth-local` trunk. Stale `40-v*` files for ports no longer in the plan are removed. The role runs only on hosts that define `switches:`.
- **switch_vlans** installs the `fpgas-switch-setup` CLI into its own venv, renders `/etc/fpgas/switches.yml` and converges each switch: [Converging the switches](../network/switches.md).
- **The login accounts**, all described in [Accounts and logins](../access.md): `automation_user` keeps the `ansible` account trusting only the automation key (tweed only). `operators` creates the human operator accounts with passwordless sudo, keyed from their GitHub accounts (`https://github.com/<user>.keys`, through the `ssh_key_fetch` role, which stops the converge when a download yields no keys). `jump` builds the restricted `pi` jump account. `sshd` makes login public-key only (tweed only). The web tier's `server_user` role manages the account the site runs as (`admin` on tweed).

## Web tier

- **nginx** (`site`, from `nginx-extras`, `nginx.service`) is installed first in the play, because the later web roles write into `/etc/nginx`. The role owns the port-80 catch-all vhost that serves ACME challenges and redirects everything else to HTTPS, plus the location includes that route each Django app.
- **gunicorn** (`site`, `gunicorn.socket`, `gunicorn.service`) runs the Django site with the uvicorn worker class. nginx sends it every page request through `/run/gunicorn.sock`.
- **daphne** (`site`, `daphne.service`) serves the WebSockets: nginx sends them to its port 8085.
- **uvicorn** (`site`, `uvicorn.service`, port 8084) and `daphne.socket` (`/run/daphne.sock`) also start, but nginx sends nothing to either.
- **switch-poller** (`site`, `switch-poller.service`, per-port gateways with a fleet broker) runs fpgas.online-poe's
  `manage.py switch_poller` as the site's account. Every 2 s it reads each board port's link from the switches,
  publishes changes to the site (MQTT `fpgas/<fleet_site>/gw/port`), and releases the leases of a port whose link
  went down or that is down and still leased. It is `Type=notify` with a 120 s watchdog. It, gunicorn and the
  fleet consumer (`fleet-consumer.service`, which can power-cycle an Acorn's Pi: [Power-cycling a board](../network/power-cycle.md#at-welland)) read the
  switches and their communities from `/etc/fpgas/poe.env` (root, 0600) (`roles/site/tasks/switch_poller.yml`).
- **mosquitto** (`mqtt`, `mosquitto.service`, only where `fleet_broker` is true) is the message broker the Pis and the gateway report to. Registrations, leases and port changes reach the site through it.
- **fleet-watchdog** (`fleet_watchdog`, `fleet-watchdog.service`, per-port gateways, off unless the site sets
  `fleet_watchdog_enabled`; on at welland) power-cycles the switch port of a board that was up and did not come back.
  The test: the port draws power, its link is down, nothing answers a ping, and its link was up within the last 24 hours. A board
  whose link is up is never cut. How to turn it on and off: [the role's README](../../ansible/roles/fleet_watchdog/README.md).
- **fpgas-gw** (`gateway_api`, `fpgas-gw.service`, per-port gateways, off unless the site sets `gateway_api_enabled`)
  gives a web server on another machine the ports, the boards' console lines, the switching of power and the sending of
  files to boards, over HTTPS with a token: [the role's README](../../ansible/roles/gateway_api/README.md).
- **redis** (`site`, `redis-server.service`; the role installs the Debian `redis` package without naming a unit, and its own verify tasks assert `redis-server.service`) backs the `channels_redis` layer the live Pi status page uses.
- **certbot** (`site`; the role writes no unit of its own, renewal is whatever the installed certbot ships, and on tweed that is the snap build) obtains the TLS certificate: [Certificates and the web at welland](certificates.md).
- **webssh** (`wssh`, `wssh.service`) runs in its own venv as the system user `wssh` (created by `firewall`, whose output chain lets that user connect only to the boards' port 22 and answer nginx on loopback). webssh listens on `127.0.0.1:8888`, with an nginx include that publishes the browser terminal at `/wssh/`.
- **nginx-rtmp** (`stream_server`, `nginx-rtmp.service`, an nginx of its own on port 1935, never reloaded: a reload would strand the connected cameras on its old worker, out of reach of mediamtx, infra issue 203) takes the RTMP feeds the Pis push and republishes them as HLS. The web nginx (`nginx.service`, with the fancyindex module) serves those files. The HLS files are on disk, in `/srv/streams/hls/source`, because the rewind window is too large for a tmpfs (`roles/stream_server/tasks/back.yml`).
- **mediamtx** (`webrtc`, only where `webrtc_additional_hosts` is defined) serves the low-latency WebRTC picture. It pulls a camera's stream from nginx-rtmp while someone watches. Viewers must reach its media port, 8189 (UDP and TCP), from outside.
- **The Tiny Tapeout site** (`ttsite`, only where `tt_boards` is defined) loads the board catalogue into Django, pins the Commander embed bundle by version and SHA-256, and renders the `tinytapeout.fpgas.online` vhost. One WebSocket location in that vhost serves every board: Django looks up which Pi reported the board and tells nginx its address (`roles/ttsite/templates/ws-board.conf.j2`).

The Django application itself is [The web application](https://docs.fpgas.online/en/latest/setup/webapp.html); the Tiny Tapeout catalogue and daemon are [The Tiny Tapeout stack](https://docs.fpgas.online/en/latest/setup/tinytapeout.html).

## USB hub power

**uhubctl** plus a udev rule for the D-Link DUB-H7 (USB ID `2001:f103`), which sets the hub's device node to mode 0666 and chmods its per-port `disable` attributes so an unprivileged user can cut power to one port (`roles/uhubctl/templates/udev/52-uhubctl.rules.j2`). This is the USB-side counterpart to [PoE power control](../network/power-cycle.md). On the current inventory the `uhubctl` group is empty, so it applies to no host.
