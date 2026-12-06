#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Headless GUI test: private D-Bus session + GTK4 Broadway display + mock fprintd.
# Needs gtk4-broadwayd (gtk4) and dbus-run-session (dbus).
# Usage: tests/run.sh [OUTDIR [SCENARIO...]]   (default scenarios: full nodevice)
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${1:-$HERE/out}
shift || true
SCENARIOS=${*:-full nodevice}
mkdir -p "$OUT"
rm -f "$OUT"/*.png "$OUT"/*.log

# Dark scenarios mimic XFCE with the Adwaita-dark GTK theme. Animations off,
# so dialogs are fully shown on the first frame.
DARKCFG=$(mktemp -d)
mkdir -p "$DARKCFG/gtk-4.0"
printf '[Settings]\ngtk-theme-name=Adwaita-dark\ngtk-enable-animations=false\n' > "$DARKCFG/gtk-4.0/settings.ini"
LIGHTCFG=$(mktemp -d)
mkdir -p "$LIGHTCFG/gtk-4.0"
printf '[Settings]\ngtk-enable-animations=false\n' > "$LIGHTCFG/gtk-4.0/settings.ini"

export GDK_BACKEND=broadway NO_AT_BRIDGE=1 GIO_USE_VFS=local
# No portals inside the private bus (also means no color-scheme portal, like XFCE).
export ADW_DISABLE_PORTAL=1 GDK_DEBUG=no-portals
unset DISPLAY WAYLAND_DISPLAY
BW=
trap 'kill $BW 2>/dev/null; rm -rf "$DARKCFG" "$LIGHTCFG"' EXIT

rc=0
n=17
for scenario in $SCENARIOS; do
  echo "=== scenario: $scenario"
  # broadwayd does not survive its client exiting: one server per scenario.
  n=$((n + 1))
  gtk4-broadwayd ":$n" >/dev/null 2>&1 &
  BW=$!
  export BROADWAY_DISPLAY=":$n"
  sleep 0.5

  # Per-scenario mock setup.
  cfg=$DARKCFG
  mock=(MOCK_ENROLLED=right-index-finger MOCK_BUSY_CLAIM=7 MOCK_IDENTIFY=1
        MOCK_STAGE_MS=300 MOCK_VERIFY_MS=2500)
  case $scenario in
    nodevice) cfg=$LIGHTCFG; mock+=(MOCK_NO_DEVICE=1) ;;
    docs) mock=(MOCK_ENROLLED=right-thumb,right-index-finger MOCK_STAGE_MS=300
                "MOCK_NAME=Goodix GXFP3288 SPI (TLS-PSK)") ;;
  esac

  env XDG_CONFIG_HOME="$cfg" "${mock[@]}" dbus-run-session -- bash -c '
    python3 "$1/mock_fprintd.py" 2> "$2/mock-$3.log" &
    MOCK=$!
    for i in $(seq 50); do grep -q READY "$2/mock-$3.log" && break; sleep 0.1; done
    python3 "$1/drive.py" "$2" "$3" 2> "$2/app-$3.log"
    rc=$?
    kill $MOCK
    exit $rc
  ' _ "$HERE" "$OUT" "$scenario" || rc=1
  kill $BW 2>/dev/null; wait $BW 2>/dev/null
done
exit $rc
