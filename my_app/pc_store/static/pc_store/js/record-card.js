import { tr } from './i18n.js';

export function artistLink(link, track) {
    link.textContent = track.artist;
    const url = track.artist_url || (Number(track.artist_id) > 0 ? '/artist/' + Number(track.artist_id) + '/' : '');
    if (url) link.href = url;
    else link.removeAttribute('href');
}

export function recordCard(track, onPlay, templateId = 'record-card') {
    const card = document.getElementById(templateId).content.firstElementChild.cloneNode(true);
    Object.assign(card.dataset, {
        trackId: track.id, title: track.title, artist: track.artist, artistId: track.artist_id || '',
        artistUrl: track.artist_url || '', url: track.url, cover: track.cover || '', detail: track.detail,
        duration: track.duration || 0, tempo: track.tempo || '', mood: track.mood || '',
        liked: Boolean(track.liked), disliked: Boolean(track.disliked), countable: Boolean(track.countable),
    });
    const title = card.querySelector('.record-title');
    title.textContent = track.title;
    title.href = track.detail;
    artistLink(card.querySelector('.record-artist'), track);
    const image = card.querySelector('img');
    const fallback = card.querySelector('.art-placeholder');
    fallback.dataset.pixelPattern = String(Number(track.id) % 3 + 1);
    if (track.cover) {
        image.addEventListener('error', () => {
            image.hidden = true;
            fallback.hidden = false;
        }, { once: true });
        fallback.hidden = true;
        image.hidden = false;
        image.src = track.cover;
    }
    const play = card.querySelector('[data-card-play]');
    play.setAttribute('aria-label', tr('Воспроизвести') + ' · ' + track.title);
    play.addEventListener('click', onPlay);
    const time = card.querySelector('.record-duration');
    const seconds = Math.floor(track.duration || 0);
    time.textContent = seconds ? Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0') : '';
    const like = card.querySelector('.record-like');
    like.dataset.likeId = track.id;
    like.dataset.liked = String(Boolean(track.liked));
    like.setAttribute('aria-pressed', like.dataset.liked);
    like.classList.toggle('is-liked', Boolean(track.liked));
    like.disabled = !track.countable;
    if (track.liked) like.setAttribute('aria-label', tr('Убрать из любимого'));
    const more = card.querySelector('[data-media-options]');
    more.dataset.mediaId = track.id;
    more.dataset.mediaName = track.title;
    more.setAttribute('aria-label', tr('Ещё') + ' · ' + track.title);
    const pin = card.querySelector('[data-cover-pin]');
    if (pin) {
        pin.dataset.mediaId = track.id;
        pin.dataset.mediaName = track.title;
        pin.setAttribute('aria-pressed', String(Boolean(document.querySelector(
            '[data-pinned-item="track-' + CSS.escape(track.id) + '"]'
        ))));
        const comments = card.querySelector('.cover-comment');
        if (track.detail) comments.href = track.detail + '#comments-title';
        else comments.hidden = true;
    }
    return card;
}
