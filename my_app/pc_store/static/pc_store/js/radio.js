import { tr } from './i18n.js?v=station-feedback';
import { api, toast } from './http.js?v=20261121';
import { randomToken } from './session.js?v=radio-metrics';
import { recordCard } from './record-card.js?v=radio-pixels';
import { RadioDisplay } from './radio-display.js?v=radio-render';
import { compactTrack, playbackAccount, restoreStationTracks } from './playback-storage.js';

const RECENT_LIMIT = 35;
const PREFETCH_AT = 2;

export class Radio {
    constructor(player) {
        this.player = player;
        this.mode = null;
        this.upcoming = [];
        this.recent = [];
        this.failed = new Set();
        this.blocked = new Set();
        this.stationExcluded = new Set();
        this.lessArtists = new Set();
        this.lastFeedback = null;
        this.feedbackPending = false;
        this.failureStreak = 0;
        this.generation = 0;
        this.request = null;
        this.message = '';
        this.position = 0;
        this.discovery = false;
        this.display = new RadioDisplay();
    }

    get active() {
        return Boolean(this.mode);
    }

    get hasCurrent() {
        const current = this.player.current;
        return this.active && this.recent.includes(current?.id) &&
            !(current.radioSession === this.sessionId && this.stationExcluded.has(current.id));
    }

    syncView(playing) {
        const main = document.querySelector('[data-radio-main]');
        const onAir = this.hasCurrent;
        const audible = onAir && playing && !this.player.buffering && this.player.audio.readyState >= 2;
        this.display.sync(this.sessionId, audible);
        if (!main) return;
        const hero = main.closest('.radio-hero');
        const station = hero.querySelector('[data-radio-station]');
        const mode = this.mode?.mode || 'personal';
        let name = this.mode?.name || station.dataset.seedLabel;
        for (const choice of document.querySelectorAll('.station-choice, .artist-station')) {
            const selected = choice.dataset.radioMode === mode
                && (mode !== 'genre' || choice.dataset.radioGenre === this.mode.genre)
                && (mode !== 'artist' || choice.dataset.radioSeed === this.mode.seed);
            choice.setAttribute('aria-pressed', String(selected));
            if (selected) name = choice.dataset.radioName || choice.textContent.trim();
        }
        const prefixes = { track: tr('По треку'), album: tr('По релизу'), artist: tr('В стиле артиста') };
        station.textContent = prefixes[mode] && this.mode?.name ? prefixes[mode] + ' · ' + name : name;
        const isPlaying = onAir && playing;
        hero.classList.toggle('is-on', isPlaying && !this.player.buffering);
        main.querySelector('use').setAttribute('href', isPlaying ? '#icon-pause' : '#icon-play');
        main.querySelector('span').textContent = tr(isPlaying ? 'Пауза' : 'Слушать');
        hero.querySelector('[data-radio-next]').hidden = !onAir;
        const undo = hero.querySelector('[data-station-undo]');
        undo.hidden = !this.lastFeedback;
        undo.disabled = this.feedbackPending;
        const status = hero.querySelector('[data-radio-status]');
        const track = this.player.current;
        const fetching = this.message === tr('Подбираем музыку…');
        main.setAttribute('aria-busy', String(fetching && !onAir));
        const record = hero.querySelector('[data-radio-record]');
        record.hidden = !track;
        const sleeve = record.firstElementChild;
        if (track && (sleeve?.dataset.trackId !== String(track.id) || sleeve?.dataset.cover !== (track.cover || ''))) {
            record.replaceChildren(recordCard(track, () => this.player.toggle(), 'radio-sleeve'));
        } else if (!track && sleeve) {
            record.replaceChildren();
        }
        const caption = onAir && fetching ? '' : this.message;
        if (status.textContent !== caption) status.textContent = caption;
    }

    async start(options, seed) {
        this.player.restoreQueue();
        this.stop();
        const station = this.openStation({ ...options, discovery: this.discovery });
        const shell = document.getElementById('app-shell');
        if (seed?.url) {
            const signedIn = shell.dataset.authenticated === 'true';
            if (signedIn) {
                const opening = this.opening = {};
                await this.fetchBatch(seed);
                while (station === this.mode && this.request) await this.request;
                if (station !== this.mode || opening !== this.opening) return;
                this.opening = null;
                if (this.stationExcluded.has(seed.id)) {
                    if (this.upcoming.length) await this.advance(false);
                    else {
                        if (this.player.current?.id === seed.id) this.player.pause();
                        if (this.message) toast(this.message, true);
                    }
                    return;
                }
            }
            const reason = tr('Трек, с которого началось радио');
            if (this.player.current?.id === seed.id && !this.player.ended && !this.player.audio.error) {
                this.player.current.reason = reason;
                this.player.current.radioSession = this.sessionId;
                this.remember(this.player.current);
                if (this.player.audio.paused) this.player.play();
                else this.player.sync();
                this.player.saveQueue();
            } else this.player.select({ ...seed, reason, radioSession: this.sessionId });
            if (!signedIn) this.prefetch();
        } else {
            await this.advance(false);
        }
    }

    openStation(options) {
        this.mode = options;
        this.account = playbackAccount();
        this.sessionId = randomToken();
        this.batchNumber = 0;
        return this.mode;
    }

    snapshot() {
        if (!this.hasCurrent) return null;
        return {
            mode: this.mode, recent: this.recent, position: this.position, upcoming: this.upcoming.map(compactTrack),
        };
    }

    restore(snapshot, current) {
        const mode = snapshot?.mode;
        if (!mode || !['personal', 'genre', 'track', 'artist', 'album'].includes(mode.mode)) return;
        this.discovery = mode.discovery === true;
        this.openStation({ ...mode, discovery: this.discovery });
        this.recent = Array.isArray(snapshot.recent) ? snapshot.recent.map(String).slice(-RECENT_LIMIT) : [];
        this.position = Number.isSafeInteger(snapshot.position) && snapshot.position > 0 ? snapshot.position : 0;
        this.upcoming = restoreStationTracks(snapshot.upcoming, this.sessionId);
        current.radioSession = this.sessionId;
        this.remember(current);
        const discovery = document.querySelector('[data-radio-discovery]');
        if (discovery) discovery.checked = this.discovery;
        this.prefetch();
    }

    cancelAdvance() {
        this.opening = null;
        this.advanceRequest = null;
    }

    stop() {
        this.generation++;
        this.controller?.abort();
        this.request = null;
        this.mode = null;
        this.upcoming = [];
        this.recent = [];
        this.failed.clear();
        this.blocked.clear();
        this.stationExcluded.clear();
        this.lessArtists.clear();
        this.lastFeedback = null;
        this.feedbackPending = false;
        this.failureStreak = 0;
        this.cancelAdvance();
        this.message = '';
        this.position = 0;
        this.player.sync();
    }

    remember(track) {
        if (!this.active) return;
        this.recent = [...this.recent.filter(id => id !== track.id), track.id].slice(-RECENT_LIMIT);
    }

    fetchBatch(startingTrack = null) {
        if (this.request) return this.request;
        const generation = this.generation;
        const current = startingTrack || this.player.current;
        const tail = this.upcoming.at(-1) || current;
        const excluded = [
            ...this.failed, ...this.player.manual.map(track => track.id),
            ...this.upcoming.map(track => track.id), current?.id,
        ].filter(Boolean);
        const controller = new AbortController();
        this.controller = controller;
        this.message = tr('Подбираем музыку…');
        this.player.sync();
        this.request = api('/radio/batch/', {
            mode: this.mode.mode, genre: this.mode.genre, seed: this.mode.seed, discovery: this.discovery,
            exclude: [...new Set(excluded)].slice(-1000),
            recent: this.recent, last_artist: tail?.artist_id, position: this.position,
            session: this.sessionId, batch_number: ++this.batchNumber,
        }, { signal: controller.signal }).then(({ tracks, recycled, delivery, feedback }) => {
            if (generation !== this.generation) return;
            this.lessArtists = new Set(feedback.less_artists);
            if (this.mode.mode === 'track') {
                const id = String(this.mode.seed);
                if (feedback.seed_excluded) this.stationExcluded.add(id);
                else this.stationExcluded.delete(id);
            }
            const used = new Set([...excluded, ...this.upcoming.map(track => track.id), ...this.player.manual.map(track => track.id),
                ...this.blocked, ...this.stationExcluded, ...this.failed]);
            if (!startingTrack || this.player.current?.radioSession === this.sessionId) used.add(this.player.current?.id);
            for (const track of tracks) {
                if (!track.url || track.disliked || used.has(track.id)) continue;
                used.add(track.id);
                this.upcoming.push({ ...track, delivery, radioSession: this.sessionId });
            }
            this.position += tracks.length;
            if (recycled && this.upcoming.length) {
                this.message = tr('В этой подборке пока мало музыки. Некоторые треки повторятся.');
            } else {
                this.message = this.upcoming.length ? '' : tr('Подборка закончилась. Попробуй другой жанр.');
            }
        }).catch(error => {
            if (generation === this.generation) this.message = error.message || tr('Не удалось обновить радио.');
        }).finally(() => {
            if (generation === this.generation) {
                this.request = null;
                this.player.saveQueue();
                this.player.sync();
            }
        });
        return this.request;
    }

    async advance(allowManual = true) {
        if (!this.active || this.advanceRequest) return;
        const advance = this.advanceRequest = {};
        const mode = this.mode;
        try {
            if (allowManual && this.player.playManual()) {
                this.prefetch();
                return;
            }
            if (!this.upcoming.length) await this.fetchBatch();
            while (this.request && this.mode === mode && this.advanceRequest === advance && !this.upcoming.length) {
                await this.request;
            }
            if (this.mode !== mode || this.advanceRequest !== advance) return;
            if (allowManual && this.player.playManual()) {
                this.prefetch();
                return;
            }
            if (this.upcoming.length) {
                this.player.select(this.upcoming.shift());
                this.prefetch();
            } else if (this.message) toast(this.message, true);
        } finally {
            if (this.advanceRequest === advance) {
                this.advanceRequest = null;
                this.player.sync();
            }
        }
    }

    prefetch() {
        if (this.active && navigator.onLine !== false && this.upcoming.length <= PREFETCH_AT) this.fetchBatch();
    }

    refresh(rebuild = false) {
        if (!this.active) return;
        this.generation++;
        this.controller?.abort();
        this.request = null;
        if (rebuild) this.upcoming = [];
        this.player.saveQueue();
        this.prefetch();
        this.player.sync();
    }

    setDiscovery(enabled) {
        this.discovery = enabled;
        if (!this.active || this.mode.discovery === enabled) return;
        this.mode.discovery = enabled;
        this.refresh(true);
    }

    feedbackEnabled(action, track) {
        return action === 'less_artist' ? this.lessArtists.has(track.artist_id) : this.stationExcluded.has(track.id);
    }

    async setFeedback(station, track, action, enabled, undo = false) {
        const applicable = () => station && this.mode === station &&
            this.account === document.getElementById('app-shell').dataset.user;
        if (!applicable() || this.feedbackPending) return false;
        this.feedbackPending = true;
        this.player.sync();
        try {
            await api('/radio/track/' + track.id + '/feedback/', {
                mode: station.mode, genre: station.genre, seed: station.seed, action, enabled,
            });
            if (!applicable()) return false;
            this.lastFeedback = undo ? null : { action, track, enabled };
            const artist = action === 'less_artist';
            const targets = artist ? this.lessArtists : this.stationExcluded;
            const id = artist ? track.artist_id : track.id;
            if (enabled) targets.add(id);
            else targets.delete(id);
            if (!artist && enabled) this.upcoming = this.upcoming.filter(item => item.id !== track.id);
            this.refresh(artist || !enabled);
            const current = this.player.current;
            if (!artist && enabled && current?.radioSession === this.sessionId && current.id === track.id &&
                !this.player.audio.paused) {
                if (!this.upcoming.length && !this.player.manual.length) this.player.pause();
                await this.advance();
            }
            return applicable();
        } finally {
            if (this.mode === station) {
                this.feedbackPending = false;
                this.player.sync();
            }
        }
    }

    setDislike(id, disliked) {
        for (const track of this.player.manual) {
            if (track.id === id) track.disliked = disliked;
        }
        if (disliked) {
            this.blocked.add(id);
            this.upcoming = this.upcoming.filter(track => track.id !== id);
        } else {
            this.blocked.delete(id);
        }
        this.player.sync();
        this.refresh();
    }

    outcome(track, session, event) {
        if (!track?.delivery || !session || session.metrics.has(event)) return;
        session.metrics.add(event);
        const data = { delivery: track.delivery, track: track.id, attempt: session.token, event };
        if (event === 'started') {
            data.delay_ms = Math.min(120000, Math.round(performance.now() - session.selectedAt));
        }
        api('/radio/metric/', data).catch(() => session.metrics.delete(event));
    }

    failedTrack(id) {
        if (!this.active) return false;
        this.failed.add(id);
        if (++this.failureStreak < 3) {
            this.advance();
        } else {
            this.message = tr('Несколько треков недоступны. Проверь соединение и нажми «Следующий».');
            this.player.sync();
        }
        return true;
    }
}
