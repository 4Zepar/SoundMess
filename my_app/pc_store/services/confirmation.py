from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe

from django.conf import settings
from django.core.mail import send_mail
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from pc_store.models import AccountConfirmation


def token_hash(token):
    return sha256(token.encode()).hexdigest()


def confirmation_delivery_message(message):
    if settings.EMAIL_BACKEND == 'django.core.mail.backends.filebased.EmailBackend':
        return _(
            'При локальном запуске письмо подтверждения сохраняется в папке my_app/mail-outbox. '
            'Откройте ссылку из письма.'
        )
    return message


def send_confirmation(request, user, purpose, email, password_hash=''):
    token = token_urlsafe(32)
    now = timezone.now()
    AccountConfirmation.objects.update_or_create(user=user, defaults={
        'purpose': purpose, 'email': email, 'password_hash': password_hash,
        'token_hash': token_hash(token), 'expires_at': now + timedelta(hours=24), 'sent_at': now,
    })
    url = request.build_absolute_uri(reverse('account_confirm', args=[token]))
    try:
        sent = send_mail(
            _('Подтвердите действие в SoundMess'),
            _('Откройте ссылку и подтвердите действие. Ссылка действует 24 часа.') + '\n\n' + url,
            settings.DEFAULT_FROM_EMAIL, [email],
        )
    except UnicodeEncodeError:
        raise OSError('The mail backend could not encode the message or its credentials.') from None
    if sent != 1:
        raise OSError('The mail backend did not accept the confirmation message.')
