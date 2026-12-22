import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import type { components } from "./api-schema"; // generated from the backend: npm run gen:api

export type User = components["schemas"]["UserOut"];
export type Store = components["schemas"]["StoreOut"];
export type Mailbox = components["schemas"]["MailboxOut"];
export type MailboxDetail = components["schemas"]["MailboxDetail"];
export type SupportAddress = components["schemas"]["SupportAddressOut"];
export type TicketListItem = components["schemas"]["TicketListItem"];
export type TicketList = components["schemas"]["TicketList"];
export type TicketDetail = components["schemas"]["TicketDetail"];
export type TicketMessage = components["schemas"]["MessageOut"];
export type TicketEvent = components["schemas"]["EventOut"];
export type Dashboard = components["schemas"]["Dashboard"];
export type Suggestion = components["schemas"]["SuggestionOut"];
export type KbDocument = components["schemas"]["KbDocumentOut"];
export type CannedResponse = components["schemas"]["CannedResponseOut"];
export type Report = components["schemas"]["Report"];
export type SlaPolicy = components["schemas"]["SlaPolicyOut"];
export type BusinessHours = components["schemas"]["BusinessHours"];
export type AlertSettings = components["schemas"]["AlertSettings"];

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    detail: string,
  ) {
    super(detail);
  }
}

export async function api<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const res = await fetch(`/api/v1${path}`, {
    method,
    headers: { "X-Requested-With": "desk", ...(body !== undefined && { "Content-Type": "application/json" }) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 204) return undefined as T;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "Please check the form and try again";
    throw new ApiError(res.status, data.code ?? "error", detail);
  }
  return data as T;
}

export const useMe = () => useQuery({ queryKey: ["me"], queryFn: () => api<User>("/me"), retry: false });
export const useStores = () => useQuery({ queryKey: ["stores"], queryFn: () => api<Store[]>("/stores") });
export const useUsers = (enabled = true) =>
  useQuery({ queryKey: ["users"], queryFn: () => api<User[]>("/users"), enabled });
export const useMailboxes = () =>
  useQuery({ queryKey: ["mailboxes"], queryFn: () => api<Mailbox[]>("/mailboxes") });
export const useMailbox = (id: number) =>
  useQuery({
    queryKey: ["mailbox", id],
    queryFn: () => api<MailboxDetail>(`/mailboxes/${id}`),
    // While an import is queued or running (backfilled_at is null), poll so the page shows it finish.
    refetchInterval: (q) => (q.state.data?.status === "active" && q.state.data.backfilled_at === null ? 5000 : false),
  });

// The API returns 50 tickets a page plus next_cursor; each further page is fetched on demand.
export const useTickets = (query: string) =>
  useInfiniteQuery({
    queryKey: ["tickets", query],
    queryFn: ({ pageParam }) =>
      api<TicketList>(`/tickets?${query}${pageParam ? `&cursor=${encodeURIComponent(pageParam)}` : ""}`),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined, // undefined = no more pages
    refetchInterval: 20000, // the inbox keeps itself fresh (every page already loaded)
  });
export const useTicket = (id: number) =>
  useQuery({
    queryKey: ["ticket", id],
    queryFn: () => api<TicketDetail>(`/tickets/${id}`),
    refetchInterval: 15000,
  });
export const useDashboard = () =>
  useQuery({ queryKey: ["dashboard"], queryFn: () => api<Dashboard>("/dashboard"), refetchInterval: 30000 });
export const useCanned = () =>
  useQuery({ queryKey: ["canned"], queryFn: () => api<CannedResponse[]>("/canned") });
export const useReport = (days: number, storeId: number | null) =>
  useQuery({
    queryKey: ["report", days, storeId],
    queryFn: () => api<Report>(`/reports?days=${days}${storeId ? `&store_id=${storeId}` : ""}`),
  });
export const useSuggestion = (ticketId: number) =>
  useQuery({
    queryKey: ["suggestion", ticketId],
    queryFn: () => api<Suggestion | null>(`/tickets/${ticketId}/suggestion`),
    // Suggestions are generated asynchronously; keep polling while one is still pending.
    refetchInterval: (q) => (q.state.data?.status === "pending" ? 5000 : false),
  });
