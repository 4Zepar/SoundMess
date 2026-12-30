from decimal import Decimal
from math import isfinite
from pathlib import Path
import re
from subprocess import SubprocessError

from django.utils.translation import gettext_lazy as translate_ui
from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm, PasswordResetForm, SetPasswordForm, UserCreationForm, UsernameField
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from mutagen import File as AudioFile, MutagenError
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4
from mutagen.oggflac import OggFLAC
from mutagen.oggopus import OggOpus
from mutagen.oggspeex import OggSpeex
from mutagen.oggvorbis import OggVorbis
from mutagen.wave import WAVE

from .constants import ACCENTS, GENRES, MOODS, SITE_THEMES, TEMPOS, PublicationStatus, ReleaseType
from .models import AccountConfirmation, Album, Artist, Profile, Track
from .services.confirmation import confirmation_delivery_message
from .services.waveforms import AUDIO_DEMUXERS, WAVEFORM_VERSION, waveform_for_upload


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


class RecoveryEmailForm(StyledFormMixin, PasswordResetForm):
    def get_users(self, email):
        for user in super().get_users(email):
            if not AccountConfirmation.objects.filter(user=user).exists():
                yield user


class RecoveryPasswordForm(StyledFormMixin, SetPasswordForm):
    pass


def validate_audio_upload(upload):
    if Path(upload.name).suffix.lower() not in AUDIO_DEMUXERS:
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

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if settings.SOUNDMESS_BETA_INVITE_ONLY:
            self.fields['invite'] = forms.CharField(
                label=translate_ui('Код приглашения'), max_length=64,
                widget=forms.PasswordInput(attrs={'class': 'form-input', 'autocomplete': 'off'}),
            )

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
    username = UsernameField(label=translate_ui('Имя пользователя'), max_length=150)
    password = forms.CharField(label=translate_ui('Пароль'), strip=False, widget=forms.PasswordInput)

    def clean(self):
        data = super().clean()
        username, password = data.get('username'), data.get('password')
        if username and password:
            user = get_user_model().objects.filter(username=username, is_active=True).first()
            if not user or not user.check_password(password):
                raise ValidationError(translate_ui('Проверьте имя пользователя и пароль.'))
            data['user'] = user
        return data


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
                    raise ValidationError(confirmation_delivery_message(
                        translate_ui('Подтвердите адрес по ссылке из письма, затем войдите в аккаунт.'),
                    )) from None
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


class TrackAudioForm(forms.ModelForm):
    defer_waveform = False
    audio_types = {'.mp3': (MP3,), '.m4a': (MP4,), '.wav': (WAVE,),
                   '.ogg': (OggVorbis, OggOpus, OggFLAC, OggSpeex)}

    class Meta:
        model = Track
        fields = '__all__'

    def clean(self):
        cleaned = super().clean()
        upload = cleaned.get('audio_file')
        if self.errors or not isinstance(upload, UploadedFile):
            if self.instance.waveform_state and cleaned.get('moderation_status') == 'approved':
                self.add_error('moderation_status', translate_ui('Сначала подготовьте аудиофайл.'))
            return cleaned

        try:
            validate_audio_upload(upload)
            upload.seek(0)
            audio = AudioFile(upload)
            if not isinstance(audio, self.audio_types[Path(upload.name).suffix.lower()]):
                raise ValidationError(translate_ui('Не удалось прочитать аудиофайл. Проверьте его формат.'))
            self.audio_duration = audio.info.length
            if not isfinite(self.audio_duration) or not 0 < self.audio_duration <= 86400:
                raise ValidationError(translate_ui('Не удалось прочитать аудиофайл. Проверьте его формат.'))
            peaks = [] if self.defer_waveform else waveform_for_upload(upload, self.audio_duration)
        except ValidationError as error:
            self.add_error('audio_file', error)
        except (MutagenError, OSError, ValueError, EOFError, SubprocessError):
            self.add_error('audio_file', translate_ui('Аудиофайл повреждён или его формат не поддерживается.'))
        else:
            duration = max(1, round(self.audio_duration))
            self.instance.duration_seconds = duration
            if 'duration_seconds' in cleaned:
                cleaned['duration_seconds'] = duration
            self.instance.waveform_peaks = peaks
            self.instance.waveform_version = WAVEFORM_VERSION if peaks else 0
            self.instance.waveform_state = 'queued' if self.defer_waveform else ''
        finally:
            upload.seek(0)
        return cleaned


class TrackForm(StyledFormMixin, TrackAudioForm):
    defer_waveform = True
    audio_file = forms.FileField(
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
            ('', translate_ui('По умолчанию')),
            ('newest', translate_ui('Сначала новые')),
            ('popular', translate_ui('По прослушиваниям')),
            ('liked', translate_ui('По лайкам'))
        ],
        label=translate_ui('Сортировка')
    )

    def active_filter_count(self):
        count = sum(bool(self[name].value()) for name in (
            'genre', 'mood', 'tempo', 'release_year_from', 'release_year_to',
            'release_type', 'duration', 'has_lyrics', 'explicit',
        ))
        return count + (self['sort'].value() not in (None, '', 'newest'))

    def clean(self):
        data = super().clean()
        start, end = data.get('release_year_from'), data.get('release_year_to')
        if start and end and start > end:
            raise ValidationError(translate_ui('Начальный год не может быть больше конечного.'))
        return data


class ArtistTrackFilterForm(StyledFormMixin, forms.Form):
    search = forms.CharField(
        required=False, max_length=200, label=translate_ui('Название трека'),
        widget=forms.TextInput(attrs={'type': 'search'}),
    )
    genre = forms.ChoiceField(required=False, choices=[('', translate_ui('Все жанры')), *GENRES],
                              label=translate_ui('Жанр'))
    release_type = forms.ChoiceField(required=False, choices=[('', translate_ui('Любой релиз')), *ReleaseType.choices],
                                     label=translate_ui('Тип релиза'))
    sort = forms.ChoiceField(
        required=False, label=translate_ui('Сортировка'),
        choices=[('', translate_ui('По умолчанию')), ('newest', translate_ui('Сначала новые')),
                 ('popular', translate_ui('По прослушиваниям'))],
    )


class OwnTrackFilterForm(ArtistTrackFilterForm):
    visibility = forms.ChoiceField(
        required=False, label=translate_ui('Видимость'),
        choices=[('', translate_ui('Любая видимость')), ('public', translate_ui('В каталоге')),
                 ('hidden', translate_ui('Скрыты артистом'))],
    )
    status = forms.ChoiceField(required=False, label=translate_ui('Статус модерации'),
                               choices=[('', translate_ui('Любой статус')), *PublicationStatus.choices])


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
        tracks = Track.objects.filter(artist__user=user) if public else Track.objects.visible_to(user).filter(artist_hidden=False)
        if not public and self.instance.pk:
            tracks = Track.objects.filter(
                Q(pk__in=tracks.values('pk')) | Q(artist_hidden=True, contained_in=self.instance.pk),
            ).distinct()
            self.fields['tracks'].label_from_instance = lambda track: (
                translate_ui('Трек недоступен') if track.artist_hidden else str(track)
            )
        self.fields['tracks'].queryset = tracks.select_related('artist__user')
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
