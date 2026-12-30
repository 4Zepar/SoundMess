from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as translate_ui

from pc_store.constants import PublicationStatus
from pc_store.models import Album, Artist, ModerationAction, Track


def require_approved_artist(user):
    try:
        artist = user.artist
    except Artist.DoesNotExist as error:
        raise ValidationError('Сначала подайте заявку артиста.') from error
    if artist.moderation_status != 'approved' or not user.is_active:
        raise ValidationError('Публикация доступна после одобрения заявки артиста.')
    return artist


def validate_release(album, tracks):
    if not album.is_public:
        return
    require_approved_artist(album.owner)
    if not tracks.exists():
        raise ValidationError('Добавьте хотя бы один трек.')
    if tracks.exclude(artist__user=album.owner).exists():
        raise ValidationError('В авторский релиз можно добавлять только свои треки.')
    if tracks.exclude(moderation_status=PublicationStatus.APPROVED).exists():
        raise ValidationError('Сначала дождитесь одобрения всех треков релиза.')
    if album.release_type == 'single' and tracks.count() != 1:
        raise ValidationError(translate_ui('Сингл должен содержать один трек.'))


def prepare_submission(instance, *, submit):
    instance.moderation_status = PublicationStatus.PENDING if submit else PublicationStatus.DRAFT
    instance.moderation_note = ''
    instance.reviewed_at = None
    instance.reviewed_by = None
    instance.published_at = None


def validate_audio_quota(artist, track_id, upload):
    owned = Track.objects.filter(artist=artist, source_provider='').exclude(pk=track_id)
    if owned.count() >= settings.SOUNDMESS_ARTIST_TRACK_LIMIT:
        raise ValidationError(translate_ui('Достигнут лимит треков артиста.'))
    total = upload.size
    for track in owned.exclude(audio_file='').only('audio_file'):
        try:
            total += track.audio_file.size
        except FileNotFoundError:
            continue
        if total > settings.SOUNDMESS_ARTIST_AUDIO_BYTES:
            break
    if total > settings.SOUNDMESS_ARTIST_AUDIO_BYTES:
        raise ValidationError(translate_ui('Недостаточно места для аудиофайла.'))


@transaction.atomic
def review_content(instance, *, actor, decision, note=''):
    instance = type(instance).objects.select_for_update().get(pk=instance.pk)
    owner_id = instance.owner_id if isinstance(instance, Album) else instance.artist.user_id
    if owner_id == actor.pk:
        raise ValidationError('Свой материал должен проверить другой администратор.')
    if decision not in {'approved', 'rejected', 'hidden'}:
        raise ValidationError('Неизвестное решение.')
    if decision in {'rejected', 'hidden'} and not note.strip():
        raise ValidationError(translate_ui('Укажите причину решения.'))
    if decision == 'hidden' and instance.moderation_status != 'approved':
        raise ValidationError('Скрыть можно только опубликованный материал.')
    if decision in {'approved', 'rejected'} and instance.moderation_status not in {'pending', 'hidden'}:
        raise ValidationError('Материал должен быть отправлен на проверку.')
    if decision == 'approved':
        if not settings.PUBLICATION_ENABLED:
            raise ValidationError(translate_ui('Публикация временно приостановлена.'))
        if instance.source_provider:
            if isinstance(instance, Album) and not instance.tracks.exists():
                raise ValidationError('В источнике релиза пока нет треков.')
            if not isinstance(instance, Album) and not instance.audio_url:
                raise ValidationError('Провайдер больше не даёт доступ к этому треку.')
        elif isinstance(instance, Album):
            validate_release(instance, instance.tracks.all())
        else:
            require_approved_artist(instance.artist.user)
            if instance.waveform_state:
                raise ValidationError(translate_ui('Сначала подготовьте аудиофайл.'))
            if not instance.audio_file or not instance.audio_file.storage.exists(instance.audio_file.name):
                raise ValidationError('Аудиофайл отсутствует. Попросите артиста загрузить его заново.')
    instance.moderation_status = decision
    instance.moderation_note = note.strip()
    instance.reviewed_by = actor
    instance.reviewed_at = timezone.now()
    if decision == 'approved':
        instance.published_at = timezone.now()
    instance.save(
        update_fields=[
            'moderation_status',
            'moderation_note',
            'reviewed_by',
            'reviewed_at',
            'published_at'
        ]
    )
    ModerationAction.objects.create(
        actor=actor,
        target_type=instance._meta.model_name,
        target_id=instance.pk,
        action=decision,
        note=note
    )
    return instance
