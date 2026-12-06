#!/usr/bin/env bash
# Set up everything the Muse Browser Recorder needs on Ubuntu/Debian Linux:
# ffmpeg, Xvfb, PulseAudio, and Chromium (Chrome for Testing).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CACHE_DIR="${MUSE_RECORDER_CACHE:-$HOME/.cache/muse-browser-recorder}"
# Prefer /opt so the browser can also run as an unprivileged user when the
# recorder itself runs as root (a home-directory cache is not readable then).
if mkdir -p /opt/muse-browser-recorder 2>/dev/null; then
  CHROME_DIR="/opt/muse-browser-recorder/chrome-for-testing"
else
  CHROME_DIR="$CACHE_DIR/chrome-for-testing"
fi

have() { command -v "$1" >/dev/null 2>&1; }

echo "== Muse Browser Recorder setup =="

if have apt-get; then
  echo "-- installing system packages (ffmpeg, xvfb, pulseaudio, chrome deps)"
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ffmpeg xvfb pulseaudio pulseaudio-utils curl unzip ca-certificates \
    fonts-liberation libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 \
    libcups2 libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 \
    libxrandr2 libgbm1 libpango-1.0-0 libcairo2 libx11-xcb1 libxcb-dri3-0
  DEBIAN_FRONTEND=noninteractive apt-get install -y libasound2t64 \
    || DEBIAN_FRONTEND=noninteractive apt-get install -y libasound2 \
    || true
else
  echo "apt-get not found; install ffmpeg, xvfb and pulseaudio with your package manager."
fi

if have google-chrome || have google-chrome-stable || have chromium || have chromium-browser; then
  echo "-- Chromium already installed: $(command -v google-chrome || command -v chromium || command -v chromium-browser)"
elif [ -x "$CHROME_DIR/chrome-linux64/chrome" ]; then
  echo "-- Chrome for Testing already downloaded: $CHROME_DIR/chrome-linux64/chrome"
else
  echo "-- downloading Chrome for Testing (stable)"
  mkdir -p "$CHROME_DIR"
  CHROME_URL="$(python3 - <<'PY'
import json, urllib.request
url = "https://googlechromelabs.github.io/chrome-for-testing/last-known-good-versions-with-downloads.json"
data = json.load(urllib.request.urlopen(url, timeout=60))
for d in data["channels"]["Stable"]["downloads"]["chrome"]:
    if d["platform"] == "linux64":
        print(d["url"])
        break
PY
)"
  curl -fsSL "$CHROME_URL" -o "$CHROME_DIR/chrome.zip"
  unzip -q -o "$CHROME_DIR/chrome.zip" -d "$CHROME_DIR"
  chmod +x "$CHROME_DIR/chrome-linux64/chrome"
  chmod -R a+rX "$CHROME_DIR"
  rm -f "$CHROME_DIR/chrome.zip"
  echo "-- Chrome installed: $CHROME_DIR/chrome-linux64/chrome"
fi

echo "-- verifying setup"
python3 "$SCRIPT_DIR/record.py" --check

echo
echo "Setup done. Record with:"
echo "  $SCRIPT_DIR/record.sh --url https://example.com --duration 30"
