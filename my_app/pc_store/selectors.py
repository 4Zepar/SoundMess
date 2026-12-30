from django.db.models import Count, Exists, IntegerField, OuterRef, Prefetch, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce

from .models import Album, AlbumTrack, Artist, Follow, LibraryPin, RadioDislike, Track
from .search import text_matches


def release_covers(lookup='contained_in'):
    covers = Album.objects.published().filter(Q(artwork_url__gt='') | Q(cover__gt='')).only('artwork_url', 'cover')
    return Prefetch(lookup, queryset=covers.order_by('-published_at', 'pk'), to_attr='cover_releases')


def artist_playable_tracks():
    return Track.objects.playable().filter(Q(source_provider='') | Q(stream_url__gt=''))


def artist_cards(user, queryset=None):
    artists = queryset if queryset is not None else Artist.objects.public()
    return artists.select_related('user__profile').annotate(
        has_playable_tracks=Exists(artist_playable_tracks().filter(artist_id=OuterRef('pk'))),
        is_pinned=Exists(LibraryPin.objects.filter(artist_id=OuterRef('pk'), user_id=user.pk)),
        is_following=Exists(Follow.objects.filter(artist_id=OuterRef('pk'), follower_id=user.pk)),
    )


def library_pins(user):
    if not user.is_authenticated:
        return LibraryPin.objects.none()
    return user.library_pins.filter(
        Q(track__in=Track.objects.visible_to(user).filter(artist_hidden=False))
        | Q(album__in=Album.objects.visible_to(user), album__is_public=True)
        | Q(album__owner=user)
        | Q(artist__in=Artist.objects.public()),
    ).select_related('track__artist__user', 'album__external_artist', 'album__owner', 'artist__user__profile').prefetch_related(
        release_covers('track__contained_in')
    ).annotate(
        track_liked=Exists(Track.likes.through.objects.filter(track_id=OuterRef('track_id'), user_id=user.pk)),
        track_disliked=Exists(RadioDislike.objects.filter(track_id=OuterRef('track_id'), user_id=user.pk)),
        album_saved=Exists(Album.saved_by.through.objects.filter(album_id=OuterRef('album_id'), user_id=user.pk)),
        artist_followed=Exists(Follow.objects.filter(artist_id=OuterRef('artist_id'), follower_id=user.pk)),
        artist_playable=Exists(artist_playable_tracks().filter(artist_id=OuterRef('artist_id'))),
    )


def track_cards(user, queryset=None):
    tracks = queryset if queryset is not None else Track.objects.published()
    likes = Track.likes.through.objects.filter(track_id=OuterRef('pk'))
    totals = likes.order_by().values('track_id').annotate(total=Count('pk')).values('total')
    tracks = tracks.select_related('artist__user').prefetch_related(release_covers()).annotate(
        like_count=Coalesce(Subquery(totals), Value(0), output_field=IntegerField()),
    )
    if user.is_authenticated:
        tracks = tracks.annotate(
            is_liked=Exists(
                likes.filter(user_id=user.pk)
            ),
            is_disliked=Exists(RadioDislike.objects.filter(track_id=OuterRef('pk'), user_id=user.pk)),
            is_pinned=Exists(LibraryPin.objects.filter(track_id=OuterRef('pk'), user_id=user.pk)),
        )
    return tracks


def album_cards(queryset=None, user=None):
    albums = queryset if queryset is not None else Album.objects.published()
    albums = albums.select_related('owner', 'external_artist')
    if user is not None and user.is_authenticated:
        albums = albums.annotate(
            is_saved=Exists(Album.saved_by.through.objects.filter(album_id=OuterRef('pk'), user_id=user.pk)),
            is_pinned=Exists(LibraryPin.objects.filter(album_id=OuterRef('pk'), user=user)),
        )
    return albums.annotate(track_count=Count(
        'tracks', distinct=True, filter=Q(is_public=False) | Q(tracks__artist_hidden=False),
    ))


def player_track_data(track, **extra):
    return {
        'id': str(track.pk), 'title': track.title, 'artist': track.artist.name, 'artist_id': track.artist_id,
        'artist_url': track.artist.get_absolute_url(), 'tempo': track.tempo, 'mood': track.mood,
        'url': track.audio_url, 'cover': track.cover_url, 'detail': track.get_absolute_url(), 'provider': track.source_provider or 'local',
        'duration': track.duration_seconds or 0, 'liked': getattr(track, 'is_liked', False),
        'disliked': getattr(track, 'is_disliked', False), 'countable': True, **extra,
    }


def filter_tracks(tracks, data, *, search=True):
    if search and data.get('search'):
        text = data['search']
        release_tracks = AlbumTrack.objects.filter(
            text_matches('album__title', text), album__is_public=True, album__moderation_status='approved',
        ).order_by().values('track_id')
        tracks = tracks.filter(
            text_matches('title', text)
            | text_matches('artist__user__username', text)
            | text_matches('artist__external_name', text)
            | Q(pk__in=release_tracks)
        )
    for field in ('genre', 'mood', 'tempo', 'release_type'):
        if data.get(field):
            tracks = tracks.filter(**{field: data[field]})
    if data.get('release_year_from'):
        tracks = tracks.filter(release_year__gte=data['release_year_from'])
    if data.get('release_year_to'):
        tracks = tracks.filter(release_year__lte=data['release_year_to'])
    duration = data.get('duration')
    if duration == 'short':
        tracks = tracks.filter(duration_seconds__lt=180)
    elif duration == 'standard':
        tracks = tracks.filter(duration_seconds__gte=180, duration_seconds__lte=300)
    elif duration == 'long':
        tracks = tracks.filter(duration_seconds__gt=300)
    if data.get('has_lyrics'):
        tracks = tracks.exclude(lyrics='')
    if data.get('explicit'):
        tracks = tracks.filter(is_explicit=True)
    return tracks


def filter_artist_tracks(tracks, form):
    if not form.is_valid():
        return tracks.none()
    data = form.cleaned_data
    tracks = filter_tracks(tracks, data, search=False)
    if data['search']:
        tracks = tracks.filter(text_matches('title', data['search']))
    if data.get('status'):
        tracks = tracks.filter(moderation_status=data['status'])
    if data.get('visibility') == 'public':
        tracks = tracks.filter(moderation_status='approved', artist_hidden=False)
    elif data.get('visibility') == 'hidden':
        tracks = tracks.filter(artist_hidden=True)
    if data['sort'] == 'newest':
        return tracks.order_by('-created_at', '-pk')
    if data['sort'] == 'popular':
        return tracks.order_by('-plays_count', '-pk')
    return tracks


def search_albums(albums, search):
    return albums.filter(
        text_matches('title', search)
        | text_matches('owner__username', search)
        | text_matches('external_artist__external_name', search)
    )


def filter_albums(albums, data):
    if data.get('search'):
        albums = search_albums(albums, data['search'])
    if data.get('release_type'):
        albums = albums.filter(release_type=data['release_type'])
    if data.get('release_year_from'):
        albums = albums.filter(release_year__gte=data['release_year_from'])
    if data.get('release_year_to'):
        albums = albums.filter(release_year__lte=data['release_year_to'])
    track_filters = {
        key: value for key, value in data.items()
        if key in {'genre', 'mood', 'tempo', 'has_lyrics', 'explicit'}
    }
    if any(track_filters.values()):
        matching = filter_tracks(Track.objects.published(), track_filters)
        albums = albums.filter(tracks__in=matching)
    contents = Track.objects.filter(contained_in=OuterRef('pk'), artist_hidden=False).order_by().values('contained_in')
    albums = albums.distinct().annotate(
        total_duration=Coalesce(
            Subquery(contents.annotate(total=Sum('duration_seconds')).values('total')),
            Value(0),
            output_field=IntegerField()
        ),
        total_plays=Coalesce(
            Subquery(contents.annotate(total=Sum('plays_count')).values('total')),
            Value(0),
            output_field=IntegerField()
        ),
        total_likes=Coalesce(
            Subquery(contents.annotate(total=Count('likes')).values('total')),
            Value(0),
            output_field=IntegerField()
        ),
    )
    if data.get('duration') == 'short':
        albums = albums.filter(total_duration__gt=0, total_duration__lt=180)
    elif data.get('duration') == 'standard':
        albums = albums.filter(total_duration__gte=180, total_duration__lte=300)
    elif data.get('duration') == 'long':
        albums = albums.filter(total_duration__gt=300)
    return albums
