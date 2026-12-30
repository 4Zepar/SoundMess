from base64 import b64encode, urlsafe_b64encode
from hashlib import sha256
from io import BytesIO
from secrets import token_hex
from urllib.parse import urlencode

import pyotp
import qrcode
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.contrib.auth import login, logout
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils import timezone

from pc_store.models import Authenticator


PENDING = 'soundmess_totp_pending'
VERIFIED = 'soundmess_totp_verified'


def cipher():
    return MultiFernet([
        Fernet(urlsafe_b64encode(salted_hmac(
            'soundmess.authenticator', 'secret', secret=key, algorithm='sha256',
        ).digest()))
        for key in (settings.SECRET_KEY, *settings.SECRET_KEY_FALLBACKS)
    ])


def new_secret():
    return cipher().encrypt(pyotp.random_base32().encode('ascii')).decode('ascii')


def authenticator_secret(ciphertext):
    try:
        return cipher().decrypt(ciphertext.encode('ascii')).decode('ascii')
    except InvalidToken:
        return ''


def provisioning_qr(secret, username):
    url = pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name='SoundMess')
    data = BytesIO()
    qrcode.make(url, box_size=5).save(data, format='PNG')
    return b64encode(data.getvalue()).decode('ascii')


def counter_for(ciphertext, code):
    secret = authenticator_secret(ciphertext)
    if secret and len(code) == 6 and code.isascii() and code.isdecimal():
        try:
            return pyotp.TOTP(secret).verify_and_get_timecode(code, for_time=timezone.now(), valid_window=1)
        except pyotp.OTPVerificationError:
            pass
    return None


def recovery_hash(code):
    return sha256(code.replace('-', '').lower().encode('utf-8')).hexdigest()


def recovery_codes():
    codes = [token_hex(8).upper() for _ in range(8)]
    return ['-'.join(code[index:index + 4] for index in range(0, 16, 4)) for code in codes]


def begin_verification(request, user, target):
    version = Authenticator.objects.filter(user=user).values_list('version', flat=True).first()
    request.session.flush()
    request.session[PENDING] = {
        'user': user.pk, 'backend': user.backend, 'target': target,
        'credential': user.get_session_auth_hash(), 'expires': timezone.now().timestamp() + 600,
        'version': str(version or ''), 'setup': '' if version else new_secret(),
    }
    return redirect('verify_authenticator')


def complete_verification(request, user, pending, version):
    login(request, user, backend=pending['backend'])
    request.session.pop(PENDING, None)
    request.session[VERIFIED] = str(version)


class AuthenticatorMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.SOUNDMESS_REQUIRE_TOTP:
            if request.user.is_authenticated:
                version = Authenticator.objects.filter(user=request.user).values_list('version', flat=True).first()
                if not version or not constant_time_compare(str(version), request.session.get(VERIFIED, '')):
                    logout(request)
            if request.path == reverse('admin:login'):
                return redirect(reverse('login') + '?' + urlencode({'next': reverse('admin:index')}))
        return self.get_response(request)
