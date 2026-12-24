# Pi 3B+ revision 1.4: the hang in the boot firmware, a plan to find and fix it

**For whoever runs the trial, and for the coordinator who grants each step.** Some Pi 3B+ boards of revision
1.4 stop inside the VideoCore firmware on about one boot in three, after a restart and after a power cycle alike.
The fleet watchdog now brings them back; this plan finds what to change so that they stop hanging. It changes
nothing by itself: each step that touches the gateway or a board is done only with the coordinator's word for
that step.

The evidence is in [nfsroot-watchdog issue 15](https://github.com/fpgas-online/nfsroot-watchdog/issues/15), in
its comments of 17 and 18 December 2026. Times below are Adelaide (ACDT).

## What is known

- **Which boards.** Every hang so far was on a Pi 3B+ whose model string is `Raspberry Pi 3 Model B Plus Rev 1.4`.
  On 17 December 2026 the gateway saw six of them, by MAC (and, as an observation of that day, on switch 2 ports
  2, 9, 10, 11, 12 and 13): `b8:27:eb:6d:05:b3`, `b8:27:eb:8a:47:4c`, `b8:27:eb:af:9b:dc`, `b8:27:eb:5f:ad:00`,
  `b8:27:eb:27:18:60`, `b8:27:eb:fd:25:ca`. No revision 1.3 board, Pi 4 or Pi 5 has hung this way.
- **How often.** Counted in the issue, and since:

  | | Hung |
  |---|---|
  | Revision 1.4, restarting itself after a root deploy (16, 17 and 18 Dec) | 8 of 18 |
  | Revision 1.4, warm restart in the trial of 17 Dec (`systemctl reboot` or `reboot -f`) | 3 of 6 |
  | Revision 1.4, cold boot after a PoE cycle (deploys and trial) | 7 of 20 |
  | Revision 1.4, restarting itself after the root updates of 23 and 24 Dec (added 24 Dec) | 4 of 12 |
  | Revision 1.4, cold boot after the fleet watchdog's PoE cycle, the same two nights (added 24 Dec) | 3 of 7 |

  The first three rows together are 18 of 44 boots: about 0.4 a boot. The two nights of 23 and 24 December alone
  give 7 of 19 (0.37), so "about one boot in three" holds. All five rows together are 25 of 63 (0.40). sysrq `b`
  came back 3 of 3, which at 0.4 a boot is chance one time in
  five, so it proves nothing.
- **Where it stops.** On every hang that was traced (the 5 of the trial), the gateway's TFTP log is the same as a
  good boot's up to `sent .../boot/config.txt`, and then the board asks for nothing more. A good boot asks, in the
  same second, for `bootcfg.txt`, the `recovery*.img` files, and then the kernel. So the firmware (`start.elf`) stops
  after it has read `config.txt` and before it asks for its next file. The port then draws about 1900 mW, and its
  link goes down.
- **What it is not.** Not the shutdown and not the boot ROM: the old system had finished (its DHCPRELEASE
  arrived), and the ROM fetched `bootcode.bin`, `start.elf` and `config.txt`. Not the restart method: a cold boot
  hangs too.
- **What is served.** Every Pi 0 to 3 gets the same files from the gateway's TFTP root,
  `/srv/nfs/rpi/bookworm/boot/`: the firmware of Raspberry Pi's package `raspi-firmware` 1.20260915 (`vcgencmd
  version` on the board of the trial: `a8698392…`, 14 Sep 2026). That is the newest the Raspberry Pi archive offers
  for bookworm on 20 Dec 2026; older bookworm builds in its pool are 1.20260907, 1.20260521, 1.20260513, 1.20250915
  and 1.20250430. `config.txt` is the image's own, with the lines `roles/fixpi/tasks/tweeks.yml` adds on the
  gateway. When a converge pulls a new image, the `img` role copies `boot/` with `rsync --delete`: that replaces
  `config.txt` with the image's copy and deletes any file the image does not have (`roles/img/tasks/pull.yml`).

**Not known:** which step of the firmware stops, and why only on revision 1.4. There is no serial console on these
boards, and the firmware's own log (`uart_2ndstage=1`) is off on purpose: Tim's decision of 8 Oct 2026 (issue 261)
keeps boot messages off the header pins. Turning it on, even for one board, is his to allow, and reading it needs a
serial cable on site. This plan does not use it.

## What the fleet watchdog does since 19 Dec, and what is left

The fleet watchdog (fpgas.online-poe; the gateway's `fleet-watchdog` service) has been on at welland since 19 Dec
2026, 21:55, in its `link` mode, with five cycles before it gives a port up (`fleet_watchdog_max_recovery_attempts:
5`, `roles/fleet_watchdog/defaults/main.yml`). A board that hangs this way draws power with its link down and answers
no ping, so the service cycles it at the second sweep in a row that finds it so (5 to 10 minutes). After a cycle it
counts nothing during the boot grace of 300 s and then needs two failed sweeps again, so the next cycle comes 10 to 15
minutes later, and five take about an hour. It does this as long as it saw that port's link up within the last 24
hours (`policy.decide_link`).

What that leaves for this plan:

1. **The hangs themselves.** Each one costs the board 10 minutes or more. A visitor who presses Reset on such a
   board waits that long too, and every cycle the watchdog makes is itself a cold boot that hangs about one time in
   three.
2. **After a root deploy, the first hour.** The watchdog cycles nothing for 3600 s after a new root generation
   (`src/fleet_watchdog/root.py`). A board that hangs early in the restart wave waits until that hour is over, and then
   for the watchdog's two sweeps: up to about an hour.
3. **The cap.** After five cycles without its link coming up, the service only reports the port ("Needs on-site
   attention"). At 0.35 a cold boot that is about 1 in 200 for each hung board, if cycles are independent; 18 Dec
   showed two boards hanging twice in a row, so they may not be.
4. **A hang with the link up** would not be seen by the `link` mode at all. None has been recorded, but the link
   state was read only on 18 Dec.

Only a fix of the hang removes 1 to 3. The runbook ([Updating the NFS root](../../netboot/update-root.md), step 4)
says what to do by hand in the meantime.

## Step 0: read-only facts first (the coordinator, on the gateway)

These change nothing and decide how step 1 is made. Record each in the coordinator's scratch repository.

1. **The served `config.txt`**, whole: `cat /srv/nfs/rpi/bookworm/boot/config.txt`, with its `sha256sum`.
2. **Whether `bootcode.bin` reads `config.txt`.** Raspberry Pi's documentation lists `start_file` and `fixup_file`
   among the settings the bootloader handles, which on a Pi 3 is `bootcode.bin` (`config_txt/what_is_config_txt.adoc`
   in github.com/raspberrypi/documentation), and the strings of the served `bootcode.bin` include `config.txt`,
   `start_file` and `fixup_file`. But the record of 17 Dec names `config.txt` only after `start.elf`. So read, from
   `journalctl -u dnsmasq`, every TFTP request of one good boot of a revision 1.4 board in order, files not found
   included (the next boot the watchdog or a deploy causes is enough), and see whether `config.txt` is asked for
   before `start.elf`. The first request is always for `<serial>/start.elf`, which is not found (Raspberry Pi's
   `computers/raspberry-pi/boot-net.adoc`); that is normal.
3. **What is attached to each revision 1.4 board**: HAT EEPROM (`/proc/device-tree/hat`), camera, USB devices, from
   the site's records or `verify-pi.yml` output, not by a new login. If the boards that hang share an attachment that
   the others lack, say so before step 1: it may change which change goes first.

## Step 1: the first change, the firmware release, on one board

**Change:** serve one revision 1.4 board the `start.elf` and `fixup.dat` of an older `raspi-firmware` release,
1.20260521-1~bookworm, and leave every other board on the served firmware.

**Why this one first.** The fault is in `start.elf`, and it picks one board revision out of boards that get the same
files, the same `config.txt` and the same root. Code that depends on the board revision is the firmware's own, so
the firmware release is the one setting that reaches it, whatever step it is. 1.20260521 comes before both
1.20260907 and the served 1.20260915, so a fault that came with either is avoided. If the older firmware cures it,
1.20260907 tells which release brought it. If it does not, one more round with 1.20250430, the oldest bookworm build
in the pool, says whether the hang is older than all of them; then step 2 follows.

**How it is made, by ansible.** A new task file in `roles/fixpi`, run on the gateway only (never in the image build:
`fixpi_image_build` false), driven by one variable that is empty by default:

```yaml
# host_vars of the gateway, only while the trial runs
fixpi_firmware_trial:
  serial: "0x<the board's serial, 8 hex digits>"
  release: "1.20260521-1~bookworm"
  sha256: "<sha256 of that raspi-firmware .deb>"
```

- It downloads that `raspi-firmware_<release>_all.deb` from `archive.raspberrypi.com`, checks it against
  `sha256`, and installs its `start.elf` and `fixup.dat` into the TFTP root under new names
  (`start-trial.elf`, `fixup-trial.dat`). No served file is replaced.
- If step 0.2 shows that `bootcode.bin` does not read `config.txt` first, the firmware cannot be chosen this way:
  stop and ask the coordinator, and do not serve it to every Pi 3B+ to find out. Step 2 then goes first. Do not use a
  `<serial>/` directory instead: once `<serial>/start.elf` is found, the board asks for every later file under
  `<serial>/` too (`boot-net.adoc`), so it would need a whole boot tree of its own.
- The board is pointed at them by a block in the served `config.txt`: `[0x<serial>]` /
  `start_file=start-trial.elf` / `fixup_file=fixup-trial.dat` / `[all]`. The task checks the block before it writes
  it (it must end in `[all]`, the serial must be 8 hex digits), because every Pi reads this file at its next boot.
  Before the converge, a run with `--check --diff` shows the change to `config.txt`; read it, then converge.
- **First prove the filter, with files that cannot change what any Pi 0 to 3 runs.** Nothing in Raspberry Pi's
  documentation says that `bootcode.bin` honours the `[0x<serial>]` filter: if it did not, every Pi 0 to 3 would load
  the trial firmware at its next boot. The Pi 4s read the same `config.txt` from the same TFTP root, and their EEPROM
  bootloader handles `start_file` too (`what_is_config_txt.adoc`): one that ignored the filter would load a Pi 3
  `start.elf` and not boot. The Pi 5 ignores `start_file` (`config_txt/boot.adoc`). So the first converge installs a
  copy of the **served** `start.elf` and `fixup.dat` as `start-trial.elf` and `fixup-trial.dat` (the variable's
  `release` is the served one), and the task fails unless their `sha256sum`s equal those of `start.elf` and
  `fixup.dat`. Then, each read from the TFTP log:
  - a cold boot of the trial board shows `start-trial.elf` and `fixup-trial.dat` sent to it;
  - the next boot of another Pi 0 to 3 shows plain `start.elf`;
  - the next boot of a Pi 4 shows plain `start4.elf`.

  The coordinator may cycle one free Pi 3B+ and one free Pi 4 for the last two, so that the stage is short. If any
  of the three fails, undo at once and stop: the firmware cannot be chosen for one board this way. A Pi 0 to 3 that
  took the copy meanwhile ran the same firmware as before; a Pi 4 that took it did not boot, and boots again after the
  undo and a cycle. Only when all three hold does a second converge put the older release's files under the same
  names.
- **Every counted boot** counts only if the TFTP log shows `start-trial.elf` and `fixup-trial.dat` sent to the trial
  board. Once, at the start of the count, `vcgencmd version` on the board must give the date of the release being
  tried.
- The board's serial is read from the board itself, when the trial starts: `/proc/device-tree/serial-number` gives 16
  hex digits, and the filter takes the last 8 (`config_txt/conditional.adoc`, "The serial number filter").
- The change is in `boot/`, outside `root/`. The generation scan covers only `root/` (`roles/nfsroot_generation`,
  `nfsroot-generation end {{ nfs_root }}/root`), so the converge restarts no Pi; it is also run with
  `-e nfsroot_generation_bump=never` to make sure. It pins the live image digest, as every gateway-only converge
  does: a new image would replace `config.txt` and delete the trial's files (above), so no new image is pulled while
  the trial runs.
- A per-board section goes against Tim's rule that the Pis stay identical (30 Sep 2026). It is a trial and is
  removed when it ends. The fix, if one is found, is made for every board of the kind alike (step 4).

**How it is undone.** Set `fixpi_firmware_trial: {}` (the default), take the board's port out of the watchdog's
`exclude` again, and converge: the task removes the block and the two files. Check that the served `config.txt` has
the same `sha256sum` as in step 0.1, that the TFTP root holds no `*-trial*` file, and that the watchdog's
`/etc/fpgas/watchdog.yml` excludes only the setup ports. **Every way the trial ends goes through this undo**: a cure,
no cure, a stop for anything unexpected, or the trial given up. A port left out of the watchdog is a board that
nobody brings back after its next hang.

**Which board.** One revision 1.4 board that the coordinator names and frees for the trial. The board that hangs
most often for each boot gives the strongest proof from 10 clean boots: `b8:27:eb:fd:25:ca`, which hung at its own
restart on all three deploy nights (16, 17 and 18 Dec) and on cold boots after them. The other good choice is
`b8:27:eb:8a:47:4c`, the board of the 17 Dec trial (all 5 of its hangs; no camera and no HAT that day), whose count
under the same procedure is already known. No other board. For the time of the trial:

- the site holds the board, so no visitor is given it, and each boot checks `who` and tmux first;
- its port is left out of the fleet watchdog (the service's `exclude`; the role today writes only the setup port
  there, so this needs a role variable first, in the same PR as the trial task), so that the watchdog does not cycle
  it in the middle of a count;
- no other change on the gateway or the root.

## How the effect is measured

One count, the same as the trial of 17 Dec, with the gateway's TFTP log read for every boot.

- **Back:** a new `boot_id` within 240 s, and the TFTP log goes on past `config.txt` to the kernel.
- **Hung:** no new `boot_id` within 240 s, about 1900 mW, link down, and the TFTP log ends at `config.txt`. A hung
  board gets one PoE cycle (30 s off, as the watchdog does), and that boot counts as one more cold boot.
- **Anything else** (a hang at another step, a boot that fetches the kernel and fails): stop, do the whole undo of
  step 1, report. The trial firmware may not suit this kernel.

**With the change: 10 boots**, 5 warm (`systemctl reboot`, started 3 s later by `systemd-run` so the ssh returns) and
5 cold (a PoE cycle of 30 s). About an hour.

- **Proof that it helps:** 10 of 10 back. If the change did nothing, 10 clean boots in a row would happen by chance
  about 1 time in 170 at the measured 0.4 a boot (0.6¹⁰), and about 1 in 35 even at 0.3.
- **Proof that it does not:** one hang at the same step. One is enough: the aim is a cure, not a lower rate.
- **Hangs may come in runs.** The odds above assume boots are independent, and they may not be: on 17 Dec the board
  came back 4 times and then hung 5 times. That is why the count without the change follows, on the same day.

**Then without it:** undo the config block only (the port stays out of the watchdog until this count ends), and boot
the same board up to 10 times more, the same way. At least one hang shows that the board still has the fault and that
the 10 clean boots were the change's doing. No hang in 10 makes the result inconclusive (the fault may have gone for
another reason): say so, and repeat with the change on another revision 1.4 board before step 4.

## Step 2, if the firmware does not cure it: `config.txt`, one item at a time

On the same board, by its own section of the served `config.txt` (the firmware reads `config.txt` before the
point of the hang, so a setting there can take effect), one item per round, each measured as above, in this order:

1. `display_auto_detect=0`, if the served file has `display_auto_detect=1` (step 0.1);
2. `camera_auto_detect=0`, if it has `camera_auto_detect=1`, and only on a board with no camera;
3. `force_eeprom_read=0`, so the firmware does not read a HAT EEPROM.

These are the firmware's own probes of hardware, which run as it acts on `config.txt`. Each round is undone before the
next, and the last round ends with the whole undo of step 1, the watchdog's `exclude` included. Overlays (`ov5647`,
`vc4-kms-v3d`, `disable-wifi`, `disable-bt`) are not in the list: the firmware loads them after it asks for the
kernel, which the hung boots never reach.

## Step 3, if nothing above cures it

Do the undo of step 1 (the config block, the trial files and the watchdog's `exclude`), report to the coordinator with
the counts, and stop. What is left needs a person or Tim: the firmware's own log on a serial cable (Tim's word, and
someone on site), or swapping a hung board with a revision 1.3 board in the same place to separate the board from its
port and attachments.

## Step 4, when a change cures it

1. Make it for every board of the kind, never per board: for a firmware release, `[pi3+]` / `start_file` /
   `fixup_file` (only a Pi 3A+ or 3B+ reads that section; the Pi 4 and Pi 5 load other files), or the firmware of the
   whole root if the newer one is not needed; for a `config.txt` item, under `[pi3+]`.
2. Measure on all the revision 1.4 boards over the next root deploys: each deploy restarts them all. At 0.4 a boot,
   two deploys with no hang (12 boots) would be chance about 1 time in 450.
3. The trial's undo (step 1) has already removed the trial variable, its files and the watchdog exclusion: check it.
4. Comment the result on nfsroot-watchdog issue 15, and close it when the fix is deployed.
