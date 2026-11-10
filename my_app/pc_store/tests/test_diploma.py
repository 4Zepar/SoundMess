from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.urls import reverse

from pc_store.models import Album, Artist, CatalogSync, ListeningHistory, RadioListen, Track
from pc_store.services.albums import set_album_tracks
from pc_store.services.external_catalog import Audius, CatalogTrack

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
        api = SimpleNamespace(
            tracks=lambda limit: [self.item], lookup=lambda ids: [self.item] if available else [],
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
        self.assertEqual(self.post('radio_batch', {}).json()['tracks'][0]['id'], str(self.track.pk))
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
