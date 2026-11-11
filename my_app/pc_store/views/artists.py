from datetime import timedelta

from django.utils.translation import gettext_lazy as translate_ui
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from pc_store.forms import ArtistApplicationForm, TrackForm
from pc_store.models import Album, Artist, PlayEvent, Track
from pc_store.selectors import album_cards
from pc_store.services.lists import batch, render_batches
from pc_store.services.publication import prepare_submission, require_approved_artist


@login_required
def artist_application(request):
    artist = Artist.objects.filter(user=request.user).first()
    form = ArtistApplicationForm(request.POST or None, instance=artist)
    if request.method == 'POST' and (
        not artist or artist.moderation_status != 'approved'
    ) and form.is_valid():
        artist = form.save(commit=False)
        artist.user = request.user
        artist.moderation_status = 'pending'
        artist.moderation_note = ''
        artist.reviewed_at = None
        artist.save()
        messages.success(request, translate_ui('Заявка отправлена. Решение появится на этой странице.'))
        return redirect('artist_application')
    return render(request, 'artist_application.html', {'form': form, 'application': artist})


@login_required
def artist_dashboard(request):
    try:
        artist = require_approved_artist(request.user)
    except ValidationError:
        return redirect('artist_application')
    track_page = batch(request, artist.tracks.all(), 'tracks_page')
    albums = album_cards(Album.objects.filter(owner=request.user, is_public=True)).order_by('-created_at', '-pk')
    album_page = batch(request, albums, 'albums_page')
    lists = {
        'tracks': track_page.object_list, 'albums': album_page.object_list,
        'track_page': track_page, 'album_page': album_page,
    }
    if request.GET.get('_list'):
        return render_batches(request, 'artist_dashboard.html', lists, 'tracks', 'albums')
    period = 7 if request.GET.get('period') == '7' else 30
    start = timezone.localdate() - timedelta(days=period - 1)
    counts = dict(
        PlayEvent.objects.filter(
            track__artist=artist,
            created_at__date__gte=start
        ).annotate(day=TruncDate('created_at')).values('day').annotate(total=Count('pk')).order_by('day').values_list('day', 'total')
    )
    dates = [start + timedelta(days=index) for index in range(period)]
    values = [counts.get(day, 0) for day in dates]
    maximum = max(values, default=0)
    points = ' '.join(
        f'{index * 600 / max(period - 1, 1):.1f},{150 - value * 130 / (maximum or 1):.1f}' for index,
        value in enumerate(values)
    )
    return render(request, 'artist_dashboard.html', {
        'artist': artist, 'period': period, 'chart_points': points,
        'chart_values': values, 'chart_dates': dates, 'chart_total': sum(values), 'chart_max': maximum,
        **lists,
        'top_tracks': artist.tracks.order_by('-plays_count', '-pk')[:5],
        'followers_count': artist.followers.count(),
    })


@login_required
def track_editor(request, track_id=None):
    try:
        artist = require_approved_artist(request.user)
    except ValidationError:
        return redirect('artist_application')
    track = get_object_or_404(Track, pk=track_id, artist=artist) if track_id else Track(artist=artist)
    form = TrackForm(request.POST or None, request.FILES or None, instance=track)
    if request.method == 'POST' and form.is_valid():
        if track.pk and track.moderation_status == 'approved' and not form.has_changed():
            messages.info(request, translate_ui('Трек уже опубликован. Изменений нет — повторная проверка не нужна.'))
            return redirect('artist_dashboard')
        # Once submitted, artist edits must return to moderation regardless of the button used.
        submit = request.POST.get('intent') == 'submit' or bool(
            track.pk and track.moderation_status != 'draft'
        )
        with transaction.atomic():
            track = form.save(commit=False)
            prepare_submission(track, submit=submit)
            track.save()
        messages.success(request, translate_ui('Трек отправлен на проверку.') if submit else translate_ui('Черновик сохранён.'))
        return redirect('artist_dashboard')
    return render(request, 'upload_track.html', {'form': form, 'track': track})
