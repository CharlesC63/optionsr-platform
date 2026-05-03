"""Unit coverage for ``optionsr_data.thetadata_to_s3``.

Exercises:

* manifest read/write atomicity (round-trip + missing-key)
* rate-limit handling (429 with Retry-After, retry exhaustion, 472 no-data)
* resume / idempotency (existing manifest entry skips re-pull)
* CLI argv parsing and dataset whitelist
* row mapping for all three datasets
* partition key helpers, date enumeration
"""

from __future__ import annotations

import datetime
import json
from typing import Any

import boto3
import httpx
import pytest
from moto import mock_aws
from optionsr_data import thetadata_to_s3 as t2s

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_bucket(name: str = "optionsr-research-artifacts") -> Any:
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=name)
    return s3


def _fake_bars_payload(symbol: str, dates: list[int]) -> dict[str, Any]:
    return {
        "header": {"format": "json"},
        "response": [
            {
                "created": d,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.5,
                "volume": 1_000_000,
                "count": 25,
                "bid": 100.4,
                "ask": 100.6,
                "adj_close": 100.5,
            }
            for d in dates
        ],
    }


def _fake_chains_payload(symbol: str, asof: int, exp: int) -> dict[str, Any]:
    return {
        "header": {"format": "json"},
        "response": [
            {
                "created": asof,
                "expiration": exp,
                "strike": 500.0,
                "right": "C",
                "bid": 1.0,
                "ask": 1.1,
                "close": 1.05,
                "volume": 500,
                "open_interest": 100,
                "implied_vol": 0.18,
                "delta": 0.5,
                "gamma": 0.01,
                "theta": -0.05,
                "vega": 0.12,
                "underlying_price": 500.5,
            }
        ],
    }


def _fake_greeks_payload(symbol: str, asof: int, exp: int) -> dict[str, Any]:
    return {
        "header": {"format": "json"},
        "response": [
            {
                "created": asof,
                "expiration": exp,
                "strike": 500.0,
                "right": "P",
                "delta": -0.4,
                "theta": -0.06,
                "vega": 0.13,
                "rho": 0.05,
                "epsilon": 0.0,
                "lambda": 0.5,
                "gamma": 0.012,
                "vanna": 0.001,
                "charm": 0.002,
                "vomma": 0.003,
                "veta": 0.004,
                "vera": 0.005,
                "speed": 0.006,
                "zomma": 0.007,
                "color": 0.008,
                "ultima": 0.009,
                "dual_delta": 0.4,
                "dual_gamma": 0.013,
                "d1": 0.1,
                "d2": -0.1,
                "implied_vol": 0.21,
                "iv_error": 0.001,
                "underlying_price": 500.5,
            }
        ],
    }


# ---------------------------------------------------------------------------
# PartitionKey + date helpers
# ---------------------------------------------------------------------------


class TestPartitionKey:
    def test_s3_key_layout(self) -> None:
        p = t2s.PartitionKey("SPY", "bars", 2024, 3)
        assert p.s3_key() == (
            "thetadata-cache/v1/bars/symbol=SPY/year=2024/month=03/data.parquet"
        )
        assert p.in_progress_key() == p.s3_key() + ".in-progress"

    def test_date_range(self) -> None:
        p = t2s.PartitionKey("SPY", "bars", 2024, 2)
        start, end = p.date_range()
        assert start == datetime.date(2024, 2, 1)
        assert end == datetime.date(2024, 2, 29)  # leap year

    def test_enumerate_months_inclusive(self) -> None:
        out = t2s._enumerate_months(
            datetime.date(2023, 11, 15), datetime.date(2024, 2, 1)
        )
        assert out == [(2023, 11), (2023, 12), (2024, 1), (2024, 2)]

    def test_enumerate_months_empty_when_reversed(self) -> None:
        out = t2s._enumerate_months(
            datetime.date(2024, 2, 1), datetime.date(2024, 1, 1)
        )
        assert out == []

    def test_yyyymmdd_helpers_round_trip(self) -> None:
        d = datetime.date(2024, 5, 3)
        assert t2s._yyyymmdd(d) == "20240503"
        assert t2s._from_yyyymmdd(20240503) == d
        assert t2s._from_yyyymmdd("20240503") == d


class TestDateParse:
    def test_parse_date_iso(self) -> None:
        assert t2s._parse_date("2024-01-01") == datetime.date(2024, 1, 1)

    def test_parse_date_passthrough(self) -> None:
        d = datetime.date(2024, 1, 1)
        assert t2s._parse_date(d) is d


# ---------------------------------------------------------------------------
# Backoff
# ---------------------------------------------------------------------------


class TestBackoff:
    def test_retry_after_used_when_present(self) -> None:
        sleep = t2s._backoff_sleep_seconds(attempt=0, retry_after=2.5)
        assert sleep == 2.5

    def test_retry_after_capped(self) -> None:
        sleep = t2s._backoff_sleep_seconds(attempt=0, retry_after=999.0)
        assert sleep == t2s.BACKOFF_CAP_SECONDS

    def test_retry_after_ignored_when_zero(self) -> None:
        sleep = t2s._backoff_sleep_seconds(attempt=0, retry_after=0.0)
        assert sleep <= t2s.BACKOFF_CAP_SECONDS

    def test_exponential_progression(self) -> None:
        # Without explicit retry-after, the cap grows with attempt — the
        # _max_ possible jitter doubles each step.
        a0 = t2s._backoff_sleep_seconds(0, None)
        a3 = t2s._backoff_sleep_seconds(3, None)
        assert 0 <= a0 <= t2s.BACKOFF_BASE_SECONDS
        # attempt=3 has range [0, base*8); explicit upper bound check.
        assert 0 <= a3 <= t2s.BACKOFF_BASE_SECONDS * 8

    def test_parse_retry_after_numeric(self) -> None:
        assert t2s._parse_retry_after("3.5") == 3.5

    def test_parse_retry_after_missing(self) -> None:
        assert t2s._parse_retry_after(None) is None

    def test_parse_retry_after_unparseable(self) -> None:
        assert t2s._parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT") is None


# ---------------------------------------------------------------------------
# Row mapping
# ---------------------------------------------------------------------------


class TestRowMapping:
    def test_bars_rows_to_df(self) -> None:
        df = t2s._bars_rows_to_df(
            "SPY", _fake_bars_payload("SPY", [20240102, 20240103])["response"]
        )
        assert list(df["symbol"]) == ["SPY", "SPY"]
        assert df["date"].iloc[0] == datetime.date(2024, 1, 2)
        assert df["close"].iloc[0] == 100.5
        assert "pulled_at" in df.columns

    def test_bars_empty_input(self) -> None:
        df = t2s._bars_rows_to_df("SPY", [])
        assert df.empty

    def test_chains_rows_to_df(self) -> None:
        df = t2s._chains_rows_to_df(
            "SPY",
            _fake_chains_payload("SPY", 20240102, 20240202)["response"],
        )
        assert df.iloc[0]["right"] == "C"
        assert df.iloc[0]["asof_date"] == datetime.date(2024, 1, 2)

    def test_chains_empty(self) -> None:
        assert t2s._chains_rows_to_df("SPY", []).empty

    def test_greeks_rows_to_df(self) -> None:
        df = t2s._greeks_rows_to_df(
            "SPY",
            _fake_greeks_payload("SPY", 20240102, 20240202)["response"],
        )
        assert df.iloc[0]["right"] == "P"
        # 'lambda' python keyword renamed:
        assert df.iloc[0]["lambda_"] == 0.5

    def test_greeks_empty(self) -> None:
        assert t2s._greeks_rows_to_df("SPY", []).empty


# ---------------------------------------------------------------------------
# Manifest round-trip
# ---------------------------------------------------------------------------


class TestManifest:
    @mock_aws
    def test_read_manifest_missing_returns_empty(self) -> None:
        s3 = _make_bucket()
        out = t2s._read_manifest(s3, "optionsr-research-artifacts")
        assert out == {}

    @mock_aws
    def test_write_then_read_round_trip(self) -> None:
        s3 = _make_bucket()
        entry = t2s.ManifestEntry(
            symbol="SPY",
            dataset="bars",
            year=2024,
            month=1,
            row_count=21,
            written_at="2026-05-03T12:00:00+00:00",
            kernel_version=t2s.KERNEL_VERSION,
            sha256="a" * 64,
            s3_key="thetadata-cache/v1/bars/symbol=SPY/year=2024/month=01/data.parquet",
        )
        manifest = {t2s._manifest_key("SPY", "bars", 2024, 1): entry}
        t2s._write_manifest(s3, "optionsr-research-artifacts", manifest)
        # Staging key should be cleaned up.
        objects = s3.list_objects_v2(Bucket="optionsr-research-artifacts")
        keys = [o["Key"] for o in objects.get("Contents", [])]
        assert t2s.MANIFEST_KEY in keys
        assert t2s.MANIFEST_KEY + ".staging" not in keys

        rt = t2s._read_manifest(s3, "optionsr-research-artifacts")
        assert list(rt.keys()) == [t2s._manifest_key("SPY", "bars", 2024, 1)]
        assert rt[t2s._manifest_key("SPY", "bars", 2024, 1)].row_count == 21


# ---------------------------------------------------------------------------
# HTTP retry logic
# ---------------------------------------------------------------------------


class _StubResponse:
    """Minimal stand-in for httpx.Response sufficient for _ThetaHTTP."""

    def __init__(
        self,
        status_code: int,
        json_payload: Any | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._json = json_payload
        self.headers = headers or {}
        self.request = httpx.Request("GET", "http://stub/")

    def json(self) -> Any:
        return self._json


class _StubAsyncClient:
    def __init__(self, responses: list[Any]) -> None:
        # responses may be _StubResponse or an Exception to raise.
        self._responses = list(responses)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, url: str, params: dict[str, Any]) -> _StubResponse:
        if not self._responses:
            raise AssertionError("no stub responses left")
        self.calls.append((url, dict(params)))
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


@pytest.mark.asyncio
class TestThetaHTTP:
    async def test_200_returns_response_rows(self) -> None:
        client = _StubAsyncClient(
            [
                _StubResponse(
                    200,
                    {"header": {}, "response": [{"a": 1}, {"a": 2}]},
                )
            ]
        )
        http = t2s._ThetaHTTP("http://t", client, concurrency=2)  # type: ignore[arg-type]
        rows = await http.get("/path", {"symbol": "SPY"})
        assert rows == [{"a": 1}, {"a": 2}]
        # default format=json injected
        assert client.calls[0][1]["format"] == "json"

    async def test_472_returns_empty_no_retry(self) -> None:
        client = _StubAsyncClient([_StubResponse(472)])
        http = t2s._ThetaHTTP("http://t", client, concurrency=2)  # type: ignore[arg-type]
        rows = await http.get("/path", {})
        assert rows == []
        assert len(client.calls) == 1

    async def test_429_then_200_retries(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sleeps: list[float] = []

        async def _no_sleep(s: float) -> None:
            sleeps.append(s)

        monkeypatch.setattr(t2s.asyncio, "sleep", _no_sleep)
        client = _StubAsyncClient(
            [
                _StubResponse(429, headers={"Retry-After": "0.1"}),
                _StubResponse(200, {"response": [{"x": 1}]}),
            ]
        )
        http = t2s._ThetaHTTP("http://t", client, concurrency=2)  # type: ignore[arg-type]
        rows = await http.get("/path", {})
        assert rows == [{"x": 1}]
        assert sleeps and sleeps[0] == pytest.approx(0.1)

    async def test_503_retries_then_succeeds(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _no_sleep(_: float) -> None:
            return None

        monkeypatch.setattr(t2s.asyncio, "sleep", _no_sleep)
        client = _StubAsyncClient(
            [
                _StubResponse(503, headers={"Retry-After": "0.05"}),
                _StubResponse(200, {"response": []}),
            ]
        )
        http = t2s._ThetaHTTP("http://t", client, concurrency=1)  # type: ignore[arg-type]
        rows = await http.get("/path", {})
        assert rows == []

    async def test_unrecoverable_4xx_raises(self) -> None:
        client = _StubAsyncClient([_StubResponse(404)])
        http = t2s._ThetaHTTP("http://t", client, concurrency=2)  # type: ignore[arg-type]
        with pytest.raises(httpx.HTTPStatusError):
            await http.get("/path", {})

    async def test_retries_exhaust_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _no_sleep(_: float) -> None:
            return None

        monkeypatch.setattr(t2s.asyncio, "sleep", _no_sleep)
        client = _StubAsyncClient(
            [_StubResponse(429, headers={"Retry-After": "0.01"})] * t2s.MAX_RETRIES
        )
        http = t2s._ThetaHTTP("http://t", client, concurrency=2)  # type: ignore[arg-type]
        with pytest.raises(RuntimeError, match="exceeded"):
            await http.get("/path", {})

    async def test_connection_error_retries(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _no_sleep(_: float) -> None:
            return None

        monkeypatch.setattr(t2s.asyncio, "sleep", _no_sleep)
        client = _StubAsyncClient(
            [
                httpx.ConnectError("boom"),
                _StubResponse(200, {"response": [{"y": 9}]}),
            ]
        )
        http = t2s._ThetaHTTP("http://t", client, concurrency=2)  # type: ignore[arg-type]
        rows = await http.get("/path", {})
        assert rows == [{"y": 9}]


# ---------------------------------------------------------------------------
# End-to-end driver
# ---------------------------------------------------------------------------


class _ScriptedHTTP:
    """An async-compatible client that replies to /v3 paths via a registered map."""

    def __init__(self, mapping: dict[str, dict[str, Any]]) -> None:
        self._mapping = mapping
        self.call_count = 0

    async def get(
        self, url: str, params: dict[str, Any]
    ) -> _StubResponse:
        self.call_count += 1
        for path, payload in self._mapping.items():
            if url.endswith(path):
                return _StubResponse(200, payload)
        return _StubResponse(472)


@pytest.fixture
def driver_http_mapping() -> dict[str, dict[str, Any]]:
    return {
        "/stock/history/eod": _fake_bars_payload("SPY", [20240102, 20240103]),
        "/option/history/eod": _fake_chains_payload("SPY", 20240102, 20240202),
        "/option/history/greeks/eod": _fake_greeks_payload(
            "SPY", 20240102, 20240202
        ),
    }


@mock_aws
def test_pull_universe_writes_partition_and_manifest(
    driver_http_mapping: dict[str, dict[str, Any]],
) -> None:
    s3 = _make_bucket()
    http = _ScriptedHTTP(driver_http_mapping)

    bulk = t2s.ThetaDataS3Bulk(
        bucket="optionsr-research-artifacts",
        s3_client=s3,
        http_client=http,  # type: ignore[arg-type]
        concurrency=2,
        aws_profile=None,
    )

    stats = bulk.pull_universe(
        ["SPY"], "2024-01-01", "2024-01-31", ("bars", "options_chains", "eod_greeks")
    )

    assert stats.partitions_written == 3
    assert stats.partitions_skipped == 0
    assert stats.rows_written >= 3
    assert not stats.errors

    # Manifest exists with 3 entries.
    manifest = json.loads(
        s3.get_object(Bucket="optionsr-research-artifacts", Key=t2s.MANIFEST_KEY)[
            "Body"
        ].read()
    )
    assert manifest["schema_version"] == "v1"
    assert len(manifest["entries"]) == 3
    keys = sorted(e["dataset"] for e in manifest["entries"])
    assert keys == ["bars", "eod_greeks", "options_chains"]

    # In-progress markers cleaned up.
    listing = s3.list_objects_v2(Bucket="optionsr-research-artifacts")
    in_progress = [
        o["Key"] for o in listing.get("Contents", []) if o["Key"].endswith(".in-progress")
    ]
    assert in_progress == []


@mock_aws
def test_resume_skips_existing_partition(
    driver_http_mapping: dict[str, dict[str, Any]],
) -> None:
    s3 = _make_bucket()
    http = _ScriptedHTTP(driver_http_mapping)
    bulk = t2s.ThetaDataS3Bulk(
        bucket="optionsr-research-artifacts",
        s3_client=s3,
        http_client=http,  # type: ignore[arg-type]
        concurrency=2,
        aws_profile=None,
    )

    bulk.pull_universe(["SPY"], "2024-01-01", "2024-01-31", ("bars",))
    first_calls = http.call_count

    # Re-run: manifest already has the partition; HTTP must not be called.
    bulk2 = t2s.ThetaDataS3Bulk(
        bucket="optionsr-research-artifacts",
        s3_client=s3,
        http_client=http,  # type: ignore[arg-type]
        concurrency=2,
        aws_profile=None,
    )
    stats = bulk2.pull_universe(
        ["SPY"], "2024-01-01", "2024-01-31", ("bars",)
    )
    assert stats.partitions_written == 0
    assert stats.partitions_skipped == 1
    assert http.call_count == first_calls


@mock_aws
def test_pull_methods_dispatch_correctly(
    driver_http_mapping: dict[str, dict[str, Any]],
) -> None:
    s3 = _make_bucket()
    http = _ScriptedHTTP(driver_http_mapping)
    bulk = t2s.ThetaDataS3Bulk(
        bucket="optionsr-research-artifacts",
        s3_client=s3,
        http_client=http,  # type: ignore[arg-type]
        aws_profile=None,
    )
    s_bars = bulk.pull_bars("SPY", "2024-01-01", "2024-01-31")
    s_chains = bulk.pull_chains("SPY", "2024-01-01", "2024-01-31")
    s_greeks = bulk.pull_eod_greeks("SPY", "2024-01-01", "2024-01-31")
    assert s_bars.partitions_written == 1
    assert s_chains.partitions_written == 1
    assert s_greeks.partitions_written == 1


@mock_aws
def test_unknown_dataset_raises() -> None:
    s3 = _make_bucket()
    bulk = t2s.ThetaDataS3Bulk(
        bucket="optionsr-research-artifacts",
        s3_client=s3,
        aws_profile=None,
    )
    with pytest.raises(ValueError, match="unknown dataset"):
        # call internal fetcher directly to validate the dispatch tail
        import asyncio

        partition = t2s.PartitionKey("SPY", "BOGUS", 2024, 1)  # type: ignore[arg-type]

        async def _stub_get(*a: Any, **k: Any) -> list[dict[str, Any]]:
            return []

        class _Stub:
            async def get(self, *a: Any, **k: Any) -> list[dict[str, Any]]:
                return await _stub_get()

        asyncio.run(
            bulk._fetch_partition_df(
                _Stub(),  # type: ignore[arg-type]
                partition,
                datetime.date(2024, 1, 1),
                datetime.date(2024, 1, 31),
            )
        )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_parse_args_required() -> None:
    ns = t2s._parse_args(
        [
            "--symbols",
            "SPY,QQQ",
            "--start",
            "2024-01-01",
            "--end",
            "2024-12-31",
        ]
    )
    assert ns.symbols == "SPY,QQQ"
    assert ns.datasets == ",".join(t2s.ALL_DATASETS)
    assert ns.concurrency == t2s.DEFAULT_CONCURRENCY


def test_main_rejects_unknown_dataset() -> None:
    with pytest.raises(SystemExit):
        t2s.main(
            [
                "--symbols",
                "SPY",
                "--start",
                "2024-01-01",
                "--end",
                "2024-01-31",
                "--datasets",
                "bars,bogus",
            ]
        )


@mock_aws
def test_main_runs_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
    driver_http_mapping: dict[str, dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    s3 = _make_bucket()

    captured: dict[str, Any] = {}

    class _DriverShim(t2s.ThetaDataS3Bulk):
        def __init__(self, **kwargs: Any) -> None:
            kwargs.pop("aws_profile", None)
            kwargs["s3_client"] = s3
            kwargs["http_client"] = _ScriptedHTTP(driver_http_mapping)
            kwargs["aws_profile"] = None
            super().__init__(**kwargs)
            captured["bucket"] = self._bucket

    monkeypatch.setattr(t2s, "ThetaDataS3Bulk", _DriverShim)
    rc = t2s.main(
        [
            "--symbols",
            "SPY",
            "--start",
            "2024-01-01",
            "--end",
            "2024-01-31",
            "--datasets",
            "bars",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert parsed["partitions_written"] == 1
