from django.contrib.auth import get_user_model
from django.urls import reverse

from pc_store.models import Artist, RadioDislike, RadioMetric, Track

from .base import AppTestCase


class RadioBoundaryTests(AppTestCase):
    def test_direct_radio_inlines_first_screen_and_navigation_reuses_styles(self):
        url = reverse('radio_page')
        direct = self.client.get(url)
        navigation = self.client.get(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')

        self.assertContains(direct, '<style id="radio-first-paint">')
        self.assertContains(direct, 'class="surface-section radio-hero"')
        self.assertContains(direct, 'media="print"', count=4)
        self.assertContains(direct, 'font-display: swap;')
        self.assertContains(direct, 'data:font/woff2;base64,')
        self.assertContains(direct, '<noscript>')
        self.assertNotContains(direct, 'id="startup-loading"')
        self.assertContains(navigation, 'css/critical/radio-shell.css')
        self.assertNotContains(navigation, 'id="radio-first-paint"')
        self.assertNotContains(navigation, 'media="print"')
        self.assertIn('X-Requested-With', direct.headers['Vary'])

    def test_shell_navigation_keeps_page_metadata_and_omits_persistent_controls(self):
        url = reverse('radio_page')
        direct = self.client.get(url)
        shell = self.client.get(
            url, HTTP_X_REQUESTED_WITH='XMLHttpRequest', HTTP_X_SOUNDMESS_NAVIGATION='shell',
        )

        for marker in ('id="app-shell"', 'id="workspace"', '<title>', 'name="csrf-token"', 'rel="icon"'):
            self.assertContains(shell, marker)
        for marker in ('id="player-bar"', 'id="radio-lights"', 'id="page-dialog"'):
            self.assertContains(direct, marker)
            self.assertNotContains(shell, marker)
        self.assertIn('X-SoundMess-Navigation', direct.headers['Vary'])
        self.assertIn('X-SoundMess-Navigation', shell.headers['Vary'])

    def make_pool(self, size):
        Track.objects.all().delete()
        artists = [
            Artist.objects.create(
                user=get_user_model().objects.create_user(username=f'radio-artist-{index}-{size}'),
                moderation_status='approved',
            )
            for index in range(2)
        ]
        return [self.make_track(artist=artists[index % 2], plays_count=index) for index in range(size)]

    def batch(self, **data):
        response = self.client.post(reverse('radio_batch'), data, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_catalog_sizes_and_adjacent_artists_between_batches(self):
        for size in (0, 1, 8, 16):
            with self.subTest(size=size):
                pool = self.make_pool(size)
                artists = {str(track.pk): track.artist_id for track in pool}
                first = self.batch()
                self.assertEqual(len(first['tracks']), min(size, 8))
                if not first['tracks']:
                    continue
                ids = [track['id'] for track in first['tracks']]
                second = self.batch(exclude=[ids[-1]], recent=ids, last_artist=artists[ids[-1]])
                self.assertEqual(len({track['id'] for track in second['tracks']}), len(second['tracks']))
                self.assertNotIn(ids[-1], {track['id'] for track in second['tracks']})
                if size == 16:
                    more = [track['id'] for track in second['tracks']]
                    self.assertEqual(len(set(ids + more)), 16)
                    self.assertNotEqual(artists[ids[-1]], artists[more[0]])
                    self.assertFalse(second['recycled'])
                elif size == 8:
                    self.assertTrue(second['recycled'])

    def test_short_catalog_never_relaxes_manual_failed_hidden_or_disliked_tracks(self):
        pool = self.make_pool(8)
        self.login()
        manual, failed, current, hidden, disliked, remaining, *other = pool
        Track.objects.filter(pk=hidden.pk).update(artist_hidden=True)
        RadioDislike.objects.create(user=self.listener, track=disliked)
        sample = self.batch(
            exclude=[track.pk for track in (manual, failed, current, *other)],
            recent=[track.pk for track in pool],
        )
        self.assertEqual([track['id'] for track in sample['tracks']], [str(remaining.pk)])
        self.assertTrue(sample['recycled'])

    def test_guest_issuance_and_playback_attempts_are_measured_separately(self):
        first = self.batch(session='a' * 32, batch_number=1)
        self.assertEqual(self.batch(session='a' * 32, batch_number=1)['delivery'], first['delivery'])
        issue = RadioMetric.objects.get(kind='batch')
        self.assertEqual(issue.payload['tracks'], [{'id': self.track.pk, 'provider': 'local', 'position': 1}])
        self.assertEqual(issue.payload['rank'], 4)
        self.assertNotIn('user', issue.payload)
        payload = {'delivery': first['delivery'], 'attempt': 'b' * 32, 'track': self.track.pk}
        for event in ('started', 'completed'):
            data = {**payload, 'event': event, 'delay_ms': 200}
            for expected in (True, False):
                result = self.client.post(reverse('radio_metric'), data, content_type='application/json')
                self.assertEqual(result.json(), {'recorded': expected})
        self.assertEqual(RadioMetric.objects.count(), 3)
        self.assertEqual(RadioMetric.objects.get(kind='started').payload['delay_ms'], 200)
