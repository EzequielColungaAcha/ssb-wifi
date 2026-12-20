#!/usr/bin/env python3
"""
SSB WiFi Kiosk - Sense HAT Monitor

Monitors network status and displays on Sense HAT LEDs.

The matrix shows the alternating access points, not the uplink:

- Left half: active radio (the one on the QR). Steady green, digit 1 or 2.
- Right half: expiring radio (previous SSID, still up). Amber and blinking.
- The right half stays off until the first handoff has created an expiring AP.
- Full red when the wlan0 uplink cannot reach the internet.
- Yellow on the half whose hostapd is restarting.

Joystick middle-click asks for one coordinated handoff.

Author: SSB WiFi Kiosk Project
License: MIT
"""

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

# Try to import sense_hat
try:
    from sense_hat import SenseHat
    SENSE_HAT_AVAILABLE = True
except ImportError:
    SENSE_HAT_AVAILABLE = False
    print("WARNING: sense_hat module not available. Running in simulation mode.")

# Configuration
CONFIG_PATH = "/etc/ssb-ap/config.json"
RUN_DIR = Path("/var/run/ssb-ap")

# Default config values
DEFAULT_CONFIG = {
    "internet_check_host": "1.1.1.1",
    "internet_check_interval_sec": 5,
    "manual_rotation_cooldown_sec": 30,
    "wan_interface": "wlan0",
    "led_blink_threshold_sec": 60,
}

# Colors (R, G, B)
COLOR_GREEN = (0, 255, 0)
COLOR_YELLOW = (255, 200, 0)
COLOR_ORANGE = (255, 140, 0)
COLOR_RED = (255, 0, 0)
COLOR_BLUE = (0, 100, 255)
COLOR_WHITE = (255, 255, 255)
COLOR_OFF = (0, 0, 0)

# Digit patterns for 3x5 pixels (used in top portion of each half)
# Each pattern is 5 rows x 3 cols
DIGIT_PATTERNS = {
    0: [
        [1, 1, 1],
        [1, 0, 1],
        [1, 0, 1],
        [1, 0, 1],
        [1, 1, 1],
    ],
    1: [
        [0, 1, 0],
        [1, 1, 0],
        [0, 1, 0],
        [0, 1, 0],
        [1, 1, 1],
    ],
    2: [
        [1, 1, 1],
        [0, 0, 1],
        [1, 1, 1],
        [1, 0, 0],
        [1, 1, 1],
    ],
}

# Logging setup
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("sensehat-monitor")


class SenseHatSimulator:
    """Simulator for testing without actual Sense HAT hardware"""
    
    def __init__(self):
        self.pixels = [[COLOR_OFF for _ in range(8)] for _ in range(8)]
        self.rotation = 0
        self._joystick_callback = None
        self._joystick_thread = None
        self._running = True
    
    def set_pixels(self, pixel_list):
        """Set all 64 pixels"""
        for i, color in enumerate(pixel_list):
            row = i // 8
            col = i % 8
            self.pixels[row][col] = color
        # Log a summary
        colors = set(tuple(c) for c in pixel_list)
        logger.debug(f"[SIM] Display updated with {len(colors)} unique colors")
    
    def set_pixel(self, x, y, color):
        """Set a single pixel"""
        if 0 <= x < 8 and 0 <= y < 8:
            self.pixels[y][x] = color
    
    def clear(self, color=COLOR_OFF):
        """Clear display"""
        self.pixels = [[color for _ in range(8)] for _ in range(8)]
    
    def set_rotation(self, r):
        """Set display rotation"""
        self.rotation = r
    
    @property
    def stick(self):
        return self
    
    def direction_middle(self, callback):
        self._joystick_callback = callback
        logger.info("[SIM] Joystick callback registered")
    
    def _keyboard_listener(self):
        import select
        while self._running:
            if select.select([sys.stdin], [], [], 0.5)[0]:
                try:
                    line = sys.stdin.readline()
                    if line and self._joystick_callback:
                        logger.info("[SIM] Simulated joystick press")
                        class FakeEvent:
                            action = "pressed"
                        self._joystick_callback(FakeEvent())
                except:
                    pass
    
    def start_keyboard_listener(self):
        self._joystick_thread = threading.Thread(target=self._keyboard_listener, daemon=True)
        self._joystick_thread.start()
    
    def stop(self):
        self._running = False


class SenseHatMonitor:
    """Main monitor class for Sense HAT integration"""
    
    def __init__(self):
        self.config = self._load_config()
        self.running = True
        self.last_rotation_trigger = 0.0
        
        # Blinking state for the expiring half
        self.blink_state = True
        self.last_blink_toggle = time.time()
        self._internet_ok = False
        self._internet_checked = 0.0
        
        # Initialize Sense HAT
        if SENSE_HAT_AVAILABLE:
            self.sense = SenseHat()
            self.sense.set_rotation(0)
            self.sense.low_light = True
            logger.info("Sense HAT initialized")
        else:
            self.sense = SenseHatSimulator()
            self.sense.start_keyboard_listener()
            logger.info("Using Sense HAT simulator")
        
        RUN_DIR.mkdir(parents=True, exist_ok=True)
        
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)
    
    def _load_config(self) -> dict:
        """Load configuration"""
        config = DEFAULT_CONFIG.copy()
        
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, 'r') as f:
                    file_config = json.load(f)
                config.update(file_config)
            except Exception as e:
                logger.warning(f"Failed to load config: {e}")
        
        return config
    
    def _handle_signal(self, signum, frame):
        logger.info(f"Received signal {signum}, shutting down...")
        self.running = False
    
    def check_internet(self) -> bool:
        """Ping through the uplink so Ethernet cannot hide a dead Wi-Fi WAN."""
        now = time.time()
        interval = self.config.get("internet_check_interval_sec", 5)
        if now - self._internet_checked < interval:
            return self._internet_ok

        self._internet_checked = now
        host = self.config.get("internet_check_host", "1.1.1.1")
        wan = self.config.get("wan_interface", "wlan0")
        try:
            result = subprocess.run(
                ["ping", "-I", wan, "-c", "1", "-W", "2", host],
                capture_output=True,
                timeout=5
            )
            self._internet_ok = result.returncode == 0
        except Exception:
            self._internet_ok = False
        return self._internet_ok
    
    def get_interface_status(self, interface: str) -> Optional[dict]:
        """Get status for a specific interface"""
        status_file = RUN_DIR / f"status-{interface}.json"
        
        # Fallback to legacy status file for single AP mode
        if not status_file.exists() and interface == "wlan0":
            legacy_file = RUN_DIR / "status.json"
            if legacy_file.exists():
                status_file = legacy_file
                logger.debug(f"Using legacy status file for {interface}")
        
        if not status_file.exists():
            logger.warning(f"Status file not found: {status_file}")
            return None
        
        try:
            with open(status_file, 'r') as f:
                status = json.load(f)
                logger.debug(f"Loaded status for {interface}: state={status.get('state')}, "
                            f"time_remaining={status.get('time_remaining')}")
                return status
        except PermissionError:
            logger.error(f"Permission denied reading {status_file}")
        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON in {status_file}: {e}")
        except Exception as e:
            logger.error(f"Failed to read status for {interface}: {e}")
        
        return None
    
    def get_rotation_state(self) -> dict:
        state_file = RUN_DIR / "rotation-state.json"
        if not state_file.exists():
            return {}
        try:
            with open(state_file, "r") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Failed to read rotation state: {e}")
            return {}

    def iface_digit(self, interface: Optional[str]) -> int:
        if interface and interface[-1:].isdigit():
            return int(interface[-1])
        return 0
    
    def draw_digit(self, pixels: list, digit: int, start_col: int, color: tuple):
        """Draw a digit pattern on the LED matrix"""
        pattern = DIGIT_PATTERNS.get(digit, DIGIT_PATTERNS[0])
        
        for row in range(5):
            for col in range(3):
                if pattern[row][col]:
                    x = start_col + col
                    y = row
                    if 0 <= x < 8 and 0 <= y < 8:
                        idx = y * 8 + x
                        pixels[idx] = color
    
    def draw_half(self, pixels: list, start_col: int, status: dict, digit: int, 
                  color: tuple, show: bool):
        """Draw status for one half of the display"""
        if not show:
            return
        
        # Draw digit label (rows 0-4, 3 cols wide, offset by 0.5 col for centering)
        self.draw_digit(pixels, digit, start_col, COLOR_WHITE)
        
        # Fill status color (rows 5-7, cols start_col to start_col+3)
        for row in range(5, 8):
            for col in range(start_col, start_col + 4):
                idx = row * 8 + col
                pixels[idx] = color
    
    def update_blink_state(self):
        """Update blink toggle (0.5s interval)"""
        now = time.time()
        if now - self.last_blink_toggle >= 0.5:
            self.blink_state = not self.blink_state
            self.last_blink_toggle = now
    
    def _paint_half(self, pixels: list, interface: Optional[str], start_col: int,
                    ready_color: tuple, blink: bool):
        if not interface:
            return
        status = self.get_interface_status(interface)
        if not status:
            return
        state = status.get("state", "idle")
        if state in ("disabled", "idle", "unknown"):
            return
        if state == "rotating":
            color = COLOR_YELLOW
            show = True
        elif state == "error":
            color = COLOR_RED
            show = True
        else:
            color = ready_color
            show = (not blink) or self.blink_state
        self.draw_half(pixels, start_col, status, self.iface_digit(interface), color, show)

    def update_display(self):
        """Left half is the active AP. Right half is the expiring AP."""
        self.update_blink_state()

        if not self.check_internet():
            self.sense.set_pixels([COLOR_RED] * 64)
            return

        pixels = [COLOR_OFF] * 64
        rotation = self.get_rotation_state()
        active = rotation.get("active_interface")
        expiring = rotation.get("expiring_interface")

        self._paint_half(pixels, active, 0, COLOR_GREEN, blink=False)
        self._paint_half(pixels, expiring, 4, COLOR_ORANGE, blink=True)

        # The radio being restarted is not active yet. Show it on the right in yellow.
        for status_path in RUN_DIR.glob("status-wlan*.json"):
            interface = status_path.stem.replace("status-", "")
            if interface == active or interface == "wlan0":
                continue
            status = self.get_interface_status(interface)
            if status and status.get("state") == "rotating":
                self.draw_half(
                    pixels, 4, status, self.iface_digit(interface), COLOR_YELLOW, True
                )

        self.sense.set_pixels(pixels)
    
    def trigger_rotation(self):
        """Ask the daemon for one coordinated handoff."""
        now = time.time()
        cooldown = self.config.get("manual_rotation_cooldown_sec", 30)
        if now - self.last_rotation_trigger < cooldown:
            remaining = cooldown - (now - self.last_rotation_trigger)
            logger.warning(f"Handoff cooldown: {remaining:.0f}s")
            self._blink_error()
            return False

        try:
            RUN_DIR.mkdir(parents=True, exist_ok=True)
            trigger_file = RUN_DIR / "trigger-rotate"
            trigger_file.touch()
            os.chmod(trigger_file, 0o644)
            self.last_rotation_trigger = now
            logger.info(f"Manual handoff requested: {trigger_file}")
            self._blink_confirm()
            return True
        except PermissionError as e:
            logger.error(f"Permission denied creating trigger file: {e}")
            self._blink_error()
            return False
        except Exception as e:
            logger.error(f"Failed to trigger handoff: {e}")
            self._blink_error()
            return False
    
    def _blink_error(self):
        """Flash red to indicate error"""
        for _ in range(2):
            self.sense.set_pixels([COLOR_RED] * 64)
            time.sleep(0.15)
            self.sense.set_pixels([COLOR_OFF] * 64)
            time.sleep(0.15)
    
    def _blink_confirm(self):
        """Flash yellow to confirm action"""
        for _ in range(2):
            self.sense.set_pixels([COLOR_YELLOW] * 64)
            time.sleep(0.15)
            self.sense.set_pixels([COLOR_OFF] * 64)
            time.sleep(0.15)
    
    def joystick_thread(self):
        """Separate thread to wait for joystick events (blocking)"""
        logger.info("Joystick thread started - waiting for events")
        while self.running:
            try:
                # wait_for_event blocks until an event occurs
                event = self.sense.stick.wait_for_event(emptybuffer=True)
                logger.debug(f"Joystick event: direction={event.direction}, action={event.action}")
                
                if event.direction == "middle" and event.action == "pressed":
                    logger.info("Joystick MIDDLE pressed detected")
                    self.handle_joystick_press()
            except AttributeError as e:
                # Joystick not available (simulator or hardware issue)
                logger.warning(f"Joystick not available: {e}")
                break  # Exit thread if no joystick
            except Exception as e:
                logger.error(f"Joystick thread error: {e}")
                time.sleep(1)  # Prevent tight loop on repeated errors
        
        logger.info("Joystick thread stopped")
    
    def handle_joystick_press(self):
        """Middle click performs one handoff of the advertised network."""
        logger.info("Joystick middle button pressed")
        self.trigger_rotation()
    
    def run(self):
        """Main loop"""
        logger.info("Sense HAT Monitor starting...")
        logger.info(f"Uplink interface: {self.config.get('wan_interface', 'wlan0')}")
        
        # Initial display
        self.sense.set_pixels([COLOR_YELLOW] * 64)
        time.sleep(1)
        
        # Start joystick thread (uses blocking wait_for_event)
        if SENSE_HAT_AVAILABLE:
            joystick_t = threading.Thread(target=self.joystick_thread, daemon=True)
            joystick_t.start()
            logger.info("Joystick thread launched")
        
        # Display update interval
        check_interval = min(
            self.config.get("internet_check_interval_sec", 5),
            0.25  # Update display 4 times per second for smooth blinking
        )
        
        logger.info("Entering main loop")
        
        while self.running:
            try:
                self.update_display()
                time.sleep(check_interval)
            except Exception as e:
                logger.error(f"Error in main loop: {e}")
                self.sense.set_pixels([COLOR_RED] * 64)
                time.sleep(5)
        
        logger.info("Shutting down Sense HAT Monitor...")
        self.sense.clear()
        
        if hasattr(self.sense, 'stop'):
            self.sense.stop()
        
        logger.info("Sense HAT Monitor stopped")


def main():
    """Entry point"""
    monitor = SenseHatMonitor()
    monitor.run()


if __name__ == "__main__":
    main()
