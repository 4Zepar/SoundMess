from django.contrib.auth import get_user_model
from django.urls import reverse

from pc_store.models import Artist, Follow, RadioDislike, RadioListen, RadioPreferences, Track
from pc_store.services.radio import catalog_features, taste_for
from .base import AppTestCase, cover_upload


class RadioRankingTests(AppTestCase):
    def artist_named(self, name):
        user = get_user_model().objects.create_user(username=name)
        return Artist.objects.create(user=user, moderation_status='approved')

    def batch(self, **params):
        response = self.client.post(reverse('radio_batch'), params, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['tracks']

    def ids(self, **params):
        return [int(track['id']) for track in self.batch(**params)]

    def test_guest_sessions_vary_but_retries_are_stable(self):
        for i in range(12):
            self.make_track(artist=self.artist_named(f'artist-{i}'), genre=('rock', 'jazz', 'pop')[i % 3])
        first = self.ids(session='a' * 32)
        self.assertEqual(first, self.ids(session='a' * 32))
        self.assertNotEqual(first, self.ids(session='b' * 32))
        self.assertEqual(Track.objects.filter(pk__in=first).order_by().values('genre').distinct().count(), 3)

    def test_explicit_follow_like_and_dislike_are_live_and_user_specific(self):
        other = self.make_track(artist=self.artist_named('other'), genre='jazz', plays_count=10)
        self.login()
        self.assertEqual(self.ids()[0], other.pk)
        follow = Follow.objects.create(follower=self.listener, artist=self.artist)
        self.assertEqual(self.ids()[0], self.track.pk)
        follow.delete()
        self.track.likes.add(self.listener)
        self.assertEqual(self.ids()[0], self.track.pk)
        self.track.likes.remove(self.listener)
        RadioDislike.objects.create(user=self.listener, track=other)
        self.assertEqual(self.ids(), [self.track.pk])
        self.login(self.artist_user)
        self.assertEqual(self.ids()[0], other.pk)

    def test_latest_listen_replaces_skip_and_recent_like_on_old_track_counts(self):
        for result in ('skipped', 'completed'):
            RadioListen.objects.create(user=self.listener, track=self.track, token=result, result=result)
            taste = taste_for(self.listener)[0]
            self.assertEqual(taste['genre', 'rock'] > 0, result == 'completed')
        newest = [Track(artist=self.artist, title=f'Track {n}', moderation_status='approved', genre='pop')
                  for n in range(80)]
        Track.objects.bulk_create(newest)
        self.listener.liked_tracks.add(*newest)
        self.listener.liked_tracks.add(self.track)
        self.assertGreater(taste_for(self.listener)[0]['genre', 'rock'], 5)

    def test_track_station_prioritizes_seed_over_unrelated_popular_favorite(self):
        self.login()
        RadioPreferences.objects.create(user=self.listener, genres=['jazz'])
        favorite = self.make_track(artist=self.artist_named('favorite'), genre='jazz', plays_count=100000)
        favorite.likes.add(self.listener)
        match = self.make_track(artist=self.artist_named('match'), genre='rock')
        self.assertEqual(self.ids()[0], favorite.pk)
        self.assertEqual(self.ids(mode='track', seed=self.track.pk)[0], match.pk)

    def test_discovery_slots_respect_position_and_skip_followed_artists(self):
        self.login()
        for i in range(6):
            followed = self.artist_named(f'followed-{i}')
            Follow.objects.create(follower=self.listener, artist=followed)
            self.make_track(artist=followed)
            self.make_track(artist=self.artist_named(f'new-{i}'))
        known = set(self.listener.artist_follows.values_list('artist_id', flat=True))
        for discovery, interval in [(False, 3), (True, 2)]:
            tracks = self.batch(discovery=discovery, position=1)
            for position, row in enumerate(tracks, 2):
                if position % interval == 0:
                    self.assertNotIn(row['artist_id'], known)

    def test_generic_voice_tags_do_not_define_an_artist_station(self):
        Track.objects.filter(pk=self.track.pk).update(tags=['voice', 'vocal', 'acoustic', 'shoegaze'])
        self.make_track(artist=self.artist_named('unrelated'), genre='pop', tags=['voice', 'vocal', 'acoustic'])
        match = self.make_track(artist=self.artist_named('neighbor'), genre='indie', tags=['shoegaze'])
        params = dict(mode='artist', seed=self.artist.pk, exclude=[self.track.pk])
        self.assertEqual(self.ids(**params), [match.pk])
        Track.objects.filter(pk=match.pk).update(tags=['voice'])
        self.assertEqual(self.ids(**params), [])
        Track.objects.filter(pk=match.pk).update(genre='rock')
        self.assertEqual(self.ids(**params), [match.pk])
        Track.objects.filter(pk=match.pk).update(moderation_status='hidden')
        self.assertEqual(self.ids(**params), [])

    def test_normalized_genre_and_mood_only_contribute_once(self):
        keys = catalog_features(1, 'jazz', '["jazz","happy","swing","swing"]', 'happy', 'fast')
        self.assertEqual(keys, (('artist', 1), ('genre', 'jazz'), ('mood', 'happy'),
                                ('tempo', 'fast'), ('tag', 'swing')))

    def test_recent_artist_penalty_crosses_batches_without_relaxing_exclusions(self):
        repeated = self.make_track(plays_count=100)
        alternative = self.make_track(artist=self.artist_named('alternative'))
        self.assertEqual(self.ids()[0], repeated.pk)
        self.assertEqual(self.ids(exclude=[self.track.pk], recent=[self.track.pk]), [alternative.pk, repeated.pk])

    def test_cards_keep_release_cover_when_track_has_no_image(self):
        album = self.make_album(cover=cover_upload())
        self.make_track(cover=cover_upload('own.png'))
        cards = {int(row['id']): row for row in self.batch()}
        self.assertEqual(cards[self.track.pk]['cover'], album.cover_url)
