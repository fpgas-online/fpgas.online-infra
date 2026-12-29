# The EEPROM lock: what Raspberry Pi says, and how to check it

**You operate the fleet and want the wording of Raspberry Pi's `eeprom_write_protect` documentation, and how the lock is checked in CI and on a board.** What the lock is and why the fleet sets it is on [Netboot and the NFS root](../netboot.md#eeprom-write-protect). Upgrading a locked board is on the [bootloader EEPROM pages](https://docs.fpgas.online/en/latest/setup/bootloader-eeprom.html), except a Pi 4, which is [below](#upgrading-a-locked-pi-4).

## What Raspberry Pi says

From Raspberry Pi's `config.txt` documentation, section [`eeprom_write_protect`](https://www.raspberrypi.com/documentation/computers/config_txt.html#eeprom_write_protect):

> This option must be used in conjunction with the EEPROM `/WP` pin which
> controls updates to the EEPROM `Write Status Register`. Pulling `/WP` low
> (CM4 `EEPROM_nWP` or on a Raspberry Pi 4 `TP5`) does NOT write-protect the
> EEPROM unless the `Write Status Register` has also been configured.
>
> [...]
>
> On Raspberry Pi 5 `/WP` is pulled low by default and consequently
> write-protect is enabled as soon as the `Write Status Register` is configured.
> To clear write-protect pull `/WP` high by connecting `TP14` and `TP1`.

## Checking

On a running board, `vcgencmd bootloader_version` shows the bootloader's date and `vcgencmd bootloader_config` its settings; the read-only steps are on [Raspberry Pi 5: check](https://docs.fpgas.online/en/latest/setup/bootloader-eeprom-pi5-check.html). Do not use `sudo rpi-eeprom-update` for this: that page says it prints "up to date" on Pis that are not on the fleet's bootloader.

A protected Pi 5 that is offered a new bootloader over the network writes nothing and reports nothing, so read the bootloader's date after any update.

The service that would update the bootloader by itself at every boot (`rpi-eeprom-update.service`) is masked in the NFS root. That also covers the setup port, which boots without the write protection.

The build is checked in CI too: `ansible/verify-server.yml` asserts that the built NFS-root `config.txt` contains `eeprom_write_protect=1`, and that the service is masked.

## Upgrading a locked Pi 4

Raspberry Pi describes the same recovery-card route as for a Pi 5, with `TP5` released if it was grounded. The
bootloader EEPROM pages cover the Pi 5 and the Compute Module only.

## When a change takes effect

A change to the setting takes effect when a board next netboots, once the gateway serves the changed `config.txt`.
Confirm on one board before relying on it fleet-wide.
