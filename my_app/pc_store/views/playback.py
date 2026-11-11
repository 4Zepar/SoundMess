import mimetypes
import re

from django.utils.translation import gettext_lazy as translate_ui
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, F, Q, Value, When
from django.http import Http404, HttpResponse, JsonResponse, HttpResponseRedirect, StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_http_methods
from django.views.decorators.cache import never_cache

from pc_store.http import api_endpoint, json_body
from pc_store.models import PlayEvent, Track
from pc_store.selectors import player_track_data, track_cards


@never_cache
@api_endpoint(methods=('GET',), authenticated=False)
def track_info(request, track_id):
    track = get_object_or_404(Track.objects.visible_to(request.user).select_related('artist__user'), pk=track_id)
    album = track.contained_in.published().order_by('-published_at', 'pk').first()
    related = Track.objects.playable().listed().exclude(pk=track.pk).filter(
        Q(artist_id=track.artist_id) | Q(genre=track.genre)
    ).order_by(
        Case(When(artist_id=track.artist_id, then=Value(0)), default=Value(1)),
        (F('plays_count') + F('source_popularity')).desc(), '-pk',
    )
    return JsonResponse({
        'artist_url': track.artist.get_absolute_url(),
        'genre': track.get_genre_display(), 'year': track.release_year, 'lyrics': track.lyrics,
        'source': {'url': track.source_url, 'label': track.source_label} if track.source_url else None,
        'release': {'title': album.title, 'url': album.get_absolute_url()} if album else None,
        'related': [player_track_data(item) for item in track_cards(request.user, related)[:6] if item.audio_url],
    })


@api_endpoint(authenticated=False)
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


@require_http_methods(['GET', 'HEAD'])
def track_audio(request, track_id):
    track = get_object_or_404(Track.objects.visible_to(request.user), pk=track_id)
    if track.source_provider:
        if not track.source_available or not track.stream_url:
            raise Http404
        response = HttpResponseRedirect(track.stream_url)
        response['Cache-Control'] = 'no-store'
        return response
    if not track.audio_file:
        raise Http404
    try:
        size = track.audio_file.storage.size(track.audio_file.name)
    except (FileNotFoundError, OSError) as error:
        raise Http404 from error
    start, end, status = 0, size - 1, 200
    if 'Range' in request.headers:
        try:
            start, end = byte_range(request.headers['Range'], size)
        except (ValueError, OverflowError):
            return HttpResponse(
                status=416,
                headers={'Content-Range': f'bytes */{size}', 'Accept-Ranges': 'bytes'}
            )
        status = 206
    length = end - start + 1
    headers = {
        'Accept-Ranges': 'bytes',
        'Content-Length': str(length),
        'Cache-Control': 'private, max-age=0, must-revalidate',
        'X-Content-Type-Options': 'nosniff'
    }
    if status == 206:
        headers['Content-Range'] = f'bytes {start}-{end}/{size}'
    content_type = mimetypes.guess_type(track.audio_file.name)[0] or 'application/octet-stream'
    if request.method == 'HEAD':
        return HttpResponse(status=status, content_type=content_type, headers=headers)
    return StreamingHttpResponse(
        audio_chunks(track.audio_file, start, length),
        status=status,
        content_type=content_type,
        headers=headers
    )
