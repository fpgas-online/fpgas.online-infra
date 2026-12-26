# `gateway_api`

**You operate a site whose web server is, or will be, another machine than the gateway, and want the web server to reach
the boards through the gateway.** This role installs `fpgas-gw.service` on the gateway. It is the HTTP service of
[fpgas.online-gw](https://github.com/fpgas-online/fpgas.online-gw): it reads the switches' ports, pings boards, gives their
console lines, switches the power of a port, and sends files to boards. Its README describes each request.

It is off by default (`gateway_api_enabled: false`), and then nothing of it is on the gateway. It needs a VLAN for each
port (`switches:`). A site with the older single-switch setup is refused before anything is installed.

## Turn it on

Everything here goes into the gateway's file in `ansible/inventory/host_vars/`; the commands are
for `fpgas.online`, so put your gateway's name there. A converge is always the whole `site.yml`
([Deploying to a gateway](../../../docs/gateway/deploy.md)).

### 1. A first look, which switches nothing

Make a token that can only read, on your own machine:

```bash
uvx --from git+https://github.com/fpgas-online/fpgas.online-gw.git fpgas-gw token web
```

It prints the token once. Encrypt it: run this, paste the token, and press Ctrl-D twice **without Enter**. A line end
after the token would be part of it, and the converge refuses that.

```bash
uv run ansible-vault encrypt_string --stdin-name vault_gateway_api_token_web
```

Put what it prints into the gateway's file, and these lines:

```yaml
gateway_api_enabled: true
gateway_api_tokens:
  - {name: web, token: "{{ vault_gateway_api_token_web }}", rights: [read]}
```

Look at what a converge would do, then do it. `<digest>` is the image that the Pis run now: the file's whole content, `sha256:` included. Without it the converge takes
the newest one, and every board restarts. With it they restart only if the site's own part of their root has changed on `main`
([Deploying to a gateway](../../../docs/gateway/deploy.md)). The first command shows the digest:

```bash
ssh <you>@<the gateway> cat /srv/nfs/rpi/bookworm/.image-digest
uv run ansible-playbook ansible/site.yml --limit fpgas.online --check --diff \
  -e img_nfsroot_image=ghcr.io/fpgas-online/nfsroot@<digest>
uv run ansible-playbook ansible/site.yml --limit fpgas.online \
  -e img_nfsroot_image=ghcr.io/fpgas-online/nfsroot@<digest>
```

Each "converge" below is the last of these commands.

The service has no name yet, so it is on the gateway's loopback address only, and the role says so. gunicorn, the switch
poller and the fleet consumer restart once, because a comment in their `/etc/fpgas/poe.env` changes. Ask it there, with the
token in the place of `<token>`:

```bash
curl -H "Authorization: Bearer <token>" http://127.0.0.1:8090/api/ports
```

Every board port of every switch is in the answer. `error` must be `null` for each, and `power` and `link` as the site shows them.

### 2. A name, for the web server

1. Make a public DNS record for a name of its own, such as `gw-api.<the site's name>`. It must lead to the gateway, on the
   ports 80 (for the certificate) and 443.
2. Add the name, and the addresses that the web server calls from:

   ```yaml
   gateway_api_host: gw-api.example.org
   gateway_api_allow_from: ["192.0.2.7", "2001:db8::7"]
   ```

3. Converge. The role gets a certificate and installs the nginx site. If the name does not lead to the gateway, certbot
   fails and the converge stops there.
4. From the web server: `curl -H "Authorization: Bearer <token>" https://gw-api.example.org/api/ports`

**Who can still call it without being in `gateway_api_allow_from`:** whoever is logged in on the gateway, and whoever may forward a
port through it. The `pi` login of [`jump`](../jump/tasks/main.yml) may (`AllowTcpForwarding yes`, with no `PermitOpen`), so
`127.0.0.1:8090` is in its reach. Each still needs a token.

The role lets nginx check its whole configuration at each converge. If nginx refuses it with the new site, the one from before comes back,
or none is there, and the converge stops with nginx's reason. If the fault is in another file, the service's site stays as it was, and
the converge stops and says so.

On port 80 every request but the certificate's is refused with a 403, not redirected: it has sent its token in clear.

### 3. Switching power

Give the token the right: `rights: [read, power]`. Converge. The setup port of each switch (`setup_port`, where people flash
EEPROMs) is never switched.

### 4. Sending files to boards

The service logs in to the boards with an ssh key of its own.

1. Make one: `ssh-keygen -t ed25519 -N "" -C fpgas-gw -f board-key`
2. Encrypt it, and put what this prints into the gateway's file:
   `uv run ansible-vault encrypt_string --stdin-name vault_gateway_api_board_key < board-key`
3. Let the boards accept it: add the line of `board-key.pub` to `fixpi_static_public_keys` in
   `ansible/inventory/group_vars/all/ssh_keys.yml`. **This changes the Pis' root, so every board restarts** at the converge
   ([`fixpi`](../fixpi/README.md)).
4. Add the key, and the right `upload`:

   ```yaml
   gateway_api_upload_key: "{{ vault_gateway_api_board_key }}"
   gateway_api_tokens:
     - {name: web, token: "{{ vault_gateway_api_token_web }}", rights: [read, power, upload]}
   ```

5. Delete `board-key` from your machine, and converge.

The boards' own host key needs no step. Every netbooted board has the one in the Pis' root, and the role reads it there.

## Renew a token

1. Make and encrypt a new one, as in step 1 of the first look.
2. Replace `vault_gateway_api_token_web` in the gateway's file. Converge: from then on the old token is refused.
3. Give the new one to the web server.

Without an interruption: first add a second entry to `gateway_api_tokens`, with another name and the new token. Converge, give
the web server the new token, then remove the first entry and converge again.

## Turn it off

Set `gateway_api_enabled: false`, or remove the line, and converge. The service finishes what it is switching and stops. Its
nginx site, unit, configuration, tokens, ssh key, program and user are removed. Three things stay for you to do:

- `sudo certbot delete --cert-name <gateway_api_host>` on the gateway, or it goes on renewing the certificate. The role does
  not delete certificates.
- Remove the DNS record.
- Remove the key's line from `fixpi_static_public_keys`, if it sent files. This restarts every board.

If the converge stops at "No port was left off", a switch did not confirm that a port is on again. The message names the
ports. Switch each on from the site, delete `/var/lib/fpgas-gw/switch-on.json`, and converge again.

## When something is wrong

| You see | Look at |
|---|---|
| the converge stops at "Wait until the service answers" | `journalctl -u fpgas-gw`: one line says what is wrong in the configuration |
| an error for each port of a switch | the switch, or its `snmp_rw_community` |
| 401 | the token, and whether the gateway was converged with it |
| 403 from nginx (a page, not JSON) | the caller's address is not in `gateway_api_allow_from`, or it used `http://` |

## Where its parts come from

| Part | From |
|---|---|
| the program | fpgas.online-gw's `main`, at each converge, in an environment of its own |
| the switches and their ports | `/etc/fpgas/switches.yml`, which `switch_vlans` writes from `switches:` |
| the switches' communities | the same `switches:`, in `/etc/fpgas-online/gw.env`, which only root can read. While a switch is asked, the community is in the arguments of the SNMP program, where each user of the gateway can see it, as for the site |
| the boards' console lines | `netconsole` |
| releasing a port's DHCP leases | the script of `pxe`. To run it is the one right that the service's user has |
| the boards' host key | the Pis' root, where `fixpi` makes it |

A converge restarts the service when one of its files, its packages or the switches' file is another than at its last start. The role
writes that down in `/etc/fpgas-online/gw-started` once the service has answered, and puts a note in its place before it changes a
file, so a converge that stopped before the restart is made up for by the next. `web.yml` alone does not run this role.
