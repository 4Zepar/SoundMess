import io
import json
import wave

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from pc_store.forms import TrackForm
from pc_store.models import Album, Artist, ListeningHistory, ModerationAction, Track
from pc_store.services.albums import set_album_tracks
from .base import AppTestCase, audio_upload, cover_upload


class PublicationTests(AppTestCase):
    def track_data(self, track, **changes):
        data = {
            'title': track.title, 'genre': track.genre, 'mood': track.mood,
            'tempo': track.tempo, 'release_year': track.release_year or '',
            'release_type': track.release_type, 'lyrics': track.lyrics,
            'is_explicit': track.is_explicit, 'intent': 'submit',
        }
        data.update(changes)
        return data

    def release_data(self, album, **changes):
        data = {
            'title': album.title, 'description': album.description,
            'release_type': album.release_type, 'release_year': album.release_year or '',
            'tracks': list(album.tracks.values_list('pk', flat=True)), 'intent': 'submit',
        }
        data.update(changes)
        return data

    def test_artist_upload_and_replacement_store_the_waveform_with_the_file(self):
        stream = io.BytesIO()
        with wave.open(stream, 'wb') as audio:
            audio.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
            audio.writeframes(b'\x00\x00' * 8000 + b'\x00\x20' * 8000)

        self.login(self.artist_user)
        self.assertRedirects(self.client.post(reverse('upload_track'), self.track_data(
            self.track, title='Waveform test', intent='draft',
            audio_file=SimpleUploadedFile('envelope.wav', stream.getvalue()),
        )), reverse('artist_dashboard'))
        track = Track.objects.get(title='Waveform test')
        self.assertEqual(track.waveform_state, 'queued')
        self.assertFalse(track.waveform_peaks)
        call_command('run_jobs', once=True, stdout=io.StringIO())
        track.refresh_from_db()
        peaks = track.waveform_peaks
        self.assertTrue(2 < len(peaks) <= 256)
        self.assertEqual(peaks[0], 0)
        self.assertEqual(peaks[-1], 1)
        self.assertGreater(track.waveform_version, 0)
        self.assertContains(self.client.get(track.get_absolute_url()), 'id="track-waveform-peaks"')

        edit = reverse('edit_track', args=[track.pk])
        self.assertRedirects(self.client.post(edit, self.track_data(track, intent='draft')), reverse('artist_dashboard'))
        track.refresh_from_db()
        self.assertEqual(track.waveform_peaks, peaks)

        previous_file = track.audio_file.name
        response = self.client.post(edit, self.track_data(
            track, intent='draft', audio_file=SimpleUploadedFile('corrupt.wav', b'not an audio file'),
        ))
        self.assertTrue(response.context['form'].has_error('audio_file'))
        track.refresh_from_db()
        self.assertEqual(track.audio_file.name, previous_file)
        self.assertEqual(track.waveform_peaks, peaks)

        response = self.client.post(edit, self.track_data(track, intent='draft', audio_file=audio_upload(seconds=3)))
        self.assertRedirects(response, reverse('artist_dashboard'))
        call_command('run_jobs', once=True, stdout=io.StringIO())
        track.refresh_from_db()
        self.assertEqual(track.duration_seconds, 3)
        self.assertTrue(track.waveform_peaks)
        self.assertTrue(all(peak == 0 for peak in track.waveform_peaks))

    @override_settings(SOUNDMESS_ARTIST_TRACK_LIMIT=1)
    def test_upload_quota_rejects_new_files_and_allows_a_replacement(self):
        self.login(self.artist_user)
        response = self.client.post(reverse('upload_track'), self.track_data(
            self.track, title='Over quota', audio_file=audio_upload(),
        ))
        self.assertContains(response, 'Достигнут лимит треков артиста.')
        self.assertFalse(Track.objects.filter(title='Over quota').exists())
        self.assertRedirects(self.client.post(reverse('edit_track', args=[self.track.pk]), self.track_data(
            self.track, audio_file=audio_upload(seconds=3),
        )), reverse('artist_dashboard'))
        self.track.refresh_from_db()
        self.assertEqual(self.track.waveform_state, 'queued')

    def test_approval_waits_until_audio_is_processed(self):
        self.login(self.artist_user)
        self.assertRedirects(self.client.post(reverse('upload_track'), self.track_data(
            self.track, title='Pending audio', audio_file=audio_upload(),
        )), reverse('artist_dashboard'))
        track = Track.objects.get(title='Pending audio')
        self.login(self.administrator)
        url = reverse('review_track', args=[track.pk])
        self.client.post(url, {'decision': 'approved'})
        track.refresh_from_db()
        self.assertEqual(track.moderation_status, 'pending')
        call_command('run_jobs', once=True, stdout=io.StringIO())
        self.client.post(url, {'decision': 'approved'})
        track.refresh_from_db()
        self.assertEqual(track.moderation_status, 'approved')

    def test_listener_report_appears_only_in_moderation_and_can_be_resolved(self):
        url = reverse('report_track', args=[self.track.pk])
        self.assertEqual(self.client.post(url, {'reason': 'Wrong attribution'}).status_code, 302)
        self.login(self.listener)
        for _ in range(2):
            self.assertRedirects(self.client.post(url, {'reason': 'Wrong attribution'}), self.track.get_absolute_url())
        queue = reverse('moderation_reports')
        self.assertEqual(self.client.get(queue).status_code, 403)
        self.login(self.administrator)
        page = self.client.get(queue)
        self.assertContains(page, 'Wrong attribution', count=1)
        report, = page.context['page_obj'].object_list
        self.assertRedirects(self.client.post(reverse('resolve_report', args=[report.pk]),
                                             {'note': 'Reviewed'}), queue)
        self.assertNotContains(self.client.get(queue), 'Wrong attribution')
        self.assertTrue(ModerationAction.objects.filter(target_id=report.pk, target_type='report').exists())

    @override_settings(PUBLICATION_ENABLED=False)
    def test_paused_publication_allows_hiding_but_blocks_approval(self):
        pending = self.make_track(moderation_status='pending')
        self.login(self.administrator)
        self.client.post(reverse('review_track', args=[pending.pk]), {'decision': 'approved'})
        pending.refresh_from_db()
        self.assertEqual(pending.moderation_status, 'pending')
        self.client.post(reverse('review_track', args=[self.track.pk]), {'decision': 'hidden', 'note': 'Hide'})
        self.track.refresh_from_db()
        self.assertEqual(self.track.moderation_status, 'hidden')

    def test_artist_can_hide_and_restore_a_track_without_erasing_its_links(self):
        track = self.track
        other = self.make_track(title='Still published')
        release = self.make_album(tracks=[track, other])
        playlist = Album.objects.create(owner=self.listener, title='Listener playlist')
        set_album_tracks(playlist, [track, other])
        track.likes.add(self.listener)
        ListeningHistory.objects.create(user=self.listener, track=track)
        visibility = reverse('track_visibility', args=[track.pk])

        self.login(self.artist_user)
        self.assertRedirects(self.client.post(visibility, {'visibility': 'hide'}), reverse('artist_dashboard'))
        track.refresh_from_db()
        self.assertTrue(track.artist_hidden)
        self.assertEqual(track.moderation_status, 'approved')
        self.assertContains(self.client.get(reverse('artist_dashboard'), {'visibility': 'hidden'}), track.title)
        self.assertEqual(self.client.get(track.audio_url, HTTP_RANGE='bytes=0-7').status_code, 206)

        for user in (None, self.listener):
            with self.subTest(user=user):
                self.client.logout()
                if user:
                    self.login(user)
                for url in (track.audio_url, track.get_absolute_url(), reverse('track_info', args=[track.pk]),
                            reverse('add_comment', args=[track.pk])):
                    self.assertEqual(self.client.get(url).status_code, 404)
                self.assertNotContains(self.client.get(release.get_absolute_url()), track.title)
                self.assertContains(self.client.get(release.get_absolute_url()), other.title)

        self.assertContains(self.client.get(playlist.get_absolute_url()), 'Трек недоступен')
        self.assertNotContains(self.client.get(playlist.get_absolute_url()), track.audio_url)
        self.assertContains(self.client.get(reverse('profile')), 'Трек недоступен', count=2)
        self.assertEqual(list(playlist.track_entries.order_by('position').values_list('track_id', flat=True)),
                         [track.pk, other.pk])
        self.assertTrue(track.likes.filter(pk=self.listener.pk).exists())

        self.login(self.administrator)
        self.assertContains(self.client.get(track.get_absolute_url()), 'Скрыт артистом')
        self.login(self.artist_user)
        self.assertRedirects(self.client.post(visibility, {'visibility': 'show'}), reverse('artist_dashboard'))
        self.client.logout()
        self.assertEqual(self.client.get(track.audio_url, HTTP_RANGE='bytes=0-7').status_code, 206)
        self.assertContains(self.client.get(release.get_absolute_url()), track.title)

    def test_unchanged_published_release_keeps_approval_and_publication(self):
        album = self.make_album(
            cover=cover_upload(), reviewed_at=timezone.now(),
            reviewed_by=self.administrator, moderation_note='Approved by administrator',
        )
        fields = ('moderation_status', 'published_at', 'reviewed_at', 'reviewed_by_id', 'moderation_note', 'cover')
        before = Album.objects.filter(pk=album.pk).values(*fields).get()
        self.login(self.artist_user)
        for intent in ('submit', 'draft'):
            with self.subTest(intent=intent):
                response = self.client.post(
                    reverse('edit_release', args=[album.pk]), self.release_data(album, intent=intent),
                )
                self.assertRedirects(response, reverse('artist_dashboard'))
                self.assertEqual(Album.objects.filter(pk=album.pk).values(*fields).get(), before)
                self.assertEqual(list(album.tracks.all()), [self.track])
                self.assertTrue(Album.objects.published().filter(pk=album.pk).exists())

    def test_track_order_alone_does_not_resubmit_a_release(self):
        other = self.make_track()
        album = self.make_album(tracks=[self.track, other])
        self.login(self.artist_user)
        self.client.post(
            reverse('edit_release', args=[album.pk]),
            self.release_data(album, tracks=[other.pk, self.track.pk]),
        )
        album.refresh_from_db()
        self.assertEqual(album.moderation_status, 'approved')

    def test_changed_published_release_requires_another_review(self):
        album = self.make_album(reviewed_at=timezone.now(), reviewed_by=self.administrator)
        self.login(self.artist_user)
        response = self.client.post(
            reverse('edit_release', args=[album.pk]), self.release_data(album, title='Updated release'),
        )
        self.assertRedirects(response, reverse('artist_dashboard'))
        album.refresh_from_db()
        self.assertEqual(album.title, 'Updated release')
        self.assertEqual(album.moderation_status, 'pending')
        self.assertIsNone(album.published_at)
        self.assertIsNone(album.reviewed_at)
        self.assertIsNone(album.reviewed_by)
        self.assertFalse(Album.objects.published().filter(pk=album.pk).exists())

    def test_unchanged_published_track_is_not_resubmitted(self):
        published_at = self.track.published_at
        self.login(self.artist_user)
        response = self.client.post(reverse('edit_track', args=[self.track.pk]), {
            'title': self.track.title, 'genre': self.track.genre,
            'mood': self.track.mood, 'tempo': self.track.tempo,
            'release_year': self.track.release_year, 'release_type': self.track.release_type,
            'lyrics': self.track.lyrics, 'intent': 'submit',
        })
        self.assertRedirects(response, reverse('artist_dashboard'))
        self.track.refresh_from_db()
        self.assertEqual(self.track.moderation_status, 'approved')
        self.assertEqual(self.track.published_at, published_at)

    def test_published_editors_explain_how_changes_are_submitted(self):
        album = self.make_album()
        self.login(self.artist_user)
        for route, object_id, label in (
            ('edit_release', album.pk, 'Сохранить изменения'),
            ('edit_track', self.track.pk, 'Отправить изменения на проверку'),
        ):
            with self.subTest(route=route):
                response = self.client.get(reverse(route, args=[object_id]))
                self.assertContains(response, label)
                self.assertNotContains(response, 'Сохранить черновик')

    def test_every_track_field_change_requires_review_even_with_draft_intent(self):
        self.login(self.artist_user)
        changes = [
            {'title': 'Changed title'}, {'genre': 'jazz'}, {'mood': 'happy'},
            {'tempo': 'fast'}, {'release_year': 2025}, {'release_type': 'ep'},
            {'lyrics': 'Updated lyrics'}, {'is_explicit': True},
            {'audio_file': audio_upload(seconds=3)}, {'cover': cover_upload('new.png')},
            {'cover-clear': 'on'},
        ]
        for change in changes:
            with self.subTest(field=next(iter(change))):
                track = self.make_track(
                    cover=cover_upload(), moderation_note='Previously approved',
                    reviewed_at=timezone.now(), reviewed_by=self.administrator,
                )
                response = self.client.post(
                    reverse('edit_track', args=[track.pk]),
                    self.track_data(track, intent='draft', **change),
                )
                self.assertRedirects(response, reverse('artist_dashboard'))
                track.refresh_from_db()
                self.assertEqual(track.moderation_status, 'pending')
                self.assertEqual(track.moderation_note, '')
                self.assertIsNone(track.published_at)
                self.assertIsNone(track.reviewed_at)
                self.assertIsNone(track.reviewed_by)
                self.assertFalse(Track.objects.published().filter(pk=track.pk).exists())
                if 'audio_file' in change:
                    self.assertEqual(track.duration_seconds, 3)

    def test_missing_or_forged_intent_cannot_keep_an_edited_track_published(self):
        self.login(self.artist_user)
        for intent in (None, 'approved'):
            with self.subTest(intent=intent):
                track = self.make_track()
                data = self.track_data(track, title='Needs approval', moderation_status='approved')
                if intent is None:
                    data.pop('intent')
                else:
                    data['intent'] = intent
                self.client.post(reverse('edit_track', args=[track.pk]), data)
                track.refresh_from_db()
                self.assertEqual(track.moderation_status, 'pending')

    def test_edits_of_submitted_tracks_cannot_be_saved_as_drafts(self):
        self.login(self.artist_user)
        for status in ('pending', 'rejected', 'hidden'):
            with self.subTest(status=status):
                track = self.make_track(moderation_status=status)
                url = reverse('edit_track', args=[track.pk])
                editor = self.client.get(url)
                self.assertNotContains(editor, 'Сохранить черновик')
                self.assertContains(editor, 'Отправить изменения на проверку')
                self.client.post(url, self.track_data(track, title='Corrected track', intent='draft'))
                track.refresh_from_db()
                self.assertEqual(track.moderation_status, 'pending')

    def test_edited_track_and_its_release_are_public_only_after_approval(self):
        album = self.make_album()
        self.login(self.artist_user)
        self.client.post(
            reverse('edit_track', args=[self.track.pk]),
            self.track_data(self.track, lyrics='Revised lyrics', intent='draft'),
        )
        self.client.logout()
        self.assertEqual(self.client.get(self.track.get_absolute_url()).status_code, 404)
        self.assertEqual(self.client.get(self.track.audio_url).status_code, 404)
        self.assertEqual(self.client.get(album.get_absolute_url()).status_code, 404)
        self.login(self.administrator)
        queue = self.client.get(reverse('moderation_tracks'))
        self.assertContains(queue, self.track.title)
        self.client.post(reverse('review_track', args=[self.track.pk]), {'decision': 'approved'})
        self.client.logout()
        self.assertEqual(self.client.get(self.track.get_absolute_url()).status_code, 200)
        self.assertEqual(self.client.get(album.get_absolute_url()).status_code, 200)

    def test_unsent_draft_can_be_prepared_before_submission(self):
        track = self.make_track(moderation_status='draft', published_at=None)
        self.login(self.artist_user)
        self.client.post(
            reverse('edit_track', args=[track.pk]),
            self.track_data(track, title='Work in progress', intent='draft'),
        )
        track.refresh_from_db()
        self.assertEqual(track.moderation_status, 'draft')
        self.assertFalse(Track.objects.published().filter(pk=track.pk).exists())

    def test_removing_a_track_not_in_release_preserves_publication(self):
        album = self.make_album()
        other = self.make_track()
        published_at = album.published_at
        self.login(self.artist_user)
        response = self.client.post(
            reverse('remove_track_from_album'),
            json.dumps({'album_id': album.pk, 'track_id': other.pk}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        album.refresh_from_db()
        self.assertEqual(album.moderation_status, 'approved')
        self.assertEqual(album.published_at, published_at)
        self.assertEqual(list(album.tracks.all()), [self.track])

    def test_drafts_and_pending_tracks_are_not_public(self):
        hidden = self.make_track(title='Pending secret', moderation_status='pending')
        self.assertNotContains(self.client.get(reverse('home')), hidden.title)
        self.assertEqual(self.client.get(hidden.get_absolute_url()).status_code, 404)
        self.assertEqual(self.client.get(hidden.audio_url).status_code, 404)
        self.login(self.artist_user)
        self.assertEqual(self.client.get(hidden.get_absolute_url()).status_code, 200)

    def test_tracks_of_unapproved_artists_are_hidden(self):
        self.artist.moderation_status = 'pending'
        self.artist.save(update_fields=['moderation_status'])
        self.assertNotContains(self.client.get(reverse('home')), self.track.title)

    def test_audio_upload_reads_actual_duration(self):
        form = TrackForm(
            data={
                'title': 'New track',
                'genre': 'indie',
                'release_type': 'single',
                'release_year': 2025
            },
            files={'audio_file': audio_upload(seconds=3)}
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.instance.duration_seconds, 3)

    def test_disguised_non_audio_file_is_rejected(self):
        upload = audio_upload()
        upload.file = io.BytesIO(b'not an audio file')
        form = TrackForm(
            data={'title': 'Invalid', 'genre': 'rock', 'release_type': 'single'},
            files={'audio_file': upload}
        )
        self.assertFalse(form.is_valid())
        self.assertIn('audio_file', form.errors)

    def test_upload_submits_for_review(self):
        self.login(self.artist_user)
        response = self.client.post(
            reverse('upload_track'),
            {
                'title': 'Review me',
                'genre': 'indie',
                'release_type': 'single',
                'intent': 'submit',
                'audio_file': audio_upload()
            }
        )
        self.assertEqual(response.status_code, 302)
        track = Track.objects.get(title='Review me')
        self.assertEqual(track.moderation_status, 'pending')
        self.assertEqual(track.duration_seconds, 2)

    def test_editing_public_track_requires_another_review(self):
        self.login(self.artist_user)
        response = self.client.post(
            reverse('edit_track', args=[self.track.pk]),
            {
                'title': 'Changed title',
                'genre': 'rock',
                'release_type': 'single',
                'intent': 'submit'
            }
        )
        self.assertEqual(response.status_code, 302)
        self.track.refresh_from_db()
        self.assertEqual(self.track.moderation_status, 'pending')
        self.client.logout()
        self.assertNotContains(self.client.get(reverse('home')), 'Changed title')

    def test_administrator_can_approve_and_log_pending_track(self):
        self.track.moderation_status = 'pending'
        self.track.save(update_fields=['moderation_status'])
        self.login(self.administrator)
        response = self.client.post(reverse('review_track', args=[self.track.pk]), {'decision': 'approved'})
        self.assertEqual(response.status_code, 302)
        self.track.refresh_from_db()
        self.assertEqual(self.track.moderation_status, 'approved')
        self.assertTrue(
            ModerationAction.objects.filter(
                actor=self.administrator,
                target_type='track',
                target_id=self.track.pk,
                action='approved'
            ).exists()
        )

    def test_pending_track_can_be_approved_from_its_detail_page(self):
        track = self.make_track(moderation_status='pending')
        detail_url = track.get_absolute_url()
        review_url = reverse('review_track', args=[track.pk])

        self.login(self.artist_user)
        self.assertNotContains(self.client.get(detail_url), f'action="{review_url}"')
        self.assertEqual(self.client.post(review_url, {'decision': 'approved', 'return_to': 'track'}).status_code, 403)

        self.login(self.administrator)
        self.assertContains(self.client.get(detail_url), f'action="{review_url}"')
        response = self.client.post(review_url, {'decision': 'approved', 'return_to': 'track'}, follow=True)
        self.assertRedirects(response, detail_url)
        self.assertNotContains(response, f'action="{review_url}"')
        track.refresh_from_db()
        self.assertEqual(track.moderation_status, 'approved')
        self.assertEqual(track.reviewed_by, self.administrator)

    def test_rejection_requires_reason(self):
        self.track.moderation_status = 'pending'
        self.track.save(update_fields=['moderation_status'])
        self.login(self.administrator)
        self.client.post(reverse('review_track', args=[self.track.pk]), {'decision': 'rejected'})
        self.track.refresh_from_db()
        self.assertEqual(self.track.moderation_status, 'pending')

    def test_release_cannot_contain_another_artists_track(self):
        other_user = get_user_model().objects.create_user(username='other-artist')
        other = Artist.objects.create(user=other_user, moderation_status='approved')
        foreign_track = self.make_track(artist=other)
        album = self.make_album()
        self.login(self.artist_user)
        response = self.client.post(
            reverse('add_track_to_album'),
            json.dumps({'track_id': foreign_track.pk, 'album_id': album.pk}),
            content_type='application/json'
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(album.tracks.filter(pk=foreign_track.pk).exists())

    def test_release_requires_approved_tracks(self):
        draft = self.make_track(moderation_status='draft')
        self.login(self.artist_user)
        response = self.client.post(
            reverse('create_release'),
            {
                'title': 'Not ready',
                'release_type': 'album',
                'tracks': [draft.pk],
                'intent': 'submit'
            }
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Сначала дождитесь одобрения')
        self.assertFalse(self.artist_user.albums.filter(title='Not ready').exists())

    def test_hidden_track_removes_release_from_public_catalog(self):
        album = self.make_album()
        self.track.moderation_status = 'hidden'
        self.track.save(update_fields=['moderation_status'])
        self.assertEqual(self.client.get(album.get_absolute_url()).status_code, 404)

    def test_missing_audio_does_not_crash_catalog(self):
        self.track.audio_file = ''
        self.track.save(update_fields=['audio_file'])
        self.assertEqual(self.client.get(reverse('home')).status_code, 200)

    def test_missing_file_disables_playback(self):
        self.track.audio_file = 'music/missing.wav'
        self.track.save(update_fields=['audio_file'])
        self.assertEqual(self.track.audio_url, '')
        self.assertContains(self.client.get(reverse('home')), 'Аудиофайл недоступен')

    def test_administrator_cannot_approve_own_material(self):
        artist = Artist.objects.create(user=self.administrator, moderation_status='approved')
        track = self.make_track(artist=artist, moderation_status='pending')
        self.login(self.administrator)
        self.client.post(reverse('review_track', args=[track.pk]), {'decision': 'approved'})
        track.refresh_from_db()
        self.assertEqual(track.moderation_status, 'pending')

    def test_listener_application_is_approved_and_unblocks_upload(self):
        self.login()
        response = self.client.post(reverse('artist_application'), {'bio': 'My original music'})
        self.assertEqual(response.status_code, 302)
        artist = Artist.objects.get(user=self.listener)
        self.assertEqual(artist.moderation_status, 'pending')
        self.assertRedirects(self.client.get(reverse('upload_track')), reverse('artist_application'))
        self.login(self.administrator)
        self.client.post(reverse('review_artist_application', args=[artist.pk]), {'decision': 'approved'})
        artist.refresh_from_db()
        self.assertEqual(artist.moderation_status, 'approved')
        self.login()
        self.assertEqual(self.client.get(reverse('upload_track')).status_code, 200)
