#!/bin/sh
# AI Print Knowledge Server job hook, run by `ippeveprinter -c` once per printed document.
#
#   argv[1]   spool file written by ippeveprinter
#   env       CONTENT_TYPE, IPP_JOB_ID, IPP_JOB_UUID, IPP_JOB_NAME,
#             IPP_JOB_ORIGINATING_USER_NAME, IPP_DATE_TIME_AT_CREATION
#
# Result: $APKS_DATA/inbox/<id>/payload.<ext> and meta.json.
# The folder appears by one rename, so the worker never sees half a job.
# This must stay tiny and fast: the printer is busy while it runs.
set -eu

spool=${1:-}
if [ -z "$spool" ] || [ ! -f "$spool" ]; then
    echo "ipp-hook: spool file missing: $spool" >&2
    exit 1
fi

data=${APKS_DATA:-}
if [ -z "$data" ]; then
    # ippeveprinter writes to <data>/spool/<file>
    data=$(dirname "$(dirname "$spool")")
fi

case "${CONTENT_TYPE:-}" in
    application/pdf)   ext=pdf ;;
    image/urf)         ext=urf ;;
    image/pwg-raster)  ext=pwg ;;
    image/jpeg)        ext=jpg ;;
    *)                 ext=bin ;;
esac

# Drop control bytes, then escape backslash and double quote for JSON.
json_escape() {
    printf '%s' "$1" | LC_ALL=C tr -d '\000-\037' | LC_ALL=C sed 's/\\/\\\\/g; s/"/\\"/g'
}

# ippeveprinter hands over a name with a backslash put before each backslash,
# double quote and opening square bracket. Take those back out, so a Windows
# sender reads COMPUTER\User and not COMPUTER\\User.
ipp_name() {
    printf '%s' "$1" | LC_ALL=C sed 's/\\\([\\"[]\)/\1/g'
}

stamp=$(date -u +%Y%m%dT%H%M%SZ)
rand=$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')
id="$stamp-$rand"

received=${IPP_DATE_TIME_AT_CREATION:-}
[ -n "$received" ] || received=$(date -u +%Y-%m-%dT%H:%M:%SZ)

job_id=${IPP_JOB_ID:-0}
case "$job_id" in
    ''|*[!0-9]*) job_id=0 ;;
esac

inbox="$data/inbox"
tmp="$inbox/.tmp-$id"
mkdir -p "$tmp"
cleanup() { rm -rf "$tmp"; }
trap cleanup EXIT

# Never hard-link: a later job that reuses the spool name would rewrite this
# payload through the shared inode. A clone (APFS) or reflink (Linux) is as
# cheap as a link and independent; a plain copy is the fallback.
cp -c "$spool" "$tmp/payload.$ext" 2>/dev/null \
    || cp --reflink=auto "$spool" "$tmp/payload.$ext" 2>/dev/null \
    || cp "$spool" "$tmp/payload.$ext"
size=$(wc -c < "$tmp/payload.$ext" | tr -d ' ')

cat > "$tmp/meta.json" <<EOF
{
  "id": "$id",
  "received_at": "$(json_escape "$received")",
  "ipp_job_id": $job_id,
  "ipp_job_uuid": "$(json_escape "${IPP_JOB_UUID:-}")",
  "job_name": "$(json_escape "$(ipp_name "${IPP_JOB_NAME:-}")")",
  "user_name": "$(json_escape "$(ipp_name "${IPP_JOB_ORIGINATING_USER_NAME:-}")")",
  "content_type": "$(json_escape "${CONTENT_TYPE:-}")",
  "spool_path": "$(json_escape "$spool")",
  "payload": "payload.$ext",
  "size_bytes": $size
}
EOF

mv "$tmp" "$inbox/$id"
trap - EXIT
exit 0
