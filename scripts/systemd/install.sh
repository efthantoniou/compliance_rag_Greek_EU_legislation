#!/usr/bin/env bash
# Install and start the weekly EUR-Lex update timer for the current user.
#   scripts/systemd/install.sh            install + enable
#   scripts/systemd/install.sh --remove   disable + uninstall
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
units=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
name=rag-eurlex-update

if [[ ${1:-} == --remove ]]; then
  systemctl --user disable --now "$name.timer" 2>/dev/null || true
  rm -f "$units/$name.service" "$units/$name.timer"
  systemctl --user daemon-reload
  echo "Removed $name."
  exit 0
fi

mkdir -p "$units"
for unit in service timer; do
  sed "s|@REPO@|$repo|g" "$repo/scripts/systemd/$name.$unit" > "$units/$name.$unit"
done
systemctl --user daemon-reload
systemctl --user enable --now "$name.timer"
systemctl --user list-timers "$name.timer" --no-pager
