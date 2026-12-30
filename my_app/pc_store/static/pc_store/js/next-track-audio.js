// Reuse the media element itself: the audio endpoint may redirect or send no-store.
export class NextTrackAudio {
    constructor(bindAudio) {
        this.bindAudio = bindAudio;
        this.spares = new Map();
        this.pending = null;
        this.reducedData = matchMedia('(prefers-reduced-data: reduce)');
    }

    get saveData() {
        return navigator.connection?.saveData === true || this.reducedData.matches
            || document.getElementById('app-shell')?.dataset.saveData === 'on';
    }

    prepare(track, output, remaining) {
        const kind = output.id;
        const previous = this.pending;
        if (!track?.url || this.saveData) {
            this.cancel();
            return;
        }
        if (!previous || previous.id !== track.id || previous.url !== track.url || previous.kind !== kind) {
            this.cancel();
            let audio = this.spares.get(kind);
            if (!audio) {
                audio = document.createElement('audio');
                if (output.crossOrigin !== null) audio.crossOrigin = output.crossOrigin;
                output.after(audio);
                this.bindAudio(audio);
                this.spares.set(kind, audio);
            }
            this.pending = { id: track.id, url: track.url, kind, audio };
            audio.dataset.preloadTrackId = track.id;
            audio.preload = 'metadata';
            audio.src = track.url;
        }
        const audio = this.pending.audio;
        // Give the browser a short head start if metadata did not include audio samples.
        if (remaining <= 2 && !audio.error && audio.preload !== 'auto'
            && (!audio.buffered.length || audio.buffered.end(0) < 2)) audio.preload = 'auto';
    }

    take(track, output) {
        const pending = this.pending;
        if (!pending || pending.id !== track.id || pending.url !== track.url
            || pending.kind !== output.id || pending.audio.error || this.saveData) {
            this.cancel();
            return null;
        }
        this.pending = null;
        delete pending.audio.dataset.preloadTrackId;
        return pending.audio;
    }

    swap(output, replacement) {
        const kind = output.id;
        output.removeAttribute('id');
        replacement.id = kind;
        this.spares.set(kind, output);
    }

    cancel() {
        if (!this.pending) return;
        const { audio } = this.pending;
        this.pending = null;
        delete audio.dataset.preloadTrackId;
        audio.removeAttribute('src');
        audio.preload = 'none';
        audio.load();
    }
}
