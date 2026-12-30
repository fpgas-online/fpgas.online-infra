# fpgas.online-infra

Ansible infrastructure-as-code for deploying and managing the [fpgas.online](https://fpgas.online) FPGA-as-a-Service platform.

## Overview

This repo contains the Ansible playbooks, inventory, and roles that configure:

- **Server (x86)**: Django web app, nginx, dnsmasq (DHCP/TFTP), NFS, PXE boot, camera streaming, web SSH
- **Raspberry Pis**: network-booted nodes, each connected to an FPGA board

## Architecture

<a id="pi-provisioning-via-nspawnsshd"></a>
### Pi Provisioning: CI builds the root, the server pulls it

Pi configuration is **baked into the NFS root**, not applied to running Pis. All packages,
services and configuration are in place before any Pi boots.

GitHub Actions builds that root on an arm64 runner (`.github/workflows/nfsroot-build.yml`).
It runs `ansible/ci-nfsroot.yml`, which installs the Pi roles into the root over Ansible's
`community.general.chroot` connection. It publishes the result as the OCI image
`ghcr.io/fpgas-online/nfsroot`. The rolling tag `bookworm-armhf` moves to a new image only
after a virtual Pi has netbooted it.

`site.yml` then pulls that image on the server and adds what belongs to the site: the `pi`
password, the keys and the host keys. See
[Updating the NFS root](docs/netboot/update-root.md) and
[What is in the NFS root](docs/netboot/root.md).

```
GitHub Actions (arm64)      Server (x86)                    Pi (ARM)
┌──────────────────────┐    ┌──────────────────────────┐    ┌──────────────────┐
│ ci-nfsroot.yml:      │    │ site.yml runs:           │    │ PXE boots from   │
│  1. Raspberry Pi OS  │    │  1. Server roles         │    │ server TFTP      │
│  2. fixpi            │    │  2. img pulls the image  │    │                  │
│  3. Pi roles, in a   │    │  3. fixpi adds the site  │    │ Mounts NFS root  │
│     chroot           │ ─▶ │     layer                │ ─▶ │ read-only +      │
│  4. Publish to GHCR  │    │  4. nfsroot_generation   │    │ overlayfs tmpfs  │
│                      │    │     tells the Pis        │    │                  │
└──────────────────────┘    └──────────────────────────┘    └──────────────────┘
```

### PXE Boot Chain

1. Pi powers on, ROM requests DHCP from dnsmasq
2. dnsmasq provides IP, TFTP server address
3. Pi fetches `bootcode.bin`, `kernel8.img`, DTB, initramfs via TFTP
4. Kernel boots with `root=/dev/nfs nfsroot=<server>:<path> overlayroot=tmpfs`
5. NFS root mounted read-only, overlayfs provides tmpfs write layer
6. All packages and services are already installed in the NFS root

### Packages

The roles install packages from other fpgas-online repos rather than embedding source code:

| Package | Source repo | Installed via |
|---------|------------|---------------|
| `fpgas-online-site` | [fpgas.online-site](https://github.com/fpgas-online/fpgas.online-site) | pip (on server) |
| `fpgas-online-poe` | [fpgas.online-poe](https://github.com/fpgas-online/fpgas.online-poe) | pip (on server) |
| `fpgas-online-setup-pi` | [fpgas.online-setup-pi](https://github.com/fpgas-online/fpgas.online-setup-pi) | apt (in the CI image build) |
| `fpgas-online-cam` | [fpgas.online-cam](https://github.com/fpgas-online/fpgas.online-cam) | apt (in the CI image build) |

## Prerequisites

- Python 3.11+ with [uv](https://docs.astral.sh/uv/)
- Ansible (installed via `uv sync`)
- SSH access to managed hosts
- The vault password, for hosts with vaulted variables

## Usage

### Deploy

Collections: `uv run ansible-galaxy collection install -r requirements.yml`.

Deploys and verification run whole playbooks, never with `--tags` or
`--skip-tags`; scope a run with `--limit` and `-e` only.

`ansible.cfg` supplies the inventory and `become`; the only thing to add is
the vault password for hosts with vaulted vars (tweed's switch communities):

```bash
export ANSIBLE_VAULT_PASSWORD_FILE=~/.config/fpgas-online/vault-pass

# Full deployment of tweed (server + its prebuilt Pi NFS root)
uv run ansible-playbook ansible/site.yml --limit fpgas.online

# Full deployment (every host)
uv run ansible-playbook ansible/site.yml
```

Web tier only (Django site, wssh, camera front end, tinytapeout.fpgas.online):

```bash
uv run ansible-playbook ansible/web.yml --limit fpgas.online
```

The Welland server (inventory host `fpgas.online`, hostname tweed) is reached
by its public name over IPv6 (`ansible_host: gw.welland.fpgas.online`) as the
dedicated `ansible` user with `become`, so the playbooks run from any machine
with IPv6 and the automation key; nothing on the network above the gateway is
needed. The first run from a machine learns the gateway's host key
(`ansible/ssh.cfg`, accept-new); compare it with the gateway's before trusting
it. Vault-encrypted host vars need `--vault-password-file`.

Who can log in to tweed and to the netbooted Pis, with which keys, how to add
or remove a person, and how to verify it: [docs/access.md](docs/access.md).

### Verify

Two verification playbooks check the deployment:

```bash
# Verify server setup (TFTP, NFS, dnsmasq, NFS root contents)
uv run ansible-playbook ansible/verify-server.yml

# Verify running Pi (NFS mount, overlayfs, services, packages, camera, FPGA)
# Run after Pis have booted, from the repo root. The inventory lists no Pis:
# name them by address, and name the gateway they boot from, through which
# they are reached (docs/gateway/deploy.md, "Check").
uv run ansible-playbook ansible/verify-pi.yml -i ansible/inventory -i 10.21.2.33, -e verify_pi_hosts='10.21.*' -e verify_pi_via=fpgas.online
```

A `verify-pi.yml` run that selects no Pi fails: it does not pass by checking
nothing. `--limit fpgas.online` selects no Pi. (`--start-at-task` skips that
check along with every other task before the one named.)

Both always run in full: no `--tags` or `--skip-tags`. verify-pi finds the
camera and the FPGA board on each Pi itself; a Pi without one passes and
says so, one whose camera or board is there but not working fails.

### Test (QEMU VMs)

The test suite verifies the production setup end-to-end without touching production
systems. It boots a Debian server VM, applies the same `site.yml` used on real servers,
PXE-boots a virtual Raspberry Pi from the resulting setup using patched QEMU from
[fpgas-online/rpi-qemu](https://github.com/fpgas-online/rpi-qemu) (BCM2838 GENET
ethernet emulation on `raspi4b`), and runs both verify playbooks. Only the inventory
differs between test and production. [docs/ci.md](docs/ci.md) says what each
CI job does, and what to do when one fails.

**What the end-to-end test covers:**

| Stage | Verified |
|-------|----------|
| `site.yml` | All server roles converge; the prebuilt Pi NFS root is pulled, extracted and given its site layer |
| `verify-server.yml` | Firewall, dnsmasq, TFTP layout, NFS exports, NFS root packages and config |
| Pi PXE chain | DHCP lease, TFTP (bootcode, kernel, DTB, initramfs), kernel handoff |
| Kernel boot | `root=/dev/nfs`, overlayroot `tmpfs` overlay, NFS client, systemd → `multi-user.target` |
| SSH reachability | `sshd` running on the Pi, reachable from the server via ProxyCommand |
| `verify-pi.yml` | Mounts, per-port address, services, packages, JTAG tools, camera/TT services, nfsroot-watchdog, and fleet registration with the server (the site's `/fleet/registry.json` lists the Pi registered from the current boot, heard from just now, and its fleet agent is still active after that read) |

**Run locally:**

```bash
# Install qemu-rpi packages
sudo install -d -m0755 /etc/apt/keyrings
curl -fsSL https://fpgas.online/rpi-qemu/rpi-qemu.gpg | sudo tee /etc/apt/keyrings/rpi-qemu.gpg > /dev/null
echo "deb [signed-by=/etc/apt/keyrings/rpi-qemu.gpg] https://fpgas.online/rpi-qemu/trixie/ ./" \
  | sudo tee /etc/apt/sources.list.d/rpi-qemu.list
sudo apt-get update && sudo apt-get install -y qemu-rpi-system-arm qemu-rpi-pxeboot

# Full run (server + Pi + both verify playbooks). --nfsroot-image names the
# prebuilt Pi root the server pulls: the rolling tag, or a CI run's tag.
uv run tests/vm/run_tests.py --phase all \
  --nfsroot-image ghcr.io/fpgas-online/nfsroot:bookworm-armhf

# Server phase only (faster iteration)
uv run tests/vm/run_tests.py --phase server --keep-vm \
  --nfsroot-image ghcr.io/fpgas-online/nfsroot:bookworm-armhf

# Debug: SSH into the running VMs after setup
uv run tests/vm/run_tests.py --phase all --ssh-to-server --keep-vm --nfsroot-image ...
uv run tests/vm/run_tests.py --phase all --ssh-to-pi --keep-vm --nfsroot-image ...
```

With KVM (used automatically when `/dev/kvm` is available) a full run takes
about 13-14 minutes; see CLAUDE.md's Testing section for where the time goes.

**CI:** `.github/workflows/vm-test.yml` runs the full end-to-end test on every push
to `main` and on pull requests. Serial logs are uploaded as an artifact on every run
(including failures) for post-mortem debugging.

As rpi-qemu increases emulation fidelity (virtual camera, virtual USB hub, etc.),
test coverage grows correspondingly.

## Host Groups

| Group | Hosts | Purpose |
|-------|-------|---------|
| `nbp` | `fpgas.online`, `ps1.fpgas.online` | Netboot Pi server: firewall, NFS, NFS root, PXE/DHCP |
| `uhubctl` | none | USB hub power control (for FPGA board resets) |
| `pig` | `fpgas.online`, `ps1.fpgas.online` | Web server: Django site, web SSH, camera stream server |

The CI image build has an inventory of its own, `ansible/inventory-ci-nfsroot`. There `nbp` is the
runner and `pi` is the root being built.

## Roles

| Role | Target | Purpose |
|------|--------|---------|
| `apt_client` | server | The server's own apt proxy settings |
| `netif` | server | Names the two network interfaces and gives the uplink to systemd-networkd |
| `automation_user` | server | The `ansible` account and its one key (hosts with `automation_user_manage`) |
| `operators` | server | One account with `sudo` per operator |
| `jump` | server | Restricted `pi` jump account (rbash, only `ssh`/`ssh-keyscan`, no sudo) so `ssh -o ProxyJump=pi@<gateway> pi@10.21.<sw>.<port>` reaches the Pis from outside |
| `sshd` | server | Public-key-only logins (hosts with `sshd_pubkey_only`) |
| `ssh_key_fetch` | server | Downloads people's public keys for the roles that need them |
| `lldp` | server | lldpd, which shows the switch port each interface is on |
| `firewall` | server | nftables firewall rules and the per-board port forwards |
| `vlan_ports` | server | One VLAN interface per switch port (hosts with `switches`) |
| `switch_vlans` | server | The switches' VLAN configuration (hosts with `switches`) |
| `nfs` | server | NFS server for Pi netboot filesystems |
| `apt_cache` | server | Package cache for the Pi NFS root |
| `pxe` | server | dnsmasq DHCP/DNS/TFTP for Pi network booting |
| `netconsole` | server | Receives the Pis' kernel logs |
| `img` | server, CI | Pulls the prebuilt NFS root image and extracts it; in CI, downloads and extracts Raspberry Pi OS |
| `fixpi` | server, CI | In CI, the boot configuration and users in the NFS root; on the server, the site layer (`pi` password, keys) |
| `nfsroot_generation` | server | Publishes a new generation after a root update, so the Pis reboot onto it |
| `server_user` | server | The account the site's services run as |
| `site` | server | Deploy Django web app (pip install, nginx, gunicorn, daphne) |
| `wssh` | server | Web SSH terminal (webssh) |
| `stream_server` | server | nginx-rtmp HLS streaming server |
| `mqtt` | server | MQTT broker the Pis register with (hosts with `fleet_broker`) |
| `webrtc` | server | Low-latency camera streams with mediamtx (hosts with `webrtc_additional_hosts`) |
| `ttsite` | server | tinytapeout.fpgas.online: board catalogue (words by USB serial; boards are found from the Pis' boot check reports), Commander embed bundle, nginx vhost + one internal serial-bridge location (hosts with `tt_boards`) |
| `uhubctl` | no host | USB hub power control for FPGA board resets |
| `nspawn_pi` | CI | Prepares the NFS root for apt in a chroot, and prunes its kernels afterwards |
| `fpgas_apt` | CI, in the NFS root | Adds the fpgas.online apt repositories |
| `cam_pi` | CI, in the NFS root | Installs the camera capture package |
| `onpi` | CI, in the NFS root | Installs the Pi environment setup package |

## Linting

- **yamllint**: blocking (zero errors)
- **ansible-lint**: blocking; pinned in `pyproject.toml`, run with `cd ansible && uv run ansible-lint`

## Related Repos

- [fpgas.online-site](https://github.com/fpgas-online/fpgas.online-site) -- Django web app
- [fpgas.online-poe](https://github.com/fpgas-online/fpgas.online-poe) -- PoE switch management
- [fpgas.online-cam](https://github.com/fpgas-online/fpgas.online-cam) -- Camera capture scripts
- [fpgas.online-setup-pi](https://github.com/fpgas-online/fpgas.online-setup-pi) -- Pi environment setup
- [fpgas.online-netboot-pi](https://github.com/fpgas-online/fpgas.online-netboot-pi) -- Netboot filesystem tools
- [fpgas.online-test-designs](https://github.com/fpgas-online/fpgas.online-test-designs) -- FPGA test designs
- [fpgas.online-tools](https://github.com/fpgas-online/fpgas.online-tools) -- Utility scripts
- [rpi-qemu](https://github.com/fpgas-online/rpi-qemu) -- Patched QEMU with RPi 4B GENET ethernet for testing

## License

Apache 2.0
