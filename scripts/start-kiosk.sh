#!/bin/bash
# Wait for the kiosk page, then keep Chromium fullscreen.

LOG_FILE="/tmp/ssb-kiosk.log"
exec >> "$LOG_FILE" 2>&1
echo "Starting SSB Kiosk at $(date)"

LOCK_FILE="/tmp/ssb-kiosk.lock"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    echo "Kiosk already running"
    exit 0
fi

for i in {1..60}; do
    if curl -s http://localhost:8080/health > /dev/null 2>&1; then
        echo "Web server ready after $i seconds"
        break
    fi
    sleep 1
done

sleep 2

while true; do
    chromium \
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
        --password-store=basic \
        --start-fullscreen \
        --window-position=0,0 \
        http://localhost:8080
    echo "Chromium exited at $(date); restarting"
    sleep 2
done
