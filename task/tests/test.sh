#!/bin/bash
# Verifier entry point.  Runs pytest, writes 1/0 to /logs/verifier/reward.txt
# and emits the CTRF report next to it.  test.sh must install or download
# nothing; pytest and pytest-json-ctrf are baked into the image.

set -u

mkdir -p /logs/verifier

pytest --ctrf /logs/verifier/ctrf.json /tests/test_outputs.py -rA
rc=$?

if [ "$rc" -eq 0 ]; then
    echo 1 > /logs/verifier/reward.txt
else
    echo 0 > /logs/verifier/reward.txt
fi

# test.sh must always exit 0; the pass/fail signal lives in reward.txt.
exit 0
