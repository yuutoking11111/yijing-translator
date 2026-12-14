from collections.abc import Iterator
from pathlib import Path
from shutil import rmtree
from uuid import uuid4

import pytest


@pytest.fixture
def data_dir(pytestconfig: pytest.Config) -> Iterator[Path]:
    # Use the workspace's inherited permissions on Windows.
    workspace_temp = pytestconfig.rootpath / ".pytest-tmp"
    workspace_temp.mkdir(exist_ok=True)
    path = workspace_temp / uuid4().hex
    path.mkdir()
    try:
        yield path
    finally:
        rmtree(path)


def write_pe(path: Path, machine: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = bytearray(128)
    header[:2] = b"MZ"
    header[60:64] = (128).to_bytes(4, "little")
    path.write_bytes(header + b"PE\0\0" + machine.to_bytes(2, "little"))
    return path


@pytest.fixture
def renpy_game(data_dir: Path) -> Path:
    game = data_dir / "RenPy Game"
    (game / "game").mkdir(parents=True)
    (game / "lib/py3-windows-x86_64").mkdir(parents=True)
    write_pe(game / "Story.exe", 0x8664)
    return game
