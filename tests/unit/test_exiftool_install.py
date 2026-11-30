# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

"""
The install_exiftool command installs the ExifTool release pinned in
exiftool_install.py. Nothing else downloads it
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
import requests
from mapillary_tools import constants, exceptions, exiftool_install, types
from mapillary_tools.commands import install_exiftool as install_exiftool_command
from mapillary_tools.geotag import (
    geotag_images_from_exiftool,
    geotag_videos_from_exiftool,
)


VERSION = exiftool_install.EXIFTOOL_VERSION
MARKER = exiftool_install.MARKER_FILENAME

# Before the tests replace them
_RUN_VERSION = exiftool_install._run_version
_WHICH = shutil.which


def _perl_distribution(
    files: dict[str, bytes] | None = None,
    links: dict[str, tuple[bytes, str]] | None = None,
) -> bytes:
    if files is None:
        files = {
            "exiftool": f'#!/usr/bin/env perl\nprint "{VERSION}\\n";\n'.encode(),
            "lib/Image/ExifTool.pm": b"1;\n",
            "README": b"ExifTool\n",
            "html/index.html": b"<html></html>\n",
            "t/ExifTool.t": b"\n",
        }
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, content in files.items():
            info = tarfile.TarInfo(f"Image-ExifTool-{VERSION}/{name}")
            info.size = len(content)
            info.mode = 0o755 if name == "exiftool" else 0o644
            tf.addfile(info, io.BytesIO(content))
        for name, (link_type, link_name) in (links or {}).items():
            info = tarfile.TarInfo(f"Image-ExifTool-{VERSION}/{name}")
            info.type = link_type
            info.linkname = link_name
            tf.addfile(info)
    return buf.getvalue()


def _windows_executable(bits: int) -> bytes:
    top = f"exiftool-{VERSION}_{bits}"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo(f"{top}/"), b"")
        zf.writestr(f"{top}/exiftool(-k).exe", b"MZ exiftool")
        zf.writestr(f"{top}/exiftool_files/perl.exe", b"MZ perl")
        zf.writestr(f"{top}/exiftool_files/lib/Image/ExifTool.pm", b"1;\n")
        zf.writestr(f"{top}/README.txt", b"ExifTool\n")
    return buf.getvalue()


class _Response:
    def __init__(self, url: str, content: bytes | None):
        self.url = url
        self.content = content

    def raise_for_status(self) -> None:
        if self.content is None:
            raise requests.HTTPError(f"404 Client Error: Not Found for url: {self.url}")

    def iter_content(self, chunk_size: int = 1):
        assert self.content is not None
        for offset in range(0, len(self.content), chunk_size):
            yield self.content[offset : offset + chunk_size]

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args) -> None:
        pass


class _Server:
    """
    Stands in for the hosts of the pinned archives, and records what the
    installed ExifTool is run with
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch):
        self.monkeypatch = monkeypatch
        self.requests: list[str] = []
        self.content: dict[str, bytes] = {}
        # The executables run to print their version, which must all have
        # passed the checksum check
        self.runs: list[Path] = []
        self.printed_version = VERSION
        self.set_file(f"Image-ExifTool-{VERSION}.tar.gz", _perl_distribution())
        self.set_file(f"exiftool-{VERSION}_64.zip", _windows_executable(64))
        self.set_file(f"exiftool-{VERSION}_32.zip", _windows_executable(32))

    def set_file(self, filename: str, content: bytes, pin: bool = True) -> None:
        """
        Serve **content** at the pinned URL of **filename**, and pin its
        checksum unless **pin** is False
        """
        archive = exiftool_install.ARCHIVES[filename]
        self.content[archive.url] = content
        if pin:
            self.monkeypatch.setitem(
                exiftool_install.ARCHIVES,
                filename,
                exiftool_install.Archive(
                    filename, archive.url, hashlib.sha256(content).hexdigest()
                ),
            )

    def get(self, url: str, **kwargs) -> _Response:
        self.requests.append(url)
        return _Response(url, self.content.get(url))

    def run_version(self, executable: Path) -> str:
        self.runs.append(executable)
        return self.printed_version


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    server = _Server(monkeypatch)
    monkeypatch.setattr(exiftool_install.http, "Session", lambda: server)
    monkeypatch.setattr(constants, "EXIFTOOL_INSTALL_DIR", str(tmp_path / "exiftool"))
    monkeypatch.setattr(constants, "EXIFTOOL_PATH", None)
    monkeypatch.setattr(exiftool_install, "_is_windows", lambda: False)
    monkeypatch.setattr(exiftool_install.shutil, "which", {"perl": "perl"}.get)
    monkeypatch.setattr(exiftool_install, "_run_version", server.run_version)
    yield server


def _install_dir() -> Path:
    return Path(constants.EXIFTOOL_INSTALL_DIR)


def _install_folder() -> Path:
    return _install_dir() / f"exiftool-{VERSION}"


def _files(folder: Path) -> list[str]:
    return sorted(
        p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()
    )


def _url(filename: str) -> str:
    return exiftool_install.ARCHIVES[filename].url


def test_pinned_release():
    # A production release, with the files of each platform and their checksums
    assert re.match(r"^\d+\.\d+$", VERSION)
    assert sorted(exiftool_install.ARCHIVES) == sorted(
        [
            f"Image-ExifTool-{VERSION}.tar.gz",
            f"exiftool-{VERSION}_64.zip",
            f"exiftool-{VERSION}_32.zip",
        ]
    )
    for filename, archive in exiftool_install.ARCHIVES.items():
        assert archive.filename == filename
        assert archive.url.startswith("https://")
        assert filename in archive.url
        assert re.match(r"^[0-9a-f]{64}$", archive.sha256)


def test_install_perl_distribution(server: _Server):
    executable = exiftool_install.install_exiftool()

    assert executable == _install_folder() / "exiftool"
    # Only what ExifTool runs with, without the docs and the tests
    assert _files(_install_folder()) == [
        MARKER,
        "README",
        "exiftool",
        "lib/Image/ExifTool.pm",
    ]
    if sys.platform != "win32":
        assert os.access(executable, os.X_OK)
    assert server.requests == [_url(f"Image-ExifTool-{VERSION}.tar.gz")]
    # Run once, before it was moved into place
    assert len(server.runs) == 1
    assert server.runs[0].parent != _install_folder()
    # No download or temporary folder left
    assert [p.name for p in _install_dir().iterdir()] == [_install_folder().name]


@pytest.mark.parametrize("machine, bits", [("AMD64", 64), ("ARM64", 64), ("x86", 32)])
def test_install_windows_executable(
    server: _Server, monkeypatch: pytest.MonkeyPatch, machine: str, bits: int
):
    monkeypatch.setattr(exiftool_install, "_is_windows", lambda: True)
    monkeypatch.setattr(exiftool_install.platform, "machine", lambda: machine)
    # Perl comes with the Windows executable
    monkeypatch.setattr(exiftool_install.shutil, "which", lambda _: None)

    executable = exiftool_install.install_exiftool()

    # exiftool(-k).exe runs as exiftool.exe on the command line
    assert executable == _install_folder() / "exiftool.exe"
    assert _files(_install_folder()) == [
        MARKER,
        "README.txt",
        "exiftool.exe",
        "exiftool_files/lib/Image/ExifTool.pm",
        "exiftool_files/perl.exe",
    ]
    assert server.requests == [_url(f"exiftool-{VERSION}_{bits}.zip")]


def test_install_once(server: _Server):
    executable = exiftool_install.install_exiftool()
    server.requests.clear()

    assert exiftool_install.install_exiftool() == executable
    assert server.requests == []


def test_force_installs_again(server: _Server):
    executable = exiftool_install.install_exiftool()
    executable.write_text("changed")
    server.requests.clear()

    assert exiftool_install.install_exiftool(force=True) == executable
    assert server.requests == [_url(f"Image-ExifTool-{VERSION}.tar.gz")]
    assert VERSION in executable.read_text()
    assert [p.name for p in _install_dir().iterdir()] == [_install_folder().name]


def _make_install(folder: Path, executable: bool = True) -> None:
    (folder / "lib").mkdir(parents=True)
    (folder / "lib" / "a.pm").write_text("1;")
    if executable:
        (folder / "exiftool").write_text("old")
    (folder / MARKER).write_text("")


def test_remove_other_versions_installed(server: _Server):
    _make_install(_install_dir() / "exiftool-13.40")
    # What is left of a folder that it failed to remove
    _make_install(_install_dir() / f".trash-{'0' * 32}", executable=False)

    exiftool_install.install_exiftool()

    assert [p.name for p in _install_dir().iterdir()] == [_install_folder().name]


@pytest.mark.parametrize("force", [False, True])
def test_never_remove_what_it_did_not_install(
    server: _Server, tmp_path: Path, force: bool
):
    # Folders of other programs, or of the user, even with the names of those
    # that mapillary_tools installs ExifTool in
    foreign = {
        "mapillary_tools-0.14.0/setup.py": "setup()",
        ".trash-photos/a.jpg": "photo",
        f".trash-{'1' * 32}/b.jpg": "photo",
        "exiftool-13.40/exiftool": "the user's",
        "notes.txt": "notes",
    }
    for name, content in foreign.items():
        path = _install_dir() / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    # Links to a folder that mapillary_tools did install ExifTool in
    target = tmp_path / "target"
    _make_install(target)
    links = [_install_dir() / "exiftool-13.41", _install_dir() / f".trash-{'2' * 32}"]
    try:
        for link in links:
            os.symlink(target, link, target_is_directory=True)
    except OSError:
        # Windows without the privilege to create symbolic links
        for link in links:
            if link.is_symlink():
                link.unlink()
        links = []
    before = sorted(p.name for p in _install_dir().iterdir())

    exiftool_install.install_exiftool()
    exiftool_install.install_exiftool(force=force)

    assert sorted(p.name for p in _install_dir().iterdir()) == sorted(
        before + [_install_folder().name]
    )
    for name, content in foreign.items():
        assert (_install_dir() / name).read_text() == content
    for link in links:
        assert link.is_symlink()
    assert _files(target) == [MARKER, "exiftool", "lib/a.pm"]


def test_replace_install_without_executable(server: _Server):
    # e.g. an antivirus removed the executable
    _make_install(_install_folder(), executable=False)
    assert exiftool_install.find_exiftool() == "exiftool"

    executable = exiftool_install.install_exiftool()

    assert VERSION in executable.read_text()
    assert _files(_install_folder()) == [
        MARKER,
        "README",
        "exiftool",
        "lib/Image/ExifTool.pm",
    ]
    assert [p.name for p in _install_dir().iterdir()] == [_install_folder().name]


def test_never_replace_folder_it_did_not_install(server: _Server):
    (_install_folder() / "lib").mkdir(parents=True)
    (_install_folder() / "lib" / "mine.pm").write_text("1;")

    with pytest.raises(exceptions.MapillaryExiftoolInstallError, match="did not"):
        exiftool_install.install_exiftool()
    assert _files(_install_folder()) == ["lib/mine.pm"]
    assert [p.name for p in _install_dir().iterdir()] == [_install_folder().name]


def _assert_nothing_installed() -> None:
    assert exiftool_install.installed_exiftool() is None
    if _install_dir().exists():
        assert list(_install_dir().iterdir()) == []


def test_checksum_mismatch(server: _Server):
    # Served instead of the archive whose checksum is pinned
    server.set_file(
        f"Image-ExifTool-{VERSION}.tar.gz",
        _perl_distribution({"exiftool": b"print 'evil'", "lib/a.pm": b""}),
        pin=False,
    )

    with pytest.raises(exceptions.MapillaryExiftoolInstallError, match="checksum"):
        exiftool_install.install_exiftool()
    # Nothing that it downloaded was run
    assert server.runs == []
    _assert_nothing_installed()


def test_download_fails(server: _Server):
    server.content.clear()

    with pytest.raises(exceptions.MapillaryExiftoolInstallError, match="download"):
        exiftool_install.install_exiftool()
    assert server.runs == []
    _assert_nothing_installed()


def test_installed_exiftool_fails_to_run(
    server: _Server, monkeypatch: pytest.MonkeyPatch
):
    def _fail(executable: Path) -> str:
        raise exceptions.MapillaryExiftoolInstallError("Can't locate Image/ExifTool.pm")

    monkeypatch.setattr(exiftool_install, "_run_version", _fail)

    with pytest.raises(exceptions.MapillaryExiftoolInstallError):
        exiftool_install.install_exiftool()
    _assert_nothing_installed()


def test_installed_exiftool_prints_another_version(server: _Server):
    server.printed_version = "12.40"

    with pytest.raises(exceptions.MapillaryExiftoolInstallError, match="12.40"):
        exiftool_install.install_exiftool()
    _assert_nothing_installed()


def test_file_outside_of_the_install_folder(server: _Server, tmp_path: Path):
    server.set_file(
        f"Image-ExifTool-{VERSION}.tar.gz",
        _perl_distribution(
            {"exiftool": b"", "lib/../../../evil": b"", "lib/a.pm": b""}
        ),
    )

    with pytest.raises(exceptions.MapillaryExiftoolInstallError, match="Unexpected"):
        exiftool_install.install_exiftool()
    assert not list(tmp_path.rglob("evil"))
    assert server.runs == []
    _assert_nothing_installed()


def test_links_in_release_skipped(server: _Server):
    server.set_file(
        f"Image-ExifTool-{VERSION}.tar.gz",
        _perl_distribution(
            links={
                "lib/symlink.pm": (tarfile.SYMTYPE, "/etc/passwd"),
                "lib/hardlink.pm": (
                    tarfile.LNKTYPE,
                    f"Image-ExifTool-{VERSION}/exiftool",
                ),
            }
        ),
    )

    exiftool_install.install_exiftool()

    assert _files(_install_folder()) == [
        MARKER,
        "README",
        "exiftool",
        "lib/Image/ExifTool.pm",
    ]


def test_no_executable_in_release(server: _Server):
    server.set_file(
        f"Image-ExifTool-{VERSION}.tar.gz",
        _perl_distribution({"lib/Image/ExifTool.pm": b"1;\n"}),
    )

    with pytest.raises(exceptions.MapillaryExiftoolInstallError, match="No exiftool"):
        exiftool_install.install_exiftool()
    _assert_nothing_installed()


def test_no_perl(server: _Server, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(exiftool_install.shutil, "which", lambda _: None)

    with pytest.raises(exceptions.MapillaryExiftoolInstallError, match="Perl"):
        exiftool_install.install_exiftool()
    assert server.requests == []


def test_find_never_installs(server: _Server):
    assert exiftool_install.find_exiftool() == "exiftool"
    assert server.requests == []
    assert not _install_dir().exists()


def test_find_installed(server: _Server):
    executable = exiftool_install.install_exiftool()

    assert exiftool_install.find_exiftool() == str(executable)


def test_find_ignores_folder_it_did_not_install(server: _Server):
    _install_folder().mkdir(parents=True)
    (_install_folder() / "exiftool").write_text("")

    assert exiftool_install.find_exiftool() == "exiftool"


def test_find_exiftool_path_set(server: _Server, monkeypatch: pytest.MonkeyPatch):
    exiftool_install.install_exiftool()
    monkeypatch.setattr(constants, "EXIFTOOL_PATH", "/opt/exiftool")

    assert exiftool_install.find_exiftool() == "/opt/exiftool"


def test_find_exiftool_path_empty(server: _Server, monkeypatch: pytest.MonkeyPatch):
    executable = exiftool_install.install_exiftool()
    monkeypatch.setattr(constants, "EXIFTOOL_PATH", "")

    assert exiftool_install.find_exiftool() == str(executable)


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("perl") is None,
    reason="runs the Perl distribution",
)
def test_install_runs_perl_distribution(
    server: _Server, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(exiftool_install, "_run_version", _RUN_VERSION)
    monkeypatch.setattr(exiftool_install.shutil, "which", _WHICH)

    executable = exiftool_install.install_exiftool()

    assert exiftool_install._run_version(executable) == VERSION


def test_install_exiftool_command(server: _Server, capsys: pytest.CaptureFixture[str]):
    install_exiftool_command.Command().run({"force": False})

    assert capsys.readouterr().out == f"{_install_folder() / 'exiftool'}\n"


def test_install_exiftool_command_warns_path_set(
    server: _Server,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    monkeypatch.setattr(constants, "EXIFTOOL_PATH", "/opt/exiftool")

    with caplog.at_level(logging.WARNING):
        install_exiftool_command.Command().run({"force": False})
    assert "MAPILLARY_TOOLS_EXIFTOOL_PATH is set" in caplog.text


class _ExiftoolNotFound:
    def __init__(self, exiftool_executable: str = "exiftool", **kwargs):
        self.exiftool_executable = exiftool_executable
        _ExiftoolNotFound.executables.append(exiftool_executable)

    executables: list[str] = []

    def _build_args_read_stdin(self) -> list[str]:
        return [self.exiftool_executable]

    def extract_xml(self, paths) -> str:
        raise FileNotFoundError(self.exiftool_executable)


@pytest.mark.parametrize(
    "module", [geotag_images_from_exiftool, geotag_videos_from_exiftool]
)
def test_geotag_runs_exiftool_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, module
):
    monkeypatch.setattr(
        exiftool_install, "find_exiftool", lambda: "/installed/exiftool"
    )
    monkeypatch.setattr(module, "ExiftoolRunner", _ExiftoolNotFound)
    _ExiftoolNotFound.executables = []
    path = tmp_path / "file.mp4"
    path.write_bytes(b"")

    if module is geotag_images_from_exiftool:
        results = module.GeotagImagesFromExifToolRunner()._generate_image_extractors(
            [path]
        )
    else:
        results = module.GeotagVideosFromExifToolRunner()._generate_video_extractors(
            [path]
        )

    assert _ExiftoolNotFound.executables == ["/installed/exiftool"]
    assert len(results) == 1
    assert isinstance(results[0], types.ErrorMetadata)
    assert isinstance(results[0].error, exceptions.MapillaryExiftoolNotFoundError)
