import { tr } from './i18n.js';
import { api, toast } from './http.js?v=20261121';
import { PlaybackSession, randomToken } from './session.js?v=radio-metrics';
import { Radio } from './radio.js?v=mobile-playback';
import { NowPlaying } from './now-playing.js?v=radio-pixels';
import { panelTriggerReady } from './panel-styles.js';
import { Equalizer } from './equalizer.js?v=radio-pixels';
import { NextTrackAudio } from './next-track-audio.js';
import { artistLink, recordCard } from './record-card.js?v=radio-pixels';
import { TrackMoments } from './track-moments.js?v=instant-waveform';

import { SystemMediaControls } from './system-media-controls.js';
import { playbackAccount, readPlayback, readQueue, writePlayback, writeQueue } from './playback-storage.js';

const BUFFER_TIMEOUT_MS = 12000;

export function formatTime(value) {
    const seconds = Number.isFinite(Number(value)) ? Math.max(0, Math.floor(Number(value))) : 0;
    return String(Math.floor(seconds / 60)) + ':' + String(seconds % 60).padStart(2, '0');
}

export function coverQueueSource(kind, id) {
    const prefix = kind === 'album' ? 'release:' : kind === 'artist' ? 'artist:' : 'pin:';
    return prefix + id;
}

export function trackData(row) {
    return {
        id: row.dataset.trackId, title: row.dataset.title, artist: row.dataset.artist,
        artist_id: Number(row.dataset.artistId) || null,
        artist_url: row.dataset.artistUrl, tempo: row.dataset.tempo, mood: row.dataset.mood,
        url: row.dataset.url, cover: row.dataset.cover, detail: row.dataset.detail, provider: row.dataset.provider,
        duration: Number(row.dataset.duration) || 0,
        liked: row.dataset.liked === 'true', disliked: row.dataset.disliked === 'true', countable: row.dataset.countable === 'true',
    };
}

export class Player {
    constructor() {
        this.progressTint = document.querySelector('.player-progress-tint');
        this.progressFill = document.querySelector('.player-progress-fill');
        this.progressThumb = document.querySelector('.player-progress-thumb');
        this.progressMotion = matchMedia('(prefers-reduced-motion: reduce)');
        this.paintProgress = () => {
            this.progressFrame = null;
            this.drawProgress();
            this.scheduleProgress();
        };
        document.addEventListener('visibilitychange', () => this.scheduleProgress());
        this.progressMotion.addEventListener('change', () => this.scheduleProgress());
        this.directAudio = document.getElementById('main-player');
        this.processedAudio = document.getElementById('equalized-player');
        this.audio = this.directAudio;
        this.lookahead = new NextTrackAudio(audio => this.bindAudio(audio, document.getElementById('volume-slider')));
        this.equalizer = new Equalizer(this.processedAudio);
        this.equalizer.configure(JSON.parse(document.getElementById('equalizer-settings').textContent));
        this.current = null;
        this.queue = [];
        this.playOrder = [];
        this.manual = [];
        this.radio = new Radio(this);
        this.systemMedia = new SystemMediaControls(this);
        this.account = playbackAccount();
        this.queueDialog = document.getElementById('queue-dialog');
        this.session = null;
        this.lastSave = 0;
        this.ended = false;
        this.repeat = false;
        this.shuffle = false;
        this.pendingSeek = null;
        this.buffering = false;
        this.status = document.getElementById('player-status');
        this.progress = document.getElementById('progress-bar');
        this.emptyCover = document.getElementById('player-cover').src;
        this.mobile = matchMedia('(max-width: 700px)');
        this.now = new NowPlaying(this);
        this.trackMoments = new TrackMoments(this, formatTime);
        this.bind();
        this.restore();
    }

    newSession() {
        this.session = new PlaybackSession(randomToken());
    }

    bind() {
        const bar = document.getElementById('player-bar');
        const center = bar.querySelector('.player-center');
        const toggle = document.getElementById('player-toggle');
        const playbackControls = center.querySelector('.player-controls');
        const secondaryControls = center.querySelector('.player-secondary-controls');
        const orderControls = () => {
            const active = document.activeElement;
            if (bar.contains(active) && !active.getClientRects().length) {
                (toggle.disabled ? document.getElementById('main-content') : toggle).focus({ preventScroll: true });
            }
            const first = this.mobile.matches ? secondaryControls : playbackControls;
            if (first === center.firstElementChild) return;
            // Move the sibling when the focused button belongs to the group that should come first.
            if (first.contains(document.activeElement)) center.append(center.firstElementChild);
            else center.prepend(first);
        };
        orderControls();
        this.mobile.addEventListener('change', orderControls);
        toggle.addEventListener('click', () => this.toggle());
        document.getElementById('player-next').addEventListener('click', () => this.next(true));
        document.getElementById('queue-skip').addEventListener('click', () => this.next(true));
        document.getElementById('player-queue').addEventListener('click', event => this.openQueue(event.currentTarget));
        document.getElementById('player-prev').addEventListener('click', () => this.previous());
        document.getElementById('player-shuffle').addEventListener('click', () => this.toggleShuffle());
        document.getElementById('player-repeat').addEventListener('click', () => this.toggleRepeat());
        this.progress.addEventListener('input', () => {
            this.seek(Number(this.progress.value));
        });
        const volume = document.getElementById('volume-slider');
        volume.addEventListener('input', () => {
            this.audio.volume = Number(volume.value);
            this.audio.muted = false;
        });
        document.getElementById('player-mute').addEventListener('click', () => {
            this.audio.muted = !this.audio.muted;
        });
        this.bindAudio(this.directAudio, volume);
        this.bindAudio(this.processedAudio, volume);
        document.getElementById('player-cover').addEventListener('error', event => {
            event.target.hidden = true;
            document.getElementById('player-cover-placeholder').hidden = false;
        });
        const checkDataPreference = () => this.updatePreload();
        navigator.connection?.addEventListener?.('change', checkDataPreference);
        this.lookahead.reducedData.addEventListener('change', checkDataPreference);
        const checkpoint = () => {
            this.save();
            this.saveQueue();
        };
        document.addEventListener('visibilitychange', () => {
            if (document.hidden) checkpoint();
        });
        window.addEventListener('pagehide', () => {
            this.lookahead.cancel();
            checkpoint();
        });
        window.addEventListener('offline', () => {
            if (!this.audio.paused || this.buffering || this.radio.advanceRequest || this.radio.opening) {
                this.interruptPlayback();
            }
        });
    }

    bindAudio(audio, volume) {
        const listen = (event, action) => audio.addEventListener(event, () => {
            if (this.audio === audio) action();
        });
        listen('timeupdate', () => this.updateProgress());
        listen('loadedmetadata', () => {
            if (this.pendingSeek !== null) {
                this.audio.currentTime = Math.min(this.pendingSeek, this.audio.duration || this.pendingSeek);
                this.pendingSeek = null;
            }
            this.updateProgress();
        });
        for (const event of ['play', 'pause', 'seeking', 'seeked', 'waiting', 'playing']) {
            listen(event, () => {
                if (event === 'waiting') this.setBuffering(!audio.paused);
                if (event === 'playing' || event === 'pause') this.setBuffering(false);
                this.session?.observe(this.audio.currentTime, {
                    now: performance.now(),
                    playing: !audio.paused && !this.buffering,
                    seeking: this.audio.seeking,
                });
                this.sync();
            });
        }
        listen('ended', () => this.onEnded());
        listen('playing', () => {
            this.radio.failureStreak = 0;
            this.radio.outcome(this.current, this.session, 'started');
        });
        listen('volumechange', () => {
            const muted = this.audio.muted || !this.audio.volume;
            const button = document.getElementById('player-mute');
            button.querySelector('use').setAttribute('href', muted ? '#icon-muted' : '#icon-volume');
            button.setAttribute('aria-label', muted ? tr('Включить звук') : tr('Выключить звук'));
            volume.value = this.audio.muted ? 0 : this.audio.volume;
            volume.style.setProperty('--range-fill', volume.value * 100 + '%');
            this.now.sync();
            this.save();
        });
        listen('error', () => {
            if (this.current) {
                // Metadata may fail before the listener has pressed Play on a restored track.
                if ((!this.playRequest && audio.paused) || audio.error?.code === 2 || navigator.onLine === false) {
                    this.interruptPlayback({ reload: true });
                    return;
                }
                if (audio === this.processedAudio) {
                    const position = this.position;
                    this.equalizerBypass = this.current.id;
                    this.useOutput(this.directAudio, position);
                    this.play();
                    return;
                }
                this.pause();
                toast(tr('Аудио недоступно.'), true);
                const reason = { 3: 'decode', 4: 'unsupported' }[audio.error?.code];
                if (reason && this.current.countable && this.current.provider !== 'local' && navigator.onLine !== false
                    && this.session && !this.session.metrics.has('source-failure')) {
                    this.session.metrics.add('source-failure');
                    api('/track/' + this.current.id + '/playback-failure/', { reason }).catch(() => {});
                }
                this.radio.outcome(this.current, this.session, 'failed');
                this.radio.failedTrack(this.current.id);
            }
        });
    }

    setBuffering(buffering) {
        if (this.buffering === buffering) return;
        this.buffering = buffering;
        clearTimeout(this.bufferTimeout);
        if (buffering) {
            this.bufferTimeout = setTimeout(() => this.interruptPlayback({ reload: true }), BUFFER_TIMEOUT_MS);
        }
        document.getElementById('player-bar').classList.toggle('is-buffering', buffering);
        this.status.textContent = buffering ? tr('Загружаем аудио…') : '';
    }

    get position() {
        return this.pendingSeek ?? this.audio.currentTime;
    }

    interruptPlayback({ reload = false } = {}) {
        if (reload && this.current) {
            this.pendingSeek = this.pendingSeek ?? (this.audio.currentTime || this.checkpointPosition || 0);
            this.reloadOnPlay = true;
        }
        this.lookahead.cancel();
        this.pause();
        this.sync();
    }

    seek(seconds) {
        if (!this.current || !Number.isFinite(seconds)) return;
        const position = Math.max(0, Math.min(seconds, this.progressDuration || seconds));
        if (this.reloadOnPlay || !this.audio.readyState) this.pendingSeek = position;
        else this.audio.currentTime = position;
        this.updateProgress();
        this.save();
    }

    audioOutput() {
        if (this.equalizerBypass !== this.current.id && this.equalizer.prepare(this.processedAudio)) return this.processedAudio;
        return this.directAudio;
    }

    useOutput(output, position, prepared = false) {
        this.setBuffering(false);
        this.reloadOnPlay = false;
        if (output !== this.audio) {
            const previous = this.audio;
            this.audio = output;
            output.volume = previous.volume;
            output.muted = previous.muted;
            previous.pause();
            previous.removeAttribute('src');
            previous.removeAttribute('data-track-id');
            previous.load();
        }
        this.pendingSeek = position > 0 ? position : null;
        this.checkpointPosition = position;
        if (!prepared) output.src = this.current.url;
        else if (this.pendingSeek !== null && output.readyState >= HTMLMediaElement.HAVE_METADATA) {
            output.currentTime = Math.min(this.pendingSeek, output.duration || this.pendingSeek);
            this.pendingSeek = null;
        }
        output.dataset.trackId = this.current.id;
        if (this.session) this.session.anchor = null;
    }

    setEqualizer(settings) {
        const changed = this.equalizer.settings.enabled !== Boolean(settings.enabled);
        this.equalizer.configure(settings);
        if (changed && this.current) {
            this.lookahead.cancel();
            if (!this.audio.paused) this.play();
            else if (!settings.enabled && this.audio !== this.directAudio) {
                this.useOutput(this.directAudio, this.pendingSeek ?? this.audio.currentTime);
            }
        }
    }

    restore() {
        const saved = readPlayback();
        this.repeat = saved?.repeat === true;
        this.shuffle = saved?.shuffle === true;
        this.syncRepeat();
        this.syncShuffle();
        this.audio.volume = Number.isFinite(saved?.volume) ? Math.max(0, Math.min(1, saved.volume)) : 0.8;
        if (!saved?.track) return;
        this.current = saved.track;
        this.pendingSeek = Number.isFinite(saved.position) ? Math.max(0, saved.position) : 0;
        this.restoringQueue = true;
        setTimeout(() => this.restoreQueue(), 0);
        this.audio.src = this.current.url;
        this.audio.dataset.trackId = this.current.id;
        this.newSession();
        this.renderMetadata();
        this.updateProgress();
        this.sync();
    }

    restoreQueue() {
        if (!this.restoringQueue) return;
        this.restoringQueue = false;
        if (this.account !== playbackAccount()) return;
        const saved = readQueue(this.current?.id);
        if (!saved) return;
        this.queue = saved.queue;
        this.playOrder = saved.order;
        this.manual = saved.manual;
        this.queueSource = saved.source;
        this.radio.restore(saved.station, this.current);
        this.sync();
    }

    syncAccount() {
        const account = playbackAccount();
        if (account === this.account) return;
        this.account = account;
        this.restoringQueue = false;
        this.queue = [];
        this.playOrder = [];
        this.manual = [];
        this.queueSource = null;
        if (this.radio.active) this.radio.stop();
    }

    save() {
        if (this.account === playbackAccount()) writePlayback(this);
    }

    saveQueue() {
        if (!this.restoringQueue && this.account === playbackAccount()) writeQueue(this);
    }

    playFromRow(row) {
        const list = row.closest('[data-list-items]');
        const seen = new Set();
        const queue = [...(list || document).querySelectorAll('[data-track-source]:not(.pin-row)')].map(trackData).filter(track => {
            if (!track.url || seen.has(track.id)) return false;
            seen.add(track.id);
            return true;
        });
        this.playFromList(trackData(row), queue, list ? this.listKey(list) : null);
    }

    listKey(list) {
        return location.pathname + location.search + '#' + list.dataset.listItems;
    }

    listExtended(list, rows) {
        const sources = rows.flatMap(row => row.matches('[data-track-source]') ? [row] : [...row.querySelectorAll('[data-track-source]')]);
        if (!sources.length) return;
        if (!this.radio.active && this.queueSource === this.listKey(list)) {
            const known = new Set([...this.queue, ...this.playOrder].map(track => track.id));
            const tracks = sources.map(trackData).filter(track => {
                if (!track.url || known.has(track.id)) return false;
                known.add(track.id);
                return true;
            });
            this.queue.push(...tracks);
            this.playOrder.push(...(this.shuffle ? this.shuffleTracks([...tracks]) : tracks));
            this.saveQueue();
        }
        this.sync();
    }

    playFromList(metadata, queue, source = null, { toggleCurrent = true } = {}) {
        if (!metadata.url) return;
        this.restoreQueue();
        if (toggleCurrent && this.radio.active && this.current?.id === metadata.id) {
            this.toggle();
            return;
        }
        if (this.radio.active) this.radio.stop();
        this.queueSource = source;
        const sameQueue = queue.length === this.queue.length
            && queue.every((track, index) => track.id === this.queue[index].id);
        this.queue = queue;
        if (!this.shuffle || !sameQueue || this.current?.id !== metadata.id) {
            this.setPlayOrder(metadata.id);
        }
        if (this.current?.id === metadata.id) {
            this.saveQueue();
            if (toggleCurrent) this.toggle();
            else this.play();
            return;
        }
        this.select(metadata);
    }

    select(metadata, position = 0) {
        this.restoreQueue();
        this.current = { ...metadata };
        this.radio.remember(this.current);
        this.ended = false;
        this.newSession();
        this.equalizerBypass = null;
        const output = this.audioOutput();
        const ready = this.lookahead.take(this.current, output);
        if (ready) this.swapOutput(output, ready);
        this.useOutput(ready || output, position, Boolean(ready));
        this.renderMetadata();
        this.updateProgress();
        this.play(ready ? output : null);
        this.save();
        this.saveQueue();
        if (metadata.countable && document.getElementById('app-shell').dataset.authenticated === 'true') {
            api('/history/add/' + metadata.id + '/', {}).catch(() => {});
        }
    }

    swapOutput(output, replacement) {
        this.lookahead.swap(output, replacement);
        if (output === this.directAudio) this.directAudio = replacement;
        else this.processedAudio = replacement;
    }

    play(unlockedOutput = null) {
        if (!this.current || navigator.onLine === false) return;
        const output = this.audioOutput();
        if (output !== this.audio || this.audio.error || this.reloadOnPlay) {
            unlockedOutput = null;
            this.useOutput(output, this.position);
        }
        document.querySelectorAll('[data-audio-preview]').forEach(audio => audio.pause());
        if (this.ended) {
            this.audio.currentTime = 0;
            this.ended = false;
            this.newSession();
        }
        const audio = this.audio;
        const request = audio.play();
        this.playRequest = request;
        this.radio.prefetch();
        request.catch(error => {
            if (this.playRequest !== request || this.audio !== audio) return;
            if (error.name === 'NotAllowedError') {
                // Some mobile browsers grant playback permission per element.
                if (unlockedOutput) {
                    this.swapOutput(audio, unlockedOutput);
                    this.useOutput(unlockedOutput, this.pendingSeek || 0);
                    this.play();
                    return;
                }
                const message = tr('Нажми «Воспроизвести» в плеере, чтобы включить музыку.');
                if (this.radio.active) this.radio.message = message;
                toast(message, true);
            }
            this.sync();
        });
        this.sync();
    }

    pause() {
        this.playRequest = null;
        this.radio.cancelAdvance();
        this.setBuffering(false);
        this.audio.pause();
        this.save();
    }

    toggle() {
        if (this.audio.paused || this.audio.ended) this.play();
        else this.pause();
    }

    toggleRepeat() {
        this.repeat = !this.repeat;
        this.updatePreload();
        this.syncRepeat();
        this.now.sync();
        this.save();
    }

    setPlayOrder(currentId) {
        this.playOrder = [...this.queue];
        if (!this.shuffle) return;
        const current = this.playOrder.findIndex(track => track.id === currentId);
        if (current < 0) return;
        const [track] = this.playOrder.splice(current, 1);
        this.shuffleTracks(this.playOrder).unshift(track);
    }

    shuffleTracks(tracks) {
        for (let index = tracks.length - 1; index > 0; index--) {
            const other = Math.floor(Math.random() * (index + 1));
            [tracks[index], tracks[other]] = [tracks[other], tracks[index]];
        }
        return tracks;
    }

    toggleShuffle() {
        this.shuffle = !this.shuffle;
        this.setPlayOrder(this.current?.id);
        this.sync();
        this.save();
        this.saveQueue();
    }

    syncShuffle() {
        const button = document.getElementById('player-shuffle');
        button.disabled = this.radio.active || this.queue.length < 2;
        button.classList.toggle('is-active', this.shuffle);
        button.setAttribute('aria-pressed', String(this.shuffle));
    }

    syncRepeat() {
        const button = document.getElementById('player-repeat');
        const label = this.repeat ? tr('Отключить повтор трека') : tr('Повторять текущий трек');
        button.classList.toggle('is-active', this.repeat);
        button.setAttribute('aria-pressed', String(this.repeat));
        button.setAttribute('aria-label', label);
        button.title = label;
    }

    onEnded() {
        this.updateProgress();
        this.ended = true;
        if (!this.playRequest || navigator.onLine === false || this.reloadOnPlay) return;
        if (this.repeat && this.current) this.play();
        else if (!this.next()) this.sync();
    }

    next(skipped = false) {
        if (navigator.onLine === false) return false;
        this.restoreQueue();
        if (skipped && this.current && this.session && !this.audio.error) {
            if (!this.session.metrics.has('completed')) this.radio.outcome(this.current, this.session, 'skipped');
            const duration = this.audio.duration || this.current.duration || 100;
            if (this.session.listened > 0 && this.session.listened < Math.min(20, duration / 5)) {
                this.recordTaste('skipped');
            }
        }
        if (this.radio.active) {
            if (skipped) this.radio.failureStreak = 0;
            this.radio.advance();
            return true;
        }
        if (this.playManual()) return true;
        const index = this.playOrder.findIndex(track => track.id === this.current?.id);
        if (index < 0 || index >= this.playOrder.length - 1) return false;
        this.select(this.playOrder[index + 1]);
        return true;
    }

    addManual(track) {
        this.restoreQueue();
        if (!track.url || this.current?.id === track.id || this.manual.some(item => item.id === track.id)) return false;
        this.manual.push(track);
        this.radio.upcoming = this.radio.upcoming.filter(item => item.id !== track.id);
        this.saveQueue();
        this.sync();
        return true;
    }

    playManual() {
        if (this.radio.active) {
            this.manual = this.manual.filter(track => !track.disliked && !this.radio.blocked.has(track.id));
        }
        const track = this.manual.shift();
        if (!track) return false;
        if (!this.radio.active) {
            this.playOrder = this.playOrder.filter(item => item.id !== track.id);
            const index = this.playOrder.findIndex(item => item.id === this.current?.id);
            this.playOrder.splice(index + 1, 0, track);
        }
        this.select(track);
        return true;
    }

    async openQueue(trigger) {
        this.restoreQueue();
        if (!await panelTriggerReady(trigger) || this.queueDialog.open) return;
        this.renderQueue();
        this.queueDialog.showModal();
    }

    renderQueue() {
        const track = this.current;
        const label = document.getElementById('queue-now');
        label.textContent = track ? track.title + ' · ' + track.artist : tr('Выбери трек, чтобы начать');
        if (track) label.href = track.detail;
        else label.removeAttribute('href');
        document.getElementById('queue-reason').textContent = this.radio.active ? track?.reason || tr('Радио SoundMess') : '';
        document.getElementById('queue-status').textContent = this.radio.message;
        const like = document.getElementById('queue-like');
        like.disabled = !track?.countable;
        like.dataset.likeId = track?.id || '';
        like.dataset.liked = String(Boolean(track?.liked));
        like.setAttribute('aria-pressed', like.dataset.liked);
        like.textContent = track?.liked ? tr('В любимом') : tr('В любимое');
        like.setAttribute('aria-label', track?.liked ? tr('Убрать из любимого') : tr('Добавить в любимое'));
        const dislike = document.getElementById('radio-dislike');
        dislike.hidden = !track?.countable;
        dislike.setAttribute('aria-pressed', String(Boolean(track?.disliked)));
        dislike.textContent = track?.disliked ? tr('Отменить реакцию') : tr('Не нравится');
        const after = this.playOrder.findIndex(item => item.id === track?.id) + 1;
        const automatic = this.radio.active ? this.radio.upcoming : this.playOrder.slice(after);
        const manualIds = new Set(this.manual.map(item => item.id));
        const tracks = [...this.manual, ...automatic.filter(item => !manualIds.has(item.id))];
        const list = document.getElementById('queue-list');
        const signature = JSON.stringify(tracks.map(item => [item.id, item.reason, manualIds.has(item.id)]));
        if (list.dataset.signature === signature) return;
        list.dataset.signature = signature;
        list.replaceChildren(...tracks.map(item => {
            const row = document.createElement('li');
            row.append(recordCard(item, () => {
                this.manual = this.manual.filter(queued => queued.id !== item.id);
                this.radio.upcoming = this.radio.upcoming.filter(queued => queued.id !== item.id);
                this.select(item);
                this.radio.prefetch();
            }));
            const reason = manualIds.has(item.id) ? tr('Добавлен вручную') : item.reason;
            if (reason) {
                const caption = document.createElement('small');
                caption.className = 'muted';
                caption.textContent = reason;
                row.append(caption);
            }
            return row;
        }));
    }

    previous() {
        this.restoreQueue();
        if (this.position > 3) {
            this.seek(0);
            return;
        }
        const index = this.playOrder.findIndex(track => track.id === this.current?.id);
        if (index > 0) this.select(this.playOrder[index - 1]);
    }

    seekTo(row, seconds) {
        const metadata = trackData(row);
        if (!metadata.url || !Number.isFinite(seconds) || seconds < 0) return;
        if (this.current?.id !== metadata.id) {
            this.select(metadata, seconds);
            return;
        }
        if (this.ended) {
            this.ended = false;
            this.newSession();
        }
        this.seek(seconds);
        this.play();
    }

    timeFor(id) {
        if (this.current?.id !== String(id)) return 0;
        const seconds = Math.floor(this.audio.currentTime || 0);
        return this.current.duration ? Math.min(seconds, this.current.duration) : seconds;
    }

    renderMetadata() {
        const track = this.current;
        if (!track) return;
        const title = document.getElementById('player-track-title');
        title.textContent = track.title;
        artistLink(document.getElementById('player-track-artist'), track);
        const cover = document.getElementById('player-cover');
        cover.hidden = !track.cover;
        document.getElementById('player-cover-placeholder').hidden = Boolean(track.cover);
        cover.src = track.cover || this.emptyCover;
        document.getElementById('player-bar').classList.remove('is-empty');
        const like = document.getElementById('player-like');
        like.dataset.likeId = track.id;
        like.dataset.likeUrl = '/like/toggle/' + track.id + '/';
        like.disabled = !track.countable;
        this.now.render(track);
        this.setLiked(track.id, track.liked);
    }

    updateTrackReaction(id, state) {
        for (const track of [this.current, ...this.queue, ...this.playOrder, ...this.manual, ...this.radio.upcoming, ...(this.now.related || [])]) {
            if (track?.id === id) Object.assign(track, state);
        }
    }

    setLiked(id, liked) {
        if (this.current?.id !== String(id)) return;
        this.current.liked = liked;
        if (this.queueDialog.open) this.renderQueue();
        const button = document.getElementById('player-like');
        button.dataset.liked = String(liked);
        button.classList.toggle('is-liked', liked);
        button.setAttribute('aria-pressed', String(liked));
        button.setAttribute('aria-label', liked ? tr('Убрать из любимого') : tr('Добавить в любимое'));
        this.now.sync();
        this.save();
    }

    isCoverCurrent(kind, id) {
        if (kind === 'track') return this.current?.id === id;
        return !this.radio.active && this.queueSource === coverQueueSource(kind, id);
    }

    syncCoverButtons() {
        const playing = !this.audio.paused && !this.audio.ended;
        for (const button of document.querySelectorAll('[data-media-play]')) {
            const id = button.dataset.mediaId;
            const active = playing && this.isCoverCurrent(button.dataset.mediaPlay, id);
            button.classList.toggle('is-playing', active);
            const icon = button.querySelector('.pin-play-overlay use, :scope > .icon use');
            icon?.setAttribute('href', active ? '#icon-pause' : '#icon-play');
            button.setAttribute('aria-label', tr(active ? 'Пауза' : 'Воспроизвести') + ' · ' + button.dataset.mediaName);
            const label = button.querySelector('[data-artist-play-label]');
            if (label) label.textContent = tr(active ? 'Пауза' : 'Слушать');
        }
    }

    sync() {
        this.scheduleProgress();
        this.updatePreload();
        const playing = !this.audio.paused && !this.audio.ended;
        const button = document.getElementById('player-toggle');
        button.disabled = !this.current;
        button.setAttribute('aria-label', playing ? tr('Пауза') : tr('Воспроизвести'));
        button.querySelector('use').setAttribute('href', playing ? '#icon-pause' : '#icon-play');
        const release = document.querySelector('[data-play-release]');
        if (release) {
            const releasePlaying = playing && !this.radio.active && this.queueSource === release.dataset.playRelease;
            release.querySelector('use').setAttribute('href', releasePlaying ? '#icon-pause' : '#icon-play');
            release.querySelector('span').textContent = tr(releasePlaying ? 'Пауза' : 'Слушать');
        }
        const index = this.playOrder.findIndex(track => track.id === this.current?.id);
        document.getElementById('player-prev').disabled = !this.current;
        const canAdvance = this.radio.active || this.manual.length || (index >= 0 && index < this.playOrder.length - 1);
        this.systemMedia.sync(playing, canAdvance);
        document.getElementById('player-next').disabled = !canAdvance;
        document.getElementById('queue-skip').disabled = !canAdvance;
        document.getElementById('player-queue').disabled = !this.current && !canAdvance;
        if (this.queueDialog.open) this.renderQueue();
        this.radio.syncView(playing);
        this.syncCoverButtons();
        this.syncShuffle();
        const currentRows = this.current
            ? document.querySelectorAll('[data-track-source][data-track-id="' + CSS.escape(this.current.id) + '"]')
            : [];
        const playingRows = new Set(playing ? currentRows : []);
        for (const row of this.playingRows || []) {
            if (row.isConnected && !playingRows.has(row)) this.syncTrackRow(row, false);
        }
        for (const row of playingRows) {
            if (!this.playingRows?.has(row)) this.syncTrackRow(row, true);
        }
        this.playingRows = playingRows;
        const visible = currentRows[0];
        if (visible) {
            this.current.disliked = visible.dataset.disliked === 'true';
            this.setLiked(this.current.id, visible.dataset.liked === 'true');
        }
        if (this.current && document.getElementById('app-shell').dataset.authenticated === 'false') {
            this.current.disliked = false;
            this.setLiked(this.current.id, false);
        }
        this.now.sync();
    }

    syncTrackRow(row, playing) {
        row.classList.toggle('is-playing', playing);
        const icon = row.querySelector('[data-play-track] use, .record-play-icon use');
        if (icon) icon.setAttribute('href', playing ? '#icon-pause' : '#icon-play');
        const cardPlay = row.querySelector('[data-card-play], .track-play:not(:disabled)');
        if (cardPlay) cardPlay.setAttribute('aria-label', tr(playing ? 'Пауза' : 'Воспроизвести') + ' · ' + row.dataset.title);
        const label = row.querySelector('[data-track-play-label] span');
        if (label) label.textContent = tr(playing ? 'Пауза' : 'Слушать');
    }

    updatePreload() {
        const audio = this.audio;
        if (this.lookahead.saveData || this.repeat) {
            this.lookahead.cancel();
            return;
        }
        // Chrome fires pause before ended. Keep the prepared element for that handoff.
        if (audio.ended) return;
        const remaining = audio.duration - audio.currentTime;
        if (!this.current || audio.paused || audio.seeking || this.buffering
            || !Number.isFinite(remaining) || remaining <= 0 || remaining > 7 || audio.currentTime < .3) {
            this.lookahead.cancel();
            return;
        }
        let bufferedAhead = 0;
        for (let i = 0; i < audio.buffered.length; i++) {
            if (audio.buffered.start(i) <= audio.currentTime && audio.buffered.end(i) >= audio.currentTime) {
                bufferedAhead = audio.buffered.end(i) - audio.currentTime;
                break;
            }
        }
        if (bufferedAhead + .15 < Math.min(remaining, 3)) {
            this.lookahead.cancel();
            return;
        }
        const manual = this.manual.find(track => !this.radio.active || (!track.disliked && !this.radio.blocked.has(track.id)));
        const index = this.playOrder.findIndex(track => track.id === this.current.id);
        const next = this.radio.active ? this.radio.upcoming[0] : (index < 0 ? null : this.playOrder[index + 1]);
        this.lookahead.prepare(manual || next, audio, remaining);
    }

    scheduleProgress() {
        const moving = this.progressDuration && !document.hidden && !this.progressMotion.matches
            && !this.audio.paused && !this.audio.ended && !this.audio.seeking && !this.buffering;
        if (moving) {
            if (!this.progressFrame) this.progressFrame = requestAnimationFrame(this.paintProgress);
        } else if (this.progressFrame) {
            cancelAnimationFrame(this.progressFrame);
            this.progressFrame = null;
            this.drawProgress();
        }
    }

    drawProgress() {
        const fraction = this.progressDuration
            ? Math.min(1, Math.max(0, this.position / this.progressDuration)) : 0;
        if (fraction === this.progressFraction) return;
        this.progressFraction = fraction;
        this.progressTint.style.transform = 'scaleX(' + fraction + ')';
        this.progressFill.style.transform = 'translateY(-50%) scaleX(' + fraction + ')';
        this.progressThumb.style.transform = 'translateX(' + fraction * 100 + '%)';
    }

    updateProgress() {
        this.updatePreload();
        const fallback = Number(this.current?.duration);
        const duration = Number.isFinite(this.audio.duration) && this.audio.duration > 0 ? this.audio.duration
            : Number.isFinite(fallback) && fallback > 0 ? fallback : 0;
        const position = Math.min(duration, Math.max(0, this.position || 0));
        if (this.audio.readyState >= HTMLMediaElement.HAVE_METADATA && !this.audio.error) {
            this.checkpointPosition = position;
        }
        this.systemMedia.updatePosition(position, duration, this.audio.playbackRate);
        this.progressDuration = duration;
        this.drawProgress();
        this.scheduleProgress();
        this.progress.max = duration;
        this.progress.value = position;
        this.progress.disabled = !duration;
        this.progress.setAttribute('aria-valuetext', `${formatTime(position)} из ${formatTime(duration)}`);
        const currentTime = formatTime(position);
        const totalTime = formatTime(duration);
        document.getElementById('current-time').textContent = currentTime;
        document.getElementById('total-time').textContent = totalTime;
        this.now.syncProgress(position, duration, currentTime, totalTime);
        this.trackMoments.sync();
        const now = performance.now();
        this.session?.observe(this.audio.currentTime, {
            now, playing: !this.audio.paused && !this.buffering, seeking: this.audio.seeking,
        });
        if (this.current?.countable && this.session?.ready(now)) this.recordPlay();
        if (duration > 0 && this.session?.listened >= duration * 0.7) {
            this.radio.outcome(this.current, this.session, 'completed');
            this.recordTaste('completed');
        }
        if (now - this.lastSave > 1000) {
            this.lastSave = now;
            this.save();
        }
    }

    recordTaste(result) {
        if (!this.current?.countable || !this.session || this.session.tasteRecorded) return;
        if (document.getElementById('app-shell').dataset.authenticated !== 'true') return;
        const session = this.session;
        session.tasteRecorded = true;
        api('/radio/track/' + this.current.id + '/listen/', { token: session.token, result }).catch(() => {
            session.tasteRecorded = false;
        });
    }

    async recordPlay() {
        const session = this.session;
        session.pending = true;
        try {
            await api('/track/' + this.current.id + '/play/', { playback_token: session.token });
            session.counted = true;
        } catch {
            session.retryAt = performance.now() + 5000;
        } finally {
            session.pending = false;
        }
    }
}
