export class SystemMediaControls {
    constructor(player) {
        this.session = navigator.mediaSession;
        this.player = player;
        if (!this.session) return;
        this.actions = {
            play: () => player.play(),
            pause: () => player.pause(),
            stop: () => player.pause(),
            previoustrack: () => player.previous(),
            seekto: ({ seekTime }) => player.seek(seekTime),
            seekbackward: ({ seekOffset = 10 }) => player.seek(player.position - seekOffset),
            seekforward: ({ seekOffset = 10 }) => player.seek(player.position + seekOffset),
        };
    }

    setAction(name, handler) {
        try {
            this.session.setActionHandler(name, handler);
        } catch {
            // Action support varies by device and browser.
        }
    }

    sync(playing, canAdvance) {
        if (!this.session) return;
        const { current } = this.player;
        const key = current ? JSON.stringify([current.id, current.title, current.artist, current.cover]) : '';
        if (key !== this.metadataKey) {
            this.metadataKey = key;
            if (typeof MediaMetadata === 'function') {
                const artwork = current?.cover ? [{ src: current.cover }] : [];
                this.session.metadata = current
                    ? new MediaMetadata({ title: current.title, artist: current.artist, artwork }) : null;
            }
        }
        if (Boolean(current) !== this.hasTrack) {
            this.hasTrack = Boolean(current);
            for (const [name, handler] of Object.entries(this.actions)) {
                this.setAction(name, current ? handler : null);
            }
            if (!current) this.session.setPositionState?.();
        }
        const nextEnabled = Boolean(canAdvance);
        if (nextEnabled !== this.canAdvance) {
            this.canAdvance = nextEnabled;
            this.setAction('nexttrack', nextEnabled ? () => this.player.next(true) : null);
        }
        const state = current ? (playing ? 'playing' : 'paused') : 'none';
        if (this.session.playbackState !== state) this.session.playbackState = state;
    }

    updatePosition(position, duration, playbackRate) {
        if (!(duration > 0) || !(playbackRate > 0)) return;
        this.session?.setPositionState?.({ position, duration, playbackRate });
    }
}
