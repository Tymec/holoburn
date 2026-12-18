#!/usr/bin/env bash
# Fast local mirror of the CI checks (.github/workflows/ci.yml), for the Stop hook after an agent edits code.
# Exit 0 = all steps passed, nonzero = at least one failed. Runs every step, prints the output of each failing
# step, then a summary. Quiet when everything passes.
#
# Steps (the same commands as CI "syntax" and "tests" jobs):
#   1. py_compile of app/*.py worker/*.py cli/*.py   (compile() in memory, writes no __pycache__)
#   2. node --check of app/static/{app,parallax,holoburn-sketchfab.user}.js
#   3. pytest tests/  (parallel with pytest-xdist; about 40 s on 16 cores, about 4 min serial)
#
# Skipped on purpose (network, Docker, GPU/hardware or slow):
#   - Docker build checks (ci.yml "docker"), the arch.yml multi-arch image builds and in-image tests
#   - worker-edge.yml image publish, release.yml
#   - docs.yml: build_docs.py, site screenshots (scripts/test_site.sh needs a browser)
#   - There is no linter or type checker in CI, so none is run here.
#
# Python deps: CI installs app/requirements.txt + pytest + httpx on Python 3.12. This script uses a venv outside
# the repo (default ~/.cache/holoburn-check/venv, override with HOLOBURN_CHECK_VENV), or ./.venv if it exists.
# The venv is created and refreshed with `uv` when app/requirements.txt changes; that one step needs network.
# Env: HOLOBURN_CHECK_JOBS = pytest-xdist workers (default: auto, capped at 12).
#
# Known issue (reported, not fixed here): two tests in tests/test_drive_setup.py compare the batch file before and
# after, and fail for whichever of them runs first in a fresh data folder (the first read normalises the file).
# A serial full run passes by luck of order, xdist does not, so both are deselected below. Remove the --deselect
# lines once those tests are made order independent.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 2

LOGDIR="$(mktemp -d)"
# The test suite leaks ~0.8 GB of data folders per worker process into $TMPDIR (and /tmp is a small tmpfs on this
# machine, so repeated runs fill it and fail tests on "not enough free disk space"). Give it a private dir on disk.
TESTTMP="$(mktemp -d -p "${XDG_CACHE_HOME:-$HOME/.cache}" holoburn-check-tmp.XXXXXX 2>/dev/null || mktemp -d)"
trap 'rm -rf "$LOGDIR" "$TESTTMP"' EXIT
FAILED=()
PASSED=()
START=$SECONDS

# run_step NAME CMD...: run CMD, keep its output, print it only if it failed.
run_step() {
    local name="$1"
    shift
    local log="$LOGDIR/${#PASSED[@]}-${#FAILED[@]}.log" t0=$SECONDS
    "$@" >"$log" 2>&1
    local rc=$?
    if [ $rc -eq 0 ]; then
        PASSED+=("$name ($((SECONDS - t0))s)")
    else
        FAILED+=("$name")
        echo "=== FAILED: $name (exit $rc) ==="
        cat "$log"
        echo
    fi
}

fail_step() { # fail_step NAME MESSAGE: record a failed step that could not even run
    FAILED+=("$1")
    echo "=== FAILED: $1 ==="
    echo "$2"
    echo
}

# --- Python environment -------------------------------------------------------------------------------------
if [ -x "$ROOT/.venv/bin/python" ]; then
    VENV="$ROOT/.venv"
else
    VENV="${HOLOBURN_CHECK_VENV:-${XDG_CACHE_HOME:-$HOME/.cache}/holoburn-check/venv}"
fi
PY="$VENV/bin/python"
REQ_HASH="$(cat app/requirements.txt | sha256sum | cut -d' ' -f1)-v1"
PYENV_ERR=""

if [ ! -x "$PY" ] || [ "$(cat "$VENV/.req-hash" 2>/dev/null)" != "$REQ_HASH" ]; then
    if ! command -v uv >/dev/null 2>&1; then
        PYENV_ERR="no usable Python venv at $VENV and 'uv' is not installed. Create one with Python 3.12:
  python3.12 -m venv $VENV && $VENV/bin/pip install -r app/requirements.txt pytest httpx pytest-xdist"
    elif ! { [ -x "$PY" ] || uv venv -q --python 3.12 "$VENV" >"$LOGDIR/venv.log" 2>&1; } ||
        ! uv pip install -q --python "$PY" -r app/requirements.txt pytest httpx pytest-xdist >>"$LOGDIR/venv.log" 2>&1; then
        PYENV_ERR="could not create or update $VENV (needs network the first time):
$(cat "$LOGDIR/venv.log" 2>/dev/null)"
    else
        echo "$REQ_HASH" >"$VENV/.req-hash"
    fi
fi

# --- 1. Compile Python sources --------------------------------------------------------------------------------
if [ -n "$PYENV_ERR" ]; then
    fail_step "python compile" "$PYENV_ERR"
else
    run_step "python compile" "$PY" -c '
import glob, sys
files = sorted(f for p in ("app/*.py", "worker/*.py", "cli/*.py") for f in glob.glob(p))
bad = 0
for f in files:
    try:
        compile(open(f, "rb").read(), f, "exec")
    except SyntaxError as e:
        bad += 1
        print(f"{f}:{e.lineno}: {e.msg}")
sys.exit(1 if bad else 0)
'
fi

# --- 2. JavaScript syntax -------------------------------------------------------------------------------------
if ! command -v node >/dev/null 2>&1; then
    fail_step "js syntax" "node is not on PATH (CI uses Node 22). Activate mise or install node."
else
    run_step "js syntax" bash -c 'set -e; for f in app/static/app.js app/static/parallax.js app/static/holoburn-sketchfab.user.js; do node --check "$f"; done'
fi

# --- 3. Unit tests ----------------------------------------------------------------------------------------------
if [ -n "$PYENV_ERR" ]; then
    fail_step "pytest" "$PYENV_ERR"
else
    JOBS="${HOLOBURN_CHECK_JOBS:-auto}"
    if [ "$JOBS" = auto ]; then
        JOBS="$(nproc 2>/dev/null || echo 4)"
        [ "$JOBS" -gt 12 ] && JOBS=12
    fi
    run_step "pytest" env PYTHONDONTWRITEBYTECODE=1 TMPDIR="$TESTTMP" "$PY" -m pytest -q -p no:cacheprovider -n "$JOBS" \
        --deselect "tests/test_drive_setup.py::test_nothing_in_setup_moves_the_tray_or_burns" \
        --deselect "tests/test_drive_setup.py::test_test_burn_record_is_stored_and_capped" tests
fi

# --- Summary ----------------------------------------------------------------------------------------------------
echo "check.sh: $((SECONDS - START))s"
for s in "${PASSED[@]}"; do echo "  ok     $s"; done
for s in "${FAILED[@]}"; do echo "  FAILED $s"; done
[ ${#FAILED[@]} -eq 0 ]
