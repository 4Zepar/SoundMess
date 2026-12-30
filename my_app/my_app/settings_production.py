import os

from django.core.exceptions import ImproperlyConfigured

from .settings import *

DEBUG = False
if not os.getenv('DJANGO_SECRET_KEY') or len(SECRET_KEY) < 50:
    raise ImproperlyConfigured('Set DJANGO_SECRET_KEY to a random secret of at least 50 characters.')
if not os.getenv('DJANGO_ALLOWED_HOSTS') or not ALLOWED_HOSTS or '*' in ALLOWED_HOSTS:
    raise ImproperlyConfigured('Set DJANGO_ALLOWED_HOSTS to the hostnames served by SoundMess.')
if DATABASES['default']['ENGINE'] != 'django.db.backends.postgresql':
    raise ImproperlyConfigured('Set DJANGO_POSTGRES_DB to configure the production database.')
DATABASES['default'].update(CONN_MAX_AGE=60, CONN_HEALTH_CHECKS=True)

SECURE_SSL_REDIRECT = True
if os.getenv('DJANGO_TRUST_HTTPS_PROXY') == '1':
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SECURE_HSTS_SECONDS = int(os.getenv('DJANGO_HSTS_SECONDS', '300'))
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
SOUNDMESS_REQUIRE_TOTP = os.getenv('SOUNDMESS_REQUIRE_TOTP', '1') == '1'
SOUNDMESS_BETA_INVITE_ONLY = os.getenv('SOUNDMESS_BETA_INVITE_ONLY', '1') == '1'
