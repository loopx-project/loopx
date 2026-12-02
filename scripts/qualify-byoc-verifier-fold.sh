#!/bin/sh
# Run this qualification with an image already present in the local Docker engine.
set -eu
: "${LOOPX_BYOC_TEST_IMAGE:?Set LOOPX_BYOC_TEST_IMAGE to a cached Python 3.11+ image}"
cd "$(dirname "$0")/.."
exec "${PYTHON:-python3}" -m pytest -q tests/test_byoc_verifier_fold_conformance.py
