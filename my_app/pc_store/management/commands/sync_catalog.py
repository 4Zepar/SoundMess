from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from pc_store.constants import EXTERNAL_CATALOG_LIMIT, MIN_ARTIST_TRACKS
from pc_store.models import Artist, CatalogSync, Track
from pc_store.services.external_catalog import (
    DEFAULT_PROVIDER, PROVIDERS, CatalogError, distinct_recordings, import_batch, refresh_batch, select_batch,
)
from pc_store.services.jobs import CatalogBusy, catalog_lock


def known_track_pages(provider, seen, page_size=200):
    known = (Track.objects.filter(source_provider=provider).exclude(source_id__in=seen)
             .only('source_id', 'source_available', 'stream_url').order_by('pk'))
    page = known
    while tracks := list(page[:page_size]):
        yield tracks
        if len(tracks) < page_size:
            return
        page = known.filter(pk__gt=tracks[-1].pk)


class Command(BaseCommand):
    help = 'Синхронизирует доступные для воспроизведения треки внешнего каталога.'

    def add_arguments(self, parser):
        parser.add_argument('--provider', choices=PROVIDERS, default=DEFAULT_PROVIDER)
        parser.add_argument('--limit', type=int, default=240)
        parser.add_argument('--refresh-only', action='store_true')
        parser.add_argument('--extend', action='store_true', help='Добавляет новых артистов Jamendo без ротации каталога.')
        parser.add_argument(
            '--replace-external', action='store_true',
            help='Убирает другие внешние каталоги из витрины, сохраняя записи в медиатеке.',
        )

    def handle(self, *args, **options):
        if not settings.EXTERNAL_CATALOG_ENABLED:
            raise CommandError('Синхронизация внешнего каталога отключена.')
        provider = options['provider']
        limit = options['limit']
        if not 1 <= limit <= EXTERNAL_CATALOG_LIMIT:
            raise CommandError(f'Лимит должен быть от 1 до {EXTERNAL_CATALOG_LIMIT}.')
        if options['refresh_only'] and options['replace_external']:
            raise CommandError('--replace-external требует загрузки нового каталога.')
        if options['extend']:
            if options['refresh_only'] or options['replace_external'] or provider != 'jamendo':
                raise CommandError('--extend работает только с Jamendo отдельно от обновления и замены.')
            if limit < MIN_ARTIST_TRACKS:
                raise CommandError(f'Для нового артиста нужно не менее {MIN_ARTIST_TRACKS} треков.')
        try:
            with catalog_lock():
                if options['extend']:
                    active = Track.objects.exclude(source_provider='').filter(source_catalog_at__isnull=False).count()
                    limit = min(limit, EXTERNAL_CATALOG_LIMIT - active)
                    if limit < MIN_ARTIST_TRACKS:
                        self.stdout.write('В каталоге недостаточно места для нового артиста.')
                        return
                self.sync(provider, limit, options)
        except CatalogBusy as error:
            raise CommandError('Другой импорт уже выполняется.') from error

    def sync(self, provider, limit, options):
        run = CatalogSync.objects.create(provider=provider)
        try:
            api = PROVIDERS[provider]()
            if options['extend']:
                self.extend(api, provider, limit, run)
            else:
                self.synchronize(api, provider, limit, run, options)
        except CatalogError as error:
            run.failure = error.kind
            run.error = str(error)
            raise CommandError(run.error) from error
        except Exception:
            run.failure = 'internal'
            run.error = 'Синхронизация остановлена. Подробности в журнале команды.'
            raise
        finally:
            run.completed_at = timezone.now()
            run.save()
        self.stdout.write(self.style.SUCCESS(
            f'{provider}: добавлено {run.imported}, обновлено {run.updated}, недоступно {run.unavailable}, '
            f'не подтверждено {run.unverified}.'
        ))

    @staticmethod
    def extend(api, provider, limit, run):
        artists = set(Artist.objects.filter(source_provider=provider).order_by().values_list('source_id', flat=True))
        candidates = list(api.tracks(limit, exclude_artists=artists))
        known = set(Track.objects.filter(
            source_provider=provider, source_id__in=[item.id for item in candidates],
        ).order_by().values_list('source_id', flat=True))
        fresh = (item for item in candidates if item.artist_id not in artists and item.id not in known)
        batch = select_batch(distinct_recordings(fresh), limit, set())
        if batch:
            run.imported = import_batch(provider, batch)

    @staticmethod
    def synchronize(api, provider, limit, run, options):
        seen = set()
        if not options['refresh_only']:
            established = set(Track.objects.playable().listed().filter(source_provider=provider).values_list('artist__source_id', flat=True))
            batch = select_batch(api.tracks(limit), limit, established)
            if batch:
                run.imported = import_batch(provider, batch, replace_external=options['replace_external'])
                run.updated = len(batch) - run.imported
                seen.update(item.id for item in batch)
            if not seen:
                raise CatalogError('Провайдер не вернул достаточно треков подходящих артистов для выбранного лимита.')
        probes = 12
        for tracks in known_track_pages(provider, seen):
            returned = {item.id: item for item in api.lookup([track.source_id for track in tracks])}
            available = []
            removed = []
            unverified = 0
            for track in tracks:
                item = returned.get(track.source_id)
                if item and item.usable:
                    available.append(item)
                elif track.source_available:
                    confirmed = item.removed if item else False
                    if not item and probes:
                        probes -= 1
                        confirmed = api.confirm_removed(track)
                    if confirmed:
                        removed.append(track.pk)
                    else:
                        unverified += 1
            imported, updated, unavailable = refresh_batch(provider, available, removed)
            run.imported += imported
            run.updated += updated
            run.unavailable += unavailable
            run.unverified += unverified
