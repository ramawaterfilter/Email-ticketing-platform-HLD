// Every clock time the app shows goes through formatDateTime, so each one names its timezone.
// Times are shown in the viewer's own (browser) timezone.

const ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone;

/** Short name of the viewer's timezone at `d`: "IST", "UTC", or the browser's own name ("GMT+1", "PST"). */
export function zoneLabel(d: Date = new Date()): string {
  // Named explicitly: an en-US browser would print India as "GMT+5:30" and UTC as "UTC" or "GMT".
  if (ZONE === "Asia/Kolkata" || ZONE === "Asia/Calcutta") return "IST";
  if (ZONE === "UTC" || ZONE === "Etc/UTC") return "UTC";
  const part = new Intl.DateTimeFormat(undefined, { timeZoneName: "short" })
    .formatToParts(d)
    .find((p) => p.type === "timeZoneName");
  return part?.value ?? ZONE;
}

/** "12/21/2026, 5:07:08 PM IST" */
export function formatDateTime(iso: string): string {
  const d = new Date(iso);
  return `${d.toLocaleString()} ${zoneLabel(d)}`;
}

/** "just now", "5 min ago", "3 h ago", "2 d ago"; "never" when there is no time. */
export function timeAgo(iso: string | null): string {
  if (!iso) return "never";
  const mins = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const hrs = Math.round(mins / 60);
  return hrs < 24 ? `${hrs} h ago` : `${Math.round(hrs / 24)} d ago`;
}
