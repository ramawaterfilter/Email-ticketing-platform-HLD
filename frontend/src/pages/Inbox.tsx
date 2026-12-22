import { ActionIcon, Badge, Group, Loader, SegmentedControl, Stack, Table, Tabs, Text, TextInput, Title } from "@mantine/core";
import { IconChevronLeft, IconChevronRight } from "@tabler/icons-react";
import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router";

import { TICKETS_PER_PAGE, type TicketListItem, useTickets } from "../api";
import { formatDateTime } from "../time";

const TABS = [
  { value: "mine", label: "Mine", query: "view=mine&queue=customer" },
  { value: "unassigned", label: "Unassigned", query: "view=unassigned&queue=customer" },
  { value: "all", label: "All", query: "view=all&queue=customer" },
  { value: "other", label: "Other", query: "queue=other" },
  { value: "spam", label: "Spam review", query: "queue=spam" },
];

const PRIORITY_COLOR: Record<string, string> = { low: "gray", normal: "blue", high: "orange", urgent: "red" };

function fmt(mins: number): string {
  const a = Math.abs(mins);
  if (a < 60) return `${a}m`;
  const hrs = Math.round(a / 60);
  return hrs < 24 ? `${hrs}h` : `${Math.round(hrs / 24)}d`;
}

function dueStatus(t: TicketListItem): { text: string; color: string } {
  if (t.breached) return { text: "overdue", color: "red" };
  if (!t.reply_due_at) return { text: "", color: "gray" };
  const mins = Math.round((new Date(t.reply_due_at).getTime() - Date.now()) / 60000);
  if (mins < 0) return { text: "overdue", color: "red" };
  if (mins < 60) return { text: `due ${fmt(mins)}`, color: "orange" };
  return { text: `due ${fmt(mins)}`, color: "green" };
}

export default function Inbox() {
  const [params, setParams] = useSearchParams();
  // Tab + SLA filter live in the URL, so a view is shareable and the back button works.
  const setParam = (key: string, value: string, fallback: string) =>
    setParams((prev) => {
      const next = new URLSearchParams(prev);
      if (value === fallback) next.delete(key);
      else next.set(key, value);
      return next;
    });
  const tab = TABS.some((t) => t.value === params.get("tab")) ? params.get("tab")! : "mine";
  const sla = params.get("sla") ?? "all";
  const [search, setSearch] = useState("");
  const active = TABS.find((t) => t.value === tab)!;
  let query = active.query;
  if (search.trim()) query += `&q=${encodeURIComponent(search.trim())}`;
  if (sla !== "all") query += `&sla=${sla}`;
  // Paging is by cursor: `trail` holds the cursor of every page after the first that was opened,
  // so the last entry is the current page and Previous just drops it. A new tab, filter or
  // search is a different query, which starts again from page 1.
  const [pager, setPager] = useState<{ query: string; trail: string[] }>({ query, trail: [] });
  const trail = pager.query === query ? pager.trail : [];
  const tickets = useTickets(query, trail.at(-1) ?? null);
  const items = tickets.data?.items ?? [];
  const nextCursor = tickets.isPlaceholderData ? null : (tickets.data?.next_cursor ?? null);
  const goTo = (next: string[]) => {
    setPager({ query, trail: next });
    window.scrollTo({ top: 0 });
  };
  const first = trail.length * TICKETS_PER_PAGE + 1;

  return (
    <Stack>
      <Group justify="space-between">
        <Title order={3}>Tickets</Title>
        <TextInput
          placeholder="Search subject, email or #number"
          value={search}
          onChange={(e) => setSearch(e.currentTarget.value)}
          w={320}
        />
      </Group>

      <Group justify="space-between">
        <Tabs value={tab} onChange={(v) => v && setParam("tab", v, "mine")}>
          <Tabs.List>
            {TABS.map((t) => (
              <Tabs.Tab key={t.value} value={t.value}>
                {t.label}
              </Tabs.Tab>
            ))}
          </Tabs.List>
        </Tabs>
        {["mine", "unassigned", "all"].includes(tab) && (
          <SegmentedControl
            size="xs"
            value={sla}
            onChange={(v) => setParam("sla", v, "all")}
            data={[
              { value: "all", label: "All" },
              { value: "due_soon", label: "Due soon" },
              { value: "breached", label: "Breached" },
            ]}
          />
        )}
      </Group>

      {tickets.isPending && <Loader />}
      {tickets.isSuccess && items.length === 0 && <Text c="dimmed">No tickets here.</Text>}
      {items.length > 0 && (
        <Table highlightOnHover>
          <Table.Thead>
            <Table.Tr>
              <Table.Th>#</Table.Th>
              <Table.Th>Subject</Table.Th>
              <Table.Th>Customer</Table.Th>
              <Table.Th>Store</Table.Th>
              <Table.Th>Status</Table.Th>
              <Table.Th>Assignee</Table.Th>
              <Table.Th>SLA</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {items.map((t) => (
              <Row key={t.id} t={t} />
            ))}
          </Table.Tbody>
        </Table>
      )}
      {(items.length > 0 || trail.length > 0) && (
        <Group justify="center" gap="sm">
          <ActionIcon
            variant="default"
            size="lg"
            aria-label="Previous page"
            disabled={trail.length === 0}
            onClick={() => goTo(trail.slice(0, -1))}
          >
            <IconChevronLeft size={18} />
          </ActionIcon>
          <Text size="sm" c="dimmed">
            Page {trail.length + 1}
            {items.length > 0 && ` · tickets ${first} to ${first + items.length - 1}`}
          </Text>
          <ActionIcon
            variant="default"
            size="lg"
            aria-label="Next page"
            disabled={!nextCursor}
            loading={tickets.isPlaceholderData}
            onClick={() => nextCursor && goTo([...trail, nextCursor])}
          >
            <IconChevronRight size={18} />
          </ActionIcon>
        </Group>
      )}
    </Stack>
  );
}

function Row({ t }: { t: TicketListItem }) {
  const navigate = useNavigate();
  const due = dueStatus(t);
  return (
    <Table.Tr onClick={() => navigate(`/tickets/${t.id}`)} style={{ cursor: "pointer" }}>
      <Table.Td>#{t.number}</Table.Td>
      <Table.Td>
        <Group gap={6}>
          <Text lineClamp={1}>{t.subject || "(no subject)"}</Text>
          {t.delivery_failed && (
            <Badge color="red" size="xs">
              delivery failed
            </Badge>
          )}
          <Badge color={PRIORITY_COLOR[t.priority]} size="xs" variant="light">
            {t.priority}
          </Badge>
        </Group>
      </Table.Td>
      <Table.Td>{t.customer_name || t.customer_email}</Table.Td>
      <Table.Td>
        <Badge variant="light">{t.store_name}</Badge>
      </Table.Td>
      <Table.Td>{t.status.replace("_", " ")}</Table.Td>
      <Table.Td>{t.assignee_name ?? <Text c="dimmed">—</Text>}</Table.Td>
      <Table.Td>
        {due.text && (
          // Hover shows the exact deadline with its timezone.
          <Badge color={due.color} variant="light" title={t.reply_due_at ? `Reply due ${formatDateTime(t.reply_due_at)}` : undefined}>
            {due.text}
          </Badge>
        )}
      </Table.Td>
    </Table.Tr>
  );
}
