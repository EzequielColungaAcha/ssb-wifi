# SSB WiFi Kiosk

Rotating Wi-Fi access point with one QR code, for a Raspberry Pi 3.

The onboard radio joins an upstream Wi-Fi network. Two USB adapters are access points. Only one of them is advertised. When it is time to rotate, the other adapter starts the new network, the QR code switches to it, and the previous network stays up so people already connected are not dropped. The following rotation replaces that previous network.

```
[Upstream Wi-Fi] ~~wlan0~~> [Raspberry Pi 3] ~~wlan1 / wlan2~~> [Guests]
                                 |
                           [Kiosk display]
                           [Sense HAT]
```

Ethernet can stay connected for SSH and installation. It is not the path guest traffic uses. The Wi-Fi uplink has the better route metric.

## Hardware

- Raspberry Pi 3 Model B
- MicroSD card, 16GB recommended
- 5V 3A power supply. A 2.5A supply is tight once two USB radios, a Sense HAT, and HDMI are attached
- HDMI display
- Two USB Wi-Fi adapters with in-kernel `nl80211` AP support (`iw phy` must list `* AP`)
- Sense HAT, optional

The Pi 3's built-in radio is 2.4 GHz only. It is the client, not an access point. Prefer USB adapters that can run 5 GHz access points on channels 36 and 149 so they do not sit on top of the uplink. If an adapter is 2.4 GHz only, the installer uses channels 1 and 11 at 20 MHz.

After boot, `vcgencmd get_throttled` should print `throttled=0x0`.

## Install

Use Raspberry Pi OS Lite or Desktop (Bookworm or Trixie) and install NetworkManager, which current Pi OS already uses.

```bash
sudo apt update && sudo apt upgrade -y
sudo ./install.sh
```

The installer asks for the upstream Wi-Fi name and password. For a non-interactive run:

```bash
sudo SSB_UPLINK_SSID='upstream' SSB_UPLINK_PSK='secret' ./install.sh
```

It pins interface names and will stop if they are not in place yet. Reboot when it says to, then run `sudo ./install.sh` again. The password is kept in `/etc/ssb-ap/config.json` (mode 600).

Names after pinning:

- `wlan0`: onboard `brcmfmac` radio, NetworkManager client
- `wlan1`: first USB access point, `192.168.4.1/24` unless that range overlaps the uplink
- `wlan2`: second USB access point, `192.168.5.1/24`

NetworkManager manages only `wlan0`, as a normal Wi-Fi client. It does not run the access points. `hostapd` and `dnsmasq` own `wlan1` and `wlan2`, and those interfaces are unmanaged. Do not switch the uplink connection to shared mode; that starts a second DHCP server and its own NAT.

If the upstream LAN uses `192.168.4.0/24` or `192.168.5.0/24`, setup moves the guest ranges to a free `/24`.

## What guests see

One QR code, for the active network. "Lugares" is how many more clients can join before that code changes. People already on the previous network stay connected for up to 5 minutes (`rotation_interval_sec`).

The QR changes as soon as 5 clients are on it, so the next person gets a new code. The previous network stays up. Those clients are disconnected only after 5 minutes, or sooner if the new QR also reaches 5 clients and that radio is needed for the next code.

```bash
sudo ssb-show
sudo touch /var/run/ssb-ap/trigger-rotate
```

The Sense HAT middle button sends the same handoff request, at most once every 30 seconds.

## Sense HAT

| Display | Meaning |
| --- | --- |
| Left half, steady green, digit 1 or 2 | Active radio, the one on the QR |
| Right half, blinking amber, digit 1 or 2 | Expiring radio. Off until the first handoff |
| Yellow on one half | That radio's hostapd is restarting |
| Full red | The `wlan0` uplink cannot reach the internet |

The internet check pings through `wlan0`, so a plugged-in Ethernet cable does not make a dead uplink look healthy.

## Configuration

`/etc/ssb-ap/config.json`:

```json
{
  "rotation_interval_sec": 300,
  "client_threshold": 5,
  "ssid_prefix": "ssb-",
  "wan_interface": "wlan0",
  "country_code": "AR",
  "uplink": {
    "ssid": "upstream-network",
    "psk": "upstream-password",
    "key_mgmt": "wpa-psk"
  },
  "ap_interfaces": ["wlan1", "wlan2"],
  "interfaces": {
    "wlan1": { "channel": 36, "hw_mode": "a", "ap_ip": "192.168.4.1" },
    "wlan2": { "channel": 149, "hw_mode": "a", "ap_ip": "192.168.5.1" }
  }
}
```

Kiosk quadrants are still edited in `/opt/ssb-wifi-kiosk/web/static/config.js`. A logo can be placed at `/opt/ssb-wifi-kiosk/web/static/assets/logo.png`.

After changing the uplink password or the guest subnets:

```bash
sudo /opt/ssb-wifi-kiosk/scripts/setup-network.sh
sudo /opt/ssb-wifi-kiosk/scripts/firewall.sh
sudo systemctl restart dnsmasq ssb-ap-rotate
```

## Services

`ssb-ap-addr` puts the static addresses on `wlan1` and `wlan2` at boot. `ssb-firewall` masquerades guest traffic out `wlan0` and clamps TCP MSS. `dnsmasq` answers DHCP and DNS on the two access points only. `ssb-ap-rotate` performs the handoff. `hostapd@wlan2` stays stopped until the first handoff.

```bash
journalctl -u ssb-ap-rotate -f
journalctl -u "ssb-*" -f
sudo systemctl restart ssb-ap-rotate ssb-webserver ssb-sensehat
```

## Checks

```bash
iw dev wlan0 info          # type managed, brcmfmac
iw dev wlan1 info          # type AP
nmcli device status        # wlan1 and wlan2 unmanaged
ip route                   # default via wlan0, metric 50
sudo iptables -t nat -L -n -v
curl -s http://localhost:8080/status
vcgencmd get_throttled
```

Guest traffic is forwarded from `wlan1` and `wlan2` to `wlan0` only.

## Troubleshooting

Access point did not start:

```bash
journalctl -u hostapd@wlan1 -n 50
iw dev wlan1 info
rfkill list
sudo rfkill unblock wlan
```

Guests have no internet:

```bash
ping -I wlan0 -c 1 1.1.1.1
ip route
sudo iptables -t nat -L POSTROUTING -n -v
sudo /opt/ssb-wifi-kiosk/scripts/firewall.sh
```

The kiosk QR is stale:

```bash
curl -s http://localhost:8080/status
journalctl -u ssb-ap-rotate -n 30
```

Sense HAT is dark or stuck red when the uplink is fine:

```bash
ping -I wlan0 -c 1 1.1.1.1
sudo systemctl status ssb-sensehat
```

## Files

| Path | Purpose |
| --- | --- |
| `/opt/ssb-wifi-kiosk/` | Application |
| `/etc/ssb-ap/config.json` | Uplink and AP settings |
| `/etc/systemd/network/10-ssb-onboard.link` | Onboard radio name `wlan0` |
| `/etc/systemd/network/11-ssb-ap1.link` | First USB adapter name `wlan1` |
| `/etc/systemd/network/12-ssb-ap2.link` | Second USB adapter name `wlan2` |
| `/etc/NetworkManager/conf.d/99-ssb.conf` | Leave `wlan1` and `wlan2` unmanaged |
| `/var/run/ssb-ap/rotation-state.json` | Active and expiring radios |
| `/var/run/ssb-ap/current-wlan1.json` | Credentials for that radio |
| `/opt/ssb-wifi-kiosk/web/static/qr.png` | QR for the active network |

## Uninstall

```bash
sudo systemctl disable --now ssb-ap-rotate ssb-webserver ssb-sensehat ssb-kiosk \
  ssb-firewall ssb-ap-addr hostapd@wlan1 hostapd@wlan2 dnsmasq
sudo rm -f /etc/systemd/system/ssb-*.service /etc/systemd/system/hostapd@.service
sudo rm -rf /etc/systemd/system/dnsmasq.service.d/ssb.conf
sudo rm -f /etc/systemd/network/10-ssb-onboard.link \
  /etc/systemd/network/11-ssb-ap1.link /etc/systemd/network/12-ssb-ap2.link \
  /etc/NetworkManager/conf.d/99-ssb.conf \
  /etc/NetworkManager/dispatcher.d/99-ssb-route-metric \
  /etc/dnsmasq.d/ssb-aps.conf
sudo systemctl daemon-reload
sudo rm -rf /opt/ssb-wifi-kiosk /etc/ssb-ap /var/run/ssb-ap /var/log/ssb-ap
sudo rm -f /usr/local/bin/ssb-show
nmcli connection delete ssb-uplink || true
```

## License

MIT
