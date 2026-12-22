import { useEffect, useRef, useState } from "react";
import * as echarts from "echarts";
import { FONT } from "../theme";

type Props = {
  option: echarts.EChartsCoreOption;
  height: number;
  onClick?: (p: echarts.ECElementEvent) => void;
  ariaLabel: string;
  group?: string;          // charts in one group share the hover line; the one under the pointer shows its tooltip
  /**
   * Phones: show only the last `visible` of `total` days and let the reader drag sideways for the
   * rest (x axis only; vertical page scrolling keeps working). `hint` adds the one-line hint below.
   */
  scroll?: { visible: number; total: number; hint?: boolean };
};

/** Below this chart width the scroll window applies. */
export const SCROLL_BELOW = 600;

/** The dataZoom that shows the last `visible` of `total` days, dragged with a finger or the mouse. */
export function scrollZoom(visible: number, total: number) {
  const start = Math.max(0, 100 - (100 * visible) / Math.max(total, 1));
  return [{ type: "inside", xAxisIndex: "all", start, end: 100, zoomLock: true,
    zoomOnMouseWheel: false, moveOnMouseWheel: false, moveOnMouseMove: true, preventDefaultMouseMove: false }];
}

const GAP = 16;    // between the pointer and the tooltip
const EDGE = 8;    // between the tooltip and the edge of the screen

type Tooltip = { formatter?: unknown; position?: unknown; extraCssText?: string; [k: string]: unknown };
type TooltipPosition = (point: number[], params: unknown, dom: unknown, rect: unknown, size: { contentSize: number[] }) => number[];

/**
 * The tooltip goes on the page (document.body), not into the chart's box: `.chart` clips what sticks out of it (so the
 * chart stays inside its card while the assistant panel is dragged), and a tooltip inside it was cut off at the edges.
 * It is never wider than the screen (long lines wrap on a phone). `place` positions it (unless the chart does);
 * `shows`, for a chart in a group, says whether this chart's tooltip shows at all.
 */
export function withTooltipOnPage(option: echarts.EChartsCoreOption, { place, shows }: { place?: TooltipPosition; shows?: () => boolean } = {}): echarts.EChartsCoreOption {
  const t = option.tooltip;
  if (!t) return option;
  const onPage = (x: Tooltip): Tooltip => {
    const f = x.formatter;
    return {
      ...x, appendTo: "body",
      extraCssText: `${x.extraCssText ?? ""};max-width:calc(100vw - ${2 * EDGE}px);white-space:normal`,
      ...(place && x.position === undefined ? { position: place } : {}),
      // an empty tooltip is not shown (all charts in a group give their tooltip as a function)
      ...(shows && typeof f === "function" ? { formatter: (...a: unknown[]) => (shows() ? f(...a) : "") } : {}),
    };
  };
  return { ...option, tooltip: Array.isArray(t) ? t.map(onPage) : onPage(t as Tooltip) };
}

/**
 * Where a tooltip goes, in the chart's coordinates. Across: right of the pointer, or left of it where that does not fit
 * in the chart, and kept within the chart (within the screen if it is wider than the chart). Down: below the pointer,
 * or above it where that does not fit on the screen, and kept on the screen. `box` is the chart on the screen.
 */
export function placeTooltip([px, py]: number[], [w, h]: number[], box: { left: number; top: number; width: number },
  screen: { width: number; height: number }): [number, number] {
  const [minX, maxX] = w <= box.width ? [0, box.width - w] : [EDGE - box.left, screen.width - EDGE - w - box.left];
  const x = Math.max(minX, Math.min(px + GAP + w <= box.width ? px + GAP : px - GAP - w, maxX));
  const sy = box.top + py;                               // the pointer on the screen
  const fitsBelow = sy + GAP + h <= screen.height - EDGE;
  const fitsAbove = sy - GAP - h >= EDGE;
  const below = fitsBelow || (!fitsAbove && screen.height - sy >= sy);
  const y = Math.max(EDGE - box.top, Math.min(below ? py + GAP : py - GAP - h, screen.height - EDGE - h - box.top));
  return [x, y];
}

/** Per group: the chart the pointer is on, the only one of the group that shows its tooltip. */
const pointerOn = new Map<string, echarts.ECharts>();

/** Thin ECharts wrapper: one instance per mount, resized with its container. */
export function Chart({ option, height, onClick, ariaLabel, group, scroll }: Props) {
  const el = useRef<HTMLDivElement>(null);
  const inst = useRef<echarts.ECharts | null>(null);
  const clickRef = useRef(onClick);
  clickRef.current = onClick;
  const [narrow, setNarrow] = useState(false);

  useEffect(() => {
    if (!el.current) return;
    const c = echarts.init(el.current, undefined, { renderer: "svg" });
    inst.current = c;
    if (group) {
      c.group = group;
      echarts.connect(group);
      // Every chart of the group would show its tooltip with the shared hover line, each on top of the others.
      // Only the chart under the pointer shows it. When the pointer comes to another chart of the group, all
      // tooltips of the group hide first, so that none keeps what it showed for the chart before.
      c.getZr().on("mousemove", () => {
        if (pointerOn.get(group) === c) return;
        pointerOn.set(group, c);
        c.dispatchAction({ type: "hideTip" });
      });
      c.getZr().on("globalout", () => { if (pointerOn.get(group) === c) pointerOn.delete(group); });
    }
    c.on("click", (p) => clickRef.current?.(p as echarts.ECElementEvent));
    // When the panel opens or closes, the page takes its new width at once and fades in: redraw once.
    // While the panel edge or the window is dragged, the size changes every frame: the chart is
    // clipped meanwhile and morphs to the new size once the container has settled.
    let timer = 0;
    let first = true;
    setNarrow(el.current.clientWidth < SCROLL_BELOW);
    const ro = new ResizeObserver(() => {
      if (el.current) setNarrow(el.current.clientWidth < SCROLL_BELOW);
      if (first) { first = false; return; }          // initial observation: already sized by init
      window.clearTimeout(timer);
      if (document.documentElement.classList.contains("page-reflowing")) {
        c.resize();                                   // panel opened/closed: redraw once, under the fade
        return;
      }
      timer = window.setTimeout(() => {
        const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
        c.resize(reduce ? undefined : { animation: { duration: 260, easing: "cubicOut" } });
      }, 90);
    });
    ro.observe(el.current);
    return () => {
      window.clearTimeout(timer); ro.disconnect();
      if (group && pointerOn.get(group) === c) pointerOn.delete(group);
      c.dispose(); inst.current = null;
    };
  }, []);

  const scrolls = !!scroll && narrow && scroll.total > scroll.visible;
  useEffect(() => {
    const place: TooltipPosition = (point, _params, _dom, _rect, size) => {
      const box = el.current?.getBoundingClientRect();
      return box ? placeTooltip(point, size.contentSize, box, { width: document.documentElement.clientWidth, height: window.innerHeight }) : point;
    };
    const shows = group ? () => pointerOn.get(group) === inst.current : undefined;
    inst.current?.setOption({ textStyle: { fontFamily: FONT.sans }, ...withTooltipOnPage(option, { place, shows }),
      ...(scrolls ? { dataZoom: scrollZoom(scroll!.visible, scroll!.total) } : {}) }, { notMerge: true });
  }, [option, scrolls, scroll?.visible, scroll?.total]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <>
      <div ref={el} className={`chart${scrolls ? " chart-scroll" : ""}`} style={{ height, width: "100%" }} role="img" aria-label={ariaLabel} />
      {scrolls && scroll!.hint && <p className="chart-drag-hint">Showing the last {scroll!.visible} days. Drag the chart sideways for earlier days.</p>}
    </>
  );
}
