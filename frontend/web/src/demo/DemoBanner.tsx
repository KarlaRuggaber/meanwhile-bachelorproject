import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { demo, NOTICE_EVENT } from "./demoApi";
import "./demo.css";

/** The bar at the top of every page of the demo, also while scrolling (process/DemoPortal.md, 4.7), with the notice
 *  after a change the demo cannot recompute (4.4). */
export default function DemoBanner() {
  const [notice, setNotice] = useState<string | null>(null);
  const bar = useRef<HTMLDivElement>(null);

  // its height as --demo-banner-h: the app bar and the assistant start right below it (demo.css); on a phone the
  // text takes two lines, without its last sentence (the role picker says it too)
  useLayoutEffect(() => {
    const el = bar.current, root = document.documentElement;
    if (!el) return;
    const set = () => root.style.setProperty("--demo-banner-h", `${el.offsetHeight}px`);
    set();
    const ro = new ResizeObserver(set);
    ro.observe(el);
    return () => { ro.disconnect(); root.style.removeProperty("--demo-banner-h"); };
  }, []);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const show = (e: Event) => {
      setNotice((e as CustomEvent<string>).detail);
      clearTimeout(timer);
      timer = setTimeout(() => setNotice(null), 9000);
    };
    window.addEventListener(NOTICE_EVENT, show);
    return () => { window.removeEventListener(NOTICE_EVENT, show); clearTimeout(timer); };
  }, []);

  const reset = () => {
    if (!window.confirm("Reset the demo? Your notes, care plan changes and flags marked as seen are removed from this browser.")) return;
    demo().reset();
    window.location.reload();
  };

  return (
    <div ref={bar} className="demo-banner" role="region" aria-label="Demo">
      <div className="demo-banner-row">
        <span><strong>Demo</strong> with scripted personas. No real people, no live data.<span className="demo-banner-more"> Changes stay in this browser.</span></span>
        <button type="button" className="link small" onClick={reset}>Reset demo</button>
      </div>
      {notice && <span className="demo-notice" role="status">{notice}</span>}
    </div>
  );
}
