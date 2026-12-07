#!/usr/bin/env python3
"""GitHub Action script to replace bash logic for release-with-cog action.

This script handles version management, changelog generation, and Forgejo release
creation using Python libraries instead of complex bash scripting.
"""

# ruff: noqa: S603, S607, E501

import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

try:
    import requests
    import tomllib
    from github_action_toolkit import (  # pyright: ignore[reportMissingImports]
        debug,
        end_group,
        error,
        get_env,
        get_user_input,
        info,
        notice,
        set_output,
        start_group,
        warning,
    )
except ImportError as e:
    print(f"Error: Required packages not found: {e}")  # noqa: T201
    sys.exit(1)

# Import the existing setup_cog_config function
from setup_cog_config import setup_cog_config

_HTTP_NOT_FOUND = 404

# set root logger to debug level
external_loggers = ["urllib3:DEBUG", "requests:DEBUG"]
for logger_loglevel in external_loggers:
    logger, level = logger_loglevel.split(":")
    logging.getLogger(name=logger).setLevel(level=level.upper())
logging.basicConfig(level=logging.DEBUG)


class ReleaseWithCogError(Exception):
    """Custom exception for release-with-cog errors."""


class ForgejoApiClient:
    """Simple Forgejo API client using requests."""

    def __init__(self, base_url: str, token: str) -> None:
        """Initialize the API client."""
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"token {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )

    def get_issue_comments(
        self,
        owner: str,
        repo: str,
        issue_number: int,
    ) -> list[dict]:
        """Get all comments for an issue."""
        url = f"{self.base_url}/api/v1/repos/{owner}/{repo}/issues/{issue_number}/comments"
        response = self.session.get(url)
        response.raise_for_status()
        return response.json()

    def create_issue_comment(
        self,
        owner: str,
        repo: str,
        issue_number: int,
        body: str,
    ) -> dict:
        """Create a new comment on an issue."""
        url = f"{self.base_url}/api/v1/repos/{owner}/{repo}/issues/{issue_number}/comments"
        data = {"body": body}
        response = self.session.post(url, json=data)
        response.raise_for_status()
        return response.json()

    def edit_issue_comment(
        self,
        owner: str,
        repo: str,
        comment_id: int,
        body: str,
    ) -> dict:
        """Edit an existing comment."""
        url = (
            f"{self.base_url}/api/v1/repos/{owner}/{repo}/issues/comments/{comment_id}"
        )
        data = {"body": body}
        response = self.session.patch(url, json=data)
        response.raise_for_status()
        return response.json()

    def get_pr_by_commit(
        self,
        owner: str,
        repo: str,
        commit_sha: str,
    ) -> dict:
        """Get pull request that contains the specified commit.

        Args:
            owner (str): Repository owner.
            repo (str): Repository name.
            commit_sha (str): Commit SHA.

        Returns:
            dict: Pull request information. See e.g. <https://codeberg.org/api/swagger#/definitions/PullRequest>

        """
        url = f"{self.base_url}/api/v1/repos/{owner}/{repo}/commits/{commit_sha}/pull"
        response = self.session.get(url)
        response.raise_for_status()
        return response.json()

    def get_release_by_tag(
        self,
        owner: str,
        repo: str,
        tag: str,
    ) -> dict | None:
        """Get a release by its tag name, or None when it does not exist."""
        url = (
            f"{self.base_url}/api/v1/repos/{owner}/{repo}"
            f"/releases/tags/{quote(tag, safe='')}"
        )
        response = self.session.get(url)
        if response.status_code == _HTTP_NOT_FOUND:
            return None
        response.raise_for_status()
        return response.json()

    def edit_release(
        self,
        owner: str,
        repo: str,
        release_id: int,
        name: str,
        body: str,
    ) -> dict:
        """Update an existing release."""
        url = f"{self.base_url}/api/v1/repos/{owner}/{repo}/releases/{release_id}"
        data = {
            "name": name,
            "body": body,
        }
        response = self.session.patch(url, json=data)
        response.raise_for_status()
        return response.json()

    def create_release(
        self,
        owner: str,
        repo: str,
        tag_name: str,
        name: str,
        body: str,
    ) -> dict:
        """Create a new release."""
        url = f"{self.base_url}/api/v1/repos/{owner}/{repo}/releases"
        data = {
            "tag_name": tag_name,
            "name": name,
            "body": body,
        }
        response = self.session.post(url, json=data)
        response.raise_for_status()
        return response.json()


def is_pull_request_event() -> bool:
    """Check if running on a pull request event."""
    event_name = get_env("GITHUB_EVENT_NAME")
    return event_name == "pull_request"


def _get_pr_number_from_event() -> str | None:
    """Extract PR number from the GitHub/Forgejo event payload.

    Reads the event JSON from GITHUB_EVENT_PATH and extracts the PR number.

    Returns:
        str | None: PR number as string, or None if not available.

    """
    event_path = get_env("GITHUB_EVENT_PATH")
    if not event_path or not Path(event_path).is_file():
        debug(f"GITHUB_EVENT_PATH not set or file not found: {event_path}")
        return None

    try:
        with open(event_path, encoding="utf-8") as f:
            event_data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        debug(f"Failed to read event payload: {e}")
        return None

    # For pull_request events, the number is at event.number or event.pull_request.number
    pr_number = event_data.get("number")
    if pr_number:
        return str(pr_number)

    pr_obj = event_data.get("pull_request", {})
    if pr_obj and pr_obj.get("number"):
        return str(pr_obj["number"])

    return None


def resolve_package_tag_changelog_token(
    package_tag_changelog_token: str,
    forgejo_token: str,
) -> str:
    """Resolve the token used for releases and PR changelog comments."""
    if package_tag_changelog_token and forgejo_token:
        error(
            "Only one token input may be provided: use "
            "package_tag_changelog_token instead of the deprecated forgejo_token.",
        )
        sys.exit(1)

    if forgejo_token:
        warning(
            "The forgejo_token input is deprecated; "
            "use package_tag_changelog_token instead.",
        )
        return forgejo_token

    return package_tag_changelog_token or get_env("GITHUB_TOKEN") or ""


def get_action_inputs() -> dict[str, str]:
    """Get all action inputs with defaults."""
    package_tag_changelog_token = get_user_input("package_tag_changelog_token")
    forgejo_token = get_user_input("forgejo_token")
    inputs = {
        "working-directory": get_user_input("working-directory") or ".",
        "dry-run": get_user_input("dry-run") or "false",
        "dry-run-on-non-default-branch": get_user_input("dry-run-on-non-default-branch")
        or "true",
        "cog_bump_args": get_user_input("cog_bump_args") or "",
        "cog_changelog_args": get_user_input("cog_changelog_args") or "",
        "cog_changelog_args_pr": get_user_input("cog_changelog_args_pr") or "",
        "remote": get_user_input("remote") or "",
        "owner": get_user_input("owner") or "",
        "repo": get_user_input("repo") or "",
        "create-forgejo-release": get_user_input("create-forgejo-release") or "true",
        "update_cog_toml": get_user_input("update_cog_toml") or "true",
        "pr_changelog_pattern": get_user_input("pr_changelog_pattern")
        or f"origin/{get_env('GITHUB_BASE_REF') or 'main'}..HEAD",
        "comment_header": get_user_input("comment_header") or "## 📋 Changelog",
        "comment_footer": get_user_input("comment_footer")
        or "*Generated by [cocogitto](https://github.com/cocogitto/cocogitto)*",
        "package_tag_changelog_token": resolve_package_tag_changelog_token(
            package_tag_changelog_token,
            forgejo_token,
        ),
        "forgejo_server_url": get_user_input("forgejo_server_url")
        or get_env("GITHUB_SERVER_URL")
        or "",
    }

    debug(
        "Action inputs: "
        f"{inputs | {'package_tag_changelog_token': '***' if inputs['package_tag_changelog_token'] else ''}}",
    )
    return inputs


def extract_domain_from_server_url() -> str:
    """Extract domain from GITHUB_SERVER_URL environment variable."""
    server_url = get_env("GITHUB_SERVER_URL") or ""
    if "://" in server_url:
        return server_url.split("://", 1)[1]
    return server_url


def extract_repo_from_repository() -> str:
    """Extract repository name from GITHUB_REPOSITORY environment variable."""
    repository = get_env("GITHUB_REPOSITORY") or ""
    if "/" in repository:
        return repository.split("/", 1)[1]
    return repository


def set_default_values(inputs: dict[str, str]) -> tuple[str, str, str]:
    """Set default values for remote, owner, and repo if not provided."""
    start_group("Set default values for remote, owner, repo")

    # Set remote (extract domain from GITHUB_SERVER_URL)
    remote = inputs["remote"]
    if not remote:
        remote = extract_domain_from_server_url()

    # Set owner
    owner = inputs["owner"]
    if not owner:
        owner = get_env("GITHUB_REPOSITORY_OWNER") or ""

    # Set repo (extract repo name from GITHUB_REPOSITORY)
    repo = inputs["repo"]
    if not repo:
        repo = extract_repo_from_repository()

    notice(f"Set defaults - remote: {remote}, owner: {owner}, repo: {repo}")

    # Set outputs for other steps to use
    set_output("remote", remote)
    set_output("owner", owner)
    set_output("repo", repo)

    end_group()
    return remote, owner, repo


def determine_dry_run_mode(inputs: dict[str, str]) -> bool:
    """Determine if dry-run mode should be enabled."""
    start_group("Determine dry-run mode")

    dry_run = False

    # Check explicit dry-run flag
    if inputs["dry-run"].lower() == "true":
        head_ref = get_env("GITHUB_HEAD_REF") or ""
        base_ref = get_env("GITHUB_BASE_REF") or ""
        if head_ref == base_ref:
            dry_run = True
            info("Dry-run enabled: explicit dry-run flag set and on default branch")

    # Check dry-run-on-non-default-branch
    elif inputs["dry-run-on-non-default-branch"].lower() == "true":
        head_ref = get_env("GITHUB_HEAD_REF") or ""
        base_ref = get_env("GITHUB_BASE_REF") or ""
        if head_ref != base_ref:
            dry_run = True
            info("Dry-run enabled: on non-default branch")

    if not dry_run:
        info("Dry-run disabled")

    set_output("dry_run_arg", "--dry-run" if dry_run else "")
    notice(f"Dry-run mode: {'enabled' if dry_run else 'disabled'}")

    end_group()
    return dry_run


def setup_cog_configuration(
    inputs: dict[str, str],
    remote: str,
    owner: str,
    repo: str,
) -> None:
    """Set up cog configuration if requested.

    Args:
        inputs (dict[str, str]): Action inputs.
        remote (str): Remote URL.
        owner (str): Repository owner.
        repo (str): Repository name.

    """
    if inputs["update_cog_toml"].lower() != "true":
        return

    start_group("Verify/set cog config values")

    try:
        # Set environment variables for setup_cog_config
        os.environ["COG_REMOTE"] = remote
        os.environ["COG_OWNER"] = owner
        os.environ["COG_REPOSITORY"] = repo

        # Use the existing setup_cog_config function
        changes_made = setup_cog_config(
            remote=remote,
            repository=repo,
            owner=owner,
        )

        if changes_made:
            info("✓ Added missing changelog configuration values to cog.toml")

            # Add and commit changes
            subprocess.run(["git", "add", "cog.toml"], check=True)

            # Check if there are changes to commit
            result = subprocess.run(
                ["git", "diff", "--cached", "--quiet"],
                check=False,
                capture_output=True,
            )
            if result.returncode != 0:  # There are changes
                try:
                    subprocess.run(
                        [
                            "git",
                            "commit",
                            "-m",
                            "chore: update cog.toml with remote/owner/repo [skip ci]",
                        ],
                        check=True,
                    )
                    subprocess.run(["git", "push", "origin", "HEAD"], check=True)
                    info("Committed and pushed cog.toml changes")
                except subprocess.CalledProcessError:
                    # Commit might fail if there are no changes, that's ok
                    info("No changes to commit or push failed")
            else:
                info("No changes to cog.toml")
        else:
            info("✓ All changelog configuration values already exist in cog.toml")

    except Exception as e:
        error(f"Failed to setup cog configuration: {e}")
        msg = f"Cog configuration setup failed: {e}"
        raise ReleaseWithCogError(msg) from e

    end_group()


def run_cog_command(args: list, working_dir: str = ".") -> str:
    """Run a cog command and return its output."""
    try:
        result = subprocess.run(
            ["cog", *args],
            cwd=working_dir,
            capture_output=True,
            text=True,
            check=True,
        )
        debug(f"cog output:\n{result.stdout.strip()}")
        return result.stdout.strip()
    except subprocess.CalledProcessError as e:
        error(f"Cog command failed: cog {' '.join(args)}")
        error(f"Error: {e.stderr}")
        msg = f"Cog command failed: {e}"
        raise ReleaseWithCogError(msg) from e


def get_cog_version(working_dir: str) -> str:
    """Get current version from cog using --fallback 0.0.0.

    Always returns a version string. Uses cog's --fallback flag to return
    "0.0.0" when no tags exist (initial release scenario).
    """
    start_group("Determine previous version")

    try:
        version = run_cog_command(["get-version", "--fallback", "0.0.0"], working_dir)
        info(f"Current version: {version}")
        end_group()
        return version  # noqa: TRY300
    except ReleaseWithCogError as e:
        warning(f"Failed to get version from cog: {e}")
        end_group()
        return "0.0.0"


SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


def compute_next_version(working_dir: str) -> str:
    """Predict the version the next release would produce.

    `cog bump --auto --dry-run` prints one version per monorepo package and the
    global version last, so the last semver line is the global one. Returns an
    empty string when the version cannot be determined.
    """
    start_group("Compute next version")

    for args in (
        ["bump", "--auto", "--dry-run"],
        ["bump", "--patch", "--dry-run"],
    ):
        try:
            result = subprocess.run(
                ["cog", *args],
                check=False,
                cwd=working_dir,
                capture_output=True,
                text=True,
            )
        except Exception as e:  # noqa: BLE001
            warning(f"`cog {' '.join(args)}` failed: {e}")
            continue

        if result.returncode != 0:
            continue

        versions = [
            line.strip()
            for line in result.stdout.splitlines()
            if SEMVER_RE.match(line.strip())
        ]
        if versions:
            next_version = versions[-1]
            info(f"Next version: {next_version} (from `cog {' '.join(args)}`)")
            end_group()
            return next_version

    warning("Failed to compute next version")
    end_group()
    return ""


def compute_next_dev_version(working_dir: str, dev_version_suffix: str = "_dev") -> str:
    """Compute the next development version with suffix.

    Args:
        working_dir: Working directory for cog commands
        dev_version_suffix: Suffix to append to dev version (default: "_dev")

    Returns:
        Next development version with suffix (e.g., "1.2.4_dev")
        Returns empty string if computation fails

    """
    start_group("Compute next dev version")

    try:
        next_version = compute_next_version(working_dir=working_dir)
        if next_version:
            dev_version = f"{next_version}{dev_version_suffix}"
            info(f"Next dev version: {dev_version}")
            end_group()
            return dev_version

        # Fallback: use current version with suffix
        current_version = get_cog_version(working_dir=working_dir)
        if current_version and SEMVER_RE.match(current_version):
            dev_version = f"{current_version}{dev_version_suffix}"
            info(f"Next dev version (fallback to current): {dev_version}")
            end_group()
            return dev_version

        warning("Failed to compute next dev version")
        end_group()
        return ""  # noqa: TRY300

    except Exception as e:  # noqa: BLE001
        warning(f"Error computing next dev version: {e}")
        end_group()
        return ""


def bump_version(inputs: dict[str, str], working_dir: str, *, dry_run: bool) -> bool:
    """Bump version using cog."""
    start_group("Semver release")

    try:
        args = ["bump"]

        # Add user-specified bump arguments
        if inputs["cog_bump_args"].strip():
            args.extend(inputs["cog_bump_args"].strip().split())

        # Add dry-run flag if needed
        if dry_run:
            args.append("--dry-run")

        # Add standard flags
        args.extend(["--auto", "--skip-ci"])

        info(f"Running: cog {' '.join(args)}")

        # Run the command, but don't fail
        result = subprocess.run(
            ["cog", *args],
            check=False,
            cwd=working_dir,
            capture_output=True,
            text=True,
        )

        if result.returncode == 0:
            info("Version bump successful")
            if result.stdout:
                info(f"Output: {result.stdout}")
        else:
            warning(f"Version bump returned non-zero exit code: {result.returncode}")
            if result.stderr:
                warning(f"Error output: {result.stderr}")

        # Show git status and diff for debugging
        try:
            status_result = subprocess.run(
                ["git", "status"],
                check=False,
                cwd=working_dir,
                capture_output=True,
                text=True,
            )
            if status_result.stdout:
                info(f"Git status:\n{status_result.stdout}")

            diff_result = subprocess.run(
                ["git", "diff"],
                check=False,
                cwd=working_dir,
                capture_output=True,
                text=True,
            )
            if diff_result.stdout:
                info(f"Git diff:\n{diff_result.stdout}")
        except subprocess.CalledProcessError:
            pass  # Git commands might fail, that's ok

        end_group()
        return result.returncode == 0  # noqa: TRY300

    except Exception as e:  # noqa: BLE001
        warning(f"Version bump failed with exception: {e}")
        end_group()
        return False


def get_tag_prefix() -> str:
    """Get tag prefix from cog.toml."""
    try:
        with open("cog.toml", "rb") as f:
            config = tomllib.load(f)
        return config.get("tag_prefix", "")
    except Exception as e:  # noqa: BLE001
        info(
            f"No tag_prefix found in cog.toml (is it even there?), using empty prefix. Exception: {e}",
        )
        return ""


def generate_changelog(  # noqa: PLR0913, C901
    inputs: dict[str, str],
    remote: str,
    owner: str,
    repo: str,
    version: str,
    *,
    is_pr_event: bool = False,
) -> str:
    """Generate changelog using cog."""
    start_group("Generate changelog")
    args = ["changelog"]

    # Add user-specified changelog arguments (PR-specific args take precedence during PR events)
    if is_pr_event and inputs["cog_changelog_args_pr"].strip():
        args.extend(inputs["cog_changelog_args_pr"].strip().split())
    elif inputs["cog_changelog_args"].strip():
        args.extend(inputs["cog_changelog_args"].strip().split())

    # Add remote, owner, repo if available
    if remote and owner and repo:
        args.extend(["--remote", remote, "--owner", owner, "--repository", repo])

    # Choose pattern based on event type
    if is_pr_event:
        # For PR events, use the PR changelog pattern
        pr_pattern = inputs["pr_changelog_pattern"]
        if pr_pattern:
            args.append(pr_pattern)
            info(f"Using PR changelog pattern: {pr_pattern}")
    # For main branch events, use --at flag with tag prefix and version
    elif version:
        tag_prefix = get_tag_prefix()
        full_tag = f"{tag_prefix}{version}"
        args.extend(["--at", full_tag])
        info(f"Using tag-based changelog: {full_tag}")

    info(f"Generating changelog with: cog {' '.join(args)}")

    try:
        changelog = run_cog_command(args)
        info("Changelog generated successfully")
    except ReleaseWithCogError as e:
        # Fallback: retry without the revision-specific args (--at tag or
        # PR pattern like origin/main..HEAD) to produce a full-history changelog.
        # This fires on initial release when the target revision doesn't exist yet.
        warning(
            f"Changelog generation failed ({e}). "
            "Falling back to full-history changelog (expected on initial release).",
        )
        fallback_args = ["changelog"]
        if is_pr_event and inputs["cog_changelog_args_pr"].strip():
            fallback_args.extend(inputs["cog_changelog_args_pr"].strip().split())
        elif inputs["cog_changelog_args"].strip():
            fallback_args.extend(inputs["cog_changelog_args"].strip().split())
        if remote and owner and repo:
            fallback_args.extend(
                ["--remote", remote, "--owner", owner, "--repository", repo],
            )
        changelog = run_cog_command(fallback_args)
        info("Changelog generated successfully (full-history fallback)")

    end_group()

    return changelog


def post_pr_comment(  # noqa: C901, PLR0912, PLR0915
    inputs: dict[str, str],
    changelog: str,
    current_version: str,
    previous_version: str,
    owner_repo: tuple[str, str],
) -> tuple[str, str] | None:
    """Post or update PR comment with changelog.

    Args:
        inputs (dict[str, str]): Action inputs.
        changelog (str): Generated changelog.
        current_version (str): Current version string.
        previous_version (str): Previous version string.
        owner_repo (tuple[str, str]): Repository owner and name.

    Returns:
        tuple[str, str] | None: Tuple of (comment_id, comment_url) if successful, None otherwise.

    """
    start_group("Post or update PR comment")
    owner, repo = owner_repo

    try:
        # Get required environment variables
        token = inputs["package_tag_changelog_token"]
        server_url = inputs["forgejo_server_url"]
        pr_number = _get_pr_number_from_event()

        if not token:
            error("Forgejo token not available")
            end_group()
            return None

        if not server_url:
            error("Forgejo server URL not available")
            end_group()
            return None

        # Ensure server URL has protocol
        if not server_url.startswith(("http://", "https://")):
            server_url = f"https://{server_url}"

        # Create Forgejo API client
        client = ForgejoApiClient(base_url=server_url, token=token)

        if not pr_number:
            # Try to get PR number via current commit SHA
            commit_sha = get_env("GITHUB_SHA")
            if not commit_sha:
                error("No PR number from event payload and GITHUB_SHA not available")
                end_group()
                return None

            info(
                f"PR number not available from event payload, trying to find PR via commit SHA: {commit_sha}",
            )

            # Try to find PR containing this commit
            try:
                pr_data = client.get_pr_by_commit(
                    owner=owner,
                    repo=repo,
                    commit_sha=commit_sha,
                )
            except Exception as e:  # noqa: BLE001
                warning(f"Failed to look up PR by commit SHA: {e}")
                pr_data = None

            if pr_data and "number" in pr_data:
                pr_number = str(pr_data["number"])
                info(f"Found PR #{pr_number} containing commit {commit_sha}")
            else:
                error(f"No PR found containing commit {commit_sha}")
                end_group()
                return None

        info(
            f"Posting comment to PR #{pr_number} in {owner}/{repo}",
        )  # Create the comment body
        comment_header = inputs["comment_header"]
        comment_footer = inputs["comment_footer"]

        comment_body = f"""{comment_header}

**📦 Version Information**
- Current version: `{current_version or "Unknown"}`
- Previous version: `{previous_version or "Unknown"}`

{changelog}

{comment_footer}"""

        # Check for existing comment
        comment_identifier = comment_header
        existing_comment_id = None

        try:
            # Get existing comments
            comments = client.get_issue_comments(
                owner=owner,
                repo=repo,
                issue_number=int(pr_number),
            )

            # Find existing comment with our identifier
            for comment in comments:
                if comment.get("body") and comment_identifier in comment["body"]:
                    existing_comment_id = comment["id"]
                    info(f"Found existing comment with ID: {existing_comment_id}")
                    break

        except Exception as e:  # noqa: BLE001
            warning(f"Failed to check for existing comments: {e}")

        # Post or update comment
        if existing_comment_id:
            # Update existing comment
            info(
                f"Updating existing comment: {server_url}/{owner}/{repo}/pulls/{pr_number}#issuecomment-{existing_comment_id}",
            )
            response = client.edit_issue_comment(
                owner=owner,
                repo=repo,
                comment_id=existing_comment_id,
                body=comment_body,
            )
            comment_id = str(existing_comment_id)
        else:
            # Create new comment
            info("Creating new comment...")
            response = client.create_issue_comment(
                owner=owner,
                repo=repo,
                issue_number=int(pr_number),
                body=comment_body,
            )
            comment_id = str(response["id"])

        # Generate comment URL
        comment_url = response.get(
            "html_url",
            f"{server_url}/{owner}/{repo}/pulls/{pr_number}#issuecomment-{comment_id}",
        )

        info(f"Comment posted/updated successfully: {comment_url}")
        end_group()

        return comment_id, comment_url  # noqa: TRY300

    except Exception as e:  # noqa: BLE001
        error(f"Failed to post PR comment: {e}")
        end_group()
        return None


def create_forgejo_release(
    version: str,
    changelog: str,
    owner: str,
    repo: str,
    inputs: dict[str, str],
) -> str | None:
    """Create or update the Forgejo release for `version` (idempotent)."""
    if not version:
        info("No version available, skipping Forgejo release creation")
        return None

    start_group("Create Forgejo release")

    full_tag = f"{get_tag_prefix()}{version}"
    token = inputs["package_tag_changelog_token"]
    server_url = inputs["forgejo_server_url"]

    if not token:
        end_group()
        msg = "Forgejo token not available"
        raise ReleaseWithCogError(msg)

    if not server_url:
        end_group()
        msg = "Forgejo server URL not available"
        raise ReleaseWithCogError(msg)

    # Ensure server URL has protocol
    if not server_url.startswith(("http://", "https://")):
        server_url = f"https://{server_url}"

    try:
        # Create Forgejo API client
        client = ForgejoApiClient(base_url=server_url, token=token)

        # Releases are keyed by tag: creating one twice returns 409 Conflict, so
        # look the tag up first and update the existing release instead.
        existing_release = client.get_release_by_tag(
            owner=owner,
            repo=repo,
            tag=full_tag,
        )

        if existing_release:
            info(
                f"Release for tag {full_tag} already exists "
                f"(id {existing_release.get('id')}), updating it instead of creating",
            )
            response = client.edit_release(
                owner=owner,
                repo=repo,
                release_id=existing_release["id"],
                name=full_tag,
                body=changelog,
            )
            action = "updated"
        else:
            info(f"Creating Forgejo release for {owner}/{repo} tag {full_tag}")
            response = client.create_release(
                owner=owner,
                repo=repo,
                tag_name=full_tag,
                name=full_tag,
                body=changelog,
            )
            action = "created"

        # Convert Release object to JSON string for output
        release_url = response.get(
            "html_url",
            f"{server_url}/{owner}/{repo}/releases/tag/{full_tag}",
        )
        info(f"Forgejo release {action} successfully: {release_url}")
        set_output("forgejo_release_url", release_url)

        # Create a simple dict representation for JSON output
        release_dict = {
            "tag_name": full_tag,
            "name": full_tag,
            "body": changelog,
            "html_url": release_url,
            "id": response.get("id"),
        }

        end_group()
        return json.dumps(release_dict)

    except Exception as e:
        error(f"Failed to create Forgejo release {full_tag}: {e}")
        end_group()
        msg = f"Failed to create Forgejo release {full_tag}: {e}"
        raise ReleaseWithCogError(msg) from e


def ensure_new_version(previous_version: str, current_version: str) -> None:
    """Fail instead of releasing a tag that was already released."""
    if current_version != previous_version:
        return

    msg = (
        "Refusing to create a release: the version bump did not produce a new "
        f"version (still {current_version}, previous {previous_version}).\n"
        "See the `Semver release` group above for cog's output. A common cause "
        "is a monorepo package tag that was created manually instead of by "
        "cog: the package then has an empty commit range and `cog bump --auto` "
        "aborts with `No commit found to create a changelog`, leaving the "
        "global version unbumped. Either let cog create package tags, or pass "
        "explicit bump args (e.g. `cog_bump_args: --patch`)."
    )
    raise ReleaseWithCogError(msg)


def handle_pull_request_event(
    inputs: dict[str, str],
    remote: str,
    owner: str,
    repo: str,
    working_dir: str,
) -> None:
    """Generate the PR changelog, versions and comment (no bump)."""
    info("Processing PR event - generating changelog and posting comment")

    # PRs are not bumped, so report the latest released version as the previous
    # version and the version a merge would release as the current one.
    previous_version = get_cog_version(working_dir=working_dir)
    if previous_version == "0.0.0":
        notice("🎉 Initial release detected — starting from 0.0.0")

    next_version = compute_next_version(working_dir=working_dir)
    current_version = next_version or previous_version
    if not next_version:
        warning(
            "Could not predict the next version, reporting the last released "
            f"version ({previous_version}) as current version",
        )

    changelog = generate_changelog(
        inputs=inputs,
        remote=remote,
        owner=owner,
        repo=repo,
        version="",  # No version for PR events
        is_pr_event=True,
    )

    dev_version_suffix = inputs.get("dev_version_suffix", "_dev")
    next_dev_version = (
        f"{next_version}{dev_version_suffix}"
        if next_version
        else compute_next_dev_version(
            working_dir=working_dir,
            dev_version_suffix=dev_version_suffix,
        )
    )

    # Set outputs
    set_output("previous_version", previous_version)
    set_output("current_version", current_version)
    set_output("changelog", changelog)
    set_output("next_dev_version", next_dev_version)

    comment_result = post_pr_comment(
        inputs=inputs,
        changelog=changelog,
        current_version=current_version,
        previous_version=previous_version,
        owner_repo=(owner, repo),
    )

    if comment_result:
        comment_id, comment_url = comment_result
        set_output("comment_id", comment_id)
        set_output("comment_url", comment_url)
        info(f"PR comment posted: {comment_url}")
    else:
        warning("Failed to post PR comment")


def main() -> None:
    """Orchestrate the release process."""
    try:
        info("Starting release-with-cog Python implementation")

        # Detect event type
        is_pr = is_pull_request_event()
        info(f"Event type: {'Pull Request' if is_pr else 'Main Branch'}")
        debug(f"CHANGELOG.md exists: {Path('CHANGELOG.md').is_file()}")

        # Get action inputs
        inputs = get_action_inputs()

        # Always emit a defined release URL output, including for PR and skipped-release paths.
        set_output("forgejo_release_url", "")

        # Set default values
        remote, owner, repo = set_default_values(inputs=inputs)

        # Get working directory
        working_dir = inputs["working-directory"]

        if is_pr:
            handle_pull_request_event(
                inputs=inputs,
                remote=remote,
                owner=owner,
                repo=repo,
                working_dir=working_dir,
            )

        else:
            # Main Branch Event: Full release process (existing behavior)
            info("Processing main branch event - full release process")

            # Determine dry-run mode
            dry_run = determine_dry_run_mode(inputs=inputs)

            # Setup cog configuration
            setup_cog_configuration(
                inputs=inputs,
                remote=remote,
                owner=owner,
                repo=repo,
            )

            # Get previous version
            previous_version = get_cog_version(working_dir=working_dir)
            if previous_version == "0.0.0":
                notice("🎉 Initial release detected — starting from 0.0.0")
            set_output(name="previous_version", value=previous_version)

            # Bump version
            bump_succeeded = bump_version(
                inputs=inputs,
                dry_run=dry_run,
                working_dir=working_dir,
            )

            # Get current version (after bump)
            current_version = get_cog_version(working_dir)
            set_output("current_version", current_version)

            if dry_run:
                # cog bump --dry-run changed nothing: never release in this mode.
                notice(
                    "Dry-run mode: skipping changelog generation and release "
                    f"creation (would have released {current_version})",
                )
                info("Process completed successfully")
                return

            if not bump_succeeded or current_version == previous_version:
                ensure_new_version(previous_version, current_version)

            # Generate changelog
            changelog = generate_changelog(
                inputs=inputs,
                remote=remote,
                owner=owner,
                repo=repo,
                version=current_version,
                is_pr_event=False,
            )
            set_output(name="changelog", value=changelog)

            # Create Forgejo release if requested and version is available
            if inputs["create-forgejo-release"].lower() == "true" and current_version:
                release_response = create_forgejo_release(
                    version=current_version,
                    changelog=changelog,
                    owner=owner,
                    repo=repo,
                    inputs=inputs,
                )
                if release_response:
                    set_output("forgejo_release_output", release_response)

        info("Process completed successfully")

    except ReleaseWithCogError as e:
        error(f"Process failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
