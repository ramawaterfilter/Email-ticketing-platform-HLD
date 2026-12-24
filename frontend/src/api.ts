import { keepPreviousData, useQuery } from "@tanstack/react-query";
import type { components } from "./api-schema"; // generated from the backend: npm run gen:api

export type User = components["schemas"]["UserOut"];
export type Store = components["schemas"]["StoreOut"];
export type Mailbox = components["schemas"]["MailboxOut"];
export type MailboxDetail = components["schemas"]["MailboxDetail"];
export type SupportAddress = components["schemas"]["SupportAddressOut"];
export type TicketListItem = components["schemas"]["TicketListItem"];
export type TicketList = components["schemas"]["TicketList"];
export type TicketAccount = components["schemas"]["TicketAccount"];
export type TicketDetail = components["schemas"]["TicketDetail"];
export type TicketMessage = components["schemas"]["MessageOut"];
export type TicketEvent = components["schemas"]["EventOut"];
export type Dashboard = components["schemas"]["Dashboard"];
export type Suggestion = components["schemas"]["SuggestionOut"];
export type ThreadSummary = components["schemas"]["ThreadSummary"];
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
export const useTicketAccounts = () =>
  useQuery({ queryKey: ["ticket-accounts"], queryFn: () => api<TicketAccount[]>("/ticket-accounts") });
export const useMailboxes = () =>
  useQuery({ queryKey: ["mailboxes"], queryFn: () => api<Mailbox[]>("/mailboxes") });
export const useMailbox = (id: number) =>
  useQuery({
    queryKey: ["mailbox", id],
    queryFn: () => api<MailboxDetail>(`/mailboxes/${id}`),
    // While an import is queued or running (backfilled_at is null), poll so the page shows it finish.
    refetchInterval: (q) => (q.state.data?.status === "active" && q.state.data.backfilled_at === null ? 5000 : false),
  });

// The API returns 50 tickets a page plus next_cursor, the cursor that fetches the page after it.
export const TICKETS_PER_PAGE = 50;
export const useTickets = (query: string, cursor: string | null) =>
  useQuery({
    queryKey: ["tickets", query, cursor],
    queryFn: () => api<TicketList>(`/tickets?${query}${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`),
    placeholderData: keepPreviousData, // keep the current page on screen while the next one loads
    refetchInterval: 20000, // the inbox keeps itself fresh
  });
export const useTicket = (id: number) =>
  useQuery({
    queryKey: ["ticket", id],
    queryFn: () => api<TicketDetail>(`/tickets/${id}`),
    refetchInterval: 15000,
  });
export const useDashboard = (storeId: number | null = null) =>
  useQuery({
    queryKey: ["dashboard", storeId],
    queryFn: () => api<Dashboard>(`/dashboard${storeId ? `?store_id=${storeId}` : ""}`),
    refetchInterval: 30000,
  });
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

/** The AI's bullet summary of a thread. `version` changes when a mail joins the thread, which asks
 * for a new one; otherwise the server answers with the copy it saved. */
export const useThreadSummary = (ticketId: number, version: string) =>
  useQuery({
    queryKey: ["thread-summary", ticketId, version],
    queryFn: () => api<ThreadSummary | null>(`/tickets/${ticketId}/summary`, "POST"),
    placeholderData: keepPreviousData, // the old summary stays on screen while the new one is written
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    retry: false, // each try is a paid AI call; the card has its own button
  });
