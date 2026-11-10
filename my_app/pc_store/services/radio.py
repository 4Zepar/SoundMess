from collections import Counter
from datetime import timedelta
from math import log1p

from django.utils import timezone

from pc_store.models import RadioDislike, RadioListen, RadioPreferences, Track
from pc_store.selectors import track_cards


BATCH_SIZE = 8


def popularity(track):
    return log1p(track.plays_count + track.source_popularity)


def features(track):
    result = {('artist', track.artist_id), *(('tag', tag) for tag in track.tags)}
    if track.genre != 'other':
        result.add(('genre', track.genre))
    return result


def taste_for(user):
    taste = Counter()
    artists = set()
    disliked = set()
    if not user.is_authenticated:
        return taste, artists, disliked
    genres = RadioPreferences.objects.filter(user=user).values_list('genres', flat=True).first() or []
    taste.update({('genre', genre): 5 for genre in genres})
    for track in Track.objects.published().filter(likes=user).order_by('-pk')[:80]:
        artists.add(track.artist_id)
        taste.update({key: 5 for key in features(track)})
    cutoff = timezone.now() - timedelta(days=90)
    signals = RadioListen.objects.filter(
        user=user, created_at__gte=cutoff, track__in=Track.objects.published()
    ).select_related('track').order_by('-created_at')[:120]
    seen = set()
    for signal in signals:
        if signal.track_id in seen:
            continue
        seen.add(signal.track_id)
        weight = 2 if signal.result == 'completed' else -1
        taste.update({key: weight for key in features(signal.track)})
        if weight > 0:
            artists.add(signal.track.artist_id)
    for reaction in RadioDislike.objects.filter(user=user).select_related('track').order_by('-pk')[:120]:
        taste.update({key: -4 if key[0] == 'artist' else -1 for key in features(reaction.track)})
    disliked.update(RadioDislike.objects.filter(user=user).values_list('track_id', flat=True))
    return taste, artists, disliked


def recommend(user, *, mode='personal', genre='', seed=None, exclude=(), baseline=False):
    taste, known_artists, disliked = taste_for(user)
    seed_features = features(seed) if seed else set()
    candidates = list(track_cards(user, Track.objects.playable().listed()).exclude(pk__in=set(exclude) | disliked))
    if mode == 'genre':
        candidates = [track for track in candidates if track.genre == genre]
    candidates = [track for track in candidates if track.audio_url]

    def rank(track):
        match = features(track)
        personal = sum(taste[key] for key in match)
        similarity = sum(8 if key[0] == 'artist' else 5 if key[0] == 'genre' else 2
                         for key in match & seed_features)
        score = personal + similarity * 3 + popularity(track) / 5
        return (popularity(track) if baseline else score, track.pk)

    candidates.sort(key=rank, reverse=True)
    if baseline:
        return [(track, 'Популярное в каталоге') for track in candidates[:BATCH_SIZE]]

    selection = []
    last_artist = seed.artist_id if seed else None
    while candidates and len(selection) < BATCH_SIZE:
        different = [track for track in candidates if track.artist_id != last_artist] or candidates
        explore = len(selection) % 3 == 2 and bool(known_artists)
        unknown = [track for track in different if track.artist_id not in known_artists] if explore else []
        track = (unknown or different)[0]
        candidates.remove(track)
        last_artist = track.artist_id
        if unknown:
            reason = 'Новый для вас артист'
        elif features(track) & seed_features:
            reason = 'Похоже на исходный трек'
        elif mode == 'genre':
            reason = f'Жанр «{track.get_genre_display()}»'
        elif any(taste[key] > 0 for key in features(track)):
            reason = 'По вашим музыкальным предпочтениям'
        else:
            reason = 'Открытие из каталога'
        selection.append((track, reason))
    return selection
