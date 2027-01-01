from datetime import timedelta
from itertools import islice

from django.conf import settings
from django.db import OperationalError
from django.db.models import Case, CharField, Count, Exists, F, OuterRef, Q, Sum, Value, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache

from pc_store.constants import PublicationStatus, ReleaseType
from pc_store.forms import ArtistTrackFilterForm, TrackFilterForm
from pc_store.http import api_endpoint, json_body
from pc_store.models import Album, AlbumTrack, Artist, Comment, Track
from pc_store.search import text_matches
from pc_store.selectors import (
    album_cards, artist_cards, artist_playable_tracks, filter_albums, filter_artist_tracks, filter_tracks,
    player_track_data, search_albums, track_cards,
)
from pc_store.services.catalog_search import request_lookup
from pc_store.services.radio import similar_artist_ids
from pc_store.services.lists import batch, render_batches

@api_endpoint(authenticated=False)
def external_search(request):
    if not settings.EXTERNAL_CATALOG_ENABLED:
        return JsonResponse({'status': 'skipped'})
    query = json_body(request).get('query')
    if not isinstance(query, str):
        return JsonResponse({'status': 'skipped'})
    query = ' '.join(query.split())[:80]
    if len(query) < 3:
        return JsonResponse({'status': 'skipped'})
    try:
        status = request_lookup(request, query)
    except OperationalError:
        status = 'unavailable'
    if status == 'unavailable':
        return JsonResponse({'status': status, 'message': _('Внешний каталог пока недоступен. Показаны результаты SoundMess.')})
    return JsonResponse({'status': status})


def track_list(request):
    form = TrackFilterForm(request.GET)
    tracks = track_cards(request.user, Track.objects.published().listed().defer('lyrics', 'waveform_peaks', 'tags'))
    search = ''
    matching_artists = matching_albums = []
    if form.is_valid():
        search = form.cleaned_data.get('search', '')
        if search and not request.GET.get('_list'):
            matching_artists = Artist.objects.public().listed().select_related('user').filter(
                text_matches('user__username', search) | text_matches('external_name', search)
            )[:5]
            matching_albums = search_albums(Album.objects.published().listed(), search).only('title')[:5]
        tracks = filter_tracks(tracks, form.cleaned_data)
        sort = form.cleaned_data.get('sort')
        order = '-plays_count' if sort == 'popular' else '-like_count' if sort == 'liked' else '-created_at'
        if search and not sort:
            tracks = tracks.alias(title_rank=Case(
                When(text_matches('title', search, 'exact'), then=Value(0)),
                When(text_matches('title', search, 'startswith'), then=Value(1)),
                When(text_matches('title', search), then=Value(2)),
                default=Value(3),
            )).order_by('title_rank', order, '-pk')
        else:
            tracks = tracks.order_by(order, '-pk')
    else:
        tracks = tracks.none()
    page = batch(request, tracks)
    return render_batches(request, 'index.html', {
        'page_obj': page, 'tracks': page.object_list, 'filter_form': form,
        'search': search, 'matching_artists': matching_artists, 'matching_albums': matching_albums,
        'external_catalog_enabled': settings.EXTERNAL_CATALOG_ENABLED,
    })


def release_list(request):
    form = TrackFilterForm(request.GET)
    new_since = timezone.now() - timedelta(days=30)
    albums = album_cards(Album.objects.published().listed(), request.user).annotate(
        is_new=Case(
            When(
                Q(published_at__gte=new_since)
                | Q(published_at__isnull=True, created_at__gte=new_since),
                then=Value(True),
            ),
            default=Value(False),
        ),
    )
    if form.is_valid():
        albums = filter_albums(albums, form.cleaned_data)
        sort = form.cleaned_data.get('sort')
        if sort == 'liked':
            albums = albums.order_by('-total_likes', '-pk')
        else:
            albums = albums.order_by('-total_plays' if sort == 'popular' else '-published_at', '-pk')
    else:
        albums = albums.none()
    # Page by ID so the count and sort skip card details and unused per-album totals.
    page = batch(request, albums.values_list('pk', flat=True))
    page.object_list = albums.filter(pk__in=list(page.object_list))
    return render_batches(
        request,
        'releases.html',
        {'page_obj': page, 'albums': page.object_list, 'filter_form': form}
    )


def artist_list(request):
    query = request.GET.get('q', '')[:200].strip()
    artists = artist_cards(request.user).listed()
    if query:
        artists = artists.filter(text_matches('user__username', query) | text_matches('external_name', query))
    page = batch(request, artists.order_by('external_name', 'user__username', 'pk'))
    return render_batches(request, 'artists.html', {'artists': page.object_list, 'page_obj': page, 'search': query})


def artist_releases(artist):
    return Album.objects.published().filter(
        Q(external_artist=artist) if artist.source_provider else Q(owner=artist.user)
    )


def public_artist(artist_id):
    return get_object_or_404(Artist.objects.public().select_related('user__profile'), pk=artist_id)


def popular_artist_tracks(user, artist, *, playable=False):
    tracks = artist_playable_tracks() if playable else Track.objects.published()
    return track_cards(user, tracks.filter(artist=artist)).order_by(
        '-plays_count', '-like_count', '-published_at', '-pk',
    )


def artist_release_cards(albums, user):
    return album_cards(albums, user).annotate(has_explicit_tracks=Exists(
        AlbumTrack.objects.filter(album_id=OuterRef('pk'), track__is_explicit=True, track__artist_hidden=False),
    ))


def share_preview(request, title, description='', image=''):
    return {
        'title': title, 'description': description[:200],
        'url': request.build_absolute_uri(request.path),
        'image': request.build_absolute_uri(image) if image else '',
    }


def ranked_artist_cards(user, artist_ids):
    cards = artist_cards(user).in_bulk(artist_ids)
    return [cards[pk] for pk in artist_ids if pk in cards]


def artist_detail(request, artist_id):
    artist = get_object_or_404(artist_cards(request.user), pk=artist_id)
    tracks = popular_artist_tracks(request.user, artist)
    albums = filter_albums(artist_release_cards(artist_releases(artist), request.user), {}).exclude(
        release_type=ReleaseType.SINGLE,
    ).order_by('-total_plays', '-published_at', '-pk')
    liked_tracks = tracks.filter(is_liked=True) if request.user.is_authenticated else tracks.none()
    return render(request, 'artist_detail.html', {
        'artist': artist,
        'tracks': list(tracks[:5]),
        'albums': list(albums[:6]),
        'liked_tracks': list(liked_tracks[:5]),
        'liked_track_count': liked_tracks.count(),
        'similar_artists': ranked_artist_cards(request.user, similar_artist_ids(artist)),
        'is_following': artist.is_following,
        'share_preview': share_preview(request, artist.name, artist.bio, artist.avatar_url),
    })


def artist_similar(request, artist_id):
    artist = public_artist(artist_id)
    page = batch(request, similar_artist_ids(artist, limit=None))
    page.object_list = ranked_artist_cards(request.user, page.object_list)
    return render_batches(request, 'artist_similar.html', {
        'artist': artist, 'similar_artists': page.object_list, 'page_obj': page,
    })


def artist_tracks(request, artist_id):
    artist = public_artist(artist_id)
    form = ArtistTrackFilterForm(request.GET)
    tracks = filter_artist_tracks(popular_artist_tracks(request.user, artist), form)
    liked_only = request.GET.get('liked') == '1'
    if liked_only:
        tracks = tracks.filter(is_liked=True) if request.user.is_authenticated else tracks.none()
    page = batch(request, tracks)
    return render_batches(request, 'artist_tracks.html', {
        'artist': artist, 'page_obj': page, 'liked_only': liked_only, 'track_filter': form,
    })


def artist_discography(request, artist_id):
    artist = public_artist(artist_id)
    published_releases = artist_releases(artist)
    albums = Album.objects.filter(pk__in=published_releases.values('pk')).annotate(
        total_plays=Sum('tracks__plays_count', filter=Q(tracks__artist_hidden=False), default=0),
    ).order_by()
    album_membership = AlbumTrack.objects.filter(track_id=OuterRef('pk'), album__in=published_releases)
    tracks = Track.objects.published().filter(artist=artist).filter(~Exists(album_membership)).order_by()
    album_rows = albums.annotate(kind=Value('album', output_field=CharField())).values(
        'pk', 'kind', 'release_year', 'published_at', popularity=F('total_plays'),
    )
    track_rows = tracks.annotate(kind=Value('track', output_field=CharField())).values(
        'pk', 'kind', 'release_year', 'published_at', popularity=F('plays_count'),
    )
    discography = album_rows.union(track_rows, all=True).order_by(
        F('release_year').desc(nulls_last=True), '-published_at', '-popularity', 'kind', '-pk',
    )
    page = batch(request, discography)
    rows = list(page.object_list)
    albums_by_id = artist_release_cards(published_releases, request.user).in_bulk(row['pk'] for row in rows if row['kind'] == 'album')
    tracks_by_id = track_cards(request.user, tracks).in_bulk(row['pk'] for row in rows if row['kind'] == 'track')
    items = []
    for row in rows:
        is_track = row['kind'] == 'track'
        obj = (tracks_by_id if is_track else albums_by_id).get(row['pk'])
        if obj is not None:
            items.append({'object': obj, 'is_track': is_track})
    return render_batches(request, 'artist_discography.html', {
        'artist': artist, 'page_obj': page, 'items': items,
    })


def album_tracks(user, album):
    visible = (
        Track.objects.in_library(user) if not album.is_public and album.owner_id == user.pk
        else Track.objects.visible_to(user).filter(artist_hidden=False)
    )
    if album.is_favorite_folder:
        tracks = visible.filter(likes=album.owner).order_by('-published_at', '-pk')
    else:
        tracks = visible.filter(
            album_entries__album=album,
        ).order_by('album_entries__position', 'pk')
    return track_cards(user, tracks)


def playable_queue(tracks, limit=None):
    items = (
        player_track_data(track, countable=track.moderation_status == PublicationStatus.APPROVED
                          and track.artist.moderation_status == PublicationStatus.APPROVED)
        for track in tracks if not track.artist_hidden and track.audio_url
    )
    return list(islice(items, limit))


@never_cache
@api_endpoint(methods=('GET',), authenticated=False)
def artist_queue(request, artist_id):
    artist = public_artist(artist_id)
    tracks = popular_artist_tracks(request.user, artist, playable=True).defer('lyrics', 'waveform_peaks', 'tags')
    return JsonResponse({'tracks': playable_queue(tracks.iterator(chunk_size=24), limit=5)})


@never_cache
@api_endpoint(methods=('GET',), authenticated=False)
def album_queue(request, album_id):
    album = get_object_or_404(Album.objects.visible_to(request.user), pk=album_id)
    return JsonResponse({'tracks': playable_queue(album_tracks(request.user, album))})


def album_detail(request, album_id):
    album = get_object_or_404(Album.objects.visible_to(request.user).select_related('owner', 'external_artist'), pk=album_id)
    tracks = album_tracks(request.user, album)
    public = album.is_public and Album.objects.published().filter(pk=album.pk).exists()
    context = {'album': album}
    if not request.GET.get('_list'):
        if public:
            context.update(
                is_saved=request.user.is_authenticated and album.saved_by.filter(pk=request.user.pk).exists(),
                can_save_album=True,
                album_like_count=album.saved_by.count(),
                share_preview=share_preview(request, album.title, album.artist_name, album.cover_url),
            )
        if album.is_public:
            artist_filter = (
                Q(pk=album.external_artist_id) if album.external_artist_id
                else Q(user_id=album.owner_id, user_id__isnull=False)
            )
            artist = Artist.objects.public().select_related('user__profile').filter(artist_filter).first()
            if artist:
                context['release_artist'] = artist
                context['other_albums'] = album_cards(artist_releases(artist), request.user).filter(
                    release_type=ReleaseType.ALBUM,
                ).exclude(pk=album.pk).order_by(F('release_year').desc(nulls_last=True), '-pk')[:6]
            tracks = list(tracks)
            if tracks and all(track.duration_seconds for track in tracks):
                context['release_duration'] = sum(track.duration_seconds for track in tracks)
            context['release_queue'] = playable_queue(tracks)
    page = batch(request, tracks)
    context.update(tracks=page.object_list, page_obj=page)
    response = render_batches(request, 'album_detail.html', context)
    if not public:
        response['X-Robots-Tag'] = 'noindex, nofollow'
    return response


@never_cache
def comment_page(request, track_id):
    track = get_object_or_404(track_cards(request.user, Track.objects.visible_to(request.user)), pk=track_id)
    comments = Comment.objects.filter(track=track, is_hidden=False).select_related('author__profile')
    page = batch(request, comments.filter(parent__isnull=True))
    roots = [{'comment': comment, 'children': []} for comment in page.object_list]
    level = roots
    while level:
        parents = {node['comment'].pk: node for node in level}
        level = []
        for comment in comments.filter(parent_id__in=parents):
            node = {'comment': comment, 'children': []}
            parents[comment.parent_id]['children'].append(node)
            level.append(node)
    context = {'track': track, 'comment_tree': roots, 'page_obj': page}
    public = not request.user.is_authenticated or Track.objects.published().filter(pk=track.pk).exists()
    if public and not request.GET.get('_list'):
        context['share_preview'] = share_preview(request, track.title, track.artist.name, track.cover_url)
    if not request.GET.get('_list') and track.duration_seconds:
        context['comment_moments'] = list(
            comments.filter(parent__isnull=True, timestamp_seconds__lte=track.duration_seconds)
            .values('timestamp_seconds')
            .annotate(total=Count('pk'))
            .order_by('timestamp_seconds')
        )
    response = render_batches(request, 'track_comments.html', context)
    if not public:
        response['X-Robots-Tag'] = 'noindex, nofollow'
    return response
