#!/bin/sh
# Starts the Print Inbox IPP front end. Run by launchd on macOS and by the
# `ipp` service of the linux-host compose profile.
#
#   PRINTINBOX_DATA     data root                (default ~/PrintInbox)
#   PRINTINBOX_PORT     IPP port                 (default 8631)
#   PRINTINBOX_FORMATS  accepted MIME types      (default PDF, URF, PWG raster, JPEG)
#   PRINTINBOX_MDNS     DNS-SD subtypes, or "off" (default _print,_universal)
#   PRINTINBOX_NAME     printer name             (default "Hermes Print Inbox")
set -eu

here=$(cd "$(dirname "$0")" && pwd)

# Settings file beside this script (the installed copy has one). Only the
# printer's own keys are read, each value is taken literally, and anything
# already in the environment wins.
if [ -f "$here/.env" ]; then
    cr=$(printf '\r')
    while IFS= read -r line || [ -n "$line" ]; do
        key=${line%%=*}
        case "$key" in
            PRINTINBOX_DATA|PRINTINBOX_PORT|PRINTINBOX_FORMATS|PRINTINBOX_MDNS|PRINTINBOX_NAME) ;;
            *) continue ;;
        esac
        value=${line#*=}
        value=${value%"$cr"}
        case "$value" in
            \"*\") value=${value#\"}; value=${value%\"} ;;
            \'*\') value=${value#\'}; value=${value%\'} ;;
        esac
        eval "already=\${$key+set}"
        [ -n "$already" ] || export "$key=$value"
    done < "$here/.env"
fi

data=${PRINTINBOX_DATA:-$HOME/PrintInbox}
case "$data" in
    "~/"*) data="$HOME/${data#??}" ;;
esac
port=${PRINTINBOX_PORT:-8631}
formats=${PRINTINBOX_FORMATS:-application/pdf,image/urf,image/pwg-raster,image/jpeg}
mdns=${PRINTINBOX_MDNS:-_print,_universal}
name=${PRINTINBOX_NAME:-Hermes Print Inbox}

mkdir -p "$data/spool" "$data/inbox" "$data/logs"
log="$data/logs/ippeveprinter.log"

# Keep one previous log; the worker restarts its read position when the file shrinks.
if [ -f "$log" ] && [ "$(wc -c < "$log" | tr -d ' ')" -gt 20971520 ]; then
    mv -f "$log" "$log.1"
fi

export PRINTINBOX_DATA="$data"

# No -2: one-sided only, so clients never send rotated back sides.
# No -k: the hook clones the payload; ippeveprinter then removes its own copy.
exec ippeveprinter --no-web-forms -v \
    -p "$port" -r "$mdns" -f "$formats" \
    -s 10,10 -M Hermes -m "Print Inbox" -l "Home network" \
    -d "$data/spool" -c "$here/ipp-hook.sh" \
    "$name" 2>>"$log"
