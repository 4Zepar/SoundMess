// Let updates activate normally without forcing a running player to reload.
self.addEventListener('activate', event => {
    event.waitUntil(self.clients.claim());
});

self.addEventListener('fetch', event => {
    const { request } = event;
    if (request.method !== 'GET' || request.mode !== 'navigate' || request.destination !== 'document'
        || request.headers.has('Range')) return;
    const url = new URL(request.url);
    if (url.origin !== self.location.origin || url.pathname.startsWith('/media/')
        || /^\/track\/\d+\/audio\//.test(url.pathname)) return;
    event.respondWith(navigate(request));
});

async function navigate(request) {
    try {
        return await fetch(request);
    } catch {
        // The fallback travels with the worker. Never store pages, account data or audio.
        const language = request.headers.get('Accept-Language') || self.navigator.language;
        const en = language.startsWith('en');
        return new Response(`{% include 'pwa/offline.html' %}`, {
            status: 503,
            headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' },
        });
    }
}
