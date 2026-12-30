from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from pc_store.models import RadioPreferences
from pc_store.services.radio import recommend, taste_for


class Command(BaseCommand):
    help = 'Сравнивает три порции радио на одном снимке каталога.'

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
            for label, strategy in (
                ('Популярность', 'baseline'), ('Радио без границы порций', 'previous'), ('Радио', 'current'),
            ):
                tracks = []
                for _ in range(3):
                    heard = [track.pk for track in tracks]
                    if strategy == 'current':
                        last = tracks[-1] if tracks else None
                        selection = recommend(
                            user, exclude=[last.pk] if last else [], recent=heard,
                            last_artist=last.artist_id if last else None, position=len(heard),
                        )
                    else:
                        selection = recommend(user, exclude=heard, baseline=strategy == 'baseline')
                    tracks.extend(track for track, _ in selection)
                artists = [track.artist_id for track in tracks]
                new = len(set(artists) - known_artists)
                preferred = sum(track.genre in genres for track in tracks)
                repeats = len(tracks) - len({track.pk for track in tracks})
                adjacent = sum(first == second for first, second in zip(artists, artists[1:]))
                providers = ', '.join(sorted({track.source_provider or 'local' for track in tracks}))
                self.stdout.write(
                    f'  {label} · в любимых жанрах {preferred}/{len(tracks)} · '
                    f'новых артистов {new}/{len(set(artists))} · повторов треков {repeats} · '
                    f'соседей одного артиста {adjacent}/{max(len(artists) - 1, 0)} · источники {providers or "нет"}'
                )
