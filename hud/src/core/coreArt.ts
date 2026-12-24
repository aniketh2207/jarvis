import type { Rgb } from "../palette";
import { darken, glow, lighten, mix, noise, rgba, TAU, WHITE } from "./color";

/**
 * The still parts of the core. They hold too much detail to draw every frame, so each layer is drawn
 * once per size and color, with its glow, and the painter only turns and blends the layers.
 *
 * Distances are in units of a 740-unit square with the centre at 0,0. Angles are in degrees, clockwise
 * from the right.
 */
export const VIEW = 740;

export interface CoreColors {
  main: Rgb;
  second: Rgb;
}

type Point = [number, number];
type Arc = [radius: number, from: number, to: number, width: number, color: Rgb, alpha: number, fade?: number];

const DEG = Math.PI / 180;
export const polar = (radius: number, degrees: number): Point => [
  Math.cos(degrees * DEG) * radius,
  Math.sin(degrees * DEG) * radius,
];

export interface Layer {
  image: HTMLCanvasElement;
  reach: number; // Half its width, in units
}

export type LayerName =
  | "haze"
  | "outer"
  | "data"
  | "arcs"
  | "glass"
  | "band"
  | "dial"
  | "spokes"
  | "eye"
  | "iris";

export type CoreArt = Partial<Record<LayerName, Layer>>;

/** How lines are kept visible, without adding light, when the core is small. */
export function lineRules(sizePx: number) {
  const thinnest = (0.62 * VIEW) / sizePx;
  const width = (w: number) => Math.max(w, Math.min(thinnest, w * 2.4));
  return {
    width,
    /** A line that had to be thickened is dimmed in return. */
    dim: (w: number) => Math.pow(w / width(w), 0.75),
    boost: Math.max(1, Math.min(1.7, 300 / sizePx)),
  };
}

function createPen(ctx: CanvasRenderingContext2D, sizePx: number) {
  const rules = lineRules(sizePx);
  const tickStep = sizePx < 170 ? 3 : sizePx < 330 ? 2 : 1; // Fine combs turn into solid bars when small

  const line = (points: Point[], width: number, color: Rgb, alpha: number) => {
    ctx.strokeStyle = rgba(color, alpha * rules.dim(width));
    ctx.lineWidth = rules.width(width);
    ctx.beginPath();
    points.forEach(([x, y]) => ctx.lineTo(x, y));
    ctx.stroke();
  };

  /** `fade` is the share of the arc that melts away at each end, 0 to 0.5. */
  const arc = (...[radius, from, to, width, color, alpha, fade = 0]: Arc) => {
    const strength = alpha * rules.dim(width);
    ctx.lineWidth = rules.width(width);
    const steps = fade ? Math.max(10, Math.round((to - from) / 2)) : 1;
    for (let i = 0; i < steps; i++) {
      const k = (i + 0.5) / steps;
      const edge = fade ? Math.min(1, k / fade, (1 - k) / fade) : 1;
      ctx.strokeStyle = rgba(color, strength * edge * edge);
      ctx.beginPath();
      const start = (from + ((to - from) * i) / steps) * DEG;
      const end = (from + ((to - from) * (i + 1)) / steps) * DEG;
      ctx.arc(0, 0, radius, start, end + (fade ? 0.002 : 0)); // The overlap hides the seams
      ctx.stroke();
    }
  };

  const dot = (x: number, y: number, radius: number, color: Rgb, alpha = 1) => {
    ctx.fillStyle = rgba(color, alpha);
    ctx.beginPath();
    ctx.arc(x, y, radius * Math.sqrt(rules.boost), 0, TAU);
    ctx.fill();
  };

  return {
    line,
    arc,
    dot,
    glow: (x: number, y: number, radius: number, color: Rgb, alpha: number) =>
      glow(ctx, x, y, radius, color, alpha),
    /** A small light at the end of a line. */
    spark: (x: number, y: number, radius: number, color: Rgb) => {
      glow(ctx, x, y, radius * 1.1, color, 0.7);
      glow(ctx, x, y, radius * 0.27, lighten(color, 0.4), 0.95);
    },
    circle: (x: number, y: number, radius: number, width: number, color: Rgb, alpha: number) => {
      ctx.strokeStyle = rgba(color, alpha * rules.dim(width));
      ctx.lineWidth = rules.width(width);
      ctx.beginPath();
      ctx.arc(x, y, radius, 0, TAU);
      ctx.stroke();
    },
    ticks: (
      radius: number,
      from: number,
      to: number,
      count: number,
      length: number,
      width: number,
      color: Rgb,
      alpha: number | ((index: number) => number),
    ) => {
      for (let i = 0; i < count; i += tickStep) {
        const angle = from + ((to - from) * i) / (count - 1);
        const strength = typeof alpha === "function" ? alpha(i) : alpha;
        line([polar(radius, angle), polar(radius + length, angle)], width, color, strength);
      }
    },
    /** A rectangle facing the centre. */
    block: (radius: number, angle: number, width: number, height: number, color: Rgb, alpha: number) => {
      ctx.save();
      ctx.rotate(angle * DEG + Math.PI / 2);
      ctx.fillStyle = rgba(color, alpha);
      ctx.fillRect(-width / 2, -radius - height / 2, width, height);
      ctx.restore();
    },
    /** A blade of light: widest in the middle, gone at both ends. */
    crescent: (radius: number, from: number, to: number, out: number, inward: number, color: Rgb, alpha: number) => {
      const steps = 40;
      const at = (i: number, reach: number) =>
        polar(radius + reach * Math.pow(Math.sin((i / steps) * Math.PI), 1.3), from + ((to - from) * i) / steps);
      ctx.beginPath();
      for (let i = 0; i <= steps; i++) ctx.lineTo(...at(i, out));
      for (let i = steps; i >= 0; i--) ctx.lineTo(...at(i, -inward));
      ctx.closePath();
      ctx.fillStyle = rgba(color, alpha);
      ctx.fill();
    },
    /** Rows of tiny marks that look like readouts from afar. They are decoration, not words. */
    readout: (x: number, y: number, width: number, rows: number, gap: number, color: Rgb, alpha: number, seed: number) => {
      for (let row = 0; row < rows; row++) {
        const end = x + width * (0.45 + 0.55 * noise(seed + row * 3.1));
        let at = x;
        for (let i = 1; at < end; i++) {
          const mark = 0.9 + noise(seed + row * 17 + i - 1) * 2.55;
          ctx.fillStyle = rgba(color, alpha * (0.5 + noise(seed + row + i) * 0.5));
          ctx.fillRect(at, y + row * gap + (i % 3) * 0.35, mark, 1.5 + noise(seed + i * 3) * 0.7);
          at += mark + (noise(seed + i * 5 + row) > 0.85 ? 4 : 0.7);
        }
      }
    },
    barcode: (x: number, y: number, width: number, height: number, color: Rgb, alpha: number, seed: number) => {
      ctx.fillStyle = rgba(color, alpha);
      let at = x;
      for (let i = 0; at < x + width; i++) {
        const bar = 0.7 + noise(seed + i) * 1.2;
        ctx.fillRect(at, y, bar, height * (0.6 + noise(seed + i * 2) * 0.4));
        at += bar + 1.5;
      }
    },
  };
}

type Pen = ReturnType<typeof createPen>;

const TRACES: Point[][] = [
  [[-108, -301], [-84, -239]], [[-93, -321], [-70, -244]], [[-20, -323], [-30, -310], [-23, -252]],
  [[31, -320], [40, -309], [33, -252]], [[130, -310], [118, -301], [105, -260]],
  [[150, -305], [114, -227]], [[-126, -270], [-104, -224]], [[220, -259], [175, -206]],
  [[-222, -258], [-178, -206]], [[242, -190], [204, -152]], [[-302, -145], [-289, -153], [-241, -153]],
  [[-306, -120], [-248, -98]], [[205, -108], [246, -125]], [[192, -80], [247, -104]],
  [[249, -33], [333, -43]], [[208, -20], [333, -20]], [[197, 1], [330, 1]], [[240, 23], [333, 23]],
  [[255, 38], [329, 44]], [[250, 76], [322, 91]], [[-327, 1], [-194, 1]], [[-331, 17], [-205, 17]],
  [[-316, 10], [-303, 21], [-250, 21]], [[-311, -24], [-262, -24], [-262, 24]], [[-240, 82], [-298, 102]],
  [[-196, 137], [-234, 190]], [[-178, 221], [-132, 252]], [[-51, 220], [-63, 283]], [[24, 257], [31, 318]],
  [[58, 236], [76, 314]], [[109, 224], [136, 282]], [[102, 204], [128, 232], [153, 290]],
  [[146, 144], [229, 231], [252, 246]], [[196, 106], [262, 158]], [[86, -207], [58, -150]],
  [[108, -202], [160, -202], [128, -160]], [[138, -202], [190, -132]],
];

const SPARKS: Array<[x: number, y: number, radius: number]> = [
  [81, -239, 20], [85, -207, 24], [138, -202, 13], [164, -211, 16], [139, -230, 14], [270, -14, 16],
  [246, -125, 18], [162, -152, 20], [-178, 221, 24], [-63, 283, 22], [102, 204, 11], [146, 144, 10],
  [252, 246, 18], [229, 231, 26], [322, 91, 17], [-108, -301, 8], [150, -305, 7], [333, -43, 9],
  [333, -20, 9], [333, 23, 9], [-302, -145, 11], [-189, -31, 20], [-248, 82, 14], [13, -303, 8],
  [-53, -263, 11], [280, 12, 12],
];

const DOTS: Array<[x: number, y: number, radius: number]> = [
  [42, -188, 2.6], [196, -183, 2], [203, -175, 2], [252, -181, 2.6], [309, -40, 2.4], [-142, -250, 2.6],
  [-223, -258, 1.6], [57, 215, 2.8], [-97, 209, 2.6], [-268, -86, 2], [-270, -73, 2], [-222, 118, 1.6],
];

/** Cyan arcs between the bright ring and the outer lines: radius, from, to, width, strength. */
const ARCS: Array<[number, number, number, number, number]> = [
  [207, 231, 253, 3.4, 1], [205, 259, 270, 4, 1], [188, 227, 265, 3, 0.95], [206, 200, 230, 2.6, 0.95],
  [201, 196, 227, 2.2, 0.8], [190, 195, 224, 3, 0.9], [203, 161, 180, 5, 0.85], [187, 142, 179, 3.6, 0.95],
  [198, 92, 153, 3, 0.95], [183, 97, 133, 2.4, 0.8], [189, 54, 99, 3.4, 0.95], [205, 97, 124, 2.8, 0.9],
  [204, 8, 22, 3.2, 0.85], [205, 25, 40, 2.8, 0.8], [178, 274, 289, 5, 0.75], [171, 275, 290, 4, 0.6],
  [178, 60, 88, 1.6, 0.6],
];

/** Draws every still layer at `scale` pixels per unit. */
export function drawCoreArt({ main, second }: CoreColors, sizePx: number, scale: number): CoreArt {
  const some = sizePx >= 170; // Small details only blur below these sizes
  const all = sizePx >= 300;

  const rim: Rgb = [Math.round(second[0] * 0.94), Math.round(second[1] * 0.66), Math.round(second[2] * 0.95)];
  const deep = darken(second, 0.25);
  const hotMain = lighten(main, 0.55);
  const hotSecond = lighten(second, 0.6);
  const pale = lighten(second, 0.5);
  const grey = lighten(main, 0.72);
  const gold = lighten([second[0], Math.min(255, second[1] + 60), second[2]], 0.12);

  /** `blurs` are [size, strength] pairs added under the sharp drawing. */
  const layer = (
    reach: number,
    draw: (pen: Pen, ctx: CanvasRenderingContext2D) => void,
    blurs: Array<[number, number]> = [[2.5, 0.45], [9, 0.3]],
    detail = 1,
  ): Layer => {
    const pixels = Math.ceil(reach * 2 * scale * detail);
    const unit = pixels / (reach * 2);
    const blank = () => {
      const canvas = document.createElement("canvas");
      canvas.width = pixels;
      canvas.height = pixels;
      const ctx = canvas.getContext("2d")!;
      ctx.globalCompositeOperation = "lighter";
      return { canvas, ctx };
    };
    const sharp = blank();
    sharp.ctx.setTransform(unit, 0, 0, unit, pixels / 2, pixels / 2);
    draw(createPen(sharp.ctx, sizePx), sharp.ctx);
    if (reach >= VIEW / 2) {
      // Melt away at the rim, so no straight edge shows
      const fade = sharp.ctx.createRadialGradient(0, 0, 325, 0, 0, 369);
      fade.addColorStop(0, "#000");
      fade.addColorStop(1, "transparent");
      sharp.ctx.globalCompositeOperation = "destination-in";
      sharp.ctx.fillStyle = fade;
      sharp.ctx.fillRect(-reach, -reach, reach * 2, reach * 2);
    }
    if (blurs.length === 0) return { image: sharp.canvas, reach };
    const glowing = blank();
    for (const [blur, strength] of blurs) {
      glowing.ctx.filter = `blur(${blur * unit}px)`;
      glowing.ctx.globalAlpha = strength;
      glowing.ctx.drawImage(sharp.canvas, 0, 0);
    }
    glowing.ctx.filter = "none";
    glowing.ctx.globalAlpha = 1;
    glowing.ctx.drawImage(sharp.canvas, 0, 0);
    return { image: glowing.canvas, reach };
  };

  const art: CoreArt = {};

  // Only soft light, so a quarter of the pixels is plenty
  art.haze = layer(
    370,
    (pen) => {
      pen.glow(-165, -100, 260, main, 0.42);
      pen.glow(-140, -70, 130, main, 0.3);
      pen.glow(-150, 70, 170, main, 0.16);
      pen.glow(0, 170, 100, main, 0.3);
      pen.glow(165, -105, 270, second, 0.62);
      pen.glow(160, -90, 130, second, 0.35);
      pen.glow(105, 110, 90, second, 0.3);
      pen.glow(140, -70, 70, gold, 0.3);
      pen.glow(215, 0, 190, rim, 0.36);
      pen.glow(-60, 235, 150, rim, 0.12);
      pen.glow(40, 280, 140, rim, 0.12);
    },
    [],
    0.25,
  );

  art.outer = layer(370, (pen, ctx) => {
    const orbits: Arc[] = [
      [304, 246, 273, 1.3, deep, 0.9],
      [267, 259, 283, 1.7, rim, 0.95],
      [251, 263, 302, 1.6, rim, 0.9],
      [262, 199, 259, 1.5, pale, 0.85],
      [252, 189, 221, 1.2, rim, 0.8],
      [232, 196, 302, 1.1, grey, 0.4],
      [220, 262, 330, 1.2, pale, 0.55],
      [240, 285, 322, 1, grey, 0.6],
      [268, 303, 318, 1.6, rim, 0.95],
      [262, 319, 369, 1.3, pale, 0.75],
      [276, 332, 372, 1.1, pale, 0.6],
      [309, 340, 368, 1.2, grey, 0.75],
      [246, 346, 384, 1, rim, 0.5],
      [254, 41, 137, 2, lighten(rim, 0.35), 0.9],
      [299, 99, 131, 1.6, pale, 0.85],
      [300, 38, 69, 1.4, pale, 0.75],
      [230, 62, 100, 1.2, rim, 0.75],
      [238, 100, 158, 0.9, grey, 0.4],
      [276, 67, 89, 1.2, deep, 0.9],
      [282, 128, 172, 1, rim, 0.55],
      [236, 14, 40, 0.9, rim, 0.45],
      [322, 200, 226, 0.8, grey, 0.3],
    ];
    orbits.forEach(([radius, from, to, width, color, alpha]) =>
      pen.arc(radius, from, to, width, color, alpha, 0.12),
    );

    for (const [radius, angle] of [[279, 268.5], [279, 273.5], [281, 278.2], [280, 283.7]]) {
      pen.block(radius, angle, 9, 9, rim, 1);
      pen.block(radius - 7, angle, 9, 1.6, rim, 0.9);
    }
    for (const [radius, angle, size] of [
      [277, 243.5, 9],
      [263, 242.5, 8],
      [247, 241.5, 6],
      [279, 236.8, 6],
      [276, 231.8, 7],
      [259, 231.2, 6],
      [246, 230.4, 5],
    ]) {
      pen.block(radius, angle, size, size + 2, lighten(rim, 0.12), 0.95);
    }
    pen.block(279, 291, 14, 2, pale, 0.9);
    pen.block(275, 291, 14, 2, rim, 0.9);

    pen.ticks(317, 183, 195, 15, 11, 2, lighten(rim, 0.25), 0.95);
    pen.ticks(220, 345.5, 356, 9, 17, 1.8, lighten(rim, 0.3), 1);
    pen.ticks(321, 66.5, 86, 20, 10, 2.1, rim, 0.95);
    pen.ticks(321, 41, 61, 20, 10, 2, rim, 0.9);
    pen.ticks(312, 106, 114, 7, 5, 2, rim, 0.85);
    pen.ticks(286, 97, 112, 9, 6, 1.6, pale, 0.6);

    TRACES.forEach((points, i) => {
      if (i % 4 === 3) pen.line(points, 0.9, grey, 0.38);
      else pen.line(points, 0.9, i % 3 ? lighten(rim, 0.35) : pale, 0.5);
    });

    for (const [x, y, radius] of [[-120, -280, 7], [5, 273, 10], [109, 254, 10]]) {
      pen.glow(x, y, radius * 2.4, deep, 0.5);
      pen.circle(x, y, radius, 1.3, rim, 0.95);
    }
    pen.glow(-168, -247, 20, main, 0.4);
    pen.circle(-168, -247, 9, 2, main, 0.6);
    pen.dot(-168, -247, 2.5, hotMain);

    SPARKS.forEach(([x, y, radius], i) => pen.spark(x, y, radius, i % 3 ? rim : second));
    DOTS.forEach(([x, y, radius]) => {
      pen.dot(x, y, radius, WHITE, 0.95);
      pen.glow(x, y, radius * 4, hotSecond, 0.5);
    });

    // Hot spots, mostly behind the ladders
    pen.glow(-269, 0, 48, rim, 0.75);
    for (let i = -4; i < 6; i++) pen.line([[-281, i * 3.4], [-262, i * 3.4]], 1, hotSecond, 0.6);
    pen.glow(228, -45, 34, rim, 0.9);
    pen.glow(-312, -52, 30, rim, 0.55);
    pen.glow(75, 325, 60, deep, 0.35);
    pen.glow(245, 215, 50, deep, 0.35);

    if (some) {
      ctx.fillStyle = rgba(rim, 0.95);
      for (const [x, y] of [[262, -202], [262, -185], [262, -170], [253, -194], [271, -194], [273, -181]]) {
        ctx.fillRect(x - 3, y - 1.5, 6, 3.4);
      }
    }
  });

  if (some) {
    art.data = layer(
      300,
      (pen) => {
        [-241, -229, -219, 201, 211, 220].forEach((y, i) =>
          pen.barcode(-9, y, 31, 6, lighten(second, 0.7), 0.75, (i + 1) * 13),
        );
        if (!all) return;
        pen.readout(-238, -148, 60, 28, 6.4, lighten(main, 0.3), 0.5, 3);
        pen.readout(-152, -200, 60, 3, 7.6, lighten(main, 0.5), 0.6, 41);
        pen.readout(-172, -152, 32, 4, 6.4, grey, 0.75, 57);
        for (let i = 0; i < 4; i++) pen.dot(-181, -151 + i * 6.4, 1.5, WHITE, 0.9);
        pen.readout(234, -141, 56, 8, 8.6, hotSecond, 0.55, 71);
        pen.readout(209, -22, 60, 3, 5.6, hotSecond, 0.7, 83);
        pen.readout(209, 6, 50, 7, 5.4, pale, 0.6, 97);
        pen.readout(156, -156, 40, 4, 4, hotSecond, 0.8, 113);
        pen.readout(210, 118, 40, 3, 6, second, 0.5, 139);
        pen.readout(-70, 203, 58, 3, 7, grey, 0.35, 127);
        pen.readout(-110, 196, 26, 5, 5, grey, 0.25, 131);
      },
      [[2, 0.5]],
    );
  }

  art.arcs = layer(
    225,
    (pen, ctx) => {
      pen.arc(199, 0, 360, 1.1, grey, 0.55);
      pen.arc(167, 185, 350, 1.2, grey, 0.75, 0.1);
      pen.arc(193, 300, 420, 1, hotSecond, 0.35, 0.2);
      for (const [radius, from, to, width, alpha] of ARCS) {
        pen.arc(radius, from, to, width * 2, main, alpha * 0.22, 0.25);
        pen.arc(radius, from, to, width * 0.72, lighten(main, 0.12), alpha * 0.9, 0.22);
      }
      ctx.setLineDash([7, 5]);
      pen.arc(176, 62, 90, 1.4, WHITE, 0.7);
      ctx.setLineDash([]);
      pen.line([polar(163, 92), polar(196, 92)], 1, grey, 0.5);
      pen.line([polar(160, 270), polar(192, 270)], 1.2, WHITE, 0.6);
    },
    [[2.5, 0.5], [9, 0.4]],
  );

  art.glass = layer(
    250,
    (pen) => {
      const blades: Arc[] = [
        [184, 300, 360, 26, second, 0.17, 0.5],
        [184, 306, 354, 15, lighten(second, 0.3), 0.2, 0.45],
        [186, 311, 349, 8, lighten(second, 0.6), 0.4, 0.4],
        [189, 313, 347, 2.4, lighten(second, 0.85), 0.85, 0.35],
        [181, 315, 344, 1.4, lighten(second, 0.7), 0.6, 0.3],
        [207, 316, 344, 6.5, lighten(second, 0.45), 0.42, 0.4],
        [208.5, 318, 342, 2.2, lighten(second, 0.85), 0.85, 0.35],
        [196, 340, 358, 3.4, lighten(second, 0.7), 0.7, 0.4],
      ];
      blades.forEach((blade) => pen.arc(...blade));
      pen.glow(...polar(186, 330), 60, second, 0.45);
      pen.line([[62, -152], [71, -179], [120, -151], [106, -124]], 2.2, lighten(second, 0.6), 0.8);
      pen.line([[78, -168], [104, -152]], 4.5, lighten(second, 0.75), 0.4);
      pen.line([[74, -160], [98, -146]], 3, lighten(second, 0.75), 0.35);
      pen.crescent(196, 196, 236, 5, 9, main, 0.3);
      pen.crescent(192, 100, 172, 5, 8, main, 0.26);
      pen.arc(172, 95, 178, 13, main, 0.07, 0.3);
    },
    [[3, 0.5], [12, 0.45]],
  );

  art.band = layer(
    175,
    (pen, ctx) => {
      const sweep = ctx.createConicGradient(0, 0, 0);
      const stops: Array<[degrees: number, color: Rgb, alpha: number]> = [
        [0, second, 0.62],
        [30, second, 0.55],
        [48, lighten(second, 0.25), 0.8],
        [62, darken(lighten(second, 0.3), 0.3), 0.55],
        [100, darken(lighten(second, 0.35), 0.35), 0.5],
        [140, darken(lighten(second, 0.4), 0.5), 0.45],
        [165, darken(mix(lighten(main, 0.3), second, 0.4), 0.4), 0.5],
        [195, lighten(main, 0.35), 0.45],
        [212, main, 0.9],
        [225, darken(lighten(main, 0.5), 0.45), 0.5],
        [265, darken(lighten(main, 0.6), 0.45), 0.5],
        [290, darken(lighten(second, 0.2), 0.15), 0.6],
        [312, second, 0.75],
        [335, gold, 1],
        [348, second, 0.85],
        [360, second, 0.62],
      ];
      stops.forEach(([degrees, color, alpha]) => sweep.addColorStop(degrees / 360, rgba(color, alpha)));
      ctx.strokeStyle = sweep;
      for (const [width, alpha] of [[17, 0.42], [11, 0.3], [5, 0.25]]) {
        ctx.globalAlpha = alpha;
        ctx.lineWidth = width;
        ctx.beginPath();
        ctx.arc(0, 0, 157 - width / 2, 0, TAU);
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
      pen.ticks(142, 0, 345, 24, 14, 1.2, WHITE, 0.42);
      pen.arc(140, 0, 360, 1.2, lighten(main, 0.4), 0.6);
      pen.arc(137, 0, 360, 0.9, main, 0.55);
    },
    [[7, 0.45]],
  );

  art.dial = layer(
    140,
    (pen, ctx) => {
      pen.ticks(126, 0, 357.5, 144, 7, 0.9, lighten(main, 0.3), (i) => (i % 6 < 4 ? 0.5 : 0.15));
      ctx.setLineDash([1.4, 1.6]);
      for (const [from, to] of [[5, 82], [97, 165], [172, 255], [262, 352]]) {
        pen.arc(121, from, to, 2.6, WHITE, 0.72);
      }
      ctx.setLineDash([]);
      pen.arc(115, 0, 360, 0.9, main, 0.45);
      pen.arc(107, 200, 262, 1, hotMain, 0.6);
      pen.arc(107, 95, 128, 2.4, hotMain, 0.6, 0.2);
      pen.arc(109, 20, 70, 1, hotSecond, 0.6);
      pen.arc(111, 286, 330, 1.4, hotSecond, 0.8, 0.2);
      if (!some) return;
      for (let i = 0; i < 90; i++) {
        const [x, y] = polar(101 + noise(i) * 16, noise(i + 40) * 360);
        pen.dot(x, y, 0.4 + noise(i + 80), i % 7 ? grey : hotSecond, 0.35 + noise(i + 7) * 0.5);
      }
    },
    [[2.5, 0.7]],
  );

  art.spokes = layer(195, (pen, ctx) => {
    for (let i = 0; i < 12; i++) {
      const angle = i * 30;
      const warm = i === 10 || i === 11;
      pen.line([polar(86, angle), polar(i % 3 ? 134 : 141, angle)], 1.3, lighten(warm ? second : main, 0.25), 0.7);
      pen.glow(...polar(94, angle), i % 3 ? 15 : 24, main, 0.6);
      if (warm) pen.glow(...polar(116, angle), 18, second, 0.6);
      if (all && i % 3) {
        ctx.save();
        ctx.translate(...polar(110, angle + 1));
        ctx.rotate(angle * DEG);
        ctx.fillStyle = rgba(WHITE, 0.75);
        for (let k = 0; k < 7; k++) {
          ctx.fillRect(-9 + k * 2.6, -1 - noise(i * 9 + k) * 4, 1.6, 1 + noise(i * 5 + k) * 5);
        }
        ctx.restore();
      }
    }
    pen.glow(...polar(113, 292), 26, second, 0.6);
    pen.glow(...polar(114, 319), 20, second, 0.55);
    pen.line([[-14, -106], [14, -106], [9, -93], [-9, -93], [-14, -106]], 1.3, grey, 0.7);
    ctx.fillStyle = rgba(hotMain, 0.9);
    ctx.beginPath();
    ctx.moveTo(4, -190);
    ctx.lineTo(8, -180);
    ctx.lineTo(0, -180);
    ctx.fill();
  });

  art.eye = layer(135, (pen, ctx) => {
    const shade: Rgb = [Math.round(main[0] * 0.45), Math.round(main[1] * 0.78), Math.round(main[2] * 0.9)];
    // The glowing tube outside the black ring
    const tube = ctx.createRadialGradient(0, 0, 82, 0, 0, 112);
    tube.addColorStop(0, rgba(shade, 0));
    tube.addColorStop(0.08, rgba(shade, 0.85));
    tube.addColorStop(0.2, rgba(main, 0.62));
    tube.addColorStop(0.38, rgba(shade, 0.6));
    tube.addColorStop(0.6, rgba(shade, 0.24));
    tube.addColorStop(1, rgba(shade, 0));
    ctx.fillStyle = tube;
    ctx.beginPath();
    ctx.arc(0, 0, 112, 0, TAU);
    ctx.arc(0, 0, 82, 0, TAU, true);
    ctx.fill();
    pen.arc(84.5, 0, 360, 1, lighten(main, 0.3), 0.55);
    pen.arc(93, 0, 360, 0.8, lighten(main, 0.5), 0.35);
    pen.glow(...polar(95, 180), 34, main, 0.5);
    for (const angle of [205, 60, 120]) pen.glow(...polar(95, angle), 26, main, 0.4);

    // The lens inside it
    const lens = ctx.createRadialGradient(0, 0, 40, 0, 0, 75);
    lens.addColorStop(0, rgba(shade, 0));
    lens.addColorStop(0.5, rgba(shade, 0.14));
    lens.addColorStop(0.85, rgba(shade, 0.5));
    lens.addColorStop(1, rgba(shade, 0.75));
    ctx.fillStyle = lens;
    ctx.beginPath();
    ctx.arc(0, 0, 75, 0, TAU);
    ctx.fill();
    pen.glow(4, -38, 44, second, 0.3);
    pen.arc(65, 25, 155, 6, main, 0.3, 0.3);
    pen.arc(67, 62, 112, 3, lighten(main, 0.4), 0.4, 0.2);
    pen.line([[-46, -55], [-24, -44], [-31, -30]], 3.4, lighten(second, 0.3), 0.85);
    pen.line([[-64, -32], [-48, -25]], 5, lighten(second, 0.45), 0.7);
    pen.line([[-52, 6], [-52, 22]], 1.6, hotMain, 0.8);
    ctx.fillStyle = rgba(lighten(main, 0.15), 0.55);
    for (const wing of [[[-44, -28], [-13, -8], [-17, -4]], [[44, -23], [10, -8], [14, -4]]]) {
      ctx.beginPath();
      wing.forEach(([x, y]) => ctx.lineTo(x, y));
      ctx.fill();
    }
  });

  art.iris = layer(
    68,
    (pen, ctx) => {
      pen.arc(52, 0, 360, 0.9, main, 0.5);
      pen.arc(46, 200, 330, 1.3, hotMain, 0.6, 0.1);
      pen.arc(46, 20, 95, 2.6, main, 0.7, 0.2);
      pen.arc(38, 0, 360, 0.7, main, 0.4);
      ctx.setLineDash([1.5, 1.7]);
      pen.arc(32, 0, 360, 2.4, WHITE, 0.7);
      ctx.setLineDash([]);
      pen.arc(22, 0, 360, 1, main, 0.75);
      pen.ticks(56, 0, 354, 60, 4, 0.8, main, 0.55);
      pen.arc(60, 300, 350, 2, hotMain, 0.5, 0.2);
    },
    [[2.5, 0.8]],
  );

  return art;
}
