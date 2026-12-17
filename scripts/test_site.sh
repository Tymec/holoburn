#!/bin/sh
# Tests the built website (dist/site) in real browsers, in the same container as docs.yml.
#
#   python scripts/build_docs.py && scripts/test_site.sh
#   scripts/test_site.sh -k menu             # any pytest options
#   SITE_UPDATE=1 scripts/test_site.sh -k picture   # accept how the pages look now
#   SITE_DIR=/w/some/folder or SITE_URL=https://holoburn.com tests another copy of the site
set -e
cd "$(dirname "$0")/.."
exec docker run --rm --init --ipc=host --user "$(id -u):$(id -g)" -v "$PWD:/w" -w /w \
  -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e SITE_UPDATE -e SITE_DIR -e SITE_URL \
  mcr.microsoft.com/playwright/python:v1.66.0-noble sh -c '
    pip install -q --user --break-system-packages --disable-pip-version-check -r docs/site-tests/requirements.txt
    exec python3 -m pytest -p no:cacheprovider -q --reruns 1 -n "${SITE_WORKERS:-4}" docs/site-tests "$@"' sh "$@"
