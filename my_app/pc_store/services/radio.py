from collections import Counter
from datetime import timedelta
from math import copysign, log1p

from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from pc_store.models import (
    ListeningHistory, PlayEvent, RadioDislike, RadioListen, RadioPreferences, RadioStationFeedback, Track,
)


BATCH_SIZE = 8
RECENT_LIMIT = 35
REDUCED_ARTIST_INTERVAL = 4
RANK_VERSION = 3
RADIO_METRIC_RETENTION_DAYS = 30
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


def station_profile(tracks):
    counts = Counter()
    total = 0
    for track in tracks.only('artist', 'genre', 'tags', 'mood', 'tempo').order_by().iterator():
        counts.update(features(track))
        total += 1
    return {key: count / total for key, count in counts.items()}


def similar_artist_ids(artist, limit=6):
    tracks = Track.objects.playable()
    profile = station_profile(tracks.filter(artist=artist))
    identity = {key for key in profile if key[0] in ('genre', 'tag')}
    if not identity:
        return []
    totals = Counter()
    counts = Counter()
    candidates = tracks.listed().exclude(artist=artist).only('artist', 'genre', 'tags', 'mood', 'tempo')
    for track in candidates.order_by().iterator():
        match = features(track)
        counts[track.artist_id] += 1
        if identity.intersection(match):
            totals[track.artist_id] += sum(FEATURE_WEIGHTS[key[0]] * profile.get(key, 0) for key in match)
    return sorted(totals, key=lambda pk: (-totals[pk] / counts[pk], -totals[pk], pk))[:limit]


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
    artists.update(PlayEvent.objects.filter(user=user).values_list('track__artist_id', flat=True).distinct())
    return taste, artists, disliked


def station_key(mode, genre='', seed_id=None):
    if mode == 'personal':
        return mode
    source = genre if mode == 'genre' else seed_id
    return f'{mode}:{source}' if source else None


def feedback_for(user, station):
    excluded_tracks, less_artists = set(), set()
    if user.is_authenticated and station:
        targets = RadioStationFeedback.objects.filter(user=user, station=station).values_list('track_id', 'artist_id')
        for track_id, artist_id in targets:
            if track_id is not None:
                excluded_tracks.add(track_id)
            else:
                less_artists.add(artist_id)
    return excluded_tracks, less_artists


def avoid_recent(tracks, recent, heard):
    fresh = [track for track in tracks if track.pk not in heard]
    if fresh or not tracks:
        return fresh
    # Keep at least one track available when this part of the catalog is small.
    window = min(8, len(tracks) - 1)
    protected = set(recent[-window:]) if window else set()
    return [track for track in tracks if track.pk not in protected]


def recommend(user, *, mode='personal', genre='', seed=None, profile=None, exclude=(), recent=(),
              last_artist=None, position=0, discovery=False, baseline=False, feedback=None):
    taste, known_artists, disliked = taste_for(user)
    if feedback is None:
        feedback = feedback_for(user, station_key(mode, genre, seed.pk if seed else None))
    excluded_tracks, less_artists = feedback
    seed_features = dict.fromkeys(features(seed), 1) if seed else (profile or {})
    pool = Track.objects.playable().listed().exclude(pk__in=set(exclude) | disliked | excluded_tracks).exclude(
        ~Q(source_provider='') & Q(stream_url=''),
    )
    if mode == 'genre':
        pool = pool.filter(genre=genre)
    candidates = [
        track for track in pool.only(
            'artist', 'genre', 'mood', 'tempo', 'tags', 'audio_file', 'source_provider', 'plays_count', 'source_popularity',
        ).order_by()
        if track.source_provider or track.audio_file.storage.exists(track.audio_file.name)
    ]
    if mode in ('artist', 'album') and profile:
        defining = {key for key in profile if key[0] in ('artist', 'genre', 'tag')}
        candidates = [track for track in candidates if not defining.isdisjoint(features(track))]
    heard = set(recent)
    artist_ids = {track.artist_id for track in candidates} if less_artists else set()
    reduced = bool(artist_ids & less_artists)
    mixed = reduced and bool(artist_ids - less_artists)
    if baseline or not mixed:
        candidates = avoid_recent(candidates, recent, heard)
    last_week = set()
    if user.is_authenticated:
        last_week = set(ListeningHistory.objects.filter(
            user=user, timestamp__gte=timezone.now() - timedelta(days=7)
        ).values_list('track_id', flat=True))

    def rank(track):
        base = .18 * popularity(track) - 1.5 * (track.pk in last_week)
        if not taste and not seed_features:
            return base
        match = features(track)
        personal = sum(
            FEATURE_WEIGHTS[key[0]] * copysign(log1p(abs(taste[key])), taste[key])
            for key in match
        )
        similarity = sum(FEATURE_WEIGHTS[key[0]] * seed_features.get(key, 0) for key in match)
        return personal + 3 * similarity + base

    if baseline:
        candidates.sort(key=lambda track: (popularity(track), track.pk), reverse=True)
        return [(track, _('Популярное в каталоге')) for track in candidates[:BATCH_SIZE]]

    selection = []
    scores = {track.pk: rank(track) for track in candidates}
    artist_counts = Counter()
    last_artist = last_artist or (seed.artist_id if seed else None)
    exploration_interval = 2 if discovery else 3
    # A small refill keeps the next batch open to alternatives when they are currently queued.
    limit = max(1, BATCH_SIZE // REDUCED_ARTIST_INTERVAL) if reduced and not mixed else BATCH_SIZE
    while candidates and len(selection) < limit:
        slot = position + len(selection) + 1
        rotation = candidates
        if mixed:
            if slot % REDUCED_ARTIST_INTERVAL:
                rotation = [track for track in candidates if track.artist_id not in less_artists]
                if not rotation:
                    break
            rotation = avoid_recent(rotation, recent, heard)
        different = [track for track in rotation if track.artist_id != last_artist] or rotation
        explore = slot % exploration_interval == 0 and known_artists
        unknown = [track for track in different if track.artist_id not in known_artists] if explore else []
        track = max(unknown or different, key=lambda item: (
            scores[item.pk] - 2 * artist_counts[item.artist_id], item.pk,
        ))
        candidates.remove(track)
        last_artist = track.artist_id
        artist_counts[last_artist] += 1
        if unknown and track.pk not in heard:
            reason = _('Новый для вас артист')
        elif not seed_features.keys().isdisjoint(features(track)):
            if mode == 'artist':
                reason = _('В стиле выбранного артиста')
            elif mode == 'album':
                reason = _('По звучанию релиза')
            else:
                reason = _('Похоже на исходный трек')
        elif mode == 'genre':
            reason = _('Жанр «%(genre)s»') % {'genre': track.get_genre_display()}
        elif any(taste[key] > 0 for key in features(track)):
            reason = _('По вашим музыкальным предпочтениям')
        else:
            reason = _('Открытие из каталога')
        selection.append((track, reason))
    return selection
