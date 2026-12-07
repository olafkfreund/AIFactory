/** @vitest-environment jsdom */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import "../../../shared/i18n";
import type {
  CreateServiceKeyResponse,
  IPCResult,
  ServiceKeySummary,
} from "../../../shared/types";
import { ServiceKeysSettings } from "./ServiceKeysSettings";

const rawKey = "acw_one_time_test_secret_sentinel";
const summary: ServiceKeySummary = {
  id: "key-1",
  name: "Registry sync",
  scopes: ["registry:read", "grants:read"],
  key_preview: "acw_stub",
  created_by: "user-1",
  created_at: "2026-12-07T12:00:00",
  expires_at: "2027-03-07T12:00:00",
  last_used_at: null,
};
const created = { success: true, data: { ...summary, key: rawKey } };
const api = {
  listServiceKeys: vi.fn(),
  createServiceKey: vi.fn(),
  revokeServiceKey: vi.fn(),
};

beforeEach(() => {
  vi.resetAllMocks();
  api.listServiceKeys.mockResolvedValue({ success: true, data: [summary] });
  api.createServiceKey.mockResolvedValue(created);
  api.revokeServiceKey.mockResolvedValue({ success: true });
  vi.stubGlobal("API", api);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function fillForm() {
  await screen.findByText("acw_stub…");
  fireEvent.change(screen.getByLabelText("Name"), {
    target: { value: "Registry sync" },
  });
  expect(
    screen.getByRole("button", { name: "Create service key" }),
  ).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", { name: "registry:read" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "grants:read" }));
}

function submit() {
  fireEvent.click(screen.getByRole("button", { name: "Create service key" }));
}

it("prompts for an organization ID without calling the API", () => {
  render(<ServiceKeysSettings orgId=" " />);
  expect(
    screen.getByText("Enter an organization ID above to manage service keys."),
  ).toBeVisible();
  expect(api.listServiceKeys).not.toHaveBeenCalled();
  expect(api.createServiceKey).not.toHaveBeenCalled();
  expect(api.revokeServiceKey).not.toHaveBeenCalled();
});

it("validates expiry, creates with checked scopes and discloses the raw key only in the copy panel", async () => {
  const storage = vi.spyOn(Storage.prototype, "setItem");
  const logs = (["log", "info", "debug", "warn", "error"] as const).map(
    (level) => vi.spyOn(console, level),
  );
  const writeText = vi.fn().mockResolvedValue(undefined);
  const originalClipboard = Object.getOwnPropertyDescriptor(
    navigator,
    "clipboard",
  );
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText },
  });

  try {
    render(<ServiceKeysSettings orgId="org-1" />);
    await fillForm();
    const expiry = screen.getByRole("spinbutton", {
      name: "Expires in (days)",
    });
    expect(expiry).toHaveValue(90);
    for (const invalid of ["0", "366", "1.5", ""]) {
      fireEvent.change(expiry, { target: { value: invalid } });
      expect(
        screen.getByRole("button", { name: "Create service key" }),
      ).toBeDisabled();
    }
    fireEvent.change(expiry, { target: { value: "30" } });
    submit();
    expect(api.createServiceKey).toHaveBeenCalledExactlyOnceWith("org-1", {
      name: "Registry sync",
      scopes: ["registry:read", "grants:read"],
      expires_in_days: 30,
    });
    expect(await screen.findByDisplayValue(rawKey)).toBeVisible();
    const list = screen.getByRole("list", { name: "Service keys" });
    expect(within(list).getByText("acw_stub…")).toBeVisible();
    expect(list).not.toHaveTextContent(rawKey);
    expect(within(list).queryByDisplayValue(rawKey)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Copy service key" }));
    expect(writeText).toHaveBeenCalledExactlyOnceWith(rawKey);
    expect(await screen.findByText("Copied")).toBeVisible();
    fireEvent.click(
      screen.getByRole("button", { name: "Close key disclosure" }),
    );
    expect(screen.queryByDisplayValue(rawKey)).not.toBeInTheDocument();

    expect(JSON.stringify(storage.mock.calls)).not.toContain(rawKey);
    expect(JSON.stringify(localStorage)).not.toContain(rawKey);
    expect(JSON.stringify(sessionStorage)).not.toContain(rawKey);
    expect(JSON.stringify(logs.flatMap((log) => log.mock.calls))).not.toContain(
      rawKey,
    );
  } finally {
    if (originalClipboard)
      Object.defineProperty(navigator, "clipboard", originalClipboard);
    else Reflect.deleteProperty(navigator, "clipboard");
  }
});

it("requires confirmation to revoke a key", async () => {
  render(<ServiceKeysSettings orgId="org-1" />);
  await screen.findByText("acw_stub…");

  const revoke = screen.getByRole("button", { name: "Revoke service key" });
  fireEvent.click(revoke);
  expect(api.revokeServiceKey).not.toHaveBeenCalled();
  fireEvent.click(
    within(screen.getByRole("alertdialog")).getByRole("button", {
      name: "Cancel",
    }),
  );
  expect(api.revokeServiceKey).not.toHaveBeenCalled();

  fireEvent.click(revoke);
  fireEvent.click(
    within(screen.getByRole("alertdialog")).getByRole("button", {
      name: "Revoke service key",
    }),
  );
  expect(api.revokeServiceKey).toHaveBeenCalledExactlyOnceWith(
    "org-1",
    "key-1",
  );
  await waitFor(() =>
    expect(screen.queryByText("acw_stub…")).not.toBeInTheDocument(),
  );
});

it("clears the disclosed key on organization switch and unmount", async () => {
  const { rerender, unmount } = render(<ServiceKeysSettings orgId="org-1" />);
  await fillForm();
  submit();
  expect(await screen.findByDisplayValue(rawKey)).toBeVisible();

  rerender(<ServiceKeysSettings orgId="org-2" />);
  expect(screen.queryByDisplayValue(rawKey)).not.toBeInTheDocument();
  await waitFor(() =>
    expect(api.listServiceKeys).toHaveBeenLastCalledWith("org-2"),
  );
  await fillForm();
  submit();
  expect(await screen.findByDisplayValue(rawKey)).toBeVisible();
  unmount();
  render(<ServiceKeysSettings orgId="org-2" />);
  await screen.findByText("acw_stub…");
  expect(screen.queryByDisplayValue(rawKey)).not.toBeInTheDocument();
});

it("discards a create response that arrives after an organization switch", async () => {
  let finish: (result: IPCResult<CreateServiceKeyResponse>) => void = () => {};
  const pending = new Promise<IPCResult<CreateServiceKeyResponse>>(
    (resolve) => {
      finish = resolve;
    },
  );
  api.createServiceKey.mockReturnValueOnce(pending);
  const { rerender } = render(<ServiceKeysSettings orgId="org-1" />);
  await fillForm();
  submit();

  rerender(<ServiceKeysSettings orgId="org-2" />);
  await screen.findByText("acw_stub…");
  await act(async () => {
    finish(created);
    await pending;
  });
  expect(screen.queryByDisplayValue(rawKey)).not.toBeInTheDocument();
  expect(api.listServiceKeys.mock.calls).toEqual([["org-1"], ["org-2"]]);
});

it("shows a service key permission error inline", async () => {
  api.createServiceKey.mockResolvedValueOnce({
    success: false,
    error: "Organization admin role required",
  });
  render(<ServiceKeysSettings orgId="org-1" />);
  await fillForm();
  submit();
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Organization admin role required",
  );
});

it("loads keys once after the organization id stops changing", async () => {
  const { rerender } = render(<ServiceKeysSettings orgId="o" />);
  rerender(<ServiceKeysSettings orgId="or" />);
  rerender(<ServiceKeysSettings orgId="org" />);
  await screen.findByText("acw_stub…");
  expect(api.listServiceKeys.mock.calls).toEqual([["org"]]);
});
