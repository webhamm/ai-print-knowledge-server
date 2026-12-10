#!/bin/sh
# End-to-end check: sends one test page and waits until search finds it.
# Exits 0 only then.
#
#   scripts/smoke.sh            print through the IPP printer (needs ipptool)
#   scripts/smoke.sh --upload   skip the printer; hand the page to the API
#
# Environment (all optional):
#   PORTAL_URL         portal address       (default http://localhost:8630)
#   IPP_URL            printer address      (default ipp://localhost:8631/ipp/print)
#   PORTAL_PASSWORD    view password, when the portal has one
#   SMOKE_TIMEOUT      seconds to wait      (default 120)
#   APKS_IMAGE   image used to make the test page (default localhost/ai-print-knowledge-server:local)
set -eu

portal=${PORTAL_URL:-http://localhost:8630}
ipp=${IPP_URL:-ipp://localhost:8631/ipp/print}
timeout=${SMOKE_TIMEOUT:-120}
image=${APKS_IMAGE:-localhost/ai-print-knowledge-server:local}
via=ipp
case "${1:-}" in
    "") ;;
    --upload) via=upload ;;
    -h|--help) sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "smoke: unknown option: $1" >&2; exit 2 ;;
esac

tmp=$(mktemp -d "${TMPDIR:-/tmp}/ai-print-knowledge-server-smoke.XXXXXX")
trap 'rm -rf "$tmp"' EXIT

# A word no other document contains, so the search below finds this page only.
marker="pismoke$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')"
page="$tmp/ai-print-knowledge-server-smoke.pdf"

# curl settings in a private file, so a password never shows in the process list.
: > "$tmp/curlrc"
chmod 600 "$tmp/curlrc"
if [ -n "${PORTAL_PASSWORD:-}" ]; then
    printf 'user = "smoke:%s"\n' "$PORTAL_PASSWORD" > "$tmp/curlrc"
fi
api() { curl -fsS -K "$tmp/curlrc" "$@"; }
# First "key":"value" in the JSON on standard input.
first() { grep -o "\"$1\":\"[^\"]*\"" | head -1 | sed 's/^[^:]*:"\(.*\)"$/\1/'; }

if ! api "$portal/healthz" >/dev/null 2>&1; then
    echo "smoke: the portal does not answer at $portal" >&2
    exit 1
fi

# The image has WeasyPrint, so the page is made there; nothing else is needed on the host.
podman run --rm -i -e MARKER="$marker" "$image" python - > "$page" <<'PY'
import os
import sys

from weasyprint import HTML

HTML(string=f"""<html><body style="font: 14pt sans-serif">
<h1>AI Print Knowledge Server smoke test</h1>
<p>Smoke test page 7391. If you can read this in the portal, printing,
reading and search all work. Marker: {os.environ["MARKER"]}.</p>
</body></html>""").write_pdf(sys.stdout.buffer)
PY
if [ ! -s "$page" ]; then
    echo "smoke: could not make the test page (is the image $image built?)" >&2
    exit 1
fi

if [ "$via" = ipp ]; then
    cat > "$tmp/print.test" <<'EOF'
{
    NAME "AI Print Knowledge Server smoke test"
    OPERATION Print-Job
    GROUP operation-attributes-tag
    ATTR charset attributes-charset utf-8
    ATTR language attributes-natural-language en
    ATTR uri printer-uri $uri
    ATTR name requesting-user-name smoke-test
    ATTR name job-name "AI Print Knowledge Server smoke test"
    ATTR mimeMediaType document-format application/pdf
    FILE $filename
    STATUS successful-ok
}
EOF
    if ! ipptool -q -f "$page" "$ipp" "$tmp/print.test"; then
        echo "smoke: the printer at $ipp did not accept the page" >&2
        exit 1
    fi
    echo "Printed to $ipp"
else
    api -o /dev/null -F "file=@$page;type=application/pdf" \
        --form-string "name=AI Print Knowledge Server smoke test" --form-string "user=smoke-test" \
        "$portal/api/v1/jobs"
    echo "Uploaded to $portal"
fi

deadline=$(( $(date +%s) + timeout ))
job=""
while [ "$(date +%s)" -lt "$deadline" ]; do
    found=$(api "$portal/api/v1/search?q=$marker&limit=5" 2>/dev/null || true)
    job=$(printf '%s' "$found" | first job_id)
    [ -z "$job" ] || break
    sleep 2
done

if [ -z "$job" ]; then
    echo "smoke: the page was not searchable after $timeout seconds" >&2
    echo "smoke: newest jobs, for a hint:" >&2
    api "$portal/api/v1/jobs?limit=3" >&2 2>/dev/null || true
    echo >&2
    exit 1
fi

status=$(api "$portal/api/v1/jobs/$job" | first status)
case "$status" in
    ready)          echo "READY" ;;
    ready_degraded) echo "READY (text only: the layout reader fell back)" ;;
    *)              echo "smoke: job $job is searchable but its status is '$status'" >&2; exit 1 ;;
esac

hits=$(api "$portal/api/v1/search?q=7391&job_ids=$job&limit=20" | grep -o '"chunk_id":' | wc -l | tr -d ' ')
if [ "$hits" -lt 1 ]; then
    echo "smoke: job $job is ready but a search for 7391 does not find it" >&2
    exit 1
fi
if [ "$hits" -eq 1 ]; then
    echo "1 hit for 7391"
else
    echo "$hits hits for 7391"
fi
echo "$portal/jobs/$job"
