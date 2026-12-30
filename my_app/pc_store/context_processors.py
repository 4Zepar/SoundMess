import re

from .constants import ACCENTS
from .permissions import can_manage_users
from .selectors import library_pins


def relative_luminance(rgb):
    channels = [channel / 255 for channel in rgb]
    linear = [channel / 12.92 if channel <= .04045 else ((channel + .055) / 1.055) ** 2.4 for channel in channels]
    return sum(channel * weight for channel, weight in zip(linear, (.2126, .7152, .0722)))


def navigation(request):
    if getattr(request, 'list_fragment', False):
        return {}
    profile = request.user.profile if request.user.is_authenticated else None
    accent = profile.accent if profile else 'orange'
    theme = profile.theme if profile else 'dark'
    accent_hex = ACCENTS.get(accent, (accent, ''))[0]
    if not re.fullmatch(r'#[0-9a-fA-F]{6}', accent_hex):
        accent_hex = ACCENTS['orange'][0]
    rgb = [int(accent_hex[index:index + 2], 16) for index in (1, 3, 5)]
    luminance = relative_luminance(rgb)
    surface = relative_luminance((241, 240, 237) if theme == 'light' else (32, 32, 32))
    contrast = (max(surface, luminance) + .05) / (min(surface, luminance) + .05)
    return {
        'accent': accent,
        'accent_hex': accent_hex,
        'accent_rgb': ' '.join(map(str, rgb)),
        'accent_contrast': '#000' if luminance >= .179 else '#fff',
        'accent_ink': accent_hex if contrast >= 4.5 else 'color-mix(in srgb, var(--accent) 32%, var(--text))',
        'theme': theme,
        'library_pins': library_pins(request.user),
        'equalizer_settings': profile.playback_equalizer if profile else {},
        'playlist_options': [
            {'id': playlist.pk, 'title': playlist.title, 'url': playlist.get_absolute_url()}
            for playlist in request.user.albums.filter(is_public=False, is_favorite_folder=False).only('title')
        ] if request.user.is_authenticated else [],
        'current_artist': getattr(request.user, 'artist', None) if profile else None,
        'can_manage_users': can_manage_users(request.user),
    }
