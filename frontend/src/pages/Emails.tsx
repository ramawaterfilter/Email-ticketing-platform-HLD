import {
  Alert,
  Badge,
  Button,
  Group,
  Modal,
  NumberInput,
  Select,
  Stack,
  Table,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router";

import { api, type MailboxDetail, type SupportAddress, useMailbox, useMailboxes, useStores } from "../api";
import SyncErrorTag from "../SyncErrorTag";
import { formatDateTime, timeAgo } from "../time";

const STATUS_COLOR: Record<string, string> = {
  active: "green",
  pending: "yellow",
  error: "red",
  disabled: "gray",
};

const MAX_IMPORT_DAYS = 365; // the API's limit

export default function Emails() {
  const mailboxes = useMailboxes();
  // Set by the server when Google sends the admin back here after connecting an account.
  const [params, setParams] = useSearchParams();
  const connected = mailboxes.data?.find((m) => String(m.id) === params.get("connected"));
  const isNew = params.get("new") === "1";

  return (
    <Stack>
      <Group justify="space-between">
        <Title order={3}>Email accounts</Title>
        <Button component="a" href="/api/v1/mailboxes/connect">
          Connect email account
        </Button>
      </Group>
      <Text c="dimmed" size="sm">
        You can connect as many accounts as you need, one at a time. Each address below must be assigned to a store.
        Tickets take their store from the address the email arrived on.
      </Text>
      {connected && (
        <Alert color={isNew ? "green" : "blue"} withCloseButton onClose={() => setParams({}, { replace: true })}>
          {isNew
            ? `${connected.google_email} is connected. Assign its address to a store below, then turn on syncing.`
            : `${connected.google_email} was already connected; its sign-in is renewed. To add another account, press Connect email account and choose a different one.`}
        </Alert>
      )}
      {mailboxes.isError && <Alert color="red">Could not load email accounts.</Alert>}
      {mailboxes.data?.length === 0 && (
        <Alert color="blue">No email accounts connected yet. Connect one to start receiving tickets.</Alert>
      )}
      {mailboxes.data?.map((m) => <MailboxCard key={m.id} id={m.id} />)}
    </Stack>
  );
}

function MailboxCard({ id }: { id: number }) {
  const mailbox = useMailbox(id);
  const stores = useStores();
  const queryClient = useQueryClient();
  // What the user typed (it may be empty mid-edit). null = not touched yet, so the box shows the
  // number saved for this account instead of a made-up default.
  const [typedDays, setTypedDays] = useState<number | string | null>(null);
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["mailbox", id] });
    queryClient.invalidateQueries({ queryKey: ["mailboxes"] });
  };

  const setStore = useMutation({
    mutationFn: (v: { addressId: number; storeId: number | null }) =>
      api<SupportAddress>(`/support-addresses/${v.addressId}`, "PATCH", { store_id: v.storeId }),
    onSuccess: refresh,
  });
  const activate = useMutation({
    mutationFn: (body: { status: "active" | "disabled"; backfill_days?: number }) =>
      api(`/mailboxes/${id}`, "PATCH", body),
    onSuccess: refresh,
  });
  const reconcile = useMutation({
    mutationFn: () => api(`/mailboxes/${id}/reconcile`, "POST"),
    onSettled: refresh, // a failed check changes the status and error shown too
  });
  const saveDays = useMutation({
    mutationFn: () => api(`/mailboxes/${id}`, "PATCH", { backfill_days: days }),
    onSuccess: () => {
      setTypedDays(null); // back to showing the saved value
      refresh();
    },
  });
  // Re-imports the last N days on a mailbox that is already syncing; the worker picks it up within a minute.
  const importOlder = useMutation({
    mutationFn: (days: number) => api(`/mailboxes/${id}/import`, "POST", { days }),
    onSuccess: refresh,
  });

  // Removing an account deletes its tickets too, so it asks for the address to be typed first.
  const [removing, setRemoving] = useState(false);
  const [confirmEmail, setConfirmEmail] = useState("");
  const remove = useMutation({
    mutationFn: () => api(`/mailboxes/${id}`, "DELETE", { confirm_email: confirmEmail }),
    onSuccess: () => {
      setRemoving(false);
      queryClient.invalidateQueries({ queryKey: ["mailboxes"] });
      queryClient.invalidateQueries({ queryKey: ["tickets"] });
      queryClient.invalidateQueries({ queryKey: ["ticket-accounts"] });
    },
  });

  if (!mailbox.data) return null;
  const m: MailboxDetail = mailbox.data;
  const confirmed = confirmEmail.trim().toLowerCase() === m.google_email.toLowerCase();
  const storeOptions = (stores.data ?? []).map((s) => ({ value: String(s.id), label: s.name }));
  const defaultUnmapped = m.addresses.some((a) => a.is_default && a.store_id === null);
  const importing = m.status === "active" && m.backfilled_at === null;
  const shownDays = typedDays ?? m.backfill_days;
  const days = Math.min(MAX_IMPORT_DAYS, Math.max(1, Math.round(Number(shownDays)) || m.backfill_days)); // usable value

  return (
    <Stack gap="xs" p="md" style={{ border: "1px solid var(--mantine-color-gray-3)", borderRadius: 8 }}>
      <Group justify="space-between">
        <Group gap="sm">
          <Text fw={600}>{m.google_email}</Text>
          <Badge color={STATUS_COLOR[m.status] ?? "gray"}>{m.status}</Badge>
        </Group>
        <Group gap="xs" align="flex-end">
          {(m.status === "pending" || m.status === "active") && (
            <NumberInput
              size="xs"
              w={150}
              min={1}
              max={MAX_IMPORT_DAYS}
              value={shownDays}
              onChange={setTypedDays}
              allowDecimal={false}
              allowNegative={false}
              label="Import last N days"
            />
          )}
          {(m.status === "pending" || m.status === "active") && (
            // Stores the number for this account without importing anything yet.
            <Button
              size="xs"
              variant="default"
              disabled={days === m.backfill_days}
              loading={saveDays.isPending}
              onClick={() => saveDays.mutate()}
            >
              {days === m.backfill_days ? "Saved" : "Save"}
            </Button>
          )}
          {m.status === "pending" && (
            <Button
              size="xs"
              disabled={defaultUnmapped}
              loading={activate.isPending}
              onClick={() => activate.mutate({ status: "active", backfill_days: days })}
            >
              Turn on syncing
            </Button>
          )}
          {m.status === "disabled" && (
            <Button size="xs" loading={activate.isPending} onClick={() => activate.mutate({ status: "active" })}>
              Resume syncing
            </Button>
          )}
          {m.status === "error" && (
            // Sync stopped on an error. Trying again keeps the sync position; if Google really
            // withdrew access it stops again within a minute and the account must be reconnected.
            <Button size="xs" loading={activate.isPending} onClick={() => activate.mutate({ status: "active" })}>
              Try syncing again
            </Button>
          )}
          {m.status === "active" && (
            <>
              <Button
                size="xs"
                variant="default"
                disabled={importing}
                loading={importOlder.isPending}
                onClick={() => importOlder.mutate(days)}
              >
                Import older mail
              </Button>
              <Button size="xs" variant="default" loading={reconcile.isPending} onClick={() => reconcile.mutate()}>
                Run check now
              </Button>
              <Button size="xs" variant="subtle" color="red" onClick={() => activate.mutate({ status: "disabled" })}>
                Pause
              </Button>
            </>
          )}
          <Button
            size="xs"
            variant="subtle"
            color="red"
            onClick={() => {
              remove.reset();
              setConfirmEmail("");
              setRemoving(true);
            }}
          >
            Remove
          </Button>
        </Group>
      </Group>

      {defaultUnmapped && m.status === "pending" && (
        <Alert color="yellow" p="xs">
          Assign the default address to a store before turning on syncing.
        </Alert>
      )}
      {!defaultUnmapped && m.status === "pending" && (
        <Alert color="yellow" p="xs">
          No mail is fetched from this account yet. Press Turn on syncing to start.
        </Alert>
      )}
      {activate.isError && <Alert color="red" p="xs">{activate.error.message}</Alert>}
      <Modal opened={removing} onClose={() => setRemoving(false)} title="Remove this email account?">
        <Stack gap="sm">
          <Alert color="red" p="xs">
            This permanently deletes <b>{m.google_email}</b> from the desk together with{" "}
            <b>
              {m.ticket_count} {m.ticket_count === 1 ? "ticket" : "tickets"}
            </b>{" "}
            that came through it, including every message, note and reply draft. It cannot be undone. The emails
            themselves stay in Gmail.
          </Alert>
          <TextInput
            label={`Type ${m.google_email} to confirm`}
            value={confirmEmail}
            onChange={(e) => setConfirmEmail(e.currentTarget.value)}
            autoComplete="off"
            data-autofocus
          />
          {remove.isError && <Alert color="red" p="xs">{remove.error.message}</Alert>}
          <Group justify="flex-end">
            <Button variant="default" onClick={() => setRemoving(false)}>
              Cancel
            </Button>
            <Button color="red" disabled={!confirmed} loading={remove.isPending} onClick={() => remove.mutate()}>
              Delete account and tickets
            </Button>
          </Group>
        </Stack>
      </Modal>
      {reconcile.isError && <Alert color="red" p="xs">{reconcile.error.message}</Alert>}
      {m.last_reconcile?.status === "ok" && m.last_reconcile.error && (
        <Alert color="yellow" p="xs">
          The last check {m.last_reconcile.error}
        </Alert>
      )}
      {importOlder.isError && <Alert color="red" p="xs">{importOlder.error.message}</Alert>}
      {saveDays.isError && <Alert color="red" p="xs">{saveDays.error.message}</Alert>}
      {importing && (
        <Alert color="blue" p="xs">
          Importing the last {m.backfill_days} days of mail. It starts within a minute and can take a few minutes; mail
          already here is skipped.
        </Alert>
      )}

      <Table.ScrollContainer minWidth={480}>
        <Table>
          <Table.Thead>
            <Table.Tr>
              <Table.Th>Address</Table.Th>
              <Table.Th>Store</Table.Th>
              <Table.Th />
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {m.addresses.map((a) => (
              <Table.Tr key={a.id}>
                <Table.Td>
                  {a.address} {a.is_default && <Badge size="xs" variant="light">default</Badge>}
                </Table.Td>
                <Table.Td>
                  <Select
                    placeholder="Choose a store"
                    data={storeOptions}
                    value={a.store_id ? String(a.store_id) : null}
                    onChange={(v) => setStore.mutate({ addressId: a.id, storeId: v ? Number(v) : null })}
                    w={240}
                  />
                </Table.Td>
                <Table.Td>{a.store_id === null && <Text c="red" size="sm">Unassigned</Text>}</Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      </Table.ScrollContainer>

      <Group gap="lg">
        <Text size="xs" c="dimmed">
          Last sync: {timeAgo(m.last_sync_at)}
          {m.last_sync_at && ` (${formatDateTime(m.last_sync_at)})`}
        </Text>
        {m.last_reconcile && (
          <Text size="xs" c={m.last_reconcile.recovered_count ? "red" : "dimmed"}>
            Last check: recovered {m.last_reconcile.recovered_count}
          </Text>
        )}
        <SyncErrorTag kind={m.last_sync_error_kind} detail={m.last_sync_error} />
      </Group>
    </Stack>
  );
}
