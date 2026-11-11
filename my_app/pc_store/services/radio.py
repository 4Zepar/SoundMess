from collections import Counter
from datetime import timedelta
from math import copysign, log1p

from django.utils import timezone
from django.utils.translation import gettext as _

from pc_store.models import ListeningHistory, RadioDislike, RadioListen, RadioPreferences, Track
from pc_store.selectors import track_cards


BATCH_SIZE = 8
FEATURE_WEIGHTS = {'artist': 2.2, 'genre': 1.8, 'tag': .55, 'mood': .85, 'tempo': .35}


def popularity(track):
    return log1p(track.plays_count + track.source_popularity)


def features(track):
    result = {('artist', track.artist_id), *(('tag', tag) for tag in track.tags)}
    if track.genre != 'other':
        result.add(('genre', track.genre))
    if track.mood:
        result.add(('mood', track.mood))
    if track.tempo:
        result.add(('tempo', track.tempo))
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
    now = timezone.now()
    cutoff = now - timedelta(days=120)
    signals = RadioListen.objects.filter(
        user=user, created_at__gte=cutoff, track__in=Track.objects.published()
    ).select_related('track').order_by('-created_at')[:120]
    seen = set()
    for signal in signals:
        if signal.track_id in seen:
            continue
        seen.add(signal.track_id)
        age_days = (now - signal.created_at).total_seconds() / 86400
        weight = (3 if signal.result == 'completed' else -2) * 2 ** (-age_days / 30)
        taste.update({key: weight for key in features(signal.track)})
        if weight > 0:
            artists.add(signal.track.artist_id)
    for reaction in RadioDislike.objects.filter(user=user).select_related('track').order_by('-pk')[:120]:
        taste.update({key: -6 if key[0] == 'artist' else -2 for key in features(reaction.track)})
    disliked.update(RadioDislike.objects.filter(user=user).values_list('track_id', flat=True))
    return taste, artists, disliked


def recommend(user, *, mode='personal', genre='', seed=None, exclude=(), baseline=False):
    taste, known_artists, disliked = taste_for(user)
    seed_features = features(seed) if seed else set()
    candidates = list(track_cards(user, Track.objects.playable().listed()).exclude(pk__in=set(exclude) | disliked))
    if mode == 'genre':
        candidates = [track for track in candidates if track.genre == genre]
    candidates = [track for track in candidates if track.audio_url]
    recent = set()
    if user.is_authenticated:
        recent = set(ListeningHistory.objects.filter(
            user=user, timestamp__gte=timezone.now() - timedelta(days=7)
        ).values_list('track_id', flat=True))

    def rank(track):
        match = features(track)
        personal = sum(
            FEATURE_WEIGHTS[key[0]] * copysign(log1p(abs(taste[key])), taste[key])
            for key in match
        )
        similarity = sum(FEATURE_WEIGHTS[key[0]] for key in match & seed_features)
        return personal + 3 * similarity + .18 * popularity(track) - 1.5 * (track.pk in recent)

    if baseline:
        candidates.sort(key=lambda track: (popularity(track), track.pk), reverse=True)
        return [(track, _('Популярное в каталоге')) for track in candidates[:BATCH_SIZE]]

    selection = []
    scores = {track.pk: rank(track) for track in candidates}
    artist_counts = Counter()
    last_artist = seed.artist_id if seed else None
    while candidates and len(selection) < BATCH_SIZE:
        different = [track for track in candidates if track.artist_id != last_artist] or candidates
        explore = len(selection) % 3 == 2 and bool(known_artists)
        unknown = [track for track in different if track.artist_id not in known_artists] if explore else []
        track = max(unknown or different, key=lambda item: (
            scores[item.pk] - 2 * artist_counts[item.artist_id], item.pk,
        ))
        candidates.remove(track)
        last_artist = track.artist_id
        artist_counts[last_artist] += 1
        if unknown:
            reason = _('Новый для вас артист')
        elif features(track) & seed_features:
            reason = _('Похоже на исходный трек')
        elif mode == 'genre':
            reason = _('Жанр «%(genre)s»') % {'genre': track.get_genre_display()}
        elif any(taste[key] > 0 for key in features(track)):
            reason = _('По вашим музыкальным предпочтениям')
        else:
            reason = _('Открытие из каталога')
        selection.append((track, reason))
    return selection
