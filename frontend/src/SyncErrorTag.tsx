import { Badge, Text, Tooltip } from "@mantine/core";

import type { Mailbox } from "./api";

type Kind = NonNullable<Mailbox["last_sync_error_kind"]>;

const KINDS: Record<Kind, { label: string; color: string; hint: string }> = {
  rate_limited: {
    label: "Rate limited",
    color: "orange",
    hint: "Gmail is limiting requests for now. Syncing retries by itself.",
  },
  access_revoked: {
    label: "Access revoked",
    color: "red",
    hint: "Google no longer accepts this sign-in. Reconnect the account.",
  },
  sync_error: {
    label: "Sync error",
    color: "red",
    hint: "The last sync failed. It retries every minute.",
  },
};

/** The mailbox's last sync error as a tag. Hover it for what to do and Google's raw message. */
export default function SyncErrorTag({ kind, detail }: { kind: Mailbox["last_sync_error_kind"]; detail: string | null }) {
  if (!kind) return null;
  const k = KINDS[kind];
  return (
    <Tooltip
      multiline
      w="min(420px, calc(100vw - 24px))"
      events={{ hover: true, focus: true, touch: true }}
      label={
        <>
          <Text size="sm" fw={600}>
            {k.hint}
          </Text>
          {detail && (
            <Text size="xs" mt={4} style={{ wordBreak: "break-word" }}>
              {detail}
            </Text>
          )}
        </>
      }
    >
      <Badge color={k.color} variant="light" style={{ cursor: "help" }}>
        {k.label}
      </Badge>
    </Tooltip>
  );
}
