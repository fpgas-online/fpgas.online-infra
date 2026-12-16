# apt_cache

apt-cacher-ng on the gateway, served as `https://apt.<domain_name>`
(`apt.welland.fpgas.online` on tweed), so that every apt fetch by the Pi NFS
root is cached locally instead of re-downloaded from the internet on every
rebuild.

- Design: `docs/superpowers/specs/2026-09-08-tweed-apt-cache-design.md`
- Plan: `docs/superpowers/plans/2026-09-13-tweed-apt-cache.md`

## What it does

Runs in the `nbp` play of `site.yml`, after `img` and before `fixpi`.

1. Installs apt-cacher-ng and writes `/etc/apt-cacher-ng/zzz_override.conf`
   (port, optional `BindAddress`, optional upstream `Proxy`, one `Remap-` per
   entry in `apt_cache_remaps`) plus one `backends_<name>` file per remap.
   The package's own `acng.conf` is diverted (`dpkg-divert --local
   --rename`, to `apt_cache_package_conf_diverted`, where package upgrades
   then install theirs) and replaced by `templates/acng.conf.j2`: the
   package's settings with only the stock `/debian` and `/debian-security`
   remaps (acng cannot take a remap away in another file). A request under
   any other stock path (`/ubuntu`, `/kali`, `/gentoo`, ...) is refused. The role writes the `/debian`
   remap's backend (`backends_debian`, from `apt_cache_debian_backend`).
   The report page's actions need `AdminAuth` credentials, which the first
   converge makes on the gateway (`apt_cache_admin_auth_file`, readable by
   root and acng's group only); the package's daily cron job uses them to run
   expiration. To run expiration by hand, as root on the gateway, run the cron
   job's own command: `/usr/lib/apt-cacher-ng/acngtool maint -c
   /etc/apt-cacher-ng SocketPath=/var/run/apt-cacher-ng/socket`. verify never
   runs it. The cache directory keeps only the entries of the
   remaps in `apt_cache_kept_entries` and acng's own `_*` entries; the
   converge removes anything else.
2. Installs nginx and renders `/etc/nginx/sites-enabled/<apt_cache_host>.conf`:
   ACME http-01 on port 80, TLS on 443 (v4 and v6) proxying to acng.
3. Requests a certificate with `certbot certonly --webroot`, but only once the
   name resolves (see Prerequisites).
4. Publishes the fact `apt_cache_url` and renders the NFS root's
   `sources.list` and `sources.list.d/raspi.list` from it.

`apt_cache_url` is what every client derives its source from:

| State | `apt_cache_url` |
|---|---|
| `apt_cache_enabled: false` | `""`, so clients keep their upstream URLs |
| certificate present | `https://<apt_cache_host>` |
| otherwise | `http://<eth_local_address>:3142`: still cached, needs no DNS or certificate |

Clients: this role (Raspbian, Raspberry Pi archive), `fixpi` (the Debian armmp
source and its keyring), `fpgas_apt` (via `hostvars[groups['nbp'][0]]`), and
`pxe` (a dnsmasq `host-record` so running Pis resolve the name to the gateway).

## Adding a repository

The cache fetches only from the backends its remaps name (`ForceManaged: 1`):
a request for any other host, as a path under the cache or as a proxy request,
is answered `403 Forbidden file type or location`. It follows no redirect
itself (`RedirMax: 0`) and opens no CONNECT tunnel (`PassThroughPattern`
matches nothing). So **a repository without a remap cannot be fetched at
all**. To add one:

1. Add an entry to `apt_cache_remaps` (`name`, `path`, `aliases`, `backend`,
   `probe`). Use the canonical backend URL, never one that redirects.
2. Point the client at `{{ apt_cache_url }}/<path>/`.

`verify/main.yml` fetches every remap's probe through the cache, asks for the
hosts in `apt_cache_refused_probes` and for a CONNECT tunnel and expects each
to be refused, and fails if any `deb` or `URIs:` line in the NFS root does not
start with `apt_cache_url` or names a path under it that no remap serves. It checks that the package's `acng.conf` is diverted and is the one
the template was made from (`apt_cache_package_conf_sha256`; when the package
changes it, update the template and the hash), that unattended-upgrades, if
installed, runs with `--force-confold` in `DPkg::Options` (otherwise it would
hold back apt-cacher-ng upgrades that change `acng.conf`; the role does not set
this option, which applies to every package), that no configuration file but
`apt_cache_admin_auth_file` sets `AdminAuth` and that none names a remap
that is not kept (file and remap names only, never a value), reads acng's
settings back (`acngtool printvar`), asks for the report page's count (`apt_cache_report_check`, which
changes and fetches nothing) without the credentials and expects `401`, and
with them, through `acngtool` as the cron job sends them, and expects `200`.
It checks that the cron job is on, and that the last maintenance report
(`maint_*.log.html` in acng's log directory) newer than the credentials
names only cache paths under kept remaps and no address; with no such report
yet it passes with a note. It never starts an expiration. The VM test asks
the same of the cache from the virtual Pi, the count without credentials
included, then runs `apt-get update` over every source of the root and fails
on any error or warning but one (`KNOWN_WARNING`, by its full text: the root
keeps the Raspbian key in `/etc/apt/trusted.gpg`), and downloads one package (`raspi-config`) from the
Raspberry Pi archive (`tests/vm/apt_cache_check.py`).

## Prerequisites (outside this repo)

- **Public DNS**: an `apt.welland.fpgas.online` record in the fpgas.online zone
  on ns1, pointing at welland's public address (as `welland.fpgas.online`
  does). The upstream router already forwards `*.welland.fpgas.online`, both http and SNI
  https, to tweed, so nothing else is needed for http-01 or for clients.
  Until the record exists the converge prints a warning and clients use the
  plain-http address. The first converge after it exists issues the
  certificate and moves every client to https.

## Operational notes

### Range hazard (GitHub Pages remaps: `fpgasonline`, `fpgatools`, `nfsrootwatchdog`, `rpihwid`, `rp1jtag`)

GitHub Pages answers `Range` requests with `200` and the full body. If a
cached file is shorter than upstream's `Content-Length` but carries the same
`Last-Modified` (an interrupted fetch, or content replaced in place), acng
tries to resume, gets a `200`, and serves clients
`503 Server reports unexpected range` for that path until the file **and its
`.head`** are deleted from `/var/cache/apt-cacher-ng/<remap name>/`.
`verify-server.yml` fetches a Release file through every remap, so this shows
up there.

### Chaining to the upstream router's cache (`apt_cache_upstream_proxy`)

Setting `apt_cache_upstream_proxy: http://10.99.21.1:3142` sends every fetch
through the upstream router's apt-cacher-ng. The http upstreams (raspbian, raspberrypi,
debian) work. The https ones (fpgasonline, fpgatools, nfsrootwatchdog, rpihwid) **fail**: acng reaches an
https backend through a proxy with CONNECT, and the upstream router's acng refuses it
(`503 CONNECT denied (ask the admin to allow HTTPS tunnels)`, tested
2026-09-13). The default is empty, i.e. direct.

### `--limit`

The `pi` play reads `apt_cache_url` from the gateway host, so a run
limited to the `pi` host alone (without `fpgas.online`) falls back to the
upstream URL and rewrites `apt.list` back to upstream. Include the
gateway in the limit: `--limit fpgas.online,pi`.

### The cache is on the rebuild path

A stopped or broken acng breaks apt for the NFS root, and with it converges.
To take the cache out of the path, set `apt_cache_enabled: false` and
converge: every client, including the two NFS root files this role renders,
reverts to its upstream URL.
