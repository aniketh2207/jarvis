import type { Reply } from "../useJarvisSocket";
import { formatLatency, routeLabel } from "./HudDrawer";

const TITLES: Record<Reply["status"], string> = {
  ok: "Reply",
  error: "Something went wrong",
  unsupported: "Can't do that",
  needs_confirmation: "Say yes or no",
};

/** Where the answer came from, how long it took and what it cost, e.g. "Cloud, 1.2 s, ₹0.0040". */
function details(reply: Reply): string {
  if (!reply.latency_ms) return "";
  const parts = [routeLabel(reply.route ?? ""), formatLatency(reply.latency_ms)];
  if (reply.cost_inr) parts.push(`₹${reply.cost_inr.toFixed(4)}`);
  return parts.join(", ");
}

export function ReplyBox({ reply }: { reply: Reply }) {
  return (
    <div className={`holo-frame reply-frame reply-${reply.status}`} role="status">
      <div className="holo-panel">
        <div className="panel-title">{TITLES[reply.status]}</div>
        <div className="reply-text">{reply.message}</div>
        {details(reply) && <div className="reply-details">{details(reply)}</div>}
      </div>
    </div>
  );
}
