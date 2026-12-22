"""Find image pulls in CI files by parsing them, not by matching text.

Workflow YAML is parsed, each `run:` script is tokenized with shlex across lines and shell
operators, and each command is classified. A pull is found in `a && docker pull x`,
`if docker pull x`, `sudo docker pull x`, `docker compose pull`, a container started without
`--pull=never` (it pulls a missing image) and `--pull` build flags. Quoted text (a jq filter or an
echo that mentions the command) is one token and never matches.
As decided in docs/adr/comfyui_python312_cuda128_image_adr.md
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Iterator
from pathlib import Path

import yaml

SHELL_WORDS = {"then", "do", "else", "elif", "if", "while", "until", "!", "{", "}", "time", "$"}
OPERATOR_CHARS = set(";&|()")
WRAPPERS = {"sudo", "env", "timeout", "nice", "ionice", "command", "exec", "probe_command", "xargs", "nohup", "setsid", "stdbuf"}
DOCKER_BINARIES = {"docker", "docker-compose", "podman"}
OPTIONS_WITH_VALUE = {"--config", "-H", "--host", "--context", "-c", "-l", "--log-level", "--tlscacert", "--tlscert", "--tlskey",
                       "-f", "--file", "-p", "--project-name", "--profile", "--env-file", "--project-directory"}
# Subcommands that start a container or service; a missing image is pulled unless `--pull never`.
IMPLICIT_PULL = {"run", "create"}
COMPOSE_IMPLICIT_PULL = {"up", "run", "create"}


def tokenize(script: str) -> list[list[str]]:
    """Split a shell script into commands (argv lists) at operators, keywords and newlines."""
    text = script.replace("\\\n", " ").replace("`", " ( ")
    commands: list[list[str]] = []
    for line in text.splitlines():
        lexer = shlex.shlex(line, posix=True, punctuation_chars="".join(OPERATOR_CHARS))
        lexer.whitespace_split = True
        lexer.commenters = "#"
        try:
            tokens = list(lexer)
        except ValueError:
            tokens = line.split()  # unbalanced quote (heredoc or expression): conservative split
        current: list[str] = []
        for token in tokens:
            if token in SHELL_WORDS or (token and set(token) <= OPERATOR_CHARS):
                if current:
                    commands.append(current)
                current = []
            else:
                current.append(token)
        if current:
            commands.append(current)
    return commands


def _is_prefix(tokens: list[str]) -> bool:
    return all(
        t in WRAPPERS or t.isdigit() or t.startswith("-") or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", t)
        for t in tokens
    )


def pull_reason(argv: list[str]) -> str | None:
    """Why this command pulls an image, or None."""
    index = next((i for i, t in enumerate(argv) if os.path.basename(t) in DOCKER_BINARIES), None)
    if index is None or not _is_prefix(argv[:index]):
        return None
    binary = os.path.basename(argv[index])
    args = argv[index + 1:]
    positional: list[str] = []
    skip = False
    for token in args:
        if skip:
            skip = False
        elif token in OPTIONS_WITH_VALUE:
            skip = True
        elif not token.startswith("-"):
            positional.append(token)
    if binary == "docker-compose":
        positional.insert(0, "compose")
    sub = positional[0] if positional else ""
    pull_flag = any(a == "--pull" or a.startswith("--pull=") for a in args)
    pull_never = "--pull=never" in args or any(a == "--pull" and args[i + 1:i + 2] == ["never"] for i, a in enumerate(args))
    if sub == "pull" or positional[:2] == ["image", "pull"]:
        return "pull"
    if sub == "compose":
        action = positional[1] if len(positional) > 1 else ""
        if action == "pull":
            return "compose pull"
        if action in COMPOSE_IMPLICIT_PULL and not pull_never:
            return f"compose {action} without --pull never"
    if sub in IMPLICIT_PULL and not pull_never:
        return f"{sub} without --pull never"
    if sub in {"build", "buildx"} and pull_flag and not pull_never:
        return "build --pull"
    return None


def script_pulls(script: str) -> list[str]:
    return [reason for argv in tokenize(script) if (reason := pull_reason(argv))]


def ci_steps(path: Path) -> Iterator[dict]:
    """Steps of a workflow file or of a composite action."""
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if "jobs" in document:
        for job in document["jobs"].values():
            yield from job.get("steps", [])
    else:
        yield from document["runs"].get("steps", [])


def step_pulls(step: dict) -> list[str]:
    found = script_pulls(step["run"]) if "run" in step else []
    if str(step.get("uses", "")).startswith("docker/build-push-action"):
        if str((step.get("with") or {}).get("pull")).lower() == "true":
            found.append("build-push-action pull: true")
    return found
