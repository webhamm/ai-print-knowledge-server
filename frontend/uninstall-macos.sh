#!/bin/sh
# Removes the two Print Inbox login services from macOS and stops the
# containers. Printed documents, settings and the search index are kept.
#
#   uninstall-macos.sh             show the plan, ask, then remove
#   uninstall-macos.sh --dry-run   show the plan only
#   uninstall-macos.sh --yes       remove without asking
#
# Environment: the same optional names as install-macos.sh.
set -eu

install_dir=${PRINTINBOX_INSTALL_DIR:-$HOME/.print-inbox}
agents_dir=${PRINTINBOX_AGENTS_DIR:-$HOME/Library/LaunchAgents}
launchctl=${PRINTINBOX_LAUNCHCTL:-launchctl}
podman=${PRINTINBOX_PODMAN:-podman}
domain="gui/$(id -u)"
labels="local.print-inbox-ipp local.print-inbox-stack"

mode=ask
for arg in "$@"; do
    case "$arg" in
        --dry-run) mode=dry ;;
        --yes|-y)  mode=yes ;;
        -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "uninstall-macos: unknown option: $arg" >&2; exit 2 ;;
    esac
done

data=${PRINTINBOX_DATA:-}
if [ -z "$data" ] && [ -f "$install_dir/.env" ]; then
    data=$(sed -n 's/^PRINTINBOX_DATA=//p' "$install_dir/.env" | tail -1)
fi
[ -n "$data" ] || data="$HOME/PrintInbox"

cat <<EOF
Print Inbox: remove the login services

This will:

  1. Unload and delete the launch agents in
       $agents_dir
EOF
for label in $labels; do
    echo "       launchctl bootout $domain/$label"
done
cat <<EOF
     The printer disappears from the network.

  2. Stop the containers (podman compose down).

Kept, untouched:
  $data   every printed document
  $install_dir   settings and script copies
  the podman volumes printinbox-db and printinbox-models

EOF

if [ "$mode" = dry ]; then
    echo "Dry run. Nothing was changed."
    exit 0
fi
if [ "$mode" = ask ]; then
    printf 'Go ahead? [y/N] '
    answer=""
    read -r answer || true
    case "$answer" in
        y|Y|yes|YES|Yes) ;;
        *) echo; echo "Nothing was changed."; exit 1 ;;
    esac
fi

for label in $labels; do
    "$launchctl" bootout "$domain/$label" >/dev/null 2>&1 || true
    rm -f "$agents_dir/$label.plist"
done

if [ -f "$install_dir/compose.yaml" ] && command -v "$podman" >/dev/null 2>&1; then
    "$podman" compose -f "$install_dir/compose.yaml" down >/dev/null 2>&1 \
        || echo "Note: the containers could not be stopped (is podman running?)."
fi

echo "Removed. Your documents are still in $data"
