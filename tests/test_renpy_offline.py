import asyncio
from pathlib import Path

import pytest

from local_llm_translator.cli import main
from local_llm_translator.installer.detector import detect_game
from local_llm_translator.installer.manifest import FileConflict, rollback
from local_llm_translator.installer.renpy_offline import _entries

from test_api import answer, api_client, prompt


def put_script(game: Path, path: str, text: str, *, bom: bool = False) -> Path:
    script = game / "game/tl/schinese" / path
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_bytes(text.encode("utf-8-sig" if bom else "utf-8"))
    return script


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_parser_handles_multiline_comments_quotes_and_non_dialogue(newline) -> None:
    lines = [
        "init python:", "    sample = '''", "translate schinese fake:",
        '    # e "Fake"', '    e ""', "'''",
        "translate schinese strings:",
        r'    old "Path C:\\games and \"quote\"\nNext [name]"',
        r'    new "Path C:\\games and \"quote\"\nNext [name]"  # untouched',
        '    old "Manual"', '    new "Human translation"',
        "translate schinese scene_123:",
        '    # e happy "Hello', '    # world!"', '    e happy "" with dissolve',
        '    # "A narrator"', '    ""',
        '    # voice "audio.ogg"', '    voice ""',
        '    # e "Manual line"', '    e "Already written"',
        "translate schinese monologue:",
        '    # n """One line', '    # and another."""', '    n """',
        '', '    """',
        "translate other strings:", '    old "Other language"', '    new ""',
    ]
    text = newline.join(lines) + newline
    candidates, skipped = _entries(text, "schinese")
    assert skipped == 2
    assert [(entry.speaker, entry.source) for entry in candidates] == [
        (None, 'Path C:\\games and "quote"\nNext [name]'),
        ("e", "Hello world!"), (None, "A narrator"), ("n", "One line\nand another."),
    ]
    first, dialogue, _, last = candidates
    assert text[dialogue.target.end:].startswith(" with dissolve")
    assert first.target.replace('Translation "quoted"\\one\nnext') == r'"Translation \"quoted\"\\one\nnext"'
    assert last.target.replace("Text").startswith('"""' + newline)


@pytest.mark.asyncio
async def test_batch_gateway_cache_status_stats_backup_and_rollback(data_dir, renpy_game) -> None:
    original = (
        'translate schinese strings:\r\n'
        '    # keep the source and formatting\r\n'
        '    old "Press start"\r\n'
        '    new ""  # keep the adjacent comment\r\n'
        '    old "Human edited"\r\n'
        '    new "Existing translation"\r\n'
        '\r\ntranslate schinese intro_123:\r\n'
        '    # e "Hello [name]"\r\n'
        '    e "Hello [name]" with dissolve\r\n'
        '\r\ntranslate schinese broken_123:\r\n'
        '    # "Missing [points]"\r\n'
        '    ""\r\n'
    )
    script = put_script(renpy_game, "chapter 1/dialogue.rpy", original, bom=True)
    duplicate = put_script(renpy_game, "z_copy.rpy", (
        'translate schinese strings:\n    old "Press start"\n    new ""\n'
    ))
    calls = []

    def handler(request):
        body = prompt(request)
        calls.append(body)
        return answer([
            {"id": item["id"], "text": (
                "Placeholder dropped" if "Missing" in item["text"] else "\u7ffb " + item["text"]
            )}
            for item in reversed(body["items"])
        ])

    before = script.read_bytes()
    duplicate_before = duplicate.read_bytes()
    async with api_client(data_dir, handler) as client:
        options = {"path": str(renpy_game), "profile": "story", "tl_lang": "schinese", "source_lang": "en"}
        response = await client.post("/admin/games/renpy-batch", json=options)
        assert response.status_code == 200, response.text
        summary = response.json()
        assert (summary["translated"], summary["skipped"], summary["failed"]) == (3, 1, 1)
        assert (summary["files_scanned"], summary["files_modified"]) == (2, 2)
        assert not summary["errors"]
        assert sum("Press start" in item["text"] for call in calls for item in call["items"]) == 1
        assert any(item["speaker"] == "e" and item["kind"] == "dialogue"
                   for call in calls for item in call["items"] if "Hello" in item["text"])
        translated = script.read_bytes()
        assert translated.startswith(b"\xef\xbb\xbf")
        assert translated.decode("utf-8-sig") == original.replace(
            'new ""  # keep', 'new "\u7ffb Press start"  # keep'
        ).replace('e "Hello [name]" with', 'e "\u7ffb Hello [name]" with')
        assert detect_game(renpy_game).installation_status == "not_installed"
        assert (await client.post("/admin/games/renpy-batch", json={
            **options, "tl_lang": "../outside"
        })).status_code == 422
        repeat = (await client.post("/admin/games/renpy-batch", json=options)).json()
        assert (repeat["translated"], repeat["skipped"], repeat["failed"]) == (0, 4, 1)
        assert script.read_bytes() == translated
    script.write_bytes(translated + b"# user edit")
    with pytest.raises(FileConflict):
        rollback(renpy_game)
    assert rollback(renpy_game, force=True).restored == 2
    assert script.read_bytes() == before and duplicate.read_bytes() == duplicate_before


@pytest.mark.asyncio
async def test_batch_leaves_file_edited_during_translation_and_commits_others(data_dir, renpy_game) -> None:
    body = 'translate schinese strings:\n    old "{}"\n    new ""\n'
    changed = put_script(renpy_game, "a.rpy", body.format("First"))
    stable = put_script(renpy_game, "b.rpy", body.format("Second"))
    edit = body.format("Manually changed")

    def handler(request):
        items = prompt(request)["items"]
        if items[0]["text"] == "First":
            changed.write_bytes(edit.encode())
        return answer([{"id": item["id"], "text": "\u5df2\u7ffb\u8bd1"} for item in items])

    async with api_client(data_dir, handler) as client:
        result = (await client.post("/admin/games/renpy-batch", json={
            "path": str(renpy_game), "tl_lang": "schinese", "source_lang": "en",
        })).json()
    assert (result["translated"], result["failed"], result["files_modified"]) == (1, 1, 1)
    assert result["errors"] == ["game/tl/schinese/a.rpy: file changed during translation"]
    assert changed.read_bytes() == edit.encode()
    assert 'new "\u5df2\u7ffb\u8bd1"' in stable.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_batch_fixture_can_seed_cache_for_offline_cli(data_dir, renpy_game) -> None:
    def handler(request):
        return answer([{"id": item["id"], "text": "\u79bb\u7ebf"} for item in prompt(request)["items"]])

    async with api_client(data_dir, handler) as client:
        result = await client.post("/v1/translate", json={
            "profile": "offline", "engine": "renpy", "from": "en", "to": "zh-CN",
            "items": [{"id": "0", "text": "Offline", "kind": "ui"}],
        })
        assert result.json()["items"][0]["status"] == "translated"
    script = put_script(renpy_game, "cli.rpy", 'translate schinese strings:\n    old "Offline"\n    new ""\n')
    exit_code = await asyncio.to_thread(main, [
        "renpy-batch", str(renpy_game), "--data-dir", str(data_dir), "--tl-lang", "schinese",
        "--source-lang", "en", "--profile", "offline",
    ])
    assert exit_code == 0
    assert 'new "\u79bb\u7ebf"' in script.read_text(encoding="utf-8")


def test_cli_reports_missing_tl_directory(data_dir, renpy_game, capsys) -> None:
    assert main([
        "renpy-batch", str(renpy_game), "--tl-lang", "schinese", "--data-dir", str(data_dir),
    ]) == 1
    assert "translation directory not found" in capsys.readouterr().err
