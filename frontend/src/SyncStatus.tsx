import { Badge, Text, Tooltip } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";

import { api } from "./api";
import type { components } from "./api-schema";
import { formatDateTime, timeAgo } from "./time";

type Status = components["schemas"]["SyncStatus"];

const STATES: Record<Status["state"], { color: string; label: (ago: string) => string; hint: string }> = {
  ok: { color: "green", label: (ago) => `Synced ${ago}`, hint: "New mail is checked every minute." },
  importing: {
    color: "blue",
    label: (ago) => `Synced ${ago}`,
    hint: "New mail is up to date. Older mail is still being imported in the background.",
  },
  rate_limited: {
    color: "orange",
    label: (ago) => `Sync slowed · ${ago}`,
    hint: "Gmail is limiting requests for now. Syncing retries by itself.",
  },
  stale: {
    color: "red",
    label: (ago) => `Not synced · ${ago}`,
    hint: "No successful sync in over 10 minutes. Tell an admin if this stays.",
  },
  error: {
    color: "red",
    label: () => "Sync problem",
    hint: "An email account has stopped syncing. An admin needs to reconnect it under Email accounts.",
  },
  none: { color: "gray", label: () => "No email account", hint: "No email account is connected and switched on." },
};

/** Header indicator: when mail was last pulled in, and whether anything is wrong. */
export default function SyncStatus() {
  const status = useQuery({
    queryKey: ["sync-status"],
    queryFn: () => api<Status>("/sync-status"),
    refetchInterval: 30000,
  });
  if (!status.data) return null;
  const s = STATES[status.data.state];
  const at = status.data.last_sync_at;
  return (
    <Tooltip
      multiline
      w={300}
      label={
        <>
          <Text size="sm" fw={600}>
            {at ? `Last sync: ${formatDateTime(at)}` : "Last sync: never"}
          </Text>
          <Text size="xs" mt={4}>
            {s.hint}
          </Text>
        </>
      }
    >
      <Badge color={s.color} variant="dot" size="lg" tt="none" style={{ cursor: "help" }}>
        {s.label(timeAgo(at))}
      </Badge>
    </Tooltip>
  );
}
