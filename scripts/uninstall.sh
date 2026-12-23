#!/usr/bin/env bash
# openxlr-midi-bridge — Uninstaller

set -euo pipefail

echo "=== openxlr-midi-bridge uninstaller ==="

# Stop and disable service
if systemctl --user is-active --quiet openxlr-midi-bridge.service 2>/dev/null; then
    echo "Stopping service..."
    systemctl --user stop openxlr-midi-bridge.service
fi
if systemctl --user is-enabled --quiet openxlr-midi-bridge.service 2>/dev/null; then
    echo "Disabling service..."
    systemctl --user disable openxlr-midi-bridge.service
fi

# Remove service file
SERVICE_FILE="$HOME/.config/systemd/user/openxlr-midi-bridge.service"
if [[ -f "$SERVICE_FILE" ]]; then
    echo "Removing service file..."
    rm "$SERVICE_FILE"
    systemctl --user daemon-reload
fi

# Remove script
SCRIPT="$HOME/.local/bin/openxlr-midi-bridge.py"
if [[ -f "$SCRIPT" ]]; then
    echo "Removing script..."
    rm "$SCRIPT"
fi

# Ask about config
CONFIG_DIR="$HOME/.config/openxlr-midi-bridge"
if [[ -d "$CONFIG_DIR" ]]; then
    read -rp "Remove config directory ($CONFIG_DIR)? [y/N] " ans
    if [[ "${ans,,}" == "y" ]]; then
        rm -rf "$CONFIG_DIR"
        echo "Config removed."
    else
        echo "Config kept at $CONFIG_DIR"
    fi
fi

# Ask about pip packages
read -rp "Uninstall python packages (python-rtmidi, websockets)? [y/N] " ans
if [[ "${ans,,}" == "y" ]]; then
    pip uninstall -y python-rtmidi websockets
fi

echo "=== Uninstall complete ==="