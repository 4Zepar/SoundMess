from datetime import timedelta

from django.utils.translation import gettext_lazy as translate_ui
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from pc_store.forms import ArtistApplicationForm, OwnTrackFilterForm, TrackForm
from pc_store.models import Album, Artist, PlayEvent, Track
from pc_store.selectors import album_cards, filter_artist_tracks
from pc_store.services.lists import batch, render_batches
from pc_store.services.publication import prepare_submission, require_approved_artist, validate_audio_quota
from pc_store.services.waveforms import enqueue_waveform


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
    form = OwnTrackFilterForm(request.GET)
    track_page = batch(request, filter_artist_tracks(artist.tracks.all(), form), 'tracks_page')
    albums = album_cards(Album.objects.filter(owner=request.user, is_public=True), request.user).order_by('-created_at', '-pk')
    album_page = batch(request, albums, 'albums_page')
    lists = {
        'tracks': track_page.object_list, 'albums': album_page.object_list,
        'track_page': track_page, 'album_page': album_page,
        'track_total': artist.tracks.count(),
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
        'track_filter': form,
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
    original_file = track.audio_file.name
    original_status = track.moderation_status
    form = TrackForm(request.POST or None, request.FILES or None, instance=track)
    if request.method == 'POST' and form.is_valid():
        if track.pk and track.moderation_status == 'approved' and not form.has_changed():
            messages.info(request, translate_ui('Трек уже опубликован. Изменений нет — повторная проверка не нужна.'))
            return redirect('artist_dashboard')
        # Once submitted, artist edits must return to moderation regardless of the button used.
        submit = request.POST.get('intent') == 'submit' or bool(
            track.pk and track.moderation_status != 'draft'
        )
        upload = form.cleaned_data.get('audio_file')
        added_audio = isinstance(upload, UploadedFile)
        try:
            with transaction.atomic():
                Artist.objects.select_for_update().get(pk=artist.pk)
                if track_id:
                    current = Track.objects.select_for_update().get(pk=track_id, artist=artist)
                    if (current.audio_file.name, current.moderation_status) != (original_file, original_status):
                        raise ValidationError(translate_ui('Трек изменился. Откройте редактор заново.'))
                    track.artist_hidden = current.artist_hidden
                    if not added_audio:
                        track.waveform_peaks = current.waveform_peaks
                        track.waveform_version = current.waveform_version
                        track.waveform_state = current.waveform_state
                if added_audio:
                    validate_audio_quota(artist, track_id, upload)
                track = form.save(commit=False)
                prepare_submission(track, submit=submit)
                track.save()
                if added_audio:
                    enqueue_waveform(track, form.audio_duration)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, translate_ui('Трек отправлен на проверку.') if submit else translate_ui('Черновик сохранён.'))
            return redirect('artist_dashboard')
    return render(request, 'upload_track.html', {'form': form, 'track': track})


@login_required
@require_POST
def track_visibility(request, track_id):
    try:
        artist = require_approved_artist(request.user)
    except ValidationError:
        return redirect('artist_application')
    change = request.POST.get('visibility')
    with transaction.atomic():
        track = get_object_or_404(
            Track.objects.select_for_update(), pk=track_id, artist=artist, source_provider='',
        )
        if track.moderation_status != 'approved' or change not in {'hide', 'show'}:
            messages.error(request, translate_ui('Видимость можно изменить у одобренного трека.'))
        elif change == 'show' and not settings.PUBLICATION_ENABLED:
            messages.error(request, translate_ui('Публикация временно приостановлена.'))
        else:
            track.artist_hidden = change == 'hide'
            track.save(update_fields=['artist_hidden'])
            messages.success(request, translate_ui('Трек скрыт из каталога.') if track.artist_hidden
                             else translate_ui('Трек снова доступен в каталоге.'))
    return redirect('artist_dashboard')
