# Adding or moving an Orange Pi, and deploying

**You want to add an Orange Pi PC to welland, move one to another port, or deploy a change to how they
boot.** You need the fpgas.online-infra checkout and a login on the hub host.

## Add or move a board

A board is a row in `sunxi_boards` (`ansible/inventory/host_vars/fpgas.online.yml`): its identity (`hat_uuid`,
`mac`) and where it is plugged in (`switch`, `port`, `usb`, `host`). `verify-pi.yml` checks that the board answering
on a port with a row carries that row's HAT UUID. It skips a port with no row. A board moved to a free port
passes the check, and its old row goes stale unnoticed. A board moved onto another board's port fails until
the row is changed.

1. Fit its Digilent Pmod HAT, cable its Ethernet to a free access port on switch 2 and its OTG cable to the
   hub host, `pi-sw2-p30`, and power it.
2. Read where it landed: on the hub host, the new marker in `/run/fpgas-felboot/` is its USB path. If you are not
   sure which marker is the new one, power-cycle the board's port and see which marker is rewritten.
3. Read its identity once it is up. Its MAC is in the gateway's neighbour table for `10.21.2.<port>`. Its HAT UUID
   is in the HAT's ID EEPROM, at address 0x50 on the header's I²C bus (TWI1). `verify-pi.yml` reads it only on a port
   that already has a row, so for a new board it prints nothing. Read it by hand on the board instead. As root,
   run the commands of the task "Read the Pmod HAT product uuid from the ID EEPROM" in `verify-pi.yml`.
4. Add or change its row in `sunxi_boards` with a pull request to fpgas.online-infra, then deploy. A row looks
   like this (port 21's):

   ```yaml
   - {hat_uuid: "02b54c27-053b-463d-a74a-e6614129ed88", mac: "02:81:31:f4:6e:48", model: orangepi-pc,
      switch: 2, port: 21, usb: "1-1.3.1", host: pi-sw2-p30}
   ```

## Deploying

A change to the Orange Pi boot (the kernel, the device trees, the U-Boot configuration) reaches them by the
ordinary whole-playbook deploy of the welland gateway. The deploy is scoped only with `--limit` and `-e`, never
with tags ([Deploying to a gateway](../gateway/deploy.md)). The gateway's `sunxi.yml` publishes the kernel, initrd
and device trees from the root to TFTP `sunxi/`. A change to the kernel itself comes in a new root image
([Updating the NFS root](../netboot/update-root.md)). The boards reboot into it by their watchdog, whoever is
using them; visitors use the boards at any time, so say beforehand when you deploy.

A different sunxi board model needs its own U-Boot build, vendored in `fpgas.online-setup-pi/felboot/u-boot/`,
and possibly a per-MAC `pxelinux.cfg/01-<mac>` naming its DTB: U-Boot looks for that file first.

A new board gets only the fallback `usb-<port>` link on the hub host. Its other [udev
symlinks](hub-host.md#udev-symlinks-on-the-hub-host) come from `/etc/udev/rules.d/70-fpgas-opi-ports.rules` on that
host. No repository holds that file.

Check afterwards, on the gateway:

```console
$ # the boot payload and the PXE file
$ ls /srv/nfs/rpi/bookworm/boot/sunxi /srv/nfs/rpi/bookworm/boot/pxelinux.cfg
$ # the packages in the root the boards use -- not the hub host
$ dpkg-query --admindir=/srv/nfs/rpi/bookworm/root/var/lib/dpkg -l fpgas-online-setup-pi sunxi-tools
```

That reads the package database of the shared NFS root, which is what the boards run. A `chroot` into the root
cannot run there: the root is armhf and the gateway is x86. It says nothing about the hub host,
which has its own SD image: check `fpgas-online-setup-pi` and `sunxi-tools` there with a plain `dpkg -l` over
ssh ([The hub host](hub-host.md)).

> [!NOTE]
> A board that is already up is not in FEL mode: it presents the `0525:a4a7` USB serial gadget, not
> `1f3a:efe8`, so the felboot udev rule never matches it, nothing reboots it, and it keeps running its old copy
> of the root until its watchdog reboots it ([Updating the NFS root](../netboot/update-root.md)) or its own port is
> power-cycled. Power-cycling the hub host re-triggers FEL boots only for boards that are already sitting in FEL.
