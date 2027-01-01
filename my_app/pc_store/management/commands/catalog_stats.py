import json
from collections import Counter

from django.core.management.base import BaseCommand

from pc_store.constants import EXTERNAL_CATALOG_LIMIT, GENRES, MOODS, TEMPOS
from pc_store.models import Track
from pc_store.selectors import artist_playable_tracks


def catalog_stats():
    tracks = artist_playable_tracks().listed()
    report = {
        'tracks': 0, 'artists': 0, 'external_limit': EXTERNAL_CATALOG_LIMIT,
        'external_slots_used': Track.objects.exclude(source_provider='').filter(source_catalog_at__isnull=False).count(),
        'providers': Counter(), 'genres': Counter(), 'moods': Counter(), 'tempos': Counter(),
        'with_tags': 0, 'with_year': 0, 'with_duration': 0,
    }
    artists = set()
    fields = ('artist_id', 'source_provider', 'genre', 'mood', 'tempo', 'tags', 'release_year', 'duration_seconds')
    for row in tracks.order_by().values(*fields).iterator():
        artists.add(row['artist_id'])
        report['tracks'] += 1
        report['providers'][row['source_provider'] or 'local'] += 1
        for field in ('genre', 'mood', 'tempo'):
            report[field + 's'][row[field] or 'unknown'] += 1
        report['with_tags'] += bool(row['tags'])
        report['with_year'] += bool(row['release_year'])
        report['with_duration'] += bool(row['duration_seconds'])
    report['artists'] = len(artists)
    return report


class Command(BaseCommand):
    help = 'Показывает состав активного каталога и заполненность метаданных по данным базы.'

    def add_arguments(self, parser):
        parser.add_argument('--json', action='store_true')

    def handle(self, *args, **options):
        data = catalog_stats()
        if options['json']:
            return json.dumps(data, ensure_ascii=False, sort_keys=True)
        self.stdout.write('Активные треки – {tracks}, артисты – {artists}.'.format(**data))
        self.stdout.write('Внешний каталог – {external_slots_used} из {external_limit} мест.'.format(**data))
        self.stdout.write('С тегами – {with_tags}, с годом – {with_year}, с длительностью – {with_duration}.'.format(**data))
        for label, key, choices in [('Жанры', 'genres', GENRES), ('Настроения', 'moods', MOODS), ('Темп', 'tempos', TEMPOS)]:
            names = dict(choices)
            self.stdout.write(label)
            for value, count in data[key].most_common():
                self.stdout.write(f"  {names.get(value, 'Нет данных')} – {count}")
