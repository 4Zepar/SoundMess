from contextlib import contextmanager
from datetime import timedelta
import logging

from django.db import OperationalError
from django.db.models import Case, When
from django.utils import timezone

from pc_store.models import BackgroundJob, PlaybackFailure, RadioMetric, RequestBudget
from .radio import RADIO_METRIC_RETENTION_DAYS


logger = logging.getLogger(__name__)
JOB_STATES = ('pending', 'running')
WORKER_HEARTBEAT = 'worker:heartbeat'


class CatalogBusy(Exception):
    pass


@contextmanager
def catalog_lock():
    key = 'catalog:lock'
    now = timezone.now()
    lease = now + timedelta(minutes=30)
    BackgroundJob.objects.get_or_create(pk=key, defaults={'kind': 'lock', 'state': 'lock', 'due_at': now})
    if not BackgroundJob.objects.filter(pk=key, due_at__lte=now).update(due_at=lease):
        raise CatalogBusy
    try:
        yield
    finally:
        BackgroundJob.objects.filter(pk=key, due_at=lease).update(due_at=timezone.now())


def enqueue(key, kind, payload, now):
    job, created = BackgroundJob.objects.get_or_create(
        pk=key, defaults={'kind': kind, 'payload': payload, 'due_at': now},
    )
    if created or job.state in JOB_STATES:
        return 'pending'
    if BackgroundJob.objects.filter(pk=key, state=job.state, due_at__lte=now).update(
        state='pending', payload=payload, due_at=now,
    ):
        return 'pending'
    state = BackgroundJob.objects.filter(pk=key).values_list('state', flat=True).first()
    return 'pending' if state is None or state in JOB_STATES else state


def run_next():
    from .catalog_search import run_lookup
    from .playback_rechecks import retry_recheck, run_recheck
    from .waveforms import run_waveform_job

    now = timezone.now()
    eligible = BackgroundJob.objects.filter(state__in=JOB_STATES, due_at__lte=now)
    priority = Case(When(kind='recheck', then=0), default=1)
    job = eligible.order_by(priority, '-kind', 'due_at', 'pk').first()
    if job is None:
        return False
    lease = now + timedelta(minutes=5)
    claim = BackgroundJob.objects.filter(pk=job.pk, state=job.state, due_at=job.due_at)
    if not claim.update(state='running', due_at=lease):
        return True
    claimed = BackgroundJob.objects.filter(pk=job.pk, state='running', due_at=lease)
    try:
        if job.kind == 'recheck':
            run_recheck(job, claimed)
        elif job.kind == 'waveform':
            run_waveform_job(job.payload)
            claimed.delete()
        else:
            state = run_lookup(job.payload['query'])
            ttl = {'ready': 600, 'empty': 120, 'unavailable': 30}[state]
            claimed.update(state=state, payload={}, due_at=timezone.now() + timedelta(seconds=ttl))
    except CatalogBusy:
        claimed.update(state='pending', due_at=timezone.now() + timedelta(seconds=3))
    except OperationalError:
        claimed.update(state='pending', due_at=timezone.now() + timedelta(seconds=3))
    except Exception:
        logger.exception('SoundMess %s job failed', job.kind)
        if job.kind == 'recheck':
            retry_recheck(claimed, job.payload)
        else:
            claimed.update(state='unavailable', payload={}, due_at=timezone.now() + timedelta(seconds=30))
    return True


def prune_jobs():
    from .playback_rechecks import FAILURE_WINDOW

    now = timezone.now()
    BackgroundJob.objects.filter(due_at__lt=now, state__in=('ready', 'empty', 'unavailable')).delete()
    BackgroundJob.objects.filter(kind='catalog', due_at__lt=now - timedelta(hours=1)).delete()
    RequestBudget.objects.filter(expires_at__lte=now).delete()
    PlaybackFailure.objects.filter(reported_at__lt=now - FAILURE_WINDOW).delete()
    RadioMetric.objects.filter(created_at__lt=now - timedelta(days=RADIO_METRIC_RETENTION_DAYS)).delete()


def record_worker_heartbeat():
    BackgroundJob.objects.update_or_create(pk=WORKER_HEARTBEAT, defaults={
        'kind': 'health', 'state': 'health', 'due_at': timezone.now(),
    })
