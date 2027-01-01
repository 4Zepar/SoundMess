import json

from django.contrib.staticfiles import finders
from django.templatetags.static import static
from django.urls import reverse
from PIL import Image

from .base import AppTestCase


class ProgressiveAppTests(AppTestCase):
    def test_links_on_full_pages_only(self):
        manifest = reverse('pwa_manifest')
        worker = reverse('pwa_worker')
        for name in ('home', 'radio_page', 'login'):
            response = self.client.get(reverse(name))
            self.assertContains(response, f'rel="manifest" href="{manifest}"', count=1)
            self.assertContains(response, f'data-worker="{worker}"', count=1)
            self.assertContains(response, static('pc_store/pwa/apple-touch-icon.png'), count=1)
        shell = self.client.get(reverse('radio_page'), HTTP_X_SOUNDMESS_NAVIGATION='shell')
        self.assertNotContains(shell, 'rel="manifest"')
        self.assertNotContains(shell, 'data-worker=')

    def test_manifest_and_installed_icons(self):
        response = self.client.get(reverse('pwa_manifest'))
        self.assertEqual(response['Content-Type'], 'application/manifest+json')
        manifest = json.loads(response.content)
        self.assertEqual(manifest['name'], 'SoundMess')
        self.assertEqual(manifest['display'], 'standalone')
        for field in ('id', 'start_url', 'scope'):
            self.assertEqual(manifest[field], reverse('home'))
        self.assertEqual([shortcut['url'] for shortcut in manifest['shortcuts']],
                         [reverse('radio_page'), reverse('profile')])
        self.assertEqual({(icon['sizes'], icon['purpose']) for icon in manifest['icons']}, {
            ('192x192', 'any'), ('512x512', 'any'), ('512x512', 'maskable'),
        })
        for icon in manifest['icons']:
            path = icon['src'].removeprefix(static('pc_store/'))
            with Image.open(finders.find('pc_store/' + path)) as image:
                self.assertEqual(image.format, 'PNG')
                self.assertEqual(image.size, tuple(map(int, icon['sizes'].split('x'))))
                if icon['purpose'] == 'maskable':
                    self.assertEqual(image.convert('RGBA').getchannel('A').getextrema(), (255, 255))
        with Image.open(finders.find('pc_store/pwa/apple-touch-icon.png')) as icon:
            self.assertEqual(icon.size, (180, 180))

    def test_install_resources_are_account_independent_and_revalidated(self):
        self.assertEqual(reverse('pwa_worker'), '/sw.js')
        resources = [reverse('pwa_worker'), reverse('pwa_manifest')]
        guest = [self.client.get(url) for url in resources]
        self.assertTrue(guest[0]['Content-Type'].startswith('text/javascript'))
        self.login()
        for url, public in zip(resources, guest):
            signed_in = self.client.get(url)
            self.assertEqual(public.status_code, 200)
            self.assertEqual(public.content, signed_in.content)
            self.assertIn('no-cache', signed_in['Cache-Control'])
            self.assertEqual(self.client.head(url).status_code, 200)
            self.assertEqual(self.client.post(url).status_code, 405)
