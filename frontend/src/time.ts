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
