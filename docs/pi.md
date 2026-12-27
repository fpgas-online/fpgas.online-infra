# What runs on a Pi host

**You operate the fleet and want to know what is installed on every welland Pi, and which page has its
services, its model differences and its camera.** Every welland Pi boots the same read-only NFS root, the one
fpgas.online-infra builds ([Netboot and the NFS root](netboot.md)); nothing is installed at boot. CI builds that
root and the gateway pulls it. The gateway's `fixpi` role adds the site layer: the `pi` password, the
`authorized_keys` files, the SSH host keys and the rest of the site's settings ([What is in the NFS
root](netboot/root.md), [Accounts and logins](access.md)). ps1's Pis boot another root, which this repository does
not build ([The ps1 gateway and switch](https://docs.fpgas.online/en/latest/sites/ps1-gateway.html)).

## The other pages

<a id="services"></a>
- [Services](pi/services.md): the systemd units the root enables.
- [Units shipped by fpgas-online-setup-pi](pi/setup-pi-units.md), and why the pistat and Arty units do not run.

<a id="boot-time-configuration"></a>
- [Boot-time configuration](pi/boot-config.md).

<a id="setup-port"></a>
- [The setup / config port](pi/setup-port.md): port 1 of each switch, where a Pi boots with nothing locked and is never offered.

<a id="model-differences"></a>
- [Model differences and serial consoles](pi/models.md): Pi 3B+, Pi 4, Pi 5, CM4 and CM5, and freeing the header UART.

<a id="raspberry-pi-5"></a>
- [Raspberry Pi 5](pi/models.md#the-models).

<a id="compute-module-4-versus-compute-module-5"></a>
- [Compute Module 4 versus Compute Module 5](pi/models.md#the-models).

<a id="raspberry-pi-3-and-3b"></a>
- [Raspberry Pi 3 and 3B+](pi/models.md#the-models).

<a id="serial-consoles"></a>
- [Serial consoles](pi/models.md#freeing-the-header-uart-for-a-board).

<a id="camera"></a>
- [Camera](https://github.com/fpgas-online/fpgas.online-cam/blob/main/docs/camera.md).

<a id="sources"></a>

## Packages

Three roles install the packages: `fpgas_apt` (the repositories), `onpi` and `cam_pi`. They run in the CI build of
the root, never on a running Pi.

**The fpgas.online repositories.** `fpgas_apt` adds four: `https://apt.fpgas.online` (a flat repository,
`bookworm/ ./`, its key kept as `/etc/apt/keyrings/apt.gpg`), the
[fpgas.online-fpga-tools](https://github.com/fpgas-online/fpgas.online-fpga-tools) archive, the rpi-hwid
archive and the nfsroot-watchdog archive. Each has its own key in `/etc/apt/keyrings/` and its own file in
`/etc/apt/sources.list.d/`. The build refuses a key whose fingerprint is not the one pinned in
`roles/fpgas_apt/defaults/main.yml`. How the main repository is built is on
[Packages](https://docs.fpgas.online/en/latest/packages.html).

| Package | Role, task | What it is |
| --- | --- | --- |
| `fpgas-online-setup-pi` | `onpi`, `main.yml` | The Pi's own units and files: the USB gadget console, the `.link` interface names, the login banner scripts, the shell skeleton, the sshd drop-in. |
| `fpgas-online-all-boards` | `onpi`, `fpga_verify.yml` | The boot check, `fpgas-verify`, for every board kind, and the test images it checks against ([Checking a board: fpgas-verify](https://docs.fpgas.online/en/latest/verify/fpgas-verify.html)). |
| `fpgas-online-acorn-litepcie-common`, `-utils`, and the driver for each kernel in the root that a Pi 5 or CM5 boots (6.12 on) | `onpi`, `litepcie.yml` | The LitePCIe driver and tools for an Acorn on a Pi 5 or a CM5; the build stops if the root has no such kernel the driver is packaged for. |
| `fpgas-online-tt`, `fpgas-online-tt-demos` | `onpi`, `tt.yml` | The Tiny Tapeout daemon `fpgas-tt`, which owns `/dev/ttboard` and offers it as a WebSocket on port 8765, and the demo bitstreams under `/usr/share/fpgas-tt/demos`, which the daemon keeps on the Pi and loads into an FPGA board when asked ([The Tiny Tapeout stack](https://docs.fpgas.online/en/latest/setup/tinytapeout.html)). It is installed on every Pi and runs where the site runs the Tiny Tapeout site (welland); a Pi without a board waits for one. |
| `fpgas-online-cam` | `cam_pi` | `fpgas-cam.service`, the camera stream ([Camera](https://github.com/fpgas-online/fpgas.online-cam/blob/main/docs/camera.md)). |
| `nfsroot-watchdog` | `onpi`, `stale_root.yml` | Reboots the Pi on its own after a root update ([Updating the NFS root](netboot/update-root.md)). |
| `openfpgaloader-fpgasonline-git`, `openocd-fpgasonline-git` | `onpi`, `apt.yml` | openFPGALoader and OpenOCD with the fpgas.online patches: the `rp1pio` cable (JTAG through the Pi 5's and CM5's RP1 PIO), the NeTV2 and Tiny Tapeout FPGA boards, `--flash-info`, and an upstream new enough for `--read-dna`. They replace the retired `openfpgaloader-rp1pio` and `openocd-rp1pio` from mithro/rp1-jtag. |
| `rpiboot` | `onpi`, `apt.yml` | Raspberry Pi's own tool for USB device boot: from this Pi, it loads a bootloader into a Compute Module or Zero that waits for one on its USB port. |
| `python3-rpi-hwid` | `onpi`, `apt.yml` | The hardware identity probe the boot check uses (for example to tell a Tiny Tapeout ASIC host from an FPGA one). |

`fpgas-online-setup-pi` also pulls in, through `depends:` in its `nfpm.yaml`, packages that no `onpi` task
names: `sunxi-tools` (for `sunxi-fel`), `expect` (for the Arty detection script), `zsh` (it starts the shared tmux
session, below), `python3` and `python3-paho-mqtt` (for the fleet agent), and `procps` (its `ps` finds whether a
login's window is idle). Its other two `depends:` entries, `tmux` and `vim`, are also installed by `apt.yml`.

All of these are rolling releases, and a root build takes the newest of each. Most are installed `state: latest`.
`fpgas-online-setup-pi` and `fpgas-online-cam` are `state: present`, and the roles' `apt` upgrade brings them up to
date.

The Tiny Tapeout packages are in every root: the CI build sets `tt_install: true`. `fpgas-tt.service` is enabled
only where the site defines `tt_boards`. The daemon reads no site catalogue, so the root carries no
`/etc/fpgas-online/tt-boards.yaml`. Where the site defines `tt_boards`, the gateway removes that file from the served
root (`roles/fixpi/tasks/tt-site.yml`). It first stops the run if the root's `fpgas-online-tt` is older than
0.0.post64, which still reads it.

To see what the served root holds, run these on the gateway:

```console
$ # the image the root was extracted from
$ cat /srv/nfs/rpi/bookworm/.image-digest
$ # a package's version in that root
$ dpkg-query --admindir=/srv/nfs/rpi/bookworm/root/var/lib/dpkg -W fpgas-online-tt
```

`/etc/fpgas-online/nfsroot-build.json` in the root names the build it came from: when that build packed the root,
the commit it ran on and the dated tag it pushed. A build whose inputs did not change pushes no new root. It pushes only new
tags on the last one, so the file can name an older tag than the one that was pulled. A root from an image built
before the file was added has none. Every Pi sends it with its registration.

**From Debian** (`onpi`, `tasks/apt.yml`, and `cam_pi`):

| Packages | Why |
| --- | --- |
| `overlayroot` | The tmpfs layer over the read-only root (`overlayroot=tmpfs` on the kernel command line). |
| `lldpd` | Advertises the Pi's name on its link, so the switch's LLDP table says which Pi is on which port instead of trusting the cabling. A running Pi picks this up only after a reboot, because the NFS root is a read-only lower layer. |
| `atftpd`, `atftp` | A TFTP server and client on the Pi. `onpi`'s `tftpd.yml` then moves the port from 69 to `tftpd_port` (6069, in the inventory's `group_vars/all/ci.yml`) in both `atftpd.socket` (`ListenDatagram=`) and `/etc/default/atftpd`, and makes `/srv/tftp` writable by the `pi` user. |
| `fxload`, `openwince-jtag`, `uhubctl`, `i2c-tools` | USB firmware loading, older JTAG tools, USB hub port control, I²C (the identity probe uses it). |
| `tio`, `minicom`, `picocom`, `screen`, `tmux`, `vim`, `git`, `tree`, `ack`, `rsync`, `sshfs` | Serial terminals and a shell to work in. |
| `nmap`, `tcpdump` | Network diagnosis. |
| `rfkill`, `iw`, `wpasupplicant` | The radios' tools, for a Pi on [the setup port](pi/setup-port.md), where the radios are left on. |
| `networkd-dispatcher` | Runs the fleet's script at each change of the network's state (`onpi`, `networkd.yml`). |
| `ssh-import-id` | Nothing on the Pi uses it. The gateway writes the Pis' keys instead ([Accounts and logins](access.md)). |
| `python3-full`, `python3-venv`, `python3-pip`, `python3-dev`, `pipx`, `python3-serial`, `python3-rpi.gpio`, `python3-numpy`, `python3-tqdm` | Python and the libraries the test scripts use. |
| `build-essential`, `dkms`, `libfreetype6-dev`, `libjpeg-dev` | Probably so a `pip install` with a C extension builds on the Pi: no record of ours says why they were added (a5eef7b, "apt install more things on the pi"). |
| `jq`, `lm-sensors`, `gstreamer1.0-tools`, the GStreamer plugin sets `base`, `good`, `bad`, `ugly` and `base-apps`, `gstreamer1.0-libcamera`, `rpicam-apps-lite` | The camera pipeline (`cam_pi`). `jq` is there because the publisher script, [`gst-libcam.sh`](https://github.com/fpgas-online/fpgas.online-cam/blob/main/gst-libcam.sh), reads the Pi's default route with `ip -json route`. |

`vim-tiny` is removed first: `dpkg-divert` refuses to rename its help file over the full `vim`'s.
`packagekit`, `packagekit-tools` and `software-properties-common` are purged after the install. PackageKit's apt
hook starts its daemon after every `apt-get update`, and on a busy board it prints `Error: Timeout was reached`
([issue 411](https://github.com/fpgas-online/fpgas.online-infra/issues/411)). `software-properties-common` depends on
PackageKit, and nothing on the Pi uses either. The image build stops if the purge would take anything else with them.
`mpremote` and `uv` are installed with `pipx` into `/opt/pipx`, with their commands in `/usr/local/bin`. The tasks
pin `PIPX_HOME` and `PIPX_BIN_DIR`, because a bare `pipx install` puts the commands on no user's `PATH`.

## What a login gets

Everybody who logs in to a Pi on a terminal, over ssh or in the board page's web terminal, joins the same tmux
session, `default`. Each login opens a window of its own.

- **Everybody on the board can see and type in every window**, also after you have left. Never type or show a
  password or a token there.
- To go to the next window, press Ctrl-b, then n. Ctrl-b, then w, lists them all.
- To leave, press Ctrl-b, then d, or close the terminal. If nothing runs in your window, it closes. A program you
  leave running keeps its window, for everybody. Once it has ended, the window closes the next time somebody leaves
  or logs in.
- `exit` closes your window only. You then see another window, which can be somebody else's. If it says
  `Pane is dead`, press Ctrl-b, then c, for a new one.

| How | What you get |
| --- | --- |
| `ssh pi@<board>`, the web terminal | A window in the shared session, with bash |
| `ssh pi@<board>` from a terminal the Pi does not know, such as kitty | A message, and bash outside the session. `TERM=xterm-256color ssh pi@<board>` joins it. |
| `ssh pi@<board> <command>`, `ssh pi@<board> < script`, `scp`, `sftp` | bash, outside the session |

The files that do this are `.bash_profile`, `.zprofile`, `.zshrc` and `.tmux.conf`. `fpgas-online-setup-pi` puts them
in `/etc/skel`, and `onpi` (`shell.yml`) copies them to `/home/pi`. Change them in
[fpgas.online-setup-pi](https://github.com/fpgas-online/fpgas.online-setup-pi/tree/main/onpi/tmux), not on a Pi.
