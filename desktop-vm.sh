#!/bin/sh
# Operate only the dedicated Lima instance in an explicitly chosen state directory.
set -eu
project_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
: "${LIMA_HOME:?Set LIMA_HOME to a short, dedicated directory for this pilot.}"
limactl=${LIMACTL:-"$project_dir/.desktop-runtime/bin/limactl"}
if [ ! -x "$limactl" ]; then
  printf '%s\n' 'Set LIMACTL to an installed Lima executable.' >&2
  exit 1
fi
instance=desktop-pilot
case "${1:-}" in
  start)
    if [ -f "$LIMA_HOME/$instance/lima.yaml" ]; then
      exec "$limactl" start --tty=false "$instance"
    fi
    exec "$limactl" start --tty=false --mount-none --name="$instance" "$project_dir/desktop-lima.yaml"
    ;;
  run|smoke)
    mode=$1
    shift
    exec "$limactl" shell --workdir=/tmp --tty=false "$instance" python3 - "$mode" "$@" \
      < "$project_dir/linux-desktops.py"
    ;;
  status)
    exec "$limactl" list "$instance"
    ;;
  stop)
    exec "$limactl" stop "$instance"
    ;;
  *)
    printf '%s\n' 'Usage: sh desktop-vm.sh start|status|run|smoke|stop [--count N]' >&2
    exit 2
    ;;
esac
