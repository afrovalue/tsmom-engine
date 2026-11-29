#!/bin/zsh
# Stop the TSMOM dashboard server. Scheduled updates are unaffected.
cd "$(dirname "$0")"
if pkill -f "$PWD/app/server.py"; then echo "dashboard stopped"; else echo "dashboard was not running"; fi
