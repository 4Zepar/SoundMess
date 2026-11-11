from django.utils.translation import gettext_lazy as translate_ui
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render

from pc_store.constants import GENRES
from pc_store.http import api_endpoint, integer, json_body
from pc_store.models import RadioDislike, RadioListen, RadioPreferences, Track
from pc_store.selectors import player_track_data
from pc_store.services.radio import recommend


def radio_page(request):
    user = request.user
    context = {'radio_genres': GENRES, 'preferred_genres': []}
    if user.is_authenticated:
        context.update({
            'preferred_genres': RadioPreferences.objects.filter(user=user).values_list('genres', flat=True).first() or [],
            'radio_likes': user.liked_tracks.count(),
            'radio_dislikes': RadioDislike.objects.filter(user=user).count(),
            'radio_completed': RadioListen.objects.filter(user=user, result='completed').count(),
        })
    return render(request, 'radio.html', context)


@api_endpoint(authenticated=False)
def batch(request):
    data = json_body(request)
    mode = data.get('mode', 'personal')
    genre = data.get('genre', '')
    if mode not in ('personal', 'genre', 'track'):
        raise ValidationError(translate_ui('Неизвестный режим радио.'))
    if mode == 'genre' and (not isinstance(genre, str) or genre not in dict(GENRES)):
        raise ValidationError(translate_ui('Выберите жанр из каталога.'))
    recent = data.get('exclude', [])
    if not isinstance(recent, list) or len(recent) > 60:
        raise ValidationError(translate_ui('Некорректный список очереди.'))
    excluded = {integer(item, translate_ui('Трек'), 1) for item in recent}
    seed = None
    if mode == 'track':
        seed = get_object_or_404(Track.objects.published(), pk=integer(data.get('seed'), translate_ui('Трек'), 1))
        excluded.add(seed.pk)
    selection = recommend(request.user, mode=mode, genre=genre, seed=seed, exclude=excluded)
    if not selection and len(recent) > 8:
        selection = recommend(request.user, mode=mode, genre=genre, seed=seed, exclude=set(recent[-8:]) | ({seed.pk} if seed else set()))
    return JsonResponse({'tracks': [player_track_data(track, reason=reason) for track, reason in selection]})


@api_endpoint()
def preferences(request):
    genres = json_body(request).get('genres')
    if not isinstance(genres, list) or len(genres) > len(GENRES) or any(
        not isinstance(genre, str) or genre not in dict(GENRES) for genre in genres
    ):
        raise ValidationError(translate_ui('Выберите жанры из каталога.'))
    genres = list(dict.fromkeys(genres))
    RadioPreferences.objects.update_or_create(user=request.user, defaults={'genres': genres})
    return JsonResponse({'genres': genres})


@api_endpoint()
def dislike(request, track_id):
    data = json_body(request)
    state = data.get('disliked')
    if not isinstance(state, bool):
        raise ValidationError(translate_ui('Укажите реакцию.'))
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
        raise ValidationError(translate_ui('Некорректное событие прослушивания.'))
    track = get_object_or_404(Track.objects.playable(), pk=track_id)
    event, created = RadioListen.objects.get_or_create(
        user=request.user, token=token, defaults={'track': track, 'result': result}
    )
    if event.track_id != track.pk:
        raise ValidationError(translate_ui('Событие уже связано с другим треком.'))
    return JsonResponse({'recorded': created})
