from __future__ import absolute_import, unicode_literals

import os

from celery import Celery
from celery.schedules import crontab
from celery.signals import task_postrun, worker_process_init
from django.db import reset_queries

from .gc_tuning import apply_gc_threshold
from .otel_config import configure_opentelemetry

# set the default Django settings module for the 'celery' program.
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'tr_sys.settings')

configure_opentelemetry()

app = Celery('tr_sys')

# Using a string here means the worker doesn't have to serialize
# the configuration object to child processes.
# - namespace='CELERY' means all celery-related configuration keys
#   should have a `CELERY_` prefix.
app.config_from_object('django.conf:settings', namespace='CELERY')

# Configure broker retry on startup
app.conf.broker_connection_retry_on_startup = True

# Load task modules from all registered Django app configs.
app.autodiscover_tasks()


@worker_process_init.connect
def tune_gc(**kwargs):
    # Runs once in each worker process
    apply_gc_threshold()


@task_postrun.connect
def clear_query_log(**kwargs):
    # With DEBUG on, Django keeps a ton of logs in memory,
    # for this application that includes very large SQL blobs.
    # Django resets these logs on web requests but not for celery worker
    # tasks. This was previously causing unnecessary OOM crashes when
    # logs accumulate across tasks on multiple workers. Here we reset
    # the query logs after each task, to prevent that.
    # With DEBUG off the log is empty and this does nothing.
    reset_queries()


@app.task(bind=True)
def debug_task(self):
    print('Request: {0!r}'.format(self.request))

app.conf.beat_schedule = {
 #Excute the timeout fucntion every 3 min
    'checking_timeout_3min':{
        'task': 'catch_timeout',
        'schedule': crontab(minute='*/3'),
    },
}
# this make sure that celery and rabbitMQ can reprocess the unacknowledged messages
app.conf.update(
    task_acks_late=True, #task messages will be acknowledged after the task has been executed
    task_reject_on_worker_lost=True, # allows the message to be re-queued instead if worker is killed/exited, so that the task will execute again by the same worker, or another worker.
    task_publish_retry=True, #publishing task messages will be retried in the case of connection loss
    task_default_delivery_mode='persistent',
    task_create_missing_queues=True,  # ← This one ensures auto-creation with durability
    # Merges go to their own queue. The worker that consumes it (config/start_celery.sh) has as many
    # slots as merges we allow at once, so merges wait in the queue in arrival order instead of
    # polling for a token. Every worker setup must consume `heavy` (-Q celery,heavy for a single worker).
    # Set here rather than in settings.py because deployments replace settings.py.
    task_routes={'merge-and-post-process': {'queue': 'heavy'}},
    worker_prefetch_multiplier=1,#Rabbit doesn’t dump a huge pile of messages onto workers
    worker_disable_prefetch=True,#reduce “workers reserving work they can’t start yet” which directly reduces “unacknowledged sitting around
    # useful for crash resilience,when you have task with long duration->
    # reserve one task per worker process at a time (https://docs.celeryq.dev/en/stable/userguide/optimizing.html#prefetch-limits)
)