# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "httpx>=0.28",
#   "pydantic>=2.9",
#   "pydantic-settings>=2.6",
#   "rich>=13.9",
#   "typer>=0.15",
# ]
# ///
"""Verify signed annotated SemVer release tags and render verified release notes.

Enforces dedicated agent GPG signing key verification, exact tag-to-commit binding,
main-branch reachability, strict SemVer latest classification, non-overwrite release
guards, and build-metadata commit/digest equivalence.
As decided in docs/adr/comfyui_python312_cuda128_image_adr.md
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Final

import httpx
import typer
from pydantic import BaseModel, Field
from rich.console import Console

EXPECTED_AGENT_PRIMARY_FPR: Final = "1AF0DEB701E00FAAC58A16388BA5BDD9DF9E6EBD"
SEMVER_TAG_RE: Final = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
DIGEST_RE: Final = re.compile(r"^sha256:[0-9a-f]{64}$")

app = typer.Typer(add_completion=False, pretty_exceptions_show_locals=False)
console = Console(stderr=True)


class GitTagObject(BaseModel):
    sha: str
    type: str


class GitTagVerification(BaseModel):
    verified: bool
    reason: str


class GitHubTagResponse(BaseModel):
    tag: str
    sha: str
    object: GitTagObject
    verification: GitTagVerification


GitHubTagResponse.model_rebuild()


class AppModeEvidence(BaseModel):
    image_config: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    frontend_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    carrier_manifest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    qualification_receipt: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    cpu: bool = Field(strict=True)
    chromium: bool = Field(strict=True)


class BuildMetadata(BaseModel):
    image_name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    tag: str = Field(min_length=1)
    push: bool
    registry: str = Field(min_length=1)
    repository: str = Field(min_length=1)
    digest: str = Field(min_length=1)
    full_image: str = Field(min_length=1)
    full_image_by_digest: str = Field(min_length=1)
    all_tags: str = Field(min_length=1)
    commit_sha: str = Field(min_length=40, max_length=40)
    app_mode: AppModeEvidence


def parse_semver_tag(tag: str) -> tuple[int, int, int]:
    match = SEMVER_TAG_RE.match(tag)
    if not match:
        raise ValueError(f"Release tag {tag!r} does not match required vX.Y.Z SemVer format.")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def extract_validsig_primary_fingerprint(raw_status: str) -> str:
    """Return the primary key fingerprint from git verify-tag --raw stderr."""
    for line in raw_status.splitlines():
        parts = line.strip().split()
        if len(parts) >= 3 and parts[0] == "[GNUPG:]" and parts[1] == "VALIDSIG":
            # Format: [GNUPG:] VALIDSIG <sig_fpr> <date> <ts> <exp> <ver> <res> <pk> <hash> <class> [<primary_fpr>]
            return (parts[11] if len(parts) >= 12 else parts[2]).upper()
    raise RuntimeError(f"No [GNUPG:] VALIDSIG status line found in GPG verification output:\n{raw_status}")


def is_strictly_latest_semver(tag: str, existing_tags: list[str], commit_sha: str, main_head_sha: str) -> bool:
    """True only when tag is strictly higher than every other vX.Y.Z tag and sits at origin/main HEAD."""
    if commit_sha != main_head_sha:
        return False
    target = parse_semver_tag(tag)
    for other in existing_tags:
        if other == tag:
            continue
        match = SEMVER_TAG_RE.match(other)
        if not match:
            continue
        other_ver = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if other_ver >= target:
            return False
    return True


def _run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 30.0,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (rc={proc.returncode}): {' '.join(cmd)}\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
    return proc


def verify_tag_gpg_signer(repo_dir: Path, tag: str, public_key_path: Path, expected_fpr: str) -> str:
    """Verify the annotated tag cryptographically against a pinned public key in an isolated GNUPGHOME."""
    if not public_key_path.is_file():
        raise RuntimeError(f"Pinned agent public key file missing: {public_key_path}")
    with tempfile.TemporaryDirectory(prefix="release-gpg-") as tmp:
        gnupg_home = Path(tmp) / "gnupg"
        gnupg_home.mkdir(mode=0o700)
        env = dict(os.environ)
        env["GNUPGHOME"] = str(gnupg_home)
        _run(["gpg", "--batch", "--import", str(public_key_path)], cwd=repo_dir, env=env)
        proc = _run(["git", "verify-tag", "--raw", f"refs/tags/{tag}"], cwd=repo_dir, env=env, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"git verify-tag failed for {tag!r}:\n{proc.stderr}")
        actual_fpr = extract_validsig_primary_fingerprint(proc.stderr)
        if actual_fpr != expected_fpr.upper():
            raise RuntimeError(
                f"Tag {tag!r} signed by primary fingerprint {actual_fpr}, "
                f"expected dedicated agent key {expected_fpr.upper()}."
            )
        return actual_fpr


def verify_github_tag_and_release(
    *,
    repo: str,
    tag: str,
    tag_sha: str,
    commit_sha: str,
    token: str,
    api_base: str = "https://api.github.com",
    client: httpx.Client | None = None,
) -> GitHubTagResponse:
    """Confirm GitHub tag signature verification, exact tag/object binding, and absence of existing Release."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    owns_client = client is None
    http = client or httpx.Client(timeout=20.0)
    try:
        tag_resp = http.get(f"{api_base}/repos/{repo}/git/tags/{tag_sha}", headers=headers)
        if tag_resp.status_code != 200:
            raise RuntimeError(
                f"GitHub git/tags lookup failed for {tag_sha}: HTTP {tag_resp.status_code} {tag_resp.text}"
            )
        parsed = GitHubTagResponse.model_validate(tag_resp.json())
        if parsed.tag != tag:
            raise RuntimeError(f"Tag object name mismatch: API returned {parsed.tag!r}, expected {tag!r}.")
        if parsed.object.type != "commit":
            raise RuntimeError(f"Tag object targets {parsed.object.type!r}, expected 'commit'.")
        if parsed.object.sha != commit_sha:
            raise RuntimeError(
                f"Tag object commit mismatch: API returned {parsed.object.sha}, expected {commit_sha}."
            )
        if not parsed.verification.verified or parsed.verification.reason != "valid":
            raise RuntimeError(
                f"GitHub tag signature verification failed for {tag!r}: "
                f"verified={parsed.verification.verified}, reason={parsed.verification.reason!r}."
            )

        rel_resp = http.get(f"{api_base}/repos/{repo}/releases/tags/{tag}", headers=headers)
        if rel_resp.status_code == 200:
            raise RuntimeError(f"GitHub Release for {tag!r} already exists; refusing to overwrite.")
        if rel_resp.status_code != 404:
            raise RuntimeError(
                f"Unexpected HTTP {rel_resp.status_code} checking existing GitHub Release for {tag!r}: {rel_resp.text}"
            )
        return parsed
    finally:
        if owns_client:
            http.close()


def build_release_notes(
    *,
    metadata_dir: Path,
    expected_tag: str,
    expected_version: str,
    expected_commit_sha: str,
    expected_tag_sha: str,
    expected_count: int,
    signer_fpr: str,
) -> str:
    """Validate all image build-metadata JSON files and render Markdown release notes."""
    files = sorted(metadata_dir.glob("build-metadata-*.json"))
    if expected_count <= 0 or len(files) != expected_count:
        raise RuntimeError(
            f"Expected {expected_count} build-metadata files for {expected_tag!r}, found {len(files)}."
        )
    lines = [
        f"## Signed Release {expected_tag}",
        "",
        f"- Commit: `{expected_commit_sha}`",
        f"- Signed annotated tag object: `{expected_tag_sha}`",
        f"- Verified agent GPG primary fingerprint: `{signer_fpr}`",
        "",
        "The signed Git revision contains the App Mode frontend's corresponding source patch, license, and build instructions.",
        "",
        "## Published Docker Images",
        "",
    ]
    seen_images: set[str] = set()
    frontend_manifest: str | None = None
    for path in files:
        meta = BuildMetadata.model_validate_json(path.read_text(encoding="utf-8"))
        if not meta.push:
            raise RuntimeError(f"{path.name}: push must be true for release metadata.")
        if meta.commit_sha != expected_commit_sha:
            raise RuntimeError(
                f"{path.name}: commit_sha {meta.commit_sha} != verified release commit {expected_commit_sha}."
            )
        if meta.version != expected_version:
            raise RuntimeError(f"{path.name}: version {meta.version!r} != expected {expected_version!r}.")
        if meta.tag != expected_tag:
            raise RuntimeError(f"{path.name}: tag {meta.tag!r} != expected {expected_tag!r}.")
        if not DIGEST_RE.match(meta.digest):
            raise RuntimeError(f"{path.name}: invalid OCI digest {meta.digest!r}.")
        if not meta.full_image_by_digest.endswith(f"@{meta.digest}"):
            raise RuntimeError(
                f"{path.name}: full_image_by_digest {meta.full_image_by_digest!r} does not match {meta.digest}."
            )
        if meta.image_name in seen_images:
            raise RuntimeError(f"Duplicate metadata for image {meta.image_name!r}.")
        seen_images.add(meta.image_name)
        if not (meta.app_mode.cpu and meta.app_mode.chromium):
            raise RuntimeError(f"{path.name}: native App Mode CPU and Chromium must both pass.")
        if frontend_manifest is None:
            frontend_manifest = meta.app_mode.frontend_manifest_sha256
        elif meta.app_mode.frontend_manifest_sha256 != frontend_manifest:
            raise RuntimeError(f"{path.name}: App Mode frontend manifest differs between release variants.")

        lines.extend(
            [
                f"### `{meta.image_name}`",
                "",
                "```bash",
                f"docker pull {meta.full_image_by_digest}",
                "```",
                "",
                f"- Digest: `{meta.digest}`",
                f"- Tags: `{meta.all_tags}`",
                f"- CPU and Chromium tested OCI config: `{meta.app_mode.image_config}`",
                f"- Signed stock carrier manifest: `{meta.app_mode.carrier_manifest}`",
                f"- Qualification receipt SHA-256: `{meta.app_mode.qualification_receipt}`",
                f"- App Mode frontend manifest SHA-256: `{meta.app_mode.frontend_manifest_sha256}`",
                "",
            ]
        )
    return "\n".join(lines)


@app.command("verify-tag")
def verify_tag_cmd(
    tag: str = typer.Option(..., "--tag"),
    event_sha: str = typer.Option(..., "--event-sha"),
    repo: str = typer.Option(..., "--repo"),
    repo_dir: Path = typer.Option(Path("."), "--repo-dir"),
    public_key: Path = typer.Option(Path("docs/agent-signing-public.asc"), "--public-key"),
    expected_fpr: str = typer.Option(EXPECTED_AGENT_PRIMARY_FPR, "--expected-fpr"),
    github_output: Path | None = typer.Option(None, "--github-output"),
) -> None:
    major, minor, patch = parse_semver_tag(tag)
    version = f"{major}.{minor}.{patch}"
    token = os.environ.get("GH_TOKEN", "").strip()
    if not token:
        raise RuntimeError("GH_TOKEN environment variable is required.")

    _run(
        [
            "git",
            "fetch",
            "--no-tags",
            "origin",
            "+refs/heads/main:refs/remotes/origin/main",
            f"+refs/tags/{tag}:refs/tags/{tag}",
        ],
        cwd=repo_dir,
    )
    _run(["git", "fetch", "--tags", "origin"], cwd=repo_dir)

    obj_type = _run(["git", "cat-file", "-t", f"refs/tags/{tag}"], cwd=repo_dir).stdout.strip()
    if obj_type != "tag":
        raise RuntimeError(f"Release tag {tag!r} has object type {obj_type!r}; annotated signed tag required.")

    tag_body = _run(["git", "cat-file", "-p", f"refs/tags/{tag}"], cwd=repo_dir).stdout
    if "-----BEGIN PGP SIGNATURE-----" not in tag_body:
        raise RuntimeError(f"Annotated tag {tag!r} does not contain a PGP signature block.")

    tag_sha = _run(["git", "rev-parse", f"refs/tags/{tag}"], cwd=repo_dir).stdout.strip()
    commit_sha = _run(["git", "rev-parse", f"refs/tags/{tag}^{{commit}}"], cwd=repo_dir).stdout.strip()
    if commit_sha != event_sha:
        raise RuntimeError(
            f"Tag {tag!r} resolves to commit {commit_sha}, which does not match workflow event SHA {event_sha}."
        )

    main_head = _run(["git", "rev-parse", "origin/main"], cwd=repo_dir).stdout.strip()
    ancestor_check = _run(
        ["git", "merge-base", "--is-ancestor", commit_sha, "origin/main"],
        cwd=repo_dir,
        check=False,
    )
    if ancestor_check.returncode != 0:
        raise RuntimeError(f"Tagged commit {commit_sha} is not reachable from origin/main ({main_head}).")

    key_path = public_key if public_key.is_absolute() else (repo_dir / public_key).resolve()
    signer_fpr = verify_tag_gpg_signer(repo_dir, tag, key_path, expected_fpr)
    verify_github_tag_and_release(
        repo=repo,
        tag=tag,
        tag_sha=tag_sha,
        commit_sha=commit_sha,
        token=token,
    )

    all_tags = _run(["git", "tag", "-l", "v*"], cwd=repo_dir).stdout.splitlines()
    latest = is_strictly_latest_semver(tag, all_tags, commit_sha, main_head)

    result = {
        "tag": tag,
        "version": version,
        "commit_sha": commit_sha,
        "tag_sha": tag_sha,
        "signer_fpr": signer_fpr,
        "is_latest": "true" if latest else "false",
    }
    if github_output is not None:
        with github_output.open("a", encoding="utf-8", newline="\n") as fh:
            for k, v in result.items():
                fh.write(f"{k}={v}\n")
    console.print(f"[green]Verified signed release tag {tag}:[/green] {result}")
    print(json.dumps(result))


@app.command("check-promotion")
def check_promotion_cmd(
    tag: str = typer.Option(..., "--tag"),
    commit_sha: str = typer.Option(..., "--commit-sha"),
    tag_sha: str = typer.Option(..., "--tag-sha"),
    repo_dir: Path = typer.Option(Path("."), "--repo-dir"),
    github_output: Path | None = typer.Option(None, "--github-output"),
) -> None:
    """Re-verify remote tag identity and live latest eligibility immediately before promotion."""
    parse_semver_tag(tag)
    _run(
        [
            "git",
            "fetch",
            "--no-tags",
            "origin",
            "+refs/heads/main:refs/remotes/origin/main",
            f"+refs/tags/{tag}:refs/tags/{tag}",
        ],
        cwd=repo_dir,
    )
    _run(["git", "fetch", "--tags", "origin"], cwd=repo_dir)

    remote_line = _run(["git", "ls-remote", "origin", f"refs/tags/{tag}"], cwd=repo_dir).stdout.strip()
    if not remote_line:
        raise RuntimeError(f"Remote tag refs/tags/{tag} no longer exists on origin.")
    remote_tag_sha = remote_line.split()[0]
    if remote_tag_sha != tag_sha:
        raise RuntimeError(
            f"Remote tag refs/tags/{tag} moved from validated {tag_sha} to {remote_tag_sha}; refusing to publish."
        )

    resolved_commit = _run(["git", "rev-parse", f"refs/tags/{tag}^{{commit}}"], cwd=repo_dir).stdout.strip()
    if resolved_commit != commit_sha:
        raise RuntimeError(
            f"Tag {tag!r} now resolves to commit {resolved_commit}, expected {commit_sha}."
        )

    main_head = _run(["git", "rev-parse", "origin/main"], cwd=repo_dir).stdout.strip()
    all_tags = _run(["git", "tag", "-l", "v*"], cwd=repo_dir).stdout.splitlines()
    latest = is_strictly_latest_semver(tag, all_tags, commit_sha, main_head)
    value = "true" if latest else "false"
    if github_output is not None:
        with github_output.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(f"is_latest={value}\n")
    console.print(f"[green]Promotion check for {tag}:[/green] tag_sha={remote_tag_sha} is_latest={value}")
    print(json.dumps({"tag": tag, "tag_sha": remote_tag_sha, "commit_sha": commit_sha, "is_latest": value}))


@app.command("render-release-notes")
def render_release_notes_cmd(
    metadata_dir: Path = typer.Option(..., "--metadata-dir"),
    tag: str = typer.Option(..., "--tag"),
    version: str = typer.Option(..., "--version"),
    commit_sha: str = typer.Option(..., "--commit-sha"),
    tag_sha: str = typer.Option(..., "--tag-sha"),
    signer_fpr: str = typer.Option(..., "--signer-fpr"),
    expected_count: int = typer.Option(..., "--expected-count"),
    output: Path = typer.Option(..., "--output"),
) -> None:
    notes = build_release_notes(
        metadata_dir=metadata_dir,
        expected_tag=tag,
        expected_version=version,
        expected_commit_sha=commit_sha,
        expected_tag_sha=tag_sha,
        expected_count=expected_count,
        signer_fpr=signer_fpr,
    )
    output.write_text(notes, encoding="utf-8", newline="\n")
    console.print(f"[green]Wrote verified release notes to[/green] {output}")


if __name__ == "__main__":
    app()
