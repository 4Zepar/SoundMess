import { tr } from './i18n.js?v=station-feedback';
import { api, ApiError, confirmAction, mediaToast, toast } from './http.js?v=20261121';
import { coverQueueSource, formatTime, trackData } from './player.js?v=radio-pixels-fade';
import { MediaMenu } from './media-menu.js?v=menu-bounds';
import { installPinOrder } from './pin-order.js?v=pin-scroll';
import { PRESETS } from './equalizer.js?v=radio-pixels';

function node(tag, className, text) {
    const result = document.createElement(tag);
    if (className) result.className = className;
    if (text !== undefined) result.textContent = text;
    return result;
}

function reactionAttribute(control) {
    return control.getAttribute('role') === 'menuitemcheckbox' ? 'aria-checked' : 'aria-pressed';
}

function setLikeControl(control, liked) {
    control.dataset.liked = String(liked);
    control.classList.toggle('is-liked', liked);
    const attribute = reactionAttribute(control);
    control.setAttribute(attribute, String(liked));
    if (attribute === 'aria-pressed') {
        control.setAttribute('aria-label', liked ? tr('Убрать из любимого') : tr('Добавить в любимое'));
    }
}

export class Actions {
    constructor(player, navigation) {
        this.player = player;
        this.navigation = navigation;
        this.pending = new Set();
        this.pinWrites = Promise.resolve();
        this.stationRequest = 0;
        this.mediaMenu = document.getElementById('media-menu');
        this.popover = new MediaMenu(this.mediaMenu, document.getElementById('playlist-menu'));
        const coverArt = '.cover-tile:not(.library-cover) > .cover-image, [data-library-view="covers"] .library-cover > .cover-image';
        document.addEventListener('pointerdown', event => {
            this.touchCover = event.pointerType !== 'mouse' && event.target.closest(coverArt);
            if (this.revealedCover && !this.revealedCover.contains(event.target)) {
                this.revealedCover.classList.remove('is-revealed');
                this.revealedCover = null;
            }
        }, true);
        document.addEventListener('click', event => {
            const art = event.target.closest(coverArt);
            if (event.detail && art && art === this.touchCover && !art.closest('[data-library-view="list"]')
                && !art.parentElement.classList.contains('is-revealed')) {
                event.preventDefault();
                event.stopPropagation();
                this.revealedCover = art.parentElement;
                this.revealedCover.classList.add('is-revealed');
            }
            this.touchCover = null;
        }, true);
        installPinOrder((row, anchor, side) => this.writePins('order', {
            pin: row.dataset.pinId, anchor: anchor.dataset.pinId, side,
        }));
        document.addEventListener('click', event => {
            if (event.defaultPrevented) return;
            if (event.target.closest('[data-play-track], [data-card-play], [data-radio-mode], [data-menu-radio], [data-play-release], [data-player-control], #player-toggle, #player-next, #player-prev')) this.coverRequest?.abort();
        }, true);
        this.objectURLs = new Set();
        this.filterTimer = null;
        this.externalResults = new Map();
        document.addEventListener('click', event => this.onClick(event));
        document.addEventListener('submit', event => this.onSubmit(event));
        document.addEventListener('change', event => this.onChange(event));
        document.addEventListener('input', event => this.onInput(event));
        document.addEventListener('keydown', event => this.onKeyDown(event));
        document.addEventListener('play', event => {
            if (event.target.matches('[data-audio-preview]')) this.player.pause();
        }, true);
    }

    mount() {
        const radio = this.player.radio;
        if (radio.active && radio.account !== document.getElementById('app-shell').dataset.user) radio.stop();
        this.player.setEqualizer(JSON.parse(document.getElementById('equalizer-settings').textContent));
        this.player.sync();
        this.player.trackMoments.mount();
        const tab = location.hash.slice(1);
        if (document.querySelector('[data-tab="' + CSS.escape(tab) + '"]')) this.selectTab(tab, false);
        const filterToggle = document.querySelector('[data-filter-toggle]');
        if (filterToggle) {
            const filters = filterToggle.form.querySelector('details.filters');
            const sync = () => filterToggle.setAttribute('aria-expanded', String(filters.open));
            filterToggle.hidden = false;
            filterToggle.addEventListener('click', () => { filters.open = !filters.open; });
            filters.addEventListener('toggle', sync);
            sync();
        }
        const lookup = document.querySelector('[data-external-search]');
        if (lookup) this.externalTimer = setTimeout(() => this.lookupExternal(lookup), 550);
        const discovery = document.querySelector('[data-radio-discovery]');
        if (discovery) discovery.checked = this.player.radio.discovery;
    }

    unmount() {
        this.popover.close(false);
        this.coverRequest?.abort();
        clearTimeout(this.filterTimer);
        clearTimeout(this.externalTimer);
        this.externalController?.abort();
        for (const url of this.objectURLs) URL.revokeObjectURL(url);
        this.objectURLs.clear();
    }

    async lookupExternal(lookup, attempts = 0) {
        if (!lookup.isConnected) return;
        const query = lookup.dataset.externalSearch.trim();
        const key = query.toLowerCase();
        const status = lookup.querySelector('[role="status"]');
        const skeleton = lookup.querySelector('.loading-skeleton');
        const cached = this.externalResults.get(key);
        if (cached && cached.expires > Date.now()) {
            status.textContent = cached.message;
            return;
        }
        const controller = new AbortController();
        this.externalController = controller;
        status.textContent = lookup.dataset.loading;
        skeleton.hidden = false;
        let retrying = false;
        const url = location.href;
        try {
            const data = await api(lookup.dataset.url, { query }, { signal: controller.signal });
            const input = document.querySelector('#catalog-search input[name="search"]');
            if (!lookup.isConnected || controller.signal.aborted || location.href !== url || input?.value.trim() !== query) return;
            if (data.status === 'pending' && attempts < 12) {
                retrying = true;
                this.externalTimer = setTimeout(() => this.lookupExternal(lookup, attempts + 1), 1500);
                return;
            }
            const message = data.message || (data.status === 'pending' ? lookup.dataset.unavailable : '');
            this.externalResults.set(key, { message, expires: Date.now() + (data.status === 'ready' ? 600000 : 12000) });
            status.textContent = message;
            if (data.status === 'ready') await this.navigation.navigate(url, { replace: true, preserveScroll: true, preserveFocus: true });
        } catch {
            if (!controller.signal.aborted && lookup.isConnected) status.textContent = lookup.dataset.unavailable;
        } finally {
            if (!retrying) skeleton.hidden = true;
        }
    }

    requireLogin() {
        if (document.getElementById('app-shell').dataset.authenticated === 'true') return false;
        this.navigation.login();
        return true;
    }

    handleError(error) {
        if (error instanceof ApiError && error.status === 401) this.navigation.login();
        else toast(error instanceof ApiError ? error.message : tr('Не удалось выполнить действие. Попробуйте ещё раз.'), true);
    }

    async onClick(event) {
        const target = event.target;
        try {
            for (const menu of document.querySelectorAll('.mobile-more[open], .sidebar-more[open]')) {
                if (!menu.contains(target)) menu.open = false;
            }
            const tab = target.closest('[data-tab]');
            if (tab) { this.selectTab(tab.dataset.tab); return; }
            const close = target.closest('[data-close-dialog]');
            if (close) { close.closest('dialog').close(); return; }
            const options = target.closest('[data-media-options]');
            if (options) { this.openMediaMenu(options); return; }
            const feedback = target.closest('[data-station-feedback], [data-station-undo]');
            if (feedback) { await this.stationFeedback(feedback); return; }
            const menuLike = target.closest('[data-menu-like]');
            if (menuLike) {
                this.popover.close();
                if (this.menuItem.kind === 'album') this.menuItem.albumLike?.click();
                else await this.like(menuLike);
                return;
            }
            if (target.closest('[data-menu-follow]')) {
                const control = this.menuItem.followControl;
                this.popover.close();
                control?.click();
                return;
            }
            const cover = target.closest('[data-media-play]');
            if (cover) { await this.playCover(cover); return; }
            const save = target.closest('[data-save-album]');
            if (save) { await this.saveAlbum(save); return; }
            const addToPlaylist = target.closest('[data-menu-add]');
            if (addToPlaylist) {
                this.showPlaylists(this.menuItem.track, addToPlaylist);
                return;
            }
            if (target.closest('[data-menu-queue]')) {
                this.popover.close();
                const track = this.menuItem.track;
                mediaToast(track, tr(this.player.addManual(track) ? 'Трек добавлен в очередь' : 'Трек уже выбран.'));
                return;
            }
            if (target.closest('[data-menu-dislike], [data-menu-detail], [data-menu-artist]')) this.popover.close();
            if (target.closest('[data-menu-radio]')) {
                const item = this.menuItem;
                this.popover.close();
                await this.startStation({ mode: item.kind, seed: item.id, name: item.name }, item.track, true);
                return;
            }
            const pin = target.closest('[data-menu-pin], [data-unpin], [data-cover-pin]');
            if (pin) {
                const item = pin.hasAttribute('data-menu-pin') ? this.menuItem : {
                    kind: pin.dataset.unpin || pin.dataset.coverPin, id: pin.dataset.mediaId,
                    name: pin.dataset.mediaName || pin.closest('.pin-row').querySelector('strong').textContent,
                };
                const pinned = !pin.hasAttribute('data-unpin') && !this.isPinned(item);
                this.popover.close();
                if (this.requireLogin()) return;
                await this.writePins('pin/' + item.kind + '/' + item.id, { pinned }, item);
                return;
            }
            if (target.closest('[data-radio-next]')) { this.player.next(true); return; }
            const startRadio = target.closest('[data-radio-mode]');
            if (startRadio) {
                const radio = this.player.radio;
                const main = startRadio.hasAttribute('data-radio-main');
                if (main && radio.hasCurrent) { this.player.toggle(); return; }
                if (startRadio.matches('.station-choice[aria-pressed="true"], .artist-station[aria-pressed="true"]') && radio.hasCurrent) {
                    if (this.player.audio.paused) this.player.play();
                    return;
                }
                startRadio.disabled = true;
                const details = startRadio.closest('details');
                if (details) details.open = false;
                const row = startRadio.closest('[data-track-source]');
                try {
                    await this.startStation(main && radio.active ? radio.mode : {
                        mode: startRadio.dataset.radioMode,
                        genre: startRadio.dataset.radioGenre || '',
                        seed: startRadio.dataset.radioSeed || null,
                        name: startRadio.dataset.radioName || '',
                    }, row ? trackData(row) : null, startRadio.hasAttribute('data-open-station'));
                } finally {
                    startRadio.disabled = false;
                }
                return;
            }
            const queueAdd = target.closest('[data-queue-add]');
            if (queueAdd) {
                const track = this.trackForAction(queueAdd);
                const added = this.player.addManual(track);
                mediaToast(track, added ? tr('Трек добавлен в очередь') : tr('Трек уже выбран.'));
                return;
            }
            const dislike = target.closest('[data-radio-dislike]');
            if (dislike) { await this.dislike(dislike); return; }
            const release = target.closest('[data-play-release]');
            if (release) {
                const source = release.dataset.playRelease;
                if (this.player.queueSource === source && !this.player.radio.active) {
                    this.player.toggle();
                } else {
                    const tracks = JSON.parse(document.getElementById('release-track-queue').textContent);
                    this.player.playFromList(tracks[0], tracks, source, { toggleCurrent: false });
                }
                return;
            }
            const play = target.closest('[data-play-track]');
            if (play) { this.player.playFromRow(play.closest('[data-track-source]')); return; }
            const like = target.closest('[data-like-id]');
            if (like && like.dataset.likeId) { await this.like(like); return; }
            const follow = target.closest('[data-follow-id]');
            if (follow) { await this.follow(follow); return; }
            const add = target.closest('[data-add-track]');
            if (add) { this.showPlaylists(this.trackForAction(add), add); return; }
            const remove = target.closest('[data-remove-track]');
            if (remove) { await this.removeTrack(remove); return; }
            const reply = target.closest('[data-reply]');
            if (reply) {
                const form = reply.parentElement.querySelector('.reply-form');
                form.hidden = !form.hidden;
                if (!form.hidden) form.elements.text.focus();
                return;
            }
            const timestamp = target.closest('[data-seek-track]');
            if (timestamp) {
                const row = document.querySelector('[data-track-source][data-track-id="' + timestamp.dataset.seekTrack + '"]');
                if (row) this.player.seekTo(row, Number(timestamp.dataset.seconds));
                return;
            }
            const row = target.closest('.track-row');
            if (row && !target.closest('a, button, input, form, select')) this.player.playFromRow(row);
        } catch (error) {
            this.handleError(error);
        }
    }

    async startStation(options, track, openPage) {
        const request = ++this.stationRequest;
        this.player.equalizer.prepare();
        if (options.mode === 'track' && !track) {
            const info = await api('/track/' + options.seed + '/info/', {}, { method: 'GET' });
            if (request !== this.stationRequest) return;
            track = info.track;
        }
        const starting = this.player.radio.start(options, options.mode === 'track' ? track : null);
        if (openPage) {
            this.player.now.dialog.close();
            if (!document.querySelector('[data-radio-main]')) {
                await this.navigation.navigate(new URL('/radio/', location.origin).href);
            }
        }
        await starting;
    }

    isPinned(item) {
        return Boolean(document.querySelector('[data-pinned-item="' + CSS.escape(item.kind + '-' + item.id) + '"]'));
    }

    stationTrack(button, id) {
        const radio = this.player.radio;
        if (!radio.active || !button.isConnected || radio.account !== document.getElementById('app-shell').dataset.user) return null;
        if (button.closest('#queue-list')) return radio.upcoming.find(track => track.id === id);
        if (!button.closest('[data-radio-record], #now-options')) return null;
        const current = this.player.current;
        return current?.radioSession === radio.sessionId && current.id === id ? current : null;
    }

    async stationFeedback(button) {
        const radio = this.player.radio;
        const undo = button.hasAttribute('data-station-undo');
        const inMenu = this.mediaMenu.contains(button);
        const station = inMenu ? this.menuItem?.station : radio.mode;
        if (inMenu) this.popover.close();
        if (button.hidden || button.disabled || !station || station !== radio.mode) return;
        const item = this.menuItem;
        const track = undo ? radio.lastFeedback?.track : this.stationTrack(item.opener, item.id);
        if (!track) return;
        const action = undo ? radio.lastFeedback.action : button.dataset.stationFeedback;
        const enabled = undo ? !radio.lastFeedback.enabled : !radio.feedbackEnabled(action, track);
        const dialog = inMenu && item.opener.closest('dialog[open]');
        if (this.requireLogin()) return;
        if (!await radio.setFeedback(station, track, action, enabled, undo)) return;
        const message = !enabled ? 'Настройка станции отменена.' : action === 'less_artist'
            ? 'Этот артист будет звучать реже на этой станции.' : 'Трек исключён из этой станции.';
        mediaToast(track, tr(message));
        const lostFocus = document.activeElement === document.body || document.activeElement === dialog;
        if (inMenu && !item.opener.isConnected && lostFocus) {
            const next = dialog?.open ? dialog.querySelector('#queue-list [data-media-options]') || dialog.querySelector('[data-close-dialog]') :
                document.querySelector('[data-radio-record] [data-media-options]') || document.querySelector('[data-radio-main]');
            next?.focus({ preventScroll: true });
        }
        if (undo && !inMenu && button.hidden && document.activeElement === document.body) {
            document.querySelector('[data-radio-main]')?.focus({ preventScroll: true });
        }
    }

    openMediaMenu(button, focusLast = false) {
        if (this.popover.opener === button) { this.popover.close(); return; }
        const { mediaOptions: kind, mediaId: id, mediaName: name } = button.dataset;
        const row = button.closest('[data-track-source]');
        const track = kind === 'track' ? (row ? trackData(row) : this.player.current?.id === id ? this.player.current : null) : null;
        this.menuItem = { kind, id, name, track, opener: button };
        const radioTrack = kind === 'track' && this.stationTrack(button, id);
        const station = this.player.radio;
        this.menuItem.station = radioTrack ? station.mode : null;
        for (const action of this.mediaMenu.querySelectorAll('[data-station-feedback]')) {
            action.hidden = !radioTrack;
            action.disabled = station.feedbackPending;
            action.setAttribute('aria-checked', String(Boolean(radioTrack && station.feedbackEnabled(action.dataset.stationFeedback, radioTrack))));
        }
        const undo = this.mediaMenu.querySelector('[data-station-undo]');
        undo.hidden = !radioTrack || !station.lastFeedback;
        undo.disabled = station.feedbackPending;
        const menuLike = this.mediaMenu.querySelector('[data-menu-like]');
        const card = button.closest('.cover-tile, .release-hero');
        const albumLike = kind === 'album' && card?.querySelector('[data-save-album], .release-like');
        const followControl = kind === 'artist' && card?.querySelector('[data-follow-id]');
        this.menuItem.albumLike = albumLike;
        this.menuItem.followControl = followControl;
        const follow = this.mediaMenu.querySelector('[data-menu-follow]');
        follow.hidden = !followControl;
        if (followControl) follow.querySelector('span').textContent = followControl.dataset.following === 'true'
            ? follow.dataset.unfollowLabel : follow.dataset.followLabel;
        const artistLink = this.mediaMenu.querySelector('[data-menu-artist]');
        artistLink.hidden = kind !== 'artist';
        if (kind === 'artist') artistLink.href = button.dataset.artistUrl;
        menuLike.hidden = !albumLike && !track?.countable;
        menuLike.disabled = kind === 'track' && this.pending.has('like:' + id);
        if (kind === 'track') menuLike.dataset.likeId = id;
        else delete menuLike.dataset.likeId;
        setLikeControl(menuLike, albumLike ? albumLike.getAttribute('aria-pressed') === 'true' : Boolean(track?.liked));
        const radio = this.mediaMenu.querySelector('[data-menu-radio]');
        const albumLabel = button.hasAttribute('data-playlist') ? 'Радио по плейлисту' : 'Радио по альбому';
        radio.querySelector('span').textContent = kind === 'artist' ? radio.dataset.artistLabel : tr(kind === 'track' ? 'Радио по треку' : albumLabel);
        radio.disabled = kind === 'track' && Boolean(track && (!track.url || !track.countable));
        this.mediaMenu.querySelector('[data-menu-pin] span').textContent = tr(this.isPinned(this.menuItem) ? 'Открепить' : 'Закрепить');
        const dislike = this.mediaMenu.querySelector('[data-menu-dislike]');
        dislike.dataset.dislikeId = id;
        dislike.setAttribute('aria-checked', String(Boolean(track?.disliked)));
        for (const action of this.mediaMenu.querySelectorAll('[data-menu-queue], [data-menu-add], [data-menu-detail], [data-menu-dislike]')) {
            action.hidden = kind !== 'track' || !track;
        }
        this.mediaMenu.querySelector('[data-menu-queue]').disabled = !track?.url;
        this.mediaMenu.querySelector('[data-menu-add]').disabled = !track?.countable;
        if (track?.detail) this.mediaMenu.querySelector('[data-menu-detail]').href = track.detail + '#comments-title';
        this.popover.show(button, this.mediaMenu, focusLast);
    }

    writePins(action, data, item) {
        const account = document.getElementById('app-shell').dataset.user;
        const sameUser = () => account === document.getElementById('app-shell').dataset.user;
        this.pinWrites = this.pinWrites.then(async () => {
            if (!sameUser()) return;
            const url = action === 'order' ? '/library/pins/order/' : '/library/' + action + '/';
            const result = await api(url, data);
            if (!sameUser()) return;
            this.refreshPins(result.html);
            if (item) {
                document.querySelectorAll('[data-cover-pin="' + item.kind + '"][data-media-id="' + item.id + '"]').forEach(button => {
                    button.setAttribute('aria-pressed', String(result.pinned));
                });
                const message = tr(result.pinned ? 'Добавлено в закреплённое' : 'Убрано из закреплённого');
                if (result.media) mediaToast(result.media, message);
                else toast(message + ' · ' + item.name);
            } else toast(tr('Порядок закреплений сохранён.'));
        }).catch(error => this.handleError(error));
        return this.pinWrites;
    }

    refreshPins(html) {
        const template = document.createElement('template');
        template.innerHTML = html;
        const focusedRegion = document.activeElement.closest('[data-pin-region]');
        const row = document.activeElement.closest('[data-pin-id]');
        const previous = focusedRegion && [...focusedRegion.children].indexOf(row);
        const grip = document.activeElement.hasAttribute('data-pin-grip');
        for (const region of document.querySelectorAll('[data-pin-region]')) {
            region.replaceChildren(template.content.cloneNode(true));
        }
        if (focusedRegion && previous >= 0) {
            const links = focusedRegion.querySelectorAll('.pin-link');
            const fallback = focusedRegion.closest('.sidebar')?.querySelector('.sidebar-more summary') || document.getElementById('tab-pins');
            const moved = grip && focusedRegion.querySelector('[data-pin-id="' + row.dataset.pinId + '"] [data-pin-grip]');
            (moved || links[Math.min(previous, links.length - 1)] || fallback)?.focus({ preventScroll: true });
            if (moved) moved.scrollIntoView({ block: 'nearest', inline: 'nearest' });
        }
        this.player.syncCoverButtons();
    }

    async playCover(button) {
        const { mediaPlay: kind, mediaId: id } = button.dataset;
        const source = coverQueueSource(kind, id);
        this.coverRequest?.abort();
        if (this.player.isCoverCurrent(kind, id)) {
            this.player.toggle();
            return;
        }
        const controller = new AbortController();
        this.coverRequest = controller;
        this.player.equalizer.prepare();
        button.setAttribute('aria-busy', 'true');
        try {
            const url = '/' + kind + '/' + id + (kind === 'track' ? '/info/' : '/queue/');
            const result = await api(url, {}, { method: 'GET', signal: controller.signal });
            const tracks = kind === 'track' ? [result.track] : result.tracks;
            if (!tracks[0]?.url) { toast(tr('Нет доступных треков.')); return; }
            this.player.playFromList(tracks[0], tracks, source, { toggleCurrent: false });
        } catch (error) {
            if (!controller.signal.aborted) throw error;
        } finally {
            if (this.coverRequest === controller) this.coverRequest = null;
            button.removeAttribute('aria-busy');
        }
    }

    async saveAlbum(button) {
        if (this.requireLogin()) return;
        const id = button.dataset.saveAlbum;
        const key = 'album:' + id;
        if (this.pending.has(key)) return;
        this.pending.add(key);
        try {
            const { saved, media, message } = await api('/album/' + id + '/favorite/', { saved: button.getAttribute('aria-pressed') !== 'true' });
            for (const control of document.querySelectorAll('[data-save-album="' + id + '"]')) {
                control.setAttribute('aria-pressed', String(saved));
            }
            mediaToast(media, message);
            if (document.querySelector('#app-shell[data-page="profile"]')) {
                await this.navigation.navigate(location.href, { replace: true, preserveScroll: true });
            }
        } finally {
            this.pending.delete(key);
        }
    }

    trackForAction(button) {
        if (this.mediaMenu.contains(button)) return this.menuItem.track;
        const row = button.closest('[data-track-source]');
        if (!row) return this.player.current;
        const track = trackData(row);
        const cover = row.closest('[data-album-cover]')?.dataset.albumCover;
        if (!track.cover && cover) track.cover = cover;
        return track;
    }

    async like(button) {
        if (this.requireLogin()) return;
        const id = button.dataset.likeId;
        const key = 'like:' + id;
        if (this.pending.has(key)) return;
        const track = this.trackForAction(button);
        const origin = this.mediaMenu.contains(button) ? this.menuItem.opener : button;
        this.pending.add(key);
        const controls = [...document.querySelectorAll('[data-like-id="' + id + '"]')];
        controls.forEach(control => { control.disabled = true; });
        try {
            const result = await api(button.dataset.likeUrl || '/like/toggle/' + id + '/', { liked: button.dataset.liked !== 'true' });
            this.player.updateTrackReaction(id, result.liked ? { liked: true, disliked: false } : { liked: false });
            for (const control of controls) {
                if (control.dataset.likeId !== id) continue;
                setLikeControl(control, result.liked);
            }
            document.querySelectorAll('[data-like-count="' + id + '"]').forEach(count => { count.textContent = result.like_count; });
            document.querySelectorAll('[data-track-source][data-track-id="' + id + '"]').forEach(row => { row.dataset.liked = String(result.liked); });
            if (result.liked) {
                document.querySelectorAll('[data-track-source][data-track-id="' + id + '"]')
                    .forEach(row => { row.dataset.disliked = 'false'; });
                this.updateDislikeButtons(id, false);
            }
            this.player.setLiked(id, result.liked);
            if (result.liked) this.player.radio.setDislike(id, false);
            else this.player.radio.refresh();
            mediaToast(track, result.liked ? tr('Трек добавлен в любимое') : tr('Трек убран из любимого'));
            const shell = document.getElementById('app-shell');
            const artistPageChanged = shell.dataset.page === 'artist_detail'
                && shell.querySelector('[data-track-source][data-track-id="' + id + '"]');
            const showingLikedTracks = shell.dataset.page === 'artist_tracks'
                && new URLSearchParams(location.search).get('liked') === '1';
            if (shell.dataset.page === 'profile' || artistPageChanged || showingLikedTracks) {
                const entry = origin.closest('[data-history-entry]');
                const control = origin.matches('[data-media-options]') ? '[data-media-options]' : '[data-like-id]';
                const focusSelector = entry && `[data-history-entry="${entry.dataset.historyEntry}"] ${control}`;
                await this.navigation.navigate(location.href, { replace: true, preserveScroll: true, focusSelector });
            }
        } finally {
            this.pending.delete(key);
            controls.forEach(control => { control.disabled = false; });
        }
    }

    async dislike(button) {
        if (this.requireLogin()) return;
        const id = button.dataset.dislikeId || this.player.current?.id;
        if (!id || button.disabled) return;
        const track = this.trackForAction(button);
        button.disabled = true;
        try {
            const { disliked, like_count: count } = await api('/radio/track/' + id + '/dislike/', {
                disliked: button.getAttribute(reactionAttribute(button)) !== 'true',
            });
            this.player.updateTrackReaction(id, disliked ? { disliked: true, liked: false } : { disliked: false });
            this.updateDislikeButtons(id, disliked);
            if (disliked) {
                this.player.setLiked(id, false);
                document.querySelectorAll('[data-like-id="' + id + '"]').forEach(control => {
                    setLikeControl(control, false);
                });
                document.querySelectorAll('[data-like-count="' + id + '"]')
                    .forEach(label => { label.textContent = count; });
            }
            document.querySelectorAll('[data-track-source][data-track-id="' + id + '"]').forEach(row => {
                row.dataset.disliked = String(disliked);
                if (disliked) row.dataset.liked = 'false';
            });
            this.player.sync();
            this.player.radio.setDislike(id, disliked);
            mediaToast(track, disliked ? tr('Этот трек больше не появится в радио.') : tr('Реакция отменена.'));
        } finally {
            button.disabled = false;
        }
    }

    async follow(button) {
        if (this.requireLogin()) return;
        const id = button.dataset.followId;
        const key = 'follow:' + id;
        if (this.pending.has(key)) return;
        const user = document.getElementById('app-shell').dataset.user;
        this.pending.add(key);
        button.disabled = true;
        try {
            const result = await api(button.dataset.followUrl, { following: button.dataset.following !== 'true' });
            if (document.getElementById('app-shell').dataset.user !== user) return;
            const label = tr(result.following ? 'Вы подписаны' : 'Подписаться');
            for (const control of document.querySelectorAll('[data-follow-id="' + id + '"]')) {
                control.dataset.following = String(result.following);
                control.setAttribute('aria-pressed', String(result.following));
                const copy = control.querySelector('[data-follow-label]');
                if (copy) {
                    copy.textContent = label;
                    control.classList.toggle('btn-secondary', result.following);
                } else {
                    control.setAttribute('aria-label', label + ' · ' + control.dataset.followName);
                }
            }
            document.querySelectorAll('[data-followers-count="' + id + '"]').forEach(count => { count.textContent = result.followers_count; });
        } finally {
            this.pending.delete(key);
            button.disabled = false;
        }
    }

    showPlaylists(track, trigger) {
        if (this.requireLogin()) { this.popover.close(); return; }
        if (!track?.id) return;
        if (trigger === this.popover.add && this.popover.childOpen) { this.popover.closeChild(); return; }
        const list = document.getElementById('playlist-options-list');
        list.replaceChildren();
        const option = document.getElementById('playlist-option').content.firstElementChild;
        const playlists = JSON.parse(document.getElementById('playlist-options').textContent);
        let saving = false;
        for (const playlist of playlists) {
            const button = option.cloneNode(true);
            button.querySelector('span').textContent = playlist.title;
            button.title = playlist.title;
            button.addEventListener('click', async () => {
                if (saving) return;
                saving = true;
                button.setAttribute('aria-busy', 'true');
                try {
                    const result = await api('/album/add-track/', { track_id: track.id, album_id: playlist.id });
                    if (list.contains(button) && this.popover.playlists.matches(':popover-open')) this.popover.close();
                    const message = result.status === 'exists'
                        ? tr('Трек уже в плейлисте «%s»') : tr('Трек добавлен в плейлист «%s»');
                    mediaToast(track, message, playlist);
                } catch (error) {
                    this.handleError(error);
                } finally {
                    saving = false;
                    button.removeAttribute('aria-busy');
                }
            });
            list.append(button);
        }
        if (!playlists.length) list.append(node('p', 'playlist-empty', tr('Создай плейлист, чтобы добавить в него трек.')));
        this.popover.showPlaylists(trigger);
    }

    async removeTrack(button) {
        const track = this.trackForAction(button);
        const { albumTitle: title, albumUrl: url } = button.closest('[data-album-title]').dataset;
        if (!await confirmAction(tr('Убрать трек из этого плейлиста или релиза?'), button)) return;
        button.disabled = true;
        try {
            await api('/album/remove-track/', { track_id: button.dataset.removeTrack, album_id: button.dataset.albumId });
            mediaToast(track, tr('Трек убран из «%s»'), { title, url });
            await this.navigation.navigate(location.href, { replace: true, preserveScroll: true });
        } finally {
            button.disabled = false;
        }
    }

    selectTab(name, updateURL = true) {
        const tabs = [...document.querySelectorAll('[data-tab]')];
        for (const tab of tabs) {
            const selected = tab.dataset.tab === name;
            tab.setAttribute('aria-selected', String(selected));
            tab.tabIndex = selected ? 0 : -1;
        }
        for (const element of document.querySelectorAll('[data-tab-panel], [data-tab-tools]')) {
            element.hidden = (element.dataset.tabPanel ?? element.dataset.tabTools) !== name;
        }
        if (updateURL) history.replaceState({ ...history.state }, '', location.pathname + location.search + '#' + name);
    }

    onKeyDown(event) {
        const options = event.target.closest('[data-media-options]');
        if (options && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
            event.preventDefault();
            this.openMediaMenu(options, event.key === 'ArrowUp');
            return;
        }
        const menu = event.target.closest('.mobile-more[open], .sidebar-more[open]');
        if (menu && event.key === 'Escape') {
            menu.open = false;
            menu.querySelector('summary').focus();
            return;
        }
        const tab = event.target.closest('[data-tab]');
        if (!tab || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const tabs = [...tab.parentElement.querySelectorAll('[data-tab]')];
        let index = tabs.indexOf(tab);
        if (event.key === 'Home') index = 0;
        else if (event.key === 'End') index = tabs.length - 1;
        else index = (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
        this.selectTab(tabs[index].dataset.tab);
        tabs[index].focus();
    }

    updateDislikeButtons(id, disliked) {
        document.querySelectorAll('[data-dislike-id="' + id + '"]').forEach(button => {
            button.setAttribute(reactionAttribute(button), String(disliked));
            button.classList.toggle('is-disliked', disliked);
        });
    }

    async onSubmit(event) {
        const equalizer = event.target.closest('[data-equalizer-form]');
        if (equalizer) {
            event.preventDefault();
            const submit = equalizer.querySelector('button[type="submit"]');
            if (submit.disabled) return;
            submit.disabled = true;
            const data = new FormData(equalizer);
            const settings = { enabled: data.has('enabled'), bands: data.getAll('band').map(Number), level: Number(data.get('level')) };
            try {
                const saved = await api(equalizer.dataset.saveUrl, settings);
                this.player.setEqualizer(saved);
                document.getElementById('equalizer-settings').textContent = JSON.stringify(saved);
                equalizer.querySelector('[data-eq-status]').textContent = tr('Эквалайзер сохранён.');
            } catch (error) {
                this.handleError(error);
            } finally {
                submit.disabled = false;
            }
            return;
        }
        const preferences = event.target.closest('[data-radio-preferences]');
        if (preferences) {
            event.preventDefault();
            const button = preferences.querySelector('button[type="submit"]');
            if (button.disabled) return;
            button.disabled = true;
            try {
                await api('/radio/preferences/', { genres: new FormData(preferences).getAll('genre') });
                this.player.radio.refresh();
                toast(tr('Музыкальные предпочтения сохранены.'));
            } catch (error) {
                this.handleError(error);
            } finally {
                button.disabled = false;
            }
            return;
        }
        const form = event.target.closest('[data-comment-form]');
        if (!form) return;
        event.preventDefault();
        if (this.requireLogin() || form.dataset.submitting === 'true') return;
        form.dataset.submitting = 'true';
        const button = form.querySelector('button[type="submit"], button:not([type])');
        button.disabled = true;
        try {
            const comment = await api(form.dataset.url, {
                text: form.elements.text.value,
                timestamp_seconds: this.player.timeFor(form.dataset.trackId),
                ...(form.dataset.parentId ? { parent_id: Number(form.dataset.parentId) } : {}),
            });
            if (!form.isConnected) return;
            const parent = form.dataset.parentId && document.querySelector('[data-comment-id="' + form.dataset.parentId + '"]');
            const depth = parent ? Number(parent.dataset.depth) + 1 : 0;
            const item = this.commentNode(comment, form.dataset.trackId, depth);
            const root = document.querySelector('[data-comment-root]');
            if (parent) parent.querySelector('.comment-replies').append(item);
            else if (root) {
                item.dataset.listItem = comment.id;
                item.dataset.listLocal = '';
                root.append(item);
                this.player.trackMoments.add(comment.timestamp_seconds);
            }
            root?.querySelector('.empty-comments')?.remove();
            form.reset();
            if (parent) form.hidden = true;
        } catch (error) {
            this.handleError(error);
        } finally {
            delete form.dataset.submitting;
            button.disabled = false;
        }
    }

    commentNode(comment, trackId, depth) {
        const article = node('article', 'comment-node');
        article.dataset.commentId = comment.id;
        article.dataset.depth = depth;
        const avatar = node('div', 'avatar');
        if (comment.avatar) {
            const image = document.createElement('img');
            image.src = comment.avatar;
            image.alt = '';
            avatar.append(image);
        } else avatar.textContent = comment.author.slice(0, 1).toUpperCase();
        const body = node('div', 'comment-body');
        const meta = node('div', 'comment-meta');
        const timestamp = node('button', 'timestamp', formatTime(comment.timestamp_seconds));
        timestamp.type = 'button';
        timestamp.dataset.seekTrack = trackId;
        timestamp.dataset.seconds = comment.timestamp_seconds;
        meta.append(node('strong', '', comment.author), timestamp);
        body.append(meta, node('p', '', comment.text));
        if (depth < 3) {
            const reply = node('button', 'reply-button', tr('Ответить'));
            reply.type = 'button';
            reply.dataset.reply = comment.id;
            const form = node('form', 'reply-form');
            form.hidden = true;
            form.dataset.commentForm = '';
            form.dataset.trackId = trackId;
            form.dataset.parentId = comment.id;
            form.dataset.url = '/track/' + trackId + '/comments/';
            const input = document.createElement('input');
            input.name = 'text';
            input.maxLength = 1000;
            input.required = true;
            input.placeholder = tr('Твой ответ');
            input.setAttribute('aria-label', tr('Ответ на комментарий'));
            const submit = node('button', 'btn btn-secondary', tr('Ответить'));
            submit.type = 'submit';
            form.append(input, submit);
            body.append(reply, form);
        }
        body.append(node('div', 'comment-replies'));
        article.append(avatar, body);
        return article;
    }

    onChange(event) {
        const input = event.target;
        if (input.matches('[data-radio-discovery]')) this.player.radio.setDiscovery(input.checked);
        if (input.matches('[data-equalizer-form] select[name="preset"]')) {
            const gains = PRESETS[input.value];
            if (gains) input.form.querySelectorAll('input[name="band"]').forEach((band, index) => {
                band.value = gains[index];
                band.setAttribute('aria-valuetext', band.value + ' dB');
            });
        }
        if (input.matches('input[type="file"]')) this.previewFile(input);
        const form = input.closest('[data-filter-form]');
        if (form && !input.matches('input[type="search"]')) this.submitFilters(form, 0);
    }

    onInput(event) {
        if (event.target.matches('[data-equalizer-form] input[type="range"]')) {
            event.target.setAttribute('aria-valuetext', event.target.value + ' dB');
            if (event.target.name === 'band') event.target.form.elements.preset.value = 'custom';
        }
        const form = event.target.closest('[data-filter-form]');
        if (form && event.target.matches('input[type="search"]')) this.submitFilters(form, 400);
    }

    submitFilters(form, delay) {
        clearTimeout(this.filterTimer);
        this.filterTimer = setTimeout(() => {
            if (!form.isConnected) return;
            form.requestSubmit();
        }, delay);
    }

    previewFile(input) {
        const file = input.files[0];
        const preview = input.form?.querySelector('[data-preview-for="' + CSS.escape(input.id) + '"]');
        const audio = input.name === 'audio_file' && input.form?.querySelector('[data-audio-preview]');
        if ((!preview && !audio) || (!file && !input.dataset.previewURL)) return;
        if (input.dataset.previewURL) {
            URL.revokeObjectURL(input.dataset.previewURL);
            this.objectURLs.delete(input.dataset.previewURL);
            delete input.dataset.previewURL;
        }
        const url = file && (audio || file.type.startsWith('image/')) ? URL.createObjectURL(file) : '';
        if (url) {
            this.objectURLs.add(url);
            input.dataset.previewURL = url;
        }
        if (preview) {
            preview.querySelector('[data-file-thumbnail]')?.remove();
            if (preview.firstElementChild) preview.firstElementChild.hidden = Boolean(url);
            if (url) {
                const image = document.createElement('img');
                image.dataset.fileThumbnail = '';
                image.src = url;
                image.alt = tr('Предпросмотр изображения');
                preview.append(image);
            }
        }
        if (audio) {
            audio.dataset.originalSrc ??= audio.getAttribute('src') || '';
            const source = url || audio.dataset.originalSrc;
            audio.pause();
            audio.hidden = !source;
            audio.preload = url ? 'metadata' : 'none';
            if (source) audio.src = source;
            else audio.removeAttribute('src');
            audio.load();
        }
    }
}
