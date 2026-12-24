import {
  ActionIcon,
  Alert,
  AppShell,
  Avatar,
  Badge,
  Box,
  Button,
  Center,
  Divider,
  Group,
  Loader,
  Menu,
  NavLink,
  Select,
  Text,
  Tooltip,
  useComputedColorScheme,
  useMantineColorScheme,
} from "@mantine/core";
import {
  IconBook2,
  IconBuildingStore,
  IconChartBar,
  IconGauge,
  IconHistory,
  IconReportAnalytics,
  IconInbox,
  IconLayoutKanban,
  IconLayoutSidebarLeftCollapse,
  IconLayoutSidebarLeftExpand,
  IconLogout,
  IconMail,
  IconMessageReport,
  IconMenu2,
  IconMessages,
  IconMoon,
  IconSparkles,
  IconSun,
  IconUsers,
  IconX,
  type Icon,
} from "@tabler/icons-react";
import { useMediaQuery } from "@mantine/hooks";
import { useState } from "react";
import { Link, Navigate, Outlet, Route, Routes, useLocation } from "react-router";

import { api, ApiError, useMe, type User } from "./api";
import { ActiveStoreProvider, useActiveStore } from "./activeStore";
import Board from "./pages/Board";
import Ai from "./pages/Ai";
import Canned from "./pages/Canned";
import Emails from "./pages/Emails";
import Inbox from "./pages/Inbox";
import Kb from "./pages/Kb";
import Team from "./pages/Team";
import AuditLog from "./pages/AuditLog";
import PolicyChat from "./PolicyChat";
import SyncStatus from "./SyncStatus";
import { Agentation } from "agentation";
import Login from "./pages/Login";
import Reports from "./pages/Reports";
import Sla from "./pages/Sla";
import Stores from "./pages/Stores";
import TicketView from "./pages/TicketView";
import Users from "./pages/Users";

type Role = User["role"];
type NavItem = { to: string; label: string; icon: Icon; roles: Role[] };
type NavSection = { title: string; items: NavItem[] };

// Bug reports go to the desk's maintainer. Everyone here signs in with Google, so open a Gmail
// draft in a new tab rather than a mailto: link, which needs a desktop mail app to be set up.
const FEEDBACK_EMAIL = "nicepal.m@ramawaterfilter.com";
const FEEDBACK_URL = `https://mail.google.com/mail/?view=cm&fs=1&to=${encodeURIComponent(FEEDBACK_EMAIL)}&su=${encodeURIComponent("Phoenix Gravity bug report")}`;

const ALL: Role[] = ["admin", "manager", "executive"];
const STAFF: Role[] = ["admin", "manager"];
const ADMIN: Role[] = ["admin"];

const NAV_COLLAPSED_KEY = "desk.nav.collapsed";

function readNavCollapsed(): boolean {
  try {
    return localStorage.getItem(NAV_COLLAPSED_KEY) === "1";
  } catch {
    return false; // storage blocked (private mode, strict settings)
  }
}

const SECTIONS: NavSection[] = [
  {
    title: "Workspace",
    items: [
      { to: "/", label: "Tickets", icon: IconInbox, roles: ALL },
      { to: "/board", label: "Board", icon: IconLayoutKanban, roles: STAFF },
      { to: "/reports", label: "Reports", icon: IconChartBar, roles: STAFF },
      { to: "/admin/kb", label: "Knowledge base", icon: IconBook2, roles: ALL },
    ],
  },
  {
    title: "Admin",
    items: [
      { to: "/admin/emails", label: "Email accounts", icon: IconMail, roles: ADMIN },
      { to: "/admin/stores", label: "Stores", icon: IconBuildingStore, roles: ADMIN },
      { to: "/admin/canned", label: "Canned responses", icon: IconMessages, roles: ADMIN },
      { to: "/admin/ai", label: "AI assistant", icon: IconSparkles, roles: ADMIN },
      { to: "/admin/users", label: "People", icon: IconUsers, roles: ADMIN },
      { to: "/admin/team", label: "Team", icon: IconReportAnalytics, roles: ADMIN },
      { to: "/admin/sla", label: "SLA and alerts", icon: IconGauge, roles: ADMIN },
      { to: "/admin/audit", label: "Activity log", icon: IconHistory, roles: ADMIN },
    ],
  },
];

function initials(user: User): string {
  const base = (user.name || user.email).trim();
  const parts = base.split(/[\s@._-]+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "") + (parts[1]?.[0] ?? "")).toUpperCase() || "?";
}

function Brand() {
  const scheme = useComputedColorScheme("light");
  return (
    <img
      src="/logo.png"
      alt="Phoenix Gravity"
      // ponytail: navy mark on transparent bg — flip to white in dark mode so it shows on the dark header
      style={{ height: 40, display: "block", filter: scheme === "dark" ? "brightness(0) invert(1)" : undefined }}
    />
  );
}

function ColorSchemeToggle() {
  const { setColorScheme } = useMantineColorScheme();
  const scheme = useComputedColorScheme("light");
  const next = scheme === "dark" ? "light" : "dark";
  return (
    <ActionIcon
      variant="default"
      size="lg"
      radius="md"
      aria-label="Toggle colour scheme"
      onClick={() => setColorScheme(next)}
    >
      {scheme === "dark" ? <IconSun size={18} /> : <IconMoon size={18} />}
    </ActionIcon>
  );
}

function UserMenu({ user }: { user: User }) {
  const signOut = async () => {
    await api("/auth/logout", "POST");
    window.location.href = "/login"; // full reload drops every cached query
  };
  const roleColor = user.role === "admin" ? "brand" : user.role === "manager" ? "blue" : "gray";
  return (
    <Menu position="bottom-end" width={220} withArrow shadow="md">
      <Menu.Target>
        <Group gap="xs" style={{ cursor: "pointer" }}>
          <Avatar color="brand" radius="xl" size={34} variant="filled">
            {initials(user)}
          </Avatar>
        </Group>
      </Menu.Target>
      <Menu.Dropdown>
        <Menu.Label>
          <Text size="sm" fw={600} truncate>
            {user.name || user.email}
          </Text>
          <Group gap={6} mt={4}>
            <Badge size="xs" variant="light" color={roleColor}>
              {user.role}
            </Badge>
            <Text size="xs" c="dimmed" truncate>
              {user.email}
            </Text>
          </Group>
        </Menu.Label>
        <Menu.Divider />
        <Menu.Item leftSection={<IconLogout size={16} />} onClick={signOut}>
          Sign out
        </Menu.Item>
      </Menu.Dropdown>
    </Menu>
  );
}

/** Picks the store the inbox, board and reports show. Hidden when there is nothing to switch between. */
function StoreSwitcher({ fullWidth = false }: { fullWidth?: boolean }) {
  const { storeId, setStoreId, stores } = useActiveStore();
  if (stores.length <= 1) return null;
  return (
    <Select
      size="sm"
      w={fullWidth ? "100%" : 180}
      aria-label="Active store"
      leftSection={<IconBuildingStore size={16} />}
      value={storeId ? String(storeId) : "all"}
      onChange={(v) => setStoreId(v && v !== "all" ? Number(v) : null)}
      allowDeselect={false}
      data={[{ value: "all", label: "All stores" }, ...stores.map((s) => ({ value: String(s.id), label: s.name }))]}
    />
  );
}

function Shell({ user }: { user: User }) {
  const { pathname } = useLocation();
  const active = (to: string) => (to === "/" ? pathname === "/" : pathname.startsWith(to));
  const [collapsed, setCollapsed] = useState(readNavCollapsed);
  const toggleNav = () => {
    const next = !collapsed;
    setCollapsed(next);
    try {
      localStorage.setItem(NAV_COLLAPSED_KEY, next ? "1" : "0");
    } catch {
      // not persisted, the toggle still works for this page load
    }
  };
  // On a phone the navigation is a full-width menu that opens over the page and closes again
  // after a choice; the icon rail is a desktop idea and is ignored there.
  const isMobile = useMediaQuery("(max-width: 47.99em)") ?? false;
  const [menuOpen, setMenuOpen] = useState(false);
  const rail = collapsed && !isMobile;
  const navLabel = isMobile
    ? menuOpen
      ? "Close menu"
      : "Open menu"
    : collapsed
      ? "Expand navigation"
      : "Collapse navigation";

  return (
    <AppShell
      header={{ height: 60 }}
      navbar={{ width: rail ? 68 : 248, breakpoint: "sm", collapsed: { mobile: !menuOpen } }}
      padding={{ base: "sm", sm: "lg" }}
      styles={{
        main: { backgroundColor: "light-dark(var(--mantine-color-gray-0), var(--mantine-color-dark-9))" },
        navbar: { backgroundColor: "var(--mantine-color-body)" },
      }}
    >
      <AppShell.Header>
        <Group h="100%" px={{ base: "sm", sm: "lg" }} justify="space-between" wrap="nowrap">
          <Group gap="sm" wrap="nowrap">
            <ActionIcon
              variant="default"
              size="lg"
              radius="md"
              aria-label={navLabel}
              onClick={isMobile ? () => setMenuOpen((open) => !open) : toggleNav}
            >
              {isMobile ? (
                menuOpen ? (
                  <IconX size={18} />
                ) : (
                  <IconMenu2 size={18} />
                )
              ) : collapsed ? (
                <IconLayoutSidebarLeftExpand size={18} />
              ) : (
                <IconLayoutSidebarLeftCollapse size={18} />
              )}
            </ActionIcon>
            <Brand />
          </Group>
          <Group gap="sm" wrap="nowrap">
            <Box visibleFrom="md">
              <StoreSwitcher />
            </Box>
            <SyncStatus />
            <Button
              component="a"
              href={FEEDBACK_URL}
              target="_blank"
              rel="noopener noreferrer"
              variant="default"
              size="sm"
              radius="md"
              leftSection={<IconMessageReport size={16} />}
              visibleFrom="sm"
            >
              Report bug
            </Button>
            <ActionIcon
              component="a"
              href={FEEDBACK_URL}
              target="_blank"
              rel="noopener noreferrer"
              variant="default"
              size="lg"
              radius="md"
              aria-label="Report bug"
              hiddenFrom="sm"
            >
              <IconMessageReport size={18} />
            </ActionIcon>
            <ColorSchemeToggle />
            <UserMenu user={user} />
          </Group>
        </Group>
      </AppShell.Header>

      <AppShell.Navbar p={rail ? "xs" : "md"} style={{ overflowY: "auto" }}>
        {SECTIONS.map((section, index) => {
          const items = section.items.filter((i) => i.roles.includes(user.role));
          if (items.length === 0) return null;
          return (
            <Box key={section.title} mb="md">
              {rail ? (
                index > 0 && <Divider mb="md" />
              ) : (
                <Text size="xs" fw={700} c="dimmed" tt="uppercase" px="sm" mb={6} style={{ letterSpacing: 0.5 }}>
                  {section.title}
                </Text>
              )}
              {items.map((item) => {
                const isActive = active(item.to);
                return (
                  <Tooltip key={item.to} label={item.label} position="right" disabled={!rail}>
                    <NavLink
                      component={Link}
                      to={item.to}
                      onClick={() => setMenuOpen(false)}
                      label={rail ? undefined : item.label}
                      aria-label={item.label}
                      leftSection={<item.icon size={19} stroke={1.7} />}
                      styles={{
                        root: {
                          borderRadius: "var(--mantine-radius-md)",
                          marginBottom: 2,
                          ...(rail && { justifyContent: "center" }),
                          ...(isActive && {
                            backgroundColor:
                              "light-dark(var(--mantine-color-brand-0), color-mix(in srgb, var(--mantine-color-brand-6) 22%, transparent))",
                            color: "light-dark(var(--mantine-color-brand-8), var(--mantine-color-brand-2))",
                          }),
                        },
                        label: isActive ? { fontWeight: 600 } : undefined,
                        ...(rail && { section: { marginInlineEnd: 0 }, body: { display: "none" } }),
                      }}
                    />
                  </Tooltip>
                );
              })}
            </Box>
          );
        })}
      </AppShell.Navbar>

      <AppShell.Main>
        {/* No room in a small header: there the switcher sits on top of the pages it affects. */}
        {["/", "/board", "/reports"].includes(pathname) && (
          <Box hiddenFrom="md" mb="sm">
            <StoreSwitcher fullWidth />
          </Box>
        )}
        <Outlet />
      </AppShell.Main>
      <PolicyChat />
    </AppShell>
  );
}

export default function App() {
  const me = useMe();

  if (me.isPending) {
    return (
      <Center h="100vh">
        <Loader color="brand" />
      </Center>
    );
  }
  // 401 simply means "not signed in". Anything else is a real problem and must not look like a logout.
  if (me.isError && !(me.error instanceof ApiError && me.error.status === 401)) {
    return (
      <Center h="100vh">
        <Alert color="red" title="Cannot reach the server">
          Please check your connection and reload the page.
        </Alert>
      </Center>
    );
  }
  const user = me.data;

  return (
    <>
      {import.meta.env.DEV && <Agentation />}
      <Routes>
      <Route path="/login" element={user ? <Navigate to="/" replace /> : <Login />} />
      <Route element={
          user ? (
            <ActiveStoreProvider user={user}>
              <Shell user={user} />
            </ActiveStoreProvider>
          ) : (
            <Navigate to="/login" replace />
          )
        }
      >
        <Route index element={<Inbox />} />
        <Route path="tickets/:id" element={<TicketView />} />
        <Route path="admin/kb" element={<Kb />} /> {/* any signed-in user can view; edits gated inside */}
        {(user?.role === "manager" || user?.role === "admin") && (
          <>
            <Route path="board" element={<Board />} />
            <Route path="reports" element={<Reports />} />
          </>
        )}
        {user?.role === "admin" && (
          <>
            <Route path="admin/emails" element={<Emails />} />
            <Route path="admin/stores" element={<Stores />} />
            <Route path="admin/canned" element={<Canned />} />
            <Route path="admin/ai" element={<Ai />} />
            <Route path="admin/users" element={<Users />} />
            <Route path="admin/team" element={<Team />} />
            <Route path="admin/sla" element={<Sla />} />
            <Route path="admin/audit" element={<AuditLog />} />
          </>
        )}
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
    </>
  );
}
