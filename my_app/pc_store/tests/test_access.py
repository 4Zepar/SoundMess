from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from pc_store.models import AccountConfirmation, Album, Artist, BetaInvite
from pc_store.services.confirmation import token_hash
from .base import AppTestCase


class AccessTests(AppTestCase):
    def test_rate_limited_login_and_resend_show_a_recoverable_response(self):
        with patch('pc_store.views.accounts.consume', return_value=False):
            for route in ('login', 'account_resend'):
                with self.subTest(route=route):
                    response = self.client.post(reverse(route), {'username': 'listener', 'password': 'unused'})
                    self.assertEqual(response.status_code, 429)
                    self.assertEqual(response.headers['Retry-After'], '60')

    @override_settings(SOUNDMESS_BETA_INVITE_ONLY=True, EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_beta_registration_consumes_an_invitation_only_after_successful_registration(self):
        invite = 'synthetic-invite-token'
        stored = BetaInvite.objects.create(key=token_hash(invite), expires_at=timezone.now() + timedelta(days=1))
        url = reverse('register')
        data = {
            'username': 'beta_guest', 'email': 'beta@example.test', 'role': 'listener',
            'password1': 'Localtest!7834', 'password2': 'Localtest!7834', 'invite': invite,
        }
        with patch('pc_store.views.accounts.send_confirmation', side_effect=OSError):
            self.assertContains(self.client.post(url, data), 'Письмо пока не отправлено.')
        stored.refresh_from_db()
        self.assertIsNone(stored.used_at)
        self.assertRedirects(self.client.post(url, data), reverse('login'))
        self.assertEqual(len(mail.outbox), 1)
        stored.refresh_from_db()
        self.assertIsNotNone(stored.used_at)
        self.assertContains(
            self.client.post(url, {**data, 'username': 'second_beta', 'email': 'second@example.test'}),
            'Приглашение недействительно или уже использовано.',
        )
        self.assertEqual(len(mail.outbox), 1)

    def test_profile_appearance_saves_custom_color_and_theme_independently(self):
        self.login()
        url = reverse('appearance')
        self.assertRedirects(self.client.post(url, {'accent': '#2A38BB'}), url)
        self.assertRedirects(self.client.post(url, {'theme': 'light'}), url)
        self.assertContains(self.client.post(url, {'accent': '#fff; x:'}), 'Выберите допустимый цвет.')
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'data-theme="light"')
        self.assertContains(response, '--accent: #2a38bb;')
        self.assertContains(response, '--accent-contrast: #fff;')

    def test_album_detail_links_to_artist_and_only_public_albums_by_that_artist(self):
        album = self.make_album(title='Current album')
        other = self.make_album(title='Other public album', release_year=2023)
        self.make_album(title='Private collection', is_public=False)
        self.make_album(title='Draft album', moderation_status='draft')
        self.make_album(title='Public single', release_type='single')
        response = self.client.get(album.get_absolute_url())
        self.assertEqual(response.context['release_artist'], self.artist)
        self.assertEqual(list(response.context['other_albums']), [other])
        self.assertContains(response, f'href="{self.artist.get_absolute_url()}"')
        self.assertContains(response, other.title)

    def test_external_album_links_to_its_imported_artist(self):
        artist = Artist.objects.create(
            source_provider='audius', source_id='external-artist', external_name='External artist',
            moderation_status='approved', source_url='https://audius.co/example-artist',
        )
        track = self.make_track(
            artist=artist, duration_seconds=None, source_provider='audius', source_id='external-track',
            source_url='https://audius.co/example-artist/example-track',
        )
        album = self.make_album(
            owner=None, external_artist=artist, tracks=[track], source_provider='audius',
            source_id='external-album', source_url='https://audius.co/example-artist/example-album',
        )
        other = self.make_album(owner=None, external_artist=artist, tracks=[track])
        self.make_album()
        response = self.client.get(album.get_absolute_url())
        self.assertEqual(response.context['release_artist'], artist)
        self.assertEqual(list(response.context['other_albums']), [other])
        self.assertNotIn('release_duration', response.context)
        for page in (response, self.client.get(artist.get_absolute_url()), self.client.get(track.get_absolute_url())):
            self.assertContains(page, 'href="https://www.jamendo.com/"')
            for item in (album, artist, track):
                self.assertNotContains(page, f'href="{item.source_url}"')
        self.assertIsNone(self.client.get(reverse('track_info', args=[track.pk])).json()['source'])

    def test_audio_settings_keep_existing_bands_and_save_the_new_level(self):
        self.login()
        profile = self.listener.profile
        profile.equalizer = {'enabled': True, 'bands': [6, 4, 0, -1, 0, 1]}
        profile.save(update_fields=['equalizer'])
        self.assertEqual(profile.playback_equalizer['bands'], [6, 4, 0, 0, -1, 0, 0, 1, 0, 0])
        settings = {'enabled': True, 'bands': [3] * 10, 'level': -2}
        response = self.client.post(reverse('save_equalizer'), settings, content_type='application/json')
        self.assertEqual(response.json(), settings)
        profile.refresh_from_db()
        self.assertEqual(profile.playback_equalizer, settings)

    def test_guests_can_browse_and_listen(self):
        album = self.make_album()
        for name, args in [
            ('home', []),
            ('release_list', []),
            ('artist_list', []),
            ('artist_detail', [self.artist.pk]),
            ('album_detail', [album.pk]),
            ('comment_page', [self.track.pk])
        ]:
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 200)
        response = self.client.get(reverse('track_audio', args=[self.track.pk]), HTTP_RANGE='bytes=0-7')
        self.assertEqual(response.status_code, 206)
        self.assertEqual(len(b''.join(response.streaming_content)), 8)

    def test_guests_cannot_mutate_personal_data(self):
        for name, args in [
            ('toggle_like', [self.track.pk]),
            ('toggle_follow', [self.artist.pk]),
            ('add_to_history', [self.track.pk]),
            ('add_track_to_album', [])
        ]:
            with self.subTest(endpoint=name):
                self.assertEqual(
                    self.client.post(
                        reverse(name, args=args),
                        '{}',
                        content_type='application/json'
                    ).status_code,
                    401
                )

    def test_mutations_require_post(self):
        self.login()
        for name, args in [
            ('toggle_like', [self.track.pk]),
            ('record_play', [self.track.pk]),
            ('add_to_history', [self.track.pk]),
            ('logout', [])
        ]:
            with self.subTest(endpoint=name):
                self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 405)

    def test_listener_cannot_access_moderation(self):
        self.login()
        self.assertEqual(self.client.get(reverse('moderation_dashboard')).status_code, 403)

        self.assertEqual(self.client.get(reverse('moderation_users')).status_code, 403)
        self.assertEqual(
            self.client.post(reverse('adjust_user_balance', args=[self.listener.pk]), {}).status_code,
            403
        )

    def test_administrator_can_manage_accounts(self):
        self.login(self.administrator)
        self.assertEqual(self.client.get(reverse('moderation_dashboard')).status_code, 200)
        self.assertEqual(self.client.get(reverse('moderation_users')).status_code, 200)
        self.assertEqual(
            self.client.get(reverse('moderation_user_detail', args=[self.listener.pk])).status_code,
            200
        )

    def test_administrators_are_not_offered_an_artist_application(self):
        superuser = get_user_model().objects.create_user(
            username='super-administrator', is_superuser=True, is_staff=True,
        )
        for user in (self.administrator, superuser):
            with self.subTest(user=user.username):
                self.login(user)
                response = self.client.get(reverse('home'))
                self.assertNotContains(response, f'href="{reverse("artist_application")}"')
                self.assertNotContains(response, 'Для артистов')
                self.assertNotContains(response, f'href="{reverse("moderation_dashboard")}"')
                self.assertContains(self.client.get(reverse('profile_menu')), f'href="{reverse("moderation_dashboard")}"')

    def test_listeners_keep_artist_application_links(self):
        self.login()
        response = self.client.get(reverse('home'))
        self.assertContains(response, f'href="{reverse("artist_application")}"', count=2)

    def test_administrator_with_approved_artist_keeps_artist_tools(self):
        self.artist_user.groups.add(*self.administrator.groups.all())
        self.login(self.artist_user)
        response = self.client.get(reverse('home'))
        self.assertContains(response, f'href="{reverse("artist_dashboard")}"')
        self.assertContains(response, f'href="{reverse("upload_track")}"')
        self.assertNotContains(response, f'href="{reverse("artist_application")}"')

    def test_staff_flag_alone_does_not_grant_moderation(self):
        user = get_user_model().objects.create_user(username='unprivileged-staff', is_staff=True)
        self.login(user)
        self.assertEqual(self.client.get(reverse('moderation_dashboard')).status_code, 403)

    def test_csrf_is_enforced_on_api(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.listener)
        response = client.post(
            reverse('toggle_like', args=[self.track.pk]),
            '{}',
            content_type='application/json'
        )
        self.assertEqual(response.status_code, 403)

    def test_registration_rejects_weak_password(self):
        count = get_user_model().objects.count()
        response = self.client.post(
            reverse('register'),
            {
                'username': 'new-user',
                'role': 'listener',
                'password1': '1',
                'password2': '1'
            }
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(get_user_model().objects.count(), count)

    def test_password_recovery_sends_one_link_and_rejects_reuse(self):
        self.listener.email = 'recovery@example.com'
        self.listener.set_password('Old-password-8391')
        self.listener.save(update_fields=['email', 'password'])
        reset = reverse('password_reset')
        expected = reverse('password_reset_done')
        self.assertRedirects(self.client.post(reset, {'email': 'unknown@example.com'}), expected)
        self.assertEqual(len(mail.outbox), 0)
        for _ in range(2):
            self.assertRedirects(self.client.post(reset, {'email': self.listener.email}), expected)
        self.assertEqual(len(mail.outbox), 1)
        link = urlsplit(mail.outbox[0].body.split()[-1]).path
        page = self.client.get(link, follow=True)
        form_path = page.request['PATH_INFO']
        password = 'Different-password-3290'
        self.assertRedirects(self.client.post(form_path, {
            'new_password1': password, 'new_password2': password,
        }), reverse('password_reset_complete'))
        self.assertFalse(self.client.get(link, follow=True).context['validlink'])
        self.assertTrue(self.client.login(username=self.listener.username, password=password))

    def test_registration_shows_where_file_backend_saves_confirmation(self):
        with TemporaryDirectory() as outbox, self.settings(
            EMAIL_BACKEND='django.core.mail.backends.filebased.EmailBackend',
            EMAIL_FILE_PATH=outbox,
        ):
            response = self.client.post(reverse('register'), {
                'username': 'local-listener', 'role': 'listener', 'email': 'local-listener@example.com',
                'password1': 'Valid-demo-pass-4826', 'password2': 'Valid-demo-pass-4826',
            }, follow=True)
            self.assertContains(response, 'my_app/mail-outbox')
            message, = Path(outbox).glob('*.log')
            self.assertIn('To: local-listener@example.com', message.read_text(encoding='utf-8'))

    def test_artist_registration_requires_a_separate_complete_application(self):
        response = self.client.post(reverse('register'), {
            'username': 'new-artist', 'role': 'artist', 'email': 'new-artist@example.com',
            'password1': 'Valid-demo-pass-4826', 'password2': 'Valid-demo-pass-4826',
        })
        self.assertRedirects(response, reverse('login'))
        password = 'Valid-demo-pass-4826'
        self.assertFalse(self.client.login(username='new-artist', password=password))
        confirm = urlsplit(mail.outbox[0].body.split()[-1]).path
        browser = Client(enforce_csrf_checks=True)
        page = browser.get(confirm, secure=True)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page['Referrer-Policy'], 'strict-origin')
        self.assertFalse(self.client.login(username='new-artist', password=password))
        data = {'csrfmiddlewaretoken': browser.cookies['csrftoken'].value}
        self.assertEqual(browser.post(confirm, data, secure=True, HTTP_ORIGIN='null').status_code, 403)
        self.assertRedirects(
            browser.post(confirm, data, secure=True, HTTP_ORIGIN='https://testserver'), reverse('login'),
        )
        self.assertTrue(self.client.login(username='new-artist', password=password))
        user = get_user_model().objects.get(username='new-artist')
        self.assertFalse(Artist.objects.filter(user=user).exists())

    def test_resend_preserves_pending_link_when_mail_encoding_fails(self):
        password = 'Valid-demo-pass-4826'
        self.listener.set_password(password)
        self.listener.save(update_fields=['password'])
        now = timezone.now()
        sent_at = now - timedelta(minutes=2)
        pending = AccountConfirmation.objects.create(
            user=self.listener, purpose='register', email='listener@example.com',
            token_hash='0' * 64, expires_at=now + timedelta(hours=1), sent_at=sent_at,
        )
        error = UnicodeEncodeError('ascii', '\u0430', 0, 1, 'ordinal not in range(128)')
        with patch('pc_store.services.confirmation.send_mail', side_effect=error) as send_mail:
            response = self.client.post(reverse('account_resend'), {
                'username': self.listener.username, 'password': password, 'intent': 'resend',
            })
        send_mail.assert_called_once()
        self.assertContains(response, 'Письмо пока не отправлено. Попробуйте ещё раз.')
        pending.refresh_from_db()
        self.assertEqual(pending.token_hash, '0' * 64)
        self.assertEqual(pending.sent_at, sent_at)

    def test_resend_reports_invalid_credentials_and_actual_delivery_result(self):
        password = ' Valid-demo-pass-4826 '
        self.listener.set_password(password)
        self.listener.save(update_fields=['password'])
        now = timezone.now()
        pending = AccountConfirmation.objects.create(
            user=self.listener, purpose='register', email='listener@example.com',
            token_hash='0' * 64, expires_at=now + timedelta(hours=1), sent_at=now - timedelta(minutes=2),
        )
        url = reverse('account_resend')
        data = {'username': self.listener.username, 'password': password, 'intent': 'resend'}
        self.assertContains(
            self.client.post(url, {**data, 'password': password.strip()}),
            'Проверьте имя пользователя и пароль.',
        )
        self.assertEqual(len(mail.outbox), 0)
        with patch('pc_store.services.confirmation.send_mail', return_value=0):
            self.assertContains(self.client.post(url, data), 'Письмо пока не отправлено. Попробуйте ещё раз.')
        pending.refresh_from_db()
        self.assertEqual(pending.token_hash, '0' * 64)
        self.assertContains(self.client.post(url, data, follow=True), 'Почтовый сервер принял письмо.')
        self.assertEqual(mail.outbox[0].to, ['listener@example.com'])
        self.assertContains(
            self.client.post(url, data, follow=True),
            'Подождите минуту перед повторной отправкой письма.',
        )
        self.assertEqual(len(mail.outbox), 1)

    def test_email_and_password_changes_require_confirmed_links(self):
        self.listener.set_password('Current-password-2835')
        self.listener.email = 'old@example.com'
        self.listener.save()
        self.login()
        self.assertRedirects(self.client.post(reverse('account_change', args=['email']), {
            'current_password': 'Current-password-2835', 'email': 'new@example.com',
        }), reverse('login'))
        self.assertEqual(mail.outbox[-1].to, ['new@example.com'])
        self.assertFalse(self.client.login(username=self.listener.username, password='Current-password-2835'))
        confirm = urlsplit(mail.outbox[-1].body.split()[-1]).path
        self.assertRedirects(self.client.post(confirm), reverse('login'))
        self.assertEqual(self.client.post(confirm).status_code, 400)
        self.assertTrue(self.client.login(username=self.listener.username, password='Current-password-2835'))
        self.assertRedirects(self.client.post(reverse('account_change', args=['password']), {
            'current_password': 'Current-password-2835', 'new_password': 'Changed-password-4589',
            'repeat_password': 'Changed-password-4589',
        }), reverse('login'))
        self.assertEqual(mail.outbox[-1].to, ['new@example.com'])
        self.assertFalse(self.client.login(username=self.listener.username, password='Changed-password-4589'))
        self.assertRedirects(self.client.post(urlsplit(mail.outbox[-1].body.split()[-1]).path), reverse('login'))
        self.assertFalse(self.client.login(username=self.listener.username, password='Current-password-2835'))
        self.assertTrue(self.client.login(username=self.listener.username, password='Changed-password-4589'))

    def test_listener_cannot_publish_release(self):
        self.login()
        response = self.client.post(
            reverse('create_release'),
            {'title': 'Illegal release', 'intent': 'submit'}
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Album.objects.filter(title='Illegal release').exists())

    def test_tampered_playlist_flag_does_not_publish(self):
        self.login()
        response = self.client.post(
            reverse('create_album'),
            {'title': 'My playlist', 'is_public': 'on', 'tracks': [self.track.pk]}
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Album.objects.get(title='My playlist').is_public)

    def test_admin_cannot_block_themself(self):
        self.login(self.administrator)
        response = self.client.post(
            reverse('moderation_update_user', args=[self.administrator.pk]),
            {'action': 'active', 'active': 'false'}
        )
        self.assertEqual(response.status_code, 403)
        self.administrator.refresh_from_db()
        self.assertTrue(self.administrator.is_active)

    def test_blocking_artist_hides_their_public_content(self):
        album = self.make_album()
        self.login(self.administrator)
        self.client.post(
            reverse('moderation_update_user', args=[self.artist_user.pk]),
            {'action': 'active', 'active': 'false'}
        )
        self.client.logout()
        self.assertNotContains(self.client.get(reverse('home')), self.track.title)
        self.assertEqual(self.client.get(album.get_absolute_url()).status_code, 404)
