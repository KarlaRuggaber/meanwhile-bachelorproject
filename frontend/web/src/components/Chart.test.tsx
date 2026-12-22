import { render } from "@testing-library/react";
import { Chart, placeTooltip, withTooltipOnPage } from "./Chart";

// ECharts needs a real layout: a stand-in keeps what each chart is given and lets a test move the pointer onto it.
type FakeChart = {
  setOption: ReturnType<typeof vi.fn>; dispatchAction: ReturnType<typeof vi.fn>; zr: Record<string, () => void>;
};
const charts = vi.hoisted(() => [] as FakeChart[]);
vi.mock("echarts", () => ({
  connect: () => {},
  init: () => {
    const zr: Record<string, () => void> = {};
    const c = {
      setOption: vi.fn(), dispatchAction: vi.fn(), on: () => {}, resize: () => {}, dispose: () => {},
      getZr: () => ({ on: (event: string, f: () => void) => { zr[event] = f; } }), zr,
    };
    charts.push(c);
    return c;
  },
}));

beforeEach(() => { charts.length = 0; });

/** What the chart's tooltip shows now, from the option the chart last gave ECharts. */
const shown = (c: FakeChart) => (c.setOption.mock.lastCall![0].tooltip.formatter as () => string)();
const tip = (text: string) => ({ tooltip: { trigger: "axis", formatter: () => text } });

describe("chart tooltips", () => {
  it("go on the page, never wider than the screen, placed by the chart", () => {
    const formatter = () => "x";
    const place = () => [0, 0];
    const out = withTooltipOnPage({ tooltip: { trigger: "axis", formatter }, series: [] }, { place });
    expect(out.tooltip).toMatchObject({ trigger: "axis", formatter, appendTo: "body", position: place });
    expect((out.tooltip as { extraCssText: string }).extraCssText).toContain("max-width:calc(100vw - 16px)");
    expect(withTooltipOnPage({ tooltip: [{ trigger: "item" }] }).tooltip).toMatchObject([{ trigger: "item", appendTo: "body" }]);
    expect((withTooltipOnPage({ tooltip: { position: "top" } }, { place }).tooltip as { position: unknown }).position).toBe("top");
  });
  it("leave a chart without a tooltip as it is", () => {
    const option = { series: [] };
    expect(withTooltipOnPage(option)).toBe(option);
  });
  it("are put on the page by the Chart component", () => {
    render(<Chart option={tip("c")} height={100} ariaLabel="c" />);
    expect(charts[0].setOption.mock.lastCall![0].tooltip).toMatchObject({ appendTo: "body", position: expect.any(Function) });
    expect(shown(charts[0])).toBe("c");                  // not in a group: always its own tooltip
  });
  it("in a group, only the chart under the pointer shows its tooltip", () => {
    render(<>
      <Chart option={tip("a")} height={100} ariaLabel="a" group="g" />
      <Chart option={tip("b")} height={100} ariaLabel="b" group="g" />
    </>);
    const [a, b] = charts;
    a.zr.mousemove();
    expect([shown(a), shown(b)]).toEqual(["a", ""]);
    expect(a.dispatchAction).toHaveBeenCalledWith({ type: "hideTip" });   // what the group showed before goes
    b.zr.mousemove();
    expect([shown(a), shown(b)]).toEqual(["", "b"]);
    b.zr.globalout();
    expect([shown(a), shown(b)]).toEqual(["", ""]);
  });
});

describe("placeTooltip", () => {
  const screen = { width: 400, height: 800 };
  const box = { left: 20, top: 300, width: 360 };
  it("puts the tooltip right of and below the pointer where it fits", () => {
    expect(placeTooltip([100, 50], [120, 80], box, screen)).toEqual([116, 66]);
  });
  it("puts it left of the pointer at the chart's right edge, and keeps it within the chart", () => {
    expect(placeTooltip([300, 50], [120, 80], box, screen)).toEqual([164, 66]);
    expect(placeTooltip([200, 50], [300, 80], box, screen)).toEqual([0, 66]);   // fits on neither side: from the chart's left edge
  });
  it("keeps it on a phone's screen, where it used to start far left of it", () => {
    const phone = { width: 375, height: 700 };
    expect(placeTooltip([170, 60], [300, 120], { left: 36, top: 200, width: 300 }, phone)).toEqual([0, 76]);
    expect(placeTooltip([200, 50], [340, 80], { left: 36, top: 200, width: 300 }, phone)).toEqual([-28, 66]);   // wider than the chart: 8 px from the screen's edge
  });
  it("puts it above the pointer where it does not fit below on the screen, and keeps it on the screen", () => {
    expect(placeTooltip([100, 50], [120, 200], { ...box, top: 600 }, screen)).toEqual([116, -166]);
    expect(placeTooltip([100, 20], [120, 300], { ...box, top: 0 }, { width: 400, height: 320 })).toEqual([116, 12]);
  });
});
