"""Open a pull request for a promoted hypothesis.

Uses PyGithub when available (so the agent can run from inside an AWS
Batch job with only a token). Falls back to ``gh`` CLI via subprocess
when PyGithub is not importable.

The PR body is fully structured: hypothesis, evidence, gate results,
suggested lock diff. Auto-merge is OFF — Charles reviews every PR.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import subprocess
from dataclasses import dataclass
from typing import Any, Protocol

from optionsr_hypothesis.models import Hypothesis, HypothesisVerdict
from optionsr_hypothesis.safety import KERNEL_LIMITATION_NOTE

logger = logging.getLogger(__name__)

DEFAULT_BASE_BRANCH = "main"
DEFAULT_PR_LABEL = "hypothesis-agent"


@dataclass(frozen=True)
class PRArtifact:
    branch: str
    title: str
    body: str
    lock_diff: dict[str, Any]


def _branch_name(hypothesis: Hypothesis) -> str:
    stamp = datetime.datetime.now(tz=datetime.UTC).strftime("%Y%m%d")
    return f"hypothesis/{hypothesis.sleeve_id}/{stamp}-{hypothesis.hypothesis_id}"


def _title(hypothesis: Hypothesis, verdict: HypothesisVerdict) -> str:
    keys = ", ".join(sorted(hypothesis.param_delta.keys()))
    uplift = (
        f"+{verdict.sharpe_uplift_pct:.0%}"
        if verdict.sharpe_uplift_pct is not None
        else "n/a"
    )
    return f"hypothesis({hypothesis.sleeve_id}): {keys} (Sharpe {uplift})"


def _body(
    hypothesis: Hypothesis,
    verdict: HypothesisVerdict,
    *,
    current_lock: dict[str, Any],
    artifact_uri: str | None,
) -> str:
    lock_diff_lines = []
    proposed = {**current_lock, **hypothesis.param_delta}
    for key in sorted(set(current_lock) | set(proposed)):
        before = current_lock.get(key, "(unset)")
        after = proposed.get(key, "(unset)")
        marker = "  " if before == after else "→ "
        lock_diff_lines.append(f"{marker}{key}: {before}  →  {after}")

    return f"""## Hypothesis

- sleeve: `{hypothesis.sleeve_id}`
- source: `{hypothesis.source.value}`
- hypothesis_id: `{hypothesis.hypothesis_id}`
- created_at: `{hypothesis.created_at}`

### Rationale

{hypothesis.rationale}

### Risk to existing lock

{hypothesis.risk_to_existing_lock}

## Evidence

| metric | new lock | current lock | delta |
|---|---|---|---|
| Sharpe | `{verdict.new_sharpe}` | `{verdict.current_lock_sharpe}` | `{verdict.sharpe_uplift_pct}` |
| OOS/IS | `{verdict.oos_is_ratio}` | `n/a` | n/a |
| Gate passed | `{verdict.gate_passed}` | — | — |

### Gate failures

{verdict.gate_failures or "none"}

## Suggested lock diff

```
{chr(10).join(lock_diff_lines)}
```

## Param delta

```json
{json.dumps(hypothesis.param_delta, indent=2, sort_keys=True)}
```

## Sweep artifact

`{artifact_uri or "n/a"}`

## Reviewer checklist

- [ ] Sleeve carve-out gates considered (0DTE / I39 / I78 / D)
- [ ] OOS/IS sensible vs Sleeve Research Plan v1
- [ ] No gate-threshold mutation
- [ ] Sharpe uplift ≥ 10% holds after manual spot-check
- [ ] No earnings-blackout overlap

## Notes

- Auto-merge is **OFF** on hypothesis-agent PRs by policy.
- Phase 4 paper boundary held — this PR does not touch any live-money path.
- {KERNEL_LIMITATION_NOTE}
"""


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------


class PRBackend(Protocol):
    def open_pr(
        self,
        *,
        repo: str,
        base: str,
        head: str,
        title: str,
        body: str,
        labels: list[str],
    ) -> str: ...


class PyGithubBackend:  # pragma: no cover — exercised in production only
    """Default backend, used when running inside Batch with a PAT."""

    def __init__(self, *, token: str | None = None) -> None:
        from github import Github

        token = token or os.environ.get("GITHUB_TOKEN")
        if not token:
            raise RuntimeError("GITHUB_TOKEN required for PyGithubBackend")
        self._gh = Github(token)

    def open_pr(
        self,
        *,
        repo: str,
        base: str,
        head: str,
        title: str,
        body: str,
        labels: list[str],
    ) -> str:
        repo_obj = self._gh.get_repo(repo)
        pr = repo_obj.create_pull(title=title, body=body, base=base, head=head, draft=True)
        if labels:
            try:
                pr.add_to_labels(*labels)
            except Exception as exc:  # noqa: BLE001
                logger.warning("could not add labels %s: %s", labels, exc)
        return pr.html_url


class GHCliBackend:
    """Fallback for shells that have ``gh`` configured."""

    def open_pr(
        self,
        *,
        repo: str,
        base: str,
        head: str,
        title: str,
        body: str,
        labels: list[str],
    ) -> str:
        cmd = [
            "gh",
            "pr",
            "create",
            "--repo",
            repo,
            "--base",
            base,
            "--head",
            head,
            "--title",
            title,
            "--body",
            body,
            "--draft",
        ]
        for label in labels:
            cmd.extend(["--label", label])
        proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
        return proc.stdout.strip()


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def build_pr_artifact(
    hypothesis: Hypothesis,
    verdict: HypothesisVerdict,
    *,
    current_lock: dict[str, Any],
    artifact_uri: str | None = None,
) -> PRArtifact:
    branch = _branch_name(hypothesis)
    title = _title(hypothesis, verdict)
    body = _body(hypothesis, verdict, current_lock=current_lock, artifact_uri=artifact_uri)
    return PRArtifact(
        branch=branch,
        title=title,
        body=body,
        lock_diff={**current_lock, **hypothesis.param_delta},
    )


def open_pr(
    artifact: PRArtifact,
    *,
    backend: PRBackend,
    repo: str,
    base: str = DEFAULT_BASE_BRANCH,
    label: str = DEFAULT_PR_LABEL,
) -> str:
    return backend.open_pr(
        repo=repo,
        base=base,
        head=artifact.branch,
        title=artifact.title,
        body=artifact.body,
        labels=[label],
    )
