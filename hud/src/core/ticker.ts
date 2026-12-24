interface Animation {
  interval: () => number;
  draw: (now: number, elapsedMs: number) => void;
  last: number;
}

const SLACK_MS = 8; // Half a 60 Hz frame, so a target rate is not missed by a hair
const animations = new Set<Animation>();
let timer = 0;
let frame = 0;
let paused = false;

function schedule() {
  if (paused || animations.size === 0) return;
  const next = Math.min(...[...animations].map((animation) => animation.last + animation.interval()));
  const wait = next - performance.now() - SLACK_MS;
  timer = window.setTimeout(() => (frame = window.requestAnimationFrame(run)), Math.max(0, wait));
}

function run(now: number) {
  for (const animation of animations) {
    const elapsed = now - animation.last;
    if (elapsed < animation.interval() - SLACK_MS) continue;
    animation.last = now;
    animation.draw(now, elapsed);
  }
  schedule();
}

function stop() {
  window.clearTimeout(timer);
  window.cancelAnimationFrame(frame);
}

/** Stops every animation in this window while nobody can see it. */
export function pauseAnimations(pause: boolean) {
  if (pause === paused) return;
  paused = pause;
  if (paused) stop();
  else schedule();
}

/**
 * Calls `draw` about every `interval` milliseconds and returns a function that stops it. All animations
 * share one clock and the page sleeps between frames, which uses far less CPU than asking for every frame
 * and skipping most of them.
 */
export function animate(interval: Animation["interval"], draw: Animation["draw"]): () => void {
  const animation = { interval, draw, last: performance.now() };
  animations.add(animation);
  if (animations.size === 1) schedule();
  return () => {
    animations.delete(animation);
    if (animations.size === 0) stop();
  };
}
