from datetime import timedelta
from hashlib import sha256
from threading import BoundedSemaphore

from django.core.cache import cache
from django.db import OperationalError
from django.db.models import Case, Q, Value, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.translation import gettext as _

from pc_store.forms import TrackFilterForm
from pc_store.http import api_endpoint, json_body
from pc_store.models import Album, Artist, Comment, Track
from pc_store.selectors import album_cards, filter_albums, filter_tracks, track_cards
from pc_store.services.external_catalog import Audius, CatalogError, import_batch, select_batch
from pc_store.services.lists import batch, render_batches

SEARCH_SLOTS = BoundedSemaphore(2)


@api_endpoint(authenticated=False)
def external_search(request):
    query = json_body(request).get('query')
    if not isinstance(query, str):
        return JsonResponse({'status': 'skipped'})
    query = ' '.join(query.split())[:80]
    if len(query) < 3:
        return JsonResponse({'status': 'skipped'})
    digest = sha256(query.casefold().encode()).hexdigest()
    result_key = 'external-search:' + digest
    if cache.get(result_key) is not None:
        return JsonResponse({'status': 'ready'})
    identity = request.user.pk if request.user.is_authenticated else request.META.get('REMOTE_ADDR', '')
    if not cache.add('external-search-user:' + str(identity), True, timeout=2):
        return JsonResponse({'status': 'pending'})
    lock = 'external-search-lock:' + digest
    if not cache.add(lock, True, timeout=45):
        return JsonResponse({'status': 'pending'})
    if not SEARCH_SLOTS.acquire(blocking=False):
        cache.delete(lock)
        return JsonResponse({'status': 'pending'})
    try:
        provider = Audius()
        established = set(Track.objects.playable().listed().filter(
            source_provider='audius'
        ).values_list('artist__source_id', flat=True))
        items = select_batch(provider.search(query), 30, established)
        if items:
            import_batch('audius', items)
        cache.set(result_key, True, timeout=600 if items else 120)
    except (CatalogError, OperationalError):
        return JsonResponse({'status': 'unavailable', 'message': _('Audius пока недоступен. Показаны результаты SoundMess.')})
    finally:
        SEARCH_SLOTS.release()
        cache.delete(lock)
    return JsonResponse({'status': 'ready'})


def track_list(request):
    form = TrackFilterForm(request.GET)
    tracks = track_cards(request.user, Track.objects.published().listed())
    search = ''
    matching_artists = matching_albums = []
    if form.is_valid():
        search = form.cleaned_data.get('search', '')
        if search and not request.GET.get('_list'):
            matching_artists = Artist.objects.public().listed().select_related('user').filter(
                Q(user__username__icontains=search) | Q(external_name__icontains=search)
            )[:5]
            matching_albums = filter_albums(album_cards(Album.objects.published().listed()), {'search': search})[:5]
        tracks = filter_tracks(tracks, form.cleaned_data)
        sort = form.cleaned_data.get('sort')
        order = '-plays_count' if sort == 'popular' else '-like_count' if sort == 'liked' else '-created_at'
        tracks = tracks.order_by(order, '-pk')
    else:
        tracks = tracks.none()
    page = batch(request, tracks)
    return render_batches(request, 'index.html', {
        'page_obj': page, 'tracks': page.object_list, 'filter_form': form,
        'search': search, 'matching_artists': matching_artists, 'matching_albums': matching_albums,
    })


def release_list(request):
    form = TrackFilterForm(request.GET)
    new_since = timezone.now() - timedelta(days=30)
    albums = album_cards(Album.objects.published().listed()).annotate(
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
    page = batch(request, albums)
    return render_batches(
        request,
        'releases.html',
        {'page_obj': page, 'albums': page.object_list, 'filter_form': form}
    )


def artist_list(request):
    query = request.GET.get('q', '')[:200].strip()
    artists = Artist.objects.public().listed().select_related('user__profile')
    if query:
        artists = artists.filter(Q(user__username__icontains=query) | Q(external_name__icontains=query))
    page = batch(request, artists.order_by('external_name', 'user__username', 'pk'))
    return render_batches(request, 'artists.html', {'artists': page.object_list, 'page_obj': page, 'search': query})


def artist_detail(request, artist_id):
    artist = get_object_or_404(
        Artist.objects.public().select_related('user__profile'),
        pk=artist_id
    )
    tracks = track_cards(request.user, Track.objects.published().filter(artist=artist)).order_by('-published_at', '-pk')
    albums = Album.objects.published().filter(
        Q(external_artist=artist) if artist.source_provider else Q(owner=artist.user)
    )
    track_page = batch(request, tracks, 'tracks_page')
    album_page = batch(request, album_cards(albums).order_by('-created_at', '-pk'), 'albums_page')
    return render_batches(request, 'artist_detail.html', {
        'artist': artist, 'tracks': track_page.object_list, 'albums': album_page.object_list,
        'track_page': track_page, 'album_page': album_page,
        'is_following': request.user.is_authenticated and artist.followers.filter(
            follower=request.user
        ).exists(),
    }, 'tracks', 'albums')


def album_detail(request, album_id):
    album = get_object_or_404(Album.objects.visible_to(request.user).select_related('owner', 'external_artist'), pk=album_id)
    if album.is_favorite_folder:
        tracks = Track.objects.visible_to(request.user).filter(likes=album.owner).order_by('-published_at', '-pk')
    else:
        tracks = Track.objects.visible_to(request.user).filter(
            album_entries__album=album,
        ).order_by('album_entries__position', 'pk')
    page = batch(request, track_cards(request.user, tracks))
    return render_batches(request, 'album_detail.html', {
        'album': album, 'tracks': page.object_list, 'page_obj': page,
        'is_saved': request.user.is_authenticated and album.saved_by.filter(pk=request.user.pk).exists(),
        'can_save_album': album.is_public and Album.objects.published().filter(pk=album.pk).exists(),
    })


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
    return render_batches(request, 'track_comments.html', {'track': track, 'comment_tree': roots, 'page_obj': page})
