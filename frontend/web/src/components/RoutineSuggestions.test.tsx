import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { api, type Routine, type RoutineSuggestions as Suggestions } from "../api";
import { defaultRoutine } from "./RoutineForm";
import { applySuggestion, RoutineSuggestions } from "./RoutineSuggestions";

const DATA: Suggestions = {
  window: { from: "2026-11-03", to: "2026-11-30", days: 26 },
  notes: ["Away or at home: the phone is (almost) never on the home network."],
  suggestions: [
    { id: "bedtime", field: "bedtime", current: "22:30", proposed: "00:45", n: 18, text: "The devices usually went quiet at 00:45." },
    { id: "week.wed.am", field: "week", day: "wed", half: "am", current: "away", proposed: "home", n: 4, text: "On 4 of 4 Wednesday mornings ..." },
  ],
};

function Harness({ seen }: { seen: Routine[] }) {
  const [r, setR] = useState(defaultRoutine());
  return <RoutineSuggestions profileId="p" value={r} person onChange={(x) => { setR(x); seen.push(x); }} />;
}

describe("RoutineSuggestions", () => {
  it("applies a suggestion to the form only, and hides what is already set", async () => {
    vi.spyOn(api, "routineSuggestions").mockResolvedValue(DATA);
    const put = vi.spyOn(api, "putRoutine");
    const seen: Routine[] = [];
    render(<Harness seen={seen} />);
    await screen.findByText(/Suggested from your last four weeks/);
    expect(screen.getByText("Wednesday morning")).toBeTruthy();
    expect(screen.getByText("Wednesday morning").parentElement?.textContent).toBe("Wednesday morning: Away → At home");
    fireEvent.click(screen.getByRole("button", { name: "Apply: Bedtime on school or work days 00:45" }));
    expect(seen.at(-1)!.bedtime).toBe("00:45");
    expect(put).not.toHaveBeenCalled();                                   // Save stores it, not Apply
    expect(screen.queryByRole("button", { name: /Apply: Bedtime/ })).toBeNull();
    expect(screen.getByText(/1 applied below: click Save/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Dismiss: Wednesday morning" }));
    expect(screen.queryByText("Wednesday morning")).toBeNull();
    expect(seen.at(-1)!.week.wed.am).toBe("away");
  });
  it("shows nothing when there is nothing to suggest or the call fails", async () => {
    vi.spyOn(api, "routineSuggestions").mockRejectedValue(new Error("403"));
    const { container } = render(<Harness seen={[]} />);
    await waitFor(() => expect(api.routineSuggestions).toHaveBeenCalled());
    expect(container.textContent).toBe("");
  });
  it("sets a half day of the week", () => {
    const r = applySuggestion(defaultRoutine(), DATA.suggestions[1]);
    expect(r.week.wed).toEqual({ am: "home", pm: "away" });
  });
});
