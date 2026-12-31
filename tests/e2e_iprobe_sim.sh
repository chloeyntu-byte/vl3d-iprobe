#!/bin/sh
# End-to-end check of iprobe.sim with a real simulator. Not part of run_all.sh.
#   tests/e2e_iprobe_sim.sh [OUTDIR]
# Tools are found as described in docs/IPROBE_SIM.md (PATH or IPROBE_* settings). With
#   IPROBE_E2E_TB=LIB/CELL[/VIEW] IPROBE_E2E_CDS_LIB=FILE
# the cellview entry is checked too.
set -e
cd "$(dirname "$0")/.."
PY=${RCPROBE_PYTHON:-python3}
OUT=${1:-$(mktemp -d)}
mkdir -p "$OUT"
echo "== netlist entry"
"$PY" -m iprobe.sim run --netlist examples/iprobe/lc_oscillator_tb.scs --workdir "$OUT/work" -o "$OUT/waves"
"$PY" -m iprobe.sim check "$OUT/waves" > "$OUT/check.json"
"$PY" - "$OUT/check.json" <<'EOF'
import json, sys
r = json.load(open(sys.argv[1]))
assert not r['problems'] and not r['missing'] and not r['violations'], r
assert r['terminals'] == 58 and r['ports'] == 6, r
assert r['window']['steady']['steady'] and 7e9 < r['window']['f0Hz'] < 8e9, r['window']
print('netlist entry ok: %d terminals, f0 %.4g Hz, worst residual %.2g'
      % (r['terminals'], r['window']['f0Hz'], r['kirchhoff']['maxResidual']))
EOF
if [ -n "$IPROBE_E2E_TB" ]; then
  echo "== cellview entry"
  "$PY" -m iprobe.sim run --tb "$IPROBE_E2E_TB" --cds-lib "$IPROBE_E2E_CDS_LIB" --workdir "$OUT/work-tb" -o "$OUT/waves-tb"
  "$PY" -m iprobe.sim check "$OUT/waves-tb"
fi
echo "ok: $OUT"
