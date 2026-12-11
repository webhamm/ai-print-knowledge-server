#!/bin/sh
# Installs the two AI Print Knowledge Server login services on macOS:
#
#   local.ai-print-knowledge-server-ipp     the printer (ippeveprinter), kept running
#   local.ai-print-knowledge-server-stack   starts the containers at login
#
# It shows what it will do and asks before it changes anything.
#
#   install-macos.sh             show the plan, ask, then install
#   install-macos.sh --dry-run   show the plan only
#   install-macos.sh --yes       install without asking
#
# The scripts are copied out of the repository first: launchd jobs are not
# allowed to read ~/Documents, and a checkout can move.
#
# Environment (all optional):
#   APKS_DATA          documents folder   (default: from .env, else ~/AIPrintKnowledge)
#   APKS_INSTALL_DIR   installed copies   (default ~/.ai-print-knowledge-server)
#   APKS_AGENTS_DIR    launch agents      (default ~/Library/LaunchAgents)
#   APKS_TZ            time zone          (default: from .env, else this computer's)
#   APKS_LAUNCHCTL, APKS_PODMAN     programs to call (for tests)
set -eu

here=$(cd "$(dirname "$0")" && pwd)
project=$(dirname "$here")
install_dir=${APKS_INSTALL_DIR:-${PRINTINBOX_INSTALL_DIR:-$HOME/.ai-print-knowledge-server}}
agents_dir=${APKS_AGENTS_DIR:-${PRINTINBOX_AGENTS_DIR:-$HOME/Library/LaunchAgents}}
launchctl=${APKS_LAUNCHCTL:-${PRINTINBOX_LAUNCHCTL:-launchctl}}
podman=${APKS_PODMAN:-${PRINTINBOX_PODMAN:-podman}}
domain="gui/$(id -u)"
labels="local.ai-print-knowledge-server-ipp local.ai-print-knowledge-server-stack"
image=localhost/ai-print-knowledge-server:local
# launchd starts its jobs with this PATH, not the one of your shell. The folders
# podman and its compose program are found in now are put in front of it below.
agent_path="/opt/homebrew/bin:/usr/local/bin:/opt/podman/bin:/opt/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

mode=ask
for arg in "$@"; do
    case "$arg" in
        --dry-run) mode=dry ;;
        --yes|-y)  mode=yes ;;
        -h|--help) sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "install-macos: unknown option: $arg" >&2; exit 2 ;;
    esac
done

# An earlier Print Inbox install runs its own printer and containers on the
# same ports, and keeps its documents, index and settings in other places.
# Installing next to it would start a second, empty copy, so stop here, in
# every mode, before anything is read or written.
for old in "$agents_dir"/local.print-inbox-*.plist; do
    [ -e "$old" ] || continue
    cat >&2 <<EOF
install-macos: an earlier Print Inbox install is still set up here ($old). Installing now would start a second, empty copy next to it, and the two would fight over the same ports. Nothing was changed. Follow "Upgrading from Print Inbox" in the README ($project/README.md) to move it over first, then run this again.
EOF
    exit 1
done

# Last uncommented KEY=value in a settings file, surrounding quotes removed.
# Tries the new key first, then the old PRINTINBOX_-prefixed name, so settings
# files written by an earlier install are still read.
setting() {
    [ -f "$2" ] || return 0
    value=$(sed -n "s/^$1=//p" "$2" | tail -1 | sed "s/^\"\(.*\)\"\$/\1/; s/^'\(.*\)'\$/\1/")
    if [ -n "$value" ]; then
        printf '%s\n' "$value"
        return 0
    fi
    old_key=PRINTINBOX_${1#APKS_}
    [ "$old_key" = "$1" ] && return 0
    sed -n "s/^$old_key=//p" "$2" | tail -1 | sed "s/^\"\(.*\)\"\$/\1/; s/^'\(.*\)'\$/\1/"
}

data=${APKS_DATA:-${PRINTINBOX_DATA:-}}
[ -n "$data" ] || data=$(setting APKS_DATA "$install_dir/.env")
[ -n "$data" ] || data=$(setting APKS_DATA "$project/.env")
[ -n "$data" ] || data="$HOME/AIPrintKnowledge"
case "$data" in
    "~/"*) data="$HOME/${data#??}" ;;
esac

name=${APKS_NAME:-${PRINTINBOX_NAME:-}}
[ -n "$name" ] || name=$(setting APKS_NAME "$install_dir/.env")
[ -n "$name" ] || name="AI Knowledge"
port=${APKS_PORT:-${PRINTINBOX_PORT:-}}
[ -n "$port" ] || port=$(setting APKS_PORT "$install_dir/.env")
[ -n "$port" ] || port=8631

# The address other devices open the portal at. "localhost" would mean the
# phone or laptop itself, so a settings file without an address is given this
# computer's Bonjour name.
portal=$(setting PORTAL_BASE_URL "$install_dir/.env")
[ -n "$portal" ] || [ -f "$install_dir/.env" ] || portal=$(setting PORTAL_BASE_URL "$project/.env")
portal_note="kept from the settings file"
if [ -z "$portal" ]; then
    local_name=${APKS_LOCAL_NAME:-${PRINTINBOX_LOCAL_NAME:-}}
    [ -n "$local_name" ] || local_name=$(scutil --get LocalHostName 2>/dev/null || true)
    case "$local_name" in
        ''|*[!A-Za-z0-9-]*) portal_note="not set: this computer's network name could not be read" ;;
        *) portal="http://$local_name.local:8630"; portal_note="written to the settings file" ;;
    esac
    set_portal=$portal
else
    set_portal=""
fi

# The containers' clock. Left at UTC, the assistant would give every time some hours
# off, a day would end in the early evening and the nightly copy of the index
# would run at the wrong hour, so a settings file without a time zone is given
# this computer's.
zone=$(setting TZ "$install_dir/.env")
[ -n "$zone" ] || [ -f "$install_dir/.env" ] || zone=$(setting TZ "$project/.env")
zone_note="kept from the settings file"
if [ -z "$zone" ]; then
    zone=${APKS_TZ:-${PRINTINBOX_TZ:-}}
    [ -n "$zone" ] || zone=$(readlink /etc/localtime 2>/dev/null | sed -n 's|^.*/zoneinfo/||p')
    case "$zone" in
        ''|*[!A-Za-z0-9_+/-]*|/*|*..*) zone=""; zone_note="not set: this computer's time zone could not be read" ;;
        *) zone_note="written to the settings file" ;;
    esac
    set_zone=$zone
else
    set_zone=""
fi

if [ -f "$install_dir/.env" ]; then
    settings_note="kept as it is"
elif [ -f "$project/.env" ]; then
    settings_note="copied from $project/.env"
else
    settings_note="created from .env.example (every default)"
fi

cat <<EOF
AI Print Knowledge Server: login services for macOS

This will:

  1. Copy the printer scripts and the compose file to
       $install_dir
     Settings file there: .env, $settings_note.
     Portal address for other devices: ${portal:-http://localhost:8630}
       ($portal_note; change PORTAL_BASE_URL in .env to use another)
     Time zone: ${zone:-UTC}
       ($zone_note; change TZ in .env to use another)

  2. Create the documents folder
       $data

  3. Write two launch agents to
       $agents_dir
     local.ai-print-knowledge-server-ipp     the printer, on port $port
     local.ai-print-knowledge-server-stack   starts the containers at login

  4. Load them now:
EOF
for label in $labels; do
    echo "       launchctl bootstrap $domain $agents_dir/$label.plist"
done
cat <<EOF

From then on every device on this network can see a printer called
"$name" and print to it.
Undo with: $here/uninstall-macos.sh

EOF

missing=""
command -v ippeveprinter >/dev/null 2>&1 || missing="$missing ippeveprinter"
command -v "$podman" >/dev/null 2>&1 || missing="$missing podman"
if [ -n "$missing" ]; then
    echo "Missing on this computer:$missing" >&2
    [ "$mode" = dry ] || exit 1
fi
for program in podman-compose docker-compose "$podman"; do
    found=$(command -v "$program" 2>/dev/null || true)
    case "$found" in
        /*) found=$(dirname "$found") ;;
        *) continue ;;
    esac
    case ":$agent_path:" in
        *":$found:"*) ;;
        *) agent_path="$found:$agent_path" ;;
    esac
done
if ! "$podman" image exists "$image" >/dev/null 2>&1; then
    echo "Note: the image $image was not found (or podman is not running)."
    echo "      Build it before the containers can start:"
    echo "        podman build -t $image -f $project/Containerfile $project"
    echo
fi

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

mkdir -p "$install_dir" "$agents_dir" "$data/inbox" "$data/spool" "$data/logs"
for file in run-ipp.sh ipp-hook.sh start-stack.sh; do
    cp "$here/$file" "$install_dir/$file"
    chmod 755 "$install_dir/$file"
done
cp "$project/compose.yaml" "$install_dir/compose.yaml"

# Settings: never overwrite an existing file, but keep its documents folder
# in step with the one the printer is given, or the two halves would disagree.
env_file="$install_dir/.env"
if [ ! -f "$env_file" ]; then
    if [ -f "$project/.env" ]; then
        cp "$project/.env" "$env_file"
    else
        cp "$project/.env.example" "$env_file"
    fi
fi
chmod 600 "$env_file"
# Value of one key exactly as named, without the fallback to the old name.
own() {
    sed -n "s/^$1=//p" "$2" | tail -1 | sed "s/^\"\(.*\)\"\$/\1/; s/^'\(.*\)'\$/\1/"
}
# compose.yaml reads only the APKS_ names, so a value that an old PRINTINBOX_
# line supplies is written down under the new name too.
if [ "$(own APKS_DATA "$env_file")" != "$data" ]; then
    grep -v '^APKS_DATA=' "$env_file" > "$env_file.new" || true
    printf '\n# Set by install-macos.sh\nAPKS_DATA=%s\n' "$data" >> "$env_file.new"
    chmod 600 "$env_file.new"
    mv "$env_file.new" "$env_file"
fi
for key in PORT NAME; do
    [ -z "$(own "APKS_$key" "$env_file")" ] || continue
    carried=$(own "PRINTINBOX_$key" "$env_file")
    [ -n "$carried" ] || continue
    printf '\n# Set by install-macos.sh: carried over from PRINTINBOX_%s\nAPKS_%s=%s\n' "$key" "$key" "$carried" >> "$env_file"
done
if [ -n "$set_portal" ] && [ -z "$(setting PORTAL_BASE_URL "$env_file")" ]; then
    printf '\n# Set by install-macos.sh: the address other devices open the portal at.\nPORTAL_BASE_URL=%s\n' \
        "$set_portal" >> "$env_file"
fi
if [ -n "$set_zone" ] && [ -z "$(setting TZ "$env_file")" ]; then
    printf '\n# Set by install-macos.sh: the clock times are told by.\nTZ=%s\n' "$set_zone" >> "$env_file"
fi

# Escape for XML, then for the right-hand side of sed's s|||.
fill() {
    printf '%s' "$1" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g' | sed 's/[\\&|]/\\&/g'
}
render() {
    sed -e "s|@INSTALL_DIR@|$(fill "$install_dir")|g" \
        -e "s|@DATA@|$(fill "$data")|g" \
        -e "s|@PATH@|$(fill "$agent_path")|g" "$1"
}

for label in $labels; do
    plist="$agents_dir/$label.plist"
    render "$here/$label.plist.template" > "$plist"
    # Unload an earlier copy and wait until it is really gone, or bootstrap fails.
    "$launchctl" bootout "$domain/$label" >/dev/null 2>&1 || true
    tries=0
    while "$launchctl" print "$domain/$label" >/dev/null 2>&1 && [ "$tries" -lt 20 ]; do
        tries=$((tries + 1))
        sleep 0.5
    done
    "$launchctl" bootstrap "$domain" "$plist"
done

cat <<EOF
Loaded.

  Check:        launchctl list | grep ai-print-knowledge-server
  Printer log:  $data/logs/ippeveprinter.log
  Settings:     $env_file   (run this installer again after changing it)
  Portal:       http://localhost:8630/
EOF
