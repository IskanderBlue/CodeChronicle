"""The deploy files keep the owner credential and root away from the running app."""

import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def _deploy_steps() -> dict[str, str]:
    workflow = yaml.safe_load((ROOT / ".github/workflows/publish.yml").read_text("utf-8"))
    steps = workflow["jobs"]["deploy-production"]["steps"]
    return {step["name"]: step.get("run", "") for step in steps}


def test_the_image_does_not_run_as_root() -> None:
    lines = (ROOT / "Dockerfile").read_text("utf-8").splitlines()
    users = [line.split()[1] for line in lines if line.startswith("USER ")]
    assert users == ["app"]


def test_the_owner_string_goes_through_standard_input() -> None:
    """The VM must not name the secret: it would then need access to it."""
    run = _deploy_steps()["Apply migrations as the database owner"]
    assert "set -o pipefail" in run
    read, _, remote = run.partition("|\n")
    assert "--secret database_url_owner" in read
    assert "--interactive" in remote
    assert "migrate-as-owner.sh" in remote
    assert "database_url_owner" not in remote


def test_the_ssh_key_exists_before_the_credential_is_sent() -> None:
    names = list(_deploy_steps())
    assert names.index("Prepare the new image") < names.index(
        "Apply migrations as the database owner"
    )


def test_gunicorn_loads_the_app_before_it_accepts_requests() -> None:
    """Without this, a cold VM stops each worker while it loads the app."""
    assert "--preload" in (ROOT / "scripts/entrypoint.sh").read_text("utf-8")
    assert "get_resolver().url_patterns" in (ROOT / "code_chronicle/wsgi.py").read_text("utf-8")


@pytest.mark.parametrize("name", ["entrypoint.sh", "migrate-as-owner.sh"])
def test_the_container_scripts_parse(name: str) -> None:
    text = (ROOT / "scripts" / name).read_text("utf-8")
    result = subprocess.run(["bash", "-n"], input=text.encode(), capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
