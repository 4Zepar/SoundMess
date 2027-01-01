"""Run from my_app with python -m pc_store.tests.benchmark_radio on a local SQLite catalog."""
import json
import os
import sqlite3
import tempfile
from math import ceil
from pathlib import Path
from statistics import median
from time import perf_counter


def run():
    from django.contrib.auth import get_user_model
    from django.test import Client
    from pc_store.models import Album, RadioPreferences, Track
    from pc_store.services.radio import RANK_VERSION

    pool = Track.objects.playable().listed().order_by('pk')
    catalog = {t.pk: t for t in pool.only('artist', 'genre', 'tags', 'mood')}
    seeds = []
    for genre in sorted({t.genre for t in catalog.values()} - {'other'}):
        artists = set()
        for track in catalog.values():
            if track.genre == genre and track.artist_id not in artists:
                seeds.append(track)
                artists.add(track.artist_id)
                if len(artists) == 6:
                    break
    if not seeds:
        raise RuntimeError('Для замера нужны опубликованные треки с жанрами.')
    source = seeds[len(seeds) // 2]
    album = Album.objects.published().listed().filter(tracks__in=pool).order_by('pk').first()
    guest = Client(HTTP_HOST='localhost')

    def request(client, data):
        start = perf_counter()
        response = client.post('/radio/batch/', data, content_type='application/json')
        elapsed = (perf_counter() - start) * 1000
        if response.status_code != 200:
            raise RuntimeError(response.status_code)
        tracks = [catalog[int(item['id'])] for item in response.json()['tracks']]
        if len(tracks) != 8 or len({t.pk for t in tracks}) != 8:
            raise RuntimeError('Для замера нужна полная порция из восьми разных треков.')
        return tracks, elapsed

    listeners = {}
    for name in ('demo_listener', 'demo_indie'):
        user = get_user_model().objects.get(username=name)
        client = Client(HTTP_HOST='localhost')
        client.force_login(user)
        listeners[name] = (client, RadioPreferences.objects.get(user=user).genres)
    personal = listeners['demo_listener'][0]
    cases = {
        'guest': (guest, {}),
        'listener': (personal, {}),
        'discovery': (personal, {'discovery': True}),
        'genre': (guest, {'mode': 'genre', 'genre': source.genre}),
        'track': (guest, {'mode': 'track', 'seed': source.pk}),
        'artist': (guest, {'mode': 'artist', 'seed': source.artist_id}),
        'album': (guest, {'mode': 'album', 'seed': album.pk}),
    }
    report = {'rank': RANK_VERSION, 'catalog': len(catalog), 'seed': source.pk, 'album': album.pk}
    timings = {name: [] for name in cases}
    for i in range(23):
        for index, (name, (client, payload)) in enumerate(cases.items()):
            # Keep the empty guest POST comparable to the catalog expansion measurement.
            params = {} if name == 'guest' else {'session': f'{1000 + index * 100 + i:032x}', 'batch_number': 1}
            _, elapsed = request(client, {**payload, **params})
            if i >= 3:
                timings[name].append(elapsed)
    report['ms'] = {
        name: {'median': round(median(values), 1), 'p95': round(sorted(values)[ceil(.95 * len(values)) - 1], 1)}
        for name, values in timings.items()
    }
    report['profiles'] = {}
    for name, (client, genres) in listeners.items():
        tracks = []
        for n in range(3):
            payload = {'session': 'a' * 32, 'batch_number': n + 1, 'position': len(tracks)}
            if tracks:
                payload.update(recent=[t.pk for t in tracks], exclude=[tracks[-1].pk], last_artist=tracks[-1].artist_id)
            tracks.extend(request(client, payload)[0])
        report['profiles'][name] = {
            'preferred': sum(t.genre in genres for t in tracks), 'artists': len({t.artist_id for t in tracks}),
            'repeats': len(tracks) - len({t.pk for t in tracks}),
            'adjacent': sum(a.artist_id == b.artist_id for a, b in zip(tracks, tracks[1:])),
        }
    matches = artists = 0
    for seed in seeds:
        batch, _ = request(guest, {'mode': 'track', 'seed': seed.pk, 'session': 'b' * 32})
        matches += sum(t.genre == seed.genre for t in batch)
        artists += len({t.artist_id for t in batch})
    report['track_stations'] = {'seeds': len(seeds), 'same_genre': matches, 'artist_sum': artists}
    starts = [request(guest, {'session': f'{n + 300:032x}'})[0] for n in range(10)]
    report['cold_start'] = {
        'unique_tracks': len({t.pk for batch in starts for t in batch}),
        'unique_artists': len({t.artist_id for batch in starts for t in batch}),
        'genres_per_batch': sum(len({t.genre for t in batch}) for batch in starts) / len(starts),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    import django
    from django.conf import settings
    from django.db import connections

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'my_app.settings')
    db = settings.DATABASES['default']
    if db['ENGINE'] != 'django.db.backends.sqlite3':
        raise SystemExit('Для замера нужна локальная SQLite.')
    with tempfile.TemporaryDirectory(prefix='soundmess-radio-') as folder:
        copy = Path(folder) / 'bench.sqlite3'
        original = sqlite3.connect(Path(db['NAME']).resolve().as_uri() + '?mode=ro', uri=True)
        target = sqlite3.connect(copy)
        try:
            original.backup(target)
        finally:
            target.close()
            original.close()
        db['NAME'] = copy
        django.setup()
        try:
            run()
        finally:
            connections.close_all()
