import { tr } from './i18n.js';
import { api, toast } from './http.js';
import { PlaybackSession } from './session.js';
import { Radio } from './radio.js';
import { NowPlaying } from './now-playing.js';
import { Equalizer } from './equalizer.js';

const STORAGE_KEY = 'soundmess.player.v2';

export function formatTime(value) {
    const seconds = Number.isFinite(Number(value)) ? Math.max(0, Math.floor(Number(value))) : 0;
    return String(Math.floor(seconds / 60)) + ':' + String(seconds % 60).padStart(2, '0');
}

export function trackData(row) {
    return {
        id: row.dataset.trackId, title: row.dataset.title, artist: row.dataset.artist,
        url: row.dataset.url, cover: row.dataset.cover, detail: row.dataset.detail,
        duration: Number(row.dataset.duration) || 0,
        liked: row.dataset.liked === 'true', disliked: row.dataset.disliked === 'true', countable: row.dataset.countable === 'true',
    };
}

export class Player {
    constructor() {
        this.directAudio = document.getElementById('main-player');
        this.processedAudio = document.getElementById('equalized-player');
        this.audio = this.directAudio;
        this.equalizer = new Equalizer(this.processedAudio);
        this.equalizer.configure(JSON.parse(document.getElementById('equalizer-settings').textContent));
        this.current = null;
        this.queue = [];
        this.playOrder = [];
        this.manual = [];
        this.radio = new Radio(this);
        this.queueDialog = document.getElementById('queue-dialog');
        this.session = null;
        this.lastSave = 0;
        this.ended = false;
        this.repeat = false;
        this.shuffle = false;
        this.pendingSeek = null;
        this.progress = document.getElementById('progress-bar');
        this.now = new NowPlaying(this);
        this.bind();
        this.restore();
    }

    newSession() {
        this.session = new PlaybackSession(globalThis.crypto?.randomUUID?.() ?? Date.now() + '-' + Math.random().toString(16).slice(2));
    }

    bind() {
        document.getElementById('player-toggle').addEventListener('click', () => this.toggle());
        document.getElementById('player-next').addEventListener('click', () => this.next(true));
        document.getElementById('queue-skip').addEventListener('click', () => this.next(true));
        document.getElementById('player-queue').addEventListener('click', () => {
            this.renderQueue();
            this.queueDialog.showModal();
        });
        document.getElementById('player-prev').addEventListener('click', () => this.previous());
        document.getElementById('player-shuffle').addEventListener('click', () => this.toggleShuffle());
        document.getElementById('player-repeat').addEventListener('click', () => this.toggleRepeat());
        this.progress.addEventListener('input', () => {
            this.audio.currentTime = Number(this.progress.value);
            this.updateProgress();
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
        window.addEventListener('pagehide', () => this.save());
    }

    bindAudio(audio, volume) {
        const listen = (event, action) => audio.addEventListener(event, () => {
            if (this.audio === audio) action();
        });
        listen('timeupdate', () => this.updateProgress());
        listen('loadedmetadata', () => {
            if (this.pendingSeek !== null) {
                this.audio.currentTime = Math.min(this.pendingSeek, this.audio.duration || 0);
                this.pendingSeek = null;
            }
            this.updateProgress();
        });
        for (const event of ['play', 'pause', 'seeking', 'seeked', 'waiting', 'playing']) {
            listen(event, () => {
                this.session?.observe(this.audio.currentTime, {
                    now: performance.now(),
                    playing: !this.audio.paused && event !== 'waiting',
                    seeking: this.audio.seeking,
                });
                this.sync();
            });
        }
        listen('ended', () => this.onEnded());
        listen('playing', () => { this.radio.failureStreak = 0; });
        listen('volumechange', () => {
            const muted = this.audio.muted || !this.audio.volume;
            const button = document.getElementById('player-mute');
            button.querySelector('use').setAttribute('href', muted ? '#icon-muted' : '#icon-volume');
            button.setAttribute('aria-label', muted ? tr('Включить звук') : tr('Выключить звук'));
            volume.value = this.audio.volume;
            this.now.sync();
            this.save();
        });
        listen('error', () => {
            if (this.current) {
                if (audio === this.processedAudio) {
                    const position = this.pendingSeek ?? audio.currentTime;
                    this.equalizerBypass = this.current.id;
                    this.useOutput(this.directAudio, position);
                    this.play();
                    return;
                }
                this.pause();
                toast(tr('Аудио недоступно.'), true);
                this.radio.failedTrack(this.current.id);
            }
        });
    }

    audioOutput() {
        if (this.equalizerBypass !== this.current.id && this.equalizer.prepare()) return this.processedAudio;
        return this.directAudio;
    }

    useOutput(output, position) {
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
        output.src = this.current.url;
        output.dataset.trackId = this.current.id;
        if (this.session) this.session.anchor = null;
    }

    setEqualizer(settings) {
        const changed = this.equalizer.settings.enabled !== Boolean(settings.enabled);
        this.equalizer.configure(settings);
        if (changed && this.current) {
            if (!this.audio.paused) this.play();
            else if (!settings.enabled && this.audio !== this.directAudio) {
                this.useOutput(this.directAudio, this.pendingSeek ?? this.audio.currentTime);
            }
        }
    }

    restore() {
        let saved;
        try {
            saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null');
        } catch {
            saved = null;
        }
        this.repeat = saved?.repeat === true;
        this.shuffle = saved?.shuffle === true;
        this.syncRepeat();
        this.syncShuffle();
        this.audio.volume = Number.isFinite(saved?.volume) ? Math.max(0, Math.min(1, saved.volume)) : 0.8;
        if (!saved?.track?.id || !saved.track.url) return;
        const url = new URL(saved.track.url, location.origin);
        if (url.origin !== location.origin || !/^\/track\/\d+\/audio\/$/.test(url.pathname)) return;
        this.current = saved.track;
        this.pendingSeek = Number(saved.position) || 0;
        this.audio.src = this.current.url;
        this.audio.dataset.trackId = this.current.id;
        this.newSession();
        this.renderMetadata();
        this.sync();
    }

    save() {
        try {
            localStorage.setItem(STORAGE_KEY, JSON.stringify({
                track: this.current, position: this.audio.currentTime || 0, volume: this.audio.volume,
                repeat: this.repeat,
                shuffle: this.shuffle,
            }));
        } catch {
            // Playback remains available when browser storage is disabled.
        }
    }

    playFromRow(row) {
        const list = row.closest('[data-list-items]');
        const seen = new Set();
        const queue = [...(list || document).querySelectorAll('[data-track-source]')].map(trackData).filter(track => {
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
        }
        this.sync();
    }

    playFromList(metadata, queue, source = null) {
        if (!metadata.url) return;
        if (this.radio.active && this.current?.id === metadata.id) {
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
            this.toggle();
            return;
        }
        this.select(metadata);
    }

    select(metadata, position = 0) {
        this.current = { ...metadata };
        this.radio.remember(this.current);
        this.ended = false;
        this.newSession();
        this.equalizerBypass = null;
        this.useOutput(this.audioOutput(), position);
        this.renderMetadata();
        this.updateProgress();
        this.play();
        this.save();
        if (metadata.countable && document.getElementById('app-shell').dataset.authenticated === 'true') {
            api('/history/add/' + metadata.id + '/', {}).catch(() => {});
        }
    }

    play() {
        if (!this.current) return;
        const output = this.audioOutput();
        if (output !== this.audio) this.useOutput(output, this.pendingSeek ?? this.audio.currentTime);
        document.querySelectorAll('[data-audio-preview]').forEach(audio => audio.pause());
        if (this.ended) {
            this.audio.currentTime = 0;
            this.ended = false;
            this.newSession();
        }
        this.audio.play().catch(error => {
            if (error.name === 'NotAllowedError') {
                const message = tr('Нажми «Воспроизвести» в плеере, чтобы включить музыку.');
                if (this.radio.active) this.radio.message = message;
                toast(message, true);
            }
            this.sync();
        });
        this.sync();
    }

    pause() {
        this.audio.pause();
        this.save();
    }

    toggle() {
        if (this.audio.paused || this.audio.ended) this.play();
        else this.pause();
    }

    toggleRepeat() {
        this.repeat = !this.repeat;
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
        if (this.repeat && this.current) this.play();
        else if (!this.next()) this.sync();
    }

    next(skipped = false) {
        if (skipped && this.current && this.session && !this.audio.error) {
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
        if (!track.url || this.current?.id === track.id || this.manual.some(item => item.id === track.id)) return false;
        this.manual.push(track);
        this.radio.upcoming = this.radio.upcoming.filter(item => item.id !== track.id);
        this.sync();
        return true;
    }

    playManual() {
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
            const link = document.createElement('a');
            link.href = item.detail;
            link.textContent = item.title + ' · ' + item.artist;
            row.append(link);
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
        if (this.audio.currentTime > 3) {
            this.audio.currentTime = 0;
            return;
        }
        const index = this.playOrder.findIndex(track => track.id === this.current?.id);
        if (index > 0) this.select(this.playOrder[index - 1]);
    }

    seekTo(row, seconds) {
        const metadata = trackData(row);
        if (this.current?.id !== metadata.id) this.select(metadata, seconds);
        else {
            this.audio.currentTime = Math.min(seconds, this.audio.duration || seconds);
            this.play();
        }
    }

    timeFor(id) {
        return this.current?.id === String(id) ? Math.floor(this.audio.currentTime || 0) : 0;
    }

    renderMetadata() {
        const track = this.current;
        if (!track) return;
        const title = document.getElementById('player-track-title');
        title.textContent = track.title;
        document.getElementById('player-track-artist').textContent = track.artist;
        const cover = document.getElementById('player-cover');
        cover.hidden = !track.cover;
        document.getElementById('player-cover-placeholder').hidden = Boolean(track.cover);
        if (track.cover) cover.src = track.cover;
        else cover.removeAttribute('src');
        document.getElementById('player-bar').classList.remove('is-empty');
        const like = document.getElementById('player-like');
        like.dataset.likeId = track.id;
        like.dataset.likeUrl = '/like/toggle/' + track.id + '/';
        like.disabled = !track.countable;
        this.now.render(track);
        this.setLiked(track.id, track.liked);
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

    sync() {
        const playing = !this.audio.paused && !this.audio.ended;
        const button = document.getElementById('player-toggle');
        button.disabled = !this.current;
        button.setAttribute('aria-label', playing ? tr('Пауза') : tr('Воспроизвести'));
        button.querySelector('use').setAttribute('href', playing ? '#icon-pause' : '#icon-play');
        const index = this.playOrder.findIndex(track => track.id === this.current?.id);
        document.getElementById('player-prev').disabled = !this.current;
        const canAdvance = this.radio.active || this.manual.length || (index >= 0 && index < this.playOrder.length - 1);
        document.getElementById('player-next').disabled = !canAdvance;
        document.getElementById('queue-skip').disabled = !canAdvance;
        document.getElementById('player-queue').disabled = !this.current && !canAdvance;
        if (this.queueDialog.open) this.renderQueue();
        const status = document.querySelector('[data-radio-status]');
        if (status) {
            status.textContent = this.radio.message || (this.radio.active ? tr('Радио включено') : '');
            status.closest('.radio-hero').classList.toggle('is-on', this.radio.active && playing);
        }
        this.syncShuffle();
        for (const row of document.querySelectorAll('[data-track-source]')) {
            const active = row.dataset.trackId === this.current?.id;
            row.classList.toggle('is-playing', active && playing);
            const icon = row.querySelector('[data-play-track] use');
            if (icon) icon.setAttribute('href', active && playing ? '#icon-pause' : '#icon-play');
        }
        const visible = this.current && document.querySelector('[data-track-source][data-track-id="' + this.current.id + '"]');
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

    updateProgress() {
        const fallback = Number(this.current?.duration);
        const duration = Number.isFinite(this.audio.duration) && this.audio.duration > 0 ? this.audio.duration
            : Number.isFinite(fallback) && fallback > 0 ? fallback : 0;
        const position = Math.min(duration, Math.max(0, this.audio.currentTime || 0));
        const percentage = duration ? position / duration * 100 : 0;
        this.progress.max = duration;
        this.progress.value = position;
        this.progress.disabled = !duration;
        this.progress.setAttribute('aria-valuetext', `${formatTime(position)} из ${formatTime(duration)}`);
        document.getElementById('player-bar').style.setProperty('--playback-progress', `${percentage}%`);
        const currentTime = formatTime(position);
        const totalTime = formatTime(duration);
        document.getElementById('current-time').textContent = currentTime;
        document.getElementById('total-time').textContent = totalTime;
        this.now.syncProgress(position, duration, currentTime, totalTime);
        const now = performance.now();
        this.session?.observe(this.audio.currentTime, { now, playing: !this.audio.paused, seeking: this.audio.seeking });
        if (this.current?.countable && this.session?.ready(now)) this.recordPlay();
        if (duration > 0 && this.session?.listened >= duration * 0.7) this.recordTaste('completed');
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
