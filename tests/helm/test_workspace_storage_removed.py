"""Old ``workspaces.storage`` values still render and do nothing (#2540)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

_REMOVED = (
    "APP_WORKSPACE_S3_URI_BASE",
    "AIFACTORY_S3_ENDPOINT_URL",
    "AIFACTORY_S3_ADDRESSING_STYLE",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "old-creds",
)


@pytest.mark.helm
@pytest.mark.parametrize(
    "values",
    [
        [],
        [
            "workspaces.storage.uriBase=s3://old/workspaces",
            "workspaces.storage.aws.credentialsSecretName=old-creds",
            "workspaces.storage.aws.endpointUrl=http://old.invalid",
            "workspaces.storage.aws.addressingStyle=path",
        ],
    ],
    ids=["enabled-only", "all-values"],
)
def test_old_storage_values_render_and_do_nothing(
    chart_dir: Path, helm_available: bool, values: list[str]
) -> None:
    if not helm_available:
        pytest.skip("helm not installed")
    cmd = ["helm", "template", "t", str(chart_dir)]
    for value in (
        "postgres.externalSecretName=test-pg",
        "workspaces.storage.enabled=true",
        *values,
    ):
        cmd += ["--set", value]

    out = subprocess.run(cmd, capture_output=True, text=True, check=False)

    assert out.returncode == 0, out.stderr
    assert [name for name in _REMOVED if name in out.stdout] == []
