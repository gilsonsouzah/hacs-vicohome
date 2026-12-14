# VicoHome for Home Assistant

<img src="https://raw.githubusercontent.com/gilsonsouzah/hacs-vicohome/main/custom_components/vicohome/brand/icon.png" alt="VicoHome" width="128">

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![GitHub Release](https://img.shields.io/github/release/gilsonsouzah/hacs-vicohome.svg)](https://github.com/gilsonsouzah/hacs-vicohome/releases)
[![License](https://img.shields.io/github/license/gilsonsouzah/hacs-vicohome.svg)](LICENSE)

Unofficial Home Assistant integration for VicoHome cameras (tested with the X83). It talks to
the same cloud as the VicoHome app, so the cameras don't need to be on Home Assistant's network.

## Features

- Every camera on the account becomes a device; cameras added to the account later show up on
  the next poll, without reloading.
- **Camera**: the latest cloud snapshot, and live view through Home Assistant's native WebRTC
  player (no go2rtc, no add-on).
- **Sensors**: battery, Wi-Fi signal, last cloud event.
- **Binary sensors**: motion (a new cloud event in the last 90 s), charging, online.

## Installation

1. HACS → Integrations → ⋮ → Custom repositories → add
   `https://github.com/gilsonsouzah/hacs-vicohome` (category: Integration).
2. Install **VicoHome** and restart Home Assistant.
3. Settings → Devices & services → Add integration → **VicoHome**: email, password, region and,
   optionally, your own TURN server (see below). The TURN server can be changed later under
   **Configure**.

VicoHome keeps **one session per account**: signing in here signs the official app out of the
same account, and vice versa. Use a second VicoHome account with your cameras shared to it.

## Live view

Home Assistant only relays the signaling; video goes straight from the camera to your browser,
end-to-end encrypted (DTLS-SRTP), or through a TURN relay when there's no direct path.

- On the camera's own network the live view connects directly.
- Away from it, a battery camera woken up by the live view announces **only its LAN address**.
  Standard TURN relays (VicoHome's included, which the browser gets automatically) drop its
  packets; your own coturn with `server-relay` accepts them. Tested with an X83 woken from sleep:
  H.264 640×360 with audio through the relay. A camera that was already awake also announces its
  public address; VicoHome's relays alone have not been tested in that case.
- With your own TURN server configured, the browser gets only it, not VicoHome's relays: with
  both offered, the live view never connected on an iPhone over 5G.
- The camera sends video in 1532-byte UDP packets, above the usual ~1200 bytes of WebRTC, so
  they always travel as IP fragments. Wherever the second fragment is lost, the live view
  connects but shows no picture (audio packets are small and still pass). We saw this behind a
  home router with hardware offload, which corrupted the fragments on its port forward, and on
  Oracle Cloud, which drops most of them. Hence the TURN setup below: the browser reaches the
  relay over TCP, and the relay runs on a host whose network keeps the fragments.

To spare the battery, each camera serves one live viewer at a time, waits 20 s between
wake-ups and closes a live view after 5 minutes.

### Own TURN server

Run [coturn](https://github.com/coturn/coturn) on a host reachable from the internet, ideally a
VPS with the public IP on its own interface, and open TCP `3478` (browsers) and UDP
`49160-49179` (the camera) to it. Example with Docker Compose (`203.0.113.10` is the public IP,
`192.168.1.10` the host's LAN IP; drop `/192.168.1.10` if the host has the public IP itself):

```yaml
services:
  coturn:
    image: coturn/coturn:4.19.2
    restart: unless-stopped
    network_mode: host
    command:
      - --listening-port=3478
      - --external-ip=203.0.113.10/192.168.1.10
      - --min-port=49160
      - --max-port=49179
      - --realm=vicohome
      - --use-auth-secret
      - --static-auth-secret=${TURN_SECRET:?set TURN_SECRET}
      - --fingerprint
      - --server-relay
      - --no-tcp-relay
      - --no-tls
      - --no-multicast-peers
      - --denied-peer-ip=0.0.0.0-0.255.255.255
      - --denied-peer-ip=10.0.0.0-10.255.255.255
      - --denied-peer-ip=100.64.0.0-100.127.255.255
      - --denied-peer-ip=127.0.0.0-127.255.255.255
      - --denied-peer-ip=169.254.0.0-169.254.255.255
      - --denied-peer-ip=172.16.0.0-172.31.255.255
      - --denied-peer-ip=192.168.0.0-192.168.255.255
      - --user-quota=10
      - --total-quota=30
      - --max-bps=1250000
      - --log-file=stdout
      - --simple-log
      - --pidfile=/tmp/turnserver.pid
```

Put a long random `TURN_SECRET` in the `.env` next to it (e.g. `openssl rand -hex 32`). Then, in
the integration:

- **TURN URLs**: `turn:203.0.113.10:3478?transport=tcp`, plus
  `turn:192.168.1.10:3478?transport=tcp` if the host is behind your router and it has no NAT
  loopback. Over TCP the relay's packets to the browser are never fragmented, so the home
  router and mobile carriers can't lose half of them.
- **TURN shared secret**: the same `TURN_SECRET`.

Home Assistant derives short-lived credentials from the secret (coturn's TURN REST API), so the
secret never reaches the browser. `server-relay` lets anyone send packets to a relay port that
is already allocated, so keep the secret private and keep the private ranges denied as above:
the relay must never reach your LAN.

## Credits

- [vicolocal](https://github.com/averagenative/vicolocal) (MIT) for the compressed SDP format,
  ported in `sdp.py`.
- [vicocam](https://github.com/eddieb999-sudo/vicocam) for the cloud API starting point.

Not affiliated with VicoHome. The cloud API is undocumented and may change.
