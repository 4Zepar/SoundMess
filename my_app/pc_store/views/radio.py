import re
from hashlib import sha256

from django.utils.translation import gettext_lazy as translate_ui
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import prefetch_related_objects
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.vary import vary_on_headers

from pc_store.constants import GENRES
from pc_store.http import api_endpoint, integer, json_body
from pc_store.models import Album, Artist, RadioDislike, RadioListen, RadioMetric, RadioPreferences, RadioStationFeedback, Track
from pc_store.selectors import artist_playable_tracks, player_track_data, release_covers, track_cards
from pc_store.services.radio import RANK_VERSION, RECENT_LIMIT, feedback_for, recommend, station_key, station_profile


@vary_on_headers('X-Requested-With')
def radio_page(request):
    user = request.user
    context = {
        'radio_genres': GENRES,
        'preferred_genres': [],
        'inline_radio_css': request.headers.get('X-Requested-With') != 'XMLHttpRequest',
    }
    if user.is_authenticated:
        context.update({
            'followed_artists': Artist.objects.public().filter(followers__follower=user).select_related('user__profile').order_by('-followers__created_at'),
            'preferred_genres': RadioPreferences.objects.filter(user=user).values_list('genres', flat=True).first() or [],
            'radio_likes': user.liked_tracks.count(),
            'radio_dislikes': RadioDislike.objects.filter(user=user).count(),
            'radio_completed': RadioListen.objects.filter(user=user, result='completed').count(),
        })
    return render(request, 'radio.html', context)


def resolve_station(user, data, *, default_mode=None):
    mode = data.get('mode', default_mode)
    genre = data.get('genre', '')
    if mode not in ('personal', 'genre', 'track', 'album', 'artist'):
        raise ValidationError(translate_ui('Неизвестный режим радио.'))
    if mode == 'genre' and (not isinstance(genre, str) or genre not in dict(GENRES)):
        raise ValidationError(translate_ui('Выберите жанр из каталога.'))
    source = None
    if mode == 'track':
        source = get_object_or_404(Track.objects.playable(), pk=integer(data.get('seed'), translate_ui('Трек'), 1))
    elif mode == 'artist':
        source = get_object_or_404(Artist.objects.public(), pk=integer(data.get('seed'), translate_ui('Артист'), 1))
    elif mode == 'album':
        source = get_object_or_404(Album.objects.visible_to(user), pk=integer(data.get('seed'), translate_ui('Альбом'), 1))
        if not source.is_public and source.owner_id != user.pk:
            raise Http404
    return mode, genre, source


@api_endpoint(authenticated=False)
def batch(request):
    data = json_body(request)
    mode, genre, source = resolve_station(request.user, data, default_mode='personal')
    excluded, recent = data.get('exclude', []), data.get('recent', [])
    if not isinstance(excluded, list) or len(excluded) > 1000 or not isinstance(recent, list) or len(recent) > RECENT_LIMIT:
        raise ValidationError(translate_ui('Некорректный список очереди.'))
    excluded = {integer(item, translate_ui('Трек'), 1) for item in excluded}
    recent = list(dict.fromkeys(integer(item, translate_ui('Трек'), 1) for item in recent))
    last_artist = integer(data['last_artist'], translate_ui('Артист'), 1) if data.get('last_artist') is not None else None
    position = integer(data.get('position', 0), translate_ui('Позиция'), maximum=1_000_000)
    discovery = data.get('discovery', False)
    if not isinstance(discovery, bool):
        raise ValidationError(translate_ui('Выберите режим новизны.'))
    seed = profile = None
    playable = Track.objects.playable()
    if mode == 'track':
        seed = source
        excluded.add(seed.pk)
    elif mode == 'artist':
        profile = station_profile(playable.filter(artist=source))
    elif mode == 'album':
        contents = playable.filter(likes=source.owner) if source.is_favorite_folder else playable.filter(contained_in=source)
        profile = station_profile(contents)
    if profile == {}:
        raise ValidationError(translate_ui('Для этой станции пока нет доступных треков.'))
    session = data.get('session')
    if session is not None and (not isinstance(session, str) or not re.fullmatch(r'[0-9a-f]{32}', session)):
        raise ValidationError(translate_ui('Некорректный идентификатор радио.'))
    number = integer(data.get('batch_number', 0), translate_ui('Порция'), maximum=1_000_000)
    excluded_tracks, less_artists = feedback_for(request.user, station_key(mode, genre, source.pk if source else None))
    selection = recommend(
        request.user, mode=mode, genre=genre, seed=seed, profile=profile, exclude=excluded, recent=recent,
        last_artist=last_artist, position=position, discovery=discovery, feedback=(excluded_tracks, less_artists),
        session=session,
    )
    # Recheck eligibility just for the selected artists before returning cards.
    artist_ids = {track.artist_id for track, _ in selection}
    tracks = artist_playable_tracks().listed(artist_ids=artist_ids).defer('lyrics', 'tags')
    cards = track_cards(request.user, tracks).prefetch_related(None).in_bulk(track.pk for track, _ in selection)
    missing_covers = [t for t in cards.values() if not t.artwork_url and not t.cover]
    if missing_covers:
        prefetch_related_objects(missing_covers, release_covers())
    selection = [(cards[track.pk], reason) for track, reason in selection if track.pk in cards]
    delivery = ''
    if session and selection:
        ids = ','.join(str(track.pk) for track, _ in selection)
        delivery = sha256(f'{session}:{number}:{ids}'.encode()).hexdigest()
        RadioMetric.objects.get_or_create(pk=delivery, defaults={'kind': 'batch', 'payload': {
            'session': sha256(session.encode()).hexdigest(), 'rank': RANK_VERSION, 'mode': mode,
            'discovery': discovery, 'tracks': [
                {'id': track.pk, 'position': position + index, 'provider': track.source_provider or 'local'}
                for index, (track, _) in enumerate(selection, start=1)
            ],
        }})
    return JsonResponse({
        'tracks': [player_track_data(track, reason=reason, envelope=track.waveform_peaks[::4]) for track, reason in selection],
        'recycled': any(track.pk in recent for track, _ in selection),
        'delivery': delivery,
        'feedback': {'less_artists': sorted(less_artists), 'seed_excluded': bool(seed and seed.pk in excluded_tracks)},
    })


@api_endpoint(authenticated=False, limit=('radio-metric', 90))
def metric(request):
    data = json_body(request)
    kind, delivery, attempt = (data.get(field) for field in ('event', 'delivery', 'attempt'))
    if kind not in ('started', 'completed', 'skipped', 'failed'):
        raise ValidationError(translate_ui('Некорректное событие прослушивания.'))
    if not isinstance(delivery, str) or not re.fullmatch(r'[0-9a-f]{64}', delivery):
        raise ValidationError(translate_ui('Некорректная порция радио.'))
    if not isinstance(attempt, str) or not re.fullmatch(r'[0-9a-f]{32}', attempt):
        raise ValidationError(translate_ui('Некорректное событие прослушивания.'))
    track_id = integer(data.get('track'), translate_ui('Трек'), 1)
    issue = get_object_or_404(RadioMetric, pk=delivery, kind='batch')
    if not any(track['id'] == track_id for track in issue.payload['tracks']):
        raise ValidationError(translate_ui('Трек отсутствует в порции радио.'))
    payload = {'delivery': delivery, 'attempt': sha256(attempt.encode()).hexdigest(), 'track': track_id}
    if kind == 'started':
        payload['delay_ms'] = integer(data.get('delay_ms'), translate_ui('Время старта'), maximum=120_000)
    key = sha256(f'{delivery}:{attempt}:{track_id}:{kind}'.encode()).hexdigest()
    _, created = RadioMetric.objects.get_or_create(pk=key, defaults={'kind': kind, 'payload': payload})
    return JsonResponse({'recorded': created})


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
def station_feedback(request, track_id):
    data = json_body(request)
    action, enabled = data.get('action'), data.get('enabled')
    if action not in ('less_artist', 'not_for_station') or not isinstance(enabled, bool):
        raise ValidationError(translate_ui('Укажите настройку станции.'))
    mode, genre, source = resolve_station(request.user, data)
    station = station_key(mode, genre, source.pk if source else None)
    track = get_object_or_404(Track.objects.playable().only('artist_id'), pk=track_id)
    target = {'user': request.user, 'station': station}
    if action == 'less_artist':
        target['artist_id'] = track.artist_id
    else:
        target['track_id'] = track.pk
    if enabled:
        RadioStationFeedback.objects.get_or_create(**target)
    else:
        RadioStationFeedback.objects.filter(**target).delete()
    return JsonResponse({'enabled': enabled})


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


@api_endpoint(limit=('radio-event', 90))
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
