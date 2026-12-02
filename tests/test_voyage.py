"""Exercise the Voyage adapter with a local provider and the pinned CGR client."""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Barrier, Thread
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from lct import voyage

API_KEY = "local-voyage-test-key"


def _vector(value):
    """Return one distinct valid vector for the stub response."""
    return [float(value)] * voyage.DIMENSIONS


def test_parallel_documents_preserve_cgr_input_order(monkeypatch):
    """Multiple provider batches run in parallel and map back to the original positions."""
    monkeypatch.setattr(voyage, "_DOCUMENT_BATCH_SIZE", 2)
    ready = Barrier(3)

    def embed(texts, input_type, key):
        assert input_type == "document" and key == API_KEY
        ready.wait(timeout=3)
        return [_vector(int(text)) for text in texts]

    monkeypatch.setattr(voyage, "_embed", embed)
    assert voyage._document_vectors(["4", "1", "5", "7", "3"], API_KEY) == [
        _vector(i) for i in (4, 1, 5, 7, 3)
    ]


@pytest.fixture
def provider(monkeypatch):
    """Route embeddings to a loopback stub and capture its requests."""
    calls = []
    settings = {"status": 200}

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            calls.append((self.path, self.headers["Authorization"], None))
            self.send_error(404)

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            payload = json.loads(body)
            calls.append((self.path, self.headers["Authorization"], payload))
            self.send_response(settings["status"])
            self.send_header("Content-Type", "application/json")
            if "location" in settings:
                self.send_header("Location", settings["location"])
            self.end_headers()
            data = [
                {"index": index, "embedding": _vector(index + 1)}
                for index in reversed(range(len(payload["input"])))
            ]
            self.wfile.write(
                json.dumps(settings.get("response", {"model": voyage.MODEL, "data": data})).encode()
            )

    with HTTPServer(("127.0.0.1", 0), Provider) as server:
        monkeypatch.setenv("VOYAGE_API_KEY", API_KEY)
        monkeypatch.setattr(
            voyage, "_ENDPOINT", f"http://127.0.0.1:{server.server_port}/embeddings"
        )
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
        try:
            yield calls, settings
        finally:
            server.shutdown()
            thread.join()


def _post(base_url, token, **changes):
    """Send the request shape emitted by the CGR OpenAI embedder."""
    payload = {"model": voyage.MODEL, "dimensions": voyage.DIMENSIONS, "input": ["example"]}
    request = Request(
        f"{base_url}/embeddings",
        data=json.dumps({**payload, **changes}).encode(),
        headers={"Authorization": f"Bearer {token}"},
    )
    with build_opener(ProxyHandler({})).open(request, timeout=5) as response:
        return json.load(response)


def test_cgr_document_and_query_contract(provider, monkeypatch):
    """Use the actual CGR request path and check document/query wire semantics."""
    from codebase_rag import embedder

    calls, _ = provider
    texts = ["first fixture", "second fixture"]
    with voyage.document_server(port=0) as (base, token):
        monkeypatch.setattr(embedder.settings, "OPENAI_EMBEDDING_BASE_URL", base)
        monkeypatch.setattr(embedder.settings, "OPENAI_EMBEDDING_API_KEY", token)
        monkeypatch.setattr(embedder.settings, "OPENAI_EMBEDDING_MODEL", voyage.MODEL)
        monkeypatch.setattr(embedder.settings, "OPENAI_EMBEDDING_DIMENSIONS", voyage.DIMENSIONS)
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        assert embedder._openai_embed_batch(texts) == [_vector(1), _vector(2)]
        port = urlsplit(base).port
        with pytest.raises(OSError), HTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler):
            pytest.fail("another listener must not bind to an active adapter port")
    with voyage.document_server(port=port) as (next_base, next_token):
        assert next_base == base
        assert next_token != token
        with pytest.raises(HTTPError) as denied:
            _post(next_base, token)
        assert denied.value.code == 401
    assert voyage.embed_queries(texts) == [_vector(1), _vector(2)]
    expected_payload = {
        "input": texts,
        "model": "voyage-code-4",
        "output_dimension": 1024,
        "truncation": False,
    }
    assert calls == [
        ("/embeddings", f"Bearer {API_KEY}", {**expected_payload, "input_type": role})
        for role in ("document", "query")
    ]


def test_standalone_cgr_query_bridge_acquires_credential_only_on_request(provider, monkeypatch):
    """Start the graph bridge keyless and use Voyage query semantics when explicitly requested."""
    calls, _ = provider
    monkeypatch.delenv("VOYAGE_API_KEY")
    with voyage.query_server() as (base, token):
        with pytest.raises(HTTPError) as rejected:
            _post(base, token)
        assert rejected.value.code == 502 and not calls
        monkeypatch.setenv("VOYAGE_API_KEY", API_KEY)
        assert len(_post(base, token)["data"]) == 1
    assert calls[0][2]["input_type"] == "query"


def test_reject_invalid_document_requests_without_calling_provider(provider):
    """Reject unauthorized or wrong-space requests before they reach Voyage."""
    calls, _ = provider
    with voyage.document_server(port=0) as (base, token):
        for url, credential, status, changes in [
            (base, "invalid", 401, {}),
            (base, token, 400, {"model": "different"}),
            (base, token, 400, {"dimensions": 768}),
            (base, token, 400, {"input": "not a list"}),
            (f"{base}/unknown", token, 404, {}),
        ]:
            with pytest.raises(HTTPError) as denied:
                _post(url, credential, **changes)
            assert denied.value.code == status
    assert calls == []


def test_sanitize_upstream_failures(provider, capsys):
    """Expose a provider status while keeping its body out of logs and errors."""
    _, settings = provider
    secret_body = "private fixture content and " + API_KEY
    settings.update(status=429, response={"error": secret_body})
    with pytest.raises(RuntimeError, match=r"Voyage embeddings failed with HTTP 429") as failed:
        voyage.embed_queries(["example"])
    assert secret_body not in str(failed.value)
    with voyage.document_server(port=0) as (base, token):
        with pytest.raises(HTTPError) as denied:
            _post(base, token)
        assert denied.value.code == 502
        with denied.value as response:
            body = response.read().decode()
        assert "Voyage embeddings failed with HTTP 429" in body
        assert secret_body not in body
        assert API_KEY not in body
    assert capsys.readouterr() == ("", "")


def test_keep_credentials_and_inputs_on_configured_endpoint(provider):
    """Refuse a credentialed redirect even when its destination is local."""
    calls, settings = provider
    settings.update(status=302, location="/redirected")
    with pytest.raises(RuntimeError, match=r"Voyage embeddings failed with HTTP 302"):
        voyage.embed_queries(["example"])
    assert [path for path, _, _ in calls] == ["/embeddings"]


def test_reject_malformed_embeddings():
    """Reject provider vectors that would poison a correctly shaped collection."""
    valid = {"index": 0, "embedding": _vector(1)}
    for invalid in [
        [valid, valid],
        [valid, {**valid, "index": 2}],
        [valid, {"index": 1, "embedding": _vector(1)[:-1]}],
        [valid, {"index": 1, "embedding": [float("nan"), *_vector(1)[1:]]}],
    ]:
        with pytest.raises(ValueError):
            voyage._parse_vectors({"model": voyage.MODEL, "data": invalid}, 2)


def test_missing_key_fails_before_embedding_or_listening(monkeypatch):
    """Require credentials only when a query or document server is used."""
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    assert voyage.embed_queries([]) == []
    with pytest.raises(RuntimeError, match="VOYAGE_API_KEY"):
        voyage.embed_queries(["example"])
    with pytest.raises(RuntimeError, match="VOYAGE_API_KEY"), voyage.document_server(port=0):
        pytest.fail("server must not start")
