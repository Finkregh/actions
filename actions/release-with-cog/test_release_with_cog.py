#!/usr/bin/env python3
"""Unit tests for release_with_cog.py.

Runs without the GitHub/Forgejo environment by stubbing the action toolkit and
the Forgejo API client, so it can be executed with a bare `python3`.
"""

# ruff: noqa: ANN001, ANN003, ANN201, ARG002, ARG005, CPY001, D102, D107, EXE001, PT017,
# ruff: noqa: RUF012, S101, T201

import importlib.util
import os
import sys
import tempfile
import types
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent


@contextmanager
def in_temp_repo():
    """Run the body in a temp repo whose cog.toml sets tag_prefix = 'v'."""
    previous = Path.cwd()
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "cog.toml").write_text("tag_prefix = 'v'\n", encoding="utf-8")
        os.chdir(tmp)
        try:
            yield
        finally:
            os.chdir(previous)


def _install_stubs() -> None:
    """Register minimal stand-ins for the action runtime dependencies."""
    toolkit = types.ModuleType("github_action_toolkit")
    for name in (
        "debug",
        "end_group",
        "error",
        "get_env",
        "get_user_input",
        "info",
        "notice",
        "set_output",
        "start_group",
        "warning",
    ):
        setattr(toolkit, name, lambda *a, **kw: None)
    toolkit.get_env = lambda *a, **kw: ""
    toolkit.get_user_input = lambda *a, **kw: ""
    sys.modules["github_action_toolkit"] = toolkit

    setup_cog_config = types.ModuleType("setup_cog_config")
    setup_cog_config.setup_cog_config = lambda *a, **kw: False
    sys.modules["setup_cog_config"] = setup_cog_config

    if "requests" not in sys.modules:
        try:
            importlib.import_module("requests")
        except ImportError:
            requests_stub = types.ModuleType("requests")
            requests_stub.Session = lambda: None
            sys.modules["requests"] = requests_stub


def _load_module() -> types.ModuleType:
    _install_stubs()
    spec = importlib.util.spec_from_file_location(
        "release_with_cog",
        HERE / "release_with_cog.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeForgejoApiClient:
    """Records release API calls and keeps an in-memory release list."""

    releases: dict[str, dict] = {}
    calls: list[tuple[str, str]] = []

    def __init__(self, base_url: str, token: str) -> None:
        self.base_url = base_url
        self.token = token

    def get_release_by_tag(self, owner: str, repo: str, tag: str) -> dict | None:
        FakeForgejoApiClient.calls.append(("get", tag))
        return FakeForgejoApiClient.releases.get(tag)

    def create_release(
        self,
        owner: str,
        repo: str,
        tag_name: str,
        name: str,
        body: str,
    ) -> dict:
        FakeForgejoApiClient.calls.append(("post", tag_name))
        release = {
            "id": 1,
            "tag_name": tag_name,
            "name": name,
            "body": body,
            "html_url": f"https://example.invalid/{owner}/{repo}/releases/tag/{tag_name}",
        }
        FakeForgejoApiClient.releases[tag_name] = release
        return release

    def edit_release(
        self,
        owner: str,
        repo: str,
        release_id: int,
        name: str,
        body: str,
    ) -> dict:
        FakeForgejoApiClient.calls.append(("patch", str(release_id)))
        release = next(
            r for r in FakeForgejoApiClient.releases.values() if r["id"] == release_id
        )
        release["body"] = body
        release["name"] = name
        return release


class BrokenForgejoApiClient(FakeForgejoApiClient):
    """Client whose release lookup always fails."""

    def get_release_by_tag(self, owner: str, repo: str, tag: str) -> dict | None:
        msg = "boom"
        raise RuntimeError(msg)


INPUTS = {
    "package_tag_changelog_token": "token",
    "forgejo_server_url": "https://example.invalid",
}


def test_ensure_new_version() -> None:
    """Bump must produce a new version, otherwise the run has to fail."""
    mod = _load_module()

    mod.ensure_new_version("0.3.0", "0.3.1")  # no raise

    try:
        mod.ensure_new_version("0.3.0", "0.3.0")
    except mod.ReleaseWithCogError as exc:
        assert "did not produce a new version" in str(exc), exc
    else:
        msg = "ensure_new_version() did not raise for an unchanged version"
        raise AssertionError(msg)

    print("ok - ensure_new_version")


def test_release_creation_is_idempotent() -> None:
    """First run creates, second run updates - never a 409."""
    mod = _load_module()
    mod.ForgejoApiClient = FakeForgejoApiClient
    FakeForgejoApiClient.releases = {}
    FakeForgejoApiClient.calls = []

    with in_temp_repo():
        first = mod.create_forgejo_release("0.3.1", "first body", "o", "r", INPUTS)
        assert first is not None
        assert FakeForgejoApiClient.calls == [("get", "v0.3.1"), ("post", "v0.3.1")], (
            FakeForgejoApiClient.calls
        )

        FakeForgejoApiClient.calls = []
        second = mod.create_forgejo_release("0.3.1", "second body", "o", "r", INPUTS)
        assert second is not None
        assert FakeForgejoApiClient.calls == [("get", "v0.3.1"), ("patch", "1")], (
            FakeForgejoApiClient.calls
        )
        assert FakeForgejoApiClient.releases["v0.3.1"]["body"] == "second body"

    print("ok - release creation is idempotent")


def test_release_failure_is_fatal() -> None:
    """API errors must fail the job instead of logging an error and exiting 0."""
    mod = _load_module()
    mod.ForgejoApiClient = BrokenForgejoApiClient

    try:
        with in_temp_repo():
            mod.create_forgejo_release("0.3.1", "body", "o", "r", INPUTS)
    except mod.ReleaseWithCogError as exc:
        assert "Failed to create Forgejo release v0.3.1" in str(exc), exc
    else:
        msg = "create_forgejo_release() swallowed an API error"
        raise AssertionError(msg)

    print("ok - release failure is fatal")


class FakeSubprocess:
    """Minimal stand-in for the subprocess module used by cog calls."""

    def __init__(self, responses: dict[str, tuple[int, str]]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def run(self, cmd, **_kwargs):
        key = " ".join(cmd[1:])
        self.calls.append(key)
        returncode, stdout = self.responses.get(key, (1, ""))
        return types.SimpleNamespace(returncode=returncode, stdout=stdout)


def test_compute_next_version() -> None:
    """The monorepo `--auto` output must resolve to the global version."""
    mod = _load_module()

    fake = FakeSubprocess(
        {
            "bump --auto --dry-run": (
                0,
                "release-with-cog-0.5.1\nci-0.5.1\n3.6.1\n",
            ),
        },
    )
    mod.subprocess = fake
    assert mod.compute_next_version(".") == "3.6.1", fake.calls

    # `--auto` without any conventional commit prints nothing -> fall back to --patch
    fake = FakeSubprocess(
        {
            "bump --auto --dry-run": (0, "No conventional commits found\n"),
            "bump --patch --dry-run": (0, "3.6.1\n"),
        },
    )
    mod.subprocess = fake
    assert mod.compute_next_version(".") == "3.6.1", fake.calls

    # Nothing usable at all -> empty string, the caller falls back to the tag
    mod.subprocess = FakeSubprocess({})
    assert mod.compute_next_version(".") == ""

    print("ok - compute_next_version")


if __name__ == "__main__":
    test_ensure_new_version()
    test_release_creation_is_idempotent()
    test_release_failure_is_fatal()
    test_compute_next_version()
    print("all tests passed")
