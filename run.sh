#!/usr/bin/env bash
# Start the game. Same as ./wdgong_ui/run_ui.sh; an ESP32 port may be given:
#   ./run.sh /dev/ttyACM0
# sudo is not needed (the launcher asks for it). Under "sudo ./run.sh" we go back to
# the calling user first, so the game finds that user's display and home folder.
LAUNCHER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/wdgong_ui/run_ui.sh"
if [ "$(id -u)" = 0 ] && [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
    exec sudo -H -E -u "$SUDO_USER" env -u SUDO_USER -u SUDO_UID -u SUDO_GID -u SUDO_COMMAND \
        "$LAUNCHER" "$@"
fi
exec "$LAUNCHER" "$@"
