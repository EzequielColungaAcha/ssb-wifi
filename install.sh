#!/bin/bash
# =========================================================
#  SSB WiFi Kiosk - Installer
#
#  Raspberry Pi 3. The onboard radio is the Wi-Fi uplink.
#  Two USB adapters are access points that alternate one
#  advertised network.
#
#  Usage: sudo ./install.sh
#  Noninteractive uplink: SSB_UPLINK_SSID and SSB_UPLINK_PSK
# =========================================================

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m'

INSTALL_DIR="/opt/ssb-wifi-kiosk"
CONFIG_DIR="/etc/ssb-ap"
RUN_DIR="/var/run/ssb-ap"
LOG_DIR="/var/log/ssb-ap"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "${1:-}" = "--dual" ]; then
    echo "Alternating USB access points are the only setup. Ignoring --dual."
fi

echo -e "${GREEN}"
cat << "EOF"
╔═══════════════════════════════════════════════════════════════════╗
║   SSB WiFi Kiosk                                                  ║
║   Onboard Wi-Fi uplink, two alternating USB access points        ║
║   Raspberry Pi 3 + Sense HAT                                      ║
╚═══════════════════════════════════════════════════════════════════╝
EOF
echo -e "${NC}"

if [ "$EUID" -ne 0 ]; then
    echo -e "${RED}Run as root: sudo ./install.sh${NC}"
    exit 1
fi

if [ -f /proc/device-tree/model ]; then
    echo -e "${GREEN}Device: $(tr -d '\0' < /proc/device-tree/model)${NC}"
else
    echo -e "${YELLOW}This does not look like a Raspberry Pi. Continuing.${NC}"
fi

echo -e "${CYAN}[1/7] Installing packages...${NC}"
apt-get update -qq
apt-get install -y -qq \
    hostapd \
    dnsmasq \
    iptables \
    iptables-persistent \
    network-manager \
    python3 \
    python3-flask \
    python3-pip \
    python3-pil \
    iw \
    ethtool \
    rfkill \
    wireless-tools \
    net-tools \
    curl

if ! apt-get install -y -qq python3-qrcode 2>/dev/null; then
    pip3 install "qrcode[pil]" --break-system-packages 2>/dev/null || pip3 install "qrcode[pil]"
fi

if apt-get install -y -qq sense-hat 2>/dev/null; then
    echo "  sense-hat installed"
else
    echo -e "${YELLOW}  sense-hat not available (optional)${NC}"
fi

apt-get install -y -qq chromium unclutter fonts-dejavu

echo -e "${CYAN}[2/7] Identifying radios...${NC}"

perm_mac() {
    local iface="$1"
    local mac
    mac=$(ethtool -P "$iface" 2>/dev/null | awk '/Permanent address:/ {print $3}')
    if [ -z "$mac" ] || [ "$mac" = "00:00:00:00:00:00" ]; then
        mac=$(cat "/sys/class/net/$iface/address")
    fi
    printf '%s\n' "$mac"
}

phy_of() {
    iw dev "$1" info 2>/dev/null | awk '/wiphy/ {print "phy"$2; exit}'
}

supports_ap() {
    local phy
    phy=$(phy_of "$1")
    [ -n "$phy" ] || return 1
    iw phy "$phy" info 2>/dev/null | awk '
        /Supported interface modes/,/Band / {
            if ($1 == "*" && $2 == "AP") found = 1
        }
        END { exit found ? 0 : 1 }
    '
}

supports_channel() {
    local phy line
    phy=$(phy_of "$1")
    [ -n "$phy" ] || return 1
    line=$(iw phy "$phy" info 2>/dev/null | grep "\[$2\]" | head -n 1 || true)
    [ -n "$line" ] || return 1
    case "$line" in
        *disabled*) return 1 ;;
    esac
    return 0
}

ONBOARD=""
USB_LIST=()
for path in /sys/class/net/*; do
    [ -d "$path/phy80211" ] || continue
    name=$(basename "$path")
    driver=""
    if [ -L "$path/device/driver" ]; then
        driver=$(basename "$(readlink -f "$path/device/driver")")
    fi
    devpath=$(readlink -f "$path/device" 2>/dev/null || true)
    if [ "$driver" = "brcmfmac" ] || [[ "$devpath" == *"/mmc"* ]] || [[ "$devpath" == */sdio/* ]]; then
        ONBOARD="$name"
        echo "  onboard: $name ($driver)"
    elif supports_ap "$name"; then
        USB_LIST+=("$name")
        echo "  usb ap:  $name ($driver)"
    else
        echo -e "${YELLOW}  ignoring $name ($driver): no AP mode${NC}"
    fi
done

if [ -z "$ONBOARD" ]; then
    echo -e "${RED}Onboard brcmfmac radio not found. wlan0 must be the Pi 3's built-in Wi-Fi.${NC}"
    exit 1
fi
if [ "${#USB_LIST[@]}" -lt 2 ]; then
    echo -e "${RED}Need two USB adapters that support AP mode. Found ${#USB_LIST[@]}.${NC}"
    echo "Check with: iw phy"
    exit 1
fi
if [ "${#USB_LIST[@]}" -gt 2 ]; then
    echo -e "${YELLOW}More than two AP adapters are plugged in. Using the two lowest permanent MACs.${NC}"
fi

mapfile -t SORTED_USB < <(
    for iface in "${USB_LIST[@]}"; do
        printf '%s %s\n' "$(perm_mac "$iface")" "$iface"
    done | sort | awk '{print $2}'
)
AP1_NOW="${SORTED_USB[0]}"
AP2_NOW="${SORTED_USB[1]}"
AP1_MAC=$(perm_mac "$AP1_NOW")
AP2_MAC=$(perm_mac "$AP2_NOW")

mkdir -p /etc/systemd/network
cat > /etc/systemd/network/10-ssb-onboard.link << EOF
[Match]
Driver=brcmfmac

[Link]
Name=wlan0
EOF
cat > /etc/systemd/network/11-ssb-ap1.link << EOF
[Match]
PermanentMACAddress=$AP1_MAC

[Link]
Name=wlan1
EOF
cat > /etc/systemd/network/12-ssb-ap2.link << EOF
[Match]
PermanentMACAddress=$AP2_MAC

[Link]
Name=wlan2
EOF
echo "  pinned wlan0=onboard  wlan1=$AP1_MAC  wlan2=$AP2_MAC"

COUNTRY="AR"
if [ -f "$CONFIG_DIR/config.json" ]; then
    COUNTRY=$(python3 -c "import json; print(json.load(open('$CONFIG_DIR/config.json')).get('country_code', 'AR'))" 2>/dev/null || echo "AR")
fi
iw reg set "$COUNTRY" 2>/dev/null || true
sleep 1

HW_MODE="a"
CH1="36"
CH2="149"
HT='[HT40+][SHORT-GI-20][SHORT-GI-40]'
if supports_channel "$AP1_NOW" 36 && supports_channel "$AP2_NOW" 149; then
    echo -e "${GREEN}  5 GHz AP channels 36 and 149${NC}"
else
    HW_MODE="g"
    CH1="1"
    CH2="11"
    HT='[SHORT-GI-20]'
    echo -e "${YELLOW}  5 GHz AP channels are not available. Using 2.4 GHz channels 1 and 11.${NC}"
    echo "  The onboard uplink is also 2.4 GHz, so keep the USB adapters apart from that antenna if you can."
fi

NAMES_OK=false
if [ "$ONBOARD" = "wlan0" ] && [ "$AP1_NOW" = "wlan1" ] && [ "$AP2_NOW" = "wlan2" ]; then
    NAMES_OK=true
fi

echo -e "${CYAN}[3/7] Installing application files...${NC}"

if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
    DESKTOP_USER="$SUDO_USER"
elif id pi >/dev/null 2>&1; then
    DESKTOP_USER="pi"
else
    DESKTOP_USER=$(getent passwd | awk -F: '$3 >= 1000 && $3 < 65534 {print $1; exit}')
fi
if [ -z "$DESKTOP_USER" ]; then
    echo -e "${RED}Could not detect the desktop user${NC}"
    exit 1
fi
DESKTOP_HOME="/home/$DESKTOP_USER"
usermod -aG video,audio,input,tty "$DESKTOP_USER" || true

mkdir -p "$INSTALL_DIR" "$CONFIG_DIR" "$RUN_DIR" "$LOG_DIR" "$INSTALL_DIR/web/static/assets"
chmod 755 "$INSTALL_DIR"
chmod 700 "$CONFIG_DIR" "$RUN_DIR" "$LOG_DIR"

cp -r "$SCRIPT_DIR/ap" "$SCRIPT_DIR/qr" "$SCRIPT_DIR/web" "$SCRIPT_DIR/sensehat" "$SCRIPT_DIR/scripts" "$INSTALL_DIR/"
if [ ! -f "$CONFIG_DIR/config.json" ]; then
    cp "$SCRIPT_DIR/config/ssb-ap.json" "$CONFIG_DIR/config.json"
fi
chmod +x "$INSTALL_DIR/scripts/"*.sh "$INSTALL_DIR/scripts/ssb-show" \
    "$INSTALL_DIR/ap/ap_rotate.py" "$INSTALL_DIR/qr/make_qr.py" \
    "$INSTALL_DIR/web/server.py" "$INSTALL_DIR/sensehat/sensehat_monitor.py"
ln -sf "$INSTALL_DIR/scripts/ssb-show" /usr/local/bin/ssb-show

EXISTING_SSID=$(python3 -c "import json; print(json.load(open('$CONFIG_DIR/config.json')).get('uplink', {}).get('ssid', ''))" 2>/dev/null || true)
EXISTING_PSK=$(python3 -c "import json; print(json.load(open('$CONFIG_DIR/config.json')).get('uplink', {}).get('psk', ''))" 2>/dev/null || true)

if [ -n "${SSB_UPLINK_SSID:-}" ]; then
    UPLINK_SSID="$SSB_UPLINK_SSID"
    UPLINK_PSK="${SSB_UPLINK_PSK:-}"
elif [ -n "$EXISTING_SSID" ] && [ -n "$EXISTING_PSK" ]; then
    UPLINK_SSID="$EXISTING_SSID"
    UPLINK_PSK="$EXISTING_PSK"
    echo "  Keeping saved uplink SSID: $UPLINK_SSID"
elif [ -t 0 ]; then
    read -r -p "Upstream Wi-Fi SSID: " UPLINK_SSID
    read -r -s -p "Upstream Wi-Fi password: " UPLINK_PSK
    echo
else
    UPLINK_SSID=""
    UPLINK_PSK=""
fi

if [ -z "$UPLINK_SSID" ] || [ -z "$UPLINK_PSK" ]; then
    echo -e "${RED}Uplink SSID and password are required.${NC}"
    echo "Re-run interactively, or set SSB_UPLINK_SSID and SSB_UPLINK_PSK."
    exit 1
fi

python3 - "$CONFIG_DIR/config.json" "$UPLINK_SSID" "$UPLINK_PSK" "$HW_MODE" "$CH1" "$CH2" "$HT" "$COUNTRY" << 'PY'
import json, os, sys
path, ssid, psk, hw, ch1, ch2, ht, country = sys.argv[1:9]
with open(path) as fh:
    cfg = json.load(fh)
cfg["wan_interface"] = "wlan0"
cfg.pop("dual_ap_mode", None)
cfg["country_code"] = country
cfg["ap_interfaces"] = ["wlan1", "wlan2"]
cfg["uplink"] = {"ssid": ssid, "psk": psk, "key_mgmt": "wpa-psk"}
ifaces = cfg.setdefault("interfaces", {})
ifaces.pop("wlan0", None)

def ensure(name, channel, gw, start, end):
    info = ifaces.setdefault(name, {})
    info["enabled"] = True
    info.setdefault("ap_ip", gw)
    info.setdefault("ap_netmask", "255.255.255.0")
    info.setdefault("dhcp_range_start", start)
    info.setdefault("dhcp_range_end", end)
    info.setdefault("dhcp_lease_time", "10m")
    info["channel"] = int(channel)
    info["hw_mode"] = hw
    info["ht_capab"] = ht

ensure("wlan1", ch1, "192.168.4.1", "192.168.4.10", "192.168.4.100")
ensure("wlan2", ch2, "192.168.5.1", "192.168.5.10", "192.168.5.100")
with open(path, "w") as fh:
    json.dump(cfg, fh, indent=2)
    fh.write("\n")
os.chmod(path, 0o600)
PY

mkdir -p /etc/NetworkManager/conf.d /etc/NetworkManager/dispatcher.d
cp "$SCRIPT_DIR/scripts/99-ssb-nm.conf" /etc/NetworkManager/conf.d/99-ssb.conf
cp "$SCRIPT_DIR/scripts/nm-dispatcher-ssb" /etc/NetworkManager/dispatcher.d/99-ssb-route-metric
chmod 755 /etc/NetworkManager/dispatcher.d/99-ssb-route-metric

if command -v raspi-config >/dev/null 2>&1; then
    raspi-config nonint do_wifi_country "$COUNTRY" 2>/dev/null || true
fi
printf 'options cfg80211 ieee80211_regdom=%s\n' "$COUNTRY" > /etc/modprobe.d/cfg80211.conf

if [ "$NAMES_OK" != true ]; then
    echo ""
    echo -e "${YELLOW}Interface names are not pinned yet.${NC}"
    echo "  onboard is '$ONBOARD' (needs wlan0)"
    echo "  $AP1_MAC is '$AP1_NOW' (needs wlan1)"
    echo "  $AP2_MAC is '$AP2_NOW' (needs wlan2)"
    echo ""
    echo "Reboot so the .link files take effect, then run sudo ./install.sh again."
    echo "The uplink password is already saved in $CONFIG_DIR/config.json."
    exit 2
fi

echo -e "${CYAN}[4/7] Configuring NetworkManager, hostapd, and dnsmasq...${NC}"
systemctl enable NetworkManager >/dev/null 2>&1 || true
systemctl restart NetworkManager >/dev/null 2>&1 || true
nmcli general reload >/dev/null 2>&1 || true

systemctl stop hostapd 2>/dev/null || true
systemctl stop "hostapd@wlan0" 2>/dev/null || true
systemctl stop "hostapd@wlan1" 2>/dev/null || true
systemctl stop "hostapd@wlan2" 2>/dev/null || true
systemctl stop dnsmasq 2>/dev/null || true
systemctl unmask hostapd 2>/dev/null || true
systemctl disable hostapd 2>/dev/null || true
if [ -L /etc/hostapd/hostapd.conf ]; then
    rm -f /etc/hostapd/hostapd.conf
fi
mkdir -p /etc/hostapd /etc/dnsmasq.d
echo 'DAEMON_CONF=""' > /etc/default/hostapd

cp "$SCRIPT_DIR/systemd/hostapd@.service" /etc/systemd/system/
mkdir -p /etc/systemd/system/dnsmasq.service.d
cp "$SCRIPT_DIR/systemd/dnsmasq.service.d/ssb.conf" /etc/systemd/system/dnsmasq.service.d/ssb.conf

"$INSTALL_DIR/scripts/setup-network.sh"
"$INSTALL_DIR/scripts/firewall.sh"

echo -e "${CYAN}[5/7] Installing systemd services...${NC}"
for svc in "$SCRIPT_DIR/systemd/"*.service; do
    cp "$svc" /etc/systemd/system/
done
systemctl daemon-reload
systemctl enable ssb-ap-addr ssb-firewall ssb-ap-rotate ssb-webserver ssb-sensehat dnsmasq
systemctl enable hostapd@wlan1 hostapd@wlan2

echo -e "${CYAN}[6/7] Configuring the desktop kiosk...${NC}"
AUTOSTART_DIR="$DESKTOP_HOME/.config/lxsession/LXDE-pi"
mkdir -p "$AUTOSTART_DIR"
cat > "$AUTOSTART_DIR/autostart" << 'EOF'
@lxpanel --profile LXDE-pi
@pcmanfm --desktop --profile LXDE-pi
@xset s off
@xset -dpms
@xset s noblank
@unclutter -idle 0.5 -root
@bash /opt/ssb-wifi-kiosk/scripts/start-kiosk.sh
EOF
chown -R "$DESKTOP_USER:$DESKTOP_USER" "$DESKTOP_HOME/.config"

cat > "$INSTALL_DIR/scripts/start-kiosk.sh" << 'EOF'
#!/bin/bash
LOG_FILE="/tmp/ssb-kiosk.log"
exec > "$LOG_FILE" 2>&1
echo "Starting SSB Kiosk at $(date)"

for i in {1..60}; do
    if curl -s http://localhost:8080/health > /dev/null 2>&1; then
        echo "Web server ready after $i seconds"
        break
    fi
    sleep 1
done

sleep 2
exec chromium \
    --kiosk \
    --noerrdialogs \
    --disable-infobars \
    --disable-session-crashed-bubble \
    --disable-restore-session-state \
    --disable-features=TranslateUI \
    --disable-pinch \
    --overscroll-history-navigation=0 \
    --incognito \
    --check-for-update-interval=31536000 \
    --disable-component-update \
    --disable-background-networking \
    --disable-sync \
    --no-first-run \
    --start-fullscreen \
    --window-position=0,0 \
    http://localhost:8080
EOF
chmod +x "$INSTALL_DIR/scripts/start-kiosk.sh"

if command -v raspi-config >/dev/null 2>&1; then
    raspi-config nonint do_boot_behaviour B4 2>/dev/null || true
elif [ -f /etc/lightdm/lightdm.conf ]; then
    sed -i "s/^#\\?autologin-user=.*/autologin-user=$DESKTOP_USER/" /etc/lightdm/lightdm.conf
fi

echo -e "${CYAN}[7/7] Starting services...${NC}"
systemctl restart ssb-ap-addr
systemctl restart ssb-firewall
systemctl restart dnsmasq
systemctl restart ssb-ap-rotate
sleep 3
systemctl restart ssb-webserver
systemctl restart ssb-sensehat || true

echo ""
for svc in dnsmasq ssb-ap-rotate ssb-webserver ssb-sensehat hostapd@wlan1; do
    if systemctl is-active --quiet "$svc"; then
        echo -e "  $svc: ${GREEN}running${NC}"
    else
        echo -e "  $svc: ${YELLOW}not running yet${NC}"
    fi
done
if systemctl is-active --quiet hostapd@wlan2; then
    echo -e "  hostapd@wlan2: ${GREEN}running${NC}"
else
    echo -e "  hostapd@wlan2: ${BLUE}starts on the first handoff${NC}"
fi

echo ""
echo -e "${GREEN}Installation complete.${NC}"
echo "  Uplink:    wlan0 via NetworkManager ($UPLINK_SSID)"
echo "  Active AP: wlan1, then alternates with wlan2"
echo "  Kiosk:     http://localhost:8080"
echo "  Credentials: sudo ssb-show"
echo "  Handoff:   sudo touch /var/run/ssb-ap/trigger-rotate"
echo ""
echo "Use a 5V 3A supply. Two USB radios, the Sense HAT, and HDMI are tight on a Pi 3."
echo "After boot, vcgencmd get_throttled should print throttled=0x0."
echo "Reboot once to confirm the kiosk autologin: sudo reboot"
