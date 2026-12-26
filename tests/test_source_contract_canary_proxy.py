from __future__ import annotations

from typing import Any

import pytest

import odd.source_contract_canary as canary
from odd.registry_model import Source
from odd.schema_manifest import SchemaColumn
from odd.source_contract_canary import HttpProxy, check_table

_REFUSED_ERROR = "HTTP Error: HTTP GET error on 'https://results.aec.gov.au/a.csv' (HTTP 403 Forbidden)"
_PROXY = HttpProxy(host="proxy.example:8080", username="u", password="p")


def _source() -> Source:
    return Source(
        id="local.contract",
        name="Local contract",
        status="candidate",
        source_type="other",
        authority="Local",
        license_url="https://example.com/license",
        attribution="Local fixture.",
        requirements={},
        auth={},
        release={},
        discovery={"namespace": "odd.local.latest", "discover_sql": "SELECT 1"},
        tables=[],
    )


_TABLE = {
    "id": "rows",
    "ref": "odd.local.latest.rows",
    "description": "Rows.",
    "columns_hint": {"id": "Identifier."},
    "validations": [{"id": "odd.local.latest.rows", "odd_sql": "SELECT 1::INTEGER AS id;"}],
}


def _uses_proxy(setup_sql: list[str] | None) -> bool:
    return any(statement.startswith("SET http_proxy") for statement in setup_sql or [])


_REAL_PROBE_UPSTREAM_HEAD = canary.probe_upstream_head


def _small_csv_head(url: str, proxy: HttpProxy, *, timeout_seconds: int = 30) -> canary.UpstreamHead:
    """HEAD stub for a small plain file: the proxied schema read is affordable."""
    return canary.UpstreamHead(url=url, status=200, content_length=1024, etag='"abc"')


@pytest.fixture(autouse=True)
def _affordable_head(monkeypatch: Any) -> None:
    monkeypatch.setattr(canary, "probe_upstream_head", _small_csv_head)


@pytest.fixture(autouse=True)
def _no_transient_backoff(monkeypatch: Any) -> None:
    """The proxy-fallback tests assert routing, not pacing: skip the real 5/15/30 s pauses."""
    monkeypatch.setattr(canary, "TRANSIENT_UPSTREAM_BACKOFF_SECONDS", (0.0,))


def test_http_proxy_from_url_parses_credentials_and_emits_duckdb_settings() -> None:
    proxy = HttpProxy.from_url("http://" + "user:p%40ss'w" + "@proxy.example:8080")

    assert proxy is not None
    assert proxy == HttpProxy(host="proxy.example:8080", username="user", password="p@ss'w")
    assert proxy.setup_statements() == [
        "SET http_proxy = 'proxy.example:8080'",
        "SET http_proxy_username = 'user'",
        "SET http_proxy_password = 'p@ss''w'",
    ]
    bare = HttpProxy.from_url("proxy.example:3128")
    assert bare is not None
    assert bare.setup_statements() == ["SET http_proxy = 'proxy.example:3128'"]


def test_http_proxy_is_none_when_unset_or_blank() -> None:
    assert HttpProxy.from_url(None) is None
    assert HttpProxy.from_url("  ") is None
    assert canary.http_proxy_from_env({}) is None
    assert canary.http_proxy_from_env({canary.HTTP_PROXY_ENV_VAR: "http://h:1"}) == HttpProxy(host="h:1")


def test_http_proxy_from_url_rejects_non_http_schemes() -> None:
    with pytest.raises(ValueError, match="scheme"):
        HttpProxy.from_url("socks5://proxy.example:1080")


def test_is_access_refused_error_covers_401_403_only() -> None:
    assert canary.is_access_refused_error(_REFUSED_ERROR)
    assert canary.is_access_refused_error("HTTP Error: Request returned HTTP 401 for HTTP HEAD to 'https://x'")
    assert not canary.is_access_refused_error("HTTP Error: HTTP GET error on 'https://x/a.zip' (HTTP 404 Not Found)")
    assert not canary.is_access_refused_error("HTTP Error: Request returned HTTP 502 for HTTP HEAD to 'https://x'")
    assert not canary.is_access_refused_error("schema inspection timed out after 120s")


def test_check_table_retries_refused_upstream_through_proxy(monkeypatch: Any) -> None:
    calls: list[list[str]] = []

    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls.append(list(setup_sql or []))
        if not _uses_proxy(setup_sql):
            raise RuntimeError(_REFUSED_ERROR)
        return [SchemaColumn("id", "INTEGER", nullable=True)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)

    result = check_table(_source(), _TABLE, install_repository="https://ext.example", http_proxy=_PROXY)

    assert result.status == "ok"
    assert result.via_proxy is True
    assert result.to_dict()["via_proxy"] is True
    # Two direct back-to-back attempts for a non-transient error, then exactly one proxied attempt.
    assert len(calls) == 3
    assert not _uses_proxy(calls[0]) and not _uses_proxy(calls[1])
    assert calls[-1] == [
        "FORCE INSTALL open_data_duck FROM 'https://ext.example'",
        "SET http_proxy = 'proxy.example:8080'",
        "SET http_proxy_username = 'u'",
        "SET http_proxy_password = 'p'",
    ]


def test_check_table_without_proxy_keeps_refusal_unreachable(monkeypatch: Any) -> None:
    calls = {"count": 0}

    def refused(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls["count"] += 1
        assert not _uses_proxy(setup_sql)
        raise RuntimeError(_REFUSED_ERROR)

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", refused)

    result = check_table(_source(), _TABLE, install_repository=None)

    assert result.status == "unreachable"
    assert result.via_proxy is False
    assert "via_proxy" not in result.to_dict()
    assert calls["count"] == 2


def test_check_table_reports_direct_error_when_proxy_also_fails(monkeypatch: Any) -> None:
    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        if _uses_proxy(setup_sql):
            raise RuntimeError("IO Error: Connection error for HTTP GET through proxy.example:8080")
        raise RuntimeError(_REFUSED_ERROR)

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)

    result = check_table(_source(), _TABLE, install_repository=None, http_proxy=_PROXY)

    assert result.status == "unreachable"
    assert result.via_proxy is False
    assert result.error == _REFUSED_ERROR


def test_check_table_does_not_use_proxy_for_missing_files(monkeypatch: Any) -> None:
    calls: list[list[str]] = []

    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls.append(list(setup_sql or []))
        raise RuntimeError("HTTP Error: HTTP GET error on 'https://example.com/a.zip' (HTTP 404 Not Found)")

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)

    result = check_table(_source(), _TABLE, install_repository=None, http_proxy=_PROXY)

    assert result.status == "breaking"
    assert calls and not any(_uses_proxy(call) for call in calls)


def test_check_table_does_not_use_proxy_for_transient_failures(monkeypatch: Any) -> None:
    calls: list[list[str]] = []

    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls.append(list(setup_sql or []))
        raise RuntimeError("HTTP Error: Request returned HTTP 503 for HTTP HEAD to 'https://x'")

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)

    result = check_table(_source(), _TABLE, install_repository=None, http_proxy=_PROXY)

    assert result.status == "unreachable"
    assert calls and not any(_uses_proxy(call) for call in calls)


_REGISTRY = """
sources:
  - id: local.refused
    name: Local refused
    status: candidate
    source_type: other
    authority: Local
    license_url: https://example.com/license
    attribution: Local fixture.
    discovery:
      namespace: odd.local.latest
      discover_sql: SELECT 1
    tables:
      - id: rows
        ref: odd.local.latest.rows
        description: Rows.
        columns_hint:
          id: Identifier.
        validations:
          - id: odd.local.latest.rows
            odd_sql: SELECT 1::INTEGER AS id;
"""


def test_build_report_counts_via_proxy_only_when_proxy_configured(tmp_path: Any, monkeypatch: Any) -> None:
    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        if not _uses_proxy(setup_sql):
            raise RuntimeError(_REFUSED_ERROR)
        return [SchemaColumn("id", "INTEGER", nullable=True)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)
    registry = tmp_path / "sources.yml"
    registry.write_text(_REGISTRY, encoding="utf-8")

    direct = canary.build_report(registry, install_repository=None)
    proxied = canary.build_report(registry, install_repository=None, http_proxy=_PROXY)

    assert "via_proxy" not in direct["summary"]
    assert direct["summary"]["unreachable"] == 1
    assert "via_proxy" not in direct["results"][0]
    assert proxied["summary"]["via_proxy"] == 1
    assert proxied["summary"]["unreachable"] == 0
    assert proxied["results"][0]["via_proxy"] is True


def test_http_proxy_url_round_trips_credentials_for_urllib() -> None:
    proxy = HttpProxy.from_url("http://" + "user:p%40ss%2Fw" + "@proxy.example:8080")
    assert proxy is not None
    assert proxy.url() == "http://user:p%40ss%2Fw@proxy.example:8080"
    assert HttpProxy(host="proxy.example:3128").url() == "http://proxy.example:3128"


def test_refused_url_from_error_reads_duckdb_http_messages() -> None:
    assert canary.refused_url_from_error(_REFUSED_ERROR) == "https://results.aec.gov.au/a.csv"
    zipped = "HTTP Error: HTTP GET error on 'https://www.cepii.fr/data/BACI.zip' (HTTP 403 Forbidden)"
    assert canary.refused_url_from_error(zipped) == "https://www.cepii.fr/data/BACI.zip"
    assert canary.refused_url_from_error("IO Error: Connection error") is None


@pytest.mark.parametrize(
    ("url", "length", "affordable"),
    [
        ("https://x/a.csv", 1024, True),
        ("https://x/a.csv", canary.PROXY_SCHEMA_PROBE_MAX_BYTES, True),
        ("https://x/a.csv", canary.PROXY_SCHEMA_PROBE_MAX_BYTES + 1, False),
        ("https://x/a.csv", None, False),
        ("https://x/a.zip", 1024, False),
        ("https://x/a.csv.gz", 1024, False),
        ("https://x/A.ZIP", 1024, False),
    ],
)
def test_upstream_head_schema_read_is_affordable_only_for_small_plain_files(url: str, length: int | None, affordable: bool) -> None:
    head = canary.UpstreamHead(url=url, status=200, content_length=length)
    assert head.ok is True
    assert head.schema_read_affordable is affordable


def test_check_table_probes_head_before_proxied_schema_read(monkeypatch: Any) -> None:
    order: list[str] = []

    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        order.append("proxy-read" if _uses_proxy(setup_sql) else "direct-read")
        if not _uses_proxy(setup_sql):
            raise RuntimeError(_REFUSED_ERROR)
        return [SchemaColumn("id", "INTEGER", nullable=True)]

    def head(url: str, proxy: HttpProxy, *, timeout_seconds: int = 30) -> canary.UpstreamHead:
        order.append(f"head {url}")
        assert proxy == _PROXY
        return canary.UpstreamHead(url=url, status=200, content_length=2048)

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)
    monkeypatch.setattr(canary, "probe_upstream_head", head)

    result = check_table(_source(), _TABLE, install_repository=None, http_proxy=_PROXY)

    assert result.status == "ok"
    assert result.via_proxy is True
    assert order == ["direct-read", "direct-read", "head https://results.aec.gov.au/a.csv", "proxy-read"]


def test_check_table_stops_at_head_for_archives_and_reports_info(monkeypatch: Any) -> None:
    zipped_error = "HTTP Error: HTTP GET error on 'https://www.cepii.fr/data/BACI.zip' (HTTP 403 Forbidden)"
    calls: list[list[str]] = []

    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls.append(list(setup_sql or []))
        raise RuntimeError(zipped_error)

    def head(url: str, proxy: HttpProxy, *, timeout_seconds: int = 30) -> canary.UpstreamHead:
        return canary.UpstreamHead(url=url, status=200, content_length=301_386_611, last_modified="Thu, 22 Jan 2026 19:34:36 GMT")

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)
    monkeypatch.setattr(canary, "probe_upstream_head", head)

    result = check_table(_source(), _TABLE, install_repository=None, http_proxy=_PROXY)

    assert result.status == "info"
    assert result.via_proxy is True
    assert result.error is None
    assert not any(_uses_proxy(call) for call in calls), "a 300 MB ZIP must not be streamed through the proxy"
    assert [issue.classification for issue in result.issues] == ["proxy-head-only"]
    assert "whole-archive read" in result.issues[0].message
    assert "301386611 bytes" in result.issues[0].message
    assert result.breaking is False


def test_check_table_stops_at_head_for_large_plain_files(monkeypatch: Any) -> None:
    calls: list[list[str]] = []

    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls.append(list(setup_sql or []))
        raise RuntimeError(_REFUSED_ERROR)

    def head(url: str, proxy: HttpProxy, *, timeout_seconds: int = 30) -> canary.UpstreamHead:
        return canary.UpstreamHead(url=url, status=200, content_length=50 * 1024 * 1024)

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)
    monkeypatch.setattr(canary, "probe_upstream_head", head)

    result = check_table(_source(), _TABLE, install_repository=None, http_proxy=_PROXY)

    assert result.status == "info"
    assert result.via_proxy is True
    assert not any(_uses_proxy(call) for call in calls)
    assert "over" in result.issues[0].message


def test_check_table_keeps_direct_error_when_proxied_head_is_refused_too(monkeypatch: Any) -> None:
    calls: list[list[str]] = []

    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls.append(list(setup_sql or []))
        raise RuntimeError(_REFUSED_ERROR)

    def head(url: str, proxy: HttpProxy, *, timeout_seconds: int = 30) -> canary.UpstreamHead:
        return canary.UpstreamHead(url=url, status=403)

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)
    monkeypatch.setattr(canary, "probe_upstream_head", head)

    result = check_table(_source(), _TABLE, install_repository=None, http_proxy=_PROXY)

    assert result.status == "unreachable"
    assert result.via_proxy is False
    assert result.error == _REFUSED_ERROR
    assert not any(_uses_proxy(call) for call in calls)


def test_check_table_keeps_direct_error_when_proxied_head_raises(monkeypatch: Any) -> None:
    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        raise RuntimeError(_REFUSED_ERROR)

    def head(url: str, proxy: HttpProxy, *, timeout_seconds: int = 30) -> canary.UpstreamHead:
        raise OSError("proxy connection refused")

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)
    monkeypatch.setattr(canary, "probe_upstream_head", head)

    result = check_table(_source(), _TABLE, install_repository=None, http_proxy=_PROXY)

    assert result.status == "unreachable"
    assert result.error == _REFUSED_ERROR


def test_probe_upstream_head_uses_proxy_tunnel_and_reads_headers_only(monkeypatch: Any) -> None:
    import http.server
    import threading

    served: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:  # noqa: N802 - http.server API
            served.append(f"HEAD {self.path}")
            self.send_response(200)
            self.send_header("Content-Length", "4096")
            self.send_header("ETag", '"e1"')
            self.send_header("Last-Modified", "Mon, 02 Nov 2026 17:12:01 GMT")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            served.append(f"GET {self.path}")
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    # A plain-HTTP proxy receives the absolute URL as the request path; this fake "proxy" is the
    # origin itself, which is enough to prove the request goes to the proxy host and is a HEAD.
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        proxy = HttpProxy(host=f"127.0.0.1:{server.server_address[1]}")
        head = _REAL_PROBE_UPSTREAM_HEAD("http://upstream.example/data/file.csv", proxy, timeout_seconds=10)
    finally:
        server.shutdown()

    assert served == ["HEAD http://upstream.example/data/file.csv"]
    assert head.ok is True
    assert head.content_length == 4096
    assert head.etag == '"e1"'
    assert head.last_modified == "Mon, 02 Nov 2026 17:12:01 GMT"
    assert head.schema_read_affordable is True
