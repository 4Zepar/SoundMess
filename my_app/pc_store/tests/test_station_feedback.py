from django.contrib.auth import get_user_model
from django.urls import reverse

from pc_store.models import Artist, RadioDislike, RadioListen, RadioStationFeedback

from .base import AppTestCase


class StationFeedbackTests(AppTestCase):
    def post_feedback(self, station, action='not_for_station', enabled=True, track=None):
        url = reverse('radio_station_feedback', args=[(track or self.track).pk])
        return self.client.post(url, {**station, 'action': action, 'enabled': enabled}, content_type='application/json')

    def batch(self, station, **extra):
        response = self.client.post(reverse('radio_batch'), {**station, **extra}, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def track_ids(self, station):
        return {track['id'] for track in self.batch(station)['tracks']}

    def other_artist(self):
        return Artist.objects.create(
            user=get_user_model().objects.create_user(username='second-artist'), moderation_status='approved',
        )

    def test_track_feedback_is_reversible_and_separate_for_each_station_and_listener(self):
        other = self.other_artist()
        first_seed = self.make_track()
        second_seed = self.make_track(artist=other)
        first_album = self.make_album()
        second_album = self.make_album(tracks=[second_seed])
        stations = [
            {'mode': 'personal'}, {'mode': 'genre', 'genre': 'rock'},
            {'mode': 'track', 'seed': first_seed.pk}, {'mode': 'track', 'seed': second_seed.pk},
            {'mode': 'artist', 'seed': self.artist.pk}, {'mode': 'artist', 'seed': other.pk},
            {'mode': 'album', 'seed': first_album.pk}, {'mode': 'album', 'seed': second_album.pk},
        ]
        self.login()
        self.track.likes.add(self.listener)
        track_id = str(self.track.pk)
        for index, station in enumerate(stations):
            with self.subTest(station=station):
                for _ in range(2):
                    self.assertEqual(self.post_feedback(station).json(), {'enabled': True})
                self.assertEqual(RadioStationFeedback.objects.count(), 1)
                self.assertNotIn(track_id, self.track_ids(station))
                self.assertIn(track_id, self.track_ids(stations[(index + 1) % len(stations)]))
                self.login(self.artist_user)
                self.assertIn(track_id, self.track_ids(station))
                self.login()
                for _ in range(2):
                    self.assertEqual(self.post_feedback(station, enabled=False).json(), {'enabled': False})
                self.assertIn(track_id, self.track_ids(station))
        self.assertTrue(self.track.likes.filter(pk=self.listener.pk).exists())
        self.assertFalse(RadioDislike.objects.exists())
        self.assertFalse(RadioListen.objects.exists())

    def test_reduced_artist_gets_fewer_slots_and_remains_playable_when_alternatives_run_out(self):
        other = self.other_artist()
        for _ in range(9):
            self.make_track(plays_count=100)
        alternatives = [self.make_track(artist=other) for _ in range(10)]
        self.login()
        self.track.likes.add(self.listener)
        station = {'mode': 'genre', 'genre': 'rock'}
        self.assertEqual(self.post_feedback(station, 'less_artist').status_code, 200)
        for discovery in (False, True):
            sample = self.batch(station, discovery=discovery)
            self.assertEqual(sample['feedback']['less_artists'], [self.artist.pk])
            positions = [i for i, track in enumerate(sample['tracks'], 1) if track['artist_id'] == self.artist.pk]
            self.assertEqual(positions, [4, 8])
        fallback = self.batch(station, exclude=[track.pk for track in alternatives])
        self.assertEqual({track['artist_id'] for track in fallback['tracks']}, {self.artist.pk})
        self.assertEqual(self.batch({'mode': 'genre', 'genre': 'pop'})['feedback']['less_artists'], [])
        ordinary = self.batch({'mode': 'personal'})
        self.assertGreater(sum(track['artist_id'] == self.artist.pk for track in ordinary['tracks']), 2)
        self.post_feedback(station, 'less_artist', enabled=False, track=self.make_track())
        self.assertEqual(self.batch(station)['feedback']['less_artists'], [])
        self.assertTrue(self.track.likes.filter(pk=self.listener.pk).exists())

    def test_heard_alternatives_can_repeat_before_a_reduced_artist_dominates_subsequent_batches(self):
        other = self.other_artist()
        alternatives = [self.make_track(artist=other) for _ in range(10)]
        for _ in range(9):
            self.make_track(plays_count=200)
        self.login()
        station = {'mode': 'personal'}
        self.post_feedback(station, 'less_artist')
        recent = [track.pk for track in alternatives]
        for position in range(0, 32, 8):
            result = self.batch(station, position=position, recent=recent)
            self.assertEqual(len(result['tracks']), 8)
            self.assertLessEqual(sum(track['artist_id'] == self.artist.pk for track in result['tracks']), 2)
            self.assertTrue(result['recycled'])
            recent = (recent + [int(track['id']) for track in result['tracks']])[-35:]

    def test_station_seed_exclusion_survives_a_restart(self):
        self.login()
        seed = {'mode': 'track', 'seed': self.track.pk}
        self.assertEqual(self.post_feedback(seed).status_code, 200)
        batch = self.batch(seed, session='f' * 32)
        self.assertTrue(batch['feedback']['seed_excluded'])
        self.assertEqual(batch['tracks'], [])
        self.assertIn(str(self.track.pk), self.track_ids({'mode': 'personal'}))
        self.post_feedback(seed, enabled=False)
        self.assertFalse(self.batch(seed)['feedback']['seed_excluded'])

    def test_feedback_requires_authentication_valid_station_and_visible_tracks(self):
        self.assertEqual(self.post_feedback({'mode': 'personal'}).status_code, 401)
        self.login()
        hidden = self.make_track(artist_hidden=True)
        private_album = self.make_album(is_public=False, owner=self.artist_user)
        for station, expected in [
            ({}, 400), ({'mode': 'unknown'}, 400), ({'mode': 'genre', 'genre': 'unknown'}, 400),
            ({'mode': 'track'}, 400), ({'mode': 'track', 'seed': hidden.pk}, 404),
            ({'mode': 'album', 'seed': private_album.pk}, 404),
        ]:
            with self.subTest(station=station):
                self.assertEqual(self.post_feedback(station).status_code, expected)
        personal = {'mode': 'personal'}
        self.assertEqual(self.post_feedback(personal, action='other').status_code, 400)
        self.assertEqual(self.post_feedback(personal, enabled='true').status_code, 400)
        self.assertEqual(self.post_feedback(personal, track=hidden).status_code, 404)
        self.assertFalse(RadioStationFeedback.objects.exists())
