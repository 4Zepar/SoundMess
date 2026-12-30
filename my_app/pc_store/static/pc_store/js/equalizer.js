const FREQUENCIES = [60, 170, 310, 600, 1000, 3000, 6000, 12000, 14000, 16000];

export const PRESETS = {
    flat: FREQUENCIES.map(() => 0),
    bass: [6, 4, 1, 0, -1, 0, 0, 1, 0, 0],
    voice: [-4, -2, 1, 2, 3, 4, 2, 1, 0, 0],
    bright: [-2, 0, 0, 0, 1, 4, 5, 6, 4, 3],
};

export class Equalizer {
    constructor(audio) {
        this.audio = audio;
        this.settings = { enabled: false, bands: PRESETS.flat };
    }

    configure(settings) {
        this.settings = { enabled: settings.enabled === true, bands: settings.bands || PRESETS.flat, level: settings.level || 0 };
        this.adjust();
    }

    prepare(audio = this.audio) {
        if (!this.settings.enabled || this.unavailable) return false;
        try {
            if (!this.context) {
                const Context = window.AudioContext || window.webkitAudioContext;
                this.context = new Context();
                this.preamp = this.context.createGain();
                this.filters = FREQUENCIES.map((frequency, index) => {
                    const filter = this.context.createBiquadFilter();
                    filter.type = index === 0 ? 'lowshelf' : index === FREQUENCIES.length - 1 ? 'highshelf' : 'peaking';
                    filter.frequency.value = frequency;
                    filter.Q.value = 1.1;
                    return filter;
                });
                this.sources = new WeakSet();
                const chain = [this.preamp, ...this.filters, this.context.destination];
                chain.slice(0, -1).forEach((node, index) => node.connect(chain[index + 1]));
                this.adjust();
            }
            if (!this.sources.has(audio)) {
                this.context.createMediaElementSource(audio).connect(this.preamp);
                this.sources.add(audio);
            }
            this.context.resume().catch(() => {});
            return true;
        } catch {
            this.unavailable = true;
            return false;
        }
    }

    adjust() {
        if (!this.filters) return;
        const { bands, level } = this.settings;
        const time = this.context.currentTime;
        this.filters.forEach((filter, index) => filter.gain.setTargetAtTime(bands[index] || 0, time, .02));
        const headroom = Math.max(0, ...bands);
        this.preamp.gain.setTargetAtTime(10 ** ((level - headroom) / 20), time, .02);
    }
}
