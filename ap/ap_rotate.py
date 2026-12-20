#!/usr/bin/env python3
"""
SSB WiFi Kiosk - AP rotation daemon

wlan0 is the onboard uplink and is never an access point.
wlan1 and wlan2 are USB access points that alternate one advertised network:

  * The active radio is the one shown on the kiosk QR code.
  * The QR switches as soon as that radio reaches the client threshold.
  * The previous radio stays up so those clients are not kicked, until the
    grace period ends or the new QR fills and needs the radio back.

A handoff runs when the active radio reaches the client threshold, or when
/var/run/ssb-ap/trigger-rotate appears. rotation_interval_sec is how long the
previous network keeps its clients after the QR moves.
"""

import json
import logging
import os
import secrets
import signal
import string
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict

CONFIG_PATH = "/etc/ssb-ap/config.json"
DEFAULT_CONFIG = {
    "rotation_interval_sec": 300,
    "client_threshold": 5,
    "ssid_prefix": "ssb-",
    "ssid_length": 6,
    "password_length": 16,
    "wan_interface": "wlan0",
    "country_code": "AR",
    "log_retention_count": 100,
    "manual_rotation_cooldown_sec": 30,
    "ap_interfaces": ["wlan1", "wlan2"],
    "interfaces": {
        "wlan1": {
            "enabled": True,
            "ap_ip": "192.168.4.1",
            "ap_netmask": "255.255.255.0",
            "dhcp_range_start": "192.168.4.10",
            "dhcp_range_end": "192.168.4.100",
            "dhcp_lease_time": "10m",
            "channel": 36,
            "hw_mode": "a",
            "ht_capab": "[HT40+][SHORT-GI-20][SHORT-GI-40]",
        },
        "wlan2": {
            "enabled": True,
            "ap_ip": "192.168.5.1",
            "ap_netmask": "255.255.255.0",
            "dhcp_range_start": "192.168.5.10",
            "dhcp_range_end": "192.168.5.100",
            "dhcp_lease_time": "10m",
            "channel": 149,
            "hw_mode": "a",
            "ht_capab": "[HT40+][SHORT-GI-20][SHORT-GI-40]",
        },
    },
}

RUN_DIR = Path("/var/run/ssb-ap")
LOG_DIR = Path("/var/log/ssb-ap")
ROTATIONS_LOG_FILE = LOG_DIR / "rotations.json"
STATE_FILE = RUN_DIR / "rotation-state.json"
TRIGGER_FILE = RUN_DIR / "trigger-rotate"

HOSTAPD_TEMPLATE_DIR = "/opt/ssb-wifi-kiosk/ap"
QR_GENERATOR = "/opt/ssb-wifi-kiosk/qr/make_qr.py"
QR_OUTPUT = "/opt/ssb-wifi-kiosk/web/static/qr.png"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("ap-rotate")


@dataclass
class Credentials:
    interface: str
    ssid: str
    password: str
    created_at: float
    expires_at: float
    rotation_reason: str


@dataclass
class InterfaceStatus:
    interface: str
    enabled: bool
    role: str  # "active", "expiring", "idle"
    state: str  # "ready", "rotating", "error", "disabled", "idle"
    ssid: str
    created_at: float
    expires_at: float
    time_remaining: int
    client_count: int
    last_rotation_reason: str
    last_error: Optional[str] = None


class APInstance:
    """One USB access-point radio."""

    def __init__(self, interface: str, config: dict, global_config: dict):
        self.interface = interface
        self.config = config
        self.global_config = global_config
        self.role = "idle"
        self.current_creds: Optional[Credentials] = None
        self.rotation_lock = threading.Lock()

        self.status_file = RUN_DIR / f"status-{interface}.json"
        self.creds_file = RUN_DIR / f"current-{interface}.json"
        self.hostapd_conf = Path(f"/etc/hostapd/hostapd-{interface}.conf")
        self.template_file = Path(f"{HOSTAPD_TEMPLATE_DIR}/hostapd-{interface}-template.conf")
        if not self.template_file.exists():
            self.template_file = Path(f"{HOSTAPD_TEMPLATE_DIR}/hostapd-template.conf")

    def is_interface_available(self) -> bool:
        try:
            result = subprocess.run(
                ["ip", "link", "show", self.interface],
                capture_output=True,
                timeout=5,
            )
            return result.returncode == 0
        except Exception:
            return False

    def get_client_count(self) -> int:
        try:
            result = subprocess.run(
                ["iw", "dev", self.interface, "station", "dump"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0:
                return sum(
                    1 for line in result.stdout.split("\n")
                    if line.strip().startswith("Station")
                )
            return 0
        except Exception as e:
            logger.debug(f"Error getting client count for {self.interface}: {e}")
            return 0

    def generate_ssid(self) -> str:
        prefix = self.global_config["ssid_prefix"]
        length = self.global_config["ssid_length"]
        chars = string.ascii_lowercase + string.digits
        random_part = "".join(secrets.choice(chars) for _ in range(length))
        return f"{prefix}{random_part}"

    def generate_password(self) -> str:
        length = self.global_config["password_length"]
        chars = string.ascii_letters + string.digits
        return "".join(secrets.choice(chars) for _ in range(length))

    def _ht_capab(self) -> str:
        configured = self.config.get("ht_capab")
        if configured:
            return configured
        if self.config.get("hw_mode", "g") == "a":
            return "[HT40+][SHORT-GI-20][SHORT-GI-40]"
        return "[SHORT-GI-20]"

    def write_hostapd_config(self, ssid: str, password: str) -> bool:
        try:
            if not self.template_file.exists():
                logger.error(f"hostapd template not found: {self.template_file}")
                return False

            with open(self.template_file, "r") as f:
                template = f.read()

            hw_mode = self.config.get("hw_mode", "g")
            replacements = {
                "{{SSID}}": ssid,
                "{{PASSWORD}}": password,
                "{{INTERFACE}}": self.interface,
                "{{CHANNEL}}": str(self.config.get("channel", 6)),
                "{{COUNTRY_CODE}}": self.global_config["country_code"],
                "{{HW_MODE}}": hw_mode,
                "{{HT_CAPAB}}": self._ht_capab(),
            }
            config_content = template
            for key, value in replacements.items():
                config_content = config_content.replace(key, value)

            self.hostapd_conf.parent.mkdir(parents=True, exist_ok=True)
            with open(self.hostapd_conf, "w") as f:
                f.write(config_content)
            os.chmod(self.hostapd_conf, 0o600)
            logger.info(
                f"Wrote hostapd config for {self.interface}: "
                f"SSID={ssid} hw_mode={hw_mode} channel={self.config.get('channel')}"
            )
            return True
        except Exception as e:
            logger.error(f"Failed to write hostapd config for {self.interface}: {e}")
            return False

    def generate_qr(self, ssid: str, password: str) -> bool:
        """Write the single kiosk QR for the network that is about to be active."""
        try:
            result = subprocess.run(
                [sys.executable, QR_GENERATOR, ssid, password, QR_OUTPUT],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode == 0:
                logger.info(f"Active QR updated from {self.interface}")
                return True
            logger.error(f"QR generation failed for {self.interface}: {result.stderr}")
            return False
        except Exception as e:
            logger.error(f"Error generating QR for {self.interface}: {e}")
            return False

    def restart_hostapd(self) -> bool:
        service_name = f"hostapd@{self.interface}"
        try:
            result = subprocess.run(
                ["systemctl", "restart", service_name],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode == 0:
                logger.info(f"{service_name} restarted")
                return True
            logger.error(f"{service_name} restart failed: {result.stderr.strip()}")
            return False
        except subprocess.TimeoutExpired:
            logger.error(f"Timeout restarting hostapd for {self.interface}")
            return False
        except Exception as e:
            logger.error(f"Error restarting hostapd for {self.interface}: {e}")
            return False

    def ensure_address(self) -> bool:
        """Put the AP address back. hostapd can clear it while switching modes."""
        ip = self.config.get("ap_ip")
        if not ip:
            return False
        try:
            subprocess.run(
                ["ip", "link", "set", self.interface, "up"],
                check=True,
                timeout=5,
            )
            subprocess.run(
                ["ip", "addr", "replace", f"{ip}/24", "dev", self.interface],
                check=True,
                timeout=5,
            )
            subprocess.run(
                ["iw", "dev", self.interface, "set", "power_save", "off"],
                capture_output=True,
                timeout=5,
            )
            logger.info(f"{self.interface} address {ip}/24")
            return True
        except Exception as e:
            logger.error(f"Failed to assign {ip} on {self.interface}: {e}")
            return False

    def save_credentials(self):
        if not self.current_creds:
            return
        try:
            temp_file = self.creds_file.with_suffix(".tmp")
            with open(temp_file, "w") as f:
                json.dump(asdict(self.current_creds), f, indent=2)
            os.chmod(temp_file, 0o600)
            os.rename(temp_file, self.creds_file)
        except Exception as e:
            logger.error(f"Failed to save credentials for {self.interface}: {e}")

    def update_status(self, state: str, error: Optional[str] = None):
        try:
            now = time.time()
            time_remaining = 0
            if self.current_creds and self.current_creds.expires_at > now:
                time_remaining = int(self.current_creds.expires_at - now)

            status = InterfaceStatus(
                interface=self.interface,
                enabled=self.config.get("enabled", True),
                role=self.role,
                state=state,
                ssid=self.current_creds.ssid if self.current_creds else "",
                created_at=self.current_creds.created_at if self.current_creds else 0,
                expires_at=self.current_creds.expires_at if self.current_creds else 0,
                time_remaining=time_remaining,
                client_count=self.get_client_count() if state not in ("idle", "disabled") else 0,
                last_rotation_reason=self.current_creds.rotation_reason if self.current_creds else "",
                last_error=error,
            )
            temp_file = self.status_file.with_suffix(".tmp")
            with open(temp_file, "w") as f:
                json.dump(asdict(status), f, indent=2)
            os.chmod(temp_file, 0o644)
            os.rename(temp_file, self.status_file)
        except Exception as e:
            logger.error(f"Failed to update status for {self.interface}: {e}")

    def rotate_credentials(self, reason: str) -> bool:
        """Start this radio with new credentials. Caller assigns the active role."""
        with self.rotation_lock:
            logger.info(f"Starting radio {self.interface}: {reason}")
            self.update_status("rotating")
            try:
                new_ssid = self.generate_ssid()
                new_password = self.generate_password()
                now = time.time()
                # The QR stays up until it fills. Time expiry belongs to the
                # previous network, and the daemon sets that after the handoff.
                expires_at = 0.0

                if not self.write_hostapd_config(new_ssid, new_password):
                    self.update_status("error", "Failed to write hostapd config")
                    return False
                if not self.generate_qr(new_ssid, new_password):
                    logger.warning(f"QR generation failed for {self.interface}, continuing")
                if not self.restart_hostapd():
                    self.update_status("error", "Failed to restart hostapd")
                    return False

                time.sleep(0.5)
                self.ensure_address()
                # hostapd can drop the address dnsmasq bound at boot.
                try:
                    subprocess.run(
                        ["systemctl", "kill", "-s", "HUP", "dnsmasq"],
                        capture_output=True,
                        timeout=5,
                    )
                except Exception as e:
                    logger.warning(f"Could not reload dnsmasq: {e}")

                self.current_creds = Credentials(
                    interface=self.interface,
                    ssid=new_ssid,
                    password=new_password,
                    created_at=now,
                    expires_at=expires_at,
                    rotation_reason=reason,
                )
                self.save_credentials()
                logger.info(f"Radio {self.interface} is up: SSID={new_ssid}")
                return True
            except Exception as e:
                logger.error(f"Failed to start {self.interface}: {e}")
                self.update_status("error", str(e))
                return False

    def stop_radio(self) -> bool:
        """Drop this SSID so its clients disconnect."""
        service_name = f"hostapd@{self.interface}"
        try:
            result = subprocess.run(
                ["systemctl", "stop", service_name],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode != 0:
                logger.error(f"{service_name} stop failed: {result.stderr.strip()}")
                return False
            logger.info(f"{service_name} stopped")
            return True
        except Exception as e:
            logger.error(f"Error stopping hostapd for {self.interface}: {e}")
            return False


class APRotationDaemon:
    """Hands the advertised network back and forth between the USB radios."""

    def __init__(self):
        self.config = self._load_config()
        self.running = True
        self.ap_instances: Dict[str, APInstance] = {}
        self.active_interface: Optional[str] = None
        self.expiring_interface: Optional[str] = None
        self.next_handoff_at = 0.0
        self.last_manual_rotation = 0.0

        RUN_DIR.mkdir(parents=True, exist_ok=True)
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        os.chmod(RUN_DIR, 0o755)

        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)
        signal.signal(signal.SIGHUP, self._handle_reload)

        self._set_regdomain()
        self._warn_subnet_overlap()
        self._init_ap_instances()

    def _load_config(self) -> dict:
        config = json.loads(json.dumps(DEFAULT_CONFIG))
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r") as f:
                    file_config = json.load(f)
                if "interfaces" in file_config:
                    for iface, iface_config in file_config["interfaces"].items():
                        if iface in config["interfaces"]:
                            config["interfaces"][iface].update(iface_config)
                        else:
                            config["interfaces"][iface] = iface_config
                    del file_config["interfaces"]
                config.update(file_config)
                logger.info(f"Loaded config from {CONFIG_PATH}")
            except Exception as e:
                logger.warning(f"Failed to load config: {e}, using defaults")
        return config

    def _ap_names(self):
        return list(self.config.get("ap_interfaces", ["wlan1", "wlan2"]))

    def _set_regdomain(self):
        country = self.config.get("country_code", "AR")
        try:
            subprocess.run(["iw", "reg", "set", country], capture_output=True, timeout=5)
            logger.info(f"Regulatory domain {country}")
        except Exception as e:
            logger.warning(f"Could not set regulatory domain: {e}")

    def _warn_subnet_overlap(self):
        """Log loudly if the uplink LAN uses the same range as a guest AP."""
        try:
            import ipaddress
            wan = self.config.get("wan_interface", "wlan0")
            result = subprocess.run(
                ["ip", "-4", "-o", "addr", "show", "dev", wan],
                capture_output=True,
                text=True,
                timeout=5,
            )
            wan_net = None
            for line in result.stdout.splitlines():
                parts = line.split()
                if "inet" in parts:
                    cidr = parts[parts.index("inet") + 1]
                    wan_net = ipaddress.ip_interface(cidr).network
                    break
            if wan_net is None:
                logger.info(f"Uplink {wan} has no address yet; subnet check skipped")
                return
            for iface in self._ap_names():
                info = self.config.get("interfaces", {}).get(iface, {})
                gw = info.get("ap_ip")
                if not gw:
                    continue
                ap_net = ipaddress.ip_interface(f"{gw}/24").network
                if ap_net.overlaps(wan_net):
                    logger.error(
                        f"{iface} subnet {ap_net} overlaps uplink {wan_net}. "
                        "Re-run setup-network.sh so the guest ranges move."
                    )
        except Exception as e:
            logger.debug(f"Subnet overlap check skipped: {e}")

    def _init_ap_instances(self):
        interfaces_config = self.config.get("interfaces", {})
        for interface in self._ap_names():
            iface_config = interfaces_config.get(interface)
            if not iface_config or not iface_config.get("enabled", True):
                logger.error(f"{interface} is missing or disabled in config")
                sys.exit(1)
            ap = APInstance(interface, iface_config, self.config)
            if not ap.is_interface_available():
                logger.error(
                    f"Interface {interface} not found. "
                    "Plug in both USB AP adapters and confirm the .link names."
                )
                sys.exit(1)
            ap.role = "idle"
            ap.update_status("idle")
            self.ap_instances[interface] = ap
            logger.info(f"Initialized AP radio {interface}")

        if len(self.ap_instances) < 2:
            logger.error("Alternating mode needs both wlan1 and wlan2")
            sys.exit(1)
        logger.info(f"AP radios: {list(self.ap_instances.keys())}")

    def _handle_signal(self, signum, frame):
        logger.info(f"Received signal {signum}, shutting down...")
        self.running = False

    def _handle_reload(self, signum, frame):
        logger.info("Received SIGHUP, reloading configuration...")
        self.config = self._load_config()
        for ap in self.ap_instances.values():
            ap.global_config = self.config
            iface_config = self.config.get("interfaces", {}).get(ap.interface)
            if iface_config:
                ap.config = iface_config

    def _other(self, interface: str) -> str:
        names = [name for name in self._ap_names() if name in self.ap_instances]
        if interface not in names:
            return names[0]
        index = names.index(interface)
        return names[(index + 1) % len(names)]

    def save_rotation_state(self):
        try:
            expiring_until = 0
            if self.expiring_interface and self.expiring_interface in self.ap_instances:
                creds = self.ap_instances[self.expiring_interface].current_creds
                if creds:
                    expiring_until = creds.expires_at
            data = {
                "active_interface": self.active_interface,
                "expiring_interface": self.expiring_interface,
                "expiring_until": expiring_until,
                "next_handoff_at": expiring_until,
            }
            temp_file = STATE_FILE.with_suffix(".tmp")
            with open(temp_file, "w") as f:
                json.dump(data, f, indent=2)
            os.chmod(temp_file, 0o644)
            os.rename(temp_file, STATE_FILE)
        except Exception as e:
            logger.error(f"Failed to save rotation state: {e}")

    def log_rotation(self, creds: Credentials):
        try:
            rotations = []
            if ROTATIONS_LOG_FILE.exists():
                with open(ROTATIONS_LOG_FILE, "r") as f:
                    rotations = json.load(f)
            rotations.append({
                "timestamp": datetime.now().isoformat(),
                "interface": creds.interface,
                "ssid": creds.ssid,
                "reason": creds.rotation_reason,
                "created_at": creds.created_at,
                "role": "active",
            })
            retention = self.config.get("log_retention_count", 100)
            if len(rotations) > retention:
                rotations = rotations[-retention:]
            with open(ROTATIONS_LOG_FILE, "w") as f:
                json.dump(rotations, f, indent=2)
            os.chmod(ROTATIONS_LOG_FILE, 0o600)
        except Exception as e:
            logger.error(f"Failed to log rotation: {e}")

    def handoff(self, reason: str) -> bool:
        """Bring up the other radio as the advertised network. Leave the old one running."""
        names = [name for name in self._ap_names() if name in self.ap_instances]
        if not names:
            return False
        target = names[0] if self.active_interface is None else self._other(self.active_interface)
        ap = self.ap_instances[target]
        previous = self.active_interface

        logger.info(f"Handoff to {target} ({reason}); previous={previous or 'none'}")
        if not ap.rotate_credentials(reason):
            return False

        if previous and previous in self.ap_instances and previous != target:
            old = self.ap_instances[previous]
            old.role = "expiring"
            if old.current_creds:
                # Previous clients stay until this grace ends, unless the new
                # QR fills first and this radio is recycled for the next one.
                grace = self.config["rotation_interval_sec"]
                old.current_creds.expires_at = time.time() + grace
                old.save_credentials()
            old.update_status("ready")

        ap.role = "active"
        ap.update_status("ready")
        self.expiring_interface = previous if previous and previous != target else None
        self.active_interface = target
        self.next_handoff_at = 0

        for name, inst in self.ap_instances.items():
            if name != self.active_interface and name != self.expiring_interface:
                inst.role = "idle"
                inst.update_status("idle")

        self.save_rotation_state()
        self.log_rotation(ap.current_creds)
        expiring_ssid = ""
        if self.expiring_interface:
            old_creds = self.ap_instances[self.expiring_interface].current_creds
            expiring_ssid = old_creds.ssid if old_creds else ""
        logger.info(
            f"Active {self.active_interface} SSID={ap.current_creds.ssid}; "
            f"expiring {self.expiring_interface or 'none'} SSID={expiring_ssid or '-'}"
        )
        return True

    def check_trigger_file(self) -> bool:
        if not TRIGGER_FILE.exists():
            return False
        try:
            TRIGGER_FILE.unlink()
        except Exception as e:
            logger.error(f"Error clearing trigger file: {e}")
            return False

        now = time.time()
        cooldown = self.config["manual_rotation_cooldown_sec"]
        if now - self.last_manual_rotation < cooldown:
            remaining = cooldown - (now - self.last_manual_rotation)
            logger.warning(f"Manual handoff cooldown: {remaining:.0f}s")
            return False
        self.last_manual_rotation = now
        return True

    def should_handoff(self):
        """Switch the QR as soon as the active network is full."""
        if not self.active_interface or self.active_interface not in self.ap_instances:
            return True, "initial"
        ap = self.ap_instances[self.active_interface]
        if not ap.current_creds:
            return True, "initial"

        client_count = ap.get_client_count()
        threshold = self.config["client_threshold"]
        if client_count >= threshold:
            logger.info(
                f"Handoff trigger: client_threshold (active clients={client_count})"
            )
            return True, f"client_threshold_{client_count}"
        return False, ""

    def expiring_grace_elapsed(self) -> bool:
        """Previous clients have had their 5 minutes and the new QR is not full."""
        name = self.expiring_interface
        if not name or name not in self.ap_instances:
            return False
        creds = self.ap_instances[name].current_creds
        if not creds or creds.expires_at <= 0:
            return False
        return time.time() >= creds.expires_at

    def release_expiring(self) -> bool:
        """Stop the previous SSID. The current QR stays up."""
        name = self.expiring_interface
        if not name or name not in self.ap_instances:
            return False
        old = self.ap_instances[name]
        logger.info(f"Grace elapsed for {name}; disconnecting its clients")
        if not old.stop_radio():
            return False
        old.role = "idle"
        old.update_status("idle")
        self.expiring_interface = None
        self.save_rotation_state()
        return True

    def _refresh_status(self):
        for name, ap in self.ap_instances.items():
            if name == self.active_interface:
                ap.role = "active"
                ap.update_status("ready")
            elif name == self.expiring_interface:
                ap.role = "expiring"
                ap.update_status("ready")
            else:
                ap.role = "idle"
                ap.update_status("idle")

    def run(self):
        logger.info("AP rotation daemon starting (alternating handoff)")
        logger.info(f"WAN interface: {self.config.get('wan_interface', 'wlan0')}")
        logger.info(
            f"QR changes at {self.config['client_threshold']} clients; "
            f"previous network stays {self.config['rotation_interval_sec']}s"
        )

        if not self.handoff("startup"):
            logger.error("Initial handoff failed, retrying...")
            time.sleep(5)
            if not self.handoff("startup_retry"):
                logger.error("Startup handoff failed")

        while self.running:
            try:
                if self.check_trigger_file():
                    if not self.handoff("manual_trigger"):
                        logger.warning("Manual handoff failed")
                        time.sleep(5)
                    continue

                should, reason = self.should_handoff()
                if should:
                    # Filling the current QR recycles the other radio, which
                    # disconnects whoever is still on the previous network.
                    if not self.handoff(reason):
                        logger.warning("Handoff failed, will retry")
                        time.sleep(5)
                elif self.expiring_grace_elapsed():
                    if not self.release_expiring():
                        logger.warning("Could not drop the previous network, will retry")
                        time.sleep(5)
                else:
                    self._refresh_status()
                time.sleep(1)
            except Exception as e:
                logger.error(f"Error in main loop: {e}")
                time.sleep(5)

        logger.info("AP rotation daemon stopped")


def main():
    if os.geteuid() != 0:
        print("ERROR: This daemon must run as root", file=sys.stderr)
        sys.exit(1)
    APRotationDaemon().run()


if __name__ == "__main__":
    main()
