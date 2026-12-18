import { useEffect, useRef } from "react";

export type OrbState = "idle" | "listening" | "thinking" | "speaking" | "error";

interface SphereNode {
  bx: number;
  by: number;
  bz: number;
  shell: number; // 0=nucleus, 1=main, 2=outer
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
      shell,
      phase: (i * 1.618) % (Math.PI * 2),
      size: shell === 0 ? 1.18 : shell === 1 ? 1.02 : 0.78,
    });
  }
  return nodes;
}

function buildDust(count: number): DustParticle[] {
  const out: DustParticle[] = [];
  for (let i = 0; i < count; i++) {
    out.push({
      radius: 94 + ((i * 19) % 18),
      theta: ((i * 2.399) % (Math.PI * 2)),
      phi: (((i * 17) % 100) / 100 - 0.5) * 1.4,
      speed: (0.28 + ((i * 7) % 10) * 0.045) * (i % 2 === 0 ? 1 : -1),
      tiltX: ((i % 5) - 2) * 0.25,
      tiltZ: (((i * 3) % 7) - 3) * 0.22,
      size: 0.7 + ((i * 5) % 4) * 0.24,
    });
  }
  return out;
}

function buildNeighborPairs(nodes: SphereNode[], maxDist: number): Array<[number, number]> {
  const pairs: Array<[number, number]> = [];
  const maxDistSq = maxDist * maxDist;
  for (let i = 0; i < nodes.length; i++) {
    let links = 0;
    const shellLimit = nodes[i].shell === 2 ? 3 : 4;
    for (let j = i + 1; j < nodes.length; j++) {
      if (nodes[j].shell !== nodes[i].shell) continue;
      const dx = nodes[i].bx - nodes[j].bx;
      const dy = nodes[i].by - nodes[j].by;
      const dz = nodes[i].bz - nodes[j].bz;
      if (dx * dx + dy * dy + dz * dz <= maxDistSq) {
        pairs.push([i, j]);
        links += 1;
        if (links >= shellLimit) break;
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
  // Rotate Y
  const cy = Math.cos(rotY);
  const sy = Math.sin(rotY);
  const x1 = x * cy + z * sy;
  const z1 = -x * sy + z * cy;
  // Rotate X
  const cx = Math.cos(rotX);
  const sx = Math.sin(rotX);
  const y2 = y * cx - z1 * sx;
  const z2 = y * sx + z1 * cx;
  // Rotate Z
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
  onEngageVoice,
  onStartDrag,
}: {
  state: OrbState;
  connected: boolean;
  audioLevel: number;
  onEngageVoice: () => void;
  onStartDrag: () => void;
}) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const stateRef = useRef<OrbState>(state);
  const connectedRef = useRef<boolean>(connected);
  const targetAudioRef = useRef<number>(audioLevel);
  const smoothAudioRef = useRef<number>(0);

  stateRef.current = state;
  connectedRef.current = connected;
  targetAudioRef.current = audioLevel;

  const dragOriginRef = useRef<{ x: number; y: number; dragged: boolean } | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const logicalSize = 460;
    const baseSize = 230;
    const geomScale = logicalSize / baseSize;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = logicalSize * dpr;
    canvas.height = logicalSize * dpr;

    const nodes = [
      ...buildFibonacciShell(52, 34, 0),
      ...buildFibonacciShell(120, 68, 1),
      ...buildFibonacciShell(92, 92, 2),
    ];
    const pairs = buildNeighborPairs(nodes, 34);
    const dust = buildDust(72);

    const projected = new Array<{ x: number; y: number; z: number; scale: number }>(
      nodes.length,
    );

    let raf = 0;
    let timeAcc = 0;
    let lastTs = performance.now();

    const drawRing3D = (
      radius: number,
      rx: number,
      ry: number,
      rz: number,
      segments: number,
      colorRgba: string,
      lineWidth: number,
      dashed: boolean,
    ) => {
      const cx = baseSize * 0.5;
      const cy = baseSize * 0.5;
      const focal = 360;
      ctx.beginPath();
      for (let i = 0; i <= segments; i++) {
        if (dashed && i % 4 === 3) continue;
        const a = (i / segments) * Math.PI * 2;
        const px = Math.cos(a) * radius;
        const py = Math.sin(a) * radius;
        const [x3, y3, z3] = rotate3D(px, py, 0, rx, ry, rz);
        const s = focal / (focal - z3);
        const sx = cx + x3 * s;
        const sy = cy + y3 * s;
        if (i === 0 || (dashed && i % 4 === 0)) {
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
      const dt = Math.min(0.05, (now - lastTs) / 1000);
      lastTs = now;

      const curState = stateRef.current;
      const isOnline = connectedRef.current;
      const palette = PALETTES[curState];

      // Smooth audio envelope with crisp attack and organic decay
      const targetLvl = targetAudioRef.current;
      const lerpSpeed = targetLvl > smoothAudioRef.current ? 0.38 : 0.14;
      smoothAudioRef.current += (targetLvl - smoothAudioRef.current) * lerpSpeed;
      const audio = smoothAudioRef.current;

      const speedMult =
        curState === "thinking"
          ? 2.2
          : curState === "speaking"
            ? 1.5 + audio * 1.4
            : curState === "listening"
              ? 1.35 + audio * 0.9
              : curState === "error"
                ? 1.9
                : 0.72;
      timeAcc += dt * speedMult;

      ctx.setTransform(dpr * geomScale, 0, 0, dpr * geomScale, 0, 0);
      ctx.clearRect(0, 0, baseSize, baseSize);
      ctx.globalCompositeOperation = "lighter";

      const cx = baseSize * 0.5;
      const cy = baseSize * 0.5;
      const focal = 360;
      const globalAlpha = isOnline ? 1.0 : 0.45;

      // 1. Volumetric Age of Ultron Golden Halo
      const pulse = 0.5 + 0.5 * Math.sin(timeAcc * 2.1);
      const haloRadius = 104 + audio * 12 + pulse * 5;
      const grad = ctx.createRadialGradient(cx, cy, 6, cx, cy, haloRadius);
      grad.addColorStop(0, `rgba(${palette.coreRgb}, ${(0.55 + audio * 0.35) * globalAlpha})`);
      grad.addColorStop(0.28, `rgba(${palette.midRgb}, ${(0.36 + audio * 0.28) * globalAlpha})`);
      grad.addColorStop(0.68, `rgba(${palette.outerRgb}, ${(0.14 + audio * 0.12) * globalAlpha})`);
      grad.addColorStop(1, `rgba(${palette.outerRgb}, 0)`);
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(cx, cy, haloRadius, 0, Math.PI * 2);
      ctx.fill();

      // 2. Intersecting 3D Geodesic / Orbital Wireframes
      drawRing3D(
        98 + audio * 5,
        0.55 + timeAcc * 0.32,
        timeAcc * 0.45,
        0.2,
        72,
        `rgba(${palette.accentRgb}, ${0.34 * globalAlpha})`,
        0.9,
        true,
      );
      drawRing3D(
        86 + audio * 4,
        -0.8 + timeAcc * 0.22,
        -timeAcc * 0.52,
        0.65,
        72,
        `rgba(${palette.midRgb}, ${0.44 * globalAlpha})`,
        1.05,
        false,
      );
      drawRing3D(
        106 + audio * 6,
        1.15,
        timeAcc * 0.28,
        -timeAcc * 0.35,
        96,
        `rgba(${palette.outerRgb}, ${(curState === "listening" ? 0.62 : 0.28) * globalAlpha})`,
        0.85,
        true,
      );

      // 3. Project 3D Neural Lattice with Spherical Voice Harmonics
      const rotY = timeAcc * 0.48;
      const rotX = Math.sin(timeAcc * 0.27) * 0.45 + 0.22;
      const rotZ = timeAcc * 0.14;

      for (let i = 0; i < nodes.length; i++) {
        const n = nodes[i];
        let x = n.bx;
        let y = n.by;
        let z = n.bz;

        if (n.shell === 1 || n.shell === 2) {
          const wave =
            Math.sin(n.phase * 2.5 + timeAcc * 4.2) *
            Math.cos(n.phase * 1.4 - timeAcc * 2.6);
          const disp =
            curState === "speaking" || curState === "listening"
              ? 1 + (audio * 0.32 + 0.025) * wave
              : curState === "thinking"
                ? 1 + 0.07 * wave
                : 1 + 0.025 * wave;
          x *= disp;
          y *= disp;
          z *= disp;
        } else {
          const coreBreath = 1 + 0.08 * Math.sin(timeAcc * 3.2 + n.phase) + audio * 0.22;
          x *= coreBreath;
          y *= coreBreath;
          z *= coreBreath;
        }

        const [rx, ry, rz] = rotate3D(x, y, z, rotX, rotY, rotZ);
        const s = focal / (focal - rz);
        projected[i] = {
          x: cx + rx * s,
          y: cy + ry * s,
          z: rz,
          scale: s,
        };
      }

      // 4. Synaptic Filaments Connecting Neural Nodes
      ctx.lineWidth = curState === "thinking" ? 0.68 : 0.50;
      for (let p = 0; p < pairs.length; p++) {
        const [ia, ib] = pairs[p];
        const a = projected[ia];
        const b = projected[ib];
        const depth = (a.z + b.z) * 0.5;
        const depthNorm = Math.max(0.12, Math.min(1, (depth + 75) / 150));

        // Synaptic spark flare during thinking / speaking
        const spark =
          curState === "thinking" && ((p + Math.floor(timeAcc * 14)) % 19 === 0)
            ? 0.45
            : audio > 0.15
              ? audio * 0.28
              : 0;

        const alpha = (0.12 + depthNorm * 0.34 + spark) * globalAlpha;
        ctx.strokeStyle =
          spark > 0.3
            ? `rgba(${palette.coreRgb}, ${Math.min(0.95, alpha)})`
            : `rgba(${palette.midRgb}, ${alpha})`;
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();
      }

      // 5. Render Neural Nodes (back-to-front depth luminescence)
      for (let i = 0; i < nodes.length; i++) {
        const p = projected[i];
        const n = nodes[i];
        const depthNorm = Math.max(0.2, Math.min(1, (p.z + 75) / 150));
        const twinkle = 0.78 + 0.22 * Math.sin(timeAcc * 3.5 + n.phase);
        const radius = n.size * p.scale * (n.shell === 0 ? 1.1 + audio * 0.4 : 0.95 + audio * 0.25);

        ctx.fillStyle =
          n.shell === 0
            ? `rgba(${palette.coreRgb}, ${Math.min(1, depthNorm * 0.95 * twinkle) * globalAlpha})`
            : `rgba(${palette.accentRgb}, ${depthNorm * 0.85 * twinkle * globalAlpha})`;
        ctx.beginPath();
        ctx.arc(p.x, p.y, radius, 0, Math.PI * 2);
        ctx.fill();
      }

      // 6. Orbiting Outer Data Embers
      for (let i = 0; i < dust.length; i++) {
        const d = dust[i];
        const ang = d.theta + timeAcc * d.speed;
        const px = Math.cos(ang) * Math.cos(d.phi) * d.radius;
        const py = Math.sin(d.phi) * d.radius;
        const pz = Math.sin(ang) * Math.cos(d.phi) * d.radius;
        const [rx, ry, rz] = rotate3D(px, py, pz, d.tiltX, rotY * 0.5, d.tiltZ);
        const s = focal / (focal - rz);
        const depthNorm = Math.max(0.15, Math.min(0.95, (rz + 100) / 200));
        ctx.fillStyle = `rgba(${palette.accentRgb}, ${depthNorm * 0.65 * globalAlpha})`;
        ctx.beginPath();
        ctx.arc(cx + rx * s, cy + ry * s, d.size * s, 0, Math.PI * 2);
        ctx.fill();
      }

      // 7. Central White-Gold Nucleus Flare
      const coreR = 14 + audio * 10 + pulse * 2;
      const coreGrad = ctx.createRadialGradient(cx, cy, 0, cx, cy, coreR);
      coreGrad.addColorStop(0, `rgba(${palette.coreRgb}, ${0.95 * globalAlpha})`);
      coreGrad.addColorStop(0.5, `rgba(${palette.midRgb}, ${0.55 * globalAlpha})`);
      coreGrad.addColorStop(1, `rgba(${palette.midRgb}, 0)`);
      ctx.fillStyle = coreGrad;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR, 0, Math.PI * 2);
      ctx.fill();

      raf = window.requestAnimationFrame(render);
    };

    raf = window.requestAnimationFrame(render);
    return () => window.cancelAnimationFrame(raf);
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

    const cleanup = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
    };

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
  };

  return (
    <canvas
      ref={canvasRef}
      className="ultron-sphere-canvas"
      onPointerDown={handlePointerDown}
      title={
        connected
          ? "Click to speak to J.A.R.V.I.S. • Drag anywhere on the sphere to move"
          : "J.A.R.V.I.S. daemon offline • Drag to move"
      }
    />
  );
}
