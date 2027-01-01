import json
import os
from dataclasses import replace
from io import StringIO
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from pc_store.models import CatalogSync, Track
from pc_store.services.external_catalog import (
    Jamendo, distinct_recordings, import_batch, jamendo_metadata, refresh_batch,
)
from .test_catalog_batches import catalog_track


class CatalogMetadataTests(TestCase):
    def test_jamendo_normalizes_tags_and_uses_genres_instead_of_instruments(self):
        data = jamendo_metadata({
            'tags': {'genres': ['Folk', ' Hip-Hop '], 'vartags': ['  PEACEFUL', 'neutral', 'peaceful', None],
                     'instruments': ['bass', 'Piano', 'piano']},
            'speed': 'VeryHigh', 'vocalinstrumental': 'instrumental',
        })
        self.assertEqual((data['genre'], data['mood'], data['tempo']), ('hiphop', 'relax', 'fast'))
        self.assertEqual(data['tags'], ['folk', 'hip-hop', 'peaceful', 'neutral', 'instrumental', 'bass', 'piano'])
        self.assertEqual(jamendo_metadata({'tags': {'instruments': ['bass']}})['genre'], 'other')
        self.assertEqual(jamendo_metadata({'tags': {'genres': ['bebop']}})['genre'], 'jazz')

    def test_conflicts_and_malformed_fields_do_not_generate_fake_labels(self):
        for tags in (['happy', 'sad'], ['sad', 'happy'], ['energetic', 'peaceful'], 'happy', [None], []):
            self.assertEqual(jamendo_metadata({'tags': {'vartags': tags}})['mood'], '')
        for info in (None, 'bad', {'tags': 10, 'speed': []}):
            data = jamendo_metadata(info)
            self.assertEqual((data['tags'], data['genre'], data['tempo']), ([], 'other', ''))

    def test_incomplete_refresh_keeps_details_and_does_not_default_new_tracks_to_rock(self):
        item = replace(catalog_track('1'), genre='jazz', mood='relax', tags=['jazz', 'peaceful'],
                       tempo='slow', artwork='https://art.example/1', waveform_peaks=[0.1], release_year=2020)
        import_batch('jamendo', [item])
        partial = replace(catalog_track('1'), **jamendo_metadata(None))
        refresh_batch('jamendo', [partial], [])
        voice_only = replace(catalog_track('1'), **jamendo_metadata({'vocalinstrumental': 'vocal'}))
        refresh_batch('jamendo', [voice_only], [])
        track = Track.objects.get(source_id='1')
        self.assertEqual((track.genre, track.mood, track.tags, track.tempo), ('jazz', 'relax', item.tags, 'slow'))
        self.assertEqual((track.artwork_url, track.waveform_peaks, track.release_year), (item.artwork, [0.1], 2020))
        import_batch('jamendo', [replace(voice_only, id='2')])
        self.assertEqual(Track.objects.get(source_id='2').genre, 'other')
        self.assertEqual(Track.objects.get(source_id='2').tags, ['vocal'])


class CatalogExtensionTests(TestCase):
    def test_repeat_releases_do_not_fill_the_artist_minimum(self):
        first = replace(catalog_track('1'), waveform_peaks=[0.1, 0.9] * 16)
        duplicate = replace(first, id='2', title='  RECORDING  1 ', album_id='82')
        other_version = replace(first, id='3', waveform_peaks=[0.2, 0.9] * 16)
        no_peaks = replace(first, id='4', waveform_peaks=[])
        self.assertEqual(list(distinct_recordings([first, duplicate, other_version, no_peaks])),
                         [first, other_version, no_peaks])

    def test_extension_preserves_existing_tracks_and_respects_free_capacity(self):
        original = [catalog_track(str(i)) for i in range(5)]
        import_batch('jamendo', original)
        old = list(Track.objects.order_by('pk').values_list('pk', 'source_catalog_at'))
        candidates = [catalog_track(str(i), artist='100', album='99') for i in range(4, 12)]
        api = Mock()
        api.tracks.return_value = [catalog_track('extra'), *candidates]
        with patch('pc_store.management.commands.sync_catalog.PROVIDERS', {'jamendo': lambda: api}), patch(
            'pc_store.management.commands.sync_catalog.EXTERNAL_CATALOG_LIMIT', 10,
        ), patch('pc_store.services.external_catalog.EXTERNAL_CATALOG_LIMIT', 10):
            for _ in range(2):
                call_command('sync_catalog', extend=True, limit=9, stdout=StringIO())
        api.tracks.assert_called_once_with(5, exclude_artists={'90'})
        api.lookup.assert_not_called()
        self.assertEqual(Track.objects.playable().listed().count(), 10)
        self.assertEqual(list(Track.objects.filter(artist__source_id='90').order_by('pk')
                              .values_list('pk', 'source_catalog_at')), old)
        self.assertEqual(CatalogSync.objects.get().imported, 5)

    def test_repeat_extension_skips_known_artists_even_when_slots_remain(self):
        api = Mock()
        api.tracks.return_value = [catalog_track(str(i)) for i in range(7)]
        with patch('pc_store.management.commands.sync_catalog.PROVIDERS', {'jamendo': lambda: api}):
            for _ in range(2):
                call_command('sync_catalog', extend=True, limit=5, stdout=StringIO())
        self.assertEqual(Track.objects.count(), 5)
        self.assertEqual(CatalogSync.objects.latest('pk').imported, 0)

    def test_provider_pages_past_known_artists_and_stops_on_repeated_page(self):
        with patch.dict(os.environ, {'JAMENDO_CLIENT_ID': 'offline'}):
            api = Jamendo()
        first = [{'artist_id': str(i)} for i in range(30)]
        second = [{'artist_id': '45'}]
        excluded = {str(i) for i in range(30)}
        with patch.object(api, 'rows', side_effect=[first, second]) as rows, patch.object(
            api, 'parse', return_value=catalog_track('1', artist='45'),
        ):
            self.assertEqual(api.new_artists('jazz', 5, excluded), second)
            self.assertEqual(rows.call_args.kwargs['offset'], 30)
        with patch.object(api, 'rows', return_value=first) as rows:
            self.assertEqual(api.new_artists('jazz', 5, excluded), [])
            self.assertEqual(rows.call_count, 2)

    def test_incompatible_modes_and_small_batches_are_rejected_before_sync(self):
        for options in [{'refresh_only': True}, {'replace_external': True}, {'limit': 4}, {'provider': 'audius'}]:
            with self.assertRaises(CommandError):
                call_command('sync_catalog', extend=True, **options)
        self.assertFalse(CatalogSync.objects.exists())

    def test_statistics_only_count_active_playable_tracks(self):
        import_batch('jamendo', [replace(catalog_track(str(i)), mood='happy' if i == 1 else '') for i in range(8)])
        Track.objects.filter(source_id='7').update(source_catalog_at=None)
        Track.objects.filter(source_id='6').update(stream_url='')
        Track.objects.filter(source_id='5').update(source_available=False)
        report = json.loads(call_command('catalog_stats', json=True, stdout=StringIO()))
        self.assertEqual((report['tracks'], report['artists'], report['external_slots_used']), (5, 1, 7))
        self.assertEqual(report['moods'], {'happy': 1, 'unknown': 4})
        self.assertEqual(report['with_duration'], 5)
