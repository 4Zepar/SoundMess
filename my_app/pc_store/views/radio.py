from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404

from pc_store.constants import GENRES
from pc_store.http import api_endpoint, integer, json_body
from pc_store.models import RadioDislike, RadioListen, RadioPreferences, Track
from pc_store.services.radio import recommend


@api_endpoint(authenticated=False)
def batch(request):
    data = json_body(request)
    mode = data.get('mode', 'personal')
    genre = data.get('genre', '')
    if mode not in ('personal', 'genre', 'track'):
        raise ValidationError('Неизвестный режим радио.')
    if mode == 'genre' and (not isinstance(genre, str) or genre not in dict(GENRES)):
        raise ValidationError('Выберите жанр из каталога.')
    recent = data.get('exclude', [])
    if not isinstance(recent, list) or len(recent) > 60:
        raise ValidationError('Некорректный список очереди.')
    excluded = {integer(item, 'Трек', 1) for item in recent}
    seed = None
    if mode == 'track':
        seed = get_object_or_404(Track.objects.published(), pk=integer(data.get('seed'), 'Трек', 1))
        excluded.add(seed.pk)
    selection = recommend(request.user, mode=mode, genre=genre, seed=seed, exclude=excluded)
    if not selection and len(recent) > 8:
        selection = recommend(request.user, mode=mode, genre=genre, seed=seed, exclude=set(recent[-8:]) | ({seed.pk} if seed else set()))
    return JsonResponse({'tracks': [
        {
            'id': str(track.pk), 'title': track.title, 'artist': track.artist.name,
            'url': track.audio_url, 'cover': track.cover_url, 'detail': track.get_absolute_url(),
            'duration': track.duration_seconds or 0, 'liked': getattr(track, 'is_liked', False),
            'countable': True, 'reason': reason,
        }
        for track, reason in selection
    ]})


@api_endpoint()
def preferences(request):
    genres = json_body(request).get('genres')
    if not isinstance(genres, list) or len(genres) > len(GENRES) or any(
        not isinstance(genre, str) or genre not in dict(GENRES) for genre in genres
    ):
        raise ValidationError('Выберите жанры из каталога.')
    genres = list(dict.fromkeys(genres))
    RadioPreferences.objects.update_or_create(user=request.user, defaults={'genres': genres})
    return JsonResponse({'genres': genres})


@api_endpoint()
def dislike(request, track_id):
    data = json_body(request)
    state = data.get('disliked')
    if not isinstance(state, bool):
        raise ValidationError('Укажите реакцию.')
    track = get_object_or_404(Track.objects.published(), pk=track_id)
    with transaction.atomic():
        if state:
            RadioDislike.objects.get_or_create(user=request.user, track=track)
            track.likes.remove(request.user)
        else:
            RadioDislike.objects.filter(user=request.user, track=track).delete()
    return JsonResponse({'disliked': state, 'like_count': track.likes.count()})


@api_endpoint()
def listen(request, track_id):
    data = json_body(request)
    token = data.get('token')
    result = data.get('result')
    if not isinstance(token, str) or not token.strip() or len(token) > 64 or result not in ('completed', 'skipped'):
        raise ValidationError('Некорректное событие прослушивания.')
    track = get_object_or_404(Track.objects.playable(), pk=track_id)
    event, created = RadioListen.objects.get_or_create(
        user=request.user, token=token, defaults={'track': track, 'result': result}
    )
    if event.track_id != track.pk:
        raise ValidationError('Событие уже связано с другим треком.')
    return JsonResponse({'recorded': created})
