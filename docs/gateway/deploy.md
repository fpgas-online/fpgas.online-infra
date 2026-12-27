# Deploying to a gateway

**You operate the fleet and want to deploy fpgas.online-infra's `main` to welland's gateway, tweed, and check
that it worked.** A deploy that changes the NFS root reboots every Pi ([Updating the NFS
root](../netboot/update-root.md)); visitors use the boards at any time, so say beforehand when you deploy.

## What you need

- A checkout of [fpgas.online-infra](https://github.com/fpgas-online/fpgas.online-infra) at `origin/main`, with
  `uv`.
- The automation key at `~/.ssh/fpgas.online-ansible` (mode 0600), with its public half beside it as
  `~/.ssh/fpgas.online-ansible.pub`. It is the one key the gateway's `ansible` account trusts; its private
  half is vaulted in `host_vars/fpgas.online.yml` (`ansible/ssh.cfg`'s comment says how).
- The vault password, in a file you point `ANSIBLE_VAULT_PASSWORD_FILE` at (the README's example path is
  `~/.config/fpgas-online/vault-pass`).
- An operator login on the gateway ([Accounts and logins](../access.md)), for the reads below.
- IPv6: Ansible reaches the gateway as `gw.welland.fpgas.online`. The first run learns the gateway's host key
  into `~/.config/fpgas-online/ansible_known_hosts`; compare its fingerprint with the gateway's own, read
  through your login: `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`.

## 1. Before: read what is there

```console
$ cd fpgas.online-infra && git fetch origin && git switch --detach origin/main
$ export ANSIBLE_VAULT_PASSWORD_FILE=~/.config/fpgas-online/vault-pass
$ uv run ansible-galaxy collection install -r requirements.yml
$ # the gateway's checks now, to compare with afterwards
$ uv run ansible-playbook ansible/verify-server.yml --limit fpgas.online
$ # the NFS root image the gateway serves now
$ ssh <you>@gw.welland.fpgas.online cat /srv/nfs/rpi/bookworm/.image-digest
```

If that file does not exist, a root is being copied at this moment, or the last copy did not finish. Ask whoever
deploys, or run `pgrep -a rsync` on the gateway. If a copy is running, wait for that run to end: do not start a
second one. If none is, stop here and follow
["If the run fails part-way"](../netboot/update-root.md#if-the-run-fails-part-way).

If the file is there, pin that same digest in step 3 below to keep the image the Pis run. The file holds
`sha256:` and 64 hex digits, and that whole text is `<digest>` in the commands below. The Pis still reboot if any file
in the root changes: the end of the run bumps the generation when a file changed (`roles/nfsroot_generation`),
and the `fixpi` role writes the site layer into the root on every run, so a change on `main` to that layer reboots
every Pi. You cannot see this beforehand: under `--check` the task that decides it is skipped. After the run, the
task "Show what changed in the Pi NFS root" says whether the generation was bumped and why. It ends the play
"Update the Pi NFS root"; two more plays follow it, so look for it above the end of the output. If the Pis must
not reboot (someone is using a board), set `-e nfsroot_generation_bump=never` and power-cycle later
(`roles/nfsroot_generation/README.md`): until then the running boards keep stale file handles on the changed
files, so they may fail on them until they are power-cycled. Any other
digest is a root update ([Updating the NFS root](../netboot/update-root.md)).

## 2. If the change touches the firewall: preview first

The `firewall` role (`roles/firewall/tasks/main.yml`):

- writes `/etc/nftables.conf` only if `nft -c -f` accepts it (`validate`), so a file that does not parse stops
  the converge there and the running rules stay up;
- keeps `nftables.service` enabled and started, and never restarts it. Debian's unit stops with
  `nft flush ruleset` (`ExecStop`), so a restart leaves the
  gateway with no filter and no NAT until the start;
- when the file changed, reloads the unit straight after writing it (`ExecReload=/usr/sbin/nft -f
  /etc/nftables.conf`). The template begins with `flush ruleset`, so the flush and the new rules are one atomic
  `nft -f` transaction. The reload is a task, not a handler, so a later role failing cannot leave the new file
  unloaded.

A file that parses can still be wrong. Preview the run and read the rendered firewall file before the real one:

```console
$ uv run ansible-playbook ansible/site.yml --limit fpgas.online --check --diff \
    -e img_nfsroot_image=ghcr.io/fpgas-online/nfsroot@<digest>
```

SSH surviving tells you nothing: both templates accept it unconditionally on the input chain.

## 3. Deploy: the whole playbook

A deploy runs the whole playbook, scoped only with `--limit` (which host) and `-e` (a pinned value); never
`--tags` or `--skip-tags`. The playbooks carry no tags, so a run with `--tags` runs none of the roles.

```console
$ uv run ansible-playbook ansible/site.yml --limit fpgas.online \
    -e img_nfsroot_image=ghcr.io/fpgas-online/nfsroot@<digest>
```

`ansible.cfg` supplies the inventory (`ansible/inventory`) and `become`. Without `-e img_nfsroot_image=…`
the run pulls the rolling tag, which may have moved, and so may update the root.

The web tier alone, without the server roles or the root:

```console
$ uv run ansible-playbook ansible/web.yml --limit fpgas.online
```

`web.yml` installs the tip of fpgas.online-site's `main`, with the package versions that its `gateway-requirements.txt`
names, and nothing newer: a merge in fpgas.online-poe or rpi-hwid reaches a gateway through a pull request in
fpgas.online-site ([What a deploy does](https://github.com/fpgas-online/fpgas.online-site/blob/main/docs/webapp/deploy.md)).
Only what differs is installed. When that, or a setting, changed something, gunicorn, daphne and uvicorn restart, so the
new code is served; a run of unchanged code restarts nothing, unless the run before it broke off, when it restarts
them all. The host's `local_settings.py`, which holds the
production settings, is created once and never overwritten.

A new wheel means new code and templates. The running `gunicorn`, `daphne` and `uvicorn` keep serving the old
versions until they are restarted. So the task after the install notifies the "Restart django services" handler,
which restarts all three. It also notifies "Restart fleet-consumer" and "Restart switch-poller".
The way back is a run with `-e site_version=<commit>`, the whole hash of an older commit that has a
`gateway-requirements.txt`; it brings back that commit's package versions too. The database is not taken back. The next
run without it installs `main` again.

## 4. Check

```console
$ uv run ansible-playbook ansible/verify-server.yml --limit fpgas.online
```

`verify-server.yml` runs every server role's own checks, then the per-port checks where `switches:` is
defined, the web tier's, and the NFS root's contents. It fails while an NFS root update lock is held. Compare
it with step 1: a check that failed before will fail again.

`verify-pi.yml` checks the running Pis, named by address. The site inventory lists none, so give the
addresses as a second inventory, select them, and name the gateway they boot from:

```console
$ uv run ansible-playbook ansible/verify-pi.yml -i ansible/inventory -i 10.21.2.33,10.21.1.17, \
    -e verify_pi_hosts='10.21.*' -e verify_pi_via=fpgas.online
```

- Run it from the repository's root: ansible's ssh settings are `-F ansible/ssh.cfg`, a relative path.
- `-i ansible/inventory` loads the gateways. The fleet registration, the pi password, the Orange Pi rows and
  the jump account's hop are checked against the gateway's own settings.
- `-e verify_pi_via=fpgas.online` names that gateway (ps1's is `ps1.fpgas.online`). It also reaches each Pi
  through it, as the `ansible` account with the automation key: the Pi network, `10.21.0.0/16`, is routed only
  on the gateway. The hop to the gateway uses the gateway's own inventory settings: welland's log in as
  `ansible`; ps1's inventory sets no `ansible_user`, so that hop logs in as your own user name.
- The run fails before connecting:
  - with no gateway in the inventory;
  - with two gateways and none named;
  - when `ansible_ssh_common_args` ends in an option with no value. A `-e 'ansible_ssh_common_args=-o ProxyJump=…'`
    without inner quotes is parsed as key=value pairs and leaves a bare `-o`, which kills ansible's worker
    ("A worker was found in a dead state"); `verify_pi_via` replaces it.
- A run that selects no Pi, `--limit fpgas.online` for example, fails too.

The VM test runs `verify-pi.yml` this way as well, through its virtual gateway (`tests/vm/run_tests.py`).

`verify-server.yml` has three plays, one per group. The `nbp` play first runs each server role's own `verify/` tasks.
The roles are `apt_client`, `automation_user`, `operators`, `jump`, `sshd`, `lldp`, `firewall`, `nfs`, `img`, `fixpi`,
`nspawn_pi`, `pxe`, `netconsole` and `apt_cache`. After them come `fleet_watchdog`, where `switches` is defined, and
`gateway_api`. On hosts with `switches:` the play then asserts the per-port state. That is a `v*` interface
in `networkctl list`, `dnsmasq --test` clean, the `forward` chain at `policy drop` and `ports.conf` present. Finally it
asserts that the NFS root really contains what the Pis need.
The `uhubctl` play runs that role's verify tasks. The `pig` play verifies the web tier: `server_user`, `site`, then `ttsite`
where `tt_boards` is defined, then `wssh`, `stream_server` and, where it is switched on, `webrtc`.

Some of the server's roles have no `tasks/verify/` directory: `netif`, `vlan_ports`, `switch_vlans`, `mqtt`,
`nfsroot_generation` and `ssh_key_fetch`. The per-port network is covered only by the inline assertions in the `nbp` play, and
nothing checks the NIC naming or the switch converge directly.

**A reinstalled host.** `ansible/ssh.cfg` gives the automation its own `known_hosts` with
`StrictHostKeyChecking accept-new` (a new host is learned, a changed key is refused) and `IdentityAgent none`
(a hung forwarded agent would otherwise stall every connection). After a deliberate reinstall, run this before the
next `site.yml`. It removes the old key, scans the new one and pins it:

```console
$ uv run ansible-playbook ansible/refresh-known-hosts.yml
```

The file is separate from the host-wide one the site's network tooling generates. The
playbook re-scans with retries while the host finishes booting (plain `ssh-keyscan`, never `-H`, because hashed names
break the `known_hosts` module). It runs with `become: false` on purpose: it manages the control node's own files,
and a root-owned `known_hosts` stops the user's ssh appending anything later (rebuild record, P2-2 and P2-9). By default it
rekeys the gateway, over IPv6. For other hosts give `rekey_hosts` and, for IPv4, `rekey_keyscan_family=-4`. The scan runs
from the control node, so a host that is only reachable through the gateway cannot be rekeyed this way.

## Testing without hardware

How CI builds the Pi root itself is on [How the root is built](../netboot/root.md#the-ci-inventory).

The whole gateway can be tested with no site at all. `tests/vm/` boots a Debian VM, applies the same
`site.yml`, PXE-boots a virtual Raspberry Pi from it with the patched QEMU of
[fpgas-online/rpi-qemu](https://github.com/fpgas-online/rpi-qemu), and runs both verify playbooks. CI runs it
on every pull request and every push to `main` (`.github/workflows/vm-test.yml`).

The patched QEMU adds BCM2838 GENET ethernet emulation to the `raspi4b` machine; only the inventory differs from
production. A full run takes roughly two hours under TCG, less when `/dev/kvm` is available, and CI uploads the
serial logs as an artifact whether it passed or failed.

> [!NOTE]
> The 2026-04-04 QEMU testing design and plan
> ([design](https://github.com/fpgas-online/fpgas.online-infra/blob/main/docs/superpowers/specs/2026-04-04-qemu-vm-testing-design.md),
> [plan](https://github.com/fpgas-online/fpgas.online-infra/blob/main/docs/superpowers/plans/2026-04-04-qemu-vm-testing.md))
> describe a different arrangement: a generic `qemu-system-aarch64 -machine virt` guest booting through EDK2 UEFI
> firmware to `grubaa64.efi` and a TFTP `grub.cfg`, with the `pxe` role serving an architecture-tagged `dhcp-boot`
> beside the real Pi path. That is not what runs. The harness emulates a real Pi and drives the real `bootcode.bin`
> chain, so the test exercises the production boot path rather than a parallel one.
