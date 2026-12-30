from uuid import uuid4

from django import forms
from django.conf import settings
from django.contrib.auth import load_backend
from django.db import OperationalError
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from pc_store.models import Authenticator
from pc_store.services.authenticator import (
    PENDING, authenticator_secret, complete_verification, counter_for, new_secret,
    provisioning_qr, recovery_codes, recovery_hash,
)
from pc_store.services.rate_limits import client_ip, consume


@sensitive_post_parameters('code')
@never_cache
@require_http_methods(['GET', 'POST'])
def verify(request):
    pending = request.session.get(PENDING)
    if not settings.SOUNDMESS_REQUIRE_TOTP or not pending:
        return redirect('login')
    user = load_backend(pending['backend']).get_user(pending['user'])
    factor = Authenticator.objects.filter(user=user).first() if user else None
    if (
        user is None or pending['expires'] <= timezone.now().timestamp()
        or not constant_time_compare(pending['credential'], user.get_session_auth_hash())
        or pending['version'] != str(factor.version if factor else '')
    ):
        request.session.pop(PENDING, None)
        return redirect('login')

    setup = pending['setup']
    form = forms.Form(request.POST if request.method == 'POST' else None)
    form.fields['code'] = forms.CharField(
        label=_('Код из приложения') if setup else _('Код из приложения или резервный код'),
        max_length=32,
        widget=forms.PasswordInput(attrs={'autocomplete': 'one-time-code', 'inputmode': 'numeric' if setup else 'text'}),
    )
    if request.method == 'POST':
        if not consume('totp-ip', client_ip(request), 30, seconds=300) or not consume(
            'totp-account', user.pk, 8, seconds=300,
        ):
            response = step(request, user, setup, form, error=_('Слишком много попыток. Попробуйте через пять минут.'), status=429)
            response['Retry-After'] = '300'
            return response
        if form.is_valid():
            try:
                result = verify_code(request, user, factor, pending, form.cleaned_data['code'])
            except OperationalError:
                form.add_error(None, _('Проверка пока недоступна. Попробуйте ещё раз.'))
            else:
                if result is not None:
                    return result
                form.add_error('code', _('Код неверен или уже использован.'))
    return step(request, user, setup, form)


def step(request, user, setup, form, *, error='', status=200):
    if setup:
        secret = authenticator_secret(setup)
        if not secret:
            request.session.pop(PENDING, None)
            return redirect('login')
    else:
        secret = ''
    return render(request, 'authenticator.html', {
        'form': form, 'secret': secret, 'qr': provisioning_qr(secret, user.username) if secret else '',
        'error': error,
    }, status=status)


def verify_code(request, user, factor, pending, code):
    setup = pending['setup']
    if setup:
        counter = counter_for(setup, code)
        if counter is None:
            return None
        codes = recovery_codes()
        version = uuid4()
        fields = {
            'secret': setup, 'last_counter': counter, 'version': version,
            'recovery_hashes': [recovery_hash(item) for item in codes],
        }
        if factor:
            updated = Authenticator.objects.filter(pk=factor.pk, version=factor.version).update(**fields)
        else:
            _, updated = Authenticator.objects.get_or_create(user=user, defaults=fields)
        if updated:
            complete_verification(request, user, pending, version)
            return render(request, 'authenticator.html', {'codes': codes, 'target': pending['target']})
        return None

    counter = counter_for(factor.secret, code)
    matching = Authenticator.objects.filter(pk=factor.pk, version=factor.version)
    if counter is not None and matching.filter(last_counter__lt=counter).update(last_counter=counter):
        complete_verification(request, user, pending, factor.version)
        return redirect(pending['target'])

    digest = recovery_hash(code)
    if digest in factor.recovery_hashes and matching.filter(recovery_hashes=factor.recovery_hashes).update(
        recovery_hashes=[value for value in factor.recovery_hashes if value != digest],
    ):
        request.session[PENDING] = {**pending, 'setup': new_secret(), 'expires': timezone.now().timestamp() + 600}
        return redirect('verify_authenticator')
    return None
