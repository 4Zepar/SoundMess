from decimal import Decimal
from math import isfinite
from pathlib import Path
import re

from django.utils.translation import gettext_lazy as translate_ui
from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm, UsernameField
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from mutagen import File as AudioFile, MutagenError

from .constants import ACCENTS, GENRES, MOODS, SITE_THEMES, TEMPOS, ReleaseType
from .models import AccountConfirmation, Album, Artist, Profile, Track


class StyledFormMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault(
                'class',
                'checkbox' if isinstance(field.widget, forms.CheckboxInput) else 'input'
            )
            if isinstance(field.widget, forms.Textarea):
                field.widget.attrs.setdefault('rows', 5)


def validate_audio_upload(upload):
    if Path(upload.name).suffix.lower() not in {'.mp3', '.wav', '.ogg', '.m4a'}:
        raise ValidationError(translate_ui('Разрешены только MP3, WAV, OGG и M4A.'))
    if upload.size > 50 * 1024 * 1024:
        raise ValidationError(translate_ui('Размер аудиофайла не должен превышать 50 МБ.'))


def validate_cover_upload(upload):
    if Path(upload.name).suffix.lower() not in {'.jpg', '.jpeg', '.png', '.webp'}:
        raise ValidationError(translate_ui('Разрешены только JPG, PNG и WebP.'))
    if upload.size > 5 * 1024 * 1024:
        raise ValidationError(translate_ui('Размер изображения не должен превышать 5 МБ.'))


class RegistrationForm(StyledFormMixin, UserCreationForm):
    role = forms.ChoiceField(choices=Profile.ROLE_CHOICES, label=translate_ui('Тип аккаунта'))
    email = forms.EmailField(label=translate_ui('Электронная почта'), max_length=254)

    def clean_email(self):
        return available_email(self.cleaned_data['email'])

    class Meta(UserCreationForm.Meta):
        model = get_user_model()
        fields = ('username', 'email', 'role')


def available_email(email, user_id=None):
    email = email.strip().lower()
    if get_user_model().objects.filter(email__iexact=email).exclude(pk=user_id).exists():
        raise ValidationError(translate_ui('Этот адрес уже используется.'))
    return email


class AppearanceForm(forms.Form):
    theme = forms.ChoiceField(choices=SITE_THEMES, required=False)
    accent = forms.CharField(max_length=10, required=False)

    def clean_accent(self):
        accent = self.cleaned_data['accent'].lower()
        if accent and accent not in ACCENTS and not re.fullmatch(r'#[0-9a-f]{6}', accent):
            raise ValidationError(translate_ui('Выберите допустимый цвет.'))
        return accent


class AccountChangeForm(StyledFormMixin, forms.Form):
    current_password = forms.CharField(
        label=translate_ui('Текущий пароль'), widget=forms.PasswordInput(attrs={'autocomplete': 'current-password'}),
    )
    email = forms.EmailField(label=translate_ui('Новый адрес почты'), max_length=254, required=False)
    new_password = forms.CharField(
        label=translate_ui('Новый пароль'), widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}), required=False,
    )
    repeat_password = forms.CharField(
        label=translate_ui('Повторите новый пароль'), widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}), required=False,
    )

    def __init__(self, *args, account, purpose, **kwargs):
        super().__init__(*args, **kwargs)
        self.account = account
        self.purpose = purpose
        relevant = ('email',) if purpose == 'email' else ('new_password', 'repeat_password')
        for name in ('email', 'new_password', 'repeat_password'):
            if name in relevant:
                self.fields[name].required = True
            else:
                del self.fields[name]

    def clean_current_password(self):
        value = self.cleaned_data['current_password']
        if not self.account.check_password(value):
            raise ValidationError(translate_ui('Текущий пароль указан неверно.'))
        return value

    def clean_email(self):
        value = available_email(self.cleaned_data['email'], self.account.pk)
        if value == self.account.email.lower():
            raise ValidationError(translate_ui('Укажите другой адрес.'))
        return value

    def clean(self):
        data = super().clean()
        if self.purpose == 'password':
            if not self.account.email:
                raise ValidationError(translate_ui('Сначала добавьте и подтвердите адрес электронной почты.'))
            password = data.get('new_password')
            if password and password != data.get('repeat_password'):
                self.add_error('repeat_password', translate_ui('Пароли не совпадают.'))
            elif password:
                try:
                    validate_password(password, self.account)
                except ValidationError as error:
                    self.add_error('new_password', error)
        return data


class ResendConfirmationForm(StyledFormMixin, forms.Form):
    username = forms.CharField(label=translate_ui('Имя пользователя'), max_length=150)
    password = forms.CharField(label=translate_ui('Пароль'), widget=forms.PasswordInput)


class ConfirmationLoginForm(AuthenticationForm):
    def clean(self):
        try:
            return super().clean()
        except ValidationError:
            username = self.cleaned_data.get('username')
            password = self.cleaned_data.get('password')
            if username and password:
                pending = AccountConfirmation.objects.select_related('user').filter(
                    user__username=username, user__is_active=True,
                ).first()
                if pending and pending.user.check_password(password):
                    raise ValidationError(translate_ui('Подтвердите адрес по ссылке из письма, затем войдите в аккаунт.')) from None
            raise


class UsernameChangeForm(StyledFormMixin, forms.Form):
    username_field = get_user_model()._meta.get_field('username')
    username = UsernameField(
        label=translate_ui('Имя пользователя'), max_length=username_field.max_length,
        validators=username_field.validators,
        widget=forms.TextInput(attrs={'autocomplete': 'username'}),
        help_text=translate_ui('Это имя используется для входа в аккаунт.')
    )

    def __init__(self, *args, account, **kwargs):
        self.account = account
        super().__init__(*args, initial={'username': account.username}, **kwargs)

    def username_taken(self, username):
        return get_user_model().objects.filter(username__iexact=username).exclude(pk=self.account.pk).exists()

    def clean_username(self):
        username = self.cleaned_data['username']
        if username != self.account.username and self.username_taken(username):
            raise ValidationError(translate_ui('Это имя уже занято.'))
        return username

    def save(self):
        username = self.cleaned_data['username']
        previous = self.account.username
        if username == previous:
            return True
        try:
            with transaction.atomic():
                self.account.username = username
                self.account.save(update_fields=['username'])
        except IntegrityError:
            self.account.username = previous
            if not self.username_taken(username):
                raise
            self.add_error('username', translate_ui('Это имя уже занято.'))
            return False
        return True


class ProfileForm(StyledFormMixin, forms.ModelForm):
    avatar = forms.ImageField(required=False, validators=[validate_cover_upload], label=translate_ui('Аватар'))

    class Meta:
        model = Profile
        fields = ['bio', 'avatar']


class ArtistApplicationForm(StyledFormMixin, forms.ModelForm):
    bio = forms.CharField(max_length=2000, label=translate_ui('Расскажите о своей музыке'), widget=forms.Textarea)

    class Meta:
        model = Artist
        fields = ['bio']


class TrackForm(StyledFormMixin, forms.ModelForm):
    audio_file = forms.FileField(
        validators=[validate_audio_upload],
        label=translate_ui('Аудиофайл'),
        help_text=translate_ui('MP3, WAV, OGG или M4A, до 50 МБ.')
    )
    cover = forms.ImageField(
        required=False,
        validators=[validate_cover_upload],
        label=translate_ui('Обложка'),
        help_text=translate_ui('JPG, PNG или WebP, до 5 МБ.')
    )

    class Meta:
        model = Track
        fields = [
            'title',
            'audio_file',
            'cover',
            'genre',
            'mood',
            'tempo',
            'release_year',
            'release_type',
            'lyrics',
            'is_explicit'
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['audio_file'].required = not self.instance.pk
        self.fields['release_year'].min_value = 1900
        self.fields['release_year'].max_value = timezone.localdate().year + 1
        self.fields['lyrics'].help_text = translate_ui('Необязательное поле. До 30 000 символов.')

    def clean_audio_file(self):
        upload = self.cleaned_data.get('audio_file')
        if not upload or not hasattr(upload, 'content_type'):
            return upload
        try:
            upload.seek(0)
            audio = AudioFile(upload)
            if audio is None or not isfinite(audio.info.length) or not 0 < audio.info.length <= 86400:
                raise ValidationError(translate_ui('Не удалось прочитать аудиофайл. Проверьте его формат.'))
            self.instance.duration_seconds = max(1, round(audio.info.length))
        except (MutagenError, OSError, ValueError, EOFError) as error:
            raise ValidationError(translate_ui('Аудиофайл повреждён или его формат не поддерживается.')) from error
        finally:
            upload.seek(0)
        return upload


class TrackFilterForm(StyledFormMixin, forms.Form):
    search = forms.CharField(
        required=False,
        max_length=200,
        label=translate_ui('Поиск'),
        widget=forms.TextInput(attrs={'placeholder': translate_ui('Трек, артист или релиз'), 'type': 'search'})
    )
    genre = forms.ChoiceField(required=False, choices=[('', translate_ui('Все жанры')), *GENRES], label=translate_ui('Жанр'))
    mood = forms.ChoiceField(required=False, choices=[('', translate_ui('Любое настроение')), *MOODS], label=translate_ui('Настроение'))
    tempo = forms.ChoiceField(required=False, choices=[('', translate_ui('Любой темп')), *TEMPOS], label=translate_ui('Темп'))
    release_year_from = forms.IntegerField(required=False, min_value=1900, label=translate_ui('Год от'))
    release_year_to = forms.IntegerField(required=False, min_value=1900, label=translate_ui('Год до'))
    release_type = forms.ChoiceField(
        required=False,
        choices=[('', translate_ui('Любой релиз')), *ReleaseType.choices],
        label=translate_ui('Тип релиза')
    )
    duration = forms.ChoiceField(
        required=False,
        choices=[
            ('', translate_ui('Любая длительность')),
            ('short', translate_ui('До 3 минут')),
            ('standard', translate_ui('3–5 минут')),
            ('long', translate_ui('Более 5 минут'))
        ],
        label=translate_ui('Длительность')
    )
    has_lyrics = forms.BooleanField(required=False, label=translate_ui('Только с текстом'))
    explicit = forms.BooleanField(required=False, label=translate_ui('Без цензуры'))
    sort = forms.ChoiceField(
        required=False,
        choices=[
            ('newest', translate_ui('Сначала новые')),
            ('popular', translate_ui('По прослушиваниям')),
            ('liked', translate_ui('По лайкам'))
        ],
        label=translate_ui('Сортировка')
    )

    def clean(self):
        data = super().clean()
        start, end = data.get('release_year_from'), data.get('release_year_to')
        if start and end and start > end:
            raise ValidationError(translate_ui('Начальный год не может быть больше конечного.'))
        return data


class ModerationCommentFilterForm(StyledFormMixin, forms.Form):
    q = forms.CharField(
        required=False, max_length=200, label=translate_ui('Поиск песни'),
        widget=forms.TextInput(attrs={'type': 'search', 'placeholder': translate_ui('Название или артист')}),
    )
    release_kind = forms.ChoiceField(
        required=False, label=translate_ui('Принадлежность к релизу'),
        choices=[('', translate_ui('Все песни')), ('single', translate_ui('Синглы / отдельные треки')), ('album', translate_ui('Треки из альбомов / EP'))],
    )
    artist = forms.ModelChoiceField(
        required=False, label=translate_ui('Артист'), empty_label=translate_ui('Все артисты'), queryset=Artist.objects.none(),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['artist'].queryset = Artist.objects.filter(
            tracks__comments__isnull=False,
        ).select_related('user').order_by('user__username').distinct()


class AlbumForm(StyledFormMixin, forms.ModelForm):
    cover = forms.ImageField(required=False, validators=[validate_cover_upload], label=translate_ui('Обложка'))

    class Meta:
        model = Album
        fields = ['title', 'description', 'cover', 'release_type', 'release_year', 'tracks']
        widgets = {'tracks': forms.CheckboxSelectMultiple()}

    def __init__(self, *args, user, public=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.public = public
        self.instance.owner = user
        self.instance.is_public = public
        self.fields['tracks'].queryset = (
            Track.objects.filter(artist__user=user) if public else Track.objects.visible_to(user)
        ).select_related('artist__user')
        self.fields['tracks'].label = translate_ui('Треки релиза') if public else translate_ui('Добавить треки')
        if not public:
            self.fields.pop('release_type')
            self.fields.pop('release_year')
        else:
            self.fields['release_year'].min_value = 1900
            self.fields['release_year'].max_value = timezone.localdate().year + 1

    def _save_m2m(self):
        from .services.albums import set_album_tracks

        set_album_tracks(self.instance, self.cleaned_data['tracks'])


class PaymentForm(StyledFormMixin, forms.Form):
    amount = forms.DecimalField(
        min_value=Decimal('0.01'),
        max_value=Decimal('100000.00'),
        max_digits=10,
        decimal_places=2,
        label=translate_ui('Сумма, USD'),
        widget=forms.NumberInput(attrs={'step': '0.01', 'inputmode': 'decimal', 'placeholder': '5.00'})
    )
    token = forms.CharField(widget=forms.HiddenInput)


class BalanceAdjustmentForm(StyledFormMixin, forms.Form):
    amount = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal('-100000'),
        max_value=Decimal('100000'),
        label=translate_ui('Изменение баланса, USD'),
        widget=forms.NumberInput(attrs={'step': '0.01', 'placeholder': '+10.00 или -5.00'})
    )
    note = forms.CharField(max_length=200, label=translate_ui('Причина'))
    token = forms.CharField(widget=forms.HiddenInput)


class ReviewForm(StyledFormMixin, forms.Form):
    decision = forms.ChoiceField(
        choices=[('approved', translate_ui('Одобрить')), ('rejected', translate_ui('Отклонить')), ('hidden', translate_ui('Скрыть'))]
    )
    note = forms.CharField(
        required=False,
        max_length=2000,
        label=translate_ui('Комментарий'),
        widget=forms.Textarea(attrs={'rows': 2})
    )

    def clean(self):
        data = super().clean()
        if data.get('decision') in {'rejected', 'hidden'} and not data.get('note', '').strip():
            self.add_error('note', translate_ui('Укажите причину решения.'))
        return data
