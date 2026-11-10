import io
import math
import os
import sys
import wave
from array import array
from datetime import timedelta
from getpass import getpass
from uuid import uuid5, NAMESPACE_URL

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from pc_store.models import Album, Artist, Comment, Follow, PlayEvent, RadioPreferences, Track
from pc_store.services.payments import adjust_balance
from pc_store.services.albums import set_album_tracks


def sample_audio(index):
    """Generate an original instrumental loop using only synthesized notes."""
    rate, seconds = 12000, 40
    beat = (0.48, 0.62, 0.55, 0.52, 0.70, 0.57)[index]
    root = (45, 48, 43, 41, 50, 47)[index]
    chords = (0, -2, 3, 5) if index % 2 == 0 else (0, 5, 2, -3)
    steps = (0, 7, 3, 12, 7, 3, 10, 7) if index % 2 == 0 else (0, 4, 7, 12, 7, 11, 4, 7)
    bar = beat * 4
    notes = []
    for measure in range(math.ceil(seconds / bar)):
        base = root + chords[measure % len(chords)]
        pitches = [440 * 2 ** ((base + 12 + offset - 69) / 12) for offset in steps]
        notes.append((440 * 2 ** ((base - 69) / 12), pitches))
    frames = array('h')
    for sample in range(rate * seconds):
        moment = sample / rate
        measure = int(moment / bar)
        beat_time = moment % beat
        note_time = moment % (beat / 2)
        bass, melody = notes[measure]
        pitch = melody[min(7, int((moment - measure * bar) / (beat / 2)))]
        lead = math.sin(math.tau * pitch * note_time) * min(1, note_time * 85) * math.exp(-12 * note_time)
        low = math.sin(math.tau * bass * beat_time) * min(1, beat_time * 40) * math.exp(-6 * beat_time)
        pulse = math.sin(math.tau * 50 * beat_time) * min(1, beat_time * 200) * math.exp(-30 * beat_time)
        envelope = min(1, moment * 2, (seconds - moment) * 2)
        frames.append(round(2600 * envelope * (lead + 0.6 * low + 0.25 * pulse)))
    if sys.byteorder != 'little':
        frames.byteswap()
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(frames.tobytes())
    return output.getvalue()


class Command(BaseCommand):
    help = 'Создаёт демонстрационные аккаунты. Опционально добавляет явно обозначенное тестовое аудио.'

    def add_arguments(self, parser):
        parser.add_argument('--with-sample-audio', action='store_true')

    @transaction.atomic
    def handle(self, *args, **options):
        password = os.environ.get('SOUNDMESS_DEMO_PASSWORD') or getpass('Пароль новых демо-аккаунтов: ')
        if len(password) < 10:
            raise CommandError('Используйте пароль длиной не менее 10 символов.')
        accounts = {}
        for name, group in (
            ('demo_listener', None), ('demo_indie', None), ('demo_pulse', None), ('demo_echo', None),
            ('demo_admin', 'Администраторы'),
        ):
            user, created = get_user_model().objects.get_or_create(username=name)
            if created:
                user.set_password(password)
                user.is_staff = bool(group)
                user.save(update_fields=['password', 'is_staff'])
                if group:
                    user.groups.add(Group.objects.get(name=group))
                self.stdout.write(f'Создан {name}')
            else:
                self.stdout.write(f'{name} уже существует; пароль и права не изменены.')
            accounts[name] = user
        artists = []
        for name in ('demo_pulse', 'demo_echo'):
            user = accounts[name]
            artist, created = Artist.objects.get_or_create(
                user=user,
                defaults={
                    'bio': 'Демонстрационный артист. Аудио создано синтезатором SoundMess для локального показа.',
                    'moderation_status': 'approved'
                },
            )
            if created:
                user.profile.role = 'artist'
                user.profile.save(update_fields=['role'])
            artists.append(artist)
        listener = accounts['demo_listener']
        RadioPreferences.objects.get_or_create(user=listener, defaults={'genres': ['electronic']})
        RadioPreferences.objects.get_or_create(user=accounts['demo_indie'], defaults={'genres': ['indie']})
        adjust_balance(
            user=listener, amount_cents=2500, operation_key='seed-demo:opening-balance',
            description='Начальный демонстрационный баланс',
        )
        Follow.objects.get_or_create(follower=listener, artist=artists[0])
        if options['with_sample_audio']:
            self.create_catalog(artists, listener, accounts['demo_indie'])
        self.stdout.write(self.style.SUCCESS('Демо готово. Реальные платежи не выполняются.'))

    def create_catalog(self, artists, listener, indie_listener):
        now = timezone.now()
        tracks = []
        for index, title in enumerate(
            ('Пульс', 'Тихий вечер', 'Орбита', 'Ночной город', 'Отражение', 'Рассвет')
        ):
            artist = artists[index % 2]
            track, created = Track.objects.get_or_create(
                artist=artist, title=f'[Демо] {title}',
                defaults={
                    'moderation_status': 'approved', 'published_at': now,
                    'duration_seconds': 40, 'release_year': now.year,
                    'genre': ('electronic', 'indie', 'rock')[index % 3],
                    'mood': ('energetic', 'relax', 'melancholic')[index % 3],
                    'tempo': ('fast', 'slow', 'medium')[index % 3],
                },
            )
            if created:
                track.audio_file.save(f'demo-{index + 1}.wav', ContentFile(sample_audio(index)))
                for day in range(14):
                    for event_index in range((day + index) % 4):
                        token = uuid5(NAMESPACE_URL, f'soundmess-demo:{track.pk}:{day}:{event_index}').hex
                        event = PlayEvent.objects.create(track=track, user=listener, playback_token=token)
                        PlayEvent.objects.filter(pk=event.pk).update(created_at=now - timedelta(days=day))
                track.plays_count = track.play_events.count()
                track.save(update_fields=['plays_count'])
            tracks.append(track)
        for artist in artists:
            album, created = Album.objects.get_or_create(
                owner=artist.user, title='[Демо] Звуковые зарисовки', is_public=True,
                defaults={
                    'moderation_status': 'approved',
                    'published_at': now,
                    'release_type': 'ep',
                    'release_year': now.year
                },
            )
            if created:
                set_album_tracks(album, (track for track in tracks if track.artist_id == artist.pk))
        playlist, created = Album.objects.get_or_create(
            owner=listener,
            title='[Демо] Моя подборка',
            is_public=False
        )
        if created:
            set_album_tracks(playlist, tracks[:3])
        tracks[0].likes.add(listener)
        tracks[1].likes.add(indie_listener)
        Comment.objects.get_or_create(
            author=listener, track=tracks[0], text='Тестовый комментарий с таймкодом.',
            defaults={'timestamp_seconds': 12},
        )
