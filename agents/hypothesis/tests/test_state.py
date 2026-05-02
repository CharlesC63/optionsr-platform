"""Contract tests against moto-mocked DynamoDB and S3."""

from __future__ import annotations

import datetime

import boto3
import pytest

try:
    from moto import mock_aws
    HAVE_MOTO = True
except ImportError:  # pragma: no cover
    HAVE_MOTO = False

from optionsr_hypothesis.models import RunRecord, Verdict
from optionsr_hypothesis.state import HypothesisState, write_jsonl

pytestmark = pytest.mark.skipif(not HAVE_MOTO, reason="moto not installed")


@pytest.fixture
def aws(monkeypatch) -> "object":
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName="optionsr-hypothesis-runs",
            KeySchema=[
                {"AttributeName": "run_id", "KeyType": "HASH"},
                {"AttributeName": "created_at", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "run_id", "AttributeType": "S"},
                {"AttributeName": "created_at", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="optionsr-research-artifacts")
        yield


def test_pause_flag_default_false(aws):
    s = HypothesisState()
    assert s.is_paused() is False


def test_pause_flag_set_and_read(aws):
    s = HypothesisState()
    s.set_paused(True, reason="ops hold")
    assert s.is_paused() is True
    s.set_paused(False)
    assert s.is_paused() is False


def test_append_run_and_recent_history(aws):
    s = HypothesisState()
    rec = RunRecord(
        sleeve_id="A",
        hypothesis_id="hyp-x",
        verdict=Verdict.PROMOTE,
        cost_usd=2.10,
    )
    s.append_run(rec)
    history = s.recent_history(days=30)
    assert len(history) == 1
    assert history[0].sleeve_id == "A"


def test_recent_history_skips_pause_row(aws):
    s = HypothesisState()
    s.set_paused(True)
    s.append_run(RunRecord(sleeve_id="A", hypothesis_id="hyp-y", verdict=Verdict.PROMOTE))
    history = s.recent_history()
    assert all(r.sleeve_id == "A" for r in history)


def test_write_artifact_returns_s3_uri(aws):
    s = HypothesisState()
    uri = s.write_artifact("k.csv", b"col\n1\n", content_type="text/csv")
    assert uri.startswith("s3://optionsr-research-artifacts/")


def test_write_jsonl_serializes_each_line():
    out = write_jsonl([{"a": 1}, {"b": 2}])
    assert out.decode().strip().splitlines() == ['{"a": 1}', '{"b": 2}']


def test_pause_read_failure_defaults_to_paused(aws, monkeypatch):
    s = HypothesisState()

    class _Boom:
        def get_item(self, **_):
            raise RuntimeError("ddb down")

    monkeypatch.setattr(s, "_table", _Boom())
    assert s.is_paused() is True
