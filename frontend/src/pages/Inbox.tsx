import {
  ActionIcon,
  Badge,
  Button,
  Group,
  Loader,
  SegmentedControl,
  Select,
  Stack,
  Table,
  Tabs,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { IconChevronLeft, IconChevronRight } from "@tabler/icons-react";
import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router";

import { TICKETS_PER_PAGE, type TicketListItem, useMe, useTicketAccounts, useTickets, useUsers } from "../api";
import { useActiveStore } from "../activeStore";
import { formatDateTime, zoneLabel } from "../time";

const TABS = [
  { value: "mine", label: "Mine", query: "view=mine&queue=customer" },
  { value: "unassigned", label: "Unassigned", query: "view=unassigned&queue=customer" },
  { value: "all", label: "All", query: "view=all&queue=customer" },
  { value: "other", label: "Other", query: "queue=other" },
  { value: "spam", label: "Spam review", query: "queue=spam" },
];

const PRIORITY_COLOR: Record<string, string> = { low: "gray", normal: "blue", high: "orange", urgent: "red" };

// The priority tag comes from the AI reading each mail. "High intent" is the two top levels together.
const PRIORITY_FILTERS = [
  { value: "high_intent", label: "High intent (high + urgent)", api: "high,urgent" },
  { value: "urgent", label: "Urgent", api: "urgent" },
  { value: "high", label: "High", api: "high" },
  { value: "normal", label: "Normal", api: "normal" },
  { value: "low", label: "Low", api: "low" },
];

/** Local midnight of a YYYY-MM-DD day (plus `addDays`), as the ISO instant the API filters on. */
function dayStart(day: string, addDays = 0): string {
  const [y, m, d] = day.split("-").map(Number);
  return new Date(y, m - 1, d + addDays).toISOString();
}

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

  // Email account, priority, executive and received-date filters also live in the URL.
  const accounts = useTicketAccounts();
  const account = /^\d+$/.test(params.get("account") ?? "") ? params.get("account")! : "";
  const priority = PRIORITY_FILTERS.find((p) => p.value === params.get("priority"));
  const exec = params.get("exec") ?? "";
  const from = /^\d{4}-\d{2}-\d{2}$/.test(params.get("from") ?? "") ? params.get("from")! : "";
  const to = /^\d{4}-\d{2}-\d{2}$/.test(params.get("to") ?? "") ? params.get("to")! : "";
  const me = useMe();
  const isStaff = me.data?.role === "admin" || me.data?.role === "manager";
  // "Mine" and "Unassigned" already fix the assignee, so the executive filter is for the other tabs.
  const canPickExec = isStaff && !["mine", "unassigned"].includes(tab);
  const users = useUsers(isStaff);
  const { storeId } = useActiveStore(); // the switcher in the header
  if (storeId) query += `&store_id=${storeId}`;
  if (account) query += `&mailbox_id=${account}`;
  if (priority) query += `&priority=${priority.api}`;
  if (canPickExec && /^\d+$/.test(exec)) query += `&assignee_id=${exec}`;
  if (from) query += `&received_from=${encodeURIComponent(dayStart(from))}`;
  if (to) query += `&received_to=${encodeURIComponent(dayStart(to, 1))}`; // the whole "to" day is included
  const filtered = !!account || !!priority || (canPickExec && !!exec) || !!from || !!to;
  const clearFilters = () =>
    setParams((prev) => {
      const next = new URLSearchParams(prev);
      for (const key of ["account", "priority", "exec", "from", "to"]) next.delete(key);
      return next;
    });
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
          w={{ base: "100%", sm: 320 }}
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

      <Group gap="sm" align="flex-end">
        <Select
          size="xs"
          w={{ base: "100%", sm: 260 }}
          label="Email account"
          placeholder="All accounts"
          clearable
          searchable
          data={(accounts.data ?? []).map((a) => ({ value: String(a.id), label: a.google_email }))}
          value={account || null}
          onChange={(v) => setParam("account", v ?? "", "")}
        />
        <Select
          size="xs"
          w={{ base: "calc(50% - 6px)", sm: 220 }}
          label="Priority"
          placeholder="All priorities"
          clearable
          data={PRIORITY_FILTERS.map(({ value, label }) => ({ value, label }))}
          value={priority?.value ?? null}
          onChange={(v) => setParam("priority", v ?? "", "")}
        />
        {canPickExec && (
          <Select
            size="xs"
            w={{ base: "calc(50% - 6px)", sm: 220 }}
            label="Executive"
            placeholder="Anyone"
            clearable
            searchable
            data={(users.data ?? []).map((u) => ({ value: String(u.id), label: u.name || u.email }))}
            value={exec || null}
            onChange={(v) => setParam("exec", v ?? "", "")}
          />
        )}
        <TextInput
          size="xs"
          type="date"
          w={{ base: "calc(50% - 6px)", sm: "auto" }}
          label={`Received from (${zoneLabel()})`}
          value={from}
          max={to || undefined}
          onChange={(e) => setParam("from", e.currentTarget.value, "")}
        />
        <TextInput
          size="xs"
          type="date"
          w={{ base: "calc(50% - 6px)", sm: "auto" }}
          label="Received to"
          value={to}
          min={from || undefined}
          onChange={(e) => setParam("to", e.currentTarget.value, "")}
        />
        {filtered && (
          <Button size="xs" variant="subtle" onClick={clearFilters}>
            Clear filters
          </Button>
        )}
      </Group>

      {tickets.isPending && <Loader />}
      {tickets.isSuccess && items.length === 0 && (
        <Text c="dimmed">{filtered || storeId ? "No tickets match these filters." : "No tickets here."}</Text>
      )}
      {items.length > 0 && (
        <Table.ScrollContainer minWidth={900}>
          <Table highlightOnHover>
            <Table.Thead>
              <Table.Tr>
                <Table.Th>#</Table.Th>
                <Table.Th>Subject</Table.Th>
                <Table.Th>Customer</Table.Th>
                <Table.Th>Received</Table.Th>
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
        </Table.ScrollContainer>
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
      <Table.Td>
        {t.customer_name || t.customer_email}
        <Text size="xs" c="dimmed">
          to {t.account_email}
        </Text>
      </Table.Td>
      <Table.Td style={{ whiteSpace: "nowrap" }}>
        <Text size="sm">{formatDateTime(t.received_at)}</Text>
      </Table.Td>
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
