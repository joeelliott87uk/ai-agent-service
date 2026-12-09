import pytest

from app.runtime.loop import check_arguments
from app.tools import file_tools
from app.tools.file_tools import write_file_tool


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


def test_writes_a_new_file_inside_the_workspace(workspace):
    result = file_tools.write_file("notes.txt", "hello", False)

    assert (workspace / "notes.txt").read_text(encoding="utf-8") == "hello"
    assert result == "Wrote 5 bytes to notes.txt."


def test_creates_missing_folders(workspace):
    file_tools.write_file("a/b/c.txt", "deep", False)

    assert (workspace / "a" / "b" / "c.txt").read_text(encoding="utf-8") == "deep"


def test_counts_bytes_not_characters(workspace):
    assert file_tools.write_file("e.txt", "é", False) == "Wrote 2 bytes to e.txt."


def test_keeps_unix_line_endings(workspace):
    file_tools.write_file("lines.txt", "a\nb", False)

    assert (workspace / "lines.txt").read_bytes() == b"a\nb"


def test_replaces_an_existing_file_only_when_told_to(workspace):
    (workspace / "notes.txt").write_text("old", encoding="utf-8")

    with pytest.raises(FileExistsError):
        file_tools.write_file("notes.txt", "new", False)
    assert (workspace / "notes.txt").read_text(encoding="utf-8") == "old"

    file_tools.write_file("notes.txt", "new", True)
    assert (workspace / "notes.txt").read_text(encoding="utf-8") == "new"


@pytest.mark.parametrize("path", [
    "../outside.txt",
    "../workspace-evil/outside.txt",
    "a/../../outside.txt",
    ".",
    "",
])
def test_writing_outside_the_workspace_is_blocked(workspace, tmp_path, path):
    (tmp_path / "workspace-evil").mkdir()

    with pytest.raises(PermissionError):
        file_tools.write_file(path, "nope", True)

    assert not (tmp_path / "outside.txt").exists()
    assert not (tmp_path / "workspace-evil" / "outside.txt").exists()


def test_writing_to_an_absolute_path_outside_is_blocked(workspace, tmp_path):
    with pytest.raises(PermissionError):
        file_tools.write_file(str(tmp_path / "outside.txt"), "nope", True)

    assert not (tmp_path / "outside.txt").exists()


def test_a_symlink_cannot_be_used_to_leave_the_workspace(workspace, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()

    try:
        (workspace / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available here")

    with pytest.raises(PermissionError):
        file_tools.write_file("link/escaped.txt", "nope", True)

    assert not (outside / "escaped.txt").exists()


def test_a_folder_cannot_be_written_as_a_file(workspace):
    (workspace / "notes").mkdir()

    with pytest.raises(IsADirectoryError):
        file_tools.write_file("notes", "x", True)


def test_oversized_content_is_refused(workspace):
    with pytest.raises(ValueError):
        file_tools.write_file("big.txt", "x" * (file_tools.MAX_WRITE_CHARS + 1), True)

    assert not (workspace / "big.txt").exists()


def test_the_write_tool_requires_every_argument_and_rejects_extras():
    tool = write_file_tool()

    assert check_arguments(tool, {"path": "a.txt", "content": "x", "overwrite": False}) is None
    assert check_arguments(tool, {"path": "a.txt", "content": "x"})
    assert check_arguments(tool, {"path": "a.txt", "content": "x", "overwrite": "yes"})
    assert check_arguments(tool, {"path": "a.txt", "content": "x", "overwrite": True, "mode": "w"})