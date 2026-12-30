from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.urls import reverse

from pc_store.models import Artist, Follow, LibraryPin
from .base import AppTestCase


class ArtistPinTests(AppTestCase):
    def pin_artist(self, pinned):
        return self.client.post(
            reverse('pin_item', args=['artist', self.artist.pk]),
            {'pinned': pinned}, content_type='application/json',
        )

    def test_artist_pin_shares_the_existing_list_and_visibility(self):
        self.assertEqual(self.pin_artist(True).status_code, 401)
        self.login()
        album = self.make_album()
        track_pin = LibraryPin.objects.create(user=self.listener, track=self.track, position=2)
        album_pin = LibraryPin.objects.create(user=self.listener, album=album, position=3)
        marker = f'data-pinned-item="artist-{self.artist.pk}"'

        for _ in range(2):
            response = self.pin_artist(True)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()['pinned'])
            self.assertIn(marker, response.json()['html'])
        artist_pin, *older = self.listener.library_pins.all()
        self.assertEqual((artist_pin.artist, artist_pin.position), (self.artist, 4))
        self.assertEqual(older, [album_pin, track_pin])
        self.assertContains(self.client.get(reverse('home')), marker)

        response = self.client.post(reverse('reorder_pin'), {
            'pin': artist_pin.pk, 'anchor': track_pin.pk, 'side': 'after',
        }, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(self.listener.library_pins.all()), [album_pin, track_pin, artist_pin])

        self.artist.moderation_status = 'pending'
        self.artist.save(update_fields=['moderation_status'])
        self.assertNotContains(self.client.get(reverse('home')), marker)
        self.assertEqual(self.pin_artist(True).status_code, 404)
        response = self.pin_artist(False)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(marker, response.json()['html'])
        self.assertFalse(self.listener.library_pins.filter(artist=self.artist).exists())

    def test_artist_pin_must_be_unique_and_have_exactly_one_target(self):
        LibraryPin.objects.create(user=self.listener, artist=self.artist)
        album = self.make_album()
        for fields in ({}, {'artist': self.artist}, {'artist': self.artist, 'track': self.track},
                       {'artist': self.artist, 'album': album}, {'track': self.track, 'album': album}):
            with self.subTest(fields=fields), self.assertRaises(IntegrityError), transaction.atomic():
                LibraryPin.objects.create(user=self.listener, **fields)

    def test_catalog_and_artist_details_include_card_state(self):
        self.login()
        LibraryPin.objects.create(user=self.listener, artist=self.artist)
        Follow.objects.create(follower=self.listener, artist=self.artist)

        catalog = self.client.get(reverse('artist_list'))
        artist = next(artist for artist in catalog.context['artists'] if artist.pk == self.artist.pk)
        profile = self.client.get(self.artist.get_absolute_url())
        for artist in (artist, profile.context['artist']):
            self.assertTrue(artist.is_pinned)
            self.assertTrue(artist.is_following)
            self.assertTrue(artist.has_playable_tracks)

    def test_similar_artist_cards_include_state_in_ranked_order(self):
        User = get_user_model()
        near = Artist.objects.create(user=User.objects.create_user(username='z-near'), moderation_status='approved')
        distant = Artist.objects.create(user=User.objects.create_user(username='a-distant'), moderation_status='approved')
        self.make_track(artist=near)
        self.make_track(artist=distant)
        self.make_track(artist=distant, genre='jazz')
        LibraryPin.objects.create(user=self.listener, artist=near)
        Follow.objects.create(follower=self.listener, artist=distant)
        self.login()

        for route in ('artist_detail', 'artist_similar'):
            with self.subTest(route=route):
                response = self.client.get(reverse(route, args=[self.artist.pk]))
                self.assertEqual(
                    [(artist.pk, artist.is_pinned, artist.is_following) for artist in response.context['similar_artists']],
                    [(near.pk, True, False), (distant.pk, False, True)],
                )


class ArtistQueueTests(AppTestCase):
    def test_queue_uses_the_first_five_actually_playable_public_tracks(self):
        queue_url = f'/artist/{self.artist.pk}/queue/'
        playable = [self.make_track(plays_count=plays) for plays in range(1, 7)]
        self.make_track(artist_hidden=True, plays_count=30)
        self.make_track(moderation_status='pending', plays_count=29)
        self.make_track(audio_file='', plays_count=28)
        self.make_track(audio_file='music/missing.wav', plays_count=27)
        self.make_track(source_provider='jamendo', source_id='no-stream', plays_count=26)
        self.make_track(source_provider='jamendo', source_id='removed', source_available=False,
                        stream_url='https://example.org/removed', plays_count=25)

        response = self.client.get(queue_url)
        self.assertEqual(response.status_code, 200)
        tracks = response.json()['tracks']
        self.assertEqual([track['id'] for track in tracks], [str(track.pk) for track in reversed(playable[1:])])
        self.assertEqual(tracks[0]['artist_url'], self.artist.get_absolute_url())
        self.assertEqual(tracks[0]['url'], reverse('track_audio', args=[playable[-1].pk]))
        self.assertTrue(all(track['countable'] for track in tracks))
        self.assertEqual(self.client.post(queue_url).status_code, 405)

        self.artist.moderation_status = 'pending'
        self.artist.save(update_fields=['moderation_status'])
        self.assertEqual(self.client.get(queue_url).status_code, 404)
