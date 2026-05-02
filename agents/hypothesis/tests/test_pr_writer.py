from __future__ import annotations

from typing import Any

import pytest

from optionsr_hypothesis.models import Hypothesis, HypothesisVerdict, ProposalSource, Verdict
from optionsr_hypothesis.pr_writer import (
    DEFAULT_BASE_BRANCH,
    DEFAULT_PR_LABEL,
    GHCliBackend,
    PRBackend,
    build_pr_artifact,
    open_pr,
)


def _hyp() -> Hypothesis:
    return Hypothesis(
        sleeve_id="A",
        source=ProposalSource.BAYESIAN,
        param_delta={"lookback": 66},
        rationale="local nudge based on 30d slippage",
        expected_improvement=0.07,
        risk_to_existing_lock="low",
    )


def _verdict() -> HypothesisVerdict:
    return HypothesisVerdict(
        hypothesis_id="hyp-x",
        verdict=Verdict.PROMOTE,
        new_sharpe=1.45,
        current_lock_sharpe=1.20,
        sharpe_uplift_pct=0.21,
        oos_is_ratio=0.85,
        gate_passed=True,
    )


def test_build_pr_artifact_branch_format():
    artifact = build_pr_artifact(_hyp(), _verdict(), current_lock={"lookback": 60})
    assert artifact.branch.startswith("hypothesis/A/")
    assert "lookback" in artifact.title
    assert "Sharpe" in artifact.title


def test_build_pr_artifact_body_contains_kernel_disclaimer():
    artifact = build_pr_artifact(_hyp(), _verdict(), current_lock={"lookback": 60})
    assert "synthetic-kernel" in artifact.body
    assert "Auto-merge" in artifact.body
    assert "Phase 4" in artifact.body


def test_build_pr_artifact_body_contains_lock_diff():
    artifact = build_pr_artifact(_hyp(), _verdict(),
                                 current_lock={"lookback": 60, "ema_fib_variant": 21})
    assert "lookback: 60  →  66" in artifact.body
    assert "ema_fib_variant: 21" in artifact.body


def test_build_pr_artifact_body_contains_param_delta_json():
    artifact = build_pr_artifact(_hyp(), _verdict(), current_lock={"lookback": 60})
    assert "\"lookback\": 66" in artifact.body


def test_build_pr_artifact_uplift_unset_renders():
    v = HypothesisVerdict(
        hypothesis_id="hyp-x",
        verdict=Verdict.PROMOTE,
        new_sharpe=1.45,
    )
    artifact = build_pr_artifact(_hyp(), v, current_lock={"lookback": 60})
    assert "Sharpe n/a" in artifact.title


class _RecordingBackend:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def open_pr(self, *, repo, base, head, title, body, labels) -> str:
        self.calls.append(
            {"repo": repo, "base": base, "head": head, "title": title,
             "body": body, "labels": labels}
        )
        return f"https://github.com/{repo}/pull/1"


def test_open_pr_dispatches_to_backend():
    artifact = build_pr_artifact(_hyp(), _verdict(), current_lock={"lookback": 60})
    backend = _RecordingBackend()
    url = open_pr(artifact, backend=backend, repo="o/r")
    assert url == "https://github.com/o/r/pull/1"
    assert backend.calls[0]["base"] == DEFAULT_BASE_BRANCH
    assert backend.calls[0]["labels"] == [DEFAULT_PR_LABEL]
    assert backend.calls[0]["head"] == artifact.branch


def test_open_pr_uses_custom_label_and_base():
    artifact = build_pr_artifact(_hyp(), _verdict(), current_lock={"lookback": 60})
    backend = _RecordingBackend()
    open_pr(artifact, backend=backend, repo="o/r", base="develop", label="experiment")
    assert backend.calls[0]["base"] == "develop"
    assert backend.calls[0]["labels"] == ["experiment"]


def test_gh_cli_backend_invocation(monkeypatch: pytest.MonkeyPatch):
    captured: dict[str, Any] = {}

    class _DummyProc:
        stdout = "https://github.com/o/r/pull/2\n"

    def fake_run(cmd, check, capture_output, text):
        captured["cmd"] = cmd
        return _DummyProc()

    monkeypatch.setattr("optionsr_hypothesis.pr_writer.subprocess.run", fake_run)
    backend = GHCliBackend()
    url = backend.open_pr(repo="o/r", base="main", head="x", title="t", body="b",
                          labels=["hypothesis-agent"])
    assert url == "https://github.com/o/r/pull/2"
    assert "--draft" in captured["cmd"]
    assert "--label" in captured["cmd"]


def test_pygithub_backend_requires_token(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    from optionsr_hypothesis.pr_writer import PyGithubBackend

    # Construction should fail without a token (no PyGithub side-effects).
    with pytest.raises(Exception):
        PyGithubBackend()
