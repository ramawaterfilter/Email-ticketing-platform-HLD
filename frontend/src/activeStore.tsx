import { createContext, useContext, useState, type ReactNode } from "react";

import { type Store, type User, useStores } from "./api";

type Ctx = { storeId: number | null; setStoreId: (id: number | null) => void; stores: Store[] };
const ActiveStore = createContext<Ctx>({ storeId: null, setStoreId: () => {}, stores: [] });
const KEY = "activeStoreId";

/** The store picked in the header, which scopes the inbox, board and reports. null = all stores. */
export function ActiveStoreProvider({ user, children }: { user: User; children: ReactNode }) {
  const all = useStores();
  // Executives limited to some stores only switch between those; everyone else gets all of them.
  const limited = user.role === "executive" && user.store_ids.length > 0;
  const stores = (all.data ?? []).filter((s) => !limited || user.store_ids.includes(s.id));

  const [saved, setSaved] = useState<number | null>(() => Number(localStorage.getItem(KEY)) || null);
  const setStoreId = (id: number | null) => {
    if (id === null) localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, String(id));
    setSaved(id);
  };
  // A remembered store that is gone, or that there is no switcher for, must not filter unseen.
  const valid = !all.data || (stores.length > 1 && stores.some((s) => s.id === saved));
  return (
    <ActiveStore.Provider value={{ storeId: valid ? saved : null, setStoreId, stores }}>{children}</ActiveStore.Provider>
  );
}

export const useActiveStore = () => useContext(ActiveStore);
