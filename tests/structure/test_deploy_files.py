"""The deploy files keep the owner credential and root away from the running app."""

import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def _workflow() -> dict:
    return yaml.safe_load((ROOT / ".github/workflows/publish.yml").read_text("utf-8"))


def _deploy_steps() -> dict[str, str]:
    steps = _workflow()["jobs"]["deploy-production"]["steps"]
    return {step["name"]: step.get("run", "") for step in steps}


def _build_steps() -> dict[str, str]:
    steps = _workflow()["jobs"]["build-and-push"]["steps"]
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


def test_deploy_tag_is_validated_before_gcp_auth() -> None:
    """Reject malformed deploy_tag values before authenticating to GCP."""
    steps = _deploy_steps()
    names = list(steps)
    assert "Validate deploy tag" in steps
    assert names.index("Validate deploy tag") < names.index(
        "Authenticate to Google Cloud"
    )
    run = steps["Validate deploy tag"]
    assert "^(latest|[0-9a-f]{40})$" in run


def test_ci_runs_ruff_and_mypy_before_tests() -> None:
    """Lint and type-check must gate the build before pytest."""
    steps = _build_steps()
    names = list(steps)
    ruff_step = next((n for n, run in steps.items() if "ruff check ." in run), None)
    mypy_step = next((n for n, run in steps.items() if "mypy ." in run), None)
    assert ruff_step is not None, "publish.yml build-and-push must run `ruff check .`"
    assert mypy_step is not None, "publish.yml build-and-push must run `mypy .`"
    assert names.index(ruff_step) < names.index("Run tests")
    assert names.index(mypy_step) < names.index("Run tests")


def test_checkout_steps_disable_credential_persistence() -> None:
    """Every actions/checkout step must disable persisted git credentials."""
    workflow = _workflow()
    checkouts = [
        step
        for job in workflow["jobs"].values()
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert len(checkouts) == 2
    for step in checkouts:
        assert step.get("with", {}).get("persist-credentials") is False


def test_gunicorn_bind_defaults_to_loopback_and_compose_overrides_it() -> None:
    entrypoint = (ROOT / "scripts/entrypoint.sh").read_text("utf-8")
    assert '--bind "${GUNICORN_BIND:-127.0.0.1:8000}"' in entrypoint

    compose = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text("utf-8"))
    web_env = compose["services"]["web"]["environment"]
    assert "GUNICORN_BIND=0.0.0.0:8000" in web_env


def test_nginx_hardening_and_cloudflare_origin_restrictions() -> None:
    conf = (ROOT / "nginx/nginx.conf").read_text("utf-8")
    assert "server_tokens off;" in conf
    assert "ssl_protocols TLSv1.2 TLSv1.3;" in conf
    assert "client_max_body_size 10m;" in conf
    assert "real_ip_header CF-Connecting-IP;" in conf
    assert "set_real_ip_from 173.245.48.0/20;" in conf
    assert "set_real_ip_from 2400:cb00::/32;" in conf
    assert "geo $realip_remote_addr $is_cloudflare {" in conf
    assert "173.245.48.0/20 1;" in conf
    assert "2400:cb00::/32 1;" in conf
    assert "if ($is_cloudflare = 0)" in conf
    assert "return 403;" in conf
    assert "deny all;" not in conf
    assert "ssl_client_certificate" in conf
    assert "ssl_verify_client on" in conf
    assert 'Permissions-Policy "camera=(), microphone=(), geolocation=()"' in conf
