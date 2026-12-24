/** @vitest-environment jsdom */
import { expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { GeneralSettings } from "./GeneralSettings";
import { DEFAULT_PROJECT_SETTINGS } from "../../shared/constants/config";
import type { Project } from "../../shared/types";
import en from "../../shared/i18n/locales/en/settings.json";
import fr from "../../shared/i18n/locales/fr/settings.json";
import ptBR from "../../shared/i18n/locales/pt-BR/settings.json";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const base = DEFAULT_PROJECT_SETTINGS as unknown as Project["settings"];

function renderSettings(settings: Project["settings"] = base) {
  const setSettings = vi.fn();
  const project: Project = {
    id: "1",
    name: "Alpha",
    path: "/p",
    autoBuildPath: ".auto-claude",
    settings,
    createdAt: new Date(),
    updatedAt: new Date(),
  };
  const view = render(
    <GeneralSettings
      project={project}
      settings={settings}
      setSettings={setSettings}
      versionInfo={null}
      isCheckingVersion={false}
      isUpdating={false}
      handleInitialize={vi.fn()}
    />,
  );
  return { setSettings, ...view };
}

it("shows no project notification switches, only the pointer to Preferences", () => {
  renderSettings();
  for (const label of [
    "On Task Complete",
    "On Task Failed",
    "On Review Needed",
    "Sound",
  ]) {
    expect(screen.queryByText(label)).not.toBeInTheDocument();
  }
  expect(
    screen.getByText("projectSections.general.notificationsHint"),
  ).toBeInTheDocument();
});

it("groups the toggles under Agents and Pull requests with closed disclosures", () => {
  const { container } = renderSettings();
  expect(
    screen.getByRole("heading", {
      name: "projectSections.general.groups.agents",
    }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("heading", {
      name: "projectSections.general.groups.pullRequests",
    }),
  ).toBeInTheDocument();
  const details = Array.from(container.querySelectorAll("details"));
  expect(details).toHaveLength(5);
  for (const d of details) expect(d.open).toBe(false);
  expect(details[0]).toHaveTextContent("claude.ai/code");
  expect(details[1]).toHaveTextContent("GitHub Copilot Coding Agent");
  expect(details[2]).toHaveTextContent("opens a pull request");
  expect(details[3]).toHaveTextContent("APPROVED");
  expect(details[4]).toHaveTextContent(
    "projectSections.general.prReviewerCopilotRulesetHelp",
  );
  expect(details[4]).not.toHaveTextContent(
    "Who must approve before auto-merge.",
  );
});

it("keeps every control bound to its original setting", () => {
  const { setSettings } = renderSettings({ ...base, autoPr: true });
  const switches = screen.getAllByRole("switch");
  expect(switches).toHaveLength(5);
  const expected: [string, boolean][] = [
    ["useClaudeMd", false],
    ["remoteControlByDefault", true],
    ["delegateByDefault", true],
    ["autoPr", false],
    ["autoMerge", true],
  ];
  switches.forEach((sw, i) => {
    fireEvent.click(sw);
    const [key, value] = expected[i];
    expect(setSettings).toHaveBeenLastCalledWith(
      expect.objectContaining({ [key]: value }),
    );
  });
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "any" } });
  expect(setSettings).toHaveBeenLastCalledWith(
    expect.objectContaining({ prReviewer: "any" }),
  );
});

it.each([
  ["en", en],
  ["fr", fr],
  ["pt-BR", ptBR],
])("%s has the General section texts", (_locale, messages) => {
  const g = messages.projectSections.general as Record<string, unknown> & {
    groups: Record<string, string>;
  };
  for (const text of [
    g.notificationsHint,
    g.whatThisDoes,
    g.groups.agents,
    g.groups.pullRequests,
  ]) {
    expect(String(text).trim()).not.toBe("");
  }
});
