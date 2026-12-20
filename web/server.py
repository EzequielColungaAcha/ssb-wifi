#!/usr/bin/env python3
"""
SSB WiFi Kiosk - Web Server

Lightweight Flask server for the kiosk display.
Serves the 4-quadrant UI and one QR code for the active access point.

Endpoints:
    GET /           - Main kiosk page
    GET /status     - JSON status for the active network and both radios
    GET /status/<interface> - JSON status for wlan1 or wlan2
    GET /static/*   - Static files (QR, CSS, JS, images)

Author: SSB WiFi Kiosk Project
License: MIT
"""

import json
import os
import time
from datetime import datetime
from pathlib import Path
from flask import Flask, jsonify, render_template, send_from_directory

# Configuration
CONFIG_PATH = "/etc/ssb-ap/config.json"
RUN_DIR = Path("/var/run/ssb-ap")
STATIC_DIR = Path(__file__).parent / "static"
TEMPLATE_DIR = Path(__file__).parent / "templates"

# Create Flask app
app = Flask(
    __name__,
    static_folder=str(STATIC_DIR),
    template_folder=str(TEMPLATE_DIR)
)

# Disable caching for dynamic content
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0


def load_config() -> dict:
    """Load configuration file"""
    default_config = {
        "web_port": 8080,
        "rotation_interval_sec": 300,
        "wan_interface": "wlan0",
        "ap_interfaces": ["wlan1", "wlan2"],
    }
    
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, 'r') as f:
                config = json.load(f)
            default_config.update(config)
        except Exception as e:
            print(f"Warning: Failed to load config: {e}")
    
    return default_config


def get_interface_status(interface: str) -> dict:
    """Get status for a specific interface"""
    default_status = {
        "interface": interface,
        "enabled": False,
        "role": "idle",
        "state": "unknown",
        "ssid": "",
        "created_at": 0,
        "expires_at": 0,
        "time_remaining": 0,
        "client_count": 0,
        "last_rotation_reason": "",
        "last_error": None
    }
    
    status_file = RUN_DIR / f"status-{interface}.json"
    
    try:
        if status_file.exists():
            with open(status_file, 'r') as f:
                status = json.load(f)
            default_status.update(status)
            default_status["enabled"] = True
    except Exception as e:
        default_status["last_error"] = str(e)
    
    # Add computed fields
    now = time.time()
    if default_status["expires_at"] > 0:
        default_status["time_remaining"] = max(0, int(default_status["expires_at"] - now))
        default_status["expires_at_iso"] = datetime.fromtimestamp(
            default_status["expires_at"]
        ).strftime("%H:%M:%S")
    else:
        default_status["time_remaining"] = 0
        default_status["expires_at_iso"] = ""
    
    if default_status["created_at"] > 0:
        default_status["created_at_iso"] = datetime.fromtimestamp(
            default_status["created_at"]
        ).strftime("%H:%M:%S")
    else:
        default_status["created_at_iso"] = ""
    
    return default_status


def get_rotation_state() -> dict:
    """Which radio is advertised, and which one is the previous network."""
    state_file = RUN_DIR / "rotation-state.json"
    default = {
        "active_interface": None,
        "expiring_interface": None,
        "next_handoff_at": 0,
    }
    try:
        if state_file.exists():
            with open(state_file, "r") as f:
                default.update(json.load(f))
    except Exception as e:
        print(f"Warning: Failed to read rotation state: {e}")
    return default


def get_all_status() -> dict:
    """Status for the kiosk. Top-level fields describe the active network only."""
    config = load_config()
    rotation = get_rotation_state()
    ap_interfaces = config.get("ap_interfaces", ["wlan1", "wlan2"])
    qr_path = STATIC_DIR / "qr.png"
    qr_mtime = int(qr_path.stat().st_mtime) if qr_path.exists() else 0

    result = {
        "wan_interface": config.get("wan_interface", "wlan0"),
        "active_interface": rotation.get("active_interface"),
        "expiring_interface": rotation.get("expiring_interface"),
        "next_handoff_at": rotation.get("next_handoff_at", 0),
        "interfaces": {},
        "qr_mtime": qr_mtime,
    }

    for interface in ap_interfaces:
        status = get_interface_status(interface)
        if status.get("role") == "active":
            status["qr_mtime"] = qr_mtime
            status["qr_url"] = "/static/qr.png"
        else:
            status["qr_mtime"] = 0
            status["qr_url"] = ""
        result["interfaces"][interface] = status

    active_name = rotation.get("active_interface")
    active = result["interfaces"].get(active_name, {})
    threshold = config.get("client_threshold", 5)
    client_count = active.get("client_count", 0)
    result.update({
        "state": active.get("state", "unknown"),
        "ssid": active.get("ssid", ""),
        "created_at": active.get("created_at", 0),
        "expires_at": active.get("expires_at", 0),
        "time_remaining": active.get("time_remaining", 0),
        "client_count": client_count,
        "client_threshold": threshold,
        "slots_remaining": max(0, threshold - client_count),
        "role": active.get("role", ""),
        "expiring_until": rotation.get("expiring_until", 0),
    })
    return result


@app.route('/')
def index():
    """Serve the main kiosk page"""
    status = get_all_status()
    config = load_config()
    
    return render_template(
        'index.html',
        ssid=status.get("ssid", ""),
        state=status.get("state", "unknown"),
        client_count=status.get("client_count", 0),
        slots_remaining=status.get("slots_remaining", config.get("client_threshold", 5)),
        rotation_interval=config.get("rotation_interval_sec", 300)
    )


@app.route('/status')
def status():
    """Return JSON status for AJAX polling (all interfaces)"""
    return jsonify(get_all_status())


@app.route('/status/<interface>')
def status_interface(interface: str):
    """Return JSON status for specific interface"""
    allowed = load_config().get("ap_interfaces", ["wlan1", "wlan2"])
    if interface not in allowed:
        return jsonify({"error": "Invalid interface"}), 400
    
    status = get_interface_status(interface)
    qr_path = STATIC_DIR / "qr.png"
    if status.get("role") == "active" and qr_path.exists():
        status["qr_mtime"] = int(qr_path.stat().st_mtime)
    else:
        status["qr_mtime"] = 0
    
    return jsonify(status)


@app.route('/static/qr.png')
def serve_qr():
    """Serve the active network QR code with no-cache headers."""
    response = send_from_directory(str(STATIC_DIR), 'qr.png')
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response


@app.route('/health')
def health():
    """Health check endpoint"""
    return jsonify({
        "status": "ok",
        "timestamp": time.time(),
        "active_interface": get_rotation_state().get("active_interface")
    })


@app.after_request
def add_header(response):
    """Add cache control headers"""
    if 'Cache-Control' not in response.headers:
        if response.content_type and 'text/html' in response.content_type:
            response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return response


def main():
    """Entry point"""
    config = load_config()
    port = config.get("web_port", 8080)
    
    print(f"SSB WiFi Kiosk Web Server starting on port {port}")
    print(f"Access points: {config.get('ap_interfaces', ['wlan1', 'wlan2'])}")
    print(f"Static files: {STATIC_DIR}")
    print(f"Templates: {TEMPLATE_DIR}")
    
    app.run(
        host='0.0.0.0',
        port=port,
        debug=False,
        threaded=True
    )


if __name__ == "__main__":
    main()
