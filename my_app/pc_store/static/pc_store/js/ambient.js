const PIXEL = 3;
const AMBIENT_FRAME_MS = 1000 / 30;
const TREE_WIDTH_SCALE = 1.2;
const TREE_HEIGHT_SCALE = 1.26;
const TREE_Y_OFFSET = 18;
const ROOT_X = 715;
const ROOT_Y = 245 * TREE_HEIGHT_SCALE + TREE_Y_OFFSET;
const SHADES = ['shadow', 'muted', 'mid', 'bright', 'accent', 'highlight'];
const MOTION_KEY = 'soundmess.ambient-paused';

function ambientWind(time) {
    return { gust: Math.sin(time * 1.05), ripple: Math.sin(time * 1.7) };
}

function sampleBranch(branch) {
    const points = Array.from(branch.points, point => ({ x: point.x, y: point.y, distance: 0 }));
    for (let i = 1; i < points.length; i++) {
        const a = points[i - 1], b = points[i];
        b.distance = a.distance + Math.hypot(b.x - a.x, b.y - a.y);
    }
    const length = points.at(-1).distance;
    const width = Number(branch.dataset.width);
    const steps = Math.ceil(length / 1.4);
    const samples = [];
    let segment = 0;
    for (let step = 0; step <= steps; step++) {
        const progress = step / steps;
        const distance = progress * length;
        while (segment < points.length - 2 && distance > points[segment + 1].distance) segment++;
        const point = points[segment];
        const next = points[segment + 1];
        const t = (distance - point.distance) / (next.distance - point.distance);
        const dx = (next.x - point.x) * TREE_WIDTH_SCALE;
        const dy = (next.y - point.y) * TREE_HEIGHT_SCALE;
        const x = ROOT_X + (point.x - ROOT_X) * TREE_WIDTH_SCALE + dx * t;
        const y = point.y * TREE_HEIGHT_SCALE + TREE_Y_OFFSET + dy * t;
        const size = Math.hypot(dx, dy) || 1;
        samples.push({
            x,
            y,
            normalX: -dy / size,
            normalY: dx / size,
            radius: width * (1 - progress) ** 1.65 / 2,
            flex: Math.min(Math.hypot(x - ROOT_X, y - ROOT_Y) / 430, 1),
            ripple: Math.sin(x * .009 + y * .012),
        });
    }

    return samples;
}

function bendPoint(sample, gust, ripple) {
    const drift = ripple * sample.ripple;
    return {
        x: sample.x + sample.flex * (4 * gust - 3 * drift),
        y: sample.y + sample.flex * (8 * gust + 3 * drift),
    };
}

function lightCell(grid, x, y, edge, leafColor) {
    const column = Math.floor(x / PIXEL);
    const row = Math.floor(y / PIXEL);
    const cellX = column - grid.firstColumn;
    if (cellX < 0 || cellX >= grid.image.width || row < 0 || row >= grid.image.height) return;
    const index = row * grid.image.width + cellX;
    const coverage = grid.coverage[index];
    if (coverage === 2 || (coverage && (edge || leafColor !== undefined))) return;

    let color = leafColor;
    if (color === undefined) {
        const hash = Math.imul(column, 73856093) ^ Math.imul(row, 19349663);
        const tone = (Math.imul(hash ^ (hash >>> 16), 2246822519) >>> 0) % 100;
        if (edge && tone < 34) return;
        color = tone < 20 ? 0 : tone < 46 ? 1 : tone < 69 ? 2 : tone < 90 ? 3 : tone < 98 ? 4 : 5;
        if (edge) color = Math.max(0, color - 1);
    }
    grid.coverage[index] = edge ? 1 : 2;
    grid.pixels[index] = grid.palette[color];
}

export class AmbientTree {
    constructor() {
        this.reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
        try {
            this.paused = localStorage.getItem(MOTION_KEY) === 'true';
        } catch {
            this.paused = false;
        }

        const svg = document.querySelector('.ambient-tree');
        const canvas = svg.querySelector('canvas');
        this.context = canvas?.getContext('2d');
        this.samples = [];
        this.leafOrigins = [];
        for (const branch of svg.querySelectorAll('polyline[data-width]')) {
            const samples = sampleBranch(branch);
            this.samples.push(...samples);
            if (branch.hasAttribute('data-leaf-at')) {
                const index = Math.round(Number(branch.dataset.leafAt) * (samples.length - 1));
                this.leafOrigins.push(samples[index]);
            }
        }
        if (this.context) {
            const image = this.context.createImageData(canvas.width, canvas.height);
            this.grid = {
                image, pixels: new Uint32Array(image.data.buffer),
                coverage: new Uint8Array(canvas.width * canvas.height),
                firstColumn: canvas.parentNode.x.baseVal.value / PIXEL,
            };
        }
        this.time = 0;
        this.frame = null;
        this.tick = now => {
            const elapsed = now - this.lastFrame;
            if (elapsed >= AMBIENT_FRAME_MS - .5) {
                this.time += Math.min(elapsed, 100) / 1000;
                this.lastFrame = now;
                this.drawFrame();
            }
            this.frame = requestAnimationFrame(this.tick);
        };
        this.leaves = [];
        this.leafSpawns = [
            { singlePixel: false, nextTime: .35, minInterval: .42 },
            { singlePixel: true, nextTime: .6, minInterval: .31 },
        ];
        this.reducedMotion.addEventListener('change', () => this.sync());
        document.addEventListener('visibilitychange', () => this.sync());
        document.addEventListener('click', event => {
            if (!event.target.closest('[data-ambient-toggle]')) return;
            this.paused = !this.paused;
            try {
                localStorage.setItem(MOTION_KEY, String(this.paused));
            } catch {
                // The control still works for this page when storage is unavailable.
            }
            this.sync();
        });
        this.sync();
    }

    refreshPalette() {
        const style = getComputedStyle(document.documentElement);
        const colors = SHADES.map(shade => style.getPropertyValue('--tree-pixel-' + shade).trim());
        const key = colors.join('|');
        if (key === this.paletteKey) return;
        this.paletteKey = key;
        // Resolve CSS colors, including color-mix(), once per theme change.
        const strip = document.createElement('canvas');
        strip.width = colors.length;
        strip.height = 1;
        const swatches = strip.getContext('2d', { willReadFrequently: true });
        colors.forEach((color, index) => {
            swatches.fillStyle = color;
            swatches.fillRect(index, 0, 1, 1);
        });
        this.grid.palette = new Uint32Array(swatches.getImageData(0, 0, colors.length, 1).data.buffer);
        this.drawFrame();
    }

    drawFrame() {
        const grid = this.grid;
        grid.coverage.fill(0);
        grid.pixels.fill(0);
        const { gust, ripple } = ambientWind(this.time);

        // Bend the source geometry, then light cells on the same grid for every frame.
        for (const sample of this.samples) {
            const { x, y } = bendPoint(sample, gust, ripple);
            lightCell(grid, x, y, false);

            for (let offset = 1.8; offset < sample.radius; offset += PIXEL) {
                const dx = sample.normalX * offset;
                const dy = sample.normalY * offset;
                const edge = offset > sample.radius * .6;
                lightCell(grid, x + dx, y + dy, edge);
                lightCell(grid, x - dx, y - dy, edge);
            }
        }

        this.drawLeaves(grid, gust, ripple);
        this.context.putImageData(grid.image, 0, 0);
    }

    drawLeaves(grid, gust, ripple) {
        for (const spawn of this.leafSpawns) {
            if (!this.leafOrigins.length || this.time < spawn.nextTime) continue;

            const origin = this.leafOrigins[Math.floor(Math.random() * this.leafOrigins.length)];
            this.leaves.push({
                ...bendPoint(origin, gust, ripple),
                born: this.time,
                singlePixel: spawn.singlePixel,
                duration: 3.2 + Math.random() * 1.4,
                speed: 18 + Math.random() * 8,
                drift: (Math.random() - .5) * 12,
                flutter: 4 + Math.random() * 5,
                color: Math.random() < .25 ? 5 : 4,
            });
            spawn.nextTime = this.time + spawn.minInterval + Math.random() * .34;
        }

        this.leaves = this.leaves.filter(leaf => this.time - leaf.born < leaf.duration);
        for (const leaf of this.leaves) {
            const age = this.time - leaf.born;
            const x = leaf.x + leaf.drift * age + leaf.flutter * Math.sin(age * 3);
            const y = leaf.y + leaf.speed * age + 1.5 * age ** 2;
            const color = age > leaf.duration - .7 ? leaf.color - 1 : leaf.color;
            lightCell(grid, x, y, false, color);
            if (!leaf.singlePixel) {
                const side = leaf.drift < 0 ? -PIXEL : PIXEL;
                lightCell(grid, x + side, y, false, Math.min(color, 4));
                lightCell(grid, x, y + PIXEL, false, color - 1);
            }
        }
    }

    sync() {
        const active = !this.paused && !this.reducedMotion.matches;
        document.documentElement.toggleAttribute('data-ambient-paused', !active);
        if (this.context) this.refreshPalette();
        if (active && !document.hidden && this.context) {
            if (this.frame === null) {
                this.lastFrame = performance.now();
                this.frame = requestAnimationFrame(this.tick);
            }
        } else if (this.frame !== null) {
            cancelAnimationFrame(this.frame);
            this.frame = null;
        }

        for (const button of document.querySelectorAll('[data-ambient-toggle]')) {
            button.hidden = this.reducedMotion.matches;
            button.setAttribute('aria-pressed', String(active));
        }
    }
}
