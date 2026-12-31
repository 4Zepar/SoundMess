from django.utils.cache import patch_vary_headers


def navigation_shell(get_response):
    def middleware(request):
        request.soundmess_shell = request.headers.get('X-SoundMess-Navigation') == 'shell'
        response = get_response(request)
        if response.get('Content-Type', '').startswith('text/html'):
            patch_vary_headers(response, ('X-SoundMess-Navigation',))
        return response

    return middleware
