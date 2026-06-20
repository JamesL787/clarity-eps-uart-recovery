#!/bin/bash
# Wrapper: runs a python script in this dir, captures all stdout+stderr to a
# timestamped log, and renames the log with PASS or FAIL based on exit code.
#
# Usage: ./run.sh <script.py> [args...]
# Example: ./run.sh test_connect.py
#          ./run.sh dump_full.py --port /dev/tty.usbserial-1234

set -u
cd "$(dirname "$0")"

if [ $# -lt 1 ]; then
    echo "usage: $0 <script.py> [args...]" >&2
    exit 2
fi

script="$1"
shift
base="${script%.py}"
ts="$(date +%Y%m%d_%H%M%S)"
tmp_log="run_${base}_${ts}.IN_PROGRESS.log"

# Header with full provenance
{
    echo "=========================================="
    echo "  wrapper: run.sh"
    echo "  script:  $script"
    echo "  args:    $*"
    echo "  pwd:     $(pwd)"
    echo "  started: $(date -u +'%Y-%m-%d %H:%M:%S UTC')  ($(date +'%Y-%m-%d %H:%M:%S %Z'))"
    echo "  user:    $(whoami)"
    echo "  python:  $(python3 -V 2>&1)"
    if command -v ls >/dev/null; then
        echo "  ports:   $(ls /dev/tty.* 2>/dev/null | tr '\n' ' ')"
    fi
    echo "=========================================="
    echo ""
} | tee "$tmp_log"

python3 -u "$script" "$@" 2>&1 | tee -a "$tmp_log"
rc=${PIPESTATUS[0]}

{
    echo ""
    echo "=========================================="
    echo "  finished: $(date -u +'%Y-%m-%d %H:%M:%S UTC')"
    echo "  exit code: $rc"
    echo "=========================================="
} | tee -a "$tmp_log"

if [ "$rc" -eq 0 ]; then
    final_log="run_${base}_${ts}_PASS.log"
else
    final_log="run_${base}_${ts}_FAIL_rc${rc}.log"
fi
mv "$tmp_log" "$final_log"
echo ""
echo "[log saved] $final_log"
exit "$rc"
