#!/usr/bin/env bash
# Startet ein Programm so, dass es nur einen Controller-Typ sieht.
# Aufruf: WithPad.sh <snes|nes> <befehl> [argumente]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RETROARCH_PADS_CFG="$SCRIPT_DIR/retroarch-pads.cfg"

usage() {
  echo "Aufruf: WithPad.sh <snes|nes> <befehl> [argumente]" >&2
  exit 1
}

(( $# >= 2 )) || usage

case "$1" in
  snes) PAD_ID="081f:e401" ;;
  nes) PAD_ID="0079:0011" ;;
  *) usage ;;
esac
shift

pad_args=()
# Suche per USB-ID statt Port: eventX-Nummern und Ports ändern sich beim Umstecken
for sys_node in /sys/class/input/event* /sys/class/input/js*; do
  id_dir="$sys_node/device/id"
  [[ -r "$id_dir/vendor" ]] || continue
  if [[ "$(<"$id_dir/vendor"):$(<"$id_dir/product")" == "$PAD_ID" ]]; then
    dev_node="/dev/input/${sys_node##*/}"
    pad_args+=(--dev-bind "$dev_node" "$dev_node")
  fi
done

if (( ${#pad_args[@]} == 0 )); then
  echo "Kein Pad mit ID $PAD_ID gefunden, starte ohne Filter." >&2
  exec "$@"
fi

# RetroArch merkt sich feste Pad-Nummern, die zu den gefilterten Pads nicht passen
if [[ "${1##*/}" == "retroarch" ]]; then
  set -- "$1" --appendconfig "$RETROARCH_PADS_CFG" "${@:2}"
fi

exec bwrap --dev-bind / / --tmpfs /dev/input "${pad_args[@]}" -- "$@"
