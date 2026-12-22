import { useState, type ReactNode } from "react";
import { Icon } from "./Icon";

type Props = {
  /** Always visible: what the hidden part is about (a title, key values, a count). */
  head: ReactNode;
  /** The detailed part (usually a chart): only rendered while open. */
  children: ReactNode;
  defaultOpen?: boolean;
  /** Open or closed as the page says (the day-by-day rows, for "Open all"); without it the section keeps its own state. */
  open?: boolean;
  /** Called with the new state when the reader opens or closes the section. */
  onOpenChange?: (open: boolean) => void;
  /** Anchor to scroll to (a flag's day opens and shows its chart). */
  id?: string;
  label: string;           // what is hidden, for the toggle's name: "Show <label>" / "Hide <label>"
  className?: string;
};

/** Click to expand: the detailed charts stay closed until asked for. The whole head toggles; the
 * pill at its end ("Show" / "Hide" with a chevron, ink when open) is the keyboard and screen-reader control. */
export function Collapsible({ head, children, defaultOpen = false, open, onOpenChange, id, label, className = "" }: Props) {
  const [ownOpen, setOwnOpen] = useState(defaultOpen);
  const isOpen = open ?? ownOpen;
  const toggle = () => {
    if (open === undefined) setOwnOpen(!isOpen);
    onOpenChange?.(!isOpen);
  };
  return (
    <div id={id} className={`collapsible ${isOpen ? "is-open" : ""} ${className}`}>
      <div className="collapsible-head" onClick={toggle}>
        <div className="collapsible-title">{head}</div>
        <button type="button" className={`chip collapsible-toggle${isOpen ? " chip-on" : ""}`} aria-expanded={isOpen}
          aria-label={`${isOpen ? "Hide" : "Show"} ${label}`} title={`${isOpen ? "Hide" : "Show"} ${label}`}>
          <span>{isOpen ? "Hide" : "Show"}</span>
          <Icon name="chevron" size={14} className="collapsible-chevron" />
        </button>
      </div>
      {isOpen && <div className="collapsible-body">{children}</div>}
    </div>
  );
}
