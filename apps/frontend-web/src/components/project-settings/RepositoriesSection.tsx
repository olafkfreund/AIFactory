import { useEffect, useState, type SubmitEvent } from "react";
import { useTranslation } from "react-i18next";
import { SettingsSection } from "../settings/SettingsSection";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../ui/alert-dialog";
import { Badge } from "../ui/badge";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import type {
  IPCResult,
  ProjectRepository,
  RepositoryProvider,
  RepositoryRole,
} from "../../shared/types";

const roles = [
  "service",
  "lib",
  "docs",
  "infra",
] as const satisfies readonly RepositoryRole[];
const providers = [
  "github",
  "gitlab",
  "azure_devops",
] as const satisfies readonly RepositoryProvider[];
const statusVariants = {
  ok: "success",
  conflict: "destructive",
  unresolved: "warning",
} as const;
const selectClass =
  "h-9 rounded-md border border-input bg-background px-2 text-sm";

function formText(fields: FormData, name: string) {
  const value = fields.get(name);
  return typeof value === "string" ? value.trim() : "";
}

export function RepositoriesSection({ projectId }: { projectId: string }) {
  const { t } = useTranslation("settings", {
    keyPrefix: "projectSections.repositories",
  });
  const [repositories, setRepositories] = useState<ProjectRepository[]>();
  const [error, setError] = useState<string>();
  // The row whose action failed; undefined = a section-level error.
  const [errorRepoId, setErrorRepoId] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [removeTarget, setRemoveTarget] = useState<ProjectRepository>();

  useEffect(() => {
    let active = true;
    void window.API.listProjectRepositories(projectId).then((result) => {
      if (!active) return;
      setRepositories(result.success ? result.data : undefined);
      setError(result.success ? undefined : result.error);
      setLoading(false);
    });
    return () => {
      active = false;
    };
  }, [projectId]);

  const mutate = async (
    request: () => Promise<IPCResult>,
    onSuccess?: () => void,
    repoId?: string,
  ) => {
    setError(undefined);
    setErrorRepoId(repoId);
    setBusy(true);
    try {
      const result = await request();
      if (!result.success) {
        setError(result.error ?? t("requestFailed"));
        return;
      }
      onSuccess?.();
      const list = await window.API.listProjectRepositories(projectId);
      if (list.success) setRepositories(list.data);
      else setError(list.error ?? t("requestFailed"));
    } finally {
      setBusy(false);
    }
  };

  const mutateRow = (repoId: string, request: () => Promise<IPCResult>) =>
    mutate(request, undefined, repoId);

  const add = (event: SubmitEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    const url = formText(fields, "url");
    if (!url) return;
    const role = fields.get("role") as RepositoryRole | "";
    const provider = fields.get("provider") as RepositoryProvider | "";
    const branch = formText(fields, "branch");
    void mutate(
      () =>
        window.API.addProjectRepository(projectId, {
          url,
          role: role || undefined,
          default_branch: branch || undefined,
          provider: provider || undefined,
        }),
      () => {
        form.reset();
      },
    );
  };

  return (
    <SettingsSection title={t("title")} description={t("description")}>
      {error && !repositories?.some((repo) => repo.id === errorRepoId) && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {loading && (
        <p role="status" className="text-sm text-muted-foreground">
          {t("loading")}
        </p>
      )}
      {repositories?.length === 0 && (
        <p className="text-sm text-muted-foreground">{t("empty")}</p>
      )}
      {repositories && repositories.length > 0 && (
        <ul className="divide-y divide-border rounded-md border border-border">
          {repositories.map((repo) => {
            const location = `${repo.instance}/${repo.namespace}`;
            return (
              <li key={repo.id} className="space-y-3 p-3">
                <div className="break-words font-medium">{location}</div>
                <div className="flex flex-wrap gap-2 text-sm">
                  <Badge variant="outline">
                    {t(`providers.${repo.provider}`)}
                  </Badge>
                  <Badge variant={repo.primary ? "info" : "outline"}>
                    {t(`roles.${repo.role}`)}
                  </Badge>
                  <Badge variant={statusVariants[repo.status]}>
                    {t(`statuses.${repo.status}`)}
                  </Badge>
                  <Badge variant="muted">
                    {repo.defaultBranch ?? t("noBranch")}
                  </Badge>
                </div>

                <fieldset
                  disabled={busy}
                  aria-label={location}
                  className="flex flex-wrap items-end gap-3"
                >
                  {!repo.primary && (
                    <label className="grid gap-1 text-sm">
                      {t("role")}
                      <select
                        className={selectClass}
                        value={repo.role}
                        onChange={(event) => {
                          const role = event.target.value as RepositoryRole;
                          void mutateRow(repo.id, () =>
                            window.API.updateProjectRepository(
                              projectId,
                              repo.id,
                              { role },
                            ),
                          );
                        }}
                      >
                        {roles.map((role) => (
                          <option key={role} value={role}>
                            {t(`roles.${role}`)}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  {repo.provider === "unresolved" && (
                    <label className="grid gap-1 text-sm">
                      {t("resolveProvider")}
                      <select
                        className={selectClass}
                        value=""
                        onChange={(event) => {
                          const provider = event.target
                            .value as RepositoryProvider;
                          void mutateRow(repo.id, () =>
                            window.API.updateProjectRepository(
                              projectId,
                              repo.id,
                              { provider },
                            ),
                          );
                        }}
                      >
                        <option value="" disabled>
                          {t("chooseProvider")}
                        </option>
                        {providers.map((provider) => (
                          <option key={provider} value={provider}>
                            {t(`providers.${provider}`)}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  <form
                    className="flex flex-wrap items-end gap-2"
                    onSubmit={(event) => {
                      event.preventDefault();
                      const branch = formText(
                        new FormData(event.currentTarget),
                        "branch",
                      );
                      if (branch && branch !== repo.defaultBranch) {
                        void mutateRow(repo.id, () =>
                          window.API.updateProjectRepository(
                            projectId,
                            repo.id,
                            {
                              default_branch: branch,
                            },
                          ),
                        );
                      }
                    }}
                  >
                    <label className="grid gap-1 text-sm">
                      {t("branch")}
                      <Input
                        name="branch"
                        key={repo.defaultBranch}
                        defaultValue={repo.defaultBranch ?? ""}
                        required
                        maxLength={255}
                      />
                    </label>
                    <Button type="submit" variant="outline" size="sm">
                      {t("updateBranch")}
                    </Button>
                  </form>
                  {!repo.primary && (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() =>
                        void mutateRow(repo.id, () =>
                          window.API.setPrimaryProjectRepository(
                            projectId,
                            repo.id,
                          ),
                        )
                      }
                    >
                      {t("setPrimary")}
                    </Button>
                  )}
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    aria-label={`${t("remove")} ${location}`}
                    onClick={() => {
                      setRemoveTarget(repo);
                    }}
                  >
                    {t("remove")}
                  </Button>
                </fieldset>
                {error && errorRepoId === repo.id && (
                  <p role="alert" className="text-sm text-destructive">
                    {error}
                  </p>
                )}
              </li>
            );
          })}
        </ul>
      )}

      <form onSubmit={add}>
        <fieldset
          disabled={loading || busy}
          className="flex flex-wrap items-end gap-3"
        >
          <legend className="mb-2 font-medium">{t("add")}</legend>
          <label className="grid flex-1 gap-1 text-sm">
            {t("url")}
            <Input name="url" required maxLength={2048} />
          </label>
          <label className="grid gap-1 text-sm">
            {t("role")}
            <select className={selectClass} name="role">
              <option value="">{t("defaultRole")}</option>
              {roles.map((role) => (
                <option key={role} value={role}>
                  {t(`roles.${role}`)}
                </option>
              ))}
            </select>
          </label>
          <label className="grid gap-1 text-sm">
            {t("branch")}
            <Input name="branch" maxLength={255} />
          </label>
          <label className="grid gap-1 text-sm">
            {t("provider")}
            <select className={selectClass} name="provider">
              <option value="">{t("detectProvider")}</option>
              {providers.map((provider) => (
                <option key={provider} value={provider}>
                  {t(`providers.${provider}`)}
                </option>
              ))}
            </select>
          </label>
          <Button type="submit" size="sm">
            {t("add")}
          </Button>
        </fieldset>
      </form>

      <AlertDialog
        open={!!removeTarget}
        onOpenChange={(open) => {
          if (!open) setRemoveTarget(undefined);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("removeTitle")}</AlertDialogTitle>
            <AlertDialogDescription>
              {t("removeDescription", {
                location:
                  removeTarget &&
                  `${removeTarget.instance}/${removeTarget.namespace}`,
              })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("cancel")}</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                if (removeTarget)
                  void mutateRow(removeTarget.id, () =>
                    window.API.removeProjectRepository(
                      projectId,
                      removeTarget.id,
                    ),
                  );
              }}
            >
              {t("remove")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </SettingsSection>
  );
}
