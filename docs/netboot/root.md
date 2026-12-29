# What is in the NFS root

**You operate the fleet and want to know what the shared NFS root contains and which role puts each thing there, so that you can tell where a boot problem or a surprise on a Pi comes from.** How the root gets onto a gateway is on [Updating the NFS root](update-root.md); the boot chain is on [Netboot and the NFS root](../netboot.md).

<a id="the-pinned-image"></a>
## The pinned image

The root is built from a pinned Raspberry Pi OS image, `2024-07-04-raspios-bookworm-armhf-lite`, so a rebuild is reproducible rather than "whatever is current today". `group_vars/all/srv.yml` pins it (`dir_date: 2024-07-04`, `dist: bookworm`). CI downloads the same file from a copy in fpgas.online's own GitHub releases, because Raspberry Pi's server stalled during builds (`inventory-ci-nfsroot/group_vars/all/zz-ci-overrides.yml`).

## What `fixpi` does to the tree

`fixpi` applies everything that makes the stock image a netboot root. It runs in the CI image build (`fixpi_image_build`) and, for the site layer, on the gateway. In rough order:

- **Boot files.** Moves the stock `cmdline.txt` and `user-data` aside as `.org`, then templates netboot versions of `cmdline.txt` (and `cmdline-pi5.txt`) and of `/etc/fstab`. `user-data` is not replaced.
- **Radios off.** Appends to `config.txt`: `dtoverlay=disable-wifi` and `dtoverlay=disable-bt` to turn the onboard radios off, and removes `enable_uart=1` and `uart_2ndstage=1`, so the firmware sends nothing to the header UART pins. The two overlay lines cover both generations, because on a Pi 5 (BCM2712) the firmware auto-remaps them to `disable-wifi-pi5` and `disable-bt-pi5` via `overlay_map.dtb`. On a Pi 4 they disable `&mmc`/`&mmcnr` and `&bt`; on a Pi 5, `&sdio2` (so WLAN never enumerates) and `&bluetooth`. Since `config.txt` is served read-only over TFTP, these are re-applied on every boot. A root user can bring a radio up for the life of a session, but the change never survives a reboot.
- **The `pi` user.** Creates it directly, with a `sudoers.d` drop-in (`010_pi-nopasswd`) granting passwordless sudo. On stock Raspberry Pi OS that comes from the first-boot `userconf` mechanism, which this root never runs. Without the drop-in, Ansible privilege escalation over SSH times out and every Pi reports UNREACHABLE.
- **No first-boot wizard.** Masks `userconfig.service`. Because `/boot/firmware` is mounted `noauto`, the wizard never sees its config file, finds no answers, and drops into an interactive setup that blocks `multi-user.target` forever. This is not a QEMU artefact: a real headless Pi hangs on it identically. The same `noauto` is why `ssh.service` is enabled directly in the root rather than left to `sshswitch.service`, which looks for a flag file it can never see.
- **Packages in the chroot.** Runs `apt update` and `apt install -y nfs-common overlayroot` through `chroot-mount-pi-fs.bash`, a helper that does the whole bind-mount-and-chroot inside a private mount namespace. The private namespace is deliberate: with plain binds under systemd's shared `/`, the cleanup unmount propagated back and unmounted the *host's* `devpts`. That left the gateway unable to allocate ptys until it was remounted (tweed rebuild, 2026-08-25, entry B1-10 in `docs/rebuilds/2026-08-25-tweed-rebuild.md`).
- **Hostname in `/etc/hosts`.** Installs a small unit (`fpgas-hostname-hosts.service`) that puts the Pi's own DHCP-assigned hostname into `/etc/hosts`, so sudo's per-invocation name lookup is instant instead of stalling on DNS and tripping Ansible's escalation timeout.
- **Time.** `timesyncd` takes its server from the DHCP NTP option through systemd-networkd. `timesyncd.conf.d/fpgas.conf` names the gateway only as `FallbackNTP=` ([The network after boot](../netboot.md#the-network-after-boot)).
- **Time zone.** Sets the root's zone to UTC (`/etc/timezone` `Etc/UTC`, `/etc/localtime` to `/usr/share/zoneinfo/Etc/UTC`), the gateway's zone. Raspberry Pi OS ships Europe/London, which put the boards' logs, prompts and camera overlay an hour ahead of the gateway in summer.
- **Firmware payload.** Syncs the whole firmware payload from `root/boot/firmware/` into `boot/`, excluding the templated `cmdline.txt`, `cmdline-pi5.txt` and `config.txt`.
- **SSH host keys.** Pre-generates them on the gateway, and disables `regenerate_ssh_host_keys.service`, which would otherwise delete and rebuild them on first boot: minutes per key under QEMU emulation, with sshd blocked the whole time. CI skips the pre-generation (`fixpi_generate_host_keys: false`), so a published image carries no keys that every site would share.
- **No resizing or swap.** `nogrow.yml` diverts `rpi-resize.service`'s helper link, the zram swap generator config and `rpi-swap-generator` with `dpkg-divert`. `nogrow.yml` masks `systemd-growfs@`, `systemd-growfs-root`, `rpi-remove-swap-file@`, `rpi-resize-swap-file`, `swap.target`, `rpi-resize` and `systemd-networkd-persistent-storage`, and removes the `dphys-swapfile` enable link. None of it makes sense on a read-only NFS root.

> [!NOTE]
> Sync the *whole* firmware payload, not just the initramfs. Historically `fixpi` copied only `initramfs8` across, so after a kernel upgrade inside the chroot the TFTP boot directory served `kernel8.img` 6.6.31 with a 6.12.96 initramfs. The result was nondeterministic: panic-hangs, boot loops, and half-booted Pis with sshd never coming up. Found and fixed during the tweed rebuild on 2026-08-25 (entry C1-3 of the rebuild record).

## Packages come last

`fpgas_apt` adds the fpgas.online APT repositories (see [Packages](https://docs.fpgas.online/en/latest/packages.html)). Then `cam_pi` and `onpi` install the camera and Pi packages, all inside the root, none on a running Pi (`ansible/ci-nfsroot.yml`, "Install the Pi roles into the NFS root"). `onpi` also hands the network to systemd-networkd and networkd-dispatcher and purges NetworkManager, `ifupdown` and `isc-dhcp-client` (`onpi/tasks/networkd.yml`; [The network after boot](../netboot.md#the-network-after-boot)).

<a id="the-ci-inventory"></a>
## The CI build

CI builds the root on an arm64 runner (`ansible/ci-nfsroot.yml`, with `ci-nfsroot-base.yml`, `-runner.yml` and `-upgrade.yml`, against the inventory `ansible/inventory-ci-nfsroot`), over Ansible's `community.general.chroot` connection. CI publishes it as an OCI image. The build's first stage
(`ansible/ci-nfsroot-base.yml`) runs the `img` role's `tasks/build.yml`. That file installs `xz-utils` (a minimal
Debian install has none: rebuild record B1-5) and downloads the pinned Raspberry Pi OS image. That file extracts the image
with `files/img2files.sh` (`xz -dk`, `losetup --partscan`, mount both partitions, rsync them into the root).
Then the build runs `fixpi` on the build host, then `fpgas_apt`, `cam_pi` and `onpi` inside the root (`ansible/ci-nfsroot.yml`). The gateway no longer runs those roles. The gateway pulls the image, and the pull leaves the site's `authorized_keys` files and SSH host keys alone (the rsync excludes in `roles/img/tasks/extract.yml`). `fixpi` then applies the per-site layer.
