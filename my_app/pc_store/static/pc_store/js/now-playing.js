import { tr } from './i18n.js';
import { api } from './http.js';

export class NowPlaying {
    constructor(player) {
        this.player = player;
        this.dialog = document.getElementById('now-playing');
        this.opener = document.getElementById('player-details-toggle');
        this.mobile = matchMedia('(max-width: 700px)');
        this.controls = [...this.dialog.querySelectorAll('[data-player-control]')];
        this.position = this.element('now-progress');
        this.position.addEventListener('input', () => {
            this.player.audio.currentTime = Number(this.position.value);
            this.player.updateProgress();
        });
        this.controls.forEach(button => button.addEventListener('click', () => this.compactControl(button).click()));
        this.opener.addEventListener('click', () => this.toggle());
        document.getElementById('player-bar').addEventListener('click', event => {
            if (!event.target.closest('button, a, input')) this.toggle();
        });
        this.dialog.addEventListener('close', () => {
            if (this.dialog.open) return;
            this.request?.abort();
            this.opener.setAttribute('aria-expanded', 'false');
        });
        document.addEventListener('keydown', event => {
            if (event.key === 'Escape' && this.dialog.open && !this.mobile.matches && !document.querySelector('dialog:modal')) {
                this.dialog.close();
                this.opener.focus({ preventScroll: true });
            }
        });
        this.mobile.addEventListener('change', () => {
            if (this.dialog.open) {
                this.dialog.close();
                this.open();
            }
        });
        this.element('now-cover').addEventListener('error', event => {
            event.target.hidden = true;
            this.element('now-placeholder').hidden = false;
        });
    }

    element(id) {
        return document.getElementById(id);
    }

    compactControl(button) {
        return this.element('player-' + button.dataset.playerControl);
    }

    toggle() {
        if (!this.player.current) return;
        if (this.dialog.open) this.dialog.close();
        else this.open();
    }

    open() {
        if (this.mobile.matches) this.dialog.showModal();
        else this.dialog.show();
        this.opener.setAttribute('aria-expanded', 'true');
        this.sync();
        this.player.updateProgress();
        this.load();
    }

    render(track) {
        this.opener.disabled = false;
        if (this.trackId === track.id) return;
        this.trackId = track.id;
        this.dialog.scrollTop = 0;
        this.loadedId = null;
        this.request?.abort();
        this.element('now-title').textContent = track.title;
        this.element('now-artist').textContent = track.artist;
        this.element('now-artist').removeAttribute('href');
        this.element('now-comments').href = track.detail;
        this.element('now-add').dataset.addTrack = track.id;
        this.element('now-add').disabled = !track.countable;
        const cover = this.element('now-cover');
        cover.hidden = !track.cover;
        this.element('now-placeholder').hidden = Boolean(track.cover);
        if (track.cover) cover.src = track.cover;
        else cover.removeAttribute('src');
        this.element('now-lyrics').querySelector('details').open = false;
        for (const id of ['now-meta', 'now-status', 'now-release', 'now-lyrics', 'now-related', 'now-source']) {
            this.element(id).hidden = true;
        }
        if (this.dialog.open) this.load();
    }

    async load() {
        const id = this.trackId;
        if (!id || this.loadedId === id) return;
        this.request?.abort();
        const request = new AbortController();
        this.request = request;
        const status = this.element('now-status');
        status.hidden = false;
        status.textContent = tr('Загружаем сведения о треке…');
        try {
            const info = await api('/track/' + id + '/info/', {}, { method: 'GET', signal: request.signal });
            if (request.signal.aborted) return;
            this.loadedId = id;
            status.hidden = true;
            this.element('now-artist').href = info.artist_url;
            const meta = this.element('now-meta');
            meta.textContent = [info.genre, info.year].filter(Boolean).join(' · ');
            meta.hidden = !meta.textContent;
            if (info.release) {
                const link = this.element('now-release-link');
                link.textContent = info.release.title;
                link.href = info.release.url;
                this.element('now-release').hidden = false;
            }
            if (info.lyrics) {
                this.element('now-lyrics-text').textContent = info.lyrics;
                this.element('now-lyrics').hidden = false;
            }
            if (info.source) {
                const source = this.element('now-source');
                source.textContent = tr('Оригинал на ') + info.source.label;
                source.href = info.source.url;
                source.hidden = false;
            }
            this.renderRelated(info.related);
        } catch {
            if (!request.signal.aborted) status.textContent = tr('Сведения о треке пока недоступны.');
        }
    }

    renderRelated(tracks) {
        this.element('now-related').hidden = !tracks.length;
        this.element('now-related-list').replaceChildren(...tracks.map(track => {
            const item = document.createElement('li');
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'btn btn-ghost';
            button.textContent = track.title + ' · ' + track.artist;
            button.addEventListener('click', () => this.player.playFromList(track, tracks));
            item.append(button);
            return item;
        }));
    }

    sync() {
        if (!this.dialog.open) return;
        for (const button of this.controls) {
            const compact = this.compactControl(button);
            button.disabled = compact.disabled;
            button.classList.toggle('is-active', compact.classList.contains('is-active'));
            for (const attr of ['aria-label', 'aria-pressed']) {
                if (compact.hasAttribute(attr)) button.setAttribute(attr, compact.getAttribute(attr));
            }
            button.querySelector('use').setAttribute('href', compact.querySelector('use').getAttribute('href'));
        }
        const track = this.player.current;
        const like = this.element('now-like');
        like.disabled = !track?.countable;
        like.dataset.likeId = track?.id || '';
        like.dataset.liked = String(Boolean(track?.liked));
        like.classList.toggle('is-liked', Boolean(track?.liked));
        like.setAttribute('aria-pressed', like.dataset.liked);
        like.setAttribute('aria-label', track?.liked ? tr('Убрать из любимого') : tr('Добавить в любимое'));
        const dislike = this.dialog.querySelector('[data-radio-dislike]');
        dislike.hidden = !track?.countable;
        dislike.setAttribute('aria-pressed', String(Boolean(track?.disliked)));
        dislike.textContent = track?.disliked ? tr('Отменить реакцию') : tr('Не нравится');
        this.element('now-context').textContent = this.player.radio.active ? tr('Радио SoundMess') : tr('Сейчас играет');
    }

    syncProgress(position, duration, currentTime, totalTime) {
        if (!this.dialog.open) return;
        this.position.max = duration;
        this.position.value = position;
        this.position.disabled = !duration;
        this.position.setAttribute('aria-valuetext', currentTime + tr(' из ') + totalTime);
        this.element('now-current-time').textContent = currentTime;
        this.element('now-total-time').textContent = totalTime;
    }
}
