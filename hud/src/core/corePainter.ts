import type { Rgb } from "../palette";
import { glow, lighten, mix, rgba, TAU, WHITE } from "./color";
import { CoreArt, CoreColors, drawCoreArt, LayerName, lineRules, polar, VIEW } from "./coreArt";

export interface Gauge {
  value: number; // 0..1
  shown: number; // 0 = unknown, 1 = known
}

export interface CoreFrame {
  /** The colors fade from one set to the next; `fade` runs from 0 to 1. */
  from: CoreColors;
  to: CoreColors;
  fade: number;
  power: number; // Dimmed while Jarvis is offline
  audio: number;
  time: number; // Runs faster while Jarvis is busy
  clock: number; // Always runs at the same speed
  gauges: Gauge[];
}

const DEG = Math.PI / 180;
const RING = 158;
const GAUGE_SWEEP = 116;
const BACKING: Rgb = [2, 4, 8];

const colorKey = ({ main, second }: CoreColors) => `${main}|${second}`;

/** Returns the function that draws one frame. It keeps the still layers of the colors in use. */
export function createCorePainter(ctx: CanvasRenderingContext2D) {
  const artwork = new Map<string, CoreArt>();
  let artSize = "";

  return (frame: CoreFrame, sizePx: number, onDarkPage: boolean) => {
    const { from, to, fade, power, audio, time, clock, gauges } = frame;
    const pixels = ctx.canvas.width;
    const scale = pixels / VIEW;
    const rules = lineRules(sizePx);
    const calm = Math.min(1, 0.62 + sizePx / 1500); // The same light on fewer pixels looks brighter

    if (artSize !== `${pixels}|${sizePx}`) {
      artSize = `${pixels}|${sizePx}`;
      artwork.clear();
    }
    const artFor = (colors: CoreColors) => {
      const key = colorKey(colors);
      let art = artwork.get(key);
      if (!art) {
        // Going from standby to listening and back is common, so keep one spare set
        if (artwork.size > 2) artwork.delete(artwork.keys().next().value!);
        art = drawCoreArt(colors, sizePx, scale);
        artwork.set(key, art);
      }
      return art;
    };
    const blends: Array<[CoreArt, number]> =
      fade < 1 ? [[artFor(from), 1 - fade], [artFor(to), fade]] : [[artFor(to), 1]];
    const main = mix(from.main, to.main, fade);
    const second = mix(from.second, to.second, fade);

    const toUnits = () => ctx.setTransform(scale, 0, 0, scale, pixels / 2, pixels / 2);
    const put = (name: LayerName, degrees: number, alpha: number) => {
      toUnits();
      ctx.rotate(degrees * DEG);
      for (const [art, share] of blends) {
        const layer = art[name];
        if (!layer) continue;
        ctx.globalAlpha = Math.min(1, alpha * calm) * share * power;
        ctx.drawImage(layer.image, -layer.reach, -layer.reach, layer.reach * 2, layer.reach * 2);
      }
      toUnits();
      ctx.globalAlpha = power;
    };
    const circle = (radius: number) => {
      ctx.beginPath();
      ctx.arc(0, 0, radius, 0, TAU);
    };

    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.globalCompositeOperation = "source-over";
    ctx.globalAlpha = 1;
    ctx.clearRect(0, 0, pixels, pixels);
    toUnits();

    // A dark disc, so the core can be seen on bright wallpaper
    if (onDarkPage) {
      ctx.fillStyle = rgba(BACKING, 0.72);
      circle(200);
    } else {
      const disc = ctx.createRadialGradient(0, 0, 200, 0, 0, 368);
      disc.addColorStop(0, rgba(BACKING, 0.97));
      disc.addColorStop(0.75, rgba(BACKING, 0.9));
      disc.addColorStop(1, rgba(BACKING, 0));
      ctx.fillStyle = disc;
      circle(368);
    }
    ctx.fill();

    ctx.globalCompositeOperation = "lighter";
    put("haze", 0, 0.9 + audio * 0.3);
    put("outer", 4 * Math.sin(time * 0.35), 0.8 + audio * 0.2);
    put("data", 0, 0.75 + 0.25 * Math.abs(Math.sin(clock * 1.3)));
    put("arcs", -7 * Math.sin(time * 0.5 + 0.4), 1);
    put("glass", 3 * Math.sin(time * 0.3), 1);
    put("band", 0, 0.9);
    put("dial", time * 7, 0.8);
    put("spokes", 0, 0.82);

    // Bright dashed ring in three parts for CPU, RAM and VRAM: full strength up to the value
    const warmEdge = lighten(second, 0.72);
    const coolEdge = lighten(main, 0.85);
    const edge = ctx.createConicGradient(0, 0, 0);
    const stops: Array<[number, Rgb]> = [
      [0, warmEdge],
      [100, lighten(second, 0.62)],
      [145, lighten(second, 0.62)],
      [175, coolEdge],
      [270, coolEdge],
      [300, warmEdge],
      [360, warmEdge],
    ];
    stops.forEach(([degrees, color]) => edge.addColorStop(degrees / 360, rgba(color, 1)));
    ctx.strokeStyle = edge;
    ctx.globalAlpha = 0.13 * power;
    ctx.lineWidth = 9;
    circle(RING - 1);
    ctx.stroke();
    ctx.setLineDash([16, 3.2, 6, 3.2, 6, 3.2]);
    const dashes = (start: number, end: number, alpha: number, width: number) => {
      if (end - start < 0.2) return;
      ctx.lineDashOffset = -start * DEG * RING - time * 5;
      ctx.globalAlpha = alpha * power;
      ctx.lineWidth = width * Math.sqrt(rules.boost);
      ctx.beginPath();
      ctx.arc(0, 0, RING, start * DEG, end * DEG);
      ctx.stroke();
    };
    gauges.forEach((gauge, i) => {
      const start = -88 + i * 120;
      const value = start + GAUGE_SWEEP * gauge.value * gauge.shown;
      dashes(start, value, 1, 2.9);
      dashes(value, start + GAUGE_SWEEP, 0.45, 1.8);
    });
    ctx.setLineDash([]);

    // The black ring around the eye
    ctx.globalCompositeOperation = "source-over";
    ctx.globalAlpha = 1;
    ctx.strokeStyle = "rgba(1, 3, 6, 0.95)";
    ctx.lineWidth = 10;
    circle(80);
    ctx.stroke();
    ctx.fillStyle = "rgba(2, 5, 10, 0.8)";
    circle(77);
    ctx.fill();
    ctx.globalCompositeOperation = "lighter";
    put("eye", 0, 0.72 + audio * 0.4);
    put("iris", -time * 11, 1);

    // The rim of the eye is a plain circle in silence and ripples with the sound level
    const rim = (radius: number, shift: number, width: number, color: string) => {
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      if (audio < 0.02) {
        circle(radius);
      } else {
        ctx.beginPath();
        for (let i = 0; i < 120; i++) {
          const angle = (i / 120) * TAU;
          const wave = Math.sin(angle * 6 + clock * 5 + shift) * 0.6 + Math.sin(angle * 10 - clock * 6) * 0.4;
          const r = radius + audio * 11 * wave;
          ctx.lineTo(Math.cos(angle) * r, Math.sin(angle) * r);
        }
        ctx.closePath();
      }
      ctx.stroke();
    };
    rim(74, 0, 9, rgba(main, 0.14));
    rim(74, 0, 4.5, rgba(main, 0.3));
    rim(74, 0, 1.7 * rules.boost, rgba(lighten(main, 0.62), 0.95));
    if (audio > 0.02) rim(98, 1.5, 1.6 * rules.boost, rgba(lighten(main, 0.4), Math.min(1, audio * 0.8)));

    // Pupil
    glow(ctx, 0, 0, 26 + audio * 40, main, Math.min(1, 0.5 + audio * 0.4));
    ctx.strokeStyle = rgba(lighten(main, 0.3), 0.95);
    ctx.lineWidth = 2.6 * rules.boost;
    circle(11);
    ctx.stroke();
    glow(ctx, -4, -9, 9 + audio * 14, lighten(second, 0.7), 1);
    glow(ctx, -4, -9, 4, WHITE, 1);

    // Flares on the bright ring: a wide colored glow, a white heart and a thin streak along the ring
    const flare = (degrees: number, radius: number, size: number, color: Rgb, alpha = 1) => {
      ctx.save();
      ctx.translate(...polar(radius, degrees));
      glow(ctx, 0, 0, size * 4, color, 0.72 * alpha);
      glow(ctx, 0, 0, size * 1.7, lighten(color, 0.12), 0.9 * alpha);
      ctx.rotate(degrees * DEG + Math.PI / 2);
      ctx.scale(1.5, 0.85);
      glow(ctx, 0, 0, size * 0.9, WHITE, alpha);
      glow(ctx, 0, 0, size * 0.5, WHITE, alpha);
      ctx.scale(1.9, 0.2);
      glow(ctx, 0, 0, size * 2, lighten(color, 0.6), 0.8 * alpha);
      ctx.restore();
    };
    const drift = Math.sin(time * 0.4) * 3;
    const pulse = 0.92 + 0.08 * Math.sin(clock * 2.1) + audio * 0.35;
    glow(ctx, ...polar(172, 209 + drift), 110, main, 0.3);
    flare(211 + drift, 159, 23 * pulse, main);
    flare(88 - drift, 151, 21 * pulse, main);
    flare(159 + drift, 157, 10, lighten(main, 0.2), 0.95);
    flare(17, 87, 8 * pulse, lighten(main, 0.25), 0.9);
    flare(48 - drift, 156, 15 * pulse, lighten(second, 0.35), 0.95);
    flare(-55 + drift, 160, 13, lighten(second, 0.4), 0.85);
    flare(-7, 139, 7, lighten(second, 0.8), 0.8);
  };
}
