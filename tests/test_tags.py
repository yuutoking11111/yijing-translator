import pytest

from local_llm_translator.translation.tags import TagValidationError, protect


def test_renpy_and_unity_tokens_round_trip_with_exact_outer_whitespace() -> None:
    controls = (
        r"{color=#fff}{size=+4}{i}{b}{ruby=reading}[hero.name!t] [stats['hp']!s] "
        r"%(score)d{/ruby}{/b}{/i}{/size}{/color}{w}{w=0.5}{p}{fast}{{[[\n "
        r"<color=#fff><size=120%><b><i>{0} {1:N0} %s %d</i></b></size></color>"
        r"""<sprite name="heart>full"><br><#FFAA00>"""
    )
    protected = protect(" \t\r\nHello " + controls + "\r\n ")
    assert len(protected.placeholders) == 35
    assert protected.restore(protected.text.replace("Hello", "你好")) == (
        " \t\r\n你好 " + controls + "\r\n "
    )


@pytest.mark.parametrize("source", ["", " \t\r\n", "{w}{p}", " <br> ", r"{b}{/b}\n", "−1,234.25", " １２３ ", "{w}42"])
def test_passthrough(source: str) -> None:
    protected = protect(source)
    assert protected.passthrough
    assert protected.restore("unused") == source


def test_literals_cannot_collide_with_generated_placeholders() -> None:
    protected = protect("Hello ⟦T0⟧ [hero]")
    assert all(placeholder.token.startswith("⟦TT") for placeholder in protected.placeholders)
    assert protected.restore(protected.text.replace("Hello", "你好")) == "你好 ⟦T0⟧ [hero]"


def test_indexed_and_named_placeholders_may_reorder() -> None:
    protected = protect("Pass [hero] {0} %(item)s")
    hero, number, item = (part.token for part in protected.placeholders)
    assert protected.restore(f"{item}给{hero}，编号{number}") == "%(item)s给[hero]，编号{0}"


@pytest.mark.parametrize(
    ("candidate", "code"),
    [
        ("你好 ⟦T0⟧", "placeholder_count"),
        ("⟦T0⟧⟦T0⟧你好⟦T1⟧", "placeholder_count"),
        ("⟦T0⟧你好⟦T1⟧⟦T9⟧", "unknown_placeholder"),
        ("⟦T1⟧你好⟦T0⟧", "placeholder_order"),
        ("⟦T0⟧<size=2>你好</size>⟦T1⟧", "unexpected_control"),
        ("⟦T0⟧你好[w]⟦T1⟧", "unexpected_control"),
        ("⟦T0⟧你好⟦T1⟧\n", "unexpected_control"),
        ("⟦T0⟧⟦T1⟧", "empty_translation"),
    ],
)
def test_strict_validation(candidate: str, code: str) -> None:
    with pytest.raises(TagValidationError) as captured:
        protect("<b>Hello</b>").restore(candidate)
    assert captured.value.code == code


def test_block_control_merging_and_preserve_restored_newline_at_boundary() -> None:
    escaped = protect("Text \n Continues")
    assert escaped.restore("⟦T0⟧你好") == "\n你好"
    indexed = protect("Text {0}")
    with pytest.raises(TagValidationError, match="merged"):
        indexed.restore("Text {⟦T0⟧}")
