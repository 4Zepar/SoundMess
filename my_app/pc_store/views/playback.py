import mimetypes
import re
from pathlib import Path
from stat import S_ISREG
from urllib.parse import quote

from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation, ValidationError
from django.utils.translation import gettext_lazy as translate_ui
from django.db import transaction
from django.db.models import Case, F, Q, Value, When, Window
from django.db.models.functions import RowNumber
from django.http import Http404, HttpResponse, JsonResponse, HttpResponseRedirect, StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_http_methods
from django.views.decorators.cache import never_cache

from pc_store.http import api_endpoint, json_body
from pc_store.models import PlayEvent, Track
from pc_store.selectors import player_track_data, track_cards
from pc_store.services.playback_rechecks import FAILURE_REASONS, report_failure
from pc_store.services.rate_limits import actor_key


@never_cache
@api_endpoint(methods=('GET',), authenticated=False)
def track_info(request, track_id):
    track = get_object_or_404(track_cards(request.user, Track.objects.visible_to(request.user)), pk=track_id)
    album = track.contained_in.published().order_by('-published_at', 'pk').first()
    criteria = Q(artist_id=track.artist_id)
    if track.genre != 'other':
        criteria |= Q(genre=track.genre)
    popularity = (F('plays_count') + F('source_popularity')).desc()
    related = Track.objects.playable().listed().exclude(pk=track.pk).filter(criteria).annotate(
        artist_rank=Window(RowNumber(), partition_by=[F('artist_id')], order_by=[popularity, F('pk').desc()]),
    ).order_by(
        'artist_rank',
        Case(When(artist_id=track.artist_id, then=Value(0)), default=Value(1)),
        popularity, '-pk',
    )
    source = None
    if track.source_url and track.source_provider != 'audius':
        source = {'url': track.source_url, 'label': track.source_label}
    return JsonResponse({
        'track': player_track_data(track, countable=track.moderation_status == 'approved' and not track.artist_hidden and track.artist.moderation_status == 'approved'),
        'artist_url': track.artist.get_absolute_url(),
        'genre': track.get_genre_display(), 'year': track.release_year, 'lyrics': track.lyrics,
        'source': source,
        'release': {'title': album.title, 'url': album.get_absolute_url()} if album else None,
        'related': [player_track_data(item) for item in track_cards(request.user, related)[:6] if item.audio_url],
    })


@api_endpoint(authenticated=False, limit=('play', 90))
def record_play(request, track_id):
    data = json_body(request)
    token = data.get('playback_token')
    if not isinstance(token, str) or not token.strip() or len(token) > 64:
        raise ValidationError(translate_ui('Некорректный идентификатор прослушивания.'))
    track = get_object_or_404(Track.objects.playable(), pk=track_id)
    with transaction.atomic():
        event, created = PlayEvent.objects.get_or_create(
            playback_token=token,
            defaults={
                'track': track,
                'user': request.user if request.user.is_authenticated else None
            }
        )
        if event.track_id != track.pk:
            raise ValidationError(translate_ui('Идентификатор уже используется для другого трека.'))
        if created:
            Track.objects.filter(pk=track.pk).update(plays_count=F('plays_count') + 1)
    return JsonResponse({'status': 'counted' if created else 'already_counted'})


@api_endpoint(authenticated=False, limit=('playback-failure', 12))
def playback_failure(request, track_id):
    data = json_body(request)
    reason = data.get('reason')
    if data.keys() != {'reason'} or not isinstance(reason, str) or reason not in FAILURE_REASONS:
        raise ValidationError(translate_ui('Укажите тип ошибки воспроизведения.'), code='invalid_reason')
    report_failure(track_id, actor_key(request), reason)
    return JsonResponse({'status': 'accepted'}, status=202)


def byte_range(header, size):
    match = re.fullmatch(r'bytes=(\d*)-(\d*)', header or '')
    if not match or not any(match.groups()) or size <= 0:
        raise ValueError
    first, last = match.groups()
    if not first:
        length = int(last)
        if length <= 0:
            raise ValueError
        return max(0, size - length), size - 1
    start, end = int(first), min(int(last), size - 1) if last else size - 1
    if start >= size or start > end:
        raise ValueError
    return start, end


def audio_chunks(field, start, length):
    with field.storage.open(field.name, 'rb') as audio:
        audio.seek(start)
        while length > 0:
            chunk = audio.read(min(65536, length))
            if not chunk:
                break
            length -= len(chunk)
            yield chunk


def nginx_audio(field):
    music_root = Path(settings.MEDIA_ROOT).resolve() / 'music'
    path = Path(field.path).resolve(strict=True)
    relative = path.relative_to(music_root)
    info = path.stat()
    if not S_ISREG(info.st_mode):
        raise Http404
    return '/_soundmess_audio/' + quote(relative.as_posix()), info.st_size


@require_http_methods(['GET', 'HEAD'])
def track_audio(request, track_id):
    track = get_object_or_404(Track.objects.visible_to(request.user), pk=track_id)
    if track.source_provider:
        if not track.source_available or not track.stream_url:
            raise Http404
        response = HttpResponseRedirect(track.stream_url)
        response['Cache-Control'] = 'no-store'
        return response
    field = track.audio_file
    if not field:
        raise Http404
    redirect_path = None
    try:
        if settings.SOUNDMESS_NGINX_AUDIO:
            redirect_path, size = nginx_audio(field)
        else:
            size = field.size
    except (OSError, RuntimeError, ValueError, SuspiciousFileOperation) as error:
        raise Http404 from error
    headers = {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'}
    start, end, status = 0, size - 1, 200
    if 'Range' in request.headers:
        try:
            start, end = byte_range(request.headers['Range'], size)
        except (ValueError, OverflowError):
            return HttpResponse(
                status=416,
                headers={**headers, 'Content-Range': f'bytes */{size}', 'Accept-Ranges': 'bytes'}
            )
        status = 206
    content_type = mimetypes.guess_type(field.name)[0] or 'application/octet-stream'
    if redirect_path:
        return HttpResponse(
            headers={'X-Accel-Redirect': redirect_path},
            content_type=content_type,
        )
    length = end - start + 1
    headers.update({
        'Accept-Ranges': 'bytes',
        'Content-Length': str(length),
    })
    if status == 206:
        headers['Content-Range'] = f'bytes {start}-{end}/{size}'
    if request.method == 'HEAD':
        return HttpResponse(status=status, content_type=content_type, headers=headers)
    return StreamingHttpResponse(
        audio_chunks(field, start, length),
        status=status,
        content_type=content_type,
        headers=headers
    )
