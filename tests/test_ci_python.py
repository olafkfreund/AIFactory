"""CI tests the service on the Python its image ships (Factory#4000)."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
# One job stays on the oldest Python a user can run on (CONTRIBUTING.md).
FLOOR_JOB, FLOOR = "oidc-acceptance", "3.12"


def test_service_test_jobs_run_on_the_shipped_python():
    base = (ROOT / "docker/base.Dockerfile").read_text()
    shipped = re.search(r"apk del --no-cache py(3\.\d+)-pip", base)[1]
    versions = {}
    for workflow in ("ci.yml", "runtime-image.yml"):
        text = (ROOT / ".github/workflows" / workflow).read_text()
        for name, job in yaml.safe_load(text)["jobs"].items():
            if "requirements-test.txt" not in str(job.get("steps")):
                continue
            for step in job["steps"]:
                if "python-version" in step.get("with", {}):
                    versions[name] = step["with"]["python-version"]
    assert FLOOR_JOB in versions
    assert versions == {n: FLOOR if n == FLOOR_JOB else shipped for n in versions}
