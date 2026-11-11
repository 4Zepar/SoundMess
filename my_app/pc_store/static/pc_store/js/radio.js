import { tr } from './i18n.js';
import { api, toast } from './http.js';

export class Radio {
    constructor(player) {
        this.player = player;
        this.mode = null;
        this.upcoming = [];
        this.recent = [];
        this.failed = new Set();
        this.failureStreak = 0;
        this.generation = 0;
        this.request = null;
        this.waitingForNext = false;
        this.message = '';
    }

    get active() {
        return Boolean(this.mode);
    }

    async start(options, seed) {
        this.stop();
        this.mode = options;
        if (seed?.url) {
            this.player.select({ ...seed, reason: tr('Трек, с которого началось радио') });
            this.refresh();
        } else {
            await this.advance();
        }
    }

    stop() {
        this.generation++;
        this.request = null;
        this.mode = null;
        this.upcoming = [];
        this.recent = [];
        this.failed.clear();
        this.failureStreak = 0;
        this.waitingForNext = false;
        this.message = '';
        this.player.sync();
    }

    remember(track) {
        if (!this.active) return;
        this.recent = [...this.recent.filter(id => id !== track.id), track.id].slice(-35);
    }

    fetchBatch() {
        if (this.request) return this.request;
        const generation = this.generation;
        const excluded = [...this.recent, ...this.failed, ...this.player.manual.map(track => track.id), this.player.current?.id].filter(Boolean);
        this.message = tr('Подбираем музыку…');
        this.player.sync();
        this.request = api('/radio/batch/', {
            ...this.mode, exclude: [...new Set(excluded)].slice(-60),
        }).then(({ tracks }) => {
            if (generation !== this.generation) return;
            const manual = new Set(this.player.manual.map(track => track.id));
            this.upcoming = tracks.filter(track =>
                !this.failed.has(track.id) && track.id !== this.player.current?.id && !manual.has(track.id)
            );
            this.message = this.upcoming.length ? '' : tr('Подборка закончилась. Попробуй другой жанр.');
        }).catch(error => {
            if (generation === this.generation) this.message = error.message || tr('Не удалось обновить радио.');
        }).finally(() => {
            if (generation === this.generation) {
                this.request = null;
                this.player.sync();
            }
        });
        return this.request;
    }

    async advance() {
        if (this.waitingForNext) return;
        this.waitingForNext = true;
        const mode = this.mode;
        try {
            if (this.player.playManual()) return;
            if (!this.upcoming.length) await this.fetchBatch();
            while (this.request && this.mode === mode && !this.upcoming.length) await this.request;
            if (this.mode !== mode) return;
            if (this.player.playManual()) return;
            if (this.upcoming.length) this.player.select(this.upcoming.shift());
            else if (this.message) toast(this.message, true);
        } finally {
            if (this.mode === mode) {
                this.waitingForNext = false;
                this.player.sync();
            }
        }
    }

    refresh() {
        if (!this.active) return;
        this.generation++;
        this.request = null;
        this.upcoming = [];
        this.fetchBatch();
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
