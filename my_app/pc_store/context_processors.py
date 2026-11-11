from .permissions import can_manage_users


def navigation(request):
    artist = None
    if request.user.is_authenticated:
        artist = getattr(request.user, 'artist', None)
    return {
        'accent': request.user.profile.accent if request.user.is_authenticated else 'orange',
        'equalizer_settings': request.user.profile.equalizer if request.user.is_authenticated else {},
        'playlist_options': list(
            request.user.albums.filter(is_public=False, is_favorite_folder=False).values('id', 'title')
        ) if request.user.is_authenticated else [],
        'current_artist': artist,
        'can_manage_users': can_manage_users(request.user),
    }
