from decimal import Decimal
from html import unescape
from uuid import uuid4

from django.utils.translation import gettext_lazy as translate_ui
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Exists, OuterRef, Q
from django.urls import reverse
from django.utils import timezone

from .constants import EQ_FREQUENCIES, GENRES, MIN_ARTIST_TRACKS, MOODS, SITE_LANGUAGES, SITE_THEMES, TEMPOS, PublicationStatus, ReleaseType


class ContentQuerySet(models.QuerySet):
    def published(self):
        query = self.filter(moderation_status=PublicationStatus.APPROVED)
        if self.model._meta.model_name == 'track':
            return query.filter(artist__in=Artist.objects.public(), artist_hidden=False)
        query = query.filter(is_public=True).filter(
            Q(owner__artist__moderation_status='approved', owner__is_active=True)
            | Q(external_artist__in=Artist.objects.public())
        )
        return query.filter(tracks__artist_hidden=False).exclude(
            tracks__in=Track.objects.exclude(moderation_status=PublicationStatus.APPROVED)
        ).distinct()

    def playable(self):
        return self.published().exclude(
            Q(source_provider='', audio_file='') | Q(source_available=False)
        )

    def listed(self, *, artist_ids=None):
        artists = Artist.objects.listed()
        if artist_ids is not None:
            artists = artists.filter(pk__in=artist_ids)
        if self.model._meta.model_name == 'track':
            return self.filter(artist__in=artists).filter(Q(source_provider='') | Q(source_catalog_at__isnull=False))
        return self.filter(Q(external_artist__isnull=True) | Q(
            external_artist__in=artists,
            tracks__source_catalog_at__isnull=False,
        )).distinct()

    def visible_to(self, user):
        from .permissions import can_manage_users

        if can_manage_users(user):
            return self
        public = Q(pk__in=self.published().values('pk'))
        if user.is_authenticated and user.is_active:
            owner = 'artist__user' if self.model._meta.model_name == 'track' else 'owner'
            return self.filter(public | Q(**{owner: user}))
        return self.filter(public)

    def in_library(self, user):
        return self.filter(Q(pk__in=self.visible_to(user).values('pk')) | Q(artist_hidden=True))


class ModeratedContent(models.Model):
    moderation_status = models.CharField(
        max_length=10,
        choices=PublicationStatus.choices,
        default=PublicationStatus.DRAFT,
        db_index=True
    )
    moderation_note = models.TextField(blank=True, max_length=2000)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+'
    )
    published_at = models.DateTimeField(null=True, blank=True, db_index=True)

    objects = ContentQuerySet.as_manager()

    class Meta:
        abstract = True


class BetaInvite(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    expires_at = models.DateTimeField(db_index=True)
    used_at = models.DateTimeField(null=True)


class Authenticator(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE)
    secret = models.CharField(max_length=255)
    last_counter = models.BigIntegerField(default=-1)
    recovery_hashes = models.JSONField(default=list)
    version = models.UUIDField(default=uuid4, editable=False)


class Profile(models.Model):
    ROLE_CHOICES = [('listener', translate_ui('Слушатель')), ('artist', translate_ui('Артист'))]
    LIBRARY_VIEWS = [('covers', translate_ui('Обложки')), ('list', translate_ui('Список'))]
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default='listener')
    bio = models.TextField(blank=True, verbose_name=translate_ui('О себе'), max_length=2000)
    avatar = models.ImageField(upload_to='avatars/', blank=True, null=True)
    language = models.CharField(max_length=2, choices=SITE_LANGUAGES, default='ru')
    accent = models.CharField(max_length=10, default='orange')
    theme = models.CharField(max_length=5, choices=SITE_THEMES, default='dark')
    library_view = models.CharField(max_length=6, choices=LIBRARY_VIEWS, default='covers')
    equalizer = models.JSONField(default=dict, blank=True)

    @property
    def library_views(self):
        views = dict.fromkeys(LibrarySectionView.Section.values, self.library_view)
        views.update(self.section_views.values_list('section', 'view'))
        return views

    @property
    def playback_equalizer(self):
        bands = self.equalizer.get('bands', [])
        if len(bands) == 6:
            low, low_mid, mid, voice, presence, treble = bands
            bands = [low, low_mid, mid, 0, voice, presence, 0, treble, 0, 0]
        elif len(bands) != len(EQ_FREQUENCIES):
            bands = [0] * len(EQ_FREQUENCIES)
        return {'enabled': self.equalizer.get('enabled', False), 'bands': bands, 'level': self.equalizer.get('level', 0)}

    @property
    def favorite_album(self):
        return self.user.albums.filter(is_favorite_folder=True).first()

    def __str__(self):
        return str(self.user)


class LibrarySectionView(models.Model):
    class Section(models.TextChoices):
        FAVORITES = 'favorites', translate_ui('Любимое')
        PLAYLISTS = 'playlists', translate_ui('Плейлисты')
        SAVED = 'saved', translate_ui('Сохранённые релизы')
        HISTORY = 'history', translate_ui('История')
        PINS = 'pins', translate_ui('Закреплённое')

    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='section_views')
    section = models.CharField(max_length=10, choices=Section)
    view = models.CharField(max_length=6, choices=Profile.LIBRARY_VIEWS)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('profile', 'section'), name='unique_profile_library_section'),
        ]


class CatalogSource(models.Model):
    source_provider = models.CharField(max_length=20, blank=True)
    source_id = models.CharField(max_length=80, blank=True)
    source_url = models.URLField(max_length=600, blank=True)
    artwork_url = models.URLField(max_length=600, blank=True)

    class Meta:
        abstract = True
        constraints = [
            models.UniqueConstraint(
                fields=['source_provider', 'source_id'],
                condition=~Q(source_provider=''),
                name='%(class)s_unique_catalog_source',
            ),
        ]

    @property
    def source_label(self):
        return {'audius': 'Audius', 'jamendo': 'Jamendo'}.get(self.source_provider, '')


class ArtistQuerySet(models.QuerySet):
    def public(self):
        return self.filter(moderation_status='approved').filter(
            Q(user__is_active=True) | Q(user__isnull=True, source_provider__in=('audius', 'jamendo'))
        )

    def listed(self):
        qualifying_track = Track.objects.filter(
            artist_id=OuterRef('pk'), moderation_status=PublicationStatus.APPROVED,
            source_available=True, source_catalog_at__isnull=False,
        ).exclude(stream_url='').order_by()[MIN_ARTIST_TRACKS - 1:MIN_ARTIST_TRACKS]
        return self.filter(catalog_listed=True).filter(Q(source_provider='') | Exists(qualifying_track))


class Artist(CatalogSource):
    MODERATION_STATUS_CHOICES = [
        ('pending', translate_ui('На проверке')),
        ('approved', translate_ui('Одобрен')),
        ('rejected', translate_ui('Отклонён'))
    ]
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True)
    external_name = models.CharField(max_length=200, blank=True)
    catalog_listed = models.BooleanField(default=True)
    bio = models.TextField(blank=True, max_length=2000, verbose_name=translate_ui('Об артисте'))
    is_premium = models.BooleanField(default=False)
    moderation_status = models.CharField(
        max_length=10,
        choices=MODERATION_STATUS_CHOICES,
        default='pending',
        db_index=True
    )
    moderation_note = models.TextField(blank=True, max_length=2000)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    objects = ArtistQuerySet.as_manager()

    @property
    def name(self):
        return self.user.username if self.user_id else unescape(self.external_name)

    @property
    def avatar_url(self):
        from .templatetags.music import image_url
        return image_url(self.user.profile.avatar) if self.user_id else self.artwork_url

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse('artist_detail', args=[self.pk])


class Track(ModeratedContent, CatalogSource):
    RELEASE_TYPE_CHOICES = ReleaseType.choices
    artist = models.ForeignKey(Artist, on_delete=models.CASCADE, related_name='tracks')
    title = models.CharField(max_length=200, verbose_name=translate_ui('Название'))
    audio_file = models.FileField(upload_to='music/', verbose_name=translate_ui('Аудиофайл'))
    cover = models.ImageField(upload_to='covers/', blank=True, verbose_name=translate_ui('Обложка'))
    genre = models.CharField(max_length=50, choices=GENRES, default='rock', verbose_name=translate_ui('Жанр'))
    plays_count = models.PositiveIntegerField(default=0)
    release_date = models.DateField(auto_now_add=True)
    created_at = models.DateTimeField(default=timezone.now)
    release_year = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name=translate_ui('Год выпуска'))
    release_type = models.CharField(
        max_length=10,
        choices=ReleaseType.choices,
        default=ReleaseType.SINGLE,
        verbose_name=translate_ui('Тип релиза')
    )
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    waveform_peaks = models.JSONField(default=list, blank=True, editable=False)
    waveform_version = models.PositiveSmallIntegerField(default=0, editable=False)
    waveform_state = models.CharField(max_length=10, blank=True, editable=False)
    artist_hidden = models.BooleanField(default=False, editable=False)
    mood = models.CharField(max_length=50, choices=MOODS, blank=True, verbose_name=translate_ui('Настроение'))
    tempo = models.CharField(max_length=10, choices=TEMPOS, blank=True, verbose_name=translate_ui('Темп'))
    lyrics = models.TextField(blank=True, max_length=30000, verbose_name=translate_ui('Текст песни'))
    is_explicit = models.BooleanField(default=False, verbose_name=translate_ui('Содержит ненормативную лексику'))
    likes = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name='liked_tracks', blank=True)
    stream_url = models.URLField(max_length=600, blank=True)
    source_license = models.CharField(max_length=300, blank=True)
    source_available = models.BooleanField(default=True)
    source_catalog_at = models.DateTimeField(null=True, blank=True, db_index=True)
    source_popularity = models.PositiveIntegerField(default=0)
    tags = models.JSONField(default=list, blank=True)

    class Meta(CatalogSource.Meta):
        ordering = ['-published_at', '-pk']
        indexes = [
            models.Index(fields=['moderation_status', '-published_at'], name='track_mod_pub_idx'),
            models.Index(fields=['artist', 'moderation_status', 'source_available'], name='track_artist_catalog_idx'),
        ]

    def __str__(self):
        return f'{self.artist} — {self.title}'

    def get_absolute_url(self):
        return reverse('comment_page', args=[self.pk])

    @property
    def cover_url(self):
        from .templatetags.music import image_url
        own = self.artwork_url or image_url(self.cover)
        if own:
            return own
        for album in getattr(self, 'cover_releases', ()):
            cover = album.cover_url
            if cover:
                return cover
        return ''

    @property
    def audio_url(self):
        if self.source_provider:
            return reverse('track_audio', args=[self.pk]) if self.source_available and self.stream_url else ''
        if not self.audio_file or not self.audio_file.storage.exists(self.audio_file.name):
            return ''
        return reverse('track_audio', args=[self.pk])


class Album(ModeratedContent, CatalogSource):
    title = models.CharField(max_length=200, verbose_name=translate_ui('Название'))
    description = models.TextField(blank=True, max_length=2000, verbose_name=translate_ui('Описание'))
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='albums', null=True, blank=True
    )
    external_artist = models.ForeignKey(
        Artist, on_delete=models.CASCADE, related_name='external_releases', null=True, blank=True
    )
    tracks = models.ManyToManyField(Track, through='AlbumTrack', related_name='contained_in', blank=True)
    is_favorite_folder = models.BooleanField(default=False)
    is_public = models.BooleanField(default=False, verbose_name=translate_ui('Публичный релиз'))
    release_type = models.CharField(
        max_length=10,
        choices=ReleaseType.choices,
        default=ReleaseType.ALBUM,
        verbose_name=translate_ui('Тип релиза')
    )
    release_year = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name=translate_ui('Год выпуска'))
    created_at = models.DateTimeField(auto_now_add=True)
    cover = models.ImageField(upload_to='album_covers/', blank=True, null=True, verbose_name=translate_ui('Обложка'))
    saved_by = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name='saved_albums', blank=True)

    class Meta(CatalogSource.Meta):
        ordering = ['-created_at', '-pk']
        constraints = [*CatalogSource.Meta.constraints,
            models.UniqueConstraint(
                fields=['owner'],
                condition=Q(is_favorite_folder=True),
                name='one_favorite_folder_per_user'
            )
        ]

    def __str__(self):
        return self.title

    @property
    def artist_name(self):
        return self.external_artist.name if self.external_artist_id else self.owner.username

    @property
    def cover_url(self):
        from .templatetags.music import image_url
        return self.artwork_url or image_url(self.cover)

    def get_absolute_url(self):
        return reverse('album_detail', args=[self.pk])


class Follow(models.Model):
    follower = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='artist_follows'
    )
    artist = models.ForeignKey(Artist, on_delete=models.CASCADE, related_name='followers')
    created_at = models.DateTimeField(auto_now_add=True)

    def clean(self):
        super().clean()
        if self.artist_id and self.follower_id and Artist.objects.filter(
            pk=self.artist_id, user_id=self.follower_id,
        ).exists():
            raise ValidationError({'follower': translate_ui('Нельзя подписаться на самого себя.')})

    class Meta:
        ordering = ['-created_at']
        constraints = [models.UniqueConstraint(fields=['follower', 'artist'], name='unique_artist_follow')]


class LibraryPin(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='library_pins')
    position = models.PositiveBigIntegerField(default=0)
    track = models.ForeignKey(Track, null=True, blank=True, on_delete=models.CASCADE)
    album = models.ForeignKey(Album, null=True, blank=True, on_delete=models.CASCADE)
    artist = models.ForeignKey(Artist, null=True, blank=True, on_delete=models.CASCADE)

    class Meta:
        ordering = ['-position', '-pk']
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(track__isnull=False, album__isnull=True, artist__isnull=True)
                    | Q(track__isnull=True, album__isnull=False, artist__isnull=True)
                    | Q(track__isnull=True, album__isnull=True, artist__isnull=False)
                ),
                name='pin_one_item',
            ),
            models.UniqueConstraint(fields=['user', 'track'], name='pin_unique_track'),
            models.UniqueConstraint(fields=['user', 'album'], name='pin_unique_album'),
            models.UniqueConstraint(fields=['user', 'artist'], name='pin_unique_artist'),
        ]


class AlbumTrack(models.Model):
    album = models.ForeignKey(Album, on_delete=models.CASCADE, related_name='track_entries')
    track = models.ForeignKey(Track, on_delete=models.CASCADE, related_name='album_entries')
    position = models.PositiveIntegerField()

    class Meta:
        db_table = 'pc_store_album_tracks'
        ordering = ['position']
        constraints = [
            models.UniqueConstraint(fields=['album', 'track'], name='uniq_album_track'),
            models.UniqueConstraint(fields=['album', 'position'], name='uniq_album_track_position'),
        ]


class Comment(models.Model):
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='track_comments'
    )
    track = models.ForeignKey(Track, on_delete=models.CASCADE, related_name='comments')
    parent = models.ForeignKey(
        'self',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='replies'
    )
    text = models.TextField(max_length=1000)
    timestamp_seconds = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    is_hidden = models.BooleanField(default=False)

    class Meta:
        ordering = ['created_at', 'pk']


class ListeningHistory(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='history')
    track = models.ForeignKey(Track, on_delete=models.CASCADE)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-timestamp', '-pk']
        indexes = [
            models.Index(fields=['user', '-timestamp'], name='listenhist_user_ts_idx'),
            models.Index(fields=['track', 'timestamp'], name='listenhist_track_ts_idx'),
        ]


class PlayEvent(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='play_events'
    )
    track = models.ForeignKey(Track, on_delete=models.CASCADE, related_name='play_events')
    playback_token = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['track', 'created_at'], name='playevent_track_created_idx'),
            models.Index(fields=['user', 'created_at'], name='playevent_user_created_idx'),
        ]


class Wallet(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='wallet')
    balance_cents = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(balance_cents__gte=0), name='wallet_balance_non_negative'),
        ]

    @property
    def balance_usd(self):
        return Decimal(self.balance_cents) / 100


class Donation(models.Model):
    STATUS_CHOICES = [('succeeded', translate_ui('Успешно')), ('failed', translate_ui('Отклонён')), ('refunded', translate_ui('Возвращён'))]
    donor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name='donations_sent'
    )
    artist = models.ForeignKey(Artist, null=True, on_delete=models.SET_NULL, related_name='donations_received')
    amount_cents = models.PositiveIntegerField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='succeeded')
    idempotency_key = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def amount_usd(self):
        return Decimal(self.amount_cents) / 100

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [
            models.UniqueConstraint(fields=['donor', 'idempotency_key'], name='uniq_donor_idempotency_key'),
            models.CheckConstraint(condition=Q(amount_cents__gt=0), name='donation_amount_positive'),
        ]


class WalletTransaction(models.Model):
    class Type(models.TextChoices):
        TOPUP = 'topup', translate_ui('Пополнение')
        DONATION_OUT = 'donation_out', translate_ui('Донат (списание)')
        DONATION_IN = 'donation_in', translate_ui('Донат (начисление)')
        WITHDRAWAL = 'withdrawal', translate_ui('Вывод')

    wallet = models.ForeignKey(Wallet, on_delete=models.CASCADE, related_name='transactions')
    type = models.CharField(max_length=20, choices=Type.choices)
    donation = models.ForeignKey(
        Donation, null=True, blank=True, on_delete=models.PROTECT, related_name='transactions',
    )
    amount_cents = models.IntegerField()
    balance_after_cents = models.PositiveIntegerField()
    description = models.CharField(max_length=200)
    operation_key = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [
            models.UniqueConstraint(fields=['wallet', 'operation_key'], name='uniq_wallet_operation_key'),
            models.CheckConstraint(condition=~Q(amount_cents=0), name='wallettx_amount_non_zero'),
        ]

    @property
    def amount_usd(self):
        return Decimal(self.amount_cents) / 100

    @property
    def balance_after_usd(self):
        return Decimal(self.balance_after_cents) / 100


class ModerationAction(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    target_type = models.CharField(max_length=30)
    target_id = models.PositiveBigIntegerField()
    action = models.CharField(max_length=30)
    note = models.TextField(blank=True, max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        permissions = [
            ('manage_accounts', 'Управление пользователями и балансами')
        ]


class CatalogSync(models.Model):
    provider = models.CharField(max_length=20)
    kind = models.CharField(max_length=10, default='sync')
    started_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True)
    imported = models.PositiveIntegerField(default=0)
    updated = models.PositiveIntegerField(default=0)
    unavailable = models.PositiveIntegerField(default=0)
    unverified = models.PositiveIntegerField(default=0)
    failure = models.CharField(max_length=16, blank=True)
    error = models.TextField(blank=True)


class BackgroundJob(models.Model):
    key = models.CharField(max_length=100, primary_key=True)
    kind = models.CharField(max_length=12)
    state = models.CharField(max_length=12, default='pending')
    due_at = models.DateTimeField(default=timezone.now)
    payload = models.JSONField(default=dict)

    class Meta:
        indexes = [models.Index(fields=['state', 'due_at'])]


class RequestBudget(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    hits = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(db_index=True)


class ContentReport(models.Model):
    reporter = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    track = models.ForeignKey(Track, on_delete=models.CASCADE)
    comment = models.ForeignKey(Comment, null=True, blank=True, on_delete=models.CASCADE)
    reason = models.CharField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['reporter', 'track'], condition=Q(comment__isnull=True),
                                    name='unique_track_report'),
            models.UniqueConstraint(fields=['reporter', 'comment'], condition=Q(comment__isnull=False),
                                    name='unique_comment_report'),
        ]


class RadioMetric(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    kind = models.CharField(max_length=12, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    payload = models.JSONField(default=dict)


class RadioPreferences(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    genres = models.JSONField(default=list, blank=True)


class RadioDislike(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    track = models.ForeignKey(Track, on_delete=models.CASCADE)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'track'], name='radio_unique_dislike')]


class RadioStationFeedback(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    station = models.CharField(max_length=64)
    track = models.ForeignKey(Track, null=True, blank=True, on_delete=models.CASCADE)
    artist = models.ForeignKey(Artist, null=True, blank=True, on_delete=models.CASCADE)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(track__isnull=False, artist__isnull=True) | Q(track__isnull=True, artist__isnull=False),
                name='radio_station_one_target',
            ),
            models.UniqueConstraint(fields=['user', 'station', 'track'], name='radio_station_unique_track'),
            models.UniqueConstraint(fields=['user', 'station', 'artist'], name='radio_station_unique_artist'),
        ]


class RadioListen(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    track = models.ForeignKey(Track, on_delete=models.CASCADE)
    token = models.CharField(max_length=64)
    result = models.CharField(max_length=10)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'token'], name='radio_unique_listen')]
        indexes = [models.Index(fields=['user', '-created_at'])]


class AccountConfirmation(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='confirmation')
    purpose = models.CharField(max_length=12)
    email = models.EmailField()
    password_hash = models.CharField(max_length=128, blank=True)
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    sent_at = models.DateTimeField()


class PlaybackFailure(models.Model):
    track = models.ForeignKey(Track, on_delete=models.CASCADE)
    listener_key = models.CharField(max_length=64)
    reason = models.CharField(max_length=12)
    reported_at = models.DateTimeField(db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['track', 'listener_key'], name='unique_playback_failure_listener'),
        ]
