from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from pc_store.models import BackgroundJob, PlaybackFailure, Track
from pc_store.services.external_catalog import Audius, CatalogError, CatalogTrack, Jamendo, import_batch
from pc_store.services.jobs import prune_jobs, run_next
from pc_store.services.playback_rechecks import CHECK_COOLDOWN, FAILURE_WINDOW, RECOVERY_INTERVAL, RETRY_DELAYS, report_failure


class PlaybackRecheckTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.item = CatalogTrack(
            'song42', 'Late train', 'artist17', 'Trio', 'https://audius.co/trio/late-train',
            'https://api.audius.co/v1/tracks/song42/stream', genre='jazz', duration=160,
        )
        import_batch('audius', [cls.item, *(replace(cls.item, id=f'side{i}') for i in range(5))])
        cls.track = Track.objects.get(source_id=cls.item.id)
        cls.key = f'recheck:{cls.track.pk}'

    def report(self, address='192.0.2.1', *, track=None, reason='network', **extra):
        url = reverse('playback_failure', args=[(track or self.track).pk])
        return self.client.post(url, {'reason': reason, **extra}, content_type='application/json', REMOTE_ADDR=address)

    def queue(self):
        self.assertEqual(self.report().status_code, 202)
        self.assertEqual(self.report('192.0.2.2', reason='decode').status_code, 202)
        return BackgroundJob.objects.get(pk=self.key)

    def make_due(self):
        BackgroundJob.objects.filter(pk=self.key).update(due_at=timezone.now() - timedelta(seconds=1))

    def radio_ids(self):
        response = self.client.post(reverse('radio_batch'), {}, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        return {item['id'] for item in response.json()['tracks']}

    def test_accounts_count_once_across_addresses_and_pending_probes_are_deduplicated(self):
        user = get_user_model().objects.create_user(username='listener-a')
        other = get_user_model().objects.create_user(username='listener-b')
        self.client.force_login(user)
        with patch.object(Audius, 'lookup') as lookup:
            self.assertEqual(self.report().json(), {'status': 'accepted'})
            self.report('192.0.2.2', reason='unsupported')
            signal = PlaybackFailure.objects.get()
            self.assertRegex(signal.listener_key, r'^[0-9a-f]{64}$')
            self.assertEqual(signal.reason, 'unsupported')
            self.assertFalse(BackgroundJob.objects.filter(pk=self.key).exists())
            self.client.force_login(other)
            self.assertEqual(self.report().status_code, 202)
            self.client.logout()
            self.assertEqual(self.report().status_code, 202)
            lookup.assert_not_called()
        job = BackgroundJob.objects.get(kind='recheck')
        self.assertEqual((job.state, job.payload), ('pending', {'track': self.track.pk}))
        self.assertFalse(PlaybackFailure.objects.exists())
        self.assertIn(str(self.track.pk), self.radio_ids())

    def test_guest_keys_and_votes_are_scoped_to_one_track_and_one_day(self):
        other = Track.objects.get(source_id='side0')
        self.report()
        self.report(track=other)
        self.assertEqual(PlaybackFailure.objects.values('listener_key').distinct().count(), 2)
        expired = timezone.now() - FAILURE_WINDOW - timedelta(seconds=1)
        PlaybackFailure.objects.update(reported_at=expired)
        self.report('192.0.2.2')
        self.report('192.0.2.2', reason='decode')
        self.assertFalse(BackgroundJob.objects.filter(kind='recheck').exists())
        prune_jobs()
        remaining = PlaybackFailure.objects.get()
        self.assertEqual((remaining.track_id, remaining.reason), (self.track.pk, 'decode'))
        self.assertEqual(self.report('192.0.2.3').status_code, 202)
        self.assertTrue(BackgroundJob.objects.filter(pk=self.key, state='pending').exists())

    def test_only_public_external_tracks_and_known_media_errors_are_accepted(self):
        url = reverse('playback_failure', args=[self.track.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        csrf = Client(enforce_csrf_checks=True)
        self.assertEqual(csrf.post(url, {'reason': 'network'}, content_type='application/json').status_code, 403)
        for value in ('aborted', 'https://untrusted.example/', [], 0):
            with self.subTest(value=value):
                self.assertEqual(self.report(reason=value).status_code, 400)
        self.assertEqual(self.report(url='https://untrusted.example/').status_code, 400)
        local = Track.objects.create(title='Local', artist=self.track.artist, audio_file='music/local.mp3',
                                     moderation_status='approved')
        self.assertEqual(self.report(track=local).status_code, 404)
        Track.objects.filter(pk=self.track.pk).update(artist_hidden=True)
        self.assertEqual(self.report().status_code, 404)
        self.assertFalse(PlaybackFailure.objects.exists())
        self.assertFalse(BackgroundJob.objects.filter(kind='recheck').exists())

    def test_limit_is_enforced_before_collecting_votes(self):
        with patch('pc_store.http.consume', return_value=False):
            response = self.report()
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response['Retry-After'], '60')
        self.assertFalse(PlaybackFailure.objects.exists())

    def test_check_precedes_other_jobs_and_refreshes_metadata_and_stream(self):
        now = timezone.now()
        for kind in ('waveform', 'catalog'):
            BackgroundJob.objects.create(pk=kind, kind=kind, due_at=now - timedelta(hours=1))
        job = self.queue()
        updated = replace(self.item, title='New title', stream='https://provider.example/current.mp3', duration=183)
        with patch.object(Audius, 'lookup', return_value=[updated]) as lookup:
            self.assertTrue(run_next())
            lookup.assert_called_once_with([self.item.id])
        job.refresh_from_db()
        self.track.refresh_from_db()
        self.assertEqual(job.state, 'ready')
        self.assertEqual(BackgroundJob.objects.filter(pk__in=['waveform', 'catalog'], state='pending').count(), 2)
        self.assertEqual((self.track.title, self.track.stream_url, self.track.duration_seconds),
                         (updated.title, updated.stream, updated.duration))
        self.assertRedirects(self.client.get(self.track.audio_url), updated.stream, fetch_redirect_response=False)
        self.assertGreaterEqual(job.due_at, now + CHECK_COOLDOWN)
        self.queue()
        queued = BackgroundJob.objects.get(pk=self.key)
        self.assertEqual((queued.state, queued.due_at), ('pending', job.due_at))

    def test_missing_partial_and_network_responses_retry_without_changing_the_record(self):
        self.queue()
        responses = [CatalogError('timeout', kind='timeout'), [], [replace(self.item, stream='')],
                     [replace(self.item, id='different', removed=True)], CatalogError('rate limit', status=429)]
        for attempt, response in enumerate(responses):
            with self.subTest(attempt=attempt):
                self.make_due()
                now = timezone.now()
                options = {'side_effect': response} if isinstance(response, Exception) else {'return_value': response}
                with patch.object(Audius, 'lookup', **options), patch.object(Audius, 'confirm_removed', return_value=False):
                    self.assertTrue(run_next())
                self.track.refresh_from_db()
                job = BackgroundJob.objects.get(pk=self.key)
                self.assertEqual((self.track.source_available, self.track.stream_url), (True, self.item.stream))
                self.assertEqual((job.state, job.payload['track']), ('pending', self.track.pk))
                self.assertGreaterEqual(job.due_at, now + RETRY_DELAYS[attempt])
        self.assertIn(str(self.track.pk), self.radio_ids())

    def test_jamendo_replaces_a_stale_stream_with_the_current_licensed_url(self):
        row = {
            'id': '812', 'name': 'Recording', 'artist_id': '91', 'artist_name': 'Quartet', 'duration': 124,
            'shareurl': 'https://www.jamendo.com/track/812', 'audio': 'https://audio.example/old',
            'license_ccurl': 'https://creativecommons.org/licenses/by/4.0/',
        }
        with patch.dict('os.environ', {'JAMENDO_CLIENT_ID': 'test'}):
            import_batch('jamendo', [Jamendo().parse(row)])
            track = Track.objects.get(source_provider='jamendo', source_id='812')
            self.assertEqual(self.report(track=track).status_code, 202)
            self.assertEqual(self.report('192.0.2.2', track=track).status_code, 202)
            current = {**row, 'name': 'New recording', 'audio': 'https://audio.example/renewed'}
            discography = [{'id': '91', 'tracks': [{'id': str(i)} for i in range(810, 816)]}]
            with patch.object(Jamendo, 'rows', side_effect=[[current], discography]) as rows:
                self.assertTrue(run_next())
        self.assertEqual(rows.call_args_list[0].kwargs['id'], '812')
        track.refresh_from_db()
        self.assertEqual((track.title, track.source_available, track.source_license),
                         (current['name'], True, row['license_ccurl']))
        self.assertRedirects(self.client.get(track.audio_url), current['audio'], fetch_redirect_response=False)

    def test_confirmed_removal_and_automatic_recovery_change_radio_and_keep_likes(self):
        self.track.likes.add(get_user_model().objects.create_user(username='saved'))
        job = self.queue()
        now = timezone.now()
        with patch.object(Audius, 'lookup', return_value=[]), patch(
            'pc_store.services.external_catalog.get_json', side_effect=CatalogError('gone', status=410),
        ) as detail:
            self.assertTrue(run_next())
        self.assertIn('/tracks/song42', detail.call_args.args[0])
        self.track.refresh_from_db()
        job.refresh_from_db()
        self.assertEqual((self.track.source_available, job.state, job.payload), (False, 'pending', {'track': self.track.pk}))
        self.assertGreaterEqual(job.due_at, now + RECOVERY_INTERVAL)
        self.assertNotIn(str(self.track.pk), self.radio_ids())
        self.assertEqual(self.report().status_code, 202)
        self.assertEqual(BackgroundJob.objects.get(pk=job.pk).due_at, job.due_at)
        self.assertFalse(run_next())

        self.make_due()
        with patch.object(Audius, 'lookup', return_value=[replace(self.item, stream='')]):
            self.assertTrue(run_next())
        self.track.refresh_from_db()
        self.assertFalse(self.track.source_available)
        self.make_due()
        with patch.object(Audius, 'lookup', return_value=[self.item]):
            self.assertTrue(run_next())
        self.track.refresh_from_db()
        self.assertTrue(self.track.source_available)
        self.assertIn(str(self.track.pk), self.radio_ids())
        self.assertEqual(self.track.likes.count(), 1)

    def test_explicit_restriction_removes_only_the_reported_track(self):
        self.queue()
        with patch.object(Audius, 'lookup', return_value=[replace(self.item, removed=True)]), patch.object(
            Audius, 'confirm_removed', side_effect=AssertionError('unnecessary probe'),
        ):
            self.assertTrue(run_next())
        self.assertEqual(list(Track.objects.filter(source_available=False).values_list('pk', flat=True)), [self.track.pk])

    def test_partial_artist_counts_or_malformed_access_cannot_delist_tracks(self):
        row = {
            'id': self.item.id, 'title': 'Updated title', 'permalink': '/trio/test', 'duration': 180,
            'is_available': True, 'access': {'stream': True}, 'user': {'id': self.item.artist_id, 'name': 'Trio'},
        }
        dubious = Audius().parse({**row, 'is_delete': 'false'})
        self.assertFalse(dubious.removed)
        self.assertFalse(dubious.usable)
        self.queue()
        with patch.object(Audius, 'rows', return_value=[row]):
            self.assertTrue(run_next())
        self.track.refresh_from_db()
        self.assertEqual(self.track.title, 'Updated title')
        self.assertTrue(self.track.artist.catalog_listed)
        self.assertIn(str(self.track.pk), self.radio_ids())

        with patch.dict('os.environ', {'JAMENDO_CLIENT_ID': 'test'}):
            incomplete = Jamendo().parse({'id': '12', 'license_ccurl': 'https:/'})
        self.assertFalse(incomplete.removed)
        self.assertFalse(incomplete.usable)

    def test_paused_catalogue_does_not_contact_provider_or_discard_pending_recovery(self):
        with override_settings(EXTERNAL_CATALOG_ENABLED=False):
            self.assertEqual(self.report().status_code, 202)
            self.assertFalse(PlaybackFailure.objects.exists())
        job = self.queue()
        with override_settings(EXTERNAL_CATALOG_ENABLED=False), patch.object(Audius, 'lookup') as lookup:
            self.assertTrue(run_next())
            lookup.assert_not_called()
        job.refresh_from_db()
        self.assertEqual((job.state, job.payload), ('pending', {'track': self.track.pk}))
        self.assertGreater(job.due_at, timezone.now())

    def test_expired_worker_lease_cannot_publish_its_late_answer(self):
        job = self.queue()

        def provider_response(ids):
            BackgroundJob.objects.filter(pk=self.key).update(due_at=timezone.now() + timedelta(minutes=7))
            return [replace(self.item, removed=True)]

        with patch.object(Audius, 'lookup', side_effect=provider_response):
            self.assertTrue(run_next())
        self.track.refresh_from_db()
        job.refresh_from_db()
        self.assertTrue(self.track.source_available)
        self.assertEqual(job.state, 'running')


class PlaybackRecheckConcurrencyTests(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_simultaneous_listeners_enqueue_once(self):
        item = CatalogTrack('one', 'Song', 'artist1', 'Trio', 'https://audius.co/trio/one',
                            'https://api.audius.co/v1/tracks/one/stream', duration=180)
        import_batch('audius', [item])
        track_id = Track.objects.get(source_id='one').pk
        barrier = Barrier(6)

        def submit(index):
            try:
                barrier.wait(timeout=10)
                report_failure(track_id, f'user:{index}', 'network')
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=6) as executor:
            list(executor.map(submit, range(6)))
        self.assertEqual(BackgroundJob.objects.get(kind='recheck').payload, {'track': track_id})
        self.assertFalse(PlaybackFailure.objects.exists())
