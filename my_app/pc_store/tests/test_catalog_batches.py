import os
from dataclasses import replace
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from pc_store.models import Album, AlbumTrack, Artist, CatalogSync, ListeningHistory, Track
from pc_store.services.external_catalog import CatalogTrack, Jamendo, import_batch, select_batch


def catalog_track(key, artist='90', album='80'):
    return CatalogTrack(
        id=key, title=f'Recording {key}', artist_id=artist, artist_name=f'Artist {artist}',
        source=f'https://www.jamendo.com/track/{key}', stream=f'https://audio.example/{key}',
        album_id=album, album_title=f'Album {album}' if album else '',
        album_url=f'https://www.jamendo.com/album/{album}' if album else '',
        license='https://creativecommons.org/licenses/by/4.0/', duration=180,
    )


class CatalogBatchTests(TestCase):
    def refresh(self, items):
        provider = SimpleNamespace(lookup=lambda ids: [items[key] for key in ids if key in items],
                                   confirm_removed=lambda track: False)
        with patch('pc_store.management.commands.sync_catalog.PROVIDERS', {'jamendo': lambda: provider}):
            call_command('sync_catalog', provider='jamendo', refresh_only=True, stdout=StringIO())
        return CatalogSync.objects.latest('pk')

    def test_unchanged_refresh_avoids_catalog_writes_and_per_track_queries(self):
        items = {str(i): catalog_track(str(i), artist=str(i // 10), album=str(i // 10))
                 for i in range(40)}
        import_batch('jamendo', list(items.values()))
        with CaptureQueriesContext(connection) as queries:
            run = self.refresh(items)
        catalog_tables = {'"pc_store_track"', '"pc_store_artist"', '"pc_store_album"', '"pc_store_album_tracks"'}
        writes = [q['sql'].split()[:3] for q in queries if q['sql'].startswith(('INSERT', 'UPDATE', 'DELETE'))
                  and any(table in q['sql'].split()[:3] for table in catalog_tables)]
        self.assertEqual(writes[:1], [])
        self.assertLess(len(queries), 35)
        self.assertEqual((run.imported, run.updated), (0, 0))

    def test_shared_native_id_cannot_qualify_two_artists_or_create_abandoned_releases(self):
        first = [catalog_track(str(i), artist='first', album='one') for i in range(5)]
        second = [catalog_track(str(i), artist='second', album='two') for i in range(4, 9)]
        self.assertEqual(select_batch(first + second, 10, set()), first)
        self.assertEqual(import_batch('jamendo', [first[-1], second[0]]), 1)
        track = Track.objects.get(source_id='4')
        self.assertEqual(track.artist.source_id, 'second')
        self.assertEqual(list(track.contained_in.values_list('source_id', flat=True)), ['two'])
        self.assertFalse(Artist.objects.filter(source_id='first').exists())
        self.assertFalse(Album.objects.filter(source_id='one').exists())

    def test_album_move_and_single_keep_local_relations_and_publication(self):
        items = {key: catalog_track(key, album=album) for key, album in [('10', 'a'), ('11', 'b'), ('12', 'b')]}
        import_batch('jamendo', list(items.values()))
        track = Track.objects.get(source_id='10')
        published = timezone.now() - timedelta(days=5)
        Track.objects.filter(pk=track.pk).update(plays_count=17, artist_hidden=True, moderation_status='rejected',
                                                 published_at=published, source_catalog_at=None)
        listener = get_user_model().objects.create_user(username='batch-listener')
        track.likes.add(listener)
        ListeningHistory.objects.create(user=listener, track=track)
        playlist = Album.objects.create(title='Personal', owner=listener)
        AlbumTrack.objects.create(album=playlist, track=track, position=9)
        items['10'] = replace(items['10'], title='Corrected', album_id='b', album_title='Album b',
                              album_url=items['11'].album_url)
        items['11'] = replace(items['11'], album_id='', album_title='', album_url='')
        run = self.refresh(items)
        track.refresh_from_db()
        self.assertEqual(track.title, 'Corrected')
        self.assertEqual((track.plays_count, track.artist_hidden, track.moderation_status), (17, True, 'rejected'))
        self.assertEqual(track.published_at, published)
        self.assertIsNone(track.source_catalog_at)
        self.assertTrue(track.likes.filter(pk=listener.pk).exists())
        self.assertTrue(ListeningHistory.objects.filter(track=track, user=listener).exists())
        self.assertEqual(AlbumTrack.objects.get(album=playlist, track=track).position, 9)
        self.assertEqual(list(Album.objects.get(source_id='b').track_entries.values_list('track__source_id', 'position')),
                         [('12', 2), ('10', 3)])
        self.assertFalse(Album.objects.get(source_id='a').track_entries.exists())
        self.assertEqual(Track.objects.get(source_id='11').release_type, 'single')
        self.assertEqual(run.updated, 2)

    def test_license_error_rolls_back_other_corrections_in_the_same_page(self):
        items = {key: catalog_track(key) for key in ('10', '11')}
        import_batch('jamendo', list(items.values()))
        items['10'] = replace(items['10'], title='Correction')
        items['11'] = replace(items['11'], license='https://example.org/unverified-license')
        with self.assertRaises(CommandError):
            self.refresh(items)
        self.assertEqual(Track.objects.get(source_id='10').title, 'Recording 10')
        self.assertEqual(CatalogSync.objects.latest('pk').failure, 'license')

    def test_jamendo_album_cover_correction_and_incomplete_album_metadata(self):
        raw = {
            'id': '13', 'name': 'Recording', 'artist_id': '90', 'artist_name': 'Band',
            'shareurl': 'https://www.jamendo.com/track/13', 'audio': 'https://audio.example/13',
            'album_id': '80', 'album_name': 'Original', 'duration': 123,
            'image': 'https://art.example/old.jpg', 'album_image': 'https://art.example/old.jpg',
            'license_ccurl': 'https://creativecommons.org/licenses/by/4.0/',
        }
        with patch.dict(os.environ, {'JAMENDO_CLIENT_ID': 'offline'}):
            provider = Jamendo()
        import_batch('jamendo', [provider.parse(raw)])
        album = Album.objects.get(source_id='80')
        raw.update(image='https://art.example/new.jpg', album_image='https://art.example/new.jpg')
        self.refresh({'13': provider.parse(raw)})
        album.refresh_from_db()
        self.assertEqual(album.artwork_url, 'https://art.example/new.jpg')
        del raw['album_id'], raw['album_name'], raw['album_image']
        self.refresh({'13': provider.parse(raw)})
        self.assertTrue(album.tracks.filter(source_id='13', release_type='album').exists())
        self.refresh({'13': provider.parse({**raw, 'album_id': '', 'album_name': '', 'album_image': ''})})
        self.assertFalse(album.tracks.exists())

    def test_repeated_genre_seeds_parse_once_and_retry_an_incomplete_duplicate(self):
        raw = {
            'id': '14', 'name': 'Song', 'artist_id': '90', 'artist_name': 'Band', 'duration': 120,
            'shareurl': 'https://www.jamendo.com/track/14', 'audio': 'https://audio.example/14',
            'license_ccurl': 'https://creativecommons.org/licenses/by/4.0/',
        }
        incomplete = {**raw, 'duration': None}
        with patch.dict(os.environ, {'JAMENDO_CLIENT_ID': 'offline'}):
            provider = Jamendo()
        provider.artist_track_ids['90'] = ('14', '15', '16', '17', '18')
        with patch.object(provider, 'rows', side_effect=[[incomplete], *([[raw]] * 6), []]), patch.object(
            provider, 'parse', wraps=provider.parse,
        ) as parse:
            selected = provider.tracks(5)
        self.assertEqual([item.id for item in selected], ['14'])
        self.assertLessEqual(parse.call_count, 2)

    def test_jamendo_reads_singles_and_splits_id_parameters_at_provider_limit(self):
        ids = [str(i) for i in range(101)]
        requests = []

        def response(url, params, *, timeout):
            batch = params['id'].split('+')
            requests.append(batch)
            rows = []
            if len(batch) <= 50 and 'single' in params.get('type', '').split('+'):
                rows = [{
                    'id': key, 'name': 'Independent single', 'artist_id': '90', 'artist_name': 'Solo',
                    'shareurl': f'https://www.jamendo.com/track/{key}', 'audio': f'https://audio.example/{key}',
                    'duration': 128, 'license_ccurl': 'https://creativecommons.org/licenses/by/4.0/',
                } for key in batch]
            return {'headers': {'status': 'success', 'results_count': len(rows)}, 'results': rows}

        with patch.dict(os.environ, {'JAMENDO_CLIENT_ID': 'offline'}):
            provider = Jamendo()
        provider.artist_track_ids['90'] = ids
        with patch('pc_store.services.external_catalog.get_json', side_effect=response):
            singles = provider.lookup([*ids, ids[0]])
        self.assertEqual([item.id for item in singles if item.usable and not item.album_id], ids)
        self.assertEqual([len(batch) for batch in requests], [50, 50, 1])
