#!/bin/sh
# Removes the two AI Print Knowledge Server login services from macOS and stops the
# containers. Printed documents, settings and the search index are kept.
#
#   uninstall-macos.sh             show the plan, ask, then remove
#   uninstall-macos.sh --dry-run   show the plan only
#   uninstall-macos.sh --yes       remove without asking
#
# Environment: the same optional names as install-macos.sh.
set -eu

install_dir=${APKS_INSTALL_DIR:-${PRINTINBOX_INSTALL_DIR:-$HOME/.ai-print-knowledge-server}}
agents_dir=${APKS_AGENTS_DIR:-${PRINTINBOX_AGENTS_DIR:-$HOME/Library/LaunchAgents}}
launchctl=${APKS_LAUNCHCTL:-${PRINTINBOX_LAUNCHCTL:-launchctl}}
podman=${APKS_PODMAN:-${PRINTINBOX_PODMAN:-podman}}
domain="gui/$(id -u)"
labels="local.ai-print-knowledge-server-ipp local.ai-print-knowledge-server-stack"

mode=ask
for arg in "$@"; do
    case "$arg" in
        --dry-run) mode=dry ;;
        --yes|-y)  mode=yes ;;
        -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "uninstall-macos: unknown option: $arg" >&2; exit 2 ;;
    esac
done

data=${APKS_DATA:-${PRINTINBOX_DATA:-}}
if [ -z "$data" ] && [ -f "$install_dir/.env" ]; then
    data=$(sed -n 's/^APKS_DATA=//p' "$install_dir/.env" | tail -1)
    [ -n "$data" ] || data=$(sed -n 's/^PRINTINBOX_DATA=//p' "$install_dir/.env" | tail -1)
fi
[ -n "$data" ] || data="$HOME/AIPrintKnowledge"

cat <<EOF
AI Print Knowledge Server: remove the login services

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
  the podman volumes ai-print-knowledge-server-db and ai-print-knowledge-server-models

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
