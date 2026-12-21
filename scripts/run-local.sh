#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
module=${1:-tray}
if [ "$#" -gt 0 ]; then shift; fi
case "$module" in daemon|tray|cli|mcp) ;; *) echo 'Usage: run-local.sh daemon|tray|cli|mcp [args]' >&2; exit 2;; esac
exec /usr/bin/python3 -m "computeruser.$module" "$@"
