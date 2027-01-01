import json
from collections import Counter
from datetime import timedelta
from functools import lru_cache
from math import copysign, log1p
from typing import NamedTuple
from zlib import crc32

from django.db.models import TextField
from django.db.models.functions import Cast
from django.utils import timezone
from django.utils.translation import gettext as _

from pc_store.constants import GENRES
from pc_store.models import (
    Follow, ListeningHistory, PlayEvent, RadioDislike, RadioListen, RadioPreferences, RadioStationFeedback, Track,
)
from pc_store.selectors import artist_playable_tracks


BATCH_SIZE = 8
RECENT_LIMIT = 35
REDUCED_ARTIST_INTERVAL = 4
RANK_VERSION = 4
RADIO_METRIC_RETENTION_DAYS = 30
FEATURE_WEIGHTS = {'artist': 1.5, 'genre': 2.2, 'tag': .55, 'mood': .75, 'tempo': .25}
FEATURE_FIELDS = ('artist', 'genre', 'tags', 'mood', 'tempo')
TRACK_FIELDS = tuple(f'track__{field}' for field in FEATURE_FIELDS)
COMMON_TAGS = {'voice', 'vocal', 'instrumental', 'acoustic', 'neutral'}
MOOD_TAGS = {'energetic', 'sad', 'happy', 'melancholic', 'peaceful', 'relax', 'neutral'}
GENRE_LABELS = dict(GENRES)


def feature_keys(artist, genre, tags, mood, tempo):
    # A primary genre or mood may also occur in the provider's raw tags.
    yield 'artist', artist
    if genre != 'other':
        yield 'genre', genre
    if mood:
        yield 'mood', mood
    if tempo:
        yield 'tempo', tempo
    for tag in dict.fromkeys(tags):
        if tag != genre and tag not in MOOD_TAGS:
            yield 'tag', tag


def features(track):
    return tuple(feature_keys(track.artist_id, track.genre, track.tags, track.mood, track.tempo))


@lru_cache(maxsize=4096)
def catalog_features(artist, genre, raw_tags, mood, tempo):
    # Only immutable metadata is shared. Reactions, availability and play counts stay live.
    return tuple(feature_keys(artist, genre, json.loads(raw_tags), mood, tempo))


def informative(key):
    kind, value = key
    return kind in ('genre', 'artist') or (kind == 'tag' and value not in COMMON_TAGS)


def feature_weight(key):
    if key[0] == 'tag' and key[1] in COMMON_TAGS:
        return .08
    if key == ('mood', 'neutral'):
        return .1
    return FEATURE_WEIGHTS[key[0]]


def station_profile(tracks):
    counts = Counter()
    total = 0
    for track in tracks.only(*FEATURE_FIELDS).order_by().iterator():
        counts.update(features(track))
        total += 1
    return {key: count / total for key, count in counts.items()}


def similar_artist_ids(artist, limit=6):
    tracks = Track.objects.playable()
    profile = station_profile(tracks.filter(artist=artist))
    identity = {key for key in profile if key[0] != 'artist' and informative(key)}
    if not identity:
        return []
    totals = Counter()
    counts = Counter()
    candidates = tracks.listed().exclude(artist=artist).only(*FEATURE_FIELDS)
    for track in candidates.order_by().iterator():
        match = features(track)
        counts[track.artist_id] += 1
        if identity.intersection(match):
            totals[track.artist_id] += sum(feature_weight(key) * profile.get(key, 0) for key in match)
    return sorted(totals, key=lambda pk: (-totals[pk] / counts[pk], -totals[pk], pk))[:limit]


def taste_for(user):
    taste = Counter()
    artists = set()
    disliked = set()
    if not user.is_authenticated:
        return taste, artists, disliked
    genres = RadioPreferences.objects.filter(user=user).values_list('genres', flat=True).first() or []
    taste.update({('genre', genre): 5 for genre in genres})
    artists.update(Follow.objects.filter(follower=user).order_by().values_list('artist_id', flat=True))
    taste.update({('artist', artist): 4 for artist in artists})
    # A like on an older release can be the listener's most recent signal.
    likes = Track.likes.through.objects.filter(user=user, track__in=Track.objects.published())
    for like in likes.select_related('track').only(*TRACK_FIELDS).order_by('-pk')[:80]:
        artists.add(like.track.artist_id)
        taste.update({key: 5 for key in features(like.track)})
    now = timezone.now()
    cutoff = now - timedelta(days=120)
    signals = RadioListen.objects.filter(
        user=user, created_at__gte=cutoff, track__in=Track.objects.published()
    ).select_related('track').only('created_at', 'result', *TRACK_FIELDS).order_by('-created_at', '-pk')[:120]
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
    reactions = RadioDislike.objects.filter(user=user)
    for reaction in reactions.select_related('track').only(*TRACK_FIELDS).order_by('-pk')[:120]:
        taste.update({key: -6 if key[0] == 'artist' else -2 for key in features(reaction.track)})
    disliked.update(reactions.values_list('track_id', flat=True))
    artists.update(PlayEvent.objects.filter(user=user).order_by().values_list('track__artist_id', flat=True).distinct())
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


class Candidate(NamedTuple):
    pk: int
    artist_id: int
    genre: str
    source_provider: str
    keys: tuple
    popularity: float


def candidate_pool(genre, blocked, defining):
    pool = artist_playable_tracks().listed().exclude(pk__in=blocked)
    if genre:
        pool = pool.filter(genre=genre)
    # Fetch compact rows instead of instantiating Track and FileField for the full catalog.
    rows = pool.order_by().values_list(
        'pk', 'artist_id', 'genre', 'source_provider', 'audio_file', 'plays_count', 'source_popularity',
        Cast('tags', TextField()), 'mood', 'tempo',
    )
    storage = Track._meta.get_field('audio_file').storage
    for pk, artist, genre, provider, audio, plays, external, tags, mood, tempo in rows.iterator():
        if not provider and not storage.exists(audio):
            continue
        keys = catalog_features(artist, genre, tags, mood, tempo)
        if defining and defining.isdisjoint(keys):
            continue
        yield Candidate(pk, artist, genre, provider, keys, log1p(plays + external))


def ranking_weights(taste, seed_features):
    # Context takes precedence on a station, even for listeners with a long history.
    personal = .35 if seed_features else 1
    weights = {}
    for key, value in taste.items():
        strength = copysign(min(log1p(abs(value)), 3), value)
        weights[key] = personal * feature_weight(key) * strength
    for key, fraction in seed_features.items():
        weights[key] = weights.get(key, 0) + 3 * feature_weight(key) * fraction
    return weights


def ranked_tracks(candidates, weights, recent_artists, last_week, session):
    # A session-specific tie breaker gives new starts variety without shuffling retries.
    salt = crc32(session.encode()) if session else None

    def score(track):
        result = .18 * track.popularity - 1.5 * (track.pk in last_week)
        if weights:
            result += sum(weights.get(key, 0) for key in track.keys)
        if recent_artists:
            result -= 2 * recent_artists[track.artist_id]
        if salt is not None:
            result += crc32(str(track.pk).encode(), salt) / 2**32 * (.65 if weights else 1)
        return result

    # Later adjustments are penalties only. The sorted score bounds every remaining candidate.
    return sorted(((score(t), t) for t in candidates), reverse=True)


def choose(ranked, last_artist, artist_counts, genre_counts, skip_artists=()):
    best = None
    best_score = float('-inf')
    for score, track in ranked:
        if score <= best_score:
            break
        if track.artist_id == last_artist or track.artist_id in skip_artists:
            continue
        adjusted = score - 2 * artist_counts[track.artist_id]
        if genre_counts is not None:
            adjusted -= .55 * genre_counts[track.genre]
        if adjusted > best_score:
            best, best_score = (score, track), adjusted
    return best


def reason_for(track, mode, seed_features, taste, discovery):
    if discovery:
        return _('Новый для вас артист')
    if any(key in seed_features and informative(key) for key in track.keys):
        if mode == 'artist':
            return _('В стиле выбранного артиста')
        if mode == 'album':
            return _('По звучанию релиза')
        return _('Похоже на исходный трек')
    if mode == 'genre':
        return _('Жанр «%(genre)s»') % {'genre': GENRE_LABELS.get(track.genre, track.genre)}
    if any(taste[key] > 0 and informative(key) for key in track.keys):
        return _('По вашим музыкальным предпочтениям')
    return _('Открытие из каталога')


def recommend(user, *, mode='personal', genre='', seed=None, profile=None, exclude=(), recent=(),
              last_artist=None, position=0, discovery=False, baseline=False, feedback=None, session=None):
    taste, known_artists, disliked = taste_for(user)
    if feedback is None:
        feedback = feedback_for(user, station_key(mode, genre, seed.pk if seed else None))
    excluded_tracks, less_artists = feedback
    seed_features = dict.fromkeys(features(seed), 1) if seed else (profile or {})
    defining = {key for key in seed_features if informative(key)} if mode in ('artist', 'album') else set()
    blocked = set(exclude) | disliked | excluded_tracks
    heard = set(recent)
    candidates = list(candidate_pool(genre if mode == 'genre' else '', blocked - heard, defining))
    recent_artists = Counter(t.artist_id for t in candidates if t.pk in heard)
    if blocked:
        candidates = [t for t in candidates if t.pk not in blocked]
    if less_artists:
        less_artists = less_artists.intersection(t.artist_id for t in candidates)
    mixed = bool(less_artists) and any(t.artist_id not in less_artists for t in candidates)
    if baseline or not mixed:
        candidates = avoid_recent(candidates, recent, heard)
    if baseline:
        candidates.sort(key=lambda t: (t.popularity, t.pk), reverse=True)
        return [(t, _('Популярное в каталоге')) for t in candidates[:BATCH_SIZE]]

    last_week = set()
    if user.is_authenticated:
        last_week = set(ListeningHistory.objects.filter(
            user=user, timestamp__gte=timezone.now() - timedelta(days=7)
        ).order_by().values_list('track_id', flat=True))
    weights = ranking_weights(taste, seed_features)
    ranked = ranked_tracks(candidates, weights, recent_artists, last_week, session)
    known_artists.update(recent_artists)
    rotation = select_tracks(
        ranked, known_artists, recent, less_artists, mixed,
        position=position, last_artist=last_artist or (seed.artist_id if seed else None),
        discovery=discovery, balance_genres=not taste and mode == 'personal',
    )
    return [(t, reason_for(t, mode, seed_features, taste, new and t.pk not in heard)) for t, new in rotation]


def select_tracks(ranked, known_artists, recent, less_artists, mixed, *, position, last_artist, discovery, balance_genres):
    heard = set(recent)
    artist_counts = Counter()
    genre_counts = Counter() if balance_genres else None
    exploration_interval = 2 if discovery else 3
    limit = max(1, BATCH_SIZE // REDUCED_ARTIST_INTERVAL) if less_artists and not mixed else BATCH_SIZE
    for slot in range(position + 1, position + limit + 1):
        rotation = ranked
        if mixed:
            allow_reduced = slot % REDUCED_ARTIST_INTERVAL == 0
            eligible = [t for _, t in ranked if allow_reduced or t.artist_id not in less_artists]
            allowed = {t.pk for t in avoid_recent(eligible, recent, heard)}
            rotation = [entry for entry in ranked if entry[1].pk in allowed]
        if not rotation:
            break
        explore = bool(known_artists) and slot % exploration_interval == 0
        args = (rotation, last_artist, artist_counts, genre_counts)
        choice = choose(*args, skip_artists=known_artists) if explore else None
        new = choice is not None
        choice = choice or choose(*args) or rotation[0]
        ranked.remove(choice)
        track = choice[1]
        last_artist = track.artist_id
        artist_counts[last_artist] += 1
        if genre_counts is not None:
            genre_counts[track.genre] += 1
        yield track, new
