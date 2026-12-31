const FRAME_MS = 1000 / 25;
const FADE_MS = 480;
const LAUNCH_SECONDS = 1.85;
const clamp = value => Math.max(0, Math.min(1, value));

// Keep the same distribution when the layout or the station changes.
function makeParticles() {
    let state = 39401;
    function random() {
        state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
        return state / 4294967296;
    }
    return Array.from({ length: 60 }, (_, index) => ({
        position: ((index + 1) * .61803398875) % 1,
        offset: random(),
        travel: random(),
        speed: .145 + random() * .115,
        size: [3, 2, 4, 3, 2, 3, 2, 3][index % 8],
        star: random() < .12,
        twin: index % 7 === 2,
    }));
}

const particles = makeParticles();

// Cache the falloff at theme changes instead of rasterizing gradients every frame.
function glowTexture(color) {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 192;
    const context = canvas.getContext('2d');
    const gradient = context.createRadialGradient(96, 96, 0, 96, 96, 96);
    gradient.addColorStop(0, color);
    gradient.addColorStop(.4, 'color-mix(in srgb, ' + color + ' 47%, transparent)');
    gradient.addColorStop(1, 'color-mix(in srgb, ' + color + ' 0%, transparent)');
    context.fillStyle = gradient;
    context.fillRect(0, 0, 192, 192);
    return canvas;
}

export class RadioDisplay {
    constructor() {
        this.canvas = document.getElementById('radio-lights');
        this.ctx = this.canvas?.getContext('2d');
        if (!this.ctx) return;
        this.mobile = matchMedia('(max-width: 700px)');
        this.reduced = matchMedia('(prefers-reduced-motion: reduce)');
        this.frame = null;
        this.playing = false;
        this.lastFrame = 0;
        this.tick = now => {
            this.frame = null;
            if (document.hidden || !this.playing) return;
            if (now - this.lastFrame >= FRAME_MS - 1) {
                this.draw(now);
                this.lastFrame = now;
            }
            this.frame = requestAnimationFrame(this.tick);
        };
        const refresh = () => {
            if (this.refreshFrame || !this.playing || document.hidden) return;
            this.refreshFrame = requestAnimationFrame(() => this.refresh());
        };
        new ResizeObserver(refresh).observe(this.canvas);
        new MutationObserver(refresh).observe(document.documentElement, {
            attributes: true, attributeFilter: ['style', 'data-theme', 'data-accent'],
        });
        document.addEventListener('visibilitychange', () => this.refresh());
        this.reduced.addEventListener('change', () => this.refresh());
        window.addEventListener('resize', refresh);
    }

    sync(sessionId, playing) {
        if (!this.ctx || this.playing === playing) return;
        this.playing = playing;
        document.body.toggleAttribute('data-radio-playing', playing);
        const launch = playing && sessionId !== this.sessionId && !this.reduced.matches && !document.hidden;
        if (playing) {
            const now = performance.now();
            if (launch) this.start = now;
            else if (this.canvas.hidden) this.start = now - LAUNCH_SECONDS * 1000;
            else this.start += now - this.lastFrame;
            this.sessionId = sessionId;
        }
        // The first launch fades in as part of the burst. Resume without replaying it.
        if (launch || document.hidden || this.reduced.matches) {
            this.finishFade();
        } else if (this.fade) {
            this.fade.reverse();
        } else {
            this.canvas.hidden = false;
            this.fade = this.canvas.animate([{ opacity: 0 }, { opacity: 1 }], {
                duration: FADE_MS,
                direction: playing ? 'normal' : 'reverse',
                fill: 'both',
            });
            this.fade.onfinish = event => {
                if (event.target === this.fade) this.finishFade();
            };
        }
        this.refresh();
    }

    finishFade() {
        this.canvas.hidden = !this.playing;
        this.fade?.cancel();
        this.fade = null;
    }

    refresh() {
        cancelAnimationFrame(this.refreshFrame);
        this.refreshFrame = null;
        cancelAnimationFrame(this.frame);
        this.frame = null;
        if (this.fade && (document.hidden || this.reduced.matches)) this.finishFade();
        if (!this.playing || document.hidden) return;
        const { width, height } = this.canvas.getBoundingClientRect();
        if (!width || !height) return;
        this.scale = Math.min(2, devicePixelRatio);
        this.width = width;
        this.top = parseFloat(getComputedStyle(this.canvas).getPropertyValue('--rise'));
        this.bottom = this.top + document.getElementById('player-bar').offsetHeight;
        const pixelWidth = Math.round(width * this.scale);
        const pixelHeight = Math.round(height * this.scale);
        if (this.canvas.width !== pixelWidth) this.canvas.width = pixelWidth;
        if (this.canvas.height !== pixelHeight) this.canvas.height = pixelHeight;
        this.updatePalette();
        this.lastFrame = performance.now();
        this.draw(this.lastFrame);
        if (!this.reduced.matches) this.frame = requestAnimationFrame(this.tick);
    }

    updatePalette() {
        const root = document.documentElement;
        const style = getComputedStyle(root);
        const accent = style.getPropertyValue('--accent').trim();
        const key = root.dataset.theme + accent;
        if (this.paletteKey === key) return;
        this.paletteKey = key;
        const ink = style.getPropertyValue('--accent-ink').trim();
        const light = root.dataset.theme === 'light';
        const shade = name => style.getPropertyValue('--tree-pixel-' + name).trim();
        const primary = 'color-mix(in srgb, ' + accent + ' 76%, ' + ink + ')';
        this.glow = glowTexture(primary);
        this.halo = glowTexture(shade(light ? 'mid' : 'bright'));
        // Read the resolved colors once so drawing a spark only sets a flat color.
        this.ctx.fillStyle = primary;
        this.spark = this.ctx.fillStyle;
        this.ctx.fillStyle = shade(light ? 'mid' : 'highlight');
        this.highlight = this.ctx.fillStyle;
        this.ctx.fillStyle = shade(light ? 'muted' : 'accent');
        this.edge = this.ctx.fillStyle;
    }

    draw(now) {
        const { ctx, width, top, bottom, scale } = this;
        const time = this.reduced.matches ? 5 : Math.max(0, (now - this.start) / 1000);
        const burst = clamp(time * 3.2) * clamp((LAUNCH_SECONDS - time) / 1.1);
        const reveal = clamp(time * 2.7);
        ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
        ctx.save();
        ctx.scale(scale, scale);
        const center = width * (.57 + .22 * Math.sin(time * .49));
        this.pool(this.glow, center, bottom, .49, .6, 150, (.21 + .025 * Math.sin(time * 1.1)) * reveal);
        this.pool(this.halo, width * .33, bottom, .42, .7, 230, .11 * reveal);
        if (burst) this.pool(this.glow, width * .58, bottom - 4, .54, .47, 210, burst * .27);
        ctx.restore();

        const mobile = this.mobile.matches;
        const count = mobile ? 14 : 28;
        for (let i = 0; i < count; i++) {
            const particle = particles[i];
            const age = (time * particle.speed + particle.offset) % 1;
            const drift = Math.sin(particle.position * 39 + age * 4) * 7;
            const x = 12 + (width - 24) * particle.position + drift;
            const y = top + 5 - age * (22 + particle.travel * (mobile ? 58 : 86));
            const shine = .5 + .5 * Math.sin(time * 1.7 + 34 * particle.offset);
            const alpha = clamp((time - .28) * 1.8) * Math.sin(age * Math.PI) * (.42 + .30 * shine);
            this.drawPixel(particle, x, y, alpha, shine);
        }
        if (!burst) return;
        const end = count + (mobile ? 14 : 32);
        for (let i = count; i < end; i++) {
            const particle = particles[i];
            const age = clamp((time - .28 * particle.offset) / (1.05 + .43 * particle.offset));
            const lift = 1 - (1 - age) ** 2;
            const x = 12 + (width - 24) * particle.position + 11 * Math.sin(6 * particle.offset) * age;
            const y = top + 3 - (top - 12) * (.22 + .78 * particle.travel) * lift;
            this.drawPixel(particle, x, y, burst * Math.sin(Math.PI * age) * .78, 1 - age);
        }
    }

    pool(texture, x, y, fraction, stretch, limit, alpha) {
        const radius = this.width * fraction;
        const height = Math.min(radius * stretch, fraction * limit);
        this.ctx.globalAlpha = alpha;
        this.ctx.drawImage(texture, x - radius, y - height, radius * 2, height * 2);
    }

    drawPixel(particle, x, y, alpha, shine) {
        if (alpha < .04) return;
        const { ctx, scale } = this;
        const unit = Math.round((particle.star ? 3 : particle.size) * scale);
        const left = Math.round(x * scale - unit / 2);
        const top = Math.round(y * scale - unit / 2);
        ctx.globalAlpha = alpha;
        ctx.fillStyle = this.edge;
        if (particle.star && shine > .48) {
            ctx.fillRect(left - unit, top, 3 * unit, unit);
            ctx.fillRect(left, top - unit, unit, 3 * unit);
        } else if (particle.twin) {
            ctx.fillRect(left - unit, top + unit, unit, unit);
        }
        ctx.fillStyle = particle.star || particle.twin || particle.size === 4 ? this.highlight : this.spark;
        ctx.fillRect(left, top, unit, unit);
    }
}
