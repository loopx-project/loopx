#!/usr/bin/env bash
# Logs restart attempts; restart-fails simulates a service restart error.
echo "restart.sh $*" >> "$LOOPX_WORKBENCH_FAKE_STATE/restart.log"
[ ! -e "$LOOPX_WORKBENCH_FAKE_STATE/restart-fails" ]
