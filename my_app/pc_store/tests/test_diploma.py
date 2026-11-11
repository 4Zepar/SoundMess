from dataclasses import replace
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.urls import reverse

from pc_store.models import Album, Artist, CatalogSync, ListeningHistory, RadioListen, Track
from pc_store.services.albums import set_album_tracks
from pc_store.services.external_catalog import Audius, CatalogTrack, select_batch

from .base import AppTestCase


class DiplomaTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.item = CatalogTrack(
            'abc', 'Blue train', 'artist42', 'New Trio', 'https://audius.co/trio/blue-train',
            'https://api.audius.co/v1/tracks/abc/stream', album_id='release42', album_title='Blue nights',
            album_url='https://audius.co/trio/album/blue-nights', genre='jazz', duration=180,
        )

    def sync(self, *, available=True, refresh_only=False):
        others = [replace(self.item, id=f'side{index}', title='Side tune', genre='electronic') for index in range(4)]
        tracks = [self.item, *others]
        api = SimpleNamespace(
            tracks=lambda limit: tracks, lookup=lambda ids: tracks if available else others,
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
        self.assertContains(self.client.get(track.get_absolute_url()), 'Оригинал на Audius')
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
        items = [replace(self.item, id=f'cold{index}', artist_id='cold', artist_name='Cold Trio') for index in range(5)]
        with patch('pc_store.services.external_catalog.EXTERNAL_CATALOG_LIMIT', 5), patch.object(
            Audius, 'search', return_value=items
        ):
            self.assertEqual(self.post('external_search', {'query': 'Cold Trio'}).json()['status'], 'ready')
        self.assertEqual(Track.objects.filter(source_catalog_at__isnull=False).count(), 5)
        self.assertContains(self.client.get(reverse('home'), {'search': 'Cold Trio'}), 'Cold Trio')
        old.refresh_from_db()
        self.assertIsNone(old.source_catalog_at)
        self.assertTrue(old.likes.filter(pk=self.listener.pk).exists())
        self.assertTrue(old.audio_url)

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
