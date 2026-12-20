#!/bin/bash
# =========================================================
#  SSB WiFi Kiosk - Firewall and NAT
#
#  Masquerade guest traffic out the onboard uplink (wlan0).
#  DHCP and DNS are served on the USB access points only.
# =========================================================

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

if [ "$EUID" -ne 0 ]; then
    echo -e "${RED}Error: This script must run as root${NC}"
    exit 1
fi

CONFIG_FILE="/etc/ssb-ap/config.json"
WAN_INTERFACE="wlan0"
AP_INTERFACES="wlan1 wlan2"
WEB_PORT="8080"

if [ -f "$CONFIG_FILE" ]; then
    eval "$(python3 - "$CONFIG_FILE" << 'PY'
import json, shlex, sys
cfg = json.load(open(sys.argv[1]))
wan = cfg.get("wan_interface", "wlan0")
aps = [iface for iface in cfg.get("ap_interfaces", ["wlan1", "wlan2"])
       if cfg.get("interfaces", {}).get(iface, {}).get("enabled", True)]
print(f"WAN_INTERFACE={shlex.quote(wan)}")
print("AP_INTERFACES=" + shlex.quote(" ".join(aps)))
print(f"WEB_PORT={shlex.quote(str(cfg.get('web_port', 8080)))}")
PY
)"
fi

echo -e "${GREEN}SSB WiFi Kiosk - Configuring firewall${NC}"
echo -e "${YELLOW}WAN: ${WAN_INTERFACE}${NC}"
echo -e "${YELLOW}Access points: ${AP_INTERFACES}${NC}"

cat > /etc/sysctl.d/99-ssb-ap.conf << EOF
net.ipv4.ip_forward=1
net.ipv4.conf.all.rp_filter=2
net.ipv4.conf.default.rp_filter=2
EOF
sysctl -w net.ipv4.ip_forward=1 >/dev/null
sysctl -w net.ipv4.conf.all.rp_filter=2 >/dev/null || true
sysctl -w net.ipv4.conf.default.rp_filter=2 >/dev/null || true

iptables -F
iptables -t nat -F
iptables -t mangle -F
iptables -X 2>/dev/null || true

iptables -P INPUT ACCEPT
iptables -P FORWARD ACCEPT
iptables -P OUTPUT ACCEPT

iptables -t nat -A POSTROUTING -o "${WAN_INTERFACE}" -j MASQUERADE
iptables -t mangle -A FORWARD -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu
iptables -A FORWARD -m state --state ESTABLISHED,RELATED -j ACCEPT

for iface in ${AP_INTERFACES}; do
    echo "Allowing ${iface} -> ${WAN_INTERFACE}"
    iptables -A FORWARD -i "$iface" -o "${WAN_INTERFACE}" -j ACCEPT
    iptables -A INPUT -i "$iface" -p udp --dport 67:68 -j ACCEPT
    iptables -A INPUT -i "$iface" -p udp --dport 53 -j ACCEPT
    iptables -A INPUT -i "$iface" -p tcp --dport 53 -j ACCEPT
    iptables -A INPUT -i "$iface" -p tcp --dport "${WEB_PORT}" -j ACCEPT
    sysctl -w "net.ipv4.conf.${iface}.rp_filter=2" >/dev/null 2>&1 || true
done

mkdir -p /etc/iptables
iptables-save > /etc/iptables/rules.v4

echo -e "${GREEN}Firewall configured. NAT egress is ${WAN_INTERFACE}.${NC}"
