const FREQUENCIES = [60, 170, 350, 1000, 3500, 10000];

export const PRESETS = {
    flat: [0, 0, 0, 0, 0, 0],
    bass: [6, 4, 0, -1, 0, 1],
    voice: [-4, -2, 1, 3, 4, 1],
    bright: [-2, 0, 0, 1, 4, 6],
};

export class Equalizer {
    constructor(audio) {
        this.audio = audio;
        this.settings = { enabled: false, bands: PRESETS.flat };
    }

    configure(settings) {
        this.settings = { enabled: settings.enabled === true, bands: settings.bands || PRESETS.flat };
        this.adjust();
    }

    prepare() {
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
                const source = this.context.createMediaElementSource(this.audio);
                const chain = [source, this.preamp, ...this.filters, this.context.destination];
                chain.slice(0, -1).forEach((node, index) => node.connect(chain[index + 1]));
                this.adjust();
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
        const { bands } = this.settings;
        const time = this.context.currentTime;
        this.filters.forEach((filter, index) => filter.gain.setTargetAtTime(bands[index] || 0, time, .02));
        const headroom = Math.max(0, ...bands);
        this.preamp.gain.setTargetAtTime(10 ** (-headroom / 20), time, .02);
    }
}
