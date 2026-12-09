"""Guardrails for privileged GitHub Actions workflows (PSMDB-2361).

Workflows triggered by ``issue_comment``, ``pull_request_target`` or ``workflow_run``
run with a write-scoped token even for fork pull requests. They must never execute
code from the PR head and must not persist the token in the checkout's git config.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

WORKFLOWS_DIR = Path(__file__).resolve().parents[2] / ".github" / "workflows"
PRIVILEGED_EVENTS = {"issue_comment", "pull_request_target", "workflow_run"}
CHECKOUT_PREFIX = "actions/checkout@"
TRUSTED_PATH = "trusted"


def _triggers(doc: dict) -> set[str]:
    # PyYAML parses the bare key ``on`` as boolean True.
    on = doc.get("on", doc.get(True))
    if isinstance(on, str):
        return {on}
    if isinstance(on, list):
        return set(on)
    if isinstance(on, dict):
        return set(on)
    return set()


def _privileged_workflows() -> list[Path]:
    found = []
    for path in sorted(WORKFLOWS_DIR.glob("*.y*ml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if _triggers(doc) & PRIVILEGED_EVENTS:
            found.append(path)
    return found


def _steps(doc: dict):
    for job in (doc.get("jobs") or {}).values():
        for step in job.get("steps") or []:
            yield step


PRIVILEGED = _privileged_workflows()


def test_slash_command_workflows_are_covered() -> None:
    names = {p.name for p in PRIVILEGED}
    assert {"impact-slash-commands.yml", "governance-slash-commands.yml"} <= names


@pytest.mark.parametrize("path", PRIVILEGED, ids=lambda p: p.name)
def test_checkouts_do_not_persist_credentials(path: Path) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    for step in _steps(doc):
        if str(step.get("uses", "")).startswith(CHECKOUT_PREFIX):
            with_ = step.get("with") or {}
            assert with_.get("persist-credentials") is False, (
                f"{path.name}: step {step.get('name')!r} must set persist-credentials: false"
            )


@pytest.mark.parametrize("path", PRIVILEGED, ids=lambda p: p.name)
def test_pr_head_checkout_is_isolated_from_trusted_code(path: Path) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    for step in _steps(doc):
        if not str(step.get("uses", "")).startswith(CHECKOUT_PREFIX):
            continue
        with_ = step.get("with") or {}
        if "head" in str(with_.get("ref", "")):
            path_value = str(with_.get("path", "")).strip()
            assert path_value and path_value != TRUSTED_PATH, (
                f"{path.name}: PR head must be checked out into its own data-only path"
            )


def _checks_out_pr_head(doc: dict) -> bool:
    return any(
        str(step.get("uses", "")).startswith(CHECKOUT_PREFIX)
        and "head" in str((step.get("with") or {}).get("ref", ""))
        for step in _steps(doc)
    )


@pytest.mark.parametrize("path", PRIVILEGED, ids=lambda p: p.name)
def test_executed_code_comes_from_trusted_checkout(path: Path) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not _checks_out_pr_head(doc):
        # Only the default branch is in the workspace, so everything executed is trusted.
        return
    for step in _steps(doc):
        run = str(step.get("run", ""))
        for match in re.finditer(r"python[0-9.]*\s+(?:-m\s+pip\s+install\s+-r\s+)?(\S+)", run):
            target = match.group(1).strip("\"'")
            if target.endswith((".py", ".txt")):
                assert f"{TRUSTED_PATH}/" in target, (
                    f"{path.name}: {target!r} must be loaded from the trusted checkout"
                )
        script = str((step.get("with") or {}).get("script", ""))
        for req in re.findall(r"require\(\s*[\"'](\.[^\"']+)[\"']\s*\)", script):
            assert req.startswith(f"./{TRUSTED_PATH}/"), (
                f"{path.name}: require({req!r}) must load from the trusted checkout"
            )


@pytest.mark.parametrize("path", PRIVILEGED, ids=lambda p: p.name)
def test_no_step_outputs_interpolated_into_code(path: Path) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    for step in _steps(doc):
        code = str(step.get("run", "")) + str((step.get("with") or {}).get("script", ""))
        assert "${{" not in code, (
            f"{path.name}: step {step.get('name')!r} interpolates expressions into code; pass them via env"
        )
