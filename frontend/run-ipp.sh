#!/bin/sh
# Starts the AI Print Knowledge Server IPP front end. Run by launchd on macOS and by the
# `ipp` service of the linux-host compose profile.
#
#   APKS_DATA     data root                (default ~/AIPrintKnowledge)
#   APKS_PORT     IPP port                 (default 8631)
#   APKS_FORMATS  accepted MIME types      (default PDF, URF, PWG raster, JPEG)
#   APKS_MDNS     DNS-SD subtypes, or "off" (default _print,_universal)
#   APKS_NAME     printer name             (default "AI Knowledge")
#
# The PRINTINBOX_-prefixed names from earlier installs are read as fallbacks,
# so an old settings file or environment still works.
set -eu

here=$(cd "$(dirname "$0")" && pwd)

# Settings file beside this script (the installed copy has one). Only the
# printer's own keys are read, each value is taken literally, and anything
# already in the environment wins.
if [ -f "$here/.env" ]; then
    cr=$(printf '\r')
    while IFS= read -r line || [ -n "$line" ]; do
        key=${line%%=*}
        old=""
        case "$key" in
            PRINTINBOX_*) key=APKS_${key#PRINTINBOX_}; old=1 ;;
        esac
        case "$key" in
            APKS_DATA|APKS_PORT|APKS_FORMATS|APKS_MDNS|APKS_NAME) ;;
            *) continue ;;
        esac
        value=${line#*=}
        value=${value%"$cr"}
        case "$value" in
            \"*\") value=${value#\"}; value=${value%\"} ;;
            \'*\') value=${value#\'}; value=${value%\'} ;;
        esac
        # The new APKS_ line wins over a PRINTINBOX_ line, whichever comes
        # first. file_old_/file_new_ remember which kind of line set a value.
        eval "already=\${$key+set}; was_old=\${file_old_$key:-}; was_new=\${file_new_$key:-}"
        if [ -n "$old" ]; then
            [ -z "$already" ] || continue
            export "$key=$value"
            eval "file_old_$key=1"
        elif [ -z "$already" ] || { [ -n "$was_old" ] && [ -z "$was_new" ]; }; then
            export "$key=$value"
            eval "file_new_$key=1"
        fi
    done < "$here/.env"
fi

data=${APKS_DATA:-${PRINTINBOX_DATA:-$HOME/AIPrintKnowledge}}
case "$data" in
    "~/"*) data="$HOME/${data#??}" ;;
esac
port=${APKS_PORT:-${PRINTINBOX_PORT:-8631}}
formats=${APKS_FORMATS:-${PRINTINBOX_FORMATS:-application/pdf,image/urf,image/pwg-raster,image/jpeg}}
mdns=${APKS_MDNS:-${PRINTINBOX_MDNS:-_print,_universal}}
name=${APKS_NAME:-${PRINTINBOX_NAME:-AI Knowledge}}

mkdir -p "$data/spool" "$data/inbox" "$data/logs"
log="$data/logs/ippeveprinter.log"

# Keep one previous log; the worker restarts its read position when the file shrinks.
if [ -f "$log" ] && [ "$(wc -c < "$log" | tr -d ' ')" -gt 20971520 ]; then
    mv -f "$log" "$log.1"
fi

export APKS_DATA="$data"

# No -2: one-sided only, so clients never send rotated back sides.
# No -k: the hook clones the payload; ippeveprinter then removes its own copy.
exec ippeveprinter --no-web-forms -v \
    -p "$port" -r "$mdns" -f "$formats" \
    -s 10,10 -M "AI Print Knowledge Server" -m "AI Print Knowledge Server" -l "Home network" \
    -d "$data/spool" -c "$here/ipp-hook.sh" \
    "$name" 2>>"$log"
