"""Exercise the code and DOC retrieval routes over a published fixture."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from lct import cgr_runtime as runtime
from lct.cgr_config import Config, Repository
from lct.cgr_lexical import publish, sync_entries


@pytest.fixture
def configured(tmp_path, request):
    """Publish two code records and a corresponding Chinese DOC section."""
    glossary = tmp_path / "TERMINOLOGY.md"
    glossary.write_text(
        """<!-- retrieval-terms:start -->
| 中文标准名 | English standard | 代码标识 | 搜索别名 | 权威定义 |
| --- | --- | --- | --- | --- |
| 命令回执 | Command Receipt | `CommandReceipt` | 原回执；saved receipt | [MC](MODULE_CONTRACTS.md) |
<!-- retrieval-terms:end -->
""",
        encoding="utf-8",
    )
    config = Config(
        tmp_path / "fixture.toml",
        "test",
        tmp_path / "data",
        tmp_path / "model",
        "http://127.0.0.1:6333",
        None,
        None,
        {
            "SM": Repository(tmp_path, "code", "trpg-state-machine", (), ()),
            "DOC": Repository(tmp_path, "docs", "docs", (), ()),
        },
        "test",
        embedding_model=getattr(request, "param", "voyage-code-4"),
        terminology_file=glossary,
    )
    runtime.bind_indexes(config)
    with runtime.database(config, "SM") as db:
        with db:
            sync_entries(
                db,
                "SM",
                {
                    "receipt": (
                        1,
                        "commands.py",
                        "Command Receipt",
                        {"qualified_name": "p.receipt"},
                    ),
                    "other": (2, "turn.py", "Advance combat round", {"qualified_name": "p.round"}),
                },
            )
            publish(db, "SM", "ready", {"nodes": 2, "embedding_model": config.embedding_model})
    with runtime.database(config, "DOC") as db:
        with db:
            sync_entries(
                db,
                "DOC",
                {
                    "contract": (
                        None,
                        "contracts.md",
                        "命令回执",
                        {"category": "contract", "heading": "命令回执"},
                    ),
                    "history": (
                        None,
                        "history.md",
                        "命令回执",
                        {"category": "history", "heading": "旧回执"},
                    ),
                },
            )
            publish(db, "DOC", "ready", {"sections": 2})
    return config


@pytest.mark.parametrize(
    ("configured", "default_mode"),
    [("voyage-code-4", "dense"), ("unixcoder", "hybrid")],
    indirect=["configured"],
)
def test_code_search_modes_and_profile_defaults(configured, default_mode, monkeypatch):
    """All modes share normalization and omitted mode preserves each profile's default."""
    monkeypatch.setattr(runtime, "configure", lambda _: None)
    calls = []
    real_candidates = runtime.candidates

    def lookup(db, query, limit, projects, category=None):
        calls.append(("sparse", query))
        return real_candidates(db, query, limit, projects, category)

    def encode(config, query):
        calls.append(("dense", query))
        assert config is configured
        return [0.1]

    def query_points(**kwargs):
        assert kwargs["query"] == [0.1]
        return SimpleNamespace(
            points=[
                SimpleNamespace(
                    payload={
                        "project": "trpg-state-machine",
                        "node_id": 2,
                        "qualified_name": "p.round",
                    }
                )
            ]
        )

    monkeypatch.setattr(runtime, "candidates", lookup)
    monkeypatch.setattr(runtime, "_code_query_vector", encode)
    monkeypatch.setattr(runtime, "qdrant", lambda: SimpleNamespace(query_points=query_points))

    channels = {
        "dense": (["p.round"], [("dense", "Command Receipt")]),
        "sparse": (["p.receipt"], [("sparse", "Command Receipt")]),
        "hybrid": (
            ["p.round", "p.receipt"],
            [("sparse", "Command Receipt"), ("dense", "Command Receipt")],
        ),
    }
    for mode, (expected, expected_calls) in channels.items():
        calls.clear()
        results = runtime.hybrid_search(configured, "原回执", mode=mode)
        assert [r["qualified_name"] for r in results] == expected
        assert calls == expected_calls

    calls.clear()
    expected, expected_calls = channels[default_mode]
    results = runtime.hybrid_search(configured, "原回执")
    assert [r["qualified_name"] for r in results] == expected
    assert calls == expected_calls


def test_doc_query_uses_chinese_terms_and_keeps_category(configured):
    """English aliases are converted for DOC and the requested category still applies."""
    assert runtime.search_docs(configured, "saved receipt", category="contract") == [
        {"category": "contract", "heading": "命令回执"}
    ]


def test_wrong_embedding_identity_cannot_use_published_vectors(configured, monkeypatch):
    """Changing the model keeps a distinct collection and cannot adopt the old data."""
    legacy = replace(configured, embedding_model="unixcoder")
    assert legacy.collection != configured.collection
    assert "embedding" not in json.loads(legacy.index_identity())
    with pytest.raises(ValueError, match="Index ownership differs"):
        runtime.bind_indexes(legacy)
    with runtime.database(configured, "SM") as db:
        with db:
            publish(db, "SM", "ready", {"nodes": 2, "embedding_model": "unixcoder"})
    monkeypatch.setattr(runtime, "configure", lambda _: None)
    with pytest.raises(RuntimeError, match="configured embedding model"):
        runtime.hybrid_search(configured, "receipt", mode="dense")


def test_sparse_remains_available_when_query_embedding_fails(configured, monkeypatch):
    """A provider failure propagates while a separately requested sparse query works."""
    monkeypatch.setattr(runtime, "configure", lambda _: None)

    def fail(*args):
        raise RuntimeError("Voyage unavailable")

    monkeypatch.setattr(runtime, "qdrant", fail)
    with pytest.raises(RuntimeError, match="Voyage unavailable"):
        runtime.hybrid_search(configured, "原回执", mode="hybrid")
    assert (
        runtime.hybrid_search(configured, "原回执", mode="sparse")[0]["qualified_name"]
        == "p.receipt"
    )
