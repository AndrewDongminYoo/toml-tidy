import errno
import getpass
import os
import re
import stat
import subprocess
import sys
import tomllib
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile
from textwrap import dedent
from typing import TYPE_CHECKING, BinaryIO, NamedTuple, Self, TextIO, cast

import pytest
from typer.testing import CliRunner

import toml_tidy.cli
from toml_tidy.cli import app
from toml_tidy.sorter import sort_toml

if TYPE_CHECKING:
    from collections.abc import Callable

_INVALID_UTF8 = b"a = \xff\xfe\n"
# rich treats GitHub Actions as a color terminal, so usage errors carry ANSI
# codes in CI but not locally; strip them before asserting on message text.
_ANSI_CODES = re.compile(r"\x1b\[[0-9;]*m")
_GETEUID = cast("Callable[[], int] | None", vars(os).get("geteuid"))
_RUNNING_AS_ROOT = _GETEUID is not None and _GETEUID() == 0


def _acl_command(verb: str, path: Path) -> list[str]:
    """Build the platform's grant-an-ACL-entry or print-the-ACL command."""
    if sys.platform == "darwin":
        entry = f"{getpass.getuser()} allow delete"
        return (
            ["/bin/chmod", "+a", entry, str(path)]
            if verb == "grant"
            else ["/bin/ls", "-lde", str(path)]
        )
    return (
        ["/usr/bin/setfacl", "-m", "u:root:rwx", str(path)]
        if verb == "grant"
        else ["/usr/bin/getfacl", "-cp", str(path)]
    )


def _grant_acl(path: Path) -> None:
    # No skip on a missing tool: a precondition that cannot be built is a
    # failure to report, not a pass to record.
    _ = subprocess.run(_acl_command("grant", path), check=True)  # noqa: S603


def _grant_inheritable_acl(directory: Path) -> None:
    """Give a directory an entry that new files inside it pick up."""
    command = (
        ["/bin/chmod", "+a", "everyone allow read,file_inherit", str(directory)]
        if sys.platform == "darwin"
        else ["/usr/bin/setfacl", "-d", "-m", "u:root:rwx", str(directory)]
    )
    _ = subprocess.run(command, check=True)  # noqa: S603


def _setid_fixture(tmp_path: Path) -> tuple[Path, str]:
    """A set-ID target on the rewrite-in-place path, and its original content."""
    path = tmp_path / "config.toml"
    source = "b = 1\na = 2\n"
    _ = path.write_text(source, encoding="utf-8")
    os.link(path, tmp_path / "linked.toml")
    path.chmod(0o6755)
    return path, source


def _read_acl(path: Path) -> str:
    completed = subprocess.run(  # noqa: S603
        _acl_command("read", path), check=True, capture_output=True, text=True
    )
    if sys.platform != "darwin":
        return completed.stdout
    # ls prints the listing before the entries, and it carries the mtime the
    # write updates — comparing it would fail whenever a run straddles a
    # displayed minute, with every ACL entry intact.
    return "".join(completed.stdout.splitlines(keepends=True)[1:])


class _UserDirs(NamedTuple):
    home: Path
    config_home: Path


def _config_above(directory: Path) -> Path | None:
    """Return a toml-tidy configuration file in an ancestor of ``directory``."""
    for ancestor in directory.parents:
        for name in (".toml-tidy.toml", "toml-tidy.toml"):
            if (ancestor / name).is_file():
                return ancestor / name
        pyproject = ancestor / "pyproject.toml"
        if pyproject.is_file():
            try:
                with pyproject.open("rb") as handle:
                    document: dict[str, object] = tomllib.load(handle)
            except (tomllib.TOMLDecodeError, UnicodeDecodeError):
                return pyproject  # discovery would stop here with an error
            tool = document.get("tool")
            if isinstance(tool, dict) and "toml-tidy" in tool:
                return pyproject
    return None


@pytest.fixture(autouse=True)
def user_dirs(
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> _UserDirs:
    """Keep the user-level configuration lookup away from the real one.

    Both platform variables name one directory, so a test places a user file
    the same way on every platform. ``HOME`` is replaced too, because each
    lookup falls back to it.
    """
    # Discovery walks to the filesystem root, so a configuration file above
    # tmp_path would silently apply to every test that expects defaults.
    found = _config_above(tmp_path)
    if found is not None:
        pytest.fail(f"a toml-tidy configuration above tmp_path applies: {found}")
    home = tmp_path_factory.mktemp("home")
    config_home = tmp_path_factory.mktemp("config-home")
    for variable in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(variable, str(home))
    for variable in ("XDG_CONFIG_HOME", "APPDATA"):
        monkeypatch.setenv(variable, str(config_home))
    return _UserDirs(home, config_home)


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(content, encoding="utf-8")
    return path


def _config_text(name: str, body: str) -> str:
    """Render ``body`` as settings in the file called ``name``."""
    return f"[tool.toml-tidy]\n{body}" if name == "pyproject.toml" else body


_NATURAL = "item2 = 1\nitem10 = 2\n"  # the default order leaves it alone
_ALPHA = "item10 = 2\nitem2 = 1\n"  # what `order = "alpha"` makes of it
_ALPHA_CONFIG = 'order = "alpha"\n'
_BROKEN_CONFIG = 'order = "bogus"\n'  # exits 2 if anything reads it
# cspell:words mkfifo


@pytest.mark.parametrize("width", [72, 100])
def test_help_explains_modes_and_exit_statuses(width: int) -> None:
    runner = CliRunner()

    result = runner.invoke(app, ["--help"], env={"COLUMNS": str(width)})

    assert result.exit_code == 0
    output = " ".join(_ANSI_CODES.sub("", result.stdout).replace("│", " ").split())
    assert "Sort TOML keys while preserving table hierarchy." in output
    assert "By default, write one sorted document to stdout." in output
    assert "Multiple paths require --check, --diff, or --in-place." in output
    assert "Check for changes without writing files." in output
    assert "Print a unified diff for input that would change." in output
    assert "Rewrite files that need changes." in output
    assert "Exit status 0 means success." in output
    assert "Exit status 1 means --check or --diff found changes." in output
    assert "Exit status 2 means a usage or processing error." in output
    assert "For multiple paths, the highest exit status wins." in output


def test_stdin_sorts_utf8_and_preserves_crlf() -> None:
    result = CliRunner().invoke(app, ["--stdin"], input='z = "é"\r\na = 2\r\n'.encode())

    assert result.exit_code == 0, result.stderr
    assert result.stdout_bytes == 'a = 2\r\nz = "é"\r\n'.encode()
    assert result.stderr == ""


def test_stdin_discovers_configuration_from_current_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _write(tmp_path / "toml-tidy.toml", _ALPHA_CONFIG)
    work = tmp_path / "nested"
    work.mkdir()
    monkeypatch.chdir(work)

    result = CliRunner().invoke(app, ["--stdin"], input=_NATURAL)

    assert result.exit_code == 0, result.stderr
    assert result.stdout == _ALPHA
    assert not list(work.iterdir())


def test_stdin_explicit_config_and_formatting_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _ = _write(tmp_path / ".toml-tidy.toml", _BROKEN_CONFIG)
    explicit = _write(tmp_path / "explicit.toml", _ALPHA_CONFIG)
    source = _NATURAL + "\n\n[table]\nz = 1\na = 2\n"
    runner = CliRunner()

    configured = runner.invoke(
        app, ["--stdin", "--config", str(explicit)], input=source
    )
    overridden = runner.invoke(
        app,
        ["--stdin", "--config", str(explicit), "--order", "natural", "--blank-lines"],
        input=source,
    )

    assert configured.exit_code == 0, configured.stderr
    assert configured.stdout.startswith(_ALPHA)
    assert overridden.exit_code == 0, overridden.stderr
    assert overridden.stdout == _NATURAL + "\n[table]\na = 2\nz = 1\n"


@pytest.mark.parametrize("mode", ["--check", "--diff"])
def test_stdin_check_and_diff_report_changes(mode: str) -> None:
    runner = CliRunner()
    changed = runner.invoke(app, ["--stdin", mode], input="b = 1\na = 2\n")
    clean = runner.invoke(app, ["--stdin", mode], input="a = 2\nb = 1\n")

    assert changed.exit_code == 1, changed.stderr
    assert changed.stderr == ""
    if mode == "--diff":
        assert changed.stdout.startswith("--- <stdin>\t\n+++ <stdin>\t\n")
        assert "+a = 2\n" in changed.stdout
    else:
        assert changed.stdout == ""
    assert clean.exit_code == 0, clean.stderr
    assert clean.stdout == ""


@pytest.mark.parametrize("source", [b"key = [\n", _INVALID_UTF8])
def test_stdin_invalid_input_is_reported(source: bytes) -> None:
    result = CliRunner().invoke(app, ["--stdin"], input=source)

    assert result.exit_code == 2
    assert result.stderr.startswith("<stdin>: ")
    assert result.stdout == ""


@pytest.mark.parametrize(
    ("arg", "diagnostic"),
    [
        ("config.toml", "file paths"),
        ("--in-place", "--in-place"),
    ],
)
def test_stdin_rejects_paths_and_in_place(arg: str, diagnostic: str) -> None:
    result = CliRunner().invoke(app, ["--stdin", arg], input="a = 2\n")

    assert result.exit_code == 2
    assert f"--stdin cannot be combined with {diagnostic}" in _ANSI_CODES.sub(
        "", result.stderr
    )
    assert result.stdout == ""


def test_supplying_no_input_is_a_usage_error() -> None:
    result = CliRunner().invoke(app, [])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "Missing argument" in _ANSI_CODES.sub("", result.stderr)


@pytest.mark.skipif(os.name != "posix", reason="named pipes require POSIX")
@pytest.mark.parametrize(
    ("mode", "symlink"),
    [
        pytest.param("", False, id="stdout"),
        pytest.param("--check", False, id="check"),
        pytest.param("--diff", False, id="diff"),
        pytest.param("--in-place", False, id="in-place"),
        pytest.param("", True, id="symlink"),
    ],
)
def test_fifo_input_is_rejected_without_blocking(
    tmp_path: Path, mode: str, *, symlink: bool
) -> None:
    fifo = tmp_path / "pipe.toml"
    os.mkfifo(fifo)
    target = fifo
    if symlink:
        target = tmp_path / "link.toml"
        target.symlink_to(fifo)
    broken = tmp_path / "broken.toml"
    _ = broken.write_text("key = [\n", encoding="utf-8")
    operands = [str(target)]
    if mode:
        operands.extend([str(broken), mode])

    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", "from toml_tidy.cli import app; app()", *operands],
        capture_output=True,
        check=False,
        text=True,
        timeout=3,
    )

    assert result.returncode == 2
    assert result.stderr.startswith(f"{target}: ")
    assert "not a regular file" in result.stderr
    assert result.stdout == ""
    if mode:
        assert f"{broken}: " in result.stderr


@pytest.mark.skipif(os.name != "posix", reason="named pipes require POSIX")
@pytest.mark.parametrize("phase", ["config", "read", "write"])
def test_path_replaced_with_fifo_during_open_does_not_block(
    tmp_path: Path, phase: str
) -> None:
    target = tmp_path / ("pyproject.toml" if phase == "config" else "config.toml")
    _ = target.write_bytes(b"b = 1\na = 2\n")
    fifo = tmp_path / "pipe.toml"
    os.mkfifo(fifo)
    script = dedent("""\
        import os
        import sys
        from pathlib import Path

        from toml_tidy.cli import app

        phase = sys.argv.pop(1)
        fifo = Path(sys.argv.pop(1))
        target = Path(sys.argv[1])
        real_is_file = Path.is_file
        real_open = os.open

        def probe_then_swap(path):
            exists = real_is_file(path)
            if path == target and exists:
                fifo.replace(target)
            return exists

        def swap_then_open(path, flags, *args, **kwargs):
            if Path(path) == target and bool(flags & os.O_WRONLY) == (phase == "write"):
                fifo.replace(target)
            return real_open(path, flags, *args, **kwargs)

        if phase == "config":
            Path.is_file = probe_then_swap
        else:
            os.open = swap_then_open
        app()
        """)
    command = [sys.executable, "-c", script, phase, str(fifo), str(target)]
    if phase == "write":
        command.append("--in-place")

    result = subprocess.run(  # noqa: S603
        command, capture_output=True, check=False, text=True, timeout=3
    )

    assert result.returncode == 2
    assert result.stderr.startswith(f"{target}: ")
    assert result.stdout == ""
    assert stat.S_ISFIFO(target.stat().st_mode)


@pytest.mark.skipif(os.name != "posix", reason="symlink creation requires POSIX")
def test_standard_output_accepts_a_symlink_to_a_regular_file(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_bytes(b"b = 1\na = 2\n")
    link = tmp_path / "linked.toml"
    link.symlink_to(path)

    result = CliRunner().invoke(app, [str(link)])

    assert result.exit_code == 0
    assert result.output == "a = 2\nb = 1\n"


def test_check_when_input_requires_sorting(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--check"])

    assert result.exit_code == 1
    assert path.read_text(encoding="utf-8") == "b = 1\na = 2\n"


def test_in_place_when_input_requires_sorting(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"


def test_standard_output_when_alpha_order_is_selected(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text('"omo-kit" = 1\nomo = 2\n', encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--order", "alpha"])

    assert result.exit_code == 0
    assert result.output == 'omo = 2\n"omo-kit" = 1\n'
    assert path.read_text(encoding="utf-8") == '"omo-kit" = 1\nomo = 2\n'


def test_command_when_invalid_toml_does_not_mutate_file(tmp_path: Path) -> None:
    path = tmp_path / "broken.toml"
    source = "key = [\n"
    _ = path.write_text(source, encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{path}: ")
    assert path.read_text(encoding="utf-8") == source


def test_non_utf8_file_exits_with_error_code(  # trufflehog:ignore
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_bytes(_INVALID_UTF8)
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 2
    assert str(path) in result.stderr
    assert "Traceback" not in result.output


def test_in_place_on_unwritable_file_exits_with_error_code(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.toml"
    source = "b = 1\na = 2\n"
    _ = path.write_text(source, encoding="utf-8")

    path.chmod(0o444)
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 2
    assert "Traceback" not in result.output
    assert path.read_text(encoding="utf-8") == source


@pytest.mark.skipif(
    os.name != "posix" or _RUNNING_AS_ROOT,
    reason="unprivileged POSIX permission classes required",
)
def test_in_place_checks_effective_write_access(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    source = "b = 1\na = 2\n"
    _ = path.write_text(source, encoding="utf-8")
    # The owner class wins even though group and other have write bits.
    path.chmod(0o466)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 2
    assert "Traceback" not in result.output
    assert path.read_text(encoding="utf-8") == source


@pytest.mark.skipif(os.name == "nt", reason="non-Windows atomic replacement required")
def test_in_place_write_failure_preserves_original_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    source = "b = 1\na = 2\n"
    _ = path.write_text(source, encoding="utf-8")
    original_tempfile = NamedTemporaryFile

    class FailingWriter:
        _handle: TextIO
        name: str

        def __init__(self, handle: TextIO) -> None:
            self._handle = handle
            self.name = handle.name

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            self._handle.close()

        def fileno(self) -> int:
            return self._handle.fileno()

        def flush(self) -> None:
            self._handle.flush()

        def write(self, content: str) -> int:
            _ = self._handle.write(content[:2])
            message = "disk full"
            raise OSError(message)

    def failed_tempfile(*_args: object, **_kwargs: object) -> FailingWriter:
        handle = cast(
            "TextIO",
            cast(
                "object",
                original_tempfile(
                    "w",
                    encoding="utf-8",
                    newline="",
                    dir=tmp_path,
                    prefix=".config.toml.",
                    delete=False,
                ),
            ),
        )
        return FailingWriter(handle)

    monkeypatch.setattr(toml_tidy.cli, "NamedTemporaryFile", failed_tempfile)
    monkeypatch.delattr(os, "fchown", raising=False)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 2
    assert path.read_text(encoding="utf-8") == source


@pytest.mark.skipif(not hasattr(os, "fchown"), reason="file ownership API required")
def test_in_place_preserves_ownership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    original_stat = path.stat()
    ownership: list[tuple[int, int]] = []

    def record_ownership(_path: object, uid: int, gid: int) -> None:
        ownership.append((uid, gid))

    monkeypatch.setattr(os, "fchown", record_ownership)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert ownership == [(original_stat.st_uid, original_stat.st_gid)]


@pytest.mark.skipif(not hasattr(os, "fchown"), reason="file ownership API required")
def test_in_place_falls_back_when_ownership_cannot_be_transferred(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    source = "b = 1\na = 2\n"
    _ = path.write_text(source, encoding="utf-8")
    original_inode = path.stat().st_ino

    def deny_ownership_transfer(_path: object, _uid: int, _gid: int) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted", str(path))

    monkeypatch.setattr(os, "fchown", deny_ownership_transfer)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"
    assert path.stat().st_ino == original_inode


def test_in_place_preserves_windows_security_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    original_inode = path.stat().st_ino
    monkeypatch.setattr(toml_tidy.cli, "_IS_WINDOWS", True)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"
    assert path.stat().st_ino == original_inode


@pytest.mark.skipif(
    os.name != "posix" or _RUNNING_AS_ROOT,
    reason="unprivileged POSIX directory modes required",
)
def test_in_place_writable_file_in_unwritable_directory(tmp_path: Path) -> None:
    directory = tmp_path / "unwritable"
    directory.mkdir()
    path = directory / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    original_inode = path.stat().st_ino
    directory.chmod(0o555)

    try:
        result = CliRunner().invoke(app, [str(path), "--in-place"])
    finally:
        directory.chmod(0o755)

    assert result.exit_code == 0
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"
    assert path.stat().st_ino == original_inode


def test_in_place_updates_all_hard_links(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    linked_path = tmp_path / "linked.toml"
    os.link(path, linked_path)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"
    assert linked_path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"
    assert path.stat().st_ino == linked_path.stat().st_ino


@pytest.mark.skipif(os.name != "posix", reason="rename over an open file needs POSIX")
def test_in_place_refuses_a_path_replaced_while_sorting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The name now points at another file than the one that was read.
    path = tmp_path / "config.toml"
    _ = path.write_bytes(b"b = 1\na = 2\n")
    other = tmp_path / "other.toml"
    _ = other.write_bytes(b"z = 1\ny = 2\n")

    def sort_then_swap(*args: object, **kwargs: object) -> str:
        result = sort_toml(*args, **kwargs)  # pyright: ignore[reportArgumentType]
        _ = other.replace(path)
        return result

    monkeypatch.setattr(toml_tidy.cli, "sort_toml", sort_then_swap)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{path}: ")
    assert path.read_bytes() == b"z = 1\ny = 2\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.toml"]


@pytest.mark.parametrize("hard_link", [False, True], ids=["ordinary", "hard-linked"])
def test_in_place_refuses_same_file_edited_while_sorting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, hard_link: bool
) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_bytes(b"b = 1\na = 2\n")
    os.utime(path, (1, 1))
    original_inode = path.stat().st_ino
    link = tmp_path / "linked.toml"
    if hard_link:
        os.link(path, link)
    newer = b"b = 3\na = 4\n"

    def sort_then_edit(*args: object, **kwargs: object) -> str:
        result = sort_toml(*args, **kwargs)  # pyright: ignore[reportArgumentType]
        _ = path.write_bytes(newer)
        return result

    monkeypatch.setattr(toml_tidy.cli, "sort_toml", sort_then_edit)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{path}: ")
    assert "changed while it was being sorted" in result.stderr
    assert path.stat().st_ino == original_inode
    assert path.read_bytes() == newer
    if hard_link:
        assert link.read_bytes() == newer


@pytest.mark.skipif(os.name != "posix", reason="replacement requires POSIX")
@pytest.mark.parametrize("hard_link", [False, True], ids=["replace", "truncate"])
def test_in_place_refuses_same_file_edited_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, hard_link: bool
) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_bytes(b"b = 1\na = 2\n")
    os.utime(path, (1, 1))
    newer = b"b = 3\na = 4\n"
    names = ["config.toml"]

    if hard_link:
        os.link(path, tmp_path / "linked.toml")
        names.append("linked.toml")

        def edit_before_truncate(_descriptor: int, _target: Path) -> None:
            _ = path.write_bytes(newer)

        monkeypatch.setattr(
            toml_tidy.cli, "_refuse_file_capabilities", edit_before_truncate
        )
    else:
        real_fsync = os.fsync

        def edit_before_sync(descriptor: int) -> None:
            _ = path.write_bytes(newer)
            real_fsync(descriptor)

        monkeypatch.setattr(os, "fsync", edit_before_sync)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{path}: ")
    assert "changed while it was being sorted" in result.stderr
    assert path.read_bytes() == newer
    assert sorted(p.name for p in tmp_path.iterdir()) == names


@pytest.mark.skipif(os.name != "posix", reason="rename over an open file needs POSIX")
def test_in_place_refuses_a_path_replaced_before_the_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_bytes(b"b = 1\na = 2\n")
    other = tmp_path / "other.toml"
    _ = other.write_bytes(b"z = 1\ny = 2\n")
    real_fsync = os.fsync

    def swap_then_fsync(descriptor: int) -> None:
        # The temporary file is synced last, just before the rename.
        _ = other.replace(path)
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", swap_then_fsync)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 2
    assert path.read_bytes() == b"z = 1\ny = 2\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.toml"]


@pytest.mark.skipif(os.name != "posix", reason="symlinks need POSIX here")
def test_in_place_refuses_a_symlink_placed_before_the_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The link names the original file, but the rename would overwrite the
    # link itself and leave the moved file unsorted.
    path = tmp_path / "config.toml"
    _ = path.write_bytes(b"b = 1\na = 2\n")
    moved = tmp_path / "moved.toml"
    real_fsync = os.fsync

    def relink_then_fsync(descriptor: int) -> None:
        _ = path.replace(moved)
        path.symlink_to(moved)
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", relink_then_fsync)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 2
    assert path.is_symlink()
    assert moved.read_bytes() == b"b = 1\na = 2\n"


@pytest.mark.skipif(os.name != "posix", reason="rename over an open file needs POSIX")
def test_rewrite_in_place_refuses_a_file_other_than_the_one_checked(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_bytes(b"b = 1\na = 2\n")
    checked = path.stat()
    other = tmp_path / "other.toml"
    _ = other.write_bytes(b"z = 1\ny = 2\n")
    _ = other.replace(path)

    with pytest.raises(OSError, match="changed while it was being sorted"):
        toml_tidy.cli._write_existing(  # pyright: ignore[reportPrivateUsage]
            path, "a = 2\nb = 1\n", checked
        )

    assert path.read_bytes() == b"z = 1\ny = 2\n"


@pytest.mark.skipif(
    os.name != "posix",
    reason="symlink creation is privileged on Windows, which rewrites the inode",
)
def test_in_place_through_symlink_rewrites_the_target(tmp_path: Path) -> None:
    # Replacement targets the resolved path, so the link keeps pointing at a
    # file it still names instead of being overwritten by the temporary one.
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    link_path = tmp_path / "link.toml"
    link_path.symlink_to(path)

    result = CliRunner().invoke(app, [str(link_path), "--in-place"])

    assert result.exit_code == 0
    assert link_path.is_symlink()
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"


@pytest.mark.skipif(not hasattr(os, "fchown"), reason="file ownership API required")
def test_in_place_sync_failure_preserves_original_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    source = "b = 1\na = 2\n"
    _ = path.write_text(source, encoding="utf-8")

    def fail_sync(_file_descriptor: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", fail_sync)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 2
    assert path.read_text(encoding="utf-8") == source


def test_in_place_keeps_reused_temp_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    reused_content = "created by another process"
    original_replace = Path.replace

    def replace_and_reuse(self: Path, target: Path) -> Path:
        result = original_replace(self, target)
        _ = self.write_text(reused_content, encoding="utf-8")
        return result

    monkeypatch.setattr(Path, "replace", replace_and_reuse)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    reused_paths = list(tmp_path.glob(".toml-tidy-*"))
    assert len(reused_paths) == 1
    assert reused_paths[0].read_text(encoding="utf-8") == reused_content


def test_in_place_preserves_extended_attributes(tmp_path: Path) -> None:
    if not hasattr(os, "setxattr") or not hasattr(os, "getxattr"):
        pytest.skip("extended attribute APIs are unavailable")

    set_xattr = cast("Callable[[Path, str, bytes], None]", vars(os)["setxattr"])
    get_xattr = cast("Callable[[Path, str], bytes]", vars(os)["getxattr"])
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    attribute = "user.toml_tidy_test"
    try:
        set_xattr(path, attribute, b"preserved")
    except OSError as error:
        pytest.skip(f"extended attributes are unsupported: {error}")

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert get_xattr(path, attribute) == b"preserved"


@pytest.mark.skipif(
    not hasattr(os, "setxattr"), reason="Linux extended attribute APIs required"
)
def test_in_place_keeps_the_inode_when_an_attribute_copy_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # shutil swallows a refused setxattr for any attribute, not only an ACL,
    # so the replacement is compared attribute by attribute before it is used.
    set_xattr = cast("Callable[[Path, str, bytes], None]", vars(os)["setxattr"])
    get_xattr = cast("Callable[[Path, str], bytes]", vars(os)["getxattr"])
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    attribute = "user.toml_tidy_test"
    try:
        set_xattr(path, attribute, b"preserved")
    except OSError as error:
        pytest.skip(f"extended attributes are unsupported: {error}")
    original_inode = path.stat().st_ino
    refused: list[str] = []

    def refuse(*args: object, **_kwargs: object) -> None:
        refused.append(str(args[1]))
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "setxattr", refuse)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    # A labeling host also tries security.selinux, so only membership counts.
    assert attribute in refused
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"
    assert get_xattr(path, attribute) == b"preserved"
    assert path.stat().st_ino == original_inode


@pytest.mark.parametrize(
    "listed",
    [["security.capability"], OSError(errno.EIO, "I/O error")],
)
def test_rewrite_in_place_refuses_a_file_that_may_hold_capabilities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listed: list[str] | OSError
) -> None:
    # Linux drops file capabilities on the first write, like the set-ID bits;
    # a list that cannot be read could hold them and is declined too.
    path = tmp_path / "config.toml"
    _ = path.write_bytes(b"b = 1\na = 2\n")

    def list_attributes(_target: object, **_kwargs: object) -> list[str]:
        if isinstance(listed, OSError):
            raise listed
        return listed

    monkeypatch.setattr(os, "listxattr", list_attributes, raising=False)

    with pytest.raises(PermissionError, match="file capabilities"):
        toml_tidy.cli._write_existing(  # pyright: ignore[reportPrivateUsage]
            path, "a = 2\nb = 1\n", path.stat()
        )

    assert path.read_bytes() == b"b = 1\na = 2\n"


@pytest.mark.skipif(
    sys.platform not in {"linux", "darwin"},
    reason="only Linux and macOS let a plain file take the replacement path",
)
def test_in_place_replaces_the_inode(tmp_path: Path) -> None:
    # The counterpart to every st_ino equality above: without this, a
    # fallback that fires too eagerly would retire the atomic path unnoticed.
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    original_inode = path.stat().st_ino

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"
    assert path.stat().st_ino != original_inode


@pytest.mark.skipif(
    not hasattr(os, "setxattr"), reason="Linux extended attribute APIs required"
)
def test_in_place_keeps_the_inode_when_the_acl_copy_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # shutil swallows a refused setxattr, so copystat reports success having
    # carried no ACL and the replacement would drop it with exit 0. Falling
    # back to the original inode is what keeps the entry.
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    _grant_acl(path)
    granted = _read_acl(path)
    original_inode = path.stat().st_ino

    refused: list[str] = []

    def refuse(*args: object, **_kwargs: object) -> None:
        refused.append(str(args[1]))
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "setxattr", refuse)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert refused
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"
    assert _read_acl(path) == granted
    assert path.stat().st_ino == original_inode


@pytest.mark.skipif(
    not hasattr(os, "getxattr"), reason="Linux extended attribute APIs required"
)
def test_in_place_keeps_the_inode_when_the_acl_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A refused read is not a report of absence, and the copy suppresses the
    # same refusal — so an unverifiable ACL keeps its inode rather than being
    # replaced on the strength of a check that never ran.
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    _grant_acl(path)
    granted = _read_acl(path)
    original_inode = path.stat().st_ino

    refused: list[str] = []

    def refuse(*args: object, **_kwargs: object) -> bytes:
        refused.append(str(args[1]))
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "getxattr", refuse)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert refused
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"
    assert _read_acl(path) == granted
    assert path.stat().st_ino == original_inode


@pytest.mark.skipif(os.name != "posix", reason="POSIX ACL tooling required")
def test_in_place_does_not_inherit_the_directory_acl(tmp_path: Path) -> None:
    # The temporary file is created in the target's own directory, so an
    # inheriting entry there lands on it. Replacing would hand the file an
    # access rule it never carried — a 0600 file becoming world-readable.
    directory = tmp_path / "config"
    directory.mkdir()
    path = directory / "config.toml"
    source = "b = 1\na = 2\n"
    _ = path.write_text(source, encoding="utf-8")
    path.chmod(0o600)
    plain = _read_acl(path)
    _grant_inheritable_acl(directory)
    assert _read_acl(path) == plain, "the existing file should be unaffected"

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"
    assert _read_acl(path) == plain


@pytest.mark.skipif(os.name != "posix", reason="POSIX ACL tooling required")
def test_in_place_preserves_access_control_list(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    plain = _read_acl(path)
    _grant_acl(path)
    granted = _read_acl(path)
    # Prove the fixture before trusting the result: a platform that quietly
    # refused the entry would otherwise report "preserved" having preserved
    # nothing. Not a skip — the precondition failing is a real failure.
    assert granted != plain, f"the ACL entry did not attach: {granted!r}"

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"
    assert _read_acl(path) == granted


def test_only_a_genuine_absence_reads_as_no_acl() -> None:
    # The security decision behind the probe: a NULL result that means "could
    # not look" must not be recorded as "nothing to preserve".
    absent = toml_tidy.cli._ACL_ABSENT_ERRNOS  # pyright: ignore[reportPrivateUsage]
    assert errno.ENOENT in absent
    assert errno.ENOTSUP in absent
    assert errno.EACCES not in absent
    assert errno.EIO not in absent


@pytest.mark.skipif(
    os.name != "posix" or _RUNNING_AS_ROOT,
    reason="unprivileged POSIX write semantics required",
)
def test_in_place_reports_a_mode_the_kernel_would_not_keep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The net under the check above: if the kernel drops a bit the check
    # expected to keep, the mode left on the inode is what says so, and the
    # run has to fail rather than report a success that lost it.
    path, _source = _setid_fixture(tmp_path)
    original_chmod = Path.chmod

    def drop_setgid(self: Path, mode: int) -> None:
        original_chmod(self, mode & ~stat.S_ISGID)

    monkeypatch.setattr(Path, "chmod", drop_setgid)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 2
    assert "Traceback" not in result.output


@pytest.mark.skipif(
    os.name != "posix" or _RUNNING_AS_ROOT,
    reason="unprivileged POSIX write semantics required",
)
def test_in_place_preserves_setid(tmp_path: Path) -> None:
    # The replacement path carries the mode across, so the ordinary set-ID
    # file is sorted with its bits intact.
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    path.chmod(0o6755)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o6755


@pytest.mark.skipif(
    os.name != "posix" or _RUNNING_AS_ROOT,
    reason="unprivileged POSIX write semantics required",
)
def test_in_place_refuses_a_set_id_file_it_would_rewrite(tmp_path: Path) -> None:
    # A hard link forces the rewrite path, where writing clears the bits from
    # the first byte and restoring them is not reliably available. Refused
    # rather than restored, so nothing is written and no bit is lost.
    path, source = _setid_fixture(tmp_path)

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 2
    assert "Traceback" not in result.output
    assert "set-ID" in result.stderr
    assert path.read_text(encoding="utf-8") == source
    assert stat.S_IMODE(path.stat().st_mode) == 0o6755


def test_in_place_updates_mtime(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    old_timestamp = 946684800
    os.utime(path, (old_timestamp, old_timestamp))

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert path.stat().st_mtime > old_timestamp


@pytest.mark.skipif(not hasattr(os, "pathconf"), reason="path limits unavailable")
def test_in_place_long_filename(tmp_path: Path) -> None:
    name_max = os.pathconf(tmp_path, "PC_NAME_MAX")
    suffix = ".toml"
    path = tmp_path / ("x" * (name_max - len(suffix)) + suffix)
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")

    result = CliRunner().invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert path.read_text(encoding="utf-8") == "a = 2\nb = 1\n"


def test_deeply_nested_header_exits_with_error_code(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    header = "[" + "a." * 1500 + "a]"
    _ = path.write_text(header + "\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 2
    assert "Traceback" not in result.output


def test_in_place_preserves_crlf_line_endings(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_bytes(b"b = 1\r\na = 2\r\n")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    content = path.read_bytes()
    assert content == b"a = 2\r\nb = 1\r\n"
    assert b"\n" not in content.replace(b"\r\n", b"")


def test_check_on_sorted_crlf_file_leaves_bytes_untouched(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    original = b"a = 2\r\nb = 1\r\n"
    _ = path.write_bytes(original)
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--check"])

    assert result.exit_code == 0
    assert path.read_bytes() == original


def test_in_place_preserves_mixed_line_endings(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_bytes(b"b = 1\r\na = 2\n")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    content = path.read_bytes()
    # Each line keeps its own original ending after re-sorting.
    assert content == b"a = 2\nb = 1\r\n"

    recheck = runner.invoke(app, [str(path), "--check"])
    assert recheck.exit_code == 0


def test_in_place_on_sorted_mixed_endings_is_noop(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    original = b"a = 2\nb = 1\r\n"
    _ = path.write_bytes(original)
    os.utime(path, (1, 1))
    before = path.stat()
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--in-place"])

    assert result.exit_code == 0
    assert path.read_bytes() == original
    after = path.stat()
    assert after.st_ino == before.st_ino
    assert after.st_mtime_ns == before.st_mtime_ns


def test_in_place_accepts_multiple_paths(tmp_path: Path) -> None:
    first = tmp_path / "a.toml"
    _ = first.write_text("b = 1\na = 2\n", encoding="utf-8")
    second = tmp_path / "b.toml"
    _ = second.write_text("d = 1\nc = 2\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(first), str(second), "--in-place"])

    assert result.exit_code == 0
    assert first.read_text(encoding="utf-8") == "a = 2\nb = 1\n"
    assert second.read_text(encoding="utf-8") == "c = 2\nd = 1\n"


def test_check_multiple_paths_flags_any_unsorted_file(tmp_path: Path) -> None:
    sorted_file = tmp_path / "a.toml"
    _ = sorted_file.write_text("a = 1\nb = 2\n", encoding="utf-8")
    unsorted_file = tmp_path / "b.toml"
    _ = unsorted_file.write_text("d = 1\nc = 2\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(sorted_file), str(unsorted_file), "--check"])

    assert result.exit_code == 1


def test_error_in_one_file_still_processes_remaining_files(tmp_path: Path) -> None:
    broken = tmp_path / "broken.toml"
    _ = broken.write_text("key = [\n", encoding="utf-8")
    fixable = tmp_path / "fixable.toml"
    _ = fixable.write_text("b = 1\na = 2\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(broken), str(fixable), "--in-place"])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{broken}: ")
    assert fixable.read_text(encoding="utf-8") == "a = 2\nb = 1\n"


def test_missing_file_does_not_stop_remaining_files(tmp_path: Path) -> None:
    missing = tmp_path / "missing.toml"
    fixable = tmp_path / "fixable.toml"
    _ = fixable.write_text("b = 1\na = 2\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(missing), str(fixable), "--in-place"])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{missing}: ")
    assert fixable.read_text(encoding="utf-8") == "a = 2\nb = 1\n"


def test_symlink_loop_during_config_lookup_does_not_stop_remaining_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looped = tmp_path / "looped.toml"
    _ = looped.write_text("a = 1\n", encoding="utf-8")
    fixable = tmp_path / "fixable.toml"
    _ = fixable.write_text("b = 1\na = 2\n", encoding="utf-8")
    original_resolve = Path.resolve

    def raise_symlink_loop(self: Path, strict: bool = False) -> Path:
        # Python 3.12's Path.resolve() raises RuntimeError on cyclic
        # symlinks (3.13 resolves as far as possible instead), so simulate
        # it deterministically on every version.
        if self.name == "looped.toml":
            msg = f"Symlink loop from {str(self)!r}"
            raise RuntimeError(msg)
        return original_resolve(self, strict)

    monkeypatch.setattr(Path, "resolve", raise_symlink_loop)
    runner = CliRunner()

    result = runner.invoke(app, [str(looped), str(fixable), "--in-place"])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{looped}: ")
    assert "Traceback" not in result.output
    assert fixable.read_text(encoding="utf-8") == "a = 2\nb = 1\n"


def test_unreadable_pyproject_probe_does_not_stop_remaining_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    target = bad_dir / "target.toml"
    _ = target.write_text("a = 1\n", encoding="utf-8")
    good_dir = tmp_path / "good"
    good_dir.mkdir()
    fixable = good_dir / "fixable.toml"
    _ = fixable.write_text("b = 1\na = 2\n", encoding="utf-8")
    original_is_file = Path.is_file

    def deny_probe(self: Path) -> bool:
        # A pyproject.toml symlinked into an unsearchable directory makes
        # is_file() raise PermissionError (verified on 3.12 and 3.13);
        # chmod-based setups are bypassed by root in CI, so simulate it.
        if self.name == "pyproject.toml" and self.parent.name == "bad":
            raise PermissionError(13, "Permission denied", str(self))
        return original_is_file(self)

    monkeypatch.setattr(Path, "is_file", deny_probe)
    runner = CliRunner()

    result = runner.invoke(app, [str(target), str(fixable), "--in-place"])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{target}: ")
    assert "Traceback" not in result.output
    assert fixable.read_text(encoding="utf-8") == "a = 2\nb = 1\n"


def test_scope_option_keys_leaves_tables_unsorted(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text("[z]\nb = 1\na = 2\n[y]\nk = 1\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--scope", "keys"])

    assert result.exit_code == 0
    assert result.output == "[z]\na = 2\nb = 1\n[y]\nk = 1\n"


def test_config_order_is_read_from_pyproject(  # trufflehog:ignore
    tmp_path: Path,
) -> None:
    _ = (tmp_path / "pyproject.toml").write_text(
        '[tool.toml-tidy]\norder = "alpha"\n', encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text("item2 = 1\nitem10 = 2\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 0
    assert result.output == "item10 = 2\nitem2 = 1\n"


def test_cli_order_flag_overrides_config(tmp_path: Path) -> None:
    _ = (tmp_path / "pyproject.toml").write_text(
        '[tool.toml-tidy]\norder = "alpha"\n', encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text("item10 = 2\nitem2 = 1\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--order", "natural"])

    assert result.exit_code == 0
    assert result.output == "item2 = 1\nitem10 = 2\n"


def test_standard_output_when_version_order_is_selected(tmp_path: Path) -> None:
    path = tmp_path / "Cargo.toml"
    _ = path.write_text("item1 = 1\nitem_a = 2\nItem = 3\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--order", "version"])

    assert result.exit_code == 0
    assert result.output == "Item = 3\nitem_a = 2\nitem1 = 1\n"


def test_config_version_order_is_read_from_pyproject(  # trufflehog:ignore
    tmp_path: Path,
) -> None:
    _ = (tmp_path / "pyproject.toml").write_text(
        '[tool.toml-tidy]\norder = "version"\n', encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text("v0 = 1\nv00 = 2\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 0
    assert result.output == "v00 = 2\nv0 = 1\n"


def test_config_scope_is_read_from_pyproject(  # trufflehog:ignore
    tmp_path: Path,
) -> None:
    _ = (tmp_path / "pyproject.toml").write_text(
        '[tool.toml-tidy]\nscope = "tables"\n', encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--check"])

    assert result.exit_code == 0


def test_config_first_pins_top_level_tables(tmp_path: Path) -> None:
    _ = (tmp_path / "pyproject.toml").write_text(
        '[tool.toml-tidy]\nfirst = ["project"]\n', encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text("[b]\n[project]\n[a]\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 0
    assert result.output == "[project]\n[a]\n[b]\n"


def test_config_override_orders_cargo_package(tmp_path: Path) -> None:
    _ = (tmp_path / "toml-tidy.toml").write_text(
        (
            '[[overrides]]\npath = "package"\nfirst = ["name", "version"]\n'
            'last = ["description"]\n'
        ),
        encoding="utf-8",
    )
    path = tmp_path / "Cargo.toml"
    _ = path.write_text(
        '[package]\ndescription = "d"\nedition = "2024"\nversion = "1"\nname = "x"\n',
        encoding="utf-8",
    )
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 0
    assert result.output == (
        '[package]\nname = "x"\nversion = "1"\nedition = "2024"\ndescription = "d"\n'
    )


def test_config_override_from_pyproject_pins_poetry_python(tmp_path: Path) -> None:
    path = tmp_path / "pyproject.toml"
    _ = path.write_text(
        (
            "[[tool.toml-tidy.overrides]]\n"
            "path = 'tool . poetry.\"dependencies\"'\n"
            'first = ["python"]\n'
            "[tool.poetry.dependencies]\n"
            'requests = "*"\npython = "^3.13"\nattrs = "*"\n'
        ),
        encoding="utf-8",
    )
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--in-place"])
    again = runner.invoke(app, [str(path), "--check"])

    assert (result.exit_code, again.exit_code) == (0, 0)
    assert path.read_text(encoding="utf-8") == (
        '[tool.poetry.dependencies]\npython = "^3.13"\nattrs = "*"\nrequests = "*"\n'
        "[[tool.toml-tidy.overrides]]\n"
        'first = [ "python" ]\n'
        "path = 'tool . poetry.\"dependencies\"'\n"
    )


def test_config_override_bracket_class_is_one_segment(tmp_path: Path) -> None:
    _ = (tmp_path / "toml-tidy.toml").write_text(
        '[[overrides]]\npath = "a.[.b]"\nfirst = ["z"]\n', encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text("[a.b]\nz = 1\ny = 2\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 0
    assert result.output == "[a.b]\nz = 1\ny = 2\n"


@pytest.mark.parametrize(
    ("override", "detail"),
    [
        ('path = "a"\norder = "alpha"', "overrides[0]: unknown key(s): 'order'"),
        ('first = ["b"]', "overrides[0]: path is required"),
        ("path = 1", "overrides[0].path must be a string"),
        ('path = "a."', "overrides[0].path is not a dotted key pattern"),
        ('path = "a b"', "overrides[0].path is not a dotted key pattern"),
        ('path = "a.**"', "overrides[0].path does not support '**'"),
        ('path = "a"\nfirst = "b"', "overrides[0].first must be a list of strings"),
        ('path = "a"\nlast = [1]', "overrides[0].last must be a list of strings"),
        ('path = "a"\nsort = "no"', "overrides[0].sort must be a boolean"),
        ('path = "a.[b"', "overrides[0].path has an unclosed '['"),
        ("path = '\"a[b\"'", "overrides[0].path has an unclosed '['"),
        ('path = "a.]"', "overrides[0].path is not a dotted key pattern"),
    ],
)
def test_invalid_override_exits_with_error(
    tmp_path: Path, override: str, detail: str
) -> None:
    config = tmp_path / "toml-tidy.toml"
    _ = config.write_text(f"[[overrides]]\n{override}\n", encoding="utf-8")
    path = tmp_path / "config.toml"
    _ = path.write_text("a = 1\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{config}: {detail}")
    assert "Traceback" not in result.output


def test_non_array_overrides_exits_with_error(tmp_path: Path) -> None:
    config = tmp_path / "toml-tidy.toml"
    _ = config.write_text('overrides = "a"\n', encoding="utf-8")
    path = tmp_path / "config.toml"
    _ = path.write_text("a = 1\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{config}: overrides must be an array of tables")


def test_non_table_config_section_exits_with_error(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    _ = pyproject.write_text('[tool]\ntoml-tidy = "alpha"\n', encoding="utf-8")
    path = tmp_path / "config.toml"
    _ = path.write_text("a = 1\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{pyproject}: ")
    assert "Traceback" not in result.output


def test_multiple_paths_to_stdout_is_a_usage_error(tmp_path: Path) -> None:
    first = tmp_path / "a.toml"
    _ = first.write_text("a = 1\n", encoding="utf-8")
    second = tmp_path / "b.toml"
    _ = second.write_text("b = 1\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(first), str(second)])

    assert result.exit_code == 2
    assert "--in-place or --check" in _ANSI_CODES.sub("", result.stderr)


def test_invalid_utf8_config_exits_with_error(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    _ = pyproject.write_bytes(b"[tool]\n" + _INVALID_UTF8)
    path = tmp_path / "config.toml"
    _ = path.write_text("a = 1\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{pyproject}: ")
    assert "Traceback" not in result.output


def test_deeply_nested_config_exits_with_error(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    depth = 1500
    _ = pyproject.write_text(
        "meta = " + "[" * depth + "]" * depth + "\n", encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text("a = 1\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{pyproject}: ")
    assert "Traceback" not in result.output


def test_invalid_config_value_exits_with_error(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    _ = pyproject.write_text('[tool.toml-tidy]\norder = "bogus"\n', encoding="utf-8")
    path = tmp_path / "config.toml"
    _ = path.write_text("a = 1\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{pyproject}: ")
    assert "Traceback" not in result.output


def test_rejects_unknown_config_key(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    _ = pyproject.write_text("[tool.toml-tidy]\nblank_line = true\n", encoding="utf-8")
    path = tmp_path / "config.toml"
    _ = path.write_text("a = 1\n", encoding="utf-8")

    result = CliRunner().invoke(app, [str(path)])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{pyproject}: ")
    assert "unknown configuration key: 'blank_line'" in result.stderr


def test_standalone_config_applies_without_any_pyproject(tmp_path: Path) -> None:
    _ = _write(tmp_path / "repo" / "toml-tidy.toml", _ALPHA_CONFIG)
    path = _write(tmp_path / "repo" / "sub" / "config.toml", _NATURAL)

    result = CliRunner().invoke(app, [str(path)])

    assert result.exit_code == 0
    assert result.output == _ALPHA


@pytest.mark.parametrize(
    ("winner", "loser"),
    [
        (".toml-tidy.toml", "toml-tidy.toml"),
        ("toml-tidy.toml", "pyproject.toml"),
        (".toml-tidy.toml", "pyproject.toml"),
    ],
)
def test_config_file_precedence_within_one_directory(
    tmp_path: Path, winner: str, loser: str
) -> None:
    _ = _write(tmp_path / winner, _config_text(winner, _ALPHA_CONFIG))
    _ = _write(tmp_path / loser, _config_text(loser, _BROKEN_CONFIG))
    path = _write(tmp_path / "config.toml", _NATURAL)

    result = CliRunner().invoke(app, [str(path)])

    assert result.exit_code == 0, result.stderr
    assert result.output == _ALPHA


def test_empty_dedicated_config_still_wins(tmp_path: Path) -> None:
    _ = _write(tmp_path / "toml-tidy.toml", _ALPHA_CONFIG)
    package = tmp_path / "package"
    _ = _write(package / "toml-tidy.toml", "")
    _ = _write(
        package / "pyproject.toml", _config_text("pyproject.toml", _BROKEN_CONFIG)
    )
    path = _write(package / "config.toml", _NATURAL)

    result = CliRunner().invoke(app, [str(path)])

    assert result.exit_code == 0, result.stderr
    assert result.output == _NATURAL


def test_pyproject_without_the_table_does_not_shadow_the_root_config(
    tmp_path: Path,
) -> None:
    # Behavior change: this pyproject.toml used to stop the walk, so the
    # package fell back to defaults instead of the root configuration.
    _ = _write(
        tmp_path / "pyproject.toml", _config_text("pyproject.toml", _ALPHA_CONFIG)
    )
    package = tmp_path / "packages" / "lib"
    _ = _write(package / "pyproject.toml", '[project]\nname = "lib"\n')
    path = _write(package / "config.toml", _NATURAL)

    result = CliRunner().invoke(app, [str(path)])

    assert result.exit_code == 0, result.stderr
    assert result.output == _ALPHA


def test_closest_config_is_used_without_merging_its_parents(tmp_path: Path) -> None:
    _ = _write(tmp_path / "toml-tidy.toml", _ALPHA_CONFIG)
    _ = _write(tmp_path / "sub" / ".toml-tidy.toml", "blank-lines = true\n")
    path = _write(tmp_path / "sub" / "config.toml", f"{_NATURAL}[t]\n")

    result = CliRunner().invoke(app, [str(path)])

    assert result.exit_code == 0, result.stderr
    assert result.output == f"{_NATURAL}\n[t]\n"


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ("blank_line = true\n", "unknown configuration key: 'blank_line'"),
        ("[tool.toml-tidy]\n", "unknown configuration key: 'tool'"),
        (_BROKEN_CONFIG, "invalid order 'bogus'"),
        ("line-width = 0\n", "line-width must be a positive integer"),
        ("order =\n", "Invalid value"),
    ],
)
def test_dedicated_config_is_validated_like_the_pyproject_table(
    tmp_path: Path, body: str, detail: str
) -> None:
    config = _write(tmp_path / "bad" / "toml-tidy.toml", body)
    broken = _write(tmp_path / "bad" / "config.toml", "a = 1\n")
    fixable = _write(tmp_path / "good" / "config.toml", "b = 1\na = 2\n")

    result = CliRunner().invoke(app, [str(broken), str(fixable), "--in-place"])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{config}: ")
    assert detail in result.stderr
    assert "Traceback" not in result.output
    assert fixable.read_text(encoding="utf-8") == "a = 2\nb = 1\n"


def test_config_option_skips_discovery_for_every_target(tmp_path: Path) -> None:
    config = _write(tmp_path / "shared.toml", _ALPHA_CONFIG)
    targets = [
        _write(tmp_path / directory / "config.toml", _NATURAL) for directory in "ab"
    ]
    for target in targets:
        _ = _write(target.parent / "toml-tidy.toml", _BROKEN_CONFIG)

    result = CliRunner().invoke(
        app, [*map(str, targets), "--in-place", "--config", str(config)]
    )

    assert result.exit_code == 0, result.stderr
    assert [target.read_text(encoding="utf-8") for target in targets] == [_ALPHA] * 2


def test_config_option_reads_the_table_of_a_pyproject(tmp_path: Path) -> None:
    config = _write(
        tmp_path / "settings" / "pyproject.toml",
        _config_text("pyproject.toml", _ALPHA_CONFIG),
    )
    _ = _write(tmp_path / "project" / "toml-tidy.toml", _BROKEN_CONFIG)
    path = _write(tmp_path / "project" / "config.toml", _NATURAL)

    result = CliRunner().invoke(app, [str(path), "--config", str(config)])

    assert result.exit_code == 0, result.stderr
    assert result.output == _ALPHA


def test_config_option_pyproject_without_the_table_means_defaults(
    tmp_path: Path,
) -> None:
    config = _write(tmp_path / "settings" / "pyproject.toml", '[project]\nname = "x"\n')
    _ = _write(tmp_path / "project" / "toml-tidy.toml", _ALPHA_CONFIG)
    path = _write(tmp_path / "project" / "config.toml", _NATURAL)

    result = CliRunner().invoke(app, [str(path), "--config", str(config)])

    assert result.exit_code == 0, result.stderr
    assert result.output == _NATURAL


def test_cli_flags_override_the_config_option(tmp_path: Path) -> None:
    config = _write(tmp_path / "shared.toml", _ALPHA_CONFIG)
    path = _write(tmp_path / "config.toml", _NATURAL)

    result = CliRunner().invoke(
        app, [str(path), "--config", str(config), "--order", "natural"]
    )

    assert result.exit_code == 0, result.stderr
    assert result.output == _NATURAL


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("missing.toml", None),
        ("unknown.toml", "blank_line = true\n"),
        ("invalid-value.toml", _BROKEN_CONFIG),
        ("invalid-toml.toml", "order =\n"),
        ("pyproject.toml", '[tool]\ntoml-tidy = "alpha"\n'),
    ],
)
def test_bad_config_option_exits_once_before_any_target(
    tmp_path: Path, name: str, content: str | None
) -> None:
    config = tmp_path / "settings" / name
    if content is not None:
        _ = _write(config, content)
    fixable = _write(tmp_path / "fixable.toml", "b = 1\na = 2\n")
    missing = tmp_path / "missing-target.toml"

    result = CliRunner().invoke(
        app, [str(fixable), str(missing), "--in-place", "--config", str(config)]
    )

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{config}: ")
    assert result.stderr.count("\n") == 1
    assert "missing-target" not in result.stderr
    assert "Traceback" not in result.output
    assert fixable.read_text(encoding="utf-8") == "b = 1\na = 2\n"


def test_user_config_applies_when_the_hierarchy_has_none(
    tmp_path: Path, user_dirs: _UserDirs
) -> None:
    user_dir = user_dirs.config_home / "toml-tidy"
    _ = _write(user_dir / ".toml-tidy.toml", _ALPHA_CONFIG)
    _ = _write(user_dir / "toml-tidy.toml", _BROKEN_CONFIG)
    _ = _write(
        user_dir / "pyproject.toml", _config_text("pyproject.toml", _BROKEN_CONFIG)
    )
    # A pyproject.toml without the table is not a configuration file.
    _ = _write(tmp_path / "pyproject.toml", '[project]\nname = "x"\n')
    path = _write(tmp_path / "config.toml", _NATURAL)

    result = CliRunner().invoke(app, [str(path)])

    assert result.exit_code == 0, result.stderr
    assert result.output == _ALPHA


def test_user_config_is_ignored_when_the_hierarchy_has_one(
    tmp_path: Path, user_dirs: _UserDirs
) -> None:
    _ = _write(user_dirs.config_home / "toml-tidy" / "toml-tidy.toml", _BROKEN_CONFIG)
    _ = _write(tmp_path / "toml-tidy.toml", "")
    path = _write(tmp_path / "config.toml", _NATURAL)

    result = CliRunner().invoke(app, [str(path)])

    assert result.exit_code == 0, result.stderr
    assert result.output == _NATURAL


def test_relative_xdg_config_home_is_ignored(  # trufflehog:ignore
    tmp_path: Path, user_dirs: _UserDirs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(toml_tidy.cli, "_IS_WINDOWS", False)
    working_dir = tmp_path / "cwd"
    _ = _write(
        working_dir / "relative" / "toml-tidy" / "toml-tidy.toml", _BROKEN_CONFIG
    )
    monkeypatch.chdir(working_dir)
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")
    _ = _write(
        user_dirs.home / ".config" / "toml-tidy" / "toml-tidy.toml", _ALPHA_CONFIG
    )
    path = _write(tmp_path / "project" / "config.toml", _NATURAL)

    result = CliRunner().invoke(app, [str(path)])

    assert result.exit_code == 0, result.stderr
    assert result.output == _ALPHA


def test_windows_user_config_falls_back_to_the_roaming_directory(
    tmp_path: Path, user_dirs: _UserDirs, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Stdout mode only: the flag also selects the Windows write path.
    monkeypatch.setattr(toml_tidy.cli, "_IS_WINDOWS", True)
    monkeypatch.delenv("APPDATA")
    # XDG_CONFIG_HOME still names this directory, and Windows ignores it.
    _ = _write(user_dirs.config_home / "toml-tidy" / "toml-tidy.toml", _BROKEN_CONFIG)
    roaming = user_dirs.home / "AppData" / "Roaming"
    _ = _write(roaming / "toml-tidy" / "toml-tidy.toml", _ALPHA_CONFIG)
    path = _write(tmp_path / "config.toml", _NATURAL)

    result = CliRunner().invoke(app, [str(path)])

    assert result.exit_code == 0, result.stderr
    assert result.output == _ALPHA


def test_windows_user_config_reads_appdata(
    tmp_path: Path, user_dirs: _UserDirs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(toml_tidy.cli, "_IS_WINDOWS", True)
    appdata = tmp_path / "appdata"
    monkeypatch.setenv("APPDATA", str(appdata))
    _ = _write(user_dirs.config_home / "toml-tidy" / "toml-tidy.toml", _BROKEN_CONFIG)
    _ = _write(appdata / "toml-tidy" / "toml-tidy.toml", _ALPHA_CONFIG)
    path = _write(tmp_path / "project" / "config.toml", _NATURAL)

    result = CliRunner().invoke(app, [str(path)])

    assert result.exit_code == 0, result.stderr
    assert result.output == _ALPHA


@pytest.mark.parametrize("windows", [False, True])
def test_undeterminable_home_falls_back_to_the_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, windows: bool
) -> None:
    # A container run under a UID with no passwd entry and no HOME makes
    # Path.home() raise; Ruff then finds no user file and uses the defaults.
    monkeypatch.setattr(toml_tidy.cli, "_IS_WINDOWS", windows)
    for variable in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME", "APPDATA"):
        monkeypatch.delenv(variable)

    def no_home() -> Path:
        message = "Could not determine home directory."
        raise RuntimeError(message)

    monkeypatch.setattr(Path, "home", no_home)
    path = _write(tmp_path / "config.toml", "b = 1\na = 2\n")

    result = CliRunner().invoke(app, [str(path)])

    assert result.exit_code == 0, result.stderr
    assert result.output == "a = 2\nb = 1\n"


def test_unsearchable_user_config_dir_falls_back_to_the_defaults(
    tmp_path: Path, user_dirs: _UserDirs, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_dir = user_dirs.config_home / "toml-tidy"
    _ = _write(user_dir / "toml-tidy.toml", _ALPHA_CONFIG)
    original_is_file = Path.is_file

    def deny_probe(self: Path) -> bool:
        # A config directory the user cannot search (HOME=/root for a
        # non-root job) makes is_file() raise; chmod is bypassed by root in
        # CI, so simulate it.
        if self.parent == user_dir:
            raise PermissionError(13, "Permission denied", str(self))
        return original_is_file(self)

    monkeypatch.setattr(Path, "is_file", deny_probe)
    path = _write(tmp_path / "config.toml", _NATURAL)

    result = CliRunner().invoke(app, [str(path)])

    assert result.exit_code == 0, result.stderr
    assert result.output == _NATURAL


def _count_config_reads(monkeypatch: pytest.MonkeyPatch) -> Counter[Path]:
    """Count every configuration parse, keyed by the file that was read."""
    reads: Counter[Path] = Counter()
    original_load = tomllib.load

    def counting_load(handle: BinaryIO) -> dict[str, object]:
        reads[Path(handle.name)] += 1
        return original_load(handle)

    monkeypatch.setattr(tomllib, "load", counting_load)
    return reads


def _count_probes(
    monkeypatch: pytest.MonkeyPatch, directory: Path, *, deny: str | None = None
) -> Counter[Path]:
    """Count ``is_file`` probes in ``directory``, raising for the name ``deny``."""
    probes: Counter[Path] = Counter()
    original_is_file = Path.is_file

    def counting_probe(self: Path) -> bool:
        if self.parent == directory:
            probes[self] += 1
            if self.name == deny:
                raise PermissionError(13, "Permission denied", str(self))
        return original_is_file(self)

    monkeypatch.setattr(Path, "is_file", counting_probe)
    return probes


def test_each_config_file_is_read_once_per_invocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _write(tmp_path / "toml-tidy.toml", _ALPHA_CONFIG)
    # Skipped for lacking the table, but it still has to be read to know that.
    skipped = _write(tmp_path / "a" / "pyproject.toml", '[project]\nname = "a"\n')
    targets = [
        _write(tmp_path / directory / f"config{index}.toml", _NATURAL)
        for directory in ("a", "b", "b/c")
        for index in range(5)
    ]
    reads = _count_config_reads(monkeypatch)

    result = CliRunner().invoke(app, [*map(str, targets), "--check"])

    assert result.exit_code == 1, result.stderr
    assert result.stderr == ""
    assert reads == {config.resolve(): 1, skipped.resolve(): 1}


def test_user_config_is_looked_up_and_read_once_per_invocation(
    tmp_path: Path, user_dirs: _UserDirs, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_dir = user_dirs.config_home / "toml-tidy"
    user_config = _write(user_dir / "toml-tidy.toml", _ALPHA_CONFIG)
    targets = [
        _write(tmp_path / directory / f"config{index}.toml", _NATURAL)
        for directory in "xy"
        for index in range(2)
    ]
    reads = _count_config_reads(monkeypatch)
    probes = _count_probes(monkeypatch, user_dir)

    result = CliRunner().invoke(app, [*map(str, targets), "--check"])

    assert result.exit_code == 1, result.stderr
    assert result.stderr == ""
    assert reads == {user_config: 1}
    # One lookup probes each name up to the first that exists.
    assert probes == {user_dir / ".toml-tidy.toml": 1, user_config: 1}


def test_config_read_error_is_reported_for_every_affected_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _write(tmp_path / "bad" / "toml-tidy.toml", "order =\n")
    affected = [
        _write(tmp_path / "bad" / name, "a = 1\n")
        for name in ("one.toml", "two.toml", "sub/three.toml")
    ]
    fixable = _write(tmp_path / "good" / "fixable.toml", "b = 1\na = 2\n")
    reads = _count_config_reads(monkeypatch)

    result = CliRunner().invoke(
        app, [*map(str, affected[:2]), str(fixable), str(affected[2]), "--in-place"]
    )

    assert result.exit_code == 2
    lines = result.stderr.splitlines()
    assert len(lines) == len(affected)
    assert all(line.startswith(f"{config}: ") for line in lines)
    assert "Traceback" not in result.output
    assert reads[config.resolve()] == 1
    assert fixable.read_text(encoding="utf-8") == "a = 2\nb = 1\n"


def test_config_probe_error_names_each_affected_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_dir = (tmp_path / "bad").resolve()
    affected = [_write(bad_dir / name, "a = 1\n") for name in ("one.toml", "two.toml")]
    fixable = _write(tmp_path / "good" / "fixable.toml", "b = 1\na = 2\n")
    probes = _count_probes(monkeypatch, bad_dir, deny="pyproject.toml")

    result = CliRunner().invoke(
        app, [str(affected[0]), str(fixable), str(affected[1]), "--in-place"]
    )

    assert result.exit_code == 2
    lines = result.stderr.splitlines()
    assert len(lines) == len(affected)
    for line, target in zip(lines, affected, strict=True):
        assert line.startswith(f"{target}: ")
        assert "Permission denied" in line
    assert "Traceback" not in result.output
    assert probes[bad_dir / "pyproject.toml"] == 1
    assert fixable.read_text(encoding="utf-8") == "a = 2\nb = 1\n"


def test_discovery_does_not_carry_over_between_invocations(tmp_path: Path) -> None:
    config = _write(tmp_path / "toml-tidy.toml", _ALPHA_CONFIG)
    path = _write(tmp_path / "config.toml", _NATURAL)
    runner = CliRunner()

    first = runner.invoke(app, [str(path)])
    _ = config.write_text('order = "natural"\n', encoding="utf-8")
    second = runner.invoke(app, [str(path)])

    assert (first.output, second.output) == (_ALPHA, _NATURAL)


def test_stdout_preserves_crlf_line_endings(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_bytes(b"b = 1\r\na = 2\r\n")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 0
    # Bytes-level assert: text-mode newline translation must not double the CR.
    assert result.stdout_bytes == b"a = 2\r\nb = 1\r\n"


@pytest.mark.parametrize(
    ("setting", "flag", "expected"),
    [
        ("false", "--grouped", "z = 1\n\na = 2\n"),
        ("true", None, "z = 1\n\na = 2\n"),
        ("true", "--no-grouped", "a = 2\nz = 1\n\n"),
    ],
)
def test_grouped_cli_flag_and_configuration(
    tmp_path: Path, setting: str, flag: str | None, expected: str
) -> None:
    config = tmp_path / "pyproject.toml"
    _ = config.write_text(f"[tool.toml-tidy]\ngrouped = {setting}\n", encoding="utf-8")
    options = ["--stdin", "--config", str(config)]
    if flag is not None:
        options.append(flag)

    result = CliRunner().invoke(app, options, input="z = 1\n\na = 2\n")

    assert result.exit_code == 0
    assert result.output == expected


@pytest.mark.parametrize(
    ("last_rule", "array"),
    [
        ("", '[ "item2", "item10" ]'),
        ('\n[[overrides]]\npath = "features.items"\n', '[ "item10", "item2" ]'),
    ],
)
def test_configured_array_sort_uses_override_path(
    tmp_path: Path, last_rule: str, array: str
) -> None:
    config = tmp_path / "toml-tidy.toml"
    _ = config.write_text(
        '[[overrides]]\npath = "features.*"\nsort-arrays = true\n' + last_rule,
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        app,
        ["--stdin", "--config", str(config), "--order", "version"],
        input='[features]\nitems = ["item10", "item2"]\n',
    )

    assert result.exit_code == 0
    assert result.stdout == f"[features]\nitems = {array}\n"


def test_configured_array_sort_rejects_invalid_setting(tmp_path: Path) -> None:
    config = tmp_path / "toml-tidy.toml"
    _ = config.write_text(
        '[[overrides]]\npath = "features.*"\nsort-arrays = "yes"\n', encoding="utf-8"
    )
    result = CliRunner().invoke(
        app, ["--stdin", "--config", str(config)], input="items = [2, 1]\n"
    )

    assert result.exit_code == 2
    assert "overrides[0].sort-arrays must be a boolean" in result.stderr


def test_blank_lines_flag_normalizes_blank_lines(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text("[y]\nq = 1\n\n\n[x]\np = 1\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--blank-lines"])

    assert result.exit_code == 0
    assert result.output == "[x]\np = 1\n\n[y]\nq = 1\n"


def test_config_blank_lines_is_read_from_pyproject(tmp_path: Path) -> None:
    _ = (tmp_path / "pyproject.toml").write_text(
        "[tool.toml-tidy]\nblank-lines = true\n", encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text("[y]\nq = 1\n\n\n[x]\np = 1\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 0
    assert result.output == "[x]\np = 1\n\n[y]\nq = 1\n"


def test_cli_no_blank_lines_flag_overrides_config(tmp_path: Path) -> None:
    _ = (tmp_path / "pyproject.toml").write_text(
        "[tool.toml-tidy]\nblank-lines = true\n", encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text("[y]\nq = 1\n\n\n[x]\np = 1\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--no-blank-lines"])

    assert result.exit_code == 0
    assert result.output == "[x]\np = 1\n[y]\nq = 1\n\n\n"


def test_check_reports_blank_line_changes(tmp_path: Path) -> None:
    _ = (tmp_path / "pyproject.toml").write_text(
        "[tool.toml-tidy]\nblank-lines = true\n", encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text("[x]\np = 1\n\n\n[y]\nq = 1\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--check"])

    assert result.exit_code == 1


def test_non_boolean_blank_lines_config_exits_with_error(tmp_path: Path) -> None:
    _ = (tmp_path / "pyproject.toml").write_text(
        '[tool.toml-tidy]\nblank-lines = "yes"\n', encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 2
    assert "blank-lines must be a boolean" in result.output


_WIDE_ARRAY = 'value = [ "aaaa", "bbbb", "cccc" ]\n'
_EXPANDED_ARRAY = 'value = [\n    "aaaa",\n    "bbbb",\n    "cccc",\n]\n'


def test_line_width_flag_expands_wide_array(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text(_WIDE_ARRAY, encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--line-width", "20"])

    assert result.exit_code == 0
    assert result.stdout == _EXPANDED_ARRAY


def test_line_width_defaults_to_leaving_arrays_alone(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text(_WIDE_ARRAY, encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 0
    assert result.stdout == _WIDE_ARRAY


def test_line_width_config_expands_wide_array(tmp_path: Path) -> None:
    _ = (tmp_path / "pyproject.toml").write_text(
        "[tool.toml-tidy]\nline-width = 20\n", encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text(_WIDE_ARRAY, encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 0
    assert result.stdout == _EXPANDED_ARRAY


def test_line_width_flag_overrides_config(tmp_path: Path) -> None:
    _ = (tmp_path / "pyproject.toml").write_text(
        "[tool.toml-tidy]\nline-width = 20\n", encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text(_WIDE_ARRAY, encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--line-width", "80"])

    assert result.exit_code == 0
    assert result.stdout == _WIDE_ARRAY


@pytest.mark.parametrize("value", ['"80"', "0", "-1", "true"])
def test_invalid_line_width_config_exits_with_error(tmp_path: Path, value: str) -> None:
    _ = (tmp_path / "pyproject.toml").write_text(
        f"[tool.toml-tidy]\nline-width = {value}\n", encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1\na = 2\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path)])

    assert result.exit_code == 2
    assert "line-width must be a positive integer" in result.output


def test_line_width_normalizes_separators_before_measuring(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    # 22 source columns, but 24 once the separators gain their spaces.
    _ = path.write_text("value = [ 1,2,3,4,5,6 ]\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(app, [str(path), "--line-width", "23"])

    assert result.exit_code == 0
    assert result.stdout.startswith("value = [\n")


def test_diff_prints_unified_diff_without_writing(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    original = b"b = 1\na = 2\n"
    _ = path.write_bytes(original)

    result = CliRunner().invoke(app, [str(path), "--diff"])

    assert result.exit_code == 1
    assert (
        result.stdout_bytes
        == (
            f"--- {path}\t\n+++ {path}\t\n@@ -1,2 +1,2 @@\n+a = 2\n b = 1\n-a = 2\n"
        ).encode()
    )
    assert path.read_bytes() == original


def test_diff_keeps_crlf_endings_on_content_lines(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    original = b"b = 1\r\na = 2\r\n"
    _ = path.write_bytes(original)

    result = CliRunner().invoke(app, [str(path), "--diff"])

    assert result.exit_code == 1
    assert (
        result.stdout_bytes
        == (
            f"--- {path}\t\n+++ {path}\t\n@@ -1,2 +1,2 @@\n"
            "+a = 2\r\n b = 1\r\n-a = 2\r\n"
        ).encode()
    )
    assert path.read_bytes() == original


def test_diff_marks_a_missing_final_newline(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    original = b"b = 1\na = 2"
    _ = path.write_bytes(original)

    result = CliRunner().invoke(app, [str(path), "--diff"])

    assert result.exit_code == 1
    assert (
        result.stdout_bytes
        == (
            f"--- {path}\t\n+++ {path}\t\n@@ -1,2 +1,2 @@\n"
            "+a = 2\n b = 1\n-a = 2\n\\ No newline at end of file\n"
        ).encode()
    )
    assert path.read_bytes() == original


def test_diff_marks_a_missing_final_newline_on_a_crlf_file(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    original = b"b = 1\r\na = 2"
    _ = path.write_bytes(original)

    result = CliRunner().invoke(app, [str(path), "--diff"])

    assert result.exit_code == 1
    assert (
        result.stdout_bytes
        == (
            f"--- {path}\t\n+++ {path}\t\n@@ -1,2 +1,2 @@\n"
            "+a = 2\r\n b = 1\r\n-a = 2\n\\ No newline at end of file\n"
        ).encode()
    )


def test_diff_marks_an_unterminated_context_line() -> None:
    # The sorter always ends a changed document with a newline, so only the
    # renderer itself can reach a final line both sides leave unterminated.
    rendered = toml_tidy.cli._render_diff(  # pyright: ignore[reportPrivateUsage]
        Path("config.toml"), "b = 1\na = 2", "c = 3\na = 2"
    )

    assert rendered == (
        b"--- config.toml\t\n+++ config.toml\t\n@@ -1,2 +1,2 @@\n"
        b"-b = 1\n+c = 3\n a = 2\n\\ No newline at end of file\n"
    )


def test_diff_ends_each_header_name_with_a_tab(tmp_path: Path) -> None:
    # patch reads a header name up to a TAB, or else only up to the first
    # space, so a name with a space must be terminated for patch to find it.
    path = tmp_path / "my dir" / "my config.toml"
    path.parent.mkdir()
    _ = path.write_bytes(b"b = 1\na = 2\n")

    result = CliRunner().invoke(app, [str(path), "--diff"])

    assert result.exit_code == 1
    assert result.stdout.startswith(f"--- {path}\t\n+++ {path}\t\n@@ ")


def test_diff_writes_an_undecodable_path_back_as_its_bytes() -> None:
    # A non-UTF-8 filename reaches Python surrogate-escaped; the headers must
    # carry the original bytes so patch finds the file, not raise on encode.
    rendered = toml_tidy.cli._render_diff(  # pyright: ignore[reportPrivateUsage]
        Path("\udcff.toml"), "b = 1\na = 2\n", "a = 2\nb = 1\n"
    )

    assert rendered.startswith(b"--- \xff.toml\t\n+++ \xff.toml\t\n")


def test_diff_reports_an_undecodable_path_end_to_end(tmp_path: Path) -> None:
    path = tmp_path / os.fsdecode(b"\xff.toml")
    try:
        _ = path.write_bytes(b"b = 1\na = 2\n")
    except (OSError, UnicodeEncodeError):
        pytest.skip("this filesystem refuses non-UTF-8 filenames")
    later = tmp_path / "later.toml"
    _ = later.write_bytes(b"d = 1\nc = 2\n")

    result = CliRunner().invoke(app, [str(path), str(later), "--diff"])

    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert result.stdout_bytes.startswith(
        b"--- " + os.fsencode(path) + b"\t\n+++ " + os.fsencode(path) + b"\t\n"
    )
    assert b"--- " + os.fsencode(later) + b"\t\n" in result.stdout_bytes


def test_diff_names_an_undecodable_path_through_the_header_guard(
    capsysbinary: pytest.CaptureFixture[bytes],
) -> None:
    # A surrogate-escaped byte is written back as its own byte, so the guard
    # must let it through. This
    # runs where the filesystem refuses non-UTF-8 names and the end-to-end
    # test above skips.
    status = toml_tidy.cli._print_diff(  # pyright: ignore[reportPrivateUsage]
        Path("\udcff.toml"), "b = 1\na = 2\n", "a = 2\nb = 1\n"
    )

    assert status == 1
    assert capsysbinary.readouterr().out.startswith(b"--- \xff.toml\t\n")


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("a\tb.toml", "a\\tb.toml"),
        ("a\nb.toml", "a\\nb.toml"),
        ("a\rb.toml", "a\\rb.toml"),
        ('"a.toml', '"a.toml'),
        ("config.toml ", "config.toml "),
        (" config.toml", " config.toml"),
        ("a\x0bb.toml", "a\\x0bb.toml"),
        ("config.toml\u2028", "config.toml\\u2028"),
        ("config.toml\xa0", "config.toml\xa0"),
    ],
)
def test_diff_refuses_a_path_patch_cannot_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, shown: str
) -> None:
    # A header name must come back from patch as exactly that name. patch
    # strips surrounding whitespace, ends a name at a TAB or line break, and
    # reads a leading double quote as C quoting, so it would patch another
    # file. Relative paths, because only a relative path can start with the
    # quote or a space.
    monkeypatch.chdir(tmp_path)
    path = Path(name)
    original = b"b = 1\na = 2\n"
    _ = path.write_bytes(original)
    later = Path("later.toml")
    _ = later.write_bytes(b"d = 1\nc = 2\n")

    result = CliRunner().invoke(app, [str(path), str(later), "--diff"])

    assert result.exit_code == 2
    assert result.stderr == (
        f"{shown}: --diff cannot name this path in a patch header: patch would "
        "not read it back as exactly this name (leading or trailing whitespace, "
        "a control character, or a leading double quote)\n"
    )
    assert result.stdout.startswith(f"--- {later}\t\n")
    assert str(path) not in result.stdout
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("a\nb.toml", "a\\nb.toml"),
        ("a\rb.toml", "a\\rb.toml"),
        ("a\tb.toml", "a\\tb.toml"),
        ("\x1b[31ma.toml", "\\x1b[31ma.toml"),
        ("a\x85b.toml", "a\\x85b.toml"),
        ("a\u2029b.toml", "a\\u2029b.toml"),
        ("a\u200db.toml", "a\u200db.toml"),
    ],
)
def test_parse_error_prints_a_control_character_escaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, shown: str
) -> None:
    # One error must stay one stderr line whatever the file name holds.
    monkeypatch.chdir(tmp_path)
    _ = Path(name).write_bytes(b"a = \n")

    result = CliRunner().invoke(app, [name])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{shown}: ")
    assert result.stderr.count("\n") == 1
    assert result.stderr.endswith("\n")
    assert "\x1b" not in result.stderr


def test_config_error_prints_a_control_character_escaped(tmp_path: Path) -> None:
    directory = tmp_path / "a\nb"
    directory.mkdir()
    _ = (directory / ".toml-tidy.toml").write_text("order = 1\n")
    _ = (directory / "x.toml").write_text("a = 1\n")

    result = CliRunner().invoke(app, [str(directory / "x.toml")])

    assert result.exit_code == 2
    assert result.stderr.count("\n") == 1
    assert "a\\nb" in result.stderr


def test_error_escapes_an_undecodable_filename_byte(
    capsysbinary: pytest.CaptureFixture[bytes],
) -> None:
    # A non-UTF-8 byte reaches Python surrogate-escaped. Called directly so it
    # runs where the filesystem refuses such a name.
    status = toml_tidy.cli._print_diff(  # pyright: ignore[reportPrivateUsage]
        Path("\udcff\n.toml"), "b = 1\na = 2\n", "a = 2\nb = 1\n"
    )

    assert status == 2
    err = capsysbinary.readouterr().err
    assert err.startswith(b"\\udcff\\n.toml: ")
    assert err.count(b"\n") == 1


def test_diff_keeps_an_inner_double_quote_in_the_header(tmp_path: Path) -> None:
    path = tmp_path / 'a"b.toml'
    _ = path.write_bytes(b"b = 1\na = 2\n")

    result = CliRunner().invoke(app, [str(path), "--diff"])

    assert result.exit_code == 1
    assert result.stdout.startswith(f"--- {path}\t\n+++ {path}\t\n@@ ")


@pytest.mark.parametrize("name", ["a\xa0b.toml", "a\u2028b.toml", "a\u200db.toml"])
def test_diff_keeps_an_inner_non_ascii_space_or_format_character(
    tmp_path: Path, name: str
) -> None:
    # Only surrounding whitespace and control characters change what patch
    # reads; inside the name these are ordinary bytes.
    path = tmp_path / name
    _ = path.write_bytes(b"b = 1\na = 2\n")

    result = CliRunner().invoke(app, [str(path), "--diff"])

    assert result.exit_code == 1
    assert result.stdout.startswith(f"--- {path}\t\n+++ {path}\t\n@@ ")


def test_diff_splits_lines_only_at_line_feeds(tmp_path: Path) -> None:
    # str.splitlines would also break at U+2028 and U+0085, which a TOML
    # comment may hold, and the hunk counts would no longer match the file.
    path = tmp_path / "config.toml"
    _ = path.write_text("b = 1 # x\u2028y\x85z\na = 2\n", encoding="utf-8")

    result = CliRunner().invoke(app, [str(path), "--diff"])

    assert result.exit_code == 1
    assert "@@ -1,2 +1,2 @@\n+a = 2\n b = 1 # x\u2028y\x85z\n-a = 2\n" in result.stdout


def test_diff_on_sorted_file_prints_nothing(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_bytes(b"a = 2\r\nb = 1\r\n")

    result = CliRunner().invoke(app, [str(path), "--diff"])

    assert result.exit_code == 0
    assert result.stdout_bytes == b""


def test_diff_multiple_paths_reports_errors_and_remaining_diffs(
    tmp_path: Path,
) -> None:
    broken = tmp_path / "broken.toml"
    _ = broken.write_text("key = [\n", encoding="utf-8")
    sorted_file = tmp_path / "sorted.toml"
    _ = sorted_file.write_text("a = 1\nb = 2\n", encoding="utf-8")
    unsorted_file = tmp_path / "unsorted.toml"
    _ = unsorted_file.write_text("d = 1\nc = 2\n", encoding="utf-8")

    result = CliRunner().invoke(
        app, [str(broken), str(sorted_file), str(unsorted_file), "--diff"]
    )

    assert result.exit_code == 2
    assert result.stderr.startswith(f"{broken}: ")
    assert result.stdout == (
        f"--- {unsorted_file}\t\n+++ {unsorted_file}\t\n"
        "@@ -1,2 +1,2 @@\n+c = 2\n d = 1\n-c = 2\n"
    )
    assert unsorted_file.read_text(encoding="utf-8") == "d = 1\nc = 2\n"


def test_diff_multiple_paths_exits_one_when_any_file_would_change(
    tmp_path: Path,
) -> None:
    sorted_file = tmp_path / "a.toml"
    _ = sorted_file.write_text("a = 1\nb = 2\n", encoding="utf-8")
    unsorted_file = tmp_path / "b.toml"
    _ = unsorted_file.write_text("d = 1\nc = 2\n", encoding="utf-8")

    result = CliRunner().invoke(app, [str(sorted_file), str(unsorted_file), "--diff"])

    assert result.exit_code == 1
    assert result.stdout.startswith(f"--- {unsorted_file}\t\n")


@pytest.mark.parametrize("other", ["--in-place", "--check"])
def test_diff_cannot_be_combined_with_another_mode(tmp_path: Path, other: str) -> None:
    path = tmp_path / "config.toml"
    original = b"b = 1\na = 2\n"
    _ = path.write_bytes(original)

    result = CliRunner().invoke(app, [str(path), "--diff", other])

    assert result.exit_code == 2
    assert "--diff cannot be used with --in-place or --check" in _ANSI_CODES.sub(
        "", result.stderr
    )
    assert path.read_bytes() == original


def test_in_place_with_check_keeps_its_own_message(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    _ = path.write_text("a = 1\n", encoding="utf-8")

    result = CliRunner().invoke(app, [str(path), "--in-place", "--check", "--diff"])

    assert result.exit_code == 2
    assert "--in-place and --check cannot be used together" in _ANSI_CODES.sub(
        "", result.stderr
    )
