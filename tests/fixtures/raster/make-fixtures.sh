#!/bin/sh
# Rebuilds the raster fixtures in this folder from testpage.pdf, using the
# Mac's own CUPS filters (cgpdftoraster, then rastertopwg or rastertourf).
# The output is what libcups writes, so it is an independent check on our
# decoder. Run by hand on macOS; the test suite only reads the results.
#
#   tests/fixtures/raster/make-fixtures.sh
#
# testpage.pdf itself comes from tests/pdfs.py (`pdfs.testpage`), made in the
# project image. Regenerate it first only if the page content has to change;
# the decoder tests compare each fixture with a render of this exact file.
set -eu

dir=$(cd "$(dirname "$0")" && pwd)
ppd="$dir/raster-test.ppd"
src="$dir/testpage.pdf"

gen() {
    mime=$1
    name=$2
    shift 2
    /usr/sbin/cupsfilter -p "$ppd" -i application/pdf -m "$mime" "$@" "$src" > "$dir/$name" 2>/dev/null
    echo "$name: $(wc -c < "$dir/$name" | tr -d ' ') bytes"
}

gen image/pwg-raster testpage-letter-300-srgb.pwg -o ColorModel=RGB  -o Resolution=300dpi
gen image/urf        testpage-letter-300-srgb.urf -o ColorModel=RGB  -o Resolution=300dpi
gen image/urf        testpage-letter-300-gray.urf -o ColorModel=Gray -o Resolution=300dpi
gen image/pwg-raster testpage-letter-300-mono.pwg -o ColorModel=Mono -o Resolution=300dpi
gen image/pwg-raster testpage-a4-600-gray.pwg     -o ColorModel=Gray -o Resolution=600dpi -o PageSize=A4
