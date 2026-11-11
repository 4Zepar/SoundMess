from django.urls import reverse
from django.utils import timezone

from pc_store.models import Album, AlbumTrack, Follow, Track
from .base import AppTestCase


class ListBatchTests(AppTestCase):
    def test_track_batch_is_filtered_and_renders_only_the_requested_rows(self):
        tracks = Track.objects.bulk_create([
            Track(
                artist=self.artist, title=f'Batch song {index:02d}', genre='rock',
                audio_file=self.track.audio_file.name, moderation_status='approved', published_at=timezone.now(),
            )
            for index in range(50)
        ])
        url = reverse('home')
        filters = {'search': 'Batch song', 'genre': 'rock'}
        first = self.client.get(url, filters)
        self.assertContains(first, 'data-list-items="results"')
        self.assertEqual(len(first.context['tracks']), 24)

        second = self.client.get(url, {**filters, 'page': 2, '_list': 'results'})
        self.assertNotContains(second, 'id="app-shell"')
        self.assertEqual(len(second.context['tracks']), 24)
        self.assertEqual([track.pk for track in second.context['tracks']], [track.pk for track in tracks[2:26]][::-1])
        self.assertContains(second, 'search=Batch+song&amp;genre=rock&amp;page=3')
        self.assertNotContains(second, '_list=')
        self.assertEqual(self.client.get(url, {'_list': 'unrelated'}).status_code, 404)

    def test_feed_batches_mix_tracks_and_releases_and_end_after_the_last_result(self):
        self.login()
        Follow.objects.create(follower=self.listener, artist=self.artist)
        albums = Album.objects.bulk_create([
            Album(
                owner=self.artist_user, title=f'Batch release {index:02d}', is_public=True,
                moderation_status='approved', published_at=timezone.now(),
            )
            for index in range(21)
        ])
        album_track = self.make_track(title='Included in releases')
        AlbumTrack.objects.bulk_create([AlbumTrack(album=album, track=album_track, position=0) for album in albums])
        url = reverse('feed')
        first = self.client.get(url)
        self.assertEqual([entry['item'].pk for entry in first.context['entries']], [album.pk for album in albums[1:]][::-1])
        second = self.client.get(url, {'page': 2, '_list': 'results'})
        self.assertEqual(
            [(entry['kind'], entry['item'].pk) for entry in second.context['entries']],
            [('album', albums[0].pk), ('track', self.track.pk)],
        )
        self.assertNotContains(second, 'data-load-more=')
        self.assertNotContains(second, 'id="app-shell"')
