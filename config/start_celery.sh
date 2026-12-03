#!/bin/bash

cd /ars/tr_sys

# Merges run on the `heavy` queue; its concurrency is the number of merges allowed at once.
DEFAULT_CONCURRENCY="${CELERY_CONCURRENCY:-10}"
HEAVY_CONCURRENCY="${ARS_HEAVY_CONCURRENCY:-8}"
# Currently heavy celery workers accumulate some memory usage over tasks.
# Under heavy sustained load, the combined memory usage of heavy celery workers
# can reach the container limit causing them to get OOM-killed mid-merge.
# This limit (KiB of peak resident memory, default 1.75 GiB) forces Celery to replace a process
# that consumes more memory than the limit, after the task that took it past the limit.
# Ideally we'd address the memory leak(s) but for now this prevents accumulating memory usage
# after many tasks from causing OOM but does not protect against a single concurrent batch
# of queries that is too large.
# 0 turns the limit off.
HEAVY_MAX_MEMORY_KB="${ARS_HEAVY_MAX_MEMORY_PER_CHILD_KB:-1835008}"

# Pass a stop signal on to beat and both workers, then wait for them to finish their tasks
trap 'kill -TERM $(jobs -p) 2>/dev/null; wait' TERM INT

# Start beat with log file
celery -A tr_sys beat -l info -f /var/log/celerybeat.log &

# Everything except merges
celery -A tr_sys worker -l info -Q celery -n default@%h \
    --concurrency="$DEFAULT_CONCURRENCY" &

# Merges
celery -A tr_sys worker -l info -Q heavy -n heavy@%h \
    --concurrency="$HEAVY_CONCURRENCY" --max-memory-per-child="$HEAVY_MAX_MEMORY_KB" &

# Exit as soon as any of the three stops, so the container restarts instead of running without one
wait -n
status=$?
kill -TERM $(jobs -p) 2>/dev/null
wait
exit $status
