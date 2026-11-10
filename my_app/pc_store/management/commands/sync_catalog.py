from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from pc_store.models import CatalogSync, Track
from pc_store.services.external_catalog import PROVIDERS, CatalogError, save_track


def select_batch(items, limit, established):
    by_artist = {}
    for item in items:
        if item.usable and item.artist_listed:
            by_artist.setdefault(item.artist_id, {}).setdefault(item.id, item)
    selected = []
    extras = []
    for artist_id, candidates in by_artist.items():
        minimum = 1 if artist_id in established else 2
        if len(candidates) < minimum or len(selected) + minimum > limit:
            continue
        tracks = list(candidates.values())
        selected.extend(tracks[:minimum])
        extras.extend(tracks[minimum:])
    return (selected + extras)[:limit]


class Command(BaseCommand):
    help = 'Синхронизирует доступные для воспроизведения треки внешнего каталога.'

    def add_arguments(self, parser):
        parser.add_argument('--provider', choices=PROVIDERS, default='audius')
        parser.add_argument('--limit', type=int, default=240)
        parser.add_argument('--refresh-only', action='store_true')

    def handle(self, *args, **options):
        provider = options['provider']
        limit = options['limit']
        if not 1 <= limit <= 300:
            raise CommandError('Лимит должен быть от 1 до 300.')
        run = CatalogSync.objects.create(provider=provider)
        seen = set()
        try:
            api = PROVIDERS[provider]()
            if not options['refresh_only']:
                established = set(Track.objects.playable().filter(source_provider=provider).values_list('artist__source_id', flat=True))
                for item in select_batch(api.tracks(limit), limit, established):
                    self.save(run, provider, item)
                    seen.add(item.id)
                if not seen:
                    raise CatalogError('Провайдер не вернул достаточно треков подходящих артистов для выбранного лимита.')
            known = list(Track.objects.filter(source_provider=provider).exclude(
                source_id__in=seen
            ).values_list('source_id', flat=True))
            for start in range(0, len(known), 30):
                ids = known[start:start + 30]
                found = set()
                for item in api.lookup(ids):
                    if item.id in ids and item.usable:
                        self.save(run, provider, item)
                        found.add(item.id)
                run.unavailable += Track.objects.filter(
                    source_provider=provider, source_id__in=set(ids) - found, source_available=True
                ).update(source_available=False)
        except CatalogError as error:
            run.error = str(error)
            raise CommandError(run.error) from error
        except Exception:
            run.error = 'Синхронизация остановлена. Подробности в журнале команды.'
            raise
        finally:
            run.completed_at = timezone.now()
            run.save()
        self.stdout.write(self.style.SUCCESS(
            f'{provider}: добавлено {run.imported}, обновлено {run.updated}, недоступно {run.unavailable}.'
        ))

    @staticmethod
    def save(run, provider, item):
        if save_track(provider, item):
            run.imported += 1
        else:
            run.updated += 1
