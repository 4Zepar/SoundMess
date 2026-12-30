import { drawWaveform, loadWaveform } from './waveform.js?v=instant-waveform';

const MARKER_WIDTH = 44;
const WAVEFORM_TIMEOUT = 20000;

export class TrackMoments {
    constructor(player, formatTime) {
        this.player = player;
        this.formatTime = formatTime;
        this.resize = new ResizeObserver(() => {
            if (this.markers.clientWidth !== this.width) this.render();
            this.paint();
        });
    }

    mount() {
        const timeline = document.querySelector('[data-track-moments]');
        if (timeline === this.timeline) return;
        this.resize.disconnect();
        this.waveRequest?.abort();
        this.timeline = timeline;
        if (!this.timeline) return;

        const track = this.timeline.closest('[data-track-source]');
        this.trackId = track.dataset.trackId;
        this.waveform = this.timeline.querySelector('[data-track-waveform]');
        const peaks = this.timeline.querySelector('#track-waveform-peaks');
        this.peaks = peaks ? JSON.parse(peaks.textContent) : null;
        if (this.peaks) this.waveform.dataset.waveformReady = 'true';
        this.progress = 0;
        this.position = this.timeline.querySelector('[data-track-position]');
        this.markers = this.timeline.querySelector('[data-track-markers]');
        this.label = this.timeline.querySelector('[data-track-moment-label]');
        this.time = this.timeline.querySelector('[data-track-time]');
        this.totalTime = this.timeline.querySelector('[data-track-total]');
        this.duration = Number(this.position.max);
        this.railDuration = this.duration;
        this.selected = null;
        this.moments = new Map(
            JSON.parse(this.timeline.querySelector('#track-comment-moments').textContent)
                .map(({ timestamp_seconds, total }) => [timestamp_seconds, total])
        );

        this.position.addEventListener('input', () => {
            const seconds = Number(this.position.value);
            if (this.player.current?.id !== this.trackId) {
                this.player.seekTo(track, seconds);
                return;
            }
            if (this.player.audio.readyState) this.player.audio.currentTime = seconds;
            else this.player.pendingSeek = seconds;
            this.player.updateProgress();
        });

        this.resize.observe(this.waveform);
        this.render();
        this.sync();

        if (this.peaks || this.timeline.hasAttribute('data-track-external')) return;
        const request = new AbortController();
        this.waveRequest = request;
        const timeout = setTimeout(() => request.abort(), WAVEFORM_TIMEOUT);
        loadWaveform(track.dataset.url, this.duration, request.signal).then(peaks => {
            if (request.signal.aborted || !peaks) return;
            this.peaks = peaks;
            this.waveform.dataset.waveformReady = 'true';
            this.paint();
        }).catch(() => {
            // The seek control stays available when audio decoding or cross-origin fetch fails.
        }).finally(() => clearTimeout(timeout));
    }

    add(seconds) {
        if (!this.timeline?.isConnected || seconds > this.duration) return;
        this.moments.set(seconds, (this.moments.get(seconds) || 0) + 1);
        this.render();
    }

    describe(first, last, total) {
        const language = document.documentElement.lang;
        const category = new Intl.PluralRules(language).select(total);
        const noun = language === 'en'
            ? (category === 'one' ? 'comment' : 'comments')
            : ({ one: 'комментарий', few: 'комментария' }[category] || 'комментариев');
        const start = this.formatTime(first);
        const time = first === last ? start : start + '–' + this.formatTime(last);
        return time + ' · ' + total + ' ' + noun;
    }

    render() {
        if (!this.timeline?.isConnected) return;
        this.markers.hidden = !this.moments.size;
        if (this.markers.hidden) return;
        this.width = this.markers.clientWidth;
        if (!this.width) return;

        const groups = [];
        for (const [seconds, total] of [...this.moments].sort(([a], [b]) => a - b)) {
            const left = Math.min(1, seconds / this.railDuration) * this.width;
            const group = groups.at(-1);
            if (group && left - group.left < MARKER_WIDTH) {
                group.last = seconds;
                group.total += total;
            } else {
                groups.push({ first: seconds, last: seconds, total, left });
            }
        }

        const focused = this.markers.contains(document.activeElement)
            ? Number(document.activeElement.dataset.seconds) : null;
        let focusTarget;
        let selectedLabel;
        this.markers.replaceChildren(...groups.map(({ first, last, total, left }) => {
            const button = document.createElement('button');
            const description = this.describe(first, last, total);
            button.type = 'button';
            button.className = 'track-moment-marker';
            button.dataset.seekTrack = this.trackId;
            button.dataset.seconds = first;
            button.style.setProperty('--moment-position', left / this.width * 100 + '%');
            button.setAttribute('aria-label', description);
            if (this.selected !== null && first <= this.selected && this.selected <= last) {
                button.setAttribute('aria-current', 'true');
                selectedLabel = description;
            }
            if (focused !== null && first <= focused && focused <= last) focusTarget = button;

            const showLabel = () => { this.label.textContent = description; };
            button.addEventListener('focus', showLabel);
            button.addEventListener('pointerenter', showLabel);
            button.addEventListener('click', () => {
                this.selected = first;
                this.markers.querySelector('[aria-current]')?.removeAttribute('aria-current');
                button.setAttribute('aria-current', 'true');
                showLabel();
            });
            return button;
        }));

        this.label.textContent = selectedLabel || this.label.dataset.hint;
        focusTarget?.focus({ preventScroll: true });
    }

    paint() {
        if (this.waveform) drawWaveform(this.waveform, this.peaks, this.progress);
    }

    sync() {
        if (!this.timeline?.isConnected) return;
        const current = this.player.current?.id === this.trackId;
        const audio = this.player.audio;
        const duration = current && Number.isFinite(audio.duration) && audio.duration > 0
            ? audio.duration : this.duration;
        const position = current ? Math.min(duration, this.player.pendingSeek ?? (audio.currentTime || 0)) : 0;
        if (duration !== this.railDuration) {
            this.railDuration = duration;
            this.render();
        }
        this.position.max = duration;
        this.position.value = position;
        const time = this.formatTime(position);
        const total = this.formatTime(duration);
        this.position.setAttribute('aria-valuetext', time + ' / ' + total);
        this.progress = position / duration;
        this.paint();
        this.time.textContent = time;
        this.totalTime.textContent = total;
    }
}

