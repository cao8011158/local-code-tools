"""Exercise the configured DOC table, replacements, and query preservation."""

import os
from pathlib import Path

import pytest

from lct.terminology import normalize_query

_HEADER = """\
# Terms

| A table outside the markers is ordinary Markdown |
| --- |
| This table is unrelated |

<!-- retrieval-terms:start -->
| 中文标准名 | English standard | 代码标识 | 搜索别名 | 权威定义 |
| --- | --- | --- | --- | --- |
"""
_FOOTER = """\
<!-- retrieval-terms:end -->

## More prose
"""
_ROWS = """\
| 先攻 | Initiative | — | 出手顺序；initiative order | [Authority](rules.md) |
| 先攻平手 | Initiative Tie | — | 先攻同分；initiative tie breaking | [Authority](rules.md) |
| 回合开始 | Turn Start | `TurnStart` | 回合开场；TURN OPENING；turn opening | [Authority](rules.md) |
| 个人回合 | Turn | — | 当前角色回合 | [Authority](rules.md) |
| 战斗轮 | Combat Round | — | 整轮 | [Authority](rules.md) |
| 参战关系 | Encounter Membership | `participant_ids` | 参战名单 | [Authority](rules.md) |
| 借机攻击 | Opportunity Attack | combat.opportunity | 机会攻击 | [Authority](rules.md) |
"""


@pytest.fixture
def glossary(tmp_path):
    """Place a bilingual terminology table at a specific configured path."""
    path = tmp_path / "project terms.md"
    path.write_text(_HEADER + _ROWS + _FOOTER, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("language", "query", "expected"),
    [
        (
            "en",
            "未知上下文先攻平手、出手顺序及回合开场，个人回合和战斗轮？",
            "未知上下文Initiative Tie、Initiative及Turn Start，Turn和Combat Round？",
        ),
        (
            "zh",
            "when INITIATIVE tie\tbreaking, initiative order, TURN OPENING and tUrN?",
            "when 先攻平手, 先攻, 回合开始 and 个人回合?",
        ),
        (
            "en",
            "iNiTiAtIvE initiative order and initiative",
            "Initiative Initiative and Initiative",
        ),
    ],
)
def test_normalizes_longest_aliases_and_canonical_names(glossary, language, query, expected):
    """Allow the more specific term to win while retaining unknown context."""
    text = normalize_query(glossary, query, language=language)
    assert text == expected
    assert normalize_query(glossary, text, language=language) == expected


def test_preserves_code_identifiers_in_both_languages(glossary):
    """Protect exact spellings, adjacent Chinese text and substrings of other symbols."""
    identifiers = (
        "TurnStart, TurnStarted, `Turn`, participant_ids, legacy_participant_ids, "
        "request.Turn, Turn.length, combat.opportunity, runtime.combat.opportunity."
    )
    assert normalize_query(glossary, identifiers, language="zh") == identifiers
    assert (
        normalize_query(glossary, "在TurnStart之后查看参战名单和机会攻击", language="en")
        == "在TurnStart之后查看Encounter Membership和Opportunity Attack"
    )


def test_reuses_table_and_refreshes_after_same_size_edit(glossary, monkeypatch):
    """Read once per file signature, including for different target languages."""
    original_read = Path.read_text
    reads = []

    def count_reads(path, *args, **kwargs):
        reads.append(path)
        return original_read(path, *args, **kwargs)

    new_table = original_read(glossary, encoding="utf-8").replace("回合开场", "回合开启")
    monkeypatch.setattr(Path, "read_text", count_reads)
    assert normalize_query(glossary, "回合开场", language="en") == "Turn Start"
    assert normalize_query(glossary, "turn start", language="zh") == "回合开始"
    assert reads == [glossary]

    previous = glossary.stat()
    glossary.write_text(new_table, encoding="utf-8")
    assert glossary.stat().st_size == previous.st_size
    os.utime(glossary, ns=(previous.st_atime_ns, previous.st_mtime_ns + 1_000_000_000))
    assert normalize_query(glossary, "回合开场 回合开启", language="en") == "回合开场 Turn Start"
    assert reads == [glossary, glossary]

    glossary.unlink()
    with pytest.raises(ValueError, match="Cannot read terminology table"):
        normalize_query(glossary, "turn", language="zh")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (_HEADER + _ROWS, "ordered retrieval-terms marker pair"),
        (_HEADER + "| 这行 | 只有两列 |\n" + _FOOTER, "expected five terminology table columns"),
        (_HEADER.replace("权威定义", "定义") + _ROWS + _FOOTER, "invalid terminology table header"),
        (
            _HEADER + _ROWS + "| 座次 | Seating | — | INITIATIVE ORDER | Rules |\n" + _FOOTER,
            "ambiguous term 'INITIATIVE ORDER'",
        ),
    ],
)
def test_reports_invalid_terminology_table(glossary, content, message):
    """Report configuration errors with the exact glossary filename."""
    glossary.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match=message) as raised:
        normalize_query(glossary, "turn", language="zh")
    assert str(glossary) in str(raised.value)
