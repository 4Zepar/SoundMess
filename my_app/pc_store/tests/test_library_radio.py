import json

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.urls import reverse

from pc_store.models import Artist, Follow, LibraryPin
from .base import AppTestCase


class LibraryRadioTests(AppTestCase):
    def post(self, name, payload, *args):
        return self.client.post(reverse(name, args=args), payload, content_type='application/json')

    def artist_named(self, name):
        user = get_user_model().objects.create_user(username=name)
        return Artist.objects.create(user=user, moderation_status='approved')

    def test_station_uses_artist_and_album_music_and_ignores_unrelated_tracks(self):
        self.track.tags = ['dream-pop']
        self.track.save(update_fields=['tags'])
        album = self.make_album()
        neighbor = self.artist_named('neighbor')
        match = self.make_track(artist=neighbor, genre='indie', tags=['dream-pop'])
        self.make_track(artist=self.artist_named('unrelated'), genre='jazz', plays_count=1000000)
        self.make_track(artist=neighbor, genre='rock', artist_hidden=True)
        for mode, seed in [('artist', self.artist.pk), ('album', album.pk)]:
            with self.subTest(mode=mode):
                response = self.post('radio_batch', {'mode': mode, 'seed': seed, 'exclude': [self.track.pk]})
                self.assertEqual(response.status_code, 200)
                self.assertEqual([row['id'] for row in response.json()['tracks']], [str(match.pk)])
                self.assertEqual(response.json()['tracks'][0]['artist_url'], neighbor.get_absolute_url())
        self.login()
        Follow.objects.create(follower=self.listener, artist=self.artist)
        page = self.client.get(reverse('radio_page'))
        self.assertContains(page, f'data-radio-seed="{self.artist.pk}"')
        self.assertNotContains(page, f'data-radio-seed="{neighbor.pk}"')
        artist_page = self.client.get(self.artist.get_absolute_url())
        self.assertEqual(artist_page.context['similar_artists'], [neighbor])

    def test_private_and_empty_playlist_stations(self):
        playlist = self.make_album(owner=self.listener, is_public=False)
        empty = self.make_album(owner=self.listener, is_public=False, tracks=[])
        payload = {'mode': 'album', 'seed': playlist.pk}
        self.assertEqual(self.post('radio_batch', payload).status_code, 404)
        self.login(self.artist_user)
        self.assertEqual(self.post('radio_batch', payload).status_code, 404)
        self.login()
        self.assertEqual(self.post('radio_batch', payload).status_code, 200)
        self.assertEqual(self.post('radio_batch', {**payload, 'seed': empty.pk}).status_code, 400)

    def test_pins_are_private_idempotent_and_follow_visibility(self):
        album = self.make_album()
        self.assertEqual(self.post('pin_item', {'pinned': True}, 'track', self.track.pk).status_code, 401)
        self.login()
        for kind, item in [('track', self.track), ('album', album)]:
            for _ in range(2):
                response = self.post('pin_item', {'pinned': True}, kind, item.pk)
                self.assertEqual(response.status_code, 200)
                self.assertIn(f'data-pinned-item="{kind}-{item.pk}"', response.json()['html'])
        self.assertEqual(LibraryPin.objects.filter(user=self.listener).count(), 2)
        self.assertContains(self.client.get(reverse('home')), f'data-pinned-item="track-{self.track.pk}"')
        self.login(self.artist_user)
        self.assertNotContains(self.client.get(reverse('home')), 'data-pinned-item=')
        private = self.make_album(owner=self.listener, is_public=False)
        self.assertEqual(self.post('pin_item', {'pinned': True}, 'album', private.pk).status_code, 404)
        self.login()
        self.track.artist_hidden = True
        self.track.save(update_fields=['artist_hidden'])
        self.assertNotContains(self.client.get(reverse('home')), f'data-pinned-item="track-{self.track.pk}"')
        for _ in range(2):
            self.assertEqual(self.post('pin_item', {'pinned': False}, 'track', self.track.pk).status_code, 200)
        album.delete()
        self.assertFalse(LibraryPin.objects.exists())

    def test_reorder_pins_preserves_other_items_and_belongs_to_account(self):
        self.login()
        album = self.make_album()
        second = self.make_track()
        for kind, item in [('track', self.track), ('album', album), ('track', second)]:
            self.post('pin_item', {'pinned': True}, kind, item.pk)
        newest, middle, first = self.listener.library_pins.all()
        data = {'pin': first.pk, 'anchor': middle.pk, 'side': 'before'}
        for _ in range(2):
            self.assertEqual(self.post('reorder_pin', data).status_code, 200)
            self.assertEqual(list(self.listener.library_pins.all()), [newest, first, middle])
        self.login(self.artist_user)
        foreign = LibraryPin.objects.create(user=self.artist_user, album=album)
        self.assertEqual(self.post('reorder_pin', {**data, 'pin': foreign.pk}).status_code, 404)
        self.login()
        self.assertEqual(self.post('reorder_pin', {**data, 'anchor': foreign.pk}).status_code, 404)
        self.assertEqual(self.post('reorder_pin', {**data, 'side': 'unknown'}).status_code, 400)
        self.assertEqual(list(self.listener.library_pins.all()), [newest, first, middle])

    def test_cover_queue_respects_private_access_order_and_hidden_tracks(self):
        second = self.make_track()
        hidden = self.make_track(artist_hidden=True)
        playlist = self.make_album(owner=self.listener, is_public=False, tracks=[second, hidden, self.track])
        url = reverse('album_queue', args=[playlist.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.login()
        self.assertEqual([track['id'] for track in self.client.get(url).json()['tracks']], [str(second.pk), str(self.track.pk)])
        release = self.make_album(artwork_url='https://example.org/release.jpg')
        media = {'kind': 'album', 'id': release.pk, 'title': release.title, 'artist': release.artist_name,
                 'cover': release.cover_url, 'detail': release.get_absolute_url()}
        for saved in [True, True, False]:
            result = self.post('add_album_to_favorites', {'saved': saved}, release.pk)
            notice = result.json()
            self.assertEqual((notice['saved'], notice['count'], notice['media']), (saved, int(saved), media))
            form = self.client.post(reverse('add_album_to_favorites', args=[release.pk]), {'saved': str(saved).lower()}, follow=True)
            message = list(get_messages(form.wsgi_request))[-1]
            self.assertEqual(str(message), notice['message'])
            self.assertEqual(json.loads(message.extra_tags.removeprefix('media:')), media)

    def test_similar_directory_and_profile_only_moderation_link(self):
        for index in range(8):
            self.make_track(artist=self.artist_named(f'similar{index}'))
        page = self.client.get(reverse('artist_similar', args=[self.artist.pk]))
        self.assertEqual(len(page.context['similar_artists']), 8)
        self.assertNotIn(self.artist, page.context['similar_artists'])
        self.assertEqual(len(self.client.get(self.artist.get_absolute_url()).context['similar_artists']), 6)
        moderation = 'href="' + reverse('moderation_dashboard') + '"'
        self.login(self.administrator)
        self.assertNotContains(self.client.get(reverse('home')), moderation)
        self.assertContains(self.client.get(reverse('profile_menu')), moderation, count=1)
        self.login()
        self.assertNotContains(self.client.get(reverse('profile_menu')), moderation)

    def test_related_tracks_include_other_artists_and_keep_original_in_footer(self):
        self.track.source_provider = 'jamendo'
        self.track.source_id = 'original'
        self.track.source_url = 'https://www.jamendo.com/track/12345'
        self.track.stream_url = 'https://example.org/song.mp3'
        self.track.save()
        for _ in range(7):
            self.make_track(artist=self.artist)
        artist = self.artist_named('another')
        match = self.make_track(artist=artist)
        album = self.make_album(owner=artist.user, tracks=[match], artwork_url='https://example.org/artwork.jpg')
        related = self.client.get(reverse('track_info', args=[self.track.pk])).json()['related']
        self.assertEqual(next(item for item in related if item['id'] == str(match.pk))['cover'], album.artwork_url)
        html = self.client.get(self.track.get_absolute_url()).content.decode()
        before, footer = html.split('<footer class="site-footer">', 1)
        self.assertNotIn(self.track.source_url, before)
        self.assertIn(self.track.source_url, footer.partition('</footer>')[0])
