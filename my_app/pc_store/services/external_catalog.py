import json
import os
import re
import socket
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from http.client import HTTPSConnection
from itertools import zip_longest
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPSHandler, Request, build_opener

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from pc_store.constants import EXTERNAL_CATALOG_LIMIT, MIN_ARTIST_TRACKS, PublicationStatus
from pc_store.models import Album, AlbumTrack, Artist, Track


MIN_AUDIUS_FOLLOWERS = 25


class CatalogError(Exception):
    pass


class CatalogConnection(HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = self.connect_socket

    @staticmethod
    def connect_socket(address, timeout, source_address):
        # On Windows a stalled IPv6 route can exhaust the whole search budget before IPv4 is tried.
        host, port = address
        try:
            endpoints = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
        except socket.gaierror:
            endpoints = []
        for _, _, _, _, endpoint in endpoints:
            try:
                connection = socket.create_connection(endpoint, min(timeout, 2), source_address)
            except OSError:
                continue
            connection.settimeout(timeout)
            return connection
        return socket.create_connection(address, timeout, source_address)


class CatalogHTTPSHandler(HTTPSHandler):
    def https_open(self, request):
        return self.do_open(CatalogConnection, request, context=self._context)


def get_json(url, params, *, timeout=15):
    request = Request(
        f'{url}?{urlencode(params, doseq=True)}',
        headers={'User-Agent': 'SoundMess-Diploma/1.0', 'Accept': 'application/json'},
    )
    try:
        opener = build_opener(CatalogHTTPSHandler()) if os.name == 'nt' else build_opener()
        with opener.open(request, timeout=timeout) as response:
            data = json.load(response)
    except HTTPError as error:
        raise CatalogError(f'Провайдер ответил HTTP {error.code}.') from error
    except (URLError, TimeoutError, ValueError) as error:
        raise CatalogError('Не удалось получить данные от провайдера.') from error
    if not isinstance(data, dict):
        raise CatalogError('Неожиданный формат ответа провайдера.')
    return data


def https(value):
    if not isinstance(value, str) or len(value) > 600 or any(ord(char) < 33 for char in value):
        return ''
    try:
        url = urlsplit(value)
        return value if url.scheme == 'https' and url.hostname and not url.username and not url.password else ''
    except ValueError:
        return ''


def number(value, limit=2**31 - 1):
    try:
        return max(0, min(limit, int(value)))
    except (ValueError, TypeError, OverflowError):
        return 0


def year(date):
    return number(str(date)[:4], 9999) or None


def genre_for(value):
    tag = str(value).lower()
    for genre, keywords in (
        ('phonk', ('phonk',)), ('indie', ('indie', 'alternative')),
        ('hiphop', ('hip hop', 'hip-hop', 'hiphop', 'rap', 'trap')),
        ('rock', ('rock', 'metal', 'punk')), ('jazz', ('jazz',)),
        ('classical', ('classical', 'orchestral')),
        ('electronic', ('electronic', 'house', 'techno', 'bass', 'garage', 'dubstep', 'edm', 'trance', 'dance')),
        ('pop', ('pop',)),
    ):
        if any(keyword in tag for keyword in keywords):
            return genre
    return 'other'


def tags_for(tags):
    return list(dict.fromkeys(
        tag.strip().lower()[:50] for tag in tags if isinstance(tag, str) and tag.strip()
    ))[:24]


@dataclass
class CatalogTrack:
    id: str
    title: str
    artist_id: str
    artist_name: str
    source: str
    stream: str
    artwork: str = ''
    artist_url: str = ''
    avatar: str = ''
    bio: str = ''
    album_id: str = ''
    album_title: str = ''
    album_url: str = ''
    genre: str = 'other'
    mood: str = ''
    tempo: str = ''
    tags: list = field(default_factory=list)
    license: str = ''
    duration: int = 0
    popularity: int = 0
    release_year: int | None = None
    explicit: bool = False
    artist_listed: bool = True
    artist_followers: int = 0

    @property
    def usable(self):
        return all((self.id, self.title, self.artist_id, self.artist_name, self.source, self.stream, self.duration))


class Audius:
    base = 'https://api.audius.co/v1'
    site = 'https://audius.co'
    app = {'app_name': 'SoundMessDiploma'}

    def rows(self, path, *, timeout=15, **params):
        rows = get_json(f'{self.base}/{path}', {**self.app, **params}, timeout=timeout).get('data')
        if not isinstance(rows, list):
            raise CatalogError('Audius не вернул список треков.')
        return rows

    def tracks(self, limit):
        groups = [
            self.rows('tracks/search', query=query, limit=min(100, max(16, limit // 3)))
            for query in ('indie', 'rock', 'hip hop', 'jazz', 'pop', 'classical')
        ]
        groups.append(self.rows('tracks/trending', time='month', limit=min(100, max(16, limit))))
        ranked = []
        for group in groups:
            tracks = (self.parse(row) for row in group)
            ranked.append(sorted(
                (item for item in tracks if item.usable and item.artist_listed),
                key=lambda item: (item.artist_followers, item.popularity), reverse=True,
            ))
        for group in zip_longest(*ranked):
            yield from (item for item in group if item is not None)

    def lookup(self, ids):
        return [self.parse(row) for row in self.rows('tracks', id=ids)]

    def search(self, query):
        def matches(value):
            return query.casefold() in str(value or '').casefold()

        results = self.search_rows([
            ('tracks/search', {'query': query, 'limit': 12}),
            ('users/search', {'query': query, 'limit': 10}),
            ('playlists/search', {'query': query, 'limit': 20, 'is_album': 'true'}),
        ])
        tracks = [
            row for row in results[0] if any(matches(value) for value in (
                row.get('title'), (row.get('user') or {}).get('name'),
                (row.get('album_backlink') or {}).get('playlist_name'),
            ))
        ]
        artists = [artist for artist in results[1] if matches(artist.get('name')) or matches(artist.get('handle'))]
        albums = [
            album for album in results[2] if album.get('is_album') and matches(album.get('playlist_name'))
        ][:1]
        users = {}
        for artist in [*artists, *((row.get('user') or {}) for row in albums + tracks)]:
            key = str(artist.get('id') or '')
            if (re.fullmatch('[A-Za-z0-9]+', key) and number(artist.get('track_count')) >= MIN_ARTIST_TRACKS
                    and number(artist.get('follower_count')) >= MIN_AUDIUS_FOLLOWERS):
                users.setdefault(key, artist)
        owners = sorted(users, key=lambda key: (
            matches(users[key].get('name')), number(users[key].get('follower_count')),
        ), reverse=True)[:3]
        followup = [(f'users/{key}/tracks', {'limit': 14}) for key in owners]
        for album in albums:
            key = str(album.get('id') or '')
            if re.fullmatch('[A-Za-z0-9]+', key):
                followup.append((f'playlists/{key}/tracks', {'limit': 14}))
        for group in self.search_rows(followup, tolerate_errors=True):
            tracks.extend(group)
        return [self.parse(row) for row in tracks]

    def search_rows(self, requests, *, tolerate_errors=False):
        if not requests:
            return []
        executor = ThreadPoolExecutor(max_workers=4)
        try:
            futures = [executor.submit(self.rows, path, timeout=5, **params) for path, params in requests]
            completed, _ = wait(futures, timeout=6)
            rows = []
            failures = []
            for future in futures:
                try:
                    if future not in completed:
                        raise CatalogError('Поиск Audius превысил время ожидания.')
                    rows.append(future.result())
                except CatalogError as error:
                    failures.append(error)
                    rows.append([])
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        if not tolerate_errors and len(failures) == len(requests):
            raise failures[0]
        return rows

    def url(self, path):
        return https(self.site + path) if isinstance(path, str) and path.startswith('/') else ''

    def parse(self, row):
        artist = row.get('user') or {}
        release = row.get('album_backlink') or {}
        key = str(row.get('id') or '')
        bpm = number(row.get('bpm'), 400)
        allowed = (
            row.get('is_available') is True and (row.get('access') or {}).get('stream') is True
            and not any(row.get(flag) for flag in (
                'is_stream_gated', 'is_unlisted', 'is_delete', 'is_scheduled_release', 'allowed_api_keys',
            ))
            and not artist.get('is_deactivated')
        )
        return CatalogTrack(
            id=key[:80], title=str(row.get('title') or '')[:200],
            artist_id=str(artist.get('id') or '')[:80], artist_name=str(artist.get('name') or '')[:200],
            source=self.url(row.get('permalink')),
            stream=f'{self.base}/tracks/{quote(key, safe="")}/stream?{urlencode(self.app)}'
            if allowed and re.fullmatch('[A-Za-z0-9]{1,80}', key) else '',
            artwork=https((row.get('artwork') or {}).get('480x480')),
            artist_url=self.url('/' + quote(str(artist.get('handle') or ''), safe='')),
            avatar=https((artist.get('profile_picture') or {}).get('480x480')),
            bio=str(artist.get('bio') or '')[:2000],
            album_id=str(release.get('playlist_id') or '')[:80],
            album_title=str(release.get('playlist_name') or '')[:200],
            album_url=self.url(release.get('permalink')),
            genre=genre_for(row.get('genre')),
            mood={'energetic': 'energetic', 'peaceful': 'relax', 'somber': 'sad',
                  'brooding': 'melancholic', 'upbeat': 'happy'}.get(str(row.get('mood')).lower(), ''),
            tempo=('slow' if bpm < 85 else 'medium' if bpm < 125 else 'fast') if bpm else '',
            tags=tags_for(str(row.get('tags') or '').split(',') + [row.get('genre'), row.get('mood')]),
            license=str(row.get('license') or '')[:300],
            duration=number(row.get('duration')), popularity=number(row.get('play_count')),
            release_year=year(row.get('release_date')),
            explicit=row.get('parental_warning_type') == 'explicit',
            artist_listed=number(artist.get('track_count')) >= MIN_ARTIST_TRACKS
            and number(artist.get('follower_count')) >= MIN_AUDIUS_FOLLOWERS,
            artist_followers=number(artist.get('follower_count')),
        )


class Jamendo:
    def __init__(self):
        self.key = os.environ.get('JAMENDO_CLIENT_ID')
        if not self.key:
            raise CatalogError('Укажите JAMENDO_CLIENT_ID приложения в окружении.')
        self.artist_counts = {}

    def rows(self, *, method='tracks', **params):
        options = {'track_type': 'both', 'include': 'musicinfo+licenses', 'audioformat': 'mp32'} if method == 'tracks' else {}
        payload = get_json(f'https://api.jamendo.com/v3.0/{method}/', {'client_id': self.key, **options, **params})
        headers = payload.get('headers') or {}
        rows = payload.get('results')
        if headers.get('status') != 'success' or not isinstance(rows, list):
            raise CatalogError(f"Jamendo не вернул каталог (код {number(headers.get('code'))}).")
        return rows

    def tracks(self, limit):
        groups = [
            self.rows(tags=tag, limit=min(100, max(12, limit // 3)), order='popularity_month')
            for tag in ('indie', 'rock', 'hiphop', 'jazz', 'pop', 'classical', 'electronic')
        ]
        # Check artists in batches as candidates are consumed, including artists with singles only.
        candidates = []
        for group in zip_longest(*groups):
            candidates.extend(self.parse(row) for row in group if row is not None)
            if len(candidates) >= 30:
                yield from self.curate(candidates)
                candidates.clear()
        yield from self.curate(candidates)

    def lookup(self, ids):
        return self.curate([self.parse(row) for row in self.rows(id='+'.join(ids), limit=len(ids))])

    def curate(self, tracks):
        missing = list(dict.fromkeys(item.artist_id for item in tracks if item.artist_id and item.artist_id not in self.artist_counts))
        for start in range(0, len(missing), 15):
            ids = missing[start:start + 15]
            artists = self.rows(method='artists/tracks', id='+'.join(ids), track_type='single+albumtrack', limit=len(ids))
            counts = {str(artist['id']): len(artist.get('tracks') or []) for artist in artists}
            self.artist_counts.update({artist_id: counts.get(artist_id, 0) for artist_id in ids})
        for item in tracks:
            item.artist_listed = self.artist_counts.get(item.artist_id, 0) >= MIN_ARTIST_TRACKS
        return tracks

    def parse(self, row):
        info = row.get('musicinfo') or {}
        raw_tags = info.get('tags') or {}
        genres = raw_tags.get('genres') or []
        license_url = https(str(row.get('license_ccurl') or '').replace('http://', 'https://', 1))
        if urlsplit(license_url).hostname != 'creativecommons.org':
            license_url = ''
        artist_id = str(row.get('artist_id') or '')[:80]
        album_id = str(row.get('album_id') or '')[:80]
        return CatalogTrack(
            id=str(row.get('id') or '')[:80], title=str(row.get('name') or '')[:200],
            artist_id=artist_id, artist_name=str(row.get('artist_name') or '')[:200],
            source=https(row.get('shareurl')), stream=https(row.get('audio')) if license_url else '',
            artwork=https(row.get('image')), artist_url=f'https://www.jamendo.com/artist/{quote(artist_id)}',
            album_id=album_id, album_title=str(row.get('album_name') or '')[:200],
            album_url=f'https://www.jamendo.com/album/{quote(album_id)}' if album_id else '',
            genre=genre_for(genres[0]) if genres else 'other',
            tempo={'low': 'slow', 'verylow': 'slow', 'medium': 'medium',
                   'high': 'fast', 'veryhigh': 'fast'}.get(info.get('speed'), ''),
            tags=tags_for(genres + (raw_tags.get('vartags') or []) + (raw_tags.get('instruments') or [])),
            license=license_url,
            duration=number(row.get('duration')),
            release_year=year(row.get('releasedate')),
        )


PROVIDERS = {'audius': Audius, 'jamendo': Jamendo}


@transaction.atomic
def save_track(provider, item, *, catalog_at=None):
    now = timezone.now()
    identity = {
        'external_name': item.artist_name, 'bio': item.bio,
        'source_url': item.artist_url, 'artwork_url': item.avatar,
        'catalog_listed': item.artist_listed,
    }
    artist, _ = Artist.objects.update_or_create(
        source_provider=provider, source_id=item.artist_id, defaults=identity,
        create_defaults={**identity, 'moderation_status': 'approved'},
    )
    has_album = bool(item.album_id and item.album_title and item.album_url)
    release_type = ('ep' if item.album_title.lower().endswith(' ep') else 'album') if has_album else 'single'
    metadata = {
        'artist': artist, 'title': item.title, 'source_url': item.source, 'stream_url': item.stream,
        'artwork_url': item.artwork, 'source_license': item.license, 'source_available': True,
        'source_popularity': item.popularity, 'duration_seconds': item.duration,
        'genre': item.genre, 'mood': item.mood, 'tempo': item.tempo, 'tags': item.tags,
        'release_type': release_type, 'release_year': item.release_year, 'is_explicit': item.explicit,
    }
    if catalog_at is not None:
        metadata['source_catalog_at'] = catalog_at
    track, created = Track.objects.update_or_create(
        source_provider=provider, source_id=item.id, defaults=metadata,
        create_defaults={**metadata, 'moderation_status': PublicationStatus.APPROVED, 'published_at': now},
    )
    existing = track.album_entries.filter(album__source_provider=provider)
    if has_album:
        album, _ = Album.objects.update_or_create(
            source_provider=provider, source_id=item.album_id,
            defaults={'title': item.album_title, 'source_url': item.album_url},
            create_defaults={
                'external_artist': artist, 'title': item.album_title, 'source_url': item.album_url,
                'artwork_url': item.artwork, 'release_type': release_type,
                'release_year': item.release_year, 'is_public': True,
                'moderation_status': PublicationStatus.APPROVED, 'published_at': now,
            },
        )
        existing.exclude(album=album).delete()
        if not existing.filter(album=album).exists():
            last = album.track_entries.aggregate(last=Max('position'))['last'] or 0
            AlbumTrack.objects.create(album=album, track=track, position=last + 1)
    else:
        existing.delete()
    return created


def select_batch(items, limit, established):
    by_artist = {}
    for item in items:
        if item.usable and item.artist_listed:
            by_artist.setdefault(item.artist_id, {}).setdefault(item.id, item)
    selected = []
    extras = []
    for artist_id, candidates in by_artist.items():
        minimum = 1 if artist_id in established else MIN_ARTIST_TRACKS
        if len(candidates) < minimum or len(selected) + minimum > limit:
            continue
        tracks = list(candidates.values())
        selected.extend(tracks[:minimum])
        extras.extend(tracks[minimum:])
    return (selected + extras)[:limit]


@transaction.atomic
def import_batch(provider, items):
    imported = 0
    now = timezone.now()
    for item in items:
        imported += save_track(provider, item, catalog_at=now)
    active = Track.objects.filter(source_catalog_at__isnull=False).exclude(source_provider='')
    overflow = list(active.order_by('-source_catalog_at', '-pk').values_list('pk', flat=True)[EXTERNAL_CATALOG_LIMIT:])
    Track.objects.filter(pk__in=overflow).update(source_catalog_at=None)
    return imported
