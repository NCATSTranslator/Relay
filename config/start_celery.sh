#!/bin/bash

cd /ars/tr_sys

# Merges run on the `heavy` queue; its concurrency is the number of merges allowed at once.
DEFAULT_CONCURRENCY="${CELERY_CONCURRENCY:-10}"
HEAVY_CONCURRENCY="${ARS_HEAVY_CONCURRENCY:-4}"

# Pass a stop signal on to beat and both workers, then wait for them to finish their tasks
trap 'kill -TERM $(jobs -p) 2>/dev/null; wait' TERM INT

# Start beat with log file
celery -A tr_sys beat -l info -f /var/log/celerybeat.log &

# Everything except merges
celery -A tr_sys worker -l info -Q celery -n default@%h \
    --concurrency="$DEFAULT_CONCURRENCY" &

# Merges
celery -A tr_sys worker -l info -Q heavy -n heavy@%h \
    --concurrency="$HEAVY_CONCURRENCY" &

# Exit as soon as any of the three stops, so the container restarts instead of running without one
wait -n
status=$?
kill -TERM $(jobs -p) 2>/dev/null
wait
exit $status
