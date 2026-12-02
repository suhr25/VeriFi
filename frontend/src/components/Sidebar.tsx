import { useEffect, useState, type ReactNode } from "react";
import { ChevronDown, PanelLeftClose, PanelLeftOpen, X } from "lucide-react";
import { BrandMark } from "./Brand";
import { initials, sessionEnds } from "./UserMenu";
import type { SessionUser } from "../services/api";
import "./sidebar.css";
import { useDialogFocus } from "../lib/useDialogFocus";

export interface NavItem {
  id: string;
  label: string;
  icon: ReactNode;
  active?: boolean;
  badge?: ReactNode;
  sub?: boolean;
  onSelect?: () => void;
  /** A dropdown: clicking it shows or hides these items. */
  children?: NavItem[];
}

/** collapsible sections can be minimised from their heading; open state is remembered. */
export interface NavSection { id: string; label: string; items: NavItem[]; collapsible?: boolean }

const OPEN_KEY = "verifi.sidebar.open";

function readOpen(): Record<string, boolean> {
  try { return JSON.parse(localStorage.getItem(OPEN_KEY) || "{}") ?? {}; } catch { return {}; }
}

function useOpenState() {
  const [open, setOpen] = useState<Record<string, boolean>>(readOpen);
  const toggle = (id: string, fallback: boolean) => setOpen((prev) => {
    const next = { ...prev, [id]: !(prev[id] ?? fallback) };
    try { localStorage.setItem(OPEN_KEY, JSON.stringify(next)); } catch { /* private mode */ }
    return next;
  });
  return [open, toggle] as const;
}

const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);
export const TOGGLE_HINT = isMac ? "⌘B" : "Ctrl+B";

export function Sidebar({
  sections, collapsed, onToggle, mobileOpen, onCloseMobile, user, status,
}: {
  sections: NavSection[];
  collapsed: boolean;
  onToggle: () => void;
  mobileOpen: boolean;
  onCloseMobile: () => void;
  user: SessionUser;
  status: { tone: "teal" | "amber"; label: string };
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "b") { e.preventDefault(); onToggle(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onToggle]);

  const [open, toggleOpen] = useOpenState();
  const mobileRef = useDialogFocus<HTMLElement>(mobileOpen, onCloseMobile);
  const demo = user.kind === "demo";

  const renderItem = (item: NavItem): ReactNode => {
    if (item.children) {
      // A group holding the active page starts open; otherwise closed until clicked.
      const fallback = item.children.some((c) => c.active);
      const isOpen = open[item.id] ?? fallback;
      return <div className="sb-group" key={item.id}>
        <button type="button" className={`sb-item sb-group-toggle ${item.sub ? "sub" : ""}`} aria-expanded={isOpen}
          onClick={() => toggleOpen(item.id, fallback)} data-tip={item.label}>
          <span className="sb-item-icon">{item.icon}</span>
          <span className="sb-item-label">{item.label}</span>
          {item.badge != null && <span className="sb-badge">{item.badge}</span>}
          <ChevronDown size={14} className={`sb-chevron ${isOpen ? "open" : ""}`} aria-hidden="true" />
        </button>
        {isOpen && <div className="sb-group-items">{item.children.map(renderItem)}</div>}
      </div>;
    }
    return <button key={item.id} type="button" className={`sb-item ${item.active ? "active" : ""} ${item.sub ? "sub" : ""}`}
      onClick={item.onSelect} aria-current={item.active ? "page" : undefined} data-tip={item.label}>
      <span className="sb-item-icon">{item.icon}</span>
      <span className="sb-item-label">{item.label}</span>
      {item.badge != null && <span className="sb-badge">{item.badge}</span>}
    </button>;
  };
  return (
    <>
      <div className={`sb-overlay ${mobileOpen ? "show" : ""}`} onClick={onCloseMobile} aria-hidden="true" />
      <aside ref={mobileRef} role={mobileOpen?"dialog":undefined} aria-modal={mobileOpen||undefined} className={`sb ${collapsed ? "collapsed" : ""} ${mobileOpen ? "open" : ""}`} aria-label="Main navigation">
        <div className="sb-head">
          <button type="button" className="sb-logo" onClick={collapsed ? onToggle : undefined} tabIndex={collapsed ? 0 : -1}
            aria-label={collapsed ? `Expand sidebar (${TOGGLE_HINT})` : "VeriFi"} data-tip={collapsed ? `Expand · ${TOGGLE_HINT}` : undefined}>
            <span className="sb-logo-mark"><BrandMark size={32} /></span>
            <span className="sb-logo-expand" aria-hidden="true"><PanelLeftOpen size={18} /></span>
          </button>
          <div className="sb-word">
            <strong>Veri<span>Fi</span></strong>
            <small>Financial research</small>
          </div>
          <button type="button" className="sb-icon-btn sb-collapse" onClick={onToggle} aria-label={`Collapse sidebar (${TOGGLE_HINT})`} title={`Collapse · ${TOGGLE_HINT}`}>
            <PanelLeftClose size={17} />
          </button>
          <button type="button" className="sb-icon-btn sb-close" onClick={onCloseMobile} aria-label="Close navigation"><X size={18} /></button>
        </div>

        <nav className="sb-nav">
          {sections.map((section) => {
            const sectionOpen = !section.collapsible || (open[section.id] ?? true);
            return <div className="sb-section" key={section.id}>
              {section.collapsible
                ? <button type="button" className="sb-label sb-label-toggle" aria-expanded={sectionOpen} onClick={() => toggleOpen(section.id, true)}>
                    <span>{section.label}</span><ChevronDown size={12} className={`sb-chevron ${sectionOpen ? "open" : ""}`} aria-hidden="true" />
                  </button>
                : <span className="sb-label">{section.label}</span>}
              {sectionOpen && section.items.map(renderItem)}
            </div>;
          })}
        </nav>

        <div className="sb-foot" data-tip={demo ? "Guest" : user.name}>
          <span className={`sb-avatar ${demo ? "demo" : ""}`}>{demo ? "G" : initials(user.name)}</span>
          <div className="sb-foot-copy">
            <strong>{demo ? "Guest" : user.name}</strong>
            <small><i className={`sb-dot ${status.tone}`} />{demo ? `Session ends ${sessionEnds(user)}` : status.label}</small>
          </div>
        </div>
      </aside>
    </>
  );
}
