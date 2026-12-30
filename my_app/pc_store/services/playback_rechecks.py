from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.crypto import salted_hmac

from pc_store.models import BackgroundJob, PlaybackFailure, Track
from .external_catalog import PROVIDERS, CatalogError, refresh_batch
from .jobs import JOB_STATES, catalog_lock
from .rate_limits import consume


FAILURE_REASONS = {'network', 'decode', 'unsupported'}
FAILURE_WINDOW = timedelta(hours=24)
MIN_LISTENERS = 2
CHECK_COOLDOWN = timedelta(minutes=15)
RECOVERY_INTERVAL = timedelta(hours=6)
RETRY_DELAYS = tuple(timedelta(minutes=value) for value in (5, 30, 120, 360, 1440))


@transaction.atomic
def report_failure(track_id, actor, reason):
    now = timezone.now()
    reports = PlaybackFailure.objects.filter(track_id=track_id)
    # Expire old votes first. This write also reserves the SQLite writer before counting votes.
    reports.filter(reported_at__lt=now - FAILURE_WINDOW).delete()
    tracks = Track.objects.published().filter(source_provider__in=PROVIDERS).exclude(source_id='')
    track = get_object_or_404(tracks.select_for_update().only('source_available', 'stream_url'), pk=track_id)
    if not settings.EXTERNAL_CATALOG_ENABLED or not track.source_available or not track.stream_url:
        return
    key = f'recheck:{track_id}'
    if BackgroundJob.objects.filter(pk=key, state__in=JOB_STATES).exists():
        return

    listener = salted_hmac('pc_store.playback_failure', f'{track_id}:{actor}', algorithm='sha256').hexdigest()
    PlaybackFailure.objects.update_or_create(
        track_id=track_id, listener_key=listener, defaults={'reason': reason, 'reported_at': now},
    )
    if not reports.order_by()[MIN_LISTENERS - 1:MIN_LISTENERS].exists():
        return

    payload = {'track': track_id}
    job, created = BackgroundJob.objects.select_for_update().get_or_create(
        pk=key, defaults={'kind': 'recheck', 'payload': payload, 'due_at': now},
    )
    if not created and job.state not in JOB_STATES:
        # A fresh pair during the cooldown schedules a check at its end.
        job.state, job.payload, job.due_at = 'pending', payload, max(now, job.due_at)
        job.save(update_fields=['state', 'payload', 'due_at'])
    reports.delete()


def retry_recheck(claimed, payload):
    attempt = min(payload.get('attempt', 0), len(RETRY_DELAYS) - 1)
    claimed.update(
        state='pending', due_at=timezone.now() + RETRY_DELAYS[attempt],
        payload={**payload, 'attempt': min(attempt + 1, len(RETRY_DELAYS) - 1)},
    )


def run_recheck(job, claimed):
    if not settings.EXTERNAL_CATALOG_ENABLED:
        claimed.update(state='pending', due_at=timezone.now() + RECOVERY_INTERVAL)
        return
    with catalog_lock():
        track = Track.objects.published().filter(pk=job.payload['track'], source_provider__in=PROVIDERS).only(
            'source_id', 'source_provider', 'stream_url',
        ).first()
        if track is None or not track.source_id:
            claimed.delete()
            return
        if not consume('catalog-recheck', 'all', 12):
            claimed.update(state='pending', due_at=timezone.now() + timedelta(minutes=1))
            return
        try:
            api = PROVIDERS[track.source_provider]()
            items = api.lookup([track.source_id])
            item = items[0] if len(items) == 1 and items[0].id == track.source_id else None
            removed = item.removed if item else not items and api.confirm_removed(track)
        except CatalogError:
            retry_recheck(claimed, job.payload)
            return
        if not removed and not (item and item.usable):
            retry_recheck(claimed, job.payload)
            return

        with transaction.atomic():
            # Only the worker that still holds this lease may apply the provider's answer.
            if not claimed.update(
                state='pending' if removed else 'ready',
                due_at=timezone.now() + (RECOVERY_INTERVAL if removed else CHECK_COOLDOWN),
                payload={'track': track.pk} if removed else {},
            ):
                return
            if not Track.objects.select_for_update().filter(
                pk=track.pk, source_provider=track.source_provider, source_id=track.source_id,
            ).exists():
                BackgroundJob.objects.filter(pk=job.pk).delete()
                return
            refresh_batch(track.source_provider, [] if removed else [item], [track.pk] if removed else [])
