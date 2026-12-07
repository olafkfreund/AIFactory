import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type SubmitEvent,
} from "react";
import { useTranslation } from "react-i18next";
import type { ServiceKeyScope, ServiceKeySummary } from "../../../shared/types";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../../ui/alert-dialog";
import { Button } from "../../ui/button";
import { Input } from "../../ui/input";
import { SettingsSection } from "../SettingsSection";

const scopes = [
  "registry:read",
  "grants:read",
] as const satisfies readonly ServiceKeyScope[];

export const LIST_DELAY_MS = 400;

export function ServiceKeysSettings({ orgId }: { orgId: string }) {
  const { t } = useTranslation("settings", {
    keyPrefix: "sections.serviceKeys",
  });
  const id = orgId.trim();

  return (
    <SettingsSection title={t("title")} description={t("description")}>
      {id ? (
        <OrganizationServiceKeys key={id} orgId={id} />
      ) : (
        <p className="text-sm text-muted-foreground">{t("noOrg")}</p>
      )}
    </SettingsSection>
  );
}

function OrganizationServiceKeys({ orgId }: { orgId: string }) {
  const { t } = useTranslation("settings", {
    keyPrefix: "sections.serviceKeys",
  });
  const [keys, setKeys] = useState<ServiceKeySummary[]>();
  const [name, setName] = useState("");
  const [selectedScopes, setSelectedScopes] = useState<ServiceKeyScope[]>([]);
  const [expires, setExpires] = useState("90");
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [revealedKey, setRevealedKey] = useState<string>();
  const [revokeTarget, setRevokeTarget] = useState<ServiceKeySummary>();
  const [copyStatus, setCopyStatus] = useState<"copied" | "copyFailed">();
  const lifetime = useRef<AbortSignal | null>(null);

  // Keying by org removes the disclosure immediately. The signal also rejects late results.
  useLayoutEffect(() => {
    const lifetimeController = new AbortController();
    lifetime.current = lifetimeController.signal;
    return () => {
      lifetimeController.abort();
    };
  }, []);

  // The org id field remounts this per keystroke; wait for typing to stop before loading.
  useEffect(() => {
    const signal = lifetime.current;
    const timer = setTimeout(() => {
      void window.API.listServiceKeys(orgId).then((result) => {
        if (signal?.aborted) return;
        setKeys(result.success ? result.data : undefined);
        setError(result.success ? undefined : result.error);
        setLoading(false);
      });
    }, LIST_DELAY_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [orgId]);

  const days = Number(expires);
  const canCreate =
    !!name.trim() &&
    selectedScopes.length > 0 &&
    Number.isInteger(days) &&
    days >= 1 &&
    days <= 365;

  const create = async (event: SubmitEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canCreate || busy || revealedKey) return;
    const signal = lifetime.current;
    setError(undefined);
    setBusy(true);
    try {
      const result = await window.API.createServiceKey(orgId, {
        name: name.trim(),
        scopes: selectedScopes,
        expires_in_days: days,
      });
      if (signal?.aborted) return;
      if (!result.success || !result.data) {
        setError(result.error ?? t("requestFailed"));
        return;
      }
      setRevealedKey(result.data.key);
      setName("");
      setSelectedScopes([]);
      setExpires("90");
      const list = await window.API.listServiceKeys(orgId);
      if (signal?.aborted) return;
      if (list.success) setKeys(list.data);
      else setError(list.error ?? t("requestFailed"));
    } finally {
      if (!signal?.aborted) setBusy(false);
    }
  };

  const revoke = async (keyId: string) => {
    const signal = lifetime.current;
    setError(undefined);
    setBusy(true);
    try {
      const result = await window.API.revokeServiceKey(orgId, keyId);
      if (signal?.aborted) return;
      if (result.success)
        setKeys((current) => current?.filter((key) => key.id !== keyId));
      else setError(result.error ?? t("requestFailed"));
    } finally {
      if (!signal?.aborted) setBusy(false);
    }
  };

  const copy = async () => {
    if (!revealedKey) return;
    const signal = lifetime.current;
    try {
      await navigator.clipboard.writeText(revealedKey);
      if (!signal?.aborted) setCopyStatus("copied");
    } catch {
      if (!signal?.aborted) setCopyStatus("copyFailed");
    }
  };

  return (
    <div className="space-y-4">
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {loading && (
        <p role="status" className="text-sm text-muted-foreground">
          {t("loading")}
        </p>
      )}
      {keys?.length === 0 && (
        <p className="text-sm text-muted-foreground">{t("empty")}</p>
      )}
      {keys && keys.length > 0 && (
        <ul
          aria-label={t("title")}
          className="divide-y divide-border rounded-md border border-border"
        >
          {keys.map((key) => (
            <li
              key={key.id}
              className="flex flex-wrap items-center justify-between gap-3 p-3"
            >
              <div className="min-w-0 break-words">
                <div className="text-sm font-medium">{key.name}</div>
                <div className="flex flex-wrap gap-x-3 text-xs text-muted-foreground">
                  <span className="font-mono">{key.key_preview}…</span>
                  <span>{key.scopes.join(", ")}</span>
                  {key.expires_at && (
                    <span>
                      {t("expires", {
                        date: new Date(key.expires_at).toLocaleDateString(),
                      })}
                    </span>
                  )}
                </div>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={() => {
                  setRevokeTarget(key);
                }}
              >
                {t("revoke")}
              </Button>
            </li>
          ))}
        </ul>
      )}

      {revealedKey && (
        <div className="space-y-3 rounded-lg border border-warning bg-warning/10 p-4">
          <label className="grid gap-2 text-sm font-medium">
            {t("copyOnce")}
            <Input
              className="font-mono"
              value={revealedKey}
              readOnly
              onFocus={(event) => {
                event.target.select();
              }}
            />
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              size="sm"
              onClick={() => {
                void copy();
              }}
            >
              {t("copy")}
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                setRevealedKey(undefined);
                setCopyStatus(undefined);
              }}
            >
              {t("close")}
            </Button>
            {copyStatus && (
              <span role="status" className="text-sm">
                {t(copyStatus)}
              </span>
            )}
          </div>
        </div>
      )}

      {!revealedKey && (
        <form
          onSubmit={(event) => {
            void create(event);
          }}
        >
          <fieldset
            disabled={busy || loading}
            className="flex flex-wrap items-end gap-3"
          >
            <legend className="mb-2 font-medium">{t("create")}</legend>
            <label className="grid flex-1 gap-1 text-sm">
              {t("name")}
              <Input
                required
                maxLength={255}
                value={name}
                onChange={(event) => {
                  setName(event.target.value);
                }}
              />
            </label>
            <fieldset className="space-y-1">
              <legend className="text-sm">{t("scopes")}</legend>
              {scopes.map((scope) => (
                <label
                  key={scope}
                  className="flex items-center gap-2 font-mono text-sm"
                >
                  <input
                    type="checkbox"
                    checked={selectedScopes.includes(scope)}
                    onChange={(event) => {
                      const checked = event.target.checked;
                      setSelectedScopes((current) =>
                        checked
                          ? [...current, scope]
                          : current.filter((item) => item !== scope),
                      );
                    }}
                  />
                  {scope}
                </label>
              ))}
            </fieldset>
            <label className="grid gap-1 text-sm">
              {t("expiry")}
              <Input
                type="number"
                required
                min={1}
                max={365}
                value={expires}
                onChange={(event) => {
                  setExpires(event.target.value);
                }}
              />
            </label>
            <Button type="submit" size="sm" disabled={!canCreate}>
              {t("create")}
            </Button>
          </fieldset>
        </form>
      )}

      <AlertDialog
        open={!!revokeTarget}
        onOpenChange={(open) => {
          if (!open) setRevokeTarget(undefined);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("revokeTitle")}</AlertDialogTitle>
            <AlertDialogDescription>
              {t("revokeDescription", { name: revokeTarget?.name })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("cancel")}</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                if (revokeTarget) void revoke(revokeTarget.id);
              }}
            >
              {t("revoke")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
