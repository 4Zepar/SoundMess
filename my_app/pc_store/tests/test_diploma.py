import os
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from pc_store.models import Album, Artist, CatalogSync, ListeningHistory, RadioListen, Track
from pc_store.services.albums import set_album_tracks
from pc_store.services.external_catalog import Audius, CatalogError, CatalogTrack, Jamendo, save_track, select_batch

from .base import AppTestCase


class DiplomaTests(AppTestCase):
    def test_beta_status_checks_worker_and_recent_proxy_errors(self):
        from pc_store.services.jobs import record_worker_heartbeat

        with self.assertRaises(CommandError):
            call_command('beta_status', check=True, stdout=StringIO())
        record_worker_heartbeat()
        with TemporaryDirectory() as directory:
            log = Path(directory) / 'access.log'
            last_second = int(timezone.now().timestamp()) - 1
            ok = f'{last_second}.125 status=200 method=GET id=abc rt=0.050 urt=0.048\n'
            failed = ok.replace('status=200', 'status=503')
            old = failed.replace(str(last_second), str(last_second - 90000), 1)
            log.write_text(old + ok * 200 + failed, encoding='ascii')
            output = StringIO()
            call_command('beta_status', check=True, nginx_log=str(log), stdout=output)
            self.assertIn('http_responses=201 http_5xx=1', output.getvalue())
            log.write_text(ok * 199 + failed, encoding='ascii')
            with self.assertRaises(CommandError):
                call_command('beta_status', check=True, nginx_log=str(log), stdout=StringIO())

    def setUp(self):
        super().setUp()
        self.item = CatalogTrack(
            'abc', 'Blue train', 'artist42', 'New Trio', 'https://audius.co/trio/blue-train',
            'https://api.audius.co/v1/tracks/abc/stream', album_id='release42', album_title='Blue nights',
            album_url='https://audius.co/trio/album/blue-nights', genre='jazz', duration=180,
        )

    def sync(self, *, available=True, refresh_only=False, confirmed=True):
        others = [replace(self.item, id=f'side{index}', title='Side tune', genre='electronic') for index in range(4)]
        tracks = [self.item, *others]
        api = SimpleNamespace(
            tracks=lambda limit: tracks, lookup=lambda ids: tracks if available else others,
            confirm_removed=lambda track: confirmed and track.source_id == 'abc',
        )
        with patch('pc_store.management.commands.sync_catalog.PROVIDERS', {'audius': lambda: api}):
            call_command('sync_catalog', provider='audius', limit=10, refresh_only=refresh_only, stdout=StringIO())

    def post(self, name, data, *args):
        return self.client.post(reverse(name, args=args), data, content_type='application/json')

    def test_import_preserves_library_when_a_track_disappears(self):
        self.sync()
        track = Track.objects.get(source_id='abc')
        self.login()
        self.assertContains(self.client.get(reverse('home'), {'search': 'New Trio'}), 'Blue train')
        detail = self.client.get(track.get_absolute_url())
        self.assertContains(detail, 'href="https://www.jamendo.com/"')
        self.assertNotContains(detail, f'href="{track.source_url}"')
        self.assertRedirects(self.client.get(track.audio_url), self.item.stream, fetch_redirect_response=False)
        self.assertIsNone(Artist.objects.get(source_id='artist42').user_id)
        self.assertEqual(self.post('toggle_follow', {'following': True}, track.artist_id).status_code, 200)
        self.assertEqual(self.post('toggle_like', {'liked': True}, track.pk).status_code, 200)
        ListeningHistory.objects.create(user=self.listener, track=track)
        playlist = Album.objects.create(owner=self.listener, title='Test playlist')
        set_album_tracks(playlist, [track])
        self.sync()
        self.assertEqual(Track.objects.filter(source_id='abc').count(), 1)
        self.assertTrue(track.likes.filter(pk=self.listener.pk).exists())
        self.sync(available=False, refresh_only=True)
        self.assertEqual(CatalogSync.objects.latest('pk').unavailable, 1)
        self.assertEqual(self.client.get(reverse('track_audio', args=[track.pk])).status_code, 404)
        self.assertContains(self.client.get(playlist.get_absolute_url()), 'Недоступен у источника')
        self.assertContains(self.client.get(reverse('profile')), 'Blue train')
        self.assertNotIn(str(track.pk), [item['id'] for item in self.post('radio_batch', {}).json()['tracks']])

    def test_partial_lookup_preserves_an_unconfirmed_track(self):
        self.sync()
        self.sync(available=False, refresh_only=True, confirmed=False)
        self.assertTrue(Track.objects.get(source_id='abc').source_available)
        self.assertEqual(CatalogSync.objects.latest('pk').unverified, 1)

    def test_timeout_preserves_saved_tracks(self):
        self.sync()
        api = SimpleNamespace(lookup=lambda ids: self.raise_timeout())
        with patch('pc_store.management.commands.sync_catalog.PROVIDERS', {'audius': lambda: api}):
            with self.assertRaises(CommandError):
                call_command('sync_catalog', provider='audius', refresh_only=True, stdout=StringIO())
        self.assertTrue(Track.objects.get(source_id='abc').source_available)
        self.assertEqual(CatalogSync.objects.latest('pk').failure, 'timeout')

    @staticmethod
    def raise_timeout():
        raise CatalogError('Timeout', kind='timeout')

    def test_radio_uses_preference_and_records_explicit_and_implicit_reactions(self):
        self.sync()
        jazz = Track.objects.get(source_id='abc')
        self.login()
        self.assertEqual(self.post('radio_preferences', {'genres': ['jazz']}).status_code, 200)
        self.assertEqual(self.post('radio_batch', {}).json()['tracks'][0]['id'], str(jazz.pk))
        self.assertEqual(self.post('radio_batch', {'mode': 'genre', 'genre': []}).status_code, 400)
        for _ in range(2):
            self.assertEqual(self.post('radio_listen', {'result': 'completed', 'token': 'one-play'}, jazz.pk).status_code, 200)
        self.assertEqual(RadioListen.objects.count(), 1)
        self.assertEqual(self.post('radio_dislike', {'disliked': True}, jazz.pk).status_code, 200)
        self.assertNotIn(str(jazz.pk), [item['id'] for item in self.post('radio_batch', {}).json()['tracks']])
        self.assertEqual(self.post('toggle_like', {'liked': True}, jazz.pk).status_code, 200)
        self.assertEqual(self.post('radio_batch', {}).json()['tracks'][0]['id'], str(jazz.pk))

    def test_audius_skips_restricted_tracks(self):
        row = {
            'id': 'abc', 'title': 'song', 'permalink': '/trio/song', 'duration': 40,
            'user': {'id': 'xyz', 'name': 'trio'}, 'access': {'stream': True}, 'is_available': True,
        }
        self.assertTrue(Audius().parse(row).usable)
        for restriction in ('is_unlisted', 'is_stream_gated', 'allowed_api_keys'):
            self.assertFalse(Audius().parse({**row, restriction: True}).usable)

    def test_import_keeps_five_distinct_tracks_for_new_artists(self):
        tracks = [self.item, *(replace(self.item, id=f'sequel{index}') for index in range(4))]
        solo = replace(self.item, id='solo', artist_id='solo-artist')
        candidates = [solo, self.item, *tracks]
        self.assertEqual(select_batch(candidates, 5, set()), tracks)
        self.assertEqual(select_batch(candidates, 4, set()), [])

    def test_search_activates_matched_tracks_and_keeps_saved_tracks_at_the_limit(self):
        self.sync()
        old = Track.objects.get(source_id=self.item.id)
        old.likes.add(self.listener)
        items = [replace(
            self.item, id=f'cold{index}', artist_id='cold', artist_name='Cold Trio',
            license='https://creativecommons.org/licenses/by/4.0/',
        ) for index in range(5)]
        with patch('pc_store.services.external_catalog.EXTERNAL_CATALOG_LIMIT', 5), patch.object(
            Jamendo, 'search', return_value=items
        ) as search, patch.dict(os.environ, {'JAMENDO_CLIENT_ID': 'test-catalog'}):
            self.assertEqual(self.post('external_search', {'query': 'Cold Trio'}).json()['status'], 'pending')
            self.assertEqual(self.post('external_search', {'query': ' cold   trio '}).json()['status'], 'pending')
            search.assert_not_called()
            call_command('run_jobs', once=True, stdout=StringIO())
            search.assert_called_once()
            self.assertEqual(self.post('external_search', {'query': 'Cold Trio'}).json()['status'], 'ready')
        self.assertEqual(Track.objects.filter(source_catalog_at__isnull=False).count(), 5)
        self.assertContains(self.client.get(reverse('home'), {'search': 'Cold Trio'}), 'Cold Trio')
        old.refresh_from_db()
        self.assertIsNone(old.source_catalog_at)
        self.assertTrue(old.likes.filter(pk=self.listener.pk).exists())
        self.assertTrue(old.audio_url)

    def test_jamendo_retries_an_empty_success(self):
        empty = {'headers': {'status': 'success'}, 'results': []}
        found = {**empty, 'results': [{'id': '42'}]}
        with patch.dict(os.environ, {'JAMENDO_CLIENT_ID': 'test-catalog'}), patch(
            'pc_store.services.external_catalog.get_json', side_effect=[empty, found]
        ) as fetch:
            self.assertEqual(Jamendo().rows(id='42'), found['results'])
        self.assertEqual(fetch.call_count, 2)

    def test_jamendo_rejects_partial_artist_metadata_without_caching_it(self):
        item = replace(self.item, license='https://creativecommons.org/licenses/by/4.0/')
        with patch.dict(os.environ, {'JAMENDO_CLIENT_ID': 'test-catalog'}):
            provider = Jamendo()
        with patch.object(provider, 'rows', return_value=[]):
            with self.assertRaises(CatalogError) as error:
                provider.curate([item])
        self.assertEqual(error.exception.kind, 'partial')
        self.assertFalse(provider.artist_track_ids)

    @override_settings(EXTERNAL_CATALOG_ENABLED=False)
    def test_external_catalog_can_be_paused_without_disabling_local_search(self):
        self.assertEqual(self.post('external_search', {'query': 'Published song'}).json(), {'status': 'skipped'})
        with self.assertRaises(CommandError):
            call_command('sync_catalog')
        results = self.client.get(reverse('home'), {'search': self.track.title})
        self.assertContains(results, self.track.title)
        self.assertNotContains(results, 'data-external-search=')

    def test_jamendo_resolves_complete_artist_groups_for_import_and_search(self):
        def row(index, artist):
            return {
                'id': str(index), 'name': 'Matched song' if index == 2 else f'Song {index}',
                'artist_id': artist, 'artist_name': f'Artist {artist}', 'duration': 180,
                'musicinfo': {'tags': {'genres': ['acoustic', 'jazz']}},
                'shareurl': f'https://www.jamendo.com/track/{index}',
                'audio': f'https://prod-1.storage.jamendo.com/audio/{index}.mp3',
                'license_ccurl': 'https://creativecommons.org/licenses/by/4.0/',
            }

        first = [row(i, '1') for i in range(1, 7)]
        second = [row(i, '2') for i in range(11, 17)]
        avatar = 'https://usercontent.jamendo.com/?type=artist&id=1&width=300'
        first[1]['waveform'] = '{"peaks": [25, 100]}'
        discographies = [
            {'id': '1', 'image': avatar, 'tracks': [{'id': item['id']} for item in first]},
            {'id': '2', 'tracks': [{'id': item['id']} for item in second]},
        ]

        def rows(*, method='tracks', **params):
            if method == 'artists/tracks':
                return [item for item in discographies if item['id'] in params['id'].split('+')]
            if 'id' in params:
                ids = params['id'].split('+')
                return [item for item in first + second if item['id'] in ids]
            if 'search' in params:
                return [first[1], second[0]]
            self.assertEqual(params['groupby'], 'artist_id')
            return [first[0], second[0]]

        with patch.dict(os.environ, {'JAMENDO_CLIENT_ID': 'test-catalog'}):
            provider = Jamendo()
        with patch.object(provider, 'rows', side_effect=rows):
            imported = select_batch(provider.tracks(10), 10, set())
            matched = select_batch(provider.search('Matched song'), 30, set())
        self.assertEqual(len(imported), 10)
        self.assertEqual({item.artist_id for item in imported}, {'1', '2'})
        self.assertEqual({item.artist_id for item in matched}, {'1'})
        self.assertEqual(matched[0].id, '2')
        self.assertEqual(matched[0].genre, 'jazz')
        self.assertEqual({item.avatar for item in matched}, {avatar})
        save_track('jamendo', matched[0], catalog_at=timezone.now())
        track = Track.objects.get(source_provider='jamendo', source_id='2')
        self.assertEqual(track.artist.avatar_url, avatar)
        self.assertEqual(track.waveform_peaks, [0.25, 1])
        self.assertContains(
            self.client.get(track.get_absolute_url()),
            '<script id="track-waveform-peaks" type="application/json">[0.25, 1.0]</script>',
            html=True,
        )
        results = self.client.get(reverse('home'), {'search': 'Matched song'})
        self.assertContains(results, 'Matched song')
        self.assertNotContains(results, 'track-source-tag')
        for invalid in ('[]', '{"peaks": [null, 25]}', '{"peaks": [NaN]}', '{'):
            self.assertEqual(provider.parse({**first[1], 'waveform': invalid}).waveform_peaks, [])

    def test_replacing_catalog_preserves_saved_audius_tracks(self):
        self.sync()
        previous = Track.objects.get(source_id='abc')
        previous.likes.add(self.listener)
        ListeningHistory.objects.create(user=self.listener, track=previous)
        playlist = Album.objects.create(owner=self.listener, title='Saved Audius tracks')
        set_album_tracks(playlist, [previous])
        new_tracks = [
            replace(
                self.item, id=str(index), artist_id='42', artist_name='Jamendo Trio',
                title=f'Jamendo track {index}', album_id='', album_title='', album_url='',
                source=f'https://www.jamendo.com/track/{index}',
                stream=f'https://prod-1.storage.jamendo.com/audio/{index}.mp3',
                license='https://creativecommons.org/licenses/by-nc/3.0/',
            )
            for index in range(5)
        ]
        api = SimpleNamespace(tracks=lambda limit: new_tracks)
        with patch('pc_store.management.commands.sync_catalog.PROVIDERS', {'jamendo': lambda: api}):
            call_command('sync_catalog', limit=10, replace_external=True, stdout=StringIO())
        previous.refresh_from_db()
        self.assertIsNone(previous.source_catalog_at)
        self.assertTrue(previous.likes.filter(pk=self.listener.pk).exists())
        self.assertTrue(ListeningHistory.objects.filter(user=self.listener, track=previous).exists())
        self.assertTrue(playlist.tracks.filter(pk=previous.pk).exists())
        self.assertContains(self.client.get(reverse('home'), {'search': 'Jamendo Trio'}), 'Jamendo track')
        self.assertNotContains(self.client.get(reverse('home'), {'search': 'New Trio'}), 'Blue train')
        offered = self.post('radio_batch', {'mode': 'genre', 'genre': 'jazz'}).json()['tracks']
        imported_ids = {str(pk) for pk in Track.objects.filter(source_provider='jamendo').values_list('pk', flat=True)}
        self.assertTrue(imported_ids <= {item['id'] for item in offered})
        self.assertNotIn(str(previous.pk), [item['id'] for item in offered])

    def test_curation_preserves_saved_tracks_while_removing_them_from_discovery(self):
        self.sync()
        track = Track.objects.get(source_id='abc')
        self.login()
        track.likes.add(self.listener)
        self.item.artist_listed = False
        self.sync(refresh_only=True)
        self.assertNotContains(self.client.get(reverse('home'), {'search': 'New Trio'}), 'Blue train')
        self.assertNotContains(self.client.get(reverse('release_list')), 'Blue nights')
        self.assertNotContains(self.client.get(reverse('artist_list')), 'New Trio')
        self.assertContains(self.client.get(reverse('profile')), 'Blue train')
        self.assertNotIn(str(track.pk), [item['id'] for item in self.post('radio_batch', {}).json()['tracks']])
        self.assertEqual(self.client.get(reverse('track_info', args=[track.pk])).status_code, 200)

    def test_player_details_use_public_releases_and_playable_related_tracks(self):
        self.track.lyrics = 'Example lyrics'
        self.track.save(update_fields=['lyrics'])
        release = self.make_album()
        related = self.make_track(title='Related rock track')
        draft = self.make_track(title='Private draft', moderation_status='draft')
        private = Album.objects.create(owner=self.listener, title='Private playlist')
        set_album_tracks(private, [self.track])
        info = self.client.get(reverse('track_info', args=[self.track.pk])).json()
        self.assertEqual(info['artist_url'], self.artist.get_absolute_url())
        self.assertEqual(info['release']['url'], release.get_absolute_url())
        self.assertEqual(info['lyrics'], 'Example lyrics')
        self.assertEqual([item['id'] for item in info['related']], [str(related.pk)])
        self.assertEqual(self.client.get(reverse('track_info', args=[draft.pk])).status_code, 404)
