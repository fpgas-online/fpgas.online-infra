# nfsroot_versions: one directory per version of the Pi NFS root

> **Not switched on at any site yet.** `nfsroot_versioned` is false at welland and at ps1
> (`group_vars/all/srv.yml`). Only the CI VM turns it on (`tests/inventory/host_vars/test-vm.yml`). Both sites run
> the single root `/srv/nfs/rpi/bookworm`, which [roles/nfsroot_generation](../nfsroot_generation/README.md)
> describes; its commands are the ones that work today. Do not run this file's commands on a site's gateway. Turning
> the layout on at welland is a decision of Tim's that has not been made. Its plan is the spec's "Migration on tweed".

The design is `docs/superpowers/specs/2026-10-02-nfsroot-versions-design.md`. This file says what the role does and
how a site operates it once the layout is on.

## Why

A single-root update rewrites the tree the booted boards are reading. Every replaced file answers them with
`Stale file handle` until they reboot (see roles/nfsroot_generation's "Why"). The versioned layout never writes a tree
a board has booted: a deploy builds a new version beside the others, and the boards move to it only by rebooting.

## The layout

Under `nfsroot_base_dir` (`/srv/nfs/rpi`):

```text
versions/                  the one NFS export versioned boards use
  <id>/{boot,root}         one per deploy, never written after its publish
  legacy-bookworm -> ../bookworm   only on a site that had the single root before
current -> versions/<id>   written only by nfsroot-generation
work/                      a deploy's temporary trees, outside the export
work.lock                  the build lock, held while a deploy builds
nfsroot-generation.lock    nfsroot-generation's flock file
empty/{boot,root}          what current names on a fresh gateway, before the first publish
```

`site.yml`'s first play lays this out (`tasks/layout.yml`). It never re-points an existing `current`, and it refuses a
name that is already something else. It also refuses a legacy root without a generation marker
(`root/etc/nfsroot-watchdog/generation`): without one, the first publish could not reach the boards booted from it.

A version's `<id>` is its build time and the image's digest, for example `20261223T231904Z-85e4d2235387`. The boards
boot through `current`: dnsmasq's TFTP root is `current/boot`, and the cmdline each version carries names its own
`versions/<id>/root`.

## What a deploy does

On a versioned site, `site.yml`'s "Update the Pi NFS root" play runs `tasks/deploy.yml` in place of the single-root
chain:

1. It downloads the root's GitHub keys and checks that a version can be made (`preflight.yml`).
2. It pulls the image and reads its digest (roles/img), then takes the build lock (`work.lock`).
3. It builds the new version in `work/<id>`:
   - a fresh copy of the pulled image, never a copy of another version;
   - the site's keys from the vault (`keys.yml`);
   - the apt sources (roles/apt_cache) and the site layer (roles/fixpi).
4. It checks the tree (`check.yml`) and stores it as `versions/<id>` (`store.yml`). Files that are the same as in an
   existing version are shared by hard link.
5. It publishes the version (`publish.yml`): `nfsroot-generation publish /srv/nfs/rpi <id>`. That swaps `current` to
   it and writes a marker naming it into every other published version, so the boards on those reboot, each in its
   own slot.
6. It releases the build lock.

Nothing a booted board mounts is written, apart from each published version's `root/etc/nfsroot-watchdog/`, where
the marker lives.

`site.yml`'s first play also runs `tasks/guard.yml`, which refuses two things:
- a single-root run on a site that has the layout, since turning it off is not supported;
- the layout on a MAC-table site (no `switches:`).

## Keys

The SSH host keys and the root and pi keypairs come from the inventory, not from the gateway. The private halves are
vaulted (`vault_nfsroot_*`) and the public halves are plain; the list is `vars/main.yml`. Every version carries the
same keys, so a board's host key does not change from one version to the next. While the legacy root exists, the
role refuses a host key that differs from the legacy root's. Every task that handles a private key has `no_log`.

## Operating a versioned site

These are for after the layout is on. **Today, at every site, use roles/nfsroot_generation's commands.**

- **Which version the boards run:** `readlink /srv/nfs/rpi/current`, or `nfsroot-generation list /srv/nfs/rpi`, which
  prints every version, which are published, and the current one, as JSON. On a board, `nfsroot-watchdog status`
  prints a `version:` line.
- **Go back:** `nfsroot-generation rollback /srv/nfs/rpi <id>` makes an earlier version current. The boards reboot
  onto it in their slots. Never turn `nfsroot_versioned` off to go back, and never revert the cut-over: the guard
  refuses a single-root run on the layout.
- **Hold every board:** `nfsroot-generation inhibit /srv/nfs/rpi`, and `uninhibit` to release.
  - A `touch .../root/etc/nfsroot-watchdog/inhibit`, today's single-root command, would reach only the boards booted
    from that one version.
  - `uninhibit` restarts the stagger, so a long hold does not end with every board rebooting at once.
- **Hold one board:** `sudo nfsroot-watchdog inhibit` on the board, as today. It holds until that board's next boot.
- **Old versions:** they are kept until someone deletes them. Never delete one a board still runs.

## Checks

- `verify-server.yml` runs `tasks/verify.yml` on a versioned site. It checks:
  - `current` and every version's boot files;
  - the markers and version files;
  - that no version holds an update lock;
  - that `work/` is empty and not locked.

  roles/nfs's verify checks the `versions` export.
- `verify-pi.yml` checks that the version a board booted is the one its marker names. Run it only once the slots
  have passed: a board that has not rebooted yet fails it.
- The VM test (`tests/vm/run_tests.py`) turns the layout on. It boots version A, publishes a version B while the Pi
  runs A, checks that two new logins still work, boots B, and rolls back.
