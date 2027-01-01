from django.urls import reverse

from .base import AppTestCase, cover_upload


class CatalogTests(AppTestCase):
    def test_artist_release_covers_use_catalog_cards_in_profile_and_dashboard(self):
        album = self.make_album(cover=cover_upload())
        draft = self.make_album(title='Unpublished release', moderation_status='draft', cover=cover_upload('draft.png'))
        response = self.client.get(reverse('artist_detail', args=[self.artist.pk]))
        self.assertTemplateUsed(response, 'includes/album_card.html')
        self.assertContains(response, f'src="{album.cover.url}"')
        self.assertNotContains(response, draft.title)

        self.login(self.artist_user)
        response = self.client.get(reverse('artist_dashboard'))
        self.assertTemplateUsed(response, 'includes/album_card.html')
        self.assertContains(response, f'src="{album.cover.url}"')
        self.assertContains(response, f'src="{draft.cover.url}"')
        self.assertContains(response, f'href="{reverse("edit_release", args=[album.pk])}"')
        self.assertContains(response, 'badge-approved')
        self.assertContains(response, 'badge-draft')

    def test_artist_discography_paginates_tracks_and_public_releases_together(self):
        single_track = self.make_track(title='Track inside single', release_year=1990)
        single = self.make_album(title='Public single', release_type='single', release_year=1990, tracks=[single_track])
        self.make_album(title='Hidden release', moderation_status='draft')
        for number in range(25):
            self.make_track(title=f'Standalone {number}', release_year=2000 + number)

        url = reverse('artist_discography', args=[self.artist.pk])
        first = self.client.get(url)
        self.assertEqual(first.context['page_obj'].paginator.count, 27)
        self.assertContains(first, 'Standalone 24')
        self.assertNotContains(first, 'Hidden release')
        last = self.client.get(url, {'page': 2, '_list': 'results'})
        self.assertContains(last, f'data-list-item="album-{single.pk}"')
        self.assertContains(last, 'Сингл')
        self.assertNotContains(last, single_track.title)

    def test_artist_popular_tracks_and_personal_likes(self):
        popular = self.make_track(title='Most played', plays_count=100)
        liked = self.make_track(title='Personal favorite', plays_count=10)
        liked.likes.add(self.listener)
        draft = self.make_track(title='Hidden draft', plays_count=200, moderation_status='draft')
        draft.likes.add(self.listener)

        url = reverse('artist_tracks', args=[self.artist.pk])
        guest = self.client.get(url)
        self.assertEqual(list(guest.context['page_obj'])[:2], [popular, liked])
        self.assertFalse(list(self.client.get(url, {'liked': 1}).context['page_obj']))
        self.login()
        profile = self.client.get(reverse('artist_detail', args=[self.artist.pk]))
        self.assertEqual(profile.context['liked_tracks'], [liked])
        self.assertEqual(list(self.client.get(url, {'liked': 1}).context['page_obj']), [liked])

    def test_artist_track_filters_are_scoped_and_used_when_loading_more(self):
        for index in range(25):
            self.make_track(title=f'Рок-песня {index:02d}', genre='rock', release_type='single', plays_count=index)
        self.make_track(title='Рок-песня без публикации', genre='rock', moderation_status='draft')
        self.make_track(title='Рок-песня в альбоме', genre='rock', release_type='album')
        url = reverse('artist_tracks', args=[self.artist.pk])
        filters = {'search': 'РОК-ПЕСНЯ', 'genre': 'rock', 'release_type': 'single', 'sort': 'popular'}
        page = self.client.get(url, filters)
        self.assertEqual(page.context['page_obj'].paginator.count, 25)
        self.assertEqual(page.context['page_obj'][0].title, 'Рок-песня 24')
        continuation = self.client.get(url, {**filters, 'page': 2, '_list': 'results'})
        self.assertContains(continuation, 'Рок-песня 00')
        self.assertNotContains(continuation, 'Рок-песня 24')

    def test_multiple_filters_apply_together(self):
        wanted = self.make_track(
            title='Wanted song',
            genre='indie',
            mood='relax',
            tempo='slow',
            release_year=2020,
            duration_seconds=200,
            lyrics='Lyrics',
            is_explicit=True
        )
        response = self.client.get(
            reverse('home'),
            {
                'genre': 'indie',
                'mood': 'relax',
                'tempo': 'slow',
                'release_year_from': 2019,
                'release_year_to': 2021,
                'duration': 'standard',
                'has_lyrics': 'on',
                'explicit': 'on'
            }
        )
        self.assertEqual(list(response.context['tracks']), [wanted])

    def test_invalid_year_range_is_reported(self):
        response = self.client.get(reverse('home'), {'release_year_from': 2025, 'release_year_to': 2020})
        self.assertContains(response, 'Начальный год не может')
        self.assertEqual(response.context['page_obj'].paginator.count, 0)

    def test_duration_boundaries_are_not_ambiguous(self):
        at_three = self.make_track(duration_seconds=180)
        at_five = self.make_track(duration_seconds=300)
        standard = self.client.get(reverse('home'), {'duration': 'standard'}).context['tracks']
        self.assertEqual(set(standard), {at_three, at_five})
        short = self.client.get(reverse('home'), {'duration': 'short'}).context['tracks']
        self.assertIn(self.track, short)
        self.assertNotIn(at_three, short)

    def test_popularity_and_likes_sorting(self):
        popular = self.make_track(plays_count=20)
        self.track.likes.add(self.listener)
        self.assertEqual(self.client.get(reverse('home'), {'sort': 'popular'}).context['tracks'][0], popular)
        self.assertEqual(self.client.get(reverse('home'), {'sort': 'liked'}).context['tracks'][0], self.track)

    def test_search_orders_exact_titles_first_and_matches_cyrillic_case(self):
        exact = self.make_track(title='Ёлка')
        prefix = self.make_track(title='Ёлка над рекой')
        substring = self.make_track(title='Старая Ёлка')
        release_track = self.make_track(title='Сосны', lyrics='ёлка')
        self.make_album(title='Ёлка', tracks=[release_track])
        results = self.client.get(reverse('home'), {'search': 'ёлКА'}).context['tracks']
        self.assertEqual(list(results), [exact, prefix, substring, release_track])

    def test_private_playlist_title_is_not_searchable(self):
        self.make_album(owner=self.listener, is_public=False, title='Private secret')
        response = self.client.get(reverse('home'), {'search': 'Private secret'})
        self.assertEqual(response.context['page_obj'].paginator.count, 0)

    def test_release_pages_keep_global_sort_and_counts(self):
        albums = []
        for plays in range(26):
            track = self.make_track(title=f'Song {plays}', plays_count=plays)
            albums.append(self.make_album(title=f'Release {plays}', tracks=[track]))
        self.make_album(title='Private', is_public=False)
        url = reverse('release_list')
        first = self.client.get(url, {'sort': 'popular'})
        second = self.client.get(url, {'sort': 'popular', 'page': 2, '_list': 'results'})
        self.assertEqual(first.context['page_obj'].paginator.count, 26)
        self.assertEqual(list(first.context['albums']) + list(second.context['albums']), albums[::-1])
        self.assertEqual(first.context['albums'][0].total_plays, 25)

    def test_release_duration_includes_all_tracks_after_genre_filter(self):
        long_track = self.make_track(duration_seconds=400, genre='indie')
        album = self.make_album(tracks=[self.track, long_track])
        response = self.client.get(reverse('release_list'), {'genre': 'rock', 'duration': 'long'})
        self.assertIn(album, response.context['albums'])
        result = response.context['albums'][0]
        self.assertEqual(result.total_duration, 520)
        self.assertEqual(result.track_count, 2)

    def test_artist_analytics_supports_both_periods(self):
        self.login(self.artist_user)
        for period in (7, 30):
            response = self.client.get(reverse('artist_dashboard'), {'period': period})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(response.context['chart_values']), period)
