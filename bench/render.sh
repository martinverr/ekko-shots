#!/usr/bin/env bash
# Render HTML benchmark pages to PNG with headless Microsoft Edge
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PAGES_DIR="${SCRIPT_DIR}/pages"
PNG_DIR="${SCRIPT_DIR}/png"
TEMP_DIR="/mnt/c/Users/NiPoGi/AppData/Local/Temp/shots-bench"
EDGE="/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"

# If running inside snap confinement where /init is not mounted, re-exec via systemd-run
if [[ ! -e /init && -e /var/lib/snapd/hostfs/init ]] && command -v systemd-run >/dev/null 2>&1; then
  exec systemd-run --user --pipe --wait --quiet /bin/bash "$0" "$@"
fi

# Clean any existing temp folder and initialize directories
rm -rf "${TEMP_DIR}"
mkdir -p "${TEMP_DIR}"
mkdir -p "${PNG_DIR}"

# Copy all HTML pages to the Windows temp folder
cp -r "${PAGES_DIR}"/* "${TEMP_DIR}/"

# Switch to /mnt/c as required by Edge headless in WSL
cd /mnt/c

for html_file in "${PAGES_DIR}"/*.html; do
  name="$(basename "${html_file}" .html)"
  
  # Check if shot-height meta tag is present; default to 915
  height=915
  if grep -q 'name="shot-height"' "${html_file}"; then
    custom_height="$(grep -oP 'name="shot-height"\s+content="\K[0-9]+' "${html_file}" || true)"
    if [[ -n "${custom_height}" ]]; then
      height="${custom_height}"
    fi
  fi
  
  echo "Rendering ${name}.html (height: ${height})..."
  
  # Edge prints harmless fallback_task_provider error on stderr, ignore it
  timeout 120 "${EDGE}" \
    --headless=new \
    --disable-gpu \
    --hide-scrollbars \
    --no-first-run \
    --user-data-dir='C:\Users\NiPoGi\AppData\Local\Temp\shots-bench\profile' \
    --force-device-scale-factor=2.625 \
    --window-size="412,${height}" \
    --screenshot='C:\Users\NiPoGi\AppData\Local\Temp\shots-bench\'"${name}.png" \
    'file:///C:/Users/NiPoGi/AppData/Local/Temp/shots-bench/'"${name}.html" 2>&1 | (grep -v 'fallback_task_provider' || true)

  # Copy PNG back to bench/png/
  cp "${TEMP_DIR}/${name}.png" "${PNG_DIR}/${name}.png"
done

# Cleanup Windows temp directory
rm -rf "${TEMP_DIR}"

echo "All pages rendered successfully."
