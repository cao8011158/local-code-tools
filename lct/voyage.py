"""Embed LCT queries and adapt CGR document requests to Voyage's API."""

import json
import math
import os
import secrets
import socket
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http import HTTPStatus
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from time import sleep
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

MODEL = "voyage-code-4"
DIMENSIONS = 1024
_ENDPOINT = "https://api.voyageai.com/v1/embeddings"
_LOCAL_PATH = "/v1/embeddings"
_MAX_INPUTS = 1_000
_MAX_BODY_BYTES = 16 * 1024 * 1024
_UPSTREAM_TIMEOUT = 20
_DOCUMENT_BATCH_SIZE = 24
_DOCUMENT_WORKERS = 6


class _NoRedirect(HTTPRedirectHandler):
    """Keep credentials and embedding inputs on the fixed API endpoint."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Reject the redirect and let urllib raise its normal HTTP error."""
        return None


class _DocumentHTTPServer(HTTPServer):
    """Reserve the configured port exclusively while the refresh is active."""

    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_bind(self):
        """Use exclusive Windows binding even when another listener asks to reuse."""
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _credential() -> str:
    """Read and validate the API key without including it in errors."""
    key = os.environ.get("VOYAGE_API_KEY", "").strip()
    if not key or not all(33 <= ord(character) <= 126 for character in key):
        raise RuntimeError("Set VOYAGE_API_KEY to a valid Voyage API key")
    return key


def _valid_inputs(texts: object) -> bool:
    """Check the provider's list limit and the input type expected from CGR."""
    return (
        isinstance(texts, list)
        and 0 < len(texts) <= _MAX_INPUTS
        and all(isinstance(text, str) for text in texts)
    )


def _parse_vectors(payload: object, size: int) -> list[list[float]]:
    """Validate response shape and order vectors by the provider's input indexes."""
    if not isinstance(payload, dict) or payload.get("model") != MODEL:
        raise ValueError
    rows = payload.get("data")
    if not isinstance(rows, list) or len(rows) != size:
        raise ValueError
    vectors = {}
    for row in rows:
        index = row.get("index") if isinstance(row, dict) else None
        if type(index) is not int or not 0 <= index < size or index in vectors:
            raise ValueError
        vector = row.get("embedding")
        if not isinstance(vector, list) or len(vector) != DIMENSIONS:
            raise ValueError
        if not all(type(value) in (int, float) and math.isfinite(value) for value in vector):
            raise ValueError
        vectors[index] = [float(value) for value in vector]
    return [vectors[index] for index in range(size)]


def _embed(texts: list[str], input_type: str, key: str) -> list[list[float]]:
    """Post embeddings with retrieval settings and sanitize provider failures."""
    payload = {
        "input": texts,
        "input_type": input_type,
        "model": MODEL,
        "output_dimension": DIMENSIONS,
        "truncation": False,
    }
    request = Request(
        _ENDPOINT,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    opener = build_opener(_NoRedirect())
    for attempt in range(3):
        try:
            with opener.open(request, timeout=_UPSTREAM_TIMEOUT) as response:
                content = response.read()
        except HTTPError as error:
            status = error.code
            retry_after = error.headers.get("Retry-After", "")
            error.close()
            if attempt == 2 or status not in (429, 500, 502, 503, 504):
                raise RuntimeError(f"Voyage embeddings failed with HTTP {status}") from None
            sleep(min(5, int(retry_after)) if retry_after.isdecimal() else 2**attempt)
        except (OSError, HTTPException) as error:
            if attempt == 2:
                reason = getattr(error, "reason", error)
                raise RuntimeError(
                    f"Voyage embeddings request failed ({type(reason).__name__})"
                ) from None
            sleep(2**attempt)
        else:
            break
    try:
        return _parse_vectors(json.loads(content), len(texts))
    except (ValueError, OverflowError, RecursionError):
        raise RuntimeError("Voyage returned an invalid embedding response") from None


def embed_queries(queries: list[str]) -> list[list[float]]:
    """Embed search queries in the same vector space as the indexed documents."""
    if queries == []:
        return []
    if not _valid_inputs(queries):
        raise ValueError("Voyage queries must be a list of at most 1000 strings")
    return _embed(queries, "query", _credential())


def _document_vectors(texts: list[str], key: str) -> list[list[float]]:
    """Submit document batches concurrently and retain the CGR input order."""
    batches = [
        texts[i : i + _DOCUMENT_BATCH_SIZE] for i in range(0, len(texts), _DOCUMENT_BATCH_SIZE)
    ]
    if len(batches) == 1:
        return _embed(texts, "document", key)

    def embed(batch):
        """Encode one portion of the same CGR document request."""
        return _embed(batch, "document", key)

    with ThreadPoolExecutor(max_workers=min(_DOCUMENT_WORKERS, len(batches))) as executor:
        return [vector for batch in executor.map(embed, batches) for vector in batch]


@contextmanager
def _bridge(port: int, input_type: str) -> Iterator[tuple[str, str]]:
    """Give a CGR process a loopback endpoint for its embedding role."""
    document_key = _credential() if input_type == "document" else None
    token = secrets.token_urlsafe(32)
    expected_authorization = f"Bearer {token}".encode()

    class Handler(BaseHTTPRequestHandler):
        """Expose only the single OpenAI-compatible call made by CGR's embedder."""

        def setup(self):
            """Bound socket reads and writes if a client stalls."""
            self.request.settimeout(15)
            super().setup()

        def log_message(self, format, *args):
            """Silence request logging, including invalid paths."""

        def do_POST(self):
            """Authenticate, validate the CGR request and return indexed vectors."""
            try:
                size = int(self.headers.get("Content-Length", ""))
            except ValueError:
                size = 0
            if not 0 < size <= _MAX_BODY_BYTES:
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
            # Drain the bounded body before rejecting so the client receives the HTTP status.
            body = self.rfile.read(size)
            if self.path != _LOCAL_PATH:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            authorization = self.headers.get("Authorization", "").encode("latin-1")
            if not secrets.compare_digest(authorization, expected_authorization):
                self.send_error(HTTPStatus.UNAUTHORIZED)
                return
            try:
                if len(body) != size:
                    raise ValueError
                payload = json.loads(body)
                if (
                    not isinstance(payload, dict)
                    or payload.get("model") != MODEL
                    or payload.get("dimensions") != DIMENSIONS
                    or not _valid_inputs(payload.get("input"))
                ):
                    raise ValueError
            except (ValueError, RecursionError):
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
            try:
                if document_key is None:
                    vectors = embed_queries(payload["input"])
                else:
                    vectors = _document_vectors(payload["input"], document_key)
            except RuntimeError as error:
                self.send_error(HTTPStatus.BAD_GATEWAY, str(error))
                return
            response = json.dumps(
                {
                    "data": [
                        {"index": index, "embedding": vector}
                        for index, vector in enumerate(vectors)
                    ]
                }
            ).encode()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    with _DocumentHTTPServer(("127.0.0.1", port), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", token
        finally:
            server.shutdown()
            thread.join()


def document_server(port: int):
    """Serve the CGR refresh using upstream document embeddings."""
    return _bridge(port, "document")


def query_server():
    """Serve optional CGR semantic queries without requiring a key for graph tools."""
    return _bridge(0, "query")
