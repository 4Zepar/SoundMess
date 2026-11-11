from datetime import timedelta
from smtplib import SMTPException

from django.utils.translation import gettext_lazy as translate_ui
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from pc_store.forms import (
    AccountChangeForm, AppearanceForm, ProfileForm, RegistrationForm, ResendConfirmationForm,
    UsernameChangeForm, available_email,
)
from pc_store.constants import ACCENTS, EQ_FREQUENCIES, SITE_LANGUAGES, SITE_THEMES
from pc_store.http import api_endpoint, integer, json_body
from pc_store.models import AccountConfirmation, Artist
from pc_store.services.confirmation import send_confirmation, token_hash


def register_view(request):
    if request.user.is_authenticated:
        return redirect('profile')
    form = RegistrationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                user = form.save()
                user.profile.role = form.cleaned_data['role']
                user.profile.save(update_fields=['role'])
                send_confirmation(request, user, 'register', user.email)
        except (OSError, SMTPException):
            form.add_error(None, _('Письмо пока не отправлено. Попробуйте ещё раз.'))
        else:
            messages.success(request, _('Подтвердите адрес по ссылке из письма, затем войдите в аккаунт.'))
            return redirect('login')
    return render(request, 'register.html', {'form': form})


@require_POST
def logout_view(request):
    logout(request)
    return redirect('home')


@login_required
def profile_menu(request):
    return render(request, 'profile_menu.html')


@login_required
def profile_settings(request):
    return render(request, 'profile_settings.html')


def profile_language(request):
    return render(request, 'profile_language.html', {'site_languages': SITE_LANGUAGES})


@login_required
def profile_edit(request):
    data = request.POST if request.method == 'POST' else None
    form = ProfileForm(data, request.FILES or None, instance=request.user.profile)
    username_form = UsernameChangeForm(data, account=request.user)
    if form.is_valid() and username_form.is_valid():
        with transaction.atomic():
            if username_form.save():
                profile = form.save()
                Artist.objects.filter(user=request.user).update(bio=profile.bio)
                messages.success(request, translate_ui('Профиль обновлён.'))
                return redirect('profile')
    return render(request, 'profile_edit.html', {'form': form, 'username_form': username_form})


@login_required
def appearance(request):
    form = AppearanceForm(request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        profile = request.user.profile
        changes = {field: value for field, value in form.cleaned_data.items() if value}
        if changes:
            for field, value in changes.items():
                setattr(profile, field, value)
            profile.save(update_fields=list(changes))
        return redirect('appearance')
    return render(request, 'appearance.html', {'form': form, 'accents': ACCENTS, 'themes': SITE_THEMES})


@require_POST
def set_language(request):
    language = request.POST.get('language')
    target = request.POST.get('next', '')
    if not url_has_allowed_host_and_scheme(target, {request.get_host()}, require_https=request.is_secure()):
        target = reverse('home')
    response = redirect(target)
    if language in dict(settings.LANGUAGES):
        if request.user.is_authenticated:
            request.user.profile.language = language
            request.user.profile.save(update_fields=['language'])
        response.set_cookie(settings.LANGUAGE_COOKIE_NAME, language, max_age=31536000, samesite='Lax')
    return response


@login_required
def audio_settings(request):
    settings = request.user.profile.playback_equalizer
    bands = [(frequency, f'{frequency // 1000}k' if frequency >= 1000 else str(frequency), gain)
             for frequency, gain in zip(EQ_FREQUENCIES, settings['bands'])]
    return render(request, 'audio_settings.html', {'bands': bands, 'enabled': settings['enabled'], 'level': settings['level']})


@api_endpoint()
def save_equalizer(request):
    data = json_body(request)
    enabled = data.get('enabled')
    bands = data.get('bands')
    if not isinstance(enabled, bool) or not isinstance(bands, list) or len(bands) != len(EQ_FREQUENCIES):
        raise ValidationError(_('Некорректные настройки эквалайзера.'))
    settings = {
        'enabled': enabled, 'bands': [integer(band, _('Усиление'), -12, 12) for band in bands],
        'level': integer(data.get('level', 0), _('Уровень'), -12, 12),
    }
    request.user.profile.equalizer = settings
    request.user.profile.save(update_fields=['equalizer'])
    return JsonResponse(settings)


@login_required
def change_account(request, purpose):
    if purpose not in ('email', 'password'):
        raise Http404
    form = AccountChangeForm(request.POST or None, account=request.user, purpose=purpose)
    if request.method == 'POST' and form.is_valid():
        password = form.cleaned_data.get('new_password')
        email = form.cleaned_data.get('email') or request.user.email
        try:
            with transaction.atomic():
                send_confirmation(request, request.user, purpose, email, make_password(password) if password else '')
        except (OSError, SMTPException):
            form.add_error(None, _('Письмо пока не отправлено. Попробуйте ещё раз.'))
        else:
            logout(request)
            messages.success(request, _('Подтвердите изменение по ссылке из письма, затем войдите в аккаунт.'))
            return redirect('login')
    return render(request, 'account_change.html', {'form': form, 'purpose': purpose})


@never_cache
def confirm_account(request, token):
    pending = AccountConfirmation.objects.filter(token_hash=token_hash(token), expires_at__gt=timezone.now())
    if request.method == 'POST':
        with transaction.atomic():
            confirmation = pending.select_for_update().select_related('user').first()
            if confirmation:
                user = confirmation.user
                try:
                    if confirmation.purpose == 'email':
                        user.email = available_email(confirmation.email, user.pk)
                        user.save(update_fields=['email'])
                    if confirmation.purpose == 'password':
                        user.password = confirmation.password_hash
                        user.save(update_fields=['password'])
                except ValidationError:
                    messages.error(request, _('Адрес уже занят. Отмените запрос и укажите другой адрес.'))
                    return redirect('account_resend')
                confirmation.delete()
                messages.success(request, _('Подтверждение принято. Теперь можно войти в SoundMess.'))
                return redirect('login')
    valid = request.method == 'GET' and pending.exists()
    response = render(request, 'account_confirm.html', {'valid': valid}, status=200 if valid else 400)
    response['Referrer-Policy'] = 'no-referrer'
    return response


def resend_confirmation(request):
    form = ResendConfirmationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        user = get_user_model().objects.filter(username=form.cleaned_data['username'], is_active=True).first()
        if user and user.check_password(form.cleaned_data['password']):
            try:
                with transaction.atomic():
                    pending = AccountConfirmation.objects.select_for_update().filter(user=user).first()
                    if pending and request.POST.get('intent') == 'cancel' and pending.purpose != 'register':
                        pending.delete()
                        messages.success(request, _('Изменение отменено. Используйте прежние данные для входа.'))
                        return redirect('login')
                    if pending and pending.sent_at <= timezone.now() - timedelta(minutes=1):
                        send_confirmation(request, user, pending.purpose, pending.email, pending.password_hash)
            except (OSError, SMTPException):
                form.add_error(None, _('Письмо пока не отправлено. Попробуйте ещё раз.'))
                return render(request, 'account_resend.html', {'form': form})
        messages.info(request, _('Если данные верны и запрос ожидает подтверждения, письмо будет отправлено.'))
        return redirect('login')
    return render(request, 'account_resend.html', {'form': form})
