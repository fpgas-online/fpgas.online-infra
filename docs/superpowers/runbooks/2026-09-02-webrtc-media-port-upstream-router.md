# Runbook: open the WebRTC media port on the upstream router (IPv4 DNAT)

> The upstream router's host name was replaced by its role on 7 October 2026, under Tim's rule that fpgas.online does not name that host; the record is otherwise unchanged.

Date: 2026-09-02. Companion to `roles/webrtc` (mediamtx WHEP streaming).

## Why a manual step exists

WebRTC media (ICE) runs on UDP (with TCP fallback) on a single muxed port,
`webrtc_media_port` (8189), terminated by mediamtx on tweed. IPv6 viewers
reach tweed directly (`2404:e80:a137:2100::1`; tweed's own nftables input
accepts the port - roles/firewall). IPv4 viewers must come through the one
public address, the upstream router's `87.121.95.37` - and the upstream router is **not managed
by this repository**: its nginx SNI proxy handles only TCP :443
(`/etc/nginx/HTTPS-SNI-PROXY.md` on the upstream router), which WebRTC's UDP media cannot
ride. WHEP *signalling* needs nothing here: it is plain HTTPS, proxied like
every other request to `/cam/<host>/whep`.

## The change (on the upstream router, by hand)

Static port-forwards live in the `published_dnat4` map in
`/etc/nftables.d/zones.nft` (forward traffic is auto-accepted by the
`ct status dnat` rule in `fw.nft`). Add the tweed transit address for both
protocols:

```
    udp . 8189 : 10.99.21.2,        # WebRTC media -> tweed mediamtx
    tcp . 8189 : 10.99.21.2,        # (TCP fallback for UDP-blocked clients)
```

then `sudo nft -f /etc/nftables.conf` and commit /etc (etckeeper).

## Verification

- From a host outside welland:
  `nc -u -z -w2 87.121.95.37 8189` proves nothing by itself (ICE only
  answers valid STUN), so instead open a board page and check
  `chrome://webrtc-internals` shows a succeeded candidate pair to
  `87.121.95.37:8189` (IPv4 client) or `2404:e80:a137:2100::1:8189` (IPv6).
- On tweed: `sudo nft list chain inet filter input | grep 8189` shows the
  accepts and their packet counters moving while a WHEP session runs.
- On the upstream router: `sudo nft list map inet fw published_dnat4` includes the two
  8189 entries; `sudo nft list counters | grep dnat_fwd` moves.

## Deploy ordering (whole WebRTC series)

1. infra: this branch (mediamtx role + firewall + vhost include) converges
   tweed; then the manual DNAT on the upstream router above.
2. (History: since infra issue 203 the RTMP server is `nginx-rtmp.service`,
   an nginx of its own, and is restarted, never reloaded, on any change; the
   step below now happens by itself.) Move the publishers onto the new nginx config. mediamtx pulls each
   camera from nginx-rtmp on demand, which only works once `wait_video on`
   is gone from the worker the Pi is publishing to - and an nginx reload
   leaves existing publishers on the OLD worker. Either restart nginx once
   in a quiet moment (`sudo systemctl restart nginx`; drops web-terminal
   websockets, the Pis' fpgas-cam reconnects within seconds) or restart
   `fpgas-cam` on the Pis. Check with a pull of any live camera:
   `curl -s http://127.0.0.1:9997/v3/paths/list` on tweed shows
   `cam/<host>` `ready: true` a few seconds after the board page is opened;
   `journalctl -u mediamtx` must not show `not enough bytes`.
3. fpgas.online-site WHEP player.

No Pi-side change is needed: fpgas.online-cam `rtsp-publish` (the RTSP tee)
is NOT part of this design. A Pi that already runs it probes tweed:8554,
finds it closed, and publishes RTMP only.
