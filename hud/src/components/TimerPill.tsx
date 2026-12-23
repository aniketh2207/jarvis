import { useEffect, useState } from "react";
import type { RefObject } from "react";

export interface TimerItem {
  id: number;
  name: string;
  duration_s: number;
  due_at: number;
  state: "running" | "ringing" | "missed";
}

/** Current Unix time in seconds, ticking only while `active`. */
export function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (!active) return;
    setNow(Date.now() / 1000);
    const id = window.setInterval(() => setNow(Date.now() / 1000), 500);
    return () => window.clearInterval(id);
  }, [active]);
  return now;
}

export function timerText(timer: TimerItem, now: number): string {
  const left = Math.ceil(timer.due_at - now);
  if (timer.state !== "running" || left <= 0) return "Done";
  const pad = (value: number) => String(value).padStart(2, "0");
  const hours = Math.floor(left / 3600);
  const minutes = Math.floor((left % 3600) / 60);
  return `${hours > 0 ? `${hours}:${pad(minutes)}` : minutes}:${pad(left % 60)}`;
}

/** Countdown under the sphere: a finished timer first, otherwise the next one due. */
export function TimerPill({
  pillRef,
  timers,
  now,
  onDismiss,
}: {
  pillRef: RefObject<HTMLButtonElement>;
  timers: TimerItem[];
  now: number;
  onDismiss: () => void;
}) {
  const timer = timers.find((t) => t.state !== "running") ?? timers[0];
  if (!timer) return null;
  const finished = timer.state !== "running";
  const progress = Math.min(1, Math.max(0, (timer.due_at - now) / timer.duration_s));
  return (
    <button
      ref={pillRef}
      type="button"
      className={`timer-pill ${finished ? "finished" : ""}`}
      onClick={finished ? onDismiss : undefined}
      title={finished ? "Click to dismiss" : timer.name}
    >
      <span className="timer-time">{timerText(timer, now)}</span>
      <span className="timer-name">{timer.name}</span>
      {timers.length > 1 && <span className="timer-more">+{timers.length - 1}</span>}
      <span className="timer-progress" style={{ transform: `scaleX(${progress})` }} />
    </button>
  );
}
