from datetime import timedelta
from smtplib import SMTPException

from django.utils.translation import gettext_lazy as translate_ui
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import make_password
from django.contrib.auth.views import LoginView, PasswordResetView
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from pc_store.forms import (
    AccountChangeForm, AppearanceForm, ProfileForm, RecoveryEmailForm, RegistrationForm, ResendConfirmationForm,
    UsernameChangeForm, available_email,
)
from pc_store.constants import ACCENTS, EQ_FREQUENCIES, SITE_LANGUAGES, SITE_THEMES
from pc_store.http import api_endpoint, integer, json_body
from pc_store.models import AccountConfirmation, Artist, BetaInvite
from pc_store.services.authenticator import begin_verification
from pc_store.services.confirmation import confirmation_delivery_message, send_confirmation, token_hash
from pc_store.services.rate_limits import client_ip, consume


class LimitedLoginView(LoginView):
    def post(self, request, *args, **kwargs):
        if consume('login', client_ip(request), 12):
            return super().post(request, *args, **kwargs)
        form = self.get_form_class()(request=request)
        messages.error(request, _('Слишком много попыток входа. Попробуйте через минуту.'))
        return self.render_to_response(self.get_context_data(form=form), status=429, headers={'Retry-After': '60'})

    def form_valid(self, form):
        if settings.SOUNDMESS_REQUIRE_TOTP:
            return begin_verification(self.request, form.get_user(), self.get_success_url())
        return super().form_valid(form)


class AccountRecoveryView(PasswordResetView):
    form_class = RecoveryEmailForm
    template_name = 'password_recovery.html'
    email_template_name = 'mail/password_recovery.txt'
    subject_template_name = 'mail/password_recovery_subject.txt'
    success_url = reverse_lazy('password_reset_done')

    def form_valid(self, form):
        address = form.cleaned_data['email'].strip().casefold()
        if not consume('recover-ip', client_ip(self.request), 6) or not consume('recover-email', address, 1):
            return redirect(self.get_success_url())
        return super().form_valid(form)


@sensitive_post_parameters('password1', 'password2', 'invite')
def register_view(request):
    if request.user.is_authenticated:
        return redirect('profile')
    form = RegistrationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                if settings.SOUNDMESS_BETA_INVITE_ONLY:
                    now = timezone.now()
                    available = BetaInvite.objects.filter(
                        pk=token_hash(form.cleaned_data['invite']), used_at__isnull=True, expires_at__gt=now,
                    )
                    if not available.update(used_at=now):
                        raise ValidationError(_('Приглашение недействительно или уже использовано.'))
                user = form.save()
                user.profile.role = form.cleaned_data['role']
                user.profile.save(update_fields=['role'])
                send_confirmation(request, user, 'register', user.email)
        except (OSError, SMTPException):
            form.add_error(None, _('Письмо пока не отправлено. Попробуйте ещё раз.'))
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, confirmation_delivery_message(
                _('Подтвердите адрес по ссылке из письма, затем войдите в аккаунт.'),
            ))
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
            messages.success(request, confirmation_delivery_message(
                _('Подтвердите изменение по ссылке из письма, затем войдите в аккаунт.'),
            ))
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
    response['Referrer-Policy'] = 'strict-origin'
    return response


def resend_confirmation(request):
    if request.method == 'POST' and not consume('resend', client_ip(request), 6):
        messages.error(request, _('Слишком много запросов. Попробуйте через минуту.'))
        response = render(request, 'account_resend.html', {'form': ResendConfirmationForm()}, status=429)
        response['Retry-After'] = '60'
        return response
    form = ResendConfirmationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        user = form.cleaned_data['user']
        try:
            with transaction.atomic():
                pending = AccountConfirmation.objects.select_for_update().filter(user=user).first()
                if pending is None:
                    messages.info(request, _('Аккаунт уже подтверждён. Войдите в SoundMess.'))
                    return redirect('login')
                if request.POST.get('intent') == 'cancel' and pending.purpose != 'register':
                    pending.delete()
                    messages.success(request, _('Изменение отменено. Используйте прежние данные для входа.'))
                    return redirect('login')
                if pending.sent_at > timezone.now() - timedelta(minutes=1):
                    messages.info(request, _('Подождите минуту перед повторной отправкой письма.'))
                    return redirect('account_resend')
                send_confirmation(request, user, pending.purpose, pending.email, pending.password_hash)
        except (OSError, SMTPException):
            form.add_error(None, _('Письмо пока не отправлено. Попробуйте ещё раз.'))
        else:
            messages.success(request, confirmation_delivery_message(
                _('Почтовый сервер принял письмо. Проверьте папки «Входящие» и «Спам».'),
            ))
            return redirect('login')
    return render(request, 'account_resend.html', {'form': form})
