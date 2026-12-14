/**
 * SnapClass Landing — Interactive DotField Canvas (Pure Vanilla JS)
 * Inspired by React Bits DotField: staggered hex dot grid, smooth cursor lens
 * bulge/swirl, subtle idle wave motion, and light-canvas forest/lime glow.
 */
(function () {
  'use strict';

  const DEFAULT_OPTIONS = {
    spacing: 26,
    dotRadius: 1.5,
    cursorRadius: 170,
    bulgeStrength: 18,
    twistStrength: 0.16,
    waveAmplitude: 1.8,
    waveSpeed: 0.0012,
    holdMultiplier: 1.38,
    baseColor: [8, 41, 25],        // #082919 deep forest ink
    baseAlpha: 0.15,
    midColor: [11, 51, 32],        // #0B3320 forest green
    glowColor: [182, 224, 16],     // crisp lime tuned for light canvas readability
    haloColor: 'rgba(201, 242, 29, 0.10)'
  };

  class DotField {
    constructor(canvas, options = {}) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d', { alpha: true });
      this.opts = { ...DEFAULT_OPTIONS, ...options };

      this.width = 0;
      this.height = 0;
      this.dpr = 1;
      this.dots = [];
      this.rafId = null;
      this.isRunning = false;
      this.reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

      // Smoothed pointer state
      this.pointer = {
        targetX: -9999,
        targetY: -9999,
        x: -9999,
        y: -9999,
        strength: 0,
        targetStrength: 0,
        hold: 1,
        targetHold: 1
      };

      this._onResize = this._debounce(this.resize.bind(this), 80);
      this._onPointerMove = this._handlePointerMove.bind(this);
      this._onPointerLeave = this._handlePointerLeave.bind(this);
      this._onPointerDown = this._handlePointerDown.bind(this);
      this._onPointerUp = this._handlePointerUp.bind(this);
      this._onVisibilityChange = this._handleVisibilityChange.bind(this);
      this._renderFrame = this._renderFrame.bind(this);

      this._init();
    }

    _init() {
      if (!this.ctx) return;
      this.resize();
      this._bindEvents();

      if (this.reducedMotion) {
        this._drawStatic();
      } else {
        this.start();
      }
    }

    _bindEvents() {
      window.addEventListener('resize', this._onResize, { passive: true });
      window.addEventListener('pointermove', this._onPointerMove, { passive: true });
      window.addEventListener('pointerdown', this._onPointerDown, { passive: true });
      window.addEventListener('pointerup', this._onPointerUp, { passive: true });
      window.addEventListener('pointercancel', this._onPointerUp, { passive: true });
      window.addEventListener('blur', this._onPointerLeave);
      document.addEventListener('mouseleave', this._onPointerLeave);
      document.addEventListener('visibilitychange', this._onVisibilityChange);
    }

    _handlePointerMove(e) {
      this.pointer.targetX = e.clientX;
      this.pointer.targetY = e.clientY;
      if (this.pointer.x < -5000) {
        this.pointer.x = e.clientX;
        this.pointer.y = e.clientY;
      }
      this.pointer.targetStrength = 1;
    }

    _handlePointerLeave() {
      this.pointer.targetStrength = 0;
      this.pointer.targetHold = 1;
    }

    _handlePointerDown() {
      this.pointer.targetHold = this.opts.holdMultiplier;
    }

    _handlePointerUp() {
      this.pointer.targetHold = 1;
    }

    _handleVisibilityChange() {
      if (document.hidden) {
        this.stop();
      } else if (!this.reducedMotion) {
        this.start();
      }
    }

    resize() {
      this.dpr = Math.min(window.devicePixelRatio || 1, 2);
      this.width = window.innerWidth;
      this.height = window.innerHeight;

      this.canvas.width = Math.floor(this.width * this.dpr);
      this.canvas.height = Math.floor(this.height * this.dpr);
      this.canvas.style.width = this.width + 'px';
      this.canvas.style.height = this.height + 'px';

      this.ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
      this._buildHexGrid();

      if (this.reducedMotion) {
        this._drawStatic();
      }
    }

    _buildHexGrid() {
      const { spacing } = this.opts;
      const rowStep = spacing * 0.8660254; // sqrt(3)/2 for crisp hex lattice
      const cols = Math.ceil(this.width / spacing) + 3;
      const rows = Math.ceil(this.height / rowStep) + 3;

      this.dots = [];
      for (let r = -1; r < rows; r++) {
        const y = r * rowStep;
        const xOffset = (r % 2 === 0) ? 0 : spacing * 0.5;
        for (let c = -1; c < cols; c++) {
          const x = c * spacing + xOffset;
          this.dots.push({
            x,
            y,
            phase: (c * 0.35) + (r * 0.28)
          });
        }
      }
    }

    start() {
      if (this.isRunning) return;
      this.isRunning = true;
      this.rafId = window.requestAnimationFrame(this._renderFrame);
    }

    stop() {
      this.isRunning = false;
      if (this.rafId !== null) {
        window.cancelAnimationFrame(this.rafId);
        this.rafId = null;
      }
    }

    _drawStatic() {
      const { ctx, width, height, opts, dots } = this;
      ctx.clearRect(0, 0, width, height);
      const [r, g, b] = opts.baseColor;
      ctx.fillStyle = `rgba(${r}, ${g}, ${b}, ${opts.baseAlpha})`;
      ctx.beginPath();
      for (let i = 0; i < dots.length; i++) {
        const d = dots[i];
        ctx.moveTo(d.x + opts.dotRadius, d.y);
        ctx.arc(d.x, d.y, opts.dotRadius, 0, Math.PI * 2);
      }
      ctx.fill();
    }

    _renderFrame(now) {
      if (!this.isRunning) return;

      const { ctx, width, height, opts, dots, pointer } = this;

      // Smooth pointer interpolation
      pointer.x += (pointer.targetX - pointer.x) * 0.16;
      pointer.y += (pointer.targetY - pointer.y) * 0.16;
      pointer.strength += (pointer.targetStrength - pointer.strength) * 0.12;
      pointer.hold += (pointer.targetHold - pointer.hold) * 0.14;

      ctx.clearRect(0, 0, width, height);

      const activeStrength = pointer.strength;
      const lensRadius = opts.cursorRadius * pointer.hold;
      const lensRadiusSq = lensRadius * lensRadius;
      const time = now * opts.waveSpeed;

      // Soft radial glow halo behind cursor lens
      if (activeStrength > 0.02) {
        const halo = ctx.createRadialGradient(
          pointer.x, pointer.y, 0,
          pointer.x, pointer.y, lensRadius * 1.05
        );
        halo.addColorStop(0, `rgba(201, 242, 29, ${(0.12 * activeStrength).toFixed(3)})`);
        halo.addColorStop(0.55, `rgba(11, 51, 32, ${(0.04 * activeStrength).toFixed(3)})`);
        halo.addColorStop(1, 'rgba(201, 242, 29, 0)');
        ctx.fillStyle = halo;
        ctx.fillRect(
          pointer.x - lensRadius * 1.1,
          pointer.y - lensRadius * 1.1,
          lensRadius * 2.2,
          lensRadius * 2.2
        );
      }

      const [br, bg, bb] = opts.baseColor;
      const [mr, mg, mb] = opts.midColor;
      const [gr, gg, gb] = opts.glowColor;

      // Batch resting dots into a single path for minimal draw calls
      ctx.fillStyle = `rgba(${br}, ${bg}, ${bb}, ${opts.baseAlpha})`;
      ctx.beginPath();

      const activeDots = [];

      for (let i = 0; i < dots.length; i++) {
        const d = dots[i];
        const waveX = Math.sin(time + d.phase) * opts.waveAmplitude;
        const waveY = Math.cos(time * 0.85 + d.phase * 1.15) * opts.waveAmplitude;
        let px = d.x + waveX;
        let py = d.y + waveY;

        if (activeStrength > 0.01) {
          const dx = px - pointer.x;
          const dy = py - pointer.y;
          const distSq = dx * dx + dy * dy;

          if (distSq < lensRadiusSq) {
            const dist = Math.sqrt(distSq) || 0.001;
            const norm = 1 - dist / lensRadius;
            // Smooth cubic falloff inside cursor lens
            const falloff = norm * norm * (3 - 2 * norm) * activeStrength;

            // Radial bulge push + subtle tangential swirl
            const bulge = falloff * opts.bulgeStrength * pointer.hold;
            const angle = Math.atan2(dy, dx) + falloff * opts.twistStrength;
            const displacedDist = dist + bulge;

            px = pointer.x + Math.cos(angle) * displacedDist;
            py = pointer.y + Math.sin(angle) * displacedDist;

            const radius = opts.dotRadius + falloff * 2.15;
            activeDots.push({ x: px, y: py, r: radius, f: falloff });
            continue;
          }
        }

        ctx.moveTo(px + opts.dotRadius, py);
        ctx.arc(px, py, opts.dotRadius, 0, Math.PI * 2);
      }

      ctx.fill();

      // Draw lens-influenced dots with smooth forest -> lime glow gradient
      for (let i = 0; i < activeDots.length; i++) {
        const ad = activeDots[i];
        const t = ad.f;
        let r, g, b;
        if (t < 0.45) {
          const k = t / 0.45;
          r = Math.round(br + (mr - br) * k);
          g = Math.round(bg + (mg - bg) * k);
          b = Math.round(bb + (mb - bb) * k);
        } else {
          const k = (t - 0.45) / 0.55;
          r = Math.round(mr + (gr - mr) * k);
          g = Math.round(mg + (gg - mg) * k);
          b = Math.round(mb + (gb - mb) * k);
        }
        const alpha = opts.baseAlpha + t * 0.78;
        ctx.fillStyle = `rgba(${r}, ${g}, ${b}, ${alpha.toFixed(3)})`;
        ctx.beginPath();
        ctx.arc(ad.x, ad.y, ad.r, 0, Math.PI * 2);
        ctx.fill();
      }

      this.rafId = window.requestAnimationFrame(this._renderFrame);
    }

    _debounce(fn, wait) {
      let timer = null;
      return function (...args) {
        clearTimeout(timer);
        timer = setTimeout(() => fn.apply(this, args), wait);
      };
    }

    destroy() {
      this.stop();
      window.removeEventListener('resize', this._onResize);
      window.removeEventListener('pointermove', this._onPointerMove);
      window.removeEventListener('pointerdown', this._onPointerDown);
      window.removeEventListener('pointerup', this._onPointerUp);
      window.removeEventListener('pointercancel', this._onPointerUp);
      window.removeEventListener('blur', this._onPointerLeave);
      document.removeEventListener('mouseleave', this._onPointerLeave);
      document.removeEventListener('visibilitychange', this._onVisibilityChange);
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    const canvas = document.getElementById('dotfield-canvas');
    if (canvas) {
      window.SnapClassDotField = new DotField(canvas);
    }
  });
})();
