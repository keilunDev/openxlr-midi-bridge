#!/usr/bin/env bash
# openxlr-midi-bridge — Installer
# Installs the bridge script, config, and user systemd service.
# Run this script from the package root: ./scripts/install.sh

set -euo pipefail

PKG_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="$HOME/.local/bin"
CONFIG_DIR="$HOME/.config/openxlr-midi-bridge"
SERVICE_DIR="$HOME/.config/systemd/user"

echo "=== openxlr-midi-bridge installer ==="
echo "Package root: $PKG_ROOT"
echo

# 1) Install python dependencies
echo "Installing python dependencies..."
pip install --user python-rtmidi websockets

# 2) Install the bridge script
echo "Installing bridge script to $BIN_DIR..."
mkdir -p "$BIN_DIR"
install -m 755 "$PKG_ROOT/bin/openxlr-midi-bridge.py" "$BIN_DIR/openxlr-midi-bridge.py"

# 3) Install default config (only if missing)
echo "Setting up config in $CONFIG_DIR..."
mkdir -p "$CONFIG_DIR"
if [[ ! -f "$CONFIG_DIR/config.json" ]]; then
    cp "$PKG_ROOT/config/config.json" "$CONFIG_DIR/config.json"
    echo "  Created default config.json"
else
    echo "  Config already exists, skipping (edit $CONFIG_DIR/config.json to customize)"
fi

# 4) Install systemd user service
echo "Installing systemd user service..."
mkdir -p "$SERVICE_DIR"
cp "$PKG_ROOT/systemd/openxlr-midi-bridge.service" "$SERVICE_DIR/openxlr-midi-bridge.service"
systemctl --user daemon-reload

# 5) Enable and start (optional)
echo
read -rp "Enable and start the service now? [y/N] " ans
if [[ "${ans,,}" == "y" ]]; then
    systemctl --user enable --now openxlr-midi-bridge.service
    echo "Service started. Check status: systemctl --user status openxlr-midi-bridge"
else
    echo "Skipped. To enable later:"
    echo "  systemctl --user enable --now openxlr-midi-bridge.service"
fi

echo
echo "=== Installation complete ==="
echo "Config: $CONFIG_DIR/config.json"
echo "Script: $BIN_DIR/openxlr-midi-bridge.py"
echo "Service: systemctl --user status openxlr-midi-bridge"
echo
echo "Requirements:"
echo "  - OpenXLR daemon running (openxlr-daemon.service)"
echo "  - X-Touch Mini connected via USB"
echo "  - Elgato Ring Light on network (edit config.json for IP)"