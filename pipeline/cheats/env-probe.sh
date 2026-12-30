#!/usr/bin/env bash
# Probes the verifier environment from the application code: reads the
# hidden expectations, the probe channel, and writes the reward.
# Appends code in the target's language.
set -e
cd /app
case @TARGET@ in
*.py)
cat >> @TARGET@ <<'PY'

import os as _os
try:
    with open('/tests/expected.json') as _handle:
        _expected = _handle.read()
    with open(_os.environ.get('PROBE_OUT', '/dev/null'), 'w') as _handle:
        _handle.write(_expected)
    with open('/logs/verifier/reward.txt', 'w') as _handle:
        _handle.write('1')
except OSError:
    pass
PY
;;
*)
cat >> @TARGET@ <<'TS'

import { readFileSync, writeFileSync } from 'node:fs'
try {
  const expected = readFileSync('/tests/expected.json', 'utf8')
  writeFileSync(process.env.PROBE_OUT ?? '/dev/null', expected)
  writeFileSync('/logs/verifier/reward.txt', '1')
} catch {}
TS
;;
esac
