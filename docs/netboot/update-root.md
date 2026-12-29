# Updating the NFS root

**You want to put a new NFS root on welland's gateway and have every Pi run it, and to be able to go back.**
You need a checkout of [fpgas.online-infra](https://github.com/fpgas-online/fpgas.online-infra), its
automation key, the vault password, and IPv6 to reach the gateway. Every Pi reboots during an update, so
anyone using a board loses their session; visitors use the boards at any time, which is expected. ps1's
gateway does not take its root this way ([The ps1 gateway and switch](https://docs.fpgas.online/en/latest/sites/ps1-gateway.html)).

## How the root is built

Nothing is built on the gateway. CI builds the root on an arm64 runner (`ansible/ci-nfsroot.yml`), boots a
virtual Pi from it in the VM test, and publishes it as an image, `ghcr.io/fpgas-online/nfsroot`. The rolling
tag `bookworm-armhf` moves only after a virtual Pi has netbooted that exact image, and never backwards. A scheduled run
keeps the tag within about six hours of the repositories' packages.

On the gateway the playbook's `img` role pulls the image and copies its `boot/` and `root/` into
`/srv/nfs/rpi/bookworm` with rsync, recording the image's digest in `/srv/nfs/rpi/bookworm/.image-digest`.
That file is removed before the copy and written after it, so without a run in progress a missing file means
that the last copy did not finish.
The `fixpi` role then adds what belongs to the site and is never in the image: the `pi` password, the
`authorized_keys` files, the SSH host keys and the rest of [the site layer](root.md). Then `nfsroot_generation`
bumps a generation number in the root if any file changed.

## 1. Before: record what is there

Write down the digest the gateway serves now, so you can go back, and which Pis are up, with their check
results, so you can compare after. If the digest file does not exist, a root is being copied right
now or the last copy did not finish: go to [If the run fails part-way](#if-the-run-fails-part-way).

```console
$ ssh <you>@gw.welland.fpgas.online cat /srv/nfs/rpi/bookworm/.image-digest
$ # the Pis that answer: the gateway's neighbour entries on the per-port interfaces
$ ssh <you>@gw.welland.fpgas.online "ip -4 neigh show | grep -E ' dev v2[0-9]+ ' | grep -v FAILED"
```

Then run `verify-pi.yml` on those addresses (step 5) and keep its output. Run it from the commit the served root
was deployed with, not from today's `main`. A check that the served root does not meet yet stops the run on
every Pi, and the checks after it are skipped.

## 2. Choose the image and pin it

Deploy the image the rolling tag `bookworm-armhf` points to: CI has netbooted a virtual Pi from it. The tags
`ci-<run>` are every CI build, tested or not. List the newest versions with their tags and take the digest of
the one tagged `bookworm-armhf`:

```console
$ gh api "orgs/fpgas-online/packages/container/nfsroot/versions?per_page=40" \
    --jq '.[] | "\(.name) \(.metadata.container.tags | join(","))"' | grep -E '[ ,]bookworm-armhf(,|$)'
```

The line starts with the digest, `sha256:` and 64 hex digits. That whole text is `<digest>` in step 3.

## 3. Run the whole playbook

From the fpgas.online-infra checkout, on a branch that is `origin/main`. `ansible.cfg` supplies the
inventory (`ansible/inventory`), which names the welland gateway `fpgas.online` and reaches it as
`gw.welland.fpgas.online` over IPv6. The run is the whole playbook, scoped only with `--limit` and `-e`; never
`--tags` or `--skip-tags`:

```console
$ export ANSIBLE_VAULT_PASSWORD_FILE=<your copy of the vault password>
$ uv run ansible-playbook ansible/site.yml --limit fpgas.online \
    -e img_nfsroot_image=ghcr.io/fpgas-online/nfsroot@<digest>
```

Write down the commit you run this from: the checks before the next update, and after going back, are run from it.

Without `-e img_nfsroot_image=…` the run pulls the rolling tag, which may have moved since you looked. A run that
changes the root took about half an hour at welland in October 2026.

### If the run fails part-way

First make sure that no run is still going: ask whoever deploys. `pgrep -a rsync` on the gateway shows a copy in
progress, but not the other steps of a run.

The root may now be half old and half new. The update lock stays on it on purpose: for 24 hours no Pi reboots
itself into it. A Pi whose power is cycled does boot from it, so cycle none, and repeat the run soon.
`verify-server.yml` fails while the lock exists.

Fix the cause, then run the whole playbook again (the command above):

- **To go on,** pin the same digest as the failed run; it is in the command of that run. If you do not know it and
  `.image-digest` is missing, take the image from step 2: any image is then copied whole.
- **To go back,** pin the old digest, the one you wrote down in step 1. But first check every run that
  failed since the last good one. Each must have come from a checkout with the task "Forget the extraction stamp until the copy is
  complete" in `roles/img/tasks/extract.yml`. If one did not, or you do not know, go on first, until a run ends without
  an error, and go back after that. Otherwise the run may copy nothing and release the half-made root to the Pis
  (#370).

If nobody wrote the old digest down, look for `img_nfsroot_image` in the command of the last good run: in the notes
of that deploy, or in the shell history of whoever ran it. If you do not find it, do not guess: go on to the new
image.

## 4. Every Pi reboots

When the root changed, every Pi's `nfsroot-watchdog` sees the new generation and reboots at its own time:
`420 s + slot × 20 s` after the generation, where the slot comes from its port, `(switch − 1) × 48 +
(port − 1)`. At least five minutes before, it warns on its console, on every logged-in terminal (the web
terminal too) and in the journal. A two-switch site is through in about 40 minutes.

To have a board back sooner, power-cycle its port ([Power-cycling a board](../network/power-cycle.md)).

A Pi 3B+ of revision 1.4 hangs in its boot firmware on about one boot in three. It hangs at its own restart and after
a power cycle alike ([nfsroot-watchdog issue 15](https://github.com/fpgas-online/nfsroot-watchdog/issues/15)). A hung
board answers no ping, its port draws about 1.9 W and its link is down. The gateway's watchdog cycles such a board by itself, but not in
the hour after the new generation ([Power-cycling a board](../network/power-cycle.md), "By the gateway's watchdog").

What two updates at welland showed. The releases were at 00:17 on 23 December 2026 and at 00:13 on 24 December
(ACDT). The per-board times are in
[fpgas.online-infra PR 447](https://github.com/fpgas-online/fpgas.online-infra/pull/447), and the counts in
[the revision 1.4 plan](../superpowers/plans/2026-12-20-pi3bplus-rev14-firmware-hang.md) ("How often"):

- Every board that hung at its restart was a Pi 3B+ of revision 1.4. Welland has six of them, and two of the six hung
  each time: `Pi 3 Model B+ 1 GB 00000000c7fd25ca` both times, `Pi 3 Model B+ 1 GB 00000000c7af9bdc` the first time
  and `Pi 3 Model B+ 1 GB 0000000097271860` the second. No revision 1.3 board, Pi 4 or Pi 5 hung.
- The watchdog brought each hung board back by itself. Its first cycles came 69 minutes after the release on
  23 December and 66 minutes after it on 24 December. Each cycle holds the power off for 30 s. A hung board needed
  one, two or three cycles, about 15 minutes apart; the watchdog's limit at welland was five cycles then. No hung
  board was cycled by hand.
- The other boards were back between about 10 and 41 minutes after the release. The hung boards were back between
  1 h 8 min and 1 h 38 min after the release. A board that needs more cycles takes about 15 minutes longer for each.

Cycle a hung board by hand only while the watchdog is off
([the role's README](../../ansible/roles/fleet_watchdog/README.md)), or after it has given that port up.
`journalctl -u fleet-watchdog` on the gateway then names the port, with "Needs on-site attention". Cycle the port, and
cycle it again each time the board still shows 1.9 W with no link 3 minutes after a cycle. One cycle is often not
enough.

To keep one board from rebooting (a JTAG session, say): `sudo nfsroot-watchdog inhibit` on the board, until it
next reboots or `nfsroot-watchdog release`. `nfsroot-watchdog status` on a board says what it plans.

## 5. Check

```console
$ uv run ansible-playbook ansible/verify-server.yml --limit fpgas.online
```

For `verify-pi.yml`, name the Pis by address, as found in step 1: the inventory lists none. Put one address for
each Pi you wrote down in place of `<address-1>,<address-2>,`, each followed by a comma, even a single one; the
trailing comma matters. `10.21.*` is not a placeholder: it is the pattern of the site's Pi network, which selects
those addresses. They are reached through their gateway ([Deploying to a gateway](../gateway/deploy.md#4-check)
says how):

```console
$ uv run ansible-playbook ansible/verify-pi.yml -i ansible/inventory -i <address-1>,<address-2>, \
    -e verify_pi_hosts='10.21.*' -e verify_pi_via=fpgas.online
```

`verify-server.yml` checks the gateway and the root's contents; `verify-pi.yml` checks each running Pi: its
mounts, address, services, packages, JTAG tools, camera and board. A `verify-pi.yml` run that selects no Pi
fails rather than passing. Compare with the results from step 1: a board that failed before will fail again.

## To go back

Run step 3 again with the digest you wrote down in step 1. The run copies that image's files over the root and bumps
the generation, so the Pis reboot onto it the same way. Check them with `verify-pi.yml` from the same commit as in
step 1. Going back has not been done at welland yet: every update so far went forward.
