import pytest
from app.tools import file_tools


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    folder = tmp_path / "workspace"
    folder.mkdir()
    monkeypatch.setattr(file_tools, "WORKSPACE", folder.resolve())
    return folder


def test_reads_file_inside_workspace(workspace):
    (workspace / "hello.txt").write_text("hi there", encoding="utf-8")

    assert file_tools.read_file("hello.txt") == "hi there"


def test_blocks_parent_directory_escape(workspace, tmp_path):
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")

    with pytest.raises(PermissionError):
        file_tools.read_file("../secret.txt")


def test_blocks_absolute_path(workspace, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8")

    with pytest.raises(PermissionError):
        file_tools.read_file(str(secret))