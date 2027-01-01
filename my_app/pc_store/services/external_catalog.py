import json
import os
import re
import socket
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from http.client import HTTPException, HTTPSConnection
from itertools import batched, zip_longest
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from django.db import connection, transaction
from django.db.models import F, Max
from django.utils import timezone

from pc_store.constants import EXTERNAL_CATALOG_LIMIT, MIN_ARTIST_TRACKS, PublicationStatus
from pc_store.models import Album, AlbumTrack, Artist, BackgroundJob, Track


MIN_AUDIUS_FOLLOWERS = 25
JAMENDO_GENRES = ('indie', 'rock', 'hiphop', 'jazz', 'pop', 'classical', 'electronic')


class CatalogError(Exception):
    def __init__(self, message, *, kind='provider', status=None):
        self.kind = kind
        self.status = status
        super().__init__(message)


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
            raw = response.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise CatalogError('Ответ провайдера превышает допустимый объём.', kind='partial')
            data = json.loads(raw)
    except HTTPError as error:
        raise CatalogError(f'Провайдер ответил HTTP {error.code}.', status=error.code) from error
    except (TimeoutError, URLError) as error:
        if isinstance(getattr(error, 'reason', error), TimeoutError):
            raise CatalogError('Провайдер не ответил вовремя.', kind='timeout') from error
        raise CatalogError('Провайдер недоступен.') from error
    except (HTTPException, OSError, ValueError) as error:
        raise CatalogError('Ответ провайдера не удалось прочитать.', kind='partial') from error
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


def creative_commons(value):
    value = str(value or '')
    if value.startswith('http://'):
        value = 'https://' + value[7:]
    url = https(value)
    parsed = urlsplit(url)
    license_path = r'/(?:licenses/(?:by|by-sa|by-nd|by-nc|by-nc-sa|by-nc-nd)/(?:[1-4]\.0|2\.5)|publicdomain/zero/1\.0)(?:/[a-z]{2})?/?'
    if parsed.netloc in {'creativecommons.org', 'www.creativecommons.org'} and re.fullmatch(license_path, parsed.path):
        return url
    return ''


def year(date):
    match = re.match(r'^([1-9]\d{3})(?:-|$)', str(date))
    return int(match[1]) if match else None


def genre_for(value):
    tag = re.sub(r'[\s_-]+', '', str(value).casefold())
    if tag in {'rap', 'trap', 'rapcore', 'trapmusic', 'gangstarap', 'cloudrap', 'chillhop'}:
        return 'hiphop'
    for genre, keywords in (
        ('phonk', ('phonk',)), ('indie', ('indie', 'alternative')),
        ('hiphop', ('hiphop',)),
        ('rock', ('rock', 'metal', 'punk')), ('jazz', ('jazz',)),
        ('classical', ('classical', 'orchestral')),
        ('electronic', ('electronic', 'house', 'techno', 'bass', 'garage', 'dubstep', 'edm', 'trance', 'dance')),
        ('pop', ('pop',)),
    ):
        if any(keyword in tag for keyword in keywords):
            return genre
    if tag in {'ambient', 'chillout', 'downtempo', 'synthwave', 'electro', 'triphop', 'dnb'}:
        return 'electronic'
    if tag in {'baroque', 'symphonic', 'chambermusic'}:
        return 'classical'
    if tag in {'bebop', 'swing'}:
        return 'jazz'
    return 'other'


def tags_for(tags):
    return list(dict.fromkeys(
        ' '.join(tag.casefold().split())[:50] for tag in tags if isinstance(tag, str) and tag.strip()
    ))[:24]


MOOD_TAGS = {
    'happy': 'happy', 'joyful': 'happy', 'cheerful': 'happy',
    'sad': 'sad', 'sadness': 'sad',
    'melancholic': 'melancholic', 'melancholy': 'melancholic', 'nostalgic': 'melancholic',
    'energetic': 'energetic', 'upbeat': 'energetic',
    'peaceful': 'relax', 'relax': 'relax', 'relaxing': 'relax', 'calm': 'relax',
    'neutral': 'neutral',
}


def mood_for(tags):
    moods = {MOOD_TAGS[tag] for tag in tags if tag in MOOD_TAGS}
    if len(moods) > 1:
        moods.discard('neutral')
    return next(iter(moods)) if len(moods) == 1 else ''


def jamendo_metadata(info):
    info = info if isinstance(info, dict) else {}
    raw = info.get('tags')
    raw = raw if isinstance(raw, dict) else {}

    def group(name):
        values = raw.get(name)
        return tags_for(values) if isinstance(values, list) else []

    genres, descriptions, instruments = group('genres'), group('vartags'), group('instruments')
    mood_reported = bool(descriptions)
    primary = next((tag for tag in genres if tag in JAMENDO_GENRES or tag == 'phonk'), None)
    genre = primary or next((key for key in map(genre_for, genres) if key != 'other'), 'other')
    voice = info.get('vocalinstrumental')
    if voice in ('vocal', 'instrumental') and not {'vocal', 'instrumental'}.intersection(descriptions):
        descriptions.append(voice)
    speed = str(info.get('speed')).strip().lower()
    tempo = {'low': 'slow', 'verylow': 'slow', 'medium': 'medium',
             'high': 'fast', 'veryhigh': 'fast'}.get(speed, '')
    return {
        'genre': genre, 'mood': mood_for(descriptions), 'tempo': tempo,
        'tags': tags_for(genres + descriptions + instruments),
        'genre_reported': bool(genres), 'mood_reported': mood_reported,
        'tags_reported': all(isinstance(raw.get(key), list) for key in ('genres', 'vartags', 'instruments')),
    }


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
    waveform_peaks: list = field(default_factory=list)
    removed: bool = False
    album_reported: bool = True
    album_artwork: str = ''
    artist_listing_reported: bool = True
    genre_reported: bool = True
    mood_reported: bool = True
    tags_reported: bool = True

    @property
    def usable(self):
        return not self.removed and all((self.id, self.title, self.artist_id, self.artist_name, self.source, self.stream, self.duration))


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
        return [self.parse(row) for batch in batched(ids, 30) for row in self.rows('tracks', id=list(batch))]

    def confirm_removed(self, track):
        if not re.fullmatch('[A-Za-z0-9]{1,80}', track.source_id):
            return False
        try:
            get_json(f'{self.base}/tracks/{track.source_id}', self.app, timeout=3)
        except CatalogError as error:
            return error.status in {404, 410}
        return False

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
        access = row.get('access') or {}
        restrictions = [row.get(flag) for flag in ('is_stream_gated', 'is_unlisted', 'is_delete', 'is_scheduled_release')]
        restrictions.append(artist.get('is_deactivated'))
        api_keys = row.get('allowed_api_keys')
        removed = (
            row.get('is_available') is False or access.get('stream') is False
            or any(flag is True for flag in restrictions)
            or api_keys is True or (isinstance(api_keys, list) and bool(api_keys))
        )
        allowed = (
            row.get('is_available') is True and access.get('stream') is True
            and all(flag is None or flag is False for flag in restrictions)
            and (api_keys is None or api_keys is False or api_keys == [])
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
            album_reported='album_backlink' in row,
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
            artist_listing_reported=all(str(artist.get(field)).isdecimal() for field in ('track_count', 'follower_count')),
            artist_followers=number(artist.get('follower_count')),
            removed=removed,
        )


class Jamendo:
    # The API accepts 50 values per parameter, even though a response can contain 200 rows.
    max_ids = 50

    def __init__(self):
        self.key = os.environ.get('JAMENDO_CLIENT_ID')
        if not self.key:
            raise CatalogError('Укажите JAMENDO_CLIENT_ID приложения в окружении.')
        self.artist_track_ids = {}
        self.artist_avatars = {}

    def rows(self, *, method='tracks', timeout=15, **params):
        options = (
            {'include': 'musicinfo+licenses', 'audioformat': 'mp32', 'type': 'single+albumtrack'}
            if method == 'tracks' else {}
        )
        # Jamendo can return a successful but empty response for the same query.
        for _ in range(3):
            payload = get_json(
                f'https://api.jamendo.com/v3.0/{method}/',
                {'client_id': self.key, **options, **params}, timeout=timeout,
            )
            headers = payload.get('headers') or {}
            rows = payload.get('results')
            if not isinstance(headers, dict) or headers.get('status') != 'success':
                code = number(headers.get('code')) if isinstance(headers, dict) else 0
                raise CatalogError(f"Jamendo не вернул каталог (код {code}).", kind='rate_limit' if code == 6 else 'provider')
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise CatalogError('Jamendo вернул неполный ответ.', kind='partial')
            if 'results_count' in headers and number(headers['results_count']) != len(rows):
                raise CatalogError('Количество записей Jamendo не совпало с ответом.', kind='partial')
            if rows:
                return rows
        return []

    def tracks(self, limit, *, exclude_artists=None):
        genres = JAMENDO_GENRES
        # Leave room for artists who appear in several genres or have too few eligible tracks.
        artists_per_genre = (limit - 1) // (len(genres) * MIN_ARTIST_TRACKS) + 3
        if exclude_artists is None:
            groups = [
                self.rows(tags=genre, groupby='artist_id', limit=artists_per_genre, order='popularity_month')
                for genre in genres
            ]
        else:
            groups = [self.new_artists(genre, artists_per_genre, exclude_artists) for genre in genres]
        seeds = []
        previous = {}
        for group in zip_longest(*groups):
            for row in group:
                if row is None:
                    continue
                key = str(row.get('id') or '')
                if key and previous.get(key) != row:
                    previous[key] = row
                    seeds.append(self.parse(row))
        return self.expand(seeds)

    def new_artists(self, genre, count, excluded):
        # A repeated extension should move past the same top artists, even for small batches.
        size = min(100, max(30, count * 2))
        found = {}
        seen = set()
        for offset in range(0, len(excluded) + count + size, size):
            rows = self.rows(tags=genre, groupby='artist_id', limit=size, offset=offset, order='popularity_month')
            before = len(seen)
            for row in rows:
                artist = str(row.get('artist_id') or '')
                seen.add(artist)
                if artist and artist not in excluded and artist not in found and self.parse(row).usable:
                    found[artist] = row
                    if len(found) == count:
                        return list(found.values())
            if len(rows) < size or len(seen) == before:
                break
        return list(found.values())

    def search(self, query):
        needle = query.casefold()
        seeds = []
        artists = set()
        for row in self.rows(search=query, limit=24, timeout=5):
            item = self.parse(row)
            if not item.usable or not any(
                needle in value.casefold() for value in (item.title, item.artist_name, item.album_title)
            ):
                continue
            if len(artists) == 4 and item.artist_id not in artists:
                continue
            artists.add(item.artist_id)
            seeds.append(item)
        return self.expand(seeds, timeout=5)

    def expand(self, seeds, *, timeout=15):
        tracks = {item.id: item for item in self.curate(seeds, timeout=timeout) if item.usable and item.artist_listed}
        artists = dict.fromkeys(item.artist_id for item in tracks.values())
        extra_ids = []
        for artist_id in artists:
            discography = self.artist_track_ids[artist_id]
            extra_ids.extend([track_id for track_id in discography if track_id not in tracks][:MIN_ARTIST_TRACKS + 2])
        for item in self.lookup(extra_ids, timeout=timeout):
            if item.artist_id in artists:
                tracks.setdefault(item.id, item)
        return list(tracks.values())

    def lookup(self, ids, *, timeout=15):
        rows = {}
        for batch in batched(dict.fromkeys(ids), self.max_ids):
            wanted = set(batch)
            for row in self.rows(id='+'.join(batch), limit=len(batch), timeout=timeout):
                key = str(row.get('id') or '')
                if key in wanted:
                    rows[key] = row
        return self.curate([self.parse(row) for row in rows.values()], timeout=timeout)

    def confirm_removed(self, track):
        stream = https(track.stream_url)
        parsed = urlsplit(stream)
        if parsed.netloc != 'prod-1.storage.jamendo.com' or parsed.path != '/':
            return False
        # An omitted item or a refused download is not proof that its stream was taken down.
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None

        try:
            with build_opener(NoRedirect(), CatalogHTTPSHandler()).open(Request(stream, method='HEAD'), timeout=3):
                return False
        except HTTPError as error:
            return error.code in {404, 410}
        except (OSError, URLError, ValueError):
            return False

    def curate(self, tracks, *, timeout=15):
        missing = list(dict.fromkeys(
            item.artist_id for item in tracks
            if item.usable and item.artist_id not in self.artist_track_ids
        ))
        for start in range(0, len(missing), 15):
            ids = missing[start:start + 15]
            artists = self.rows(
                method='artists/tracks', id='+'.join(ids), track_type='single+albumtrack',
                limit=len(ids), timeout=timeout,
            )
            discographies = {}
            avatars = {}
            for artist in artists:
                artist_id = str(artist.get('id') or '')
                rows = artist.get('tracks')
                if artist_id in ids and isinstance(rows, list):
                    discographies[artist_id] = tuple(dict.fromkeys(
                        str(track['id']) for track in rows if isinstance(track, dict) and track.get('id')
                    ))
                    avatars[artist_id] = https(artist.get('image'))
            if discographies.keys() != set(ids):
                raise CatalogError('Jamendo вернул неполный список артистов.', kind='partial')
            self.artist_track_ids.update(discographies)
            self.artist_avatars.update(avatars)
        for item in tracks:
            item.artist_listed = len(self.artist_track_ids.get(item.artist_id, ())) >= MIN_ARTIST_TRACKS
            item.avatar = self.artist_avatars.get(item.artist_id, '')
        return tracks

    def parse(self, row):
        raw_license = row.get('license_ccurl')
        license_url = creative_commons(raw_license)
        declared_license = https(re.sub(r'^http://', 'https://', raw_license)) if isinstance(raw_license, str) else ''
        artist_id = str(row.get('artist_id') or '')[:80]
        album_id = str(row.get('album_id') or '')[:80]
        return CatalogTrack(
            id=str(row.get('id') or '')[:80], title=str(row.get('name') or '')[:200],
            artist_id=artist_id, artist_name=str(row.get('artist_name') or '')[:200],
            source=https(row.get('shareurl')), stream=https(row.get('audio')) if license_url else '',
            artwork=https(row.get('image')), artist_url=f'https://www.jamendo.com/artist/{quote(artist_id)}',
            album_id=album_id, album_title=str(row.get('album_name') or '')[:200],
            album_url=f'https://www.jamendo.com/album/{quote(album_id)}' if album_id else '',
            album_reported='album_id' in row, album_artwork=https(row.get('album_image')),
            **jamendo_metadata(row.get('musicinfo')),
            license=license_url,
            duration=number(row.get('duration')),
            release_year=year(row.get('releasedate')),
            waveform_peaks=self.waveform(row.get('waveform')),
            removed=bool(declared_license) and not license_url,
        )

    @staticmethod
    def waveform(raw):
        if not isinstance(raw, str) or len(raw) > 32_768:
            return []
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            return []
        peaks = data.get('peaks') if isinstance(data, dict) else None
        if not isinstance(peaks, list) or not all(type(peak) is int and 0 <= peak <= 100 for peak in peaks):
            return []
        count = min(256, len(peaks))
        return [
            max(peaks[index * len(peaks) // count:(index + 1) * len(peaks) // count]) / 100
            for index in range(count)
        ]


DEFAULT_PROVIDER = 'jamendo'
PROVIDERS = {'audius': Audius, DEFAULT_PROVIDER: Jamendo}


def _lock_catalog_writer():
    if connection.vendor == 'sqlite':
        # Reserve the SQLite writer before reading. A NULL primary key never matches a job.
        BackgroundJob.objects.filter(pk__isnull=True).update(state=F('state'))
    else:
        # Serialize creation of absent source IDs as well as changes to existing ones.
        BackgroundJob.objects.select_for_update().get_or_create(
            pk='catalog:lock', defaults={'kind': 'lock', 'state': 'lock'},
        )


def _sync_rows(model, provider, metadata, create_defaults):
    """Merge provider-owned fields by source ID, applying publication defaults only on insert."""
    fields = {name for values in metadata.values() for name in values}
    queryset = model.objects.select_for_update().filter(source_provider=provider, source_id__in=metadata)
    records = {row.source_id: row for row in queryset.only('source_id', *fields).order_by('pk')}
    created = {}
    updated = set()
    changes = defaultdict(list)
    for key, values in metadata.items():
        row = records.get(key)
        if row is None:
            initial = {**create_defaults(key), **values}
            row = model(source_provider=provider, source_id=key, **initial)
            created[key] = records[key] = row
            continue
        changed = tuple(name for name, value in values.items() if getattr(row, name) != value)
        if changed:
            for name in changed:
                setattr(row, name, values[name])
            changes[changed].append(row)
            updated.add(key)
    model.objects.bulk_create(list(created.values()))
    if created and not connection.features.can_return_rows_from_bulk_insert:
        records.update((row.source_id, row) for row in model.objects.filter(
            source_provider=provider, source_id__in=created,
        ).only('source_id'))
    for changed, rows in changes.items():
        model.objects.bulk_update(rows, changed)
    return records, set(created), updated


def _sync_album_entries(provider, desired):
    """Keep retained positions and append new tracks without touching listeners' playlists."""
    entries = AlbumTrack.objects.filter(track_id__in=desired, album__source_provider=provider)
    removed = []
    retained = set()
    changed = set()
    for pk, track_id, album_id in entries.order_by().values_list('pk', 'track_id', 'album_id'):
        if album_id == desired[track_id]:
            retained.add(track_id)
        else:
            removed.append(pk)
            changed.add(track_id)
    if removed:
        AlbumTrack.objects.filter(pk__in=removed).delete()
    missing = [(track_id, album_id) for track_id, album_id in desired.items() if album_id and track_id not in retained]
    if missing:
        album_ids = {album_id for _, album_id in missing}
        positions = dict(AlbumTrack.objects.filter(album_id__in=album_ids).order_by()
                         .values_list('album_id').annotate(last=Max('position')))
        new_entries = []
        for track_id, album_id in missing:
            positions[album_id] = positions.get(album_id, 0) + 1
            new_entries.append(AlbumTrack(track_id=track_id, album_id=album_id, position=positions[album_id]))
            changed.add(track_id)
        AlbumTrack.objects.bulk_create(new_entries)
    return changed


def _reconcile_tracks(provider, items, *, catalog_at=None):
    by_id = {}
    for item in items:
        if provider == 'jamendo' and not creative_commons(item.license):
            raise CatalogError('Запись Jamendo без подтверждённой лицензии.', kind='license')
        by_id[item.id] = item
    artist_fields = {}
    for item in by_id.values():
        identity = artist_fields.setdefault(item.artist_id, {})
        identity.update(external_name=item.artist_name, bio=item.bio, source_url=item.artist_url)
        if item.artist_listing_reported:
            identity['catalog_listed'] = item.artist_listed
        if item.avatar:
            identity['artwork_url'] = item.avatar

    _lock_catalog_writer()
    artists, _, _ = _sync_rows(Artist, provider, artist_fields, lambda _: {'moderation_status': 'approved', 'catalog_listed': False})
    approved = {'moderation_status': PublicationStatus.APPROVED, 'published_at': timezone.now()}
    track_fields = {}
    initial_tags = {}
    album_fields = {}
    album_defaults = {}
    memberships = {}
    for item in by_id.values():
        artist_id = artists[item.artist_id].pk
        release_type = None
        if item.album_id and item.album_title and item.album_url:
            release_type = 'ep' if item.album_title.lower().endswith(' ep') else 'album'
            release = album_fields.setdefault(item.album_id, {})
            release.update(title=item.album_title, source_url=item.album_url, release_type=release_type)
            if item.album_artwork:
                release['artwork_url'] = item.album_artwork
            album_defaults.setdefault(item.album_id, {
                **approved, 'external_artist_id': artist_id, 'artwork_url': item.artwork,
                'release_year': item.release_year, 'is_public': True,
            })
            memberships[item.id] = item.album_id
        elif item.album_reported and not (item.album_id or item.album_title or item.album_url):
            release_type = 'single'
            memberships[item.id] = None
        metadata = {
            'artist_id': artist_id, 'title': item.title, 'source_url': item.source, 'stream_url': item.stream,
            'artwork_url': item.artwork, 'source_license': item.license, 'source_available': True,
            'source_popularity': item.popularity, 'duration_seconds': item.duration,
            'genre': item.genre, 'mood': item.mood, 'tempo': item.tempo, 'tags': item.tags,
            'release_year': item.release_year, 'is_explicit': item.explicit,
            'waveform_peaks': item.waveform_peaks,
        }
        if provider == 'jamendo':
            # Missing optional details in a partial response must not erase known values.
            for name in ('artwork_url', 'release_year', 'tempo', 'tags', 'waveform_peaks'):
                if not metadata[name]:
                    del metadata[name]
            if not item.mood_reported:
                del metadata['mood']
            if not item.genre_reported:
                del metadata['genre']
            if not item.tags_reported and item.tags:
                initial_tags[item.id] = metadata.pop('tags')
        if release_type:
            metadata['release_type'] = release_type
        if catalog_at is not None:
            metadata['source_catalog_at'] = catalog_at
        track_fields[item.id] = metadata

    tracks, created, updated = _sync_rows(Track, provider, track_fields, lambda key: {
        **approved, 'genre': 'other', 'tags': initial_tags.get(key, []),
    })
    albums, _, _ = _sync_rows(Album, provider, album_fields, album_defaults.__getitem__)
    changed_entries = _sync_album_entries(provider, {
        tracks[key].pk: albums[album_key].pk if album_key else None for key, album_key in memberships.items()
    })
    updated.update(key for key, track in tracks.items() if track.pk in changed_entries)
    return len(created), len(updated - created)


@transaction.atomic
def save_track(provider, item, *, catalog_at=None):
    created, _ = _reconcile_tracks(provider, [item], catalog_at=catalog_at)
    return bool(created)


@transaction.atomic
def refresh_batch(provider, items, removed_ids):
    imported, updated = _reconcile_tracks(provider, items)
    unavailable = Track.objects.filter(
        source_provider=provider, pk__in=removed_ids, source_available=True,
    ).update(source_available=False)
    return imported, updated, unavailable


def distinct_recordings(items):
    """Skip repeat releases within discovery, keeping different versions and incomplete waveforms."""
    seen = set()
    for item in items:
        if not item.usable or not item.artist_listed:
            continue
        if len(item.waveform_peaks) >= 16 and len(set(item.waveform_peaks)) > 1:
            title = ' '.join(item.title.casefold().split())
            key = item.artist_id, title, item.duration, tuple(item.waveform_peaks)
            if key in seen:
                continue
            seen.add(key)
        yield item


def select_batch(items, limit, established):
    by_artist = {}
    seen = set()
    for item in items:
        if item.usable and item.artist_listed and item.id not in seen:
            by_artist.setdefault(item.artist_id, []).append(item)
            seen.add(item.id)
    selected = []
    extras = []
    for artist_id, tracks in by_artist.items():
        minimum = 1 if artist_id in established else MIN_ARTIST_TRACKS
        if len(tracks) < minimum or len(selected) + minimum > limit:
            continue
        selected.extend(tracks[:minimum])
        extras.extend(tracks[minimum:])
    return (selected + extras)[:limit]


@transaction.atomic
def import_batch(provider, items, *, replace_external=False):
    items = list(items)
    imported, _ = _reconcile_tracks(provider, items, catalog_at=timezone.now())
    active = Track.objects.filter(source_catalog_at__isnull=False).exclude(source_provider='')
    if replace_external and items:
        active.exclude(source_provider=provider).update(source_catalog_at=None)
    overflow = list(active.order_by('-source_catalog_at', '-pk').values_list('pk', flat=True)[EXTERNAL_CATALOG_LIMIT:])
    Track.objects.filter(pk__in=overflow).update(source_catalog_at=None)
    return imported
