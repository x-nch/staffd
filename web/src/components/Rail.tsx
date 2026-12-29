import { NavLink } from "react-router-dom";
import {
  BriefcaseBusiness,
  LayoutList,
  MessageSquare,
  Mic,
  Network,
  Server,
  Settings,
  SquarePen,
  Waypoints,
  type LucideIcon,
} from "lucide-react";
import { API_HOST, api } from "../api";
import { useResource } from "../lib/hooks";

interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  end?: boolean;
}

const NAV_ITEMS: readonly NavItem[] = [
  { to: "/", label: "Jobs", icon: LayoutList, end: true },
  { to: "/run", label: "New run", icon: SquarePen },
  { to: "/chat", label: "Chat", icon: MessageSquare },
  { to: "/system", label: "System", icon: Server },
  { to: "/graph", label: "Graph", icon: Network },
  { to: "/crm", label: "CRM", icon: BriefcaseBusiness },
  { to: "/a2a", label: "A2A", icon: Waypoints },
  { to: "/voice", label: "Voice", icon: Mic },
  { to: "/settings", label: "Settings", icon: Settings },
];

type HealthState = "ok" | "down" | "pending";

export function Rail() {
  const health = useResource((signal) => api.health(signal), [], { pollMs: 30000 });
  const state: HealthState =
    health.error !== null ? "down" : health.data !== null ? "ok" : "pending";
  const healthLabel =
    health.error !== null
      ? `staffd unreachable at ${API_HOST} - ${health.error}`
      : health.data !== null
        ? `staffd online at ${API_HOST} - ${health.data.staff.length} staff agents`
        : `checking staffd at ${API_HOST}…`;

  return (
    <nav className="rail" aria-label="Primary">
      <div className="rail__brand">
        staff<span>d</span>
      </div>
      <div className="rail__nav">
        {NAV_ITEMS.map(({ to, label, icon: Icon, end }) => (
          <NavLink
            key={to}
            to={to}
            end={end}
            className={({ isActive }) => `rail__link${isActive ? " rail__link--active" : ""}`}
            data-label={label}
            aria-label={label}
          >
            <Icon size={18} strokeWidth={1.8} aria-hidden="true" />
          </NavLink>
        ))}
      </div>
      <div
        className={`rail__health rail__health--${state}`}
        data-label={healthLabel}
        role="status"
        aria-label={healthLabel}
      />
    </nav>
  );
}

export function BottomNav() {
  return (
    <nav className="bottom-nav" aria-label="Bottom navigation">
      {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
        <NavLink
          key={to}
          to={to}
          end={to === "/"}
          className={({ isActive }) => `bottom-nav__item${isActive ? " bottom-nav__item--active" : ""}`}
        >
          <Icon size={18} strokeWidth={1.8} aria-hidden="true" />
          <span className="bottom-nav__label">{label}</span>
        </NavLink>
      ))}
    </nav>
  );
}
