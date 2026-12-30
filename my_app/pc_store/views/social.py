from datetime import timedelta

from django.utils.translation import gettext_lazy as translate_ui
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Value
from django.db.models.functions import Coalesce
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from pc_store.http import api_endpoint, integer, json_body
from pc_store.models import Album, Artist, Comment, ContentReport, Follow, ListeningHistory, RadioDislike, Track
from pc_store.selectors import album_cards, track_cards
from pc_store.services.lists import batch, render_batches
from pc_store.services.rate_limits import actor_key, consume
from pc_store.templatetags.music import image_url


def desired_state(data, key, current):
    state = data.get(key, not current)
    if not isinstance(state, bool):
        raise ValidationError(translate_ui('Состояние должно быть true или false.'))
    return state


@api_endpoint()
def toggle_like(request, track_id):
    data = json_body(request)
    tracks = Track.objects.published()
    if data.get('liked') is False:
        tracks = Track.objects.filter(
            Q(pk__in=tracks.values('pk')) | Q(artist_hidden=True, likes=request.user),
        ).distinct()
    track = get_object_or_404(tracks, pk=track_id)
    with transaction.atomic():
        liked = desired_state(data, 'liked', track.likes.filter(pk=request.user.pk).exists())
        if liked:
            track.likes.add(request.user)
            RadioDislike.objects.filter(user=request.user, track=track).delete()
        else:
            track.likes.remove(request.user)
    return JsonResponse({'liked': liked, 'like_count': track.likes.count()})


@api_endpoint()
def toggle_follow(request, artist_id):
    data = json_body(request)
    artist = get_object_or_404(Artist.objects.public(), pk=artist_id)
    if artist.user_id == request.user.pk:
        raise ValidationError(translate_ui('Нельзя подписаться на самого себя.'))
    following = desired_state(
        data,
        'following',
        Follow.objects.filter(follower=request.user, artist=artist).exists()
    )
    if following:
        Follow(follower=request.user, artist=artist).clean()
        Follow.objects.get_or_create(follower=request.user, artist=artist)
    else:
        Follow.objects.filter(follower=request.user, artist=artist).delete()
    return JsonResponse({'following': following, 'followers_count': artist.followers.count()})


@login_required
def feed_view(request):
    followed = request.user.artist_follows.values_list('artist_id', flat=True)
    followed_artists = Artist.objects.public().filter(pk__in=followed).select_related('user__profile').order_by('user__username', 'pk')
    albums = Album.objects.published().filter(Q(owner__artist__in=followed) | Q(external_artist__in=followed))
    tracks = Track.objects.published().filter(artist__in=followed, release_type='single').exclude(
        contained_in__in=Album.objects.published()
    )
    release_index = albums.order_by().annotate(
        entry_date=Coalesce('published_at', 'created_at'), entry_kind=Value('album')
    ).values_list('pk', 'entry_date', 'entry_kind')
    track_index = tracks.order_by().annotate(
        entry_date=Coalesce('published_at', 'created_at'), entry_kind=Value('track')
    ).values_list('pk', 'entry_date', 'entry_kind')
    page = batch(request, release_index.union(track_index).order_by('-entry_date', '-pk', 'entry_kind'), size=20)
    rows = list(page.object_list)
    items = {
        'album': album_cards(albums.filter(pk__in=[pk for pk, _, kind in rows if kind == 'album']), request.user).in_bulk(),
        'track': track_cards(request.user, tracks.filter(pk__in=[pk for pk, _, kind in rows if kind == 'track'])).in_bulk(),
    }
    entries = [
        {'item': items[kind][pk], 'kind': kind, 'date': date}
        for pk, date, kind in rows if pk in items[kind]
    ]
    artist_page = batch(request, followed_artists, 'artists_page')
    return render_batches(request, 'feed.html', {
        'entries': entries, 'page_obj': page, 'followed_artists': artist_page.object_list, 'artist_page': artist_page,
    }, 'results', 'artists')


@api_endpoint(methods=('GET', 'POST'), authenticated=False, limit=('comment', 12))
def comments(request, track_id):
    track = get_object_or_404(Track.objects.published(), pk=track_id)
    if request.method == 'GET':
        visible = list(track.comments.filter(is_hidden=False).select_related('author__profile'))
        allowed = set()
        result = []
        for comment in visible:
            if comment.parent_id and comment.parent_id not in allowed:
                continue
            allowed.add(comment.pk)
            result.append({
                'id': comment.pk, 'parent_id': comment.parent_id,
                'author': comment.author.username, 'text': comment.text,
                'timestamp_seconds': comment.timestamp_seconds,
                'avatar': image_url(comment.author.profile.avatar),
                'created_at': comment.created_at.isoformat(),
            })
        return JsonResponse({'comments': result})
    if not request.user.is_authenticated:
        return JsonResponse(
            {
                'error': 'authentication_required',
                'message': translate_ui('Войдите, чтобы написать комментарий.')
            },
            status=401
        )
    data = json_body(request)
    text = data.get('text', '')
    if not isinstance(text, str) or not text.strip() or len(text.strip()) > 1000:
        raise ValidationError(translate_ui('Комментарий должен содержать от 1 до 1000 символов.'))
    timestamp = integer(data.get('timestamp_seconds', 0), translate_ui('Таймкод'), maximum=track.duration_seconds or 86400)
    parent = None
    if data.get('parent_id') is not None:
        parent = get_object_or_404(
            Comment,
            pk=integer(data['parent_id'], translate_ui('Комментарий'), 1),
            track=track,
            is_hidden=False
        )
        ancestor, depth = parent, 1
        while ancestor.parent_id:
            ancestor = ancestor.parent
            if ancestor.is_hidden:
                raise ValidationError(translate_ui('Эта ветка комментариев скрыта.'))
            depth += 1
        if depth > 3:
            raise ValidationError(translate_ui('Достигнута максимальная глубина ответов.'))
        timestamp = parent.timestamp_seconds
    if track.duration_seconds and timestamp > track.duration_seconds:
        raise ValidationError(translate_ui('Таймкод находится за пределами трека.'))
    comment = Comment.objects.create(
        author=request.user,
        track=track,
        parent=parent,
        text=text.strip(),
        timestamp_seconds=timestamp
    )
    return JsonResponse({
        'id': comment.pk, 'parent_id': comment.parent_id, 'author': request.user.username,
        'text': comment.text, 'timestamp_seconds': timestamp,
        'avatar': image_url(request.user.profile.avatar), 'created_at': comment.created_at.isoformat(),
    }, status=201)


@api_endpoint(limit=('history-event', 90))
def add_to_history(request, track_id):
    track = get_object_or_404(Track.objects.published(), pk=track_id)
    recent = timezone.now() - timedelta(minutes=5)
    if not ListeningHistory.objects.filter(user=request.user, track=track, timestamp__gte=recent).exists():
        ListeningHistory.objects.create(user=request.user, track=track)
    return JsonResponse({'status': 'success'})


@login_required
@require_POST
def report_content(request, track_id, comment_id=None):
    track = get_object_or_404(Track.objects.published(), pk=track_id)
    comment = None
    if comment_id is not None:
        comment = get_object_or_404(track.comments.filter(is_hidden=False), pk=comment_id)
        ancestor = comment.parent
        while ancestor:
            if ancestor.is_hidden:
                raise Http404
            ancestor = ancestor.parent
    reason = request.POST.get('reason', '').strip()
    if not 1 <= len(reason) <= 1000:
        messages.error(request, translate_ui('Укажите причину жалобы.'))
    elif not consume('report', actor_key(request), 6):
        messages.error(request, translate_ui('Слишком много запросов. Попробуйте через минуту.'))
    else:
        _, created = ContentReport.objects.get_or_create(
            reporter=request.user, track=track, comment=comment, defaults={'reason': reason},
        )
        messages.success(request, translate_ui('Жалоба передана на проверку.') if created
                         else translate_ui('Вы уже отправили жалобу.'))
    return redirect(track)
