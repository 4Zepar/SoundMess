import json

from django.utils.translation import gettext_lazy as translate_ui
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import F, Max, Prefetch, Q
from django.http import Http404, JsonResponse
from django.template.loader import render_to_string
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from pc_store.constants import HISTORY_LIMIT
from pc_store.forms import AlbumForm
from pc_store.http import api_endpoint, integer, json_body
from pc_store.models import Album, Artist, LibraryPin, LibrarySectionView, Profile, Track
from pc_store.selectors import album_cards, library_pins, track_cards
from pc_store.services.albums import add_album_track
from pc_store.services.lists import batch, render_batches
from pc_store.services.publication import prepare_submission, require_approved_artist, validate_release


def album_notice(album):
    return {
        'kind': 'album',
        'id': album.pk,
        'title': album.title,
        'artist': album.artist_name,
        'cover': album.cover_url,
        'detail': album.get_absolute_url(),
    }


def pin_list_response(user, **data):
    html = render_to_string('includes/pin_list.html', {'user': user, 'library_pins': library_pins(user)})
    return JsonResponse({**data, 'html': html})


def lock_pin_list(user):
    account = get_user_model().objects.filter(pk=user.pk)
    if connection.vendor == 'sqlite':
        # Acquire SQLite's write lock before reading the order, including an empty list.
        account.update(last_login=F('last_login'))
    else:
        account.select_for_update().only('pk').get()


@api_endpoint()
def pin_item(request, kind, item_id):
    if kind not in ('track', 'album', 'artist'):
        raise Http404
    pinned = json_body(request).get('pinned')
    if not isinstance(pinned, bool):
        raise ValidationError(translate_ui('Укажите состояние закрепления.'))
    lookup = {'user': request.user, kind + '_id': item_id}
    media = None
    if kind == 'album':
        albums = (Album.objects.visible_to(request.user)
                  .filter(Q(is_public=True) | Q(owner=request.user))
                  .select_related('owner', 'external_artist'))
        album = get_object_or_404(albums, pk=item_id) if pinned else albums.filter(pk=item_id).first()
        if album:
            media = album_notice(album)
    elif kind == 'artist' and pinned:
        get_object_or_404(Artist.objects.public(), pk=item_id)
    elif kind == 'track' and pinned:
        get_object_or_404(Track.objects.visible_to(request.user), pk=item_id, artist_hidden=False)
    with transaction.atomic():
        lock_pin_list(request.user)
        if pinned:
            end = request.user.library_pins.aggregate(end=Max('position'))['end'] or 0
            LibraryPin.objects.get_or_create(**lookup, defaults={'position': end + 1})
        else:
            LibraryPin.objects.filter(**lookup).delete()
    return pin_list_response(request.user, pinned=pinned, media=media)


@api_endpoint()
def reorder_pin(request):
    data = json_body(request)
    moved = integer(data.get('pin'), minimum=1)
    anchor = integer(data.get('anchor'), minimum=1)
    side = data.get('side')
    if side not in ('before', 'after') or moved == anchor:
        raise ValidationError(translate_ui('Некорректный порядок закреплений.'))
    with transaction.atomic():
        lock_pin_list(request.user)
        pins = list(request.user.library_pins.only('id', 'position'))
        by_id = {pin.pk: pin for pin in pins}
        if moved not in by_id or anchor not in by_id:
            raise Http404
        pins.remove(by_id[moved])
        pins.insert(pins.index(by_id[anchor]) + (side == 'after'), by_id[moved])
        changed = []
        for position, pin in enumerate(reversed(pins), start=1):
            if pin.position != position:
                pin.position = position
                changed.append(pin)
        LibraryPin.objects.bulk_update(changed, ['position'])
    return pin_list_response(request.user)


@login_required
@require_POST
def set_library_view(request):
    view = request.POST.get('view')
    section = request.POST.get('section')
    if view not in dict(Profile.LIBRARY_VIEWS) or (section is not None and section not in LibrarySectionView.Section.values):
        return JsonResponse({'error': str(translate_ui('Выберите вид медиатеки.'))}, status=400)
    if section is None:
        # Cached versions of the picker still post the original account-wide default.
        Profile.objects.filter(user=request.user).update(library_view=view)
    else:
        LibrarySectionView.objects.bulk_create(
            [LibrarySectionView(profile=request.user.profile, section=section, view=view)],
            update_conflicts=True, update_fields=['view'], unique_fields=['profile', 'section'],
        )
    if request.headers.get('Accept') == 'application/json':
        return JsonResponse({'view': view})
    return redirect(reverse('profile', fragment=section))


@login_required
def profile_view(request):
    visible_tracks = Track.objects.in_library(request.user)
    releases = Album.objects.published().only('pk', 'title').order_by('-published_at', 'pk')
    library_tracks = track_cards(request.user, visible_tracks).prefetch_related(
        Prefetch('contained_in', releases, to_attr='library_releases')
    )
    favorites = batch(request, library_tracks.filter(likes=request.user).order_by('-published_at', '-pk'), 'favorites_page')
    playlists = batch(request, album_cards(
        Album.objects.filter(owner=request.user, is_public=False, is_favorite_folder=False), request.user
    ).order_by('-created_at', '-pk'), 'playlists_page')
    saved = batch(request, album_cards(request.user.saved_albums.published(), request.user).order_by('-created_at', '-pk'), 'saved_page')
    return render_batches(request, 'profile.html', {
        'profile': request.user.profile,
        'favorites': favorites, 'favorite_tracks': favorites.object_list,
        'playlists': playlists, 'my_albums': playlists.object_list,
        'saved': saved, 'saved_albums': saved.object_list,
        'history': [] if request.GET.get('_list') else list(request.user.history.filter(
            track__in=visible_tracks
        ).prefetch_related(Prefetch('track', queryset=library_tracks))[:HISTORY_LIMIT]),
        'wallet': request.user.wallet,
    }, 'favorites', 'playlists', 'saved')


@login_required
def album_editor(request, album_id=None, public=False):
    if public:
        try:
            require_approved_artist(request.user)
        except ValidationError as error:
            messages.error(request, error.messages[0])
            return redirect('artist_application')
    album = get_object_or_404(
        Album,
        pk=album_id,
        owner=request.user,
        is_favorite_folder=False,
        is_public=public
    ) if album_id else Album(owner=request.user, is_public=public)
    form = AlbumForm(
        request.POST or None,
        request.FILES or None,
        user=request.user,
        public=public,
        instance=album
    )
    if request.method == 'POST' and form.is_valid():
        if public and album.pk and album.moderation_status == 'approved' and not form.has_changed():
            messages.info(request, translate_ui('Релиз уже опубликован. Изменений нет — повторная проверка не нужна.'))
            return redirect('artist_dashboard')
        submit = public and request.POST.get('intent') == 'submit'
        try:
            if submit:
                validate_release(form.instance, form.cleaned_data['tracks'])
        except ValidationError as error:
            form.add_error(None, error)
        else:
            with transaction.atomic():
                album = form.save(commit=False)
                if public:
                    prepare_submission(album, submit=submit)
                album.save()
                form.save_m2m()
            message = translate_ui('Релиз отправлен на проверку.') if submit else translate_ui('Изменения сохранены.')
            tags = 'media:' + json.dumps(album_notice(album)) if public else ''
            messages.success(request, message, extra_tags=tags)
            return redirect('artist_dashboard' if public else 'profile')
    return render(request, 'create_album.html', {'form': form, 'album': album, 'public': public})


@login_required
@require_POST
def delete_album(request, album_id):
    album = get_object_or_404(Album, pk=album_id, owner=request.user, is_favorite_folder=False)
    album.delete()
    messages.success(request, translate_ui('Альбом удалён.'))
    return redirect('profile')


@api_endpoint()
def add_track_to_album(request):
    data = json_body(request)
    track = get_object_or_404(
        Track.objects.visible_to(request.user),
        pk=integer(data.get('track_id'), translate_ui('Трек'), 1)
    )
    album = get_object_or_404(
        Album,
        pk=integer(data.get('album_id'), translate_ui('Альбом'), 1),
        owner=request.user,
        is_favorite_folder=False
    )
    if album.is_public:
        require_approved_artist(request.user)
        if track.artist.user_id != request.user.pk:
            raise PermissionDenied
        if track.moderation_status != 'approved':
            raise ValidationError(translate_ui('Трек ещё не одобрен.'))
        if album.release_type == 'single' and album.tracks.exclude(pk=track.pk).exists():
            raise ValidationError(translate_ui('Сингл должен содержать один трек.'))
    with transaction.atomic():
        added = add_album_track(album, track)
        if added:
            if album.is_public:
                prepare_submission(album, submit=True)
                album.save()
    return JsonResponse({'status': 'added' if added else 'exists'})


@api_endpoint()
def remove_track_from_album(request):
    data = json_body(request)
    album = get_object_or_404(
        Album,
        pk=integer(data.get('album_id'), translate_ui('Альбом'), 1),
        owner=request.user,
        is_favorite_folder=False
    )
    track_id = integer(data.get('track_id'), translate_ui('Трек'), 1)
    with transaction.atomic():
        if album.tracks.filter(pk=track_id).exists():
            album.tracks.remove(track_id)
            if album.is_public:
                prepare_submission(album, submit=False)
                album.save()
    return JsonResponse({'status': 'removed'})


@login_required
@api_endpoint()
def add_album_to_favorites(request, album_id):
    album = get_object_or_404(Album.objects.published().select_related('owner', 'external_artist'), pk=album_id)
    json_request = request.content_type == 'application/json'
    saved = json_body(request).get('saved') if json_request else request.POST.get('saved') != 'false'
    if not isinstance(saved, bool):
        raise ValidationError(translate_ui('Некорректный JSON.'))
    if saved:
        album.saved_by.add(request.user)
    else:
        album.saved_by.remove(request.user)
    media = album_notice(album)
    message = translate_ui('Релиз сохранён в медиатеку.') if saved else translate_ui('Релиз убран из медиатеки.')
    if json_request:
        return JsonResponse({'saved': saved, 'count': album.saved_by.count(), 'media': media, 'message': message})
    messages.success(request, message, extra_tags='media:' + json.dumps(media))
    return redirect(album)
