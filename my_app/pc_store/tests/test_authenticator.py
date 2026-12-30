from datetime import timedelta
from unittest.mock import patch

import pyotp
from django.contrib.auth import SESSION_KEY
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from pc_store.models import Authenticator
from pc_store.services.authenticator import PENDING, authenticator_secret

from .base import AppTestCase


@override_settings(SOUNDMESS_REQUIRE_TOTP=True)
class AuthenticatorTests(AppTestCase):
    password = 'QA-password-for-the-authenticator'

    def setUp(self):
        super().setUp()
        self.listener.set_password(self.password)
        self.listener.save(update_fields=['password'])
        self.verify = reverse('verify_authenticator')

    def password_step(self, client):
        response = client.post(reverse('login'), {
            'username': self.listener.username, 'password': self.password, 'next': reverse('profile'),
        })
        self.assertRedirects(response, self.verify, fetch_redirect_response=False)
        self.assertNotIn(SESSION_KEY, client.session)
        self.assertEqual(client.get(reverse('profile')).status_code, 302)

    def enroll(self, client):
        setup = client.get(self.verify)
        secret = setup.context['secret']
        self.assertContains(setup, 'data:image/png;base64,')
        self.assertIn('no-store', setup.headers['Cache-Control'])
        codes = client.post(self.verify, {'code': pyotp.TOTP(secret).at(timezone.now())})
        self.assertEqual(len(codes.context['codes']), 8)
        self.assertEqual(client.get(reverse('profile')).status_code, 200)
        device = Authenticator.objects.get(user=self.listener)
        self.assertNotEqual(device.secret, secret)
        self.assertEqual(authenticator_secret(device.secret), secret)
        self.assertNotIn(codes.context['codes'][0], device.recovery_hashes)
        return secret, codes.context['codes'][0]

    def test_password_is_half_of_login_and_a_used_counter_cannot_be_replayed(self):
        now = timezone.now()
        with patch('django.utils.timezone.now', return_value=now):
            self.password_step(self.client)
            secret, _ = self.enroll(self.client)
            another = Client()
            self.password_step(another)
            self.assertContains(another.post(self.verify, {'code': pyotp.TOTP(secret).at(now)}),
                                'Код неверен или уже использован.')
            self.assertNotIn(SESSION_KEY, another.session)
        with patch('django.utils.timezone.now', return_value=now + timedelta(seconds=30)):
            code = pyotp.TOTP(secret).at(timezone.now())
            self.assertRedirects(another.post(self.verify, {'code': code}), reverse('profile'))

    def test_backup_code_requires_new_enrollment_and_revokes_previous_sessions(self):
        self.password_step(self.client)
        original_secret, backup = self.enroll(self.client)
        recovery = Client()
        self.password_step(recovery)
        self.assertRedirects(recovery.post(self.verify, {'code': backup}), self.verify)
        self.assertNotIn(SESSION_KEY, recovery.session)
        self.assertNotEqual(self.enroll(recovery)[0], original_secret)
        self.assertEqual(self.client.get(reverse('profile')).status_code, 302)
        replay = Client()
        self.password_step(replay)
        self.assertContains(replay.post(self.verify, {'code': backup}), 'Код неверен или уже использован.')

    def test_expired_pending_session_and_direct_admin_login_cannot_bypass_second_step(self):
        self.password_step(self.client)
        session = self.client.session
        session[PENDING]['expires'] = 1
        session.modified = True
        session.save()
        self.assertRedirects(self.client.get(self.verify), reverse('login'))
        response = self.client.post(reverse('admin:login'), {'username': 'administrator', 'password': 'test'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers['Location'].startswith(reverse('login') + '?next='))
        self.assertNotIn(SESSION_KEY, self.client.session)
