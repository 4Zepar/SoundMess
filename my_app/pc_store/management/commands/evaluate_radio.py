from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from pc_store.models import RadioPreferences
from pc_store.services.radio import recommend, taste_for


class Command(BaseCommand):
    help = 'Сравнивает первую порцию радио с очередью по популярности на одном каталоге.'

    def add_arguments(self, parser):
        parser.add_argument('listeners', nargs='+', help='Имена слушателей для сравнения.')

    def handle(self, *args, **options):
        User = get_user_model()
        for username in options['listeners']:
            try:
                user = User.objects.get(username=username)
            except User.DoesNotExist as error:
                raise CommandError(f'Слушатель {username} не найден.') from error
            genres = RadioPreferences.objects.filter(user=user).values_list('genres', flat=True).first() or []
            _, known_artists, _ = taste_for(user)
            self.stdout.write(f'{username} ({", ".join(genres) or "жанры не выбраны"})')
            for baseline, label in ((False, 'Радио'), (True, 'Популярность')):
                tracks = [track for track, _ in recommend(user, baseline=baseline)]
                artists = [track.artist_id for track in tracks]
                new = len(set(artists) - known_artists)
                preferred = sum(track.genre in genres for track in tracks)
                repeats = len(tracks) - len({track.pk for track in tracks})
                self.stdout.write(
                    f'  {label} · треков {len(tracks)} · в любимых жанрах {preferred} · '
                    f'новых артистов {new}/{len(set(artists))} · повторов треков {repeats}'
                )
