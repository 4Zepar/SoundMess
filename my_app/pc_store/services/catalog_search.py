from hashlib import sha256

from django.conf import settings
from django.utils import timezone

from pc_store.models import BackgroundJob, CatalogSync, Track
from .external_catalog import DEFAULT_PROVIDER, PROVIDERS, CatalogError, import_batch, select_batch
from .jobs import JOB_STATES, catalog_lock, enqueue
from .rate_limits import actor_key, consume


def request_lookup(request, query):
    now = timezone.now()
    key = 'lookup:' + sha256(query.casefold().encode()).hexdigest()
    job = BackgroundJob.objects.filter(pk=key).first()
    if job and job.state in JOB_STATES:
        return 'pending'
    if job and job.due_at > now:
        return job.state
    if not consume('lookup', actor_key(request), 12) or not consume('lookup-global', 'all', 45):
        return 'unavailable'
    return enqueue(key, 'catalog', {'query': query}, now)


def run_lookup(query):
    if not settings.EXTERNAL_CATALOG_ENABLED:
        return 'unavailable'
    provider = DEFAULT_PROVIDER
    with catalog_lock():
        run = CatalogSync.objects.create(provider=provider, kind='search')
        try:
            established = set(Track.objects.playable().listed().filter(source_provider=provider).values_list(
                'artist__source_id', flat=True,
            ))
            items = select_batch(PROVIDERS[provider]().search(query), 30, established)
            if not items:
                return 'empty'
            run.imported = import_batch(provider, items)
            run.updated = len(items) - run.imported
            return 'ready'
        except CatalogError as error:
            run.failure = error.kind
            run.error = str(error)
            return 'unavailable'
        except Exception:
            run.failure = 'internal'
            run.error = 'Ошибка фонового поиска.'
            raise
        finally:
            run.completed_at = timezone.now()
            run.save()
