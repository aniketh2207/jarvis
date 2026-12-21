import { useEffect, useRef } from "react";

export type OrbState = "idle" | "listening" | "thinking" | "speaking" | "error";

interface SphereNode {
  bx: number;
  by: number;
  bz: number;
  radius: number;
  shell: number; // 0=nucleus, 1=mid, 2=outer
  phase: number;
  size: number;
}

interface DustParticle {
  radius: number;
  theta: number;
  phi: number;
  speed: number;
  tiltX: number;
  tiltZ: number;
  size: number;
}

interface Palette {
  coreRgb: string;
  midRgb: string;
  outerRgb: string;
  accentRgb: string;
}

interface ProjectedNode {
  x: number;
  y: number;
  rx: number;
  ry: number;
  rz: number;
  r: number;
  scale: number;
}

interface GlowSprites {
  core: HTMLCanvasElement;
  accent: HTMLCanvasElement;
}

const PALETTES: Record<OrbState, Palette> = {
  // Authentic Age of Ultron Golden-Amber J.A.R.V.I.S. matrix
  idle: {
    coreRgb: "255, 245, 210",
    midRgb: "255, 190, 48",
    outerRgb: "255, 120, 0",
    accentRgb: "255, 214, 102",
  },
  // Luminous White-Gold + subtle Cyan lock halo while listening
  listening: {
    coreRgb: "255, 252, 232",
    midRgb: "255, 210, 72",
    outerRgb: "56, 224, 255",
    accentRgb: "125, 243, 255",
  },
  // Intense Solar Amber-Gold synaptic computation
  thinking: {
    coreRgb: "255, 248, 220",
    midRgb: "255, 175, 24",
    outerRgb: "255, 98, 0",
    accentRgb: "255, 230, 128",
  },
  // Radiant Golden-White harmonic pulse during speech
  speaking: {
    coreRgb: "255, 255, 240",
    midRgb: "255, 206, 68",
    outerRgb: "255, 138, 18",
    accentRgb: "255, 238, 168",
  },
  // Ultron Crimson breach alert
  error: {
    coreRgb: "255, 220, 228",
    midRgb: "255, 64, 96",
    outerRgb: "215, 16, 48",
    accentRgb: "255, 130, 150",
  },
};

function createGlowSprite(
  centerRgba: string,
  innerRgba: string,
  midRgba: string,
  edgeRgba: string,
): HTMLCanvasElement {
  const size = 48;
  const c = document.createElement("canvas");
  c.width = size;
  c.height = size;
  const gctx = c.getContext("2d");
  if (!gctx) return c;
  const half = size * 0.5;
  const grad = gctx.createRadialGradient(half, half, 0, half, half, half);
  grad.addColorStop(0.0, centerRgba);
  grad.addColorStop(0.18, innerRgba);
  grad.addColorStop(0.46, midRgba);
  grad.addColorStop(1.0, edgeRgba);
  gctx.fillStyle = grad;
  gctx.beginPath();
  gctx.arc(half, half, half, 0, Math.PI * 2);
  gctx.fill();
  return c;
}

function buildPaletteSprites(): Record<OrbState, GlowSprites> {
  const out = {} as Record<OrbState, GlowSprites>;
  (Object.keys(PALETTES) as OrbState[]).forEach((key) => {
    const p = PALETTES[key];
    out[key] = {
      core: createGlowSprite(
        "rgba(255, 255, 255, 1)",
        `rgba(${p.coreRgb}, 0.86)`,
        `rgba(${p.midRgb}, 0.28)`,
        `rgba(${p.outerRgb}, 0)`,
      ),
      accent: createGlowSprite(
        `rgba(${p.coreRgb}, 0.96)`,
        `rgba(${p.accentRgb}, 0.68)`,
        `rgba(${p.midRgb}, 0.20)`,
        `rgba(${p.outerRgb}, 0)`,
      ),
    };
  });
  return out;
}

function buildFibonacciShell(count: number, radius: number, shell: number): SphereNode[] {
  const nodes: SphereNode[] = [];
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < count; i++) {
    const y = 1 - (i / Math.max(1, count - 1)) * 2;
    const r = Math.sqrt(Math.max(0, 1 - y * y));
    const theta = goldenAngle * i;
    nodes.push({
      bx: Math.cos(theta) * r * radius,
      by: y * radius,
      bz: Math.sin(theta) * r * radius,
      radius,
      shell,
      phase: (i * 1.618) % (Math.PI * 2),
      size: shell === 0 ? 0.92 : shell === 1 ? 0.78 : 0.62,
    });
  }
  return nodes;
}

function buildDust(count: number): DustParticle[] {
  const out: DustParticle[] = [];
  for (let i = 0; i < count; i++) {
    out.push({
      radius: 95 + ((i * 19) % 18),
      theta: (i * 2.399) % (Math.PI * 2),
      phi: (((i * 17) % 100) / 100 - 0.5) * 1.4,
      speed: (0.24 + ((i * 7) % 10) * 0.04) * (i % 2 === 0 ? 1 : -1),
      tiltX: ((i % 5) - 2) * 0.25,
      tiltZ: (((i * 3) % 7) - 3) * 0.22,
      size: 0.65 + ((i * 5) % 4) * 0.22,
    });
  }
  return out;
}

function buildSmoothPairs(nodes: SphereNode[]): Array<[number, number]> {
  const pairs: Array<[number, number]> = [];
  const seen = new Set<number>();
  const stride = nodes.length;

  for (let i = 0; i < nodes.length; i++) {
    const ni = nodes[i];
    const ratio = ni.shell === 0 ? 0.60 : ni.shell === 1 ? 0.42 : 0.34;
    const maxDistSq = (ni.radius * ratio) ** 2;
    const candidates: Array<{ j: number; d2: number }> = [];

    for (let j = 0; j < nodes.length; j++) {
      if (j === i || nodes[j].shell !== ni.shell) continue;
      const dx = ni.bx - nodes[j].bx;
      const dy = ni.by - nodes[j].by;
      const dz = ni.bz - nodes[j].bz;
      const d2 = dx * dx + dy * dy + dz * dz;
      if (d2 <= maxDistSq) {
        candidates.push({ j, d2 });
      }
    }

    candidates.sort((a, b) => a.d2 - b.d2);
    const limit = ni.shell === 1 ? 4 : 3;
    for (let k = 0; k < Math.min(limit, candidates.length); k++) {
      const j = candidates[k].j;
      const a = i < j ? i : j;
      const b = i < j ? j : i;
      const key = a * stride + b;
      if (!seen.has(key)) {
        seen.add(key);
        pairs.push([a, b]);
      }
    }
  }
  return pairs;
}

function rotate3D(
  x: number,
  y: number,
  z: number,
  rotX: number,
  rotY: number,
  rotZ: number,
): [number, number, number] {
  const cy = Math.cos(rotY);
  const sy = Math.sin(rotY);
  const x1 = x * cy + z * sy;
  const z1 = -x * sy + z * cy;

  const cx = Math.cos(rotX);
  const sx = Math.sin(rotX);
  const y2 = y * cx - z1 * sx;
  const z2 = y * sx + z1 * cx;

  const cz = Math.cos(rotZ);
  const sz = Math.sin(rotZ);
  const x3 = x1 * cz - y2 * sz;
  const y3 = x1 * sz + y2 * cz;
  return [x3, y3, z2];
}

export function UltronJarvisSphere({
  state,
  connected,
  audioLevel,
  logicalSize = 240,
  onEngageVoice,
  onStartDrag,
  onResizeDelta,
}: {
  state: OrbState;
  connected: boolean;
  audioLevel: number;
  logicalSize?: number;
  onEngageVoice: () => void;
  onStartDrag: () => void;
  onResizeDelta?: (delta: number) => void;
}) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const stateRef = useRef<OrbState>(state);
  const connectedRef = useRef<boolean>(connected);
  const targetAudioRef = useRef<number>(audioLevel);
  const smoothAudioRef = useRef<number>(0);
  const logicalSizeRef = useRef<number>(logicalSize);
  const onResizeDeltaRef = useRef(onResizeDelta);

  stateRef.current = state;
  connectedRef.current = connected;
  targetAudioRef.current = audioLevel;
  logicalSizeRef.current = logicalSize;
  onResizeDeltaRef.current = onResizeDelta;

  const dragOriginRef = useRef<{ x: number; y: number; dragged: boolean } | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const baseSize = 230;
    let activeLogicalSize = logicalSizeRef.current;
    let activeDpr = Math.min(2, window.devicePixelRatio || 1);
    let geomScale = activeLogicalSize / baseSize;
    canvas.width = Math.round(activeLogicalSize * activeDpr);
    canvas.height = Math.round(activeLogicalSize * activeDpr);

    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey || !onResizeDeltaRef.current) return;
      e.preventDefault();
      onResizeDeltaRef.current(e.deltaY < 0 ? 0.08 : -0.08);
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });

    const nodes = [
      ...buildFibonacciShell(56, 34, 0),
      ...buildFibonacciShell(136, 66, 1),
      ...buildFibonacciShell(176, 92, 2),
    ];
    const pairs = buildSmoothPairs(nodes);
    const dust = buildDust(76);
    const sprites = buildPaletteSprites();

    const projected = new Array<ProjectedNode>(nodes.length);

    let raf = 0;
    let timeAcc = 0;
    let lastTs = performance.now();
    let lastRenderTs = 0;
    const IDLE_FRAME_INTERVAL_MS = 55; // ~18 FPS while idle to reduce GPU/CPU drain

    const motionQuery =
      typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-reduced-motion: reduce)")
        : null;
    let reducedMotion = Boolean(motionQuery?.matches);
    const onMotionChange = (ev: MediaQueryListEvent) => {
      reducedMotion = ev.matches;
    };
    motionQuery?.addEventListener?.("change", onMotionChange);

    const drawSmoothArc3D = (
      radius: number,
      rx: number,
      ry: number,
      rz: number,
      startAngle: number,
      sweepAngle: number,
      segments: number,
      colorRgba: string,
      lineWidth: number,
    ) => {
      const cx = baseSize * 0.5;
      const cy = baseSize * 0.5;
      const focal = 360;
      ctx.beginPath();
      for (let i = 0; i <= segments; i++) {
        const a = startAngle + (i / segments) * sweepAngle;
        const px = Math.cos(a) * radius;
        const py = Math.sin(a) * radius;
        const [x3, y3, z3] = rotate3D(px, py, 0, rx, ry, rz);
        const s = focal / (focal - z3);
        const sx = cx + x3 * s;
        const sy = cy + y3 * s;
        if (i === 0) {
          ctx.moveTo(sx, sy);
        } else {
          ctx.lineTo(sx, sy);
        }
      }
      ctx.strokeStyle = colorRgba;
      ctx.lineWidth = lineWidth;
      ctx.stroke();
    };

    const render = (now: number) => {
      const curState = stateRef.current;
      // Throttle idle standby rendering to ~18 FPS; run full 60 FPS during active states.
      if (
        curState === "idle" &&
        lastRenderTs > 0 &&
        now - lastRenderTs < IDLE_FRAME_INTERVAL_MS
      ) {
        raf = window.requestAnimationFrame(render);
        return;
      }
      lastRenderTs = now;

      const dt = Math.min(0.1, (now - lastTs) / 1000);
      lastTs = now;

      const isOnline = connectedRef.current;
      const palette = PALETTES[curState];
      const stateSprites = sprites[curState];

      const targetLvl = targetAudioRef.current;
      const lerpSpeed = targetLvl > smoothAudioRef.current ? 0.38 : 0.14;
      smoothAudioRef.current += (targetLvl - smoothAudioRef.current) * lerpSpeed;
      const audio = smoothAudioRef.current;

      const speedMult = reducedMotion
        ? 0
        : curState === "thinking"
          ? 2.1
          : curState === "speaking"
            ? 1.45 + audio * 1.3
            : curState === "listening"
              ? 1.3 + audio * 0.85
              : curState === "error"
                ? 1.8
                : 0.68;
      timeAcc += dt * speedMult;

      const nextLogical = logicalSizeRef.current;
      const nextDpr = Math.min(2, window.devicePixelRatio || 1);
      if (nextLogical !== activeLogicalSize || nextDpr !== activeDpr) {
        activeLogicalSize = nextLogical;
        activeDpr = nextDpr;
        geomScale = activeLogicalSize / baseSize;
        canvas.width = Math.round(activeLogicalSize * activeDpr);
        canvas.height = Math.round(activeLogicalSize * activeDpr);
      }

      ctx.setTransform(activeDpr * geomScale, 0, 0, activeDpr * geomScale, 0, 0);
      ctx.clearRect(0, 0, baseSize, baseSize);
      ctx.globalCompositeOperation = "lighter";
      ctx.lineCap = "round";
      ctx.lineJoin = "round";

      const cx = baseSize * 0.5;
      const cy = baseSize * 0.5;
      const focal = 360;
      const globalAlpha = isOnline ? 1.0 : 0.45;

      // 1. Volumetric Golden Halo + Smooth Spherical Limb Gradient
      const pulse = reducedMotion ? 0.5 : 0.5 + 0.5 * Math.sin(timeAcc * 2.0);
      const haloRadius = 105 + audio * 12 + pulse * 4;
      const grad = ctx.createRadialGradient(cx, cy, 4, cx, cy, haloRadius);
      grad.addColorStop(0, `rgba(${palette.coreRgb}, ${(0.48 + audio * 0.32) * globalAlpha})`);
      grad.addColorStop(0.28, `rgba(${palette.midRgb}, ${(0.30 + audio * 0.24) * globalAlpha})`);
      grad.addColorStop(0.72, `rgba(${palette.outerRgb}, ${(0.12 + audio * 0.10) * globalAlpha})`);
      grad.addColorStop(0.88, `rgba(${palette.accentRgb}, ${(0.15 + audio * 0.08) * globalAlpha})`);
      grad.addColorStop(0.95, `rgba(${palette.midRgb}, ${(0.06 + audio * 0.05) * globalAlpha})`);
      grad.addColorStop(1, `rgba(${palette.outerRgb}, 0)`);
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(cx, cy, haloRadius, 0, Math.PI * 2);
      ctx.fill();

      // 2. Smooth 3D Spherical Surface Meridians (reinforce smooth curvature)
      const rotY = timeAcc * 0.44;
      const rotX = Math.sin(timeAcc * 0.25) * 0.42 + 0.22;
      const rotZ = timeAcc * 0.12;
      const surfRadius = 92.5 + audio * 2.5;
      drawSmoothArc3D(
        surfRadius,
        rotX,
        rotY,
        rotZ,
        0,
        Math.PI * 2,
        160,
        `rgba(${palette.midRgb}, ${0.14 * globalAlpha})`,
        0.55,
      );
      drawSmoothArc3D(
        surfRadius,
        rotX + Math.PI * 0.5,
        rotY + 0.4,
        rotZ,
        0,
        Math.PI * 2,
        160,
        `rgba(${palette.accentRgb}, ${0.12 * globalAlpha})`,
        0.5,
      );
      drawSmoothArc3D(
        surfRadius,
        rotX + 0.85,
        rotY - 1.1,
        rotZ + 0.7,
        0,
        Math.PI * 2,
        160,
        `rgba(${palette.midRgb}, ${0.10 * globalAlpha})`,
        0.45,
      );

      // 3. Smooth Gyroscopic Outer Energy Rings & Sweeping Arcs (160 segments = zero facets)
      const r1 = 99 + audio * 5;
      drawSmoothArc3D(
        r1,
        0.55 + timeAcc * 0.28,
        timeAcc * 0.40,
        0.2,
        0,
        Math.PI * 2,
        160,
        `rgba(${palette.accentRgb}, ${0.22 * globalAlpha})`,
        0.65,
      );
      drawSmoothArc3D(
        r1,
        0.55 + timeAcc * 0.28,
        timeAcc * 0.40,
        0.2,
        timeAcc * 0.9,
        Math.PI * 0.85,
        96,
        `rgba(${palette.coreRgb}, ${0.42 * globalAlpha})`,
        1.1,
      );

      const r2 = 86 + audio * 4;
      drawSmoothArc3D(
        r2,
        -0.8 + timeAcc * 0.20,
        -timeAcc * 0.48,
        0.65,
        0,
        Math.PI * 2,
        160,
        `rgba(${palette.midRgb}, ${0.26 * globalAlpha})`,
        0.65,
      );
      drawSmoothArc3D(
        r2,
        -0.8 + timeAcc * 0.20,
        -timeAcc * 0.48,
        0.65,
        -timeAcc * 1.1,
        Math.PI * 0.7,
        96,
        `rgba(${palette.accentRgb}, ${0.48 * globalAlpha})`,
        1.05,
      );

      const r3 = 106 + audio * 6;
      drawSmoothArc3D(
        r3,
        1.15,
        timeAcc * 0.25,
        -timeAcc * 0.32,
        0,
        Math.PI * 2,
        160,
        `rgba(${palette.outerRgb}, ${(curState === "listening" ? 0.38 : 0.16) * globalAlpha})`,
        0.6,
      );
      drawSmoothArc3D(
        r3,
        1.15,
        timeAcc * 0.25,
        -timeAcc * 0.32,
        timeAcc * 0.7,
        Math.PI * 1.1,
        112,
        `rgba(${palette.accentRgb}, ${(curState === "listening" ? 0.65 : 0.32) * globalAlpha})`,
        0.95,
      );

      // 4. Project 3D Neural Lattice with Smooth Spherical Harmonics
      for (let i = 0; i < nodes.length; i++) {
        const n = nodes[i];
        let disp: number;
        if (n.shell === 1 || n.shell === 2) {
          const wave =
            Math.sin(n.phase * 2.1 + timeAcc * 3.2) *
            Math.cos(n.phase * 1.3 - timeAcc * 2.1);
          disp =
            curState === "speaking" || curState === "listening"
              ? 1 + (audio * 0.22 + 0.015) * wave
              : curState === "thinking"
                ? 1 + 0.045 * wave
                : 1 + 0.014 * wave;
        } else {
          disp = 1 + 0.06 * Math.sin(timeAcc * 2.8 + n.phase) + audio * 0.18;
        }

        const x = n.bx * disp;
        const y = n.by * disp;
        const z = n.bz * disp;

        const [rx, ry, rz] = rotate3D(x, y, z, rotX, rotY, rotZ);
        const s = focal / (focal - rz);
        projected[i] = {
          x: cx + rx * s,
          y: cy + ry * s,
          rx,
          ry,
          rz,
          r: n.radius * disp,
          scale: s,
        };
      }

      // 5. Curved Geodesic Synaptic Filaments (projected onto true 3D sphere arc via quadraticCurveTo)
      const buckets = 5;
      const bucketPaths: Path2D[] = Array.from({ length: buckets }, () => new Path2D());
      const hotPath = new Path2D();
      let hasHot = false;

      for (let p = 0; p < pairs.length; p++) {
        const [ia, ib] = pairs[p];
        const a = projected[ia];
        const b = projected[ib];
        const depth = (a.rz + b.rz) * 0.5;
        const depthNorm = Math.max(0, Math.min(1, (depth + 92) / 184));

        // Project true spherical midpoint M onto Bezier control C = 2M - avg
        const ax = (a.rx + b.rx) * 0.5;
        const ay = (a.ry + b.ry) * 0.5;
        const az = (a.rz + b.rz) * 0.5;
        const len = Math.hypot(ax, ay, az);
        let ctrlX = cx + ax * ((focal / (focal - az)) || 1);
        let ctrlY = cy + ay * ((focal / (focal - az)) || 1);
        if (len > 1e-4) {
          const midR = (a.r + b.r) * 0.5;
          const factor = (2 * midR) / len - 1;
          const mx = ax * factor;
          const my = ay * factor;
          const mz = az * factor;
          const ms = focal / (focal - mz);
          ctrlX = cx + mx * ms;
          ctrlY = cy + my * ms;
        }

        const isSpark =
          (curState === "thinking" && (p + Math.floor(timeAcc * 14)) % 21 === 0) ||
          (audio > 0.25 && (p + Math.floor(timeAcc * 10)) % 17 === 0);

        if (isSpark) {
          hotPath.moveTo(a.x, a.y);
          hotPath.quadraticCurveTo(ctrlX, ctrlY, b.x, b.y);
          hasHot = true;
        } else {
          const bIdx = Math.min(buckets - 1, Math.floor(depthNorm * buckets));
          bucketPaths[bIdx].moveTo(a.x, a.y);
          bucketPaths[bIdx].quadraticCurveTo(ctrlX, ctrlY, b.x, b.y);
        }
      }

      // Pass A: Soft wide optical glow under-stroke for smooth feathered lines
      ctx.lineWidth = curState === "thinking" ? 1.85 : 1.55;
      for (let bIdx = 0; bIdx < buckets; bIdx++) {
        const t = (bIdx + 0.5) / buckets;
        const glowAlpha = (0.03 + t * 0.09 + audio * 0.05) * globalAlpha;
        ctx.strokeStyle = `rgba(${palette.outerRgb}, ${glowAlpha})`;
        ctx.stroke(bucketPaths[bIdx]);
      }

      // Pass B: Crisp gossamer golden filament core
      ctx.lineWidth = curState === "thinking" ? 0.62 : 0.48;
      for (let bIdx = 0; bIdx < buckets; bIdx++) {
        const t = (bIdx + 0.5) / buckets;
        const lineAlpha = (0.09 + t * 0.34 + audio * 0.14) * globalAlpha;
        ctx.strokeStyle = `rgba(${palette.midRgb}, ${lineAlpha})`;
        ctx.stroke(bucketPaths[bIdx]);
      }

      if (hasHot) {
        ctx.lineWidth = 1.65;
        ctx.strokeStyle = `rgba(${palette.midRgb}, ${0.30 * globalAlpha})`;
        ctx.stroke(hotPath);
        ctx.lineWidth = 0.72;
        ctx.strokeStyle = `rgba(${palette.coreRgb}, ${0.85 * globalAlpha})`;
        ctx.stroke(hotPath);
      }

      // 6. Soft Bokeh Optical Nodes (feathered glow sprites, zero sharp circle discs)
      for (let i = 0; i < nodes.length; i++) {
        const p = projected[i];
        const n = nodes[i];
        const depthNorm = Math.max(0.18, Math.min(1, (p.rz + 92) / 184));
        const twinkle = 0.80 + 0.20 * Math.sin(timeAcc * 3.2 + n.phase);
        const spriteRadius =
          n.size *
          p.scale *
          3.1 *
          (n.shell === 0 ? 1.15 + audio * 0.38 : 1.0 + audio * 0.24);
        const sprite = n.shell === 0 ? stateSprites.core : stateSprites.accent;

        ctx.globalAlpha = Math.min(
          1,
          depthNorm * (n.shell === 0 ? 0.92 : 0.76) * twinkle * globalAlpha,
        );
        ctx.drawImage(
          sprite,
          p.x - spriteRadius,
          p.y - spriteRadius,
          spriteRadius * 2,
          spriteRadius * 2,
        );
      }

      // 7. Orbiting Outer Optical Light Embers
      for (let i = 0; i < dust.length; i++) {
        const d = dust[i];
        const ang = d.theta + timeAcc * d.speed;
        const px = Math.cos(ang) * Math.cos(d.phi) * d.radius;
        const py = Math.sin(d.phi) * d.radius;
        const pz = Math.sin(ang) * Math.cos(d.phi) * d.radius;
        const [rx, ry, rz] = rotate3D(px, py, pz, d.tiltX, rotY * 0.5, d.tiltZ);
        const s = focal / (focal - rz);
        const depthNorm = Math.max(0.15, Math.min(0.95, (rz + 105) / 210));
        const er = d.size * s * 2.6;
        ctx.globalAlpha = depthNorm * 0.62 * globalAlpha;
        ctx.drawImage(stateSprites.accent, cx + rx * s - er, cy + ry * s - er, er * 2, er * 2);
      }
      ctx.globalAlpha = 1;

      // 8. Central White-Gold Plasma Nucleus Flare
      const coreR = 16 + audio * 10 + pulse * 2;
      const coreGrad = ctx.createRadialGradient(cx, cy, 0, cx, cy, coreR);
      coreGrad.addColorStop(0, `rgba(${palette.coreRgb}, ${0.95 * globalAlpha})`);
      coreGrad.addColorStop(0.45, `rgba(${palette.midRgb}, ${0.52 * globalAlpha})`);
      coreGrad.addColorStop(1, `rgba(${palette.midRgb}, 0)`);
      ctx.fillStyle = coreGrad;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR, 0, Math.PI * 2);
      ctx.fill();

      raf = window.requestAnimationFrame(render);
    };

    raf = window.requestAnimationFrame(render);
    return () => {
      window.cancelAnimationFrame(raf);
      canvas.removeEventListener("wheel", onWheel);
      motionQuery?.removeEventListener?.("change", onMotionChange);
    };
  }, []);

  const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (e.button !== 0) return;
    dragOriginRef.current = { x: e.screenX, y: e.screenY, dragged: false };

    const onMove = (ev: PointerEvent) => {
      const origin = dragOriginRef.current;
      if (!origin || origin.dragged) return;
      const dx = ev.screenX - origin.x;
      const dy = ev.screenY - origin.y;
      if (dx * dx + dy * dy >= 25) {
        origin.dragged = true;
        cleanup();
        onStartDrag();
      }
    };

    const onUp = () => {
      const origin = dragOriginRef.current;
      cleanup();
      if (origin && !origin.dragged) {
        onEngageVoice();
      }
      dragOriginRef.current = null;
    };

    const onCancel = () => {
      cleanup();
      dragOriginRef.current = null;
    };

    const cleanup = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onCancel);
    };

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onCancel);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLCanvasElement>) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      onEngageVoice();
    }
  };

  return (
    <canvas
      ref={canvasRef}
      className="ultron-sphere-canvas"
      style={{ width: `${logicalSize}px`, height: `${logicalSize}px` }}
      tabIndex={0}
      role="button"
      aria-label={
        connected
          ? "Activate Jarvis listening"
          : "Jarvis daemon offline"
      }
      onPointerDown={handlePointerDown}
      onKeyDown={handleKeyDown}
      title={
        connected
          ? "Click to speak • Drag to move • Ctrl+Scroll to resize"
          : "J.A.R.V.I.S. daemon offline • Drag to move • Ctrl+Scroll to resize"
      }
    />
  );
}
