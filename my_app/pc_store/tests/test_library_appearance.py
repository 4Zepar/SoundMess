from django.urls import reverse

from pc_store.models import LibrarySectionView, ListeningHistory
from pc_store.tests.base import AppTestCase


class LibraryAppearanceTests(AppTestCase):
    def test_view_preference_persists_for_one_listener(self):
        self.login()
        profile = reverse('profile')
        save = reverse('set_library_view')
        self.assertContains(self.client.get(profile), 'data-library-view="covers"')
        response = self.client.post(save, {'view': 'list'}, HTTP_ACCEPT='application/json')
        self.assertEqual(response.json(), {'view': 'list'})
        self.assertContains(self.client.get(profile), 'data-library-view="list"')
        self.assertEqual(self.client.post(save, {'view': 'wrong'}).status_code, 400)
        self.assertEqual(self.client.get(save).status_code, 405)
        self.listener.profile.refresh_from_db()
        self.assertEqual(self.listener.profile.library_view, 'list')
        self.login(self.artist_user)
        self.assertContains(self.client.get(profile), 'data-library-view="covers"')
        self.assertRedirects(self.client.post(save, {'view': 'list'}), profile)
        self.client.logout()
        self.assertEqual(self.client.post(save, {'view': 'list'}).status_code, 302)

    def test_tracks_link_to_a_published_release_even_without_artwork(self):
        self.login()
        release = self.make_album(title='Public release without cover')
        self.make_album(owner=self.listener, title='Private mix', is_public=False)
        self.track.likes.add(self.listener)
        listen = ListeningHistory.objects.create(user=self.listener, track=self.track)
        page = self.client.get(reverse('profile'))
        release_link = '<a class="library-track-album" href="{}">{}</a>'
        self.assertContains(page, release_link.format(release.get_absolute_url(), release.title), count=2, html=True)
        self.assertContains(page, f'data-history-entry="{listen.pk}"')
        self.assertContains(page, 'class="history-time"')
        self.assertContains(page, f'data-track-source data-track-id="{self.track.pk}"', count=2)
        self.assertContains(page, f'data-like-id="{self.track.pk}" data-liked="true"', count=2)
        self.assertContains(page, f'href="{self.track.get_absolute_url()}#comments-title"', count=2)

    def test_history_preserves_repeated_listens_and_hides_withdrawn_track_details(self):
        self.login()
        hidden = self.make_track(artist_hidden=True, title='Withdrawn recording')
        for track in (self.track, hidden, self.track):
            ListeningHistory.objects.create(user=self.listener, track=track)

        page = self.client.get(reverse('profile'))
        self.assertContains(page, 'data-list-items="history"')
        self.assertContains(page, 'class="history-time"', count=3)
        self.assertContains(page, f'data-track-source data-track-id="{self.track.pk}"', count=2)
        self.assertContains(page, f'data-like-id="{self.track.pk}" data-liked="false"', count=2)
        self.assertContains(page, 'Трек недоступен')
        self.assertNotContains(page, hidden.title)
        self.assertNotContains(page, f'data-track-source data-track-id="{hidden.pk}"')

    def test_section_choices_inherit_the_existing_default_and_persist_independently(self):
        self.login()
        profile = self.listener.profile
        profile.library_view = 'list'
        profile.save(update_fields=['library_view'])
        save = reverse('set_library_view')
        self.assertEqual(set(profile.library_views.values()), {'list'})

        for section in ('favorites', 'history'):
            response = self.client.post(save, {'section': section, 'view': 'covers'}, HTTP_ACCEPT='application/json')
            self.assertEqual(response.json(), {'view': 'covers'})
        self.assertRedirects(self.client.post(save, {'section': 'favorites', 'view': 'list'}),
                             reverse('profile', fragment='favorites'), fetch_redirect_response=False)
        expected = {'favorites': 'list', 'playlists': 'list', 'saved': 'list', 'history': 'covers', 'pins': 'list'}
        self.assertEqual(profile.library_views, expected)
        self.assertEqual(profile.section_views.count(), 2)
        page = self.client.get(reverse('profile'))
        for section, view in expected.items():
            self.assertContains(page, f'data-tab-panel="{section}" data-library-view="{view}"')
        self.login(self.artist_user)
        self.assertEqual(set(self.artist_user.profile.library_views.values()), {'covers'})

    def test_invalid_section_or_view_does_not_change_the_default_or_another_section(self):
        self.login()
        save = reverse('set_library_view')
        for section, view in (('other', 'list'), ('', 'list'), ('saved', 'invalid')):
            with self.subTest(section=section, view=view):
                self.assertEqual(self.client.post(save, {'section': section, 'view': view}).status_code, 400)
        self.assertFalse(LibrarySectionView.objects.exists())
        self.listener.profile.refresh_from_db()
        self.assertEqual(self.listener.profile.library_view, 'covers')
