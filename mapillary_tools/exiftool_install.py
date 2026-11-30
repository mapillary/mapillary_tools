# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

"""
Install ExifTool for mapillary_tools to read GPS with

`mapillary_tools install_exiftool` downloads the ExifTool release pinned here
into the user data folder. Nothing else downloads it: mapillary_tools runs
MAPILLARY_TOOLS_EXIFTOOL_PATH if it is set, otherwise the ExifTool installed
here if there is one, otherwise the exiftool on the PATH.

The release is installed as its author distributes it: the Perl distribution,
which runs with the Perl of the system, or on Windows the Windows executable.
Its SHA-256 checksum must match the one pinned here before anything in it runs.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import typing as T
import uuid
import zipfile
from pathlib import Path, PurePosixPath

import requests

from . import constants, exceptions, http


LOG = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Archive:
    filename: str
    url: str
    sha256: str


# A production release (https://exiftool.org/history.html), and the SHA-256
# checksums that its author published for it (checksums-13.55.txt, beside the
# files on https://sourceforge.net/projects/exiftool/files/)
EXIFTOOL_VERSION = "13.55"
ARCHIVES: dict[str, Archive] = {
    archive.filename: archive
    for archive in [
        # CPAN keeps every production release
        Archive(
            "Image-ExifTool-13.55.tar.gz",
            "https://cpan.metacpan.org/authors/id/E/EX/EXIFTOOL/Image-ExifTool-13.55.tar.gz",
            "5f4c81d34ad406538c2871ad72dbfceb5d9b412b2f16cbbeb4d712d270846667",
        ),
        # The Windows executables are only on SourceForge, which removes older
        # releases (13.50 is gone already): these URLs stop working some day,
        # and a newer release must be pinned then
        Archive(
            "exiftool-13.55_64.zip",
            "https://sourceforge.net/projects/exiftool/files/exiftool-13.55_64.zip/download",
            "9fadaf5221dcb07a5d018e21c8529e257917d2fad1fdfc8e64855c4fb73293df",
        ),
        Archive(
            "exiftool-13.55_32.zip",
            "https://sourceforge.net/projects/exiftool/files/exiftool-13.55_32.zip/download",
            "56daba51f108600dd330d992703ebe94acd77f808ef1c8adf30aee30720c70d5",
        ),
    ]
}

# (connect, read) in seconds
REQUEST_TIMEOUT = (10, 60)
# In seconds, how long the ExifTool installed may take to print its version
VERIFY_TIMEOUT = 120

# The folder of each ExifTool version installed, e.g. exiftool-13.55
_INSTALL_FOLDER_PATTERN = re.compile(r"^exiftool-\d+\.\d+$")
# Folders of installations being removed
_TRASH_FOLDER_PATTERN = re.compile(r"^\.trash-[0-9a-f]{32}$")
# Written into every folder that mapillary_tools installs ExifTool in. Only
# folders that have it are ever removed
MARKER_FILENAME = ".mapillary_tools_exiftool"


def _is_windows() -> bool:
    return sys.platform == "win32"


def install_folder() -> Path:
    """
    The folder where the pinned ExifTool version is installed
    """
    return Path(constants.EXIFTOOL_INSTALL_DIR).joinpath(f"exiftool-{EXIFTOOL_VERSION}")


def executable_path(folder: Path) -> Path:
    return folder.joinpath("exiftool.exe" if _is_windows() else "exiftool")


def _is_installed_by_mapillary_tools(folder: Path) -> bool:
    """
    Whether **folder** is a folder (not a link) that mapillary_tools installed
    ExifTool in
    """
    if folder.is_symlink() or not folder.is_dir():
        return False
    marker = folder.joinpath(MARKER_FILENAME)
    return marker.is_file() and not marker.is_symlink()


def installed_exiftool() -> Path | None:
    """
    The pinned ExifTool version, if install_exiftool installed it
    """
    folder = install_folder()
    executable = executable_path(folder)
    if _is_installed_by_mapillary_tools(folder) and executable.is_file():
        return executable
    return None


def find_exiftool() -> str:
    """
    The ExifTool to run, which is never downloaded here:

    1. MAPILLARY_TOOLS_EXIFTOOL_PATH, if it is set
    2. the ExifTool that install_exiftool installed
    3. the exiftool on the PATH
    """
    if constants.EXIFTOOL_PATH:
        return constants.EXIFTOOL_PATH

    executable = installed_exiftool()
    if executable is not None:
        return str(executable)

    return "exiftool"


def install_exiftool(force: bool = False) -> Path:
    """
    Install the pinned ExifTool version, unless it is installed already (with
    **force**, in any case), and return the executable.

    Raise MapillaryExiftoolInstallError if it fails.
    """
    folder = install_folder()

    if not force:
        executable = installed_exiftool()
        if executable is not None:
            LOG.info("ExifTool %s is installed already in %s", EXIFTOOL_VERSION, folder)
            return executable

    if not _is_windows() and shutil.which("perl") is None:
        raise exceptions.MapillaryExiftoolInstallError(
            "Perl is not found on the PATH, and ExifTool runs with Perl"
        )

    archive = ARCHIVES[archive_filename()]

    session = http.Session()
    # The debug logs would read the whole download
    session.disable_logging_response = True

    try:
        folder.parent.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix=".tmp-", dir=folder.parent))
        try:
            LOG.info("Installing ExifTool %s in %s", EXIFTOOL_VERSION, folder)
            archive_path = workdir.joinpath(archive.filename)
            _download(session, archive.url, archive_path, archive.sha256)
            staging = workdir.joinpath("exiftool")
            _extract(archive_path, staging)
            _verify(executable_path(staging), EXIFTOOL_VERSION)
            staging.joinpath(MARKER_FILENAME).write_text(
                f"ExifTool {EXIFTOOL_VERSION} installed by mapillary_tools\n"
            )
            _move_into_place(staging, folder, replace=force)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
    # Before OSError, which it derives from
    except requests.RequestException as ex:
        raise exceptions.MapillaryExiftoolInstallError(
            f"Failed to download ExifTool: {ex}"
        ) from ex
    except (OSError, tarfile.TarError, zipfile.BadZipFile) as ex:
        raise exceptions.MapillaryExiftoolInstallError(
            f"Failed to install ExifTool: {ex}"
        ) from ex

    _remove_other_installs(folder)

    return executable_path(folder)


def archive_filename() -> str:
    """
    The file of the pinned ExifTool release for this platform

    >>> archive_filename() in ARCHIVES
    True
    """
    if _is_windows():
        # AMD64 or ARM64, which runs x64 executables
        bits = 64 if platform.machine().endswith("64") else 32
        return f"exiftool-{EXIFTOOL_VERSION}_{bits}.zip"
    else:
        return f"Image-ExifTool-{EXIFTOOL_VERSION}.tar.gz"


def _download(session: requests.Session, url: str, path: Path, checksum: str) -> None:
    sha256 = hashlib.sha256()
    with session.get(url, timeout=REQUEST_TIMEOUT, stream=True) as resp:
        resp.raise_for_status()
        with path.open("wb") as fp:
            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                sha256.update(chunk)
                fp.write(chunk)

    if sha256.hexdigest() != checksum:
        raise exceptions.MapillaryExiftoolInstallError(
            f"The SHA-256 checksum of {path.name} is {sha256.hexdigest()}, but {checksum} was expected"
        )


def installed_relative_path(name: str) -> tuple[str, ...] | None:
    """
    Where the file **name** of a release archive is installed, relative to the
    install folder, or None if ExifTool does not run with it. The files are in
    a top folder, which is left out

    >>> installed_relative_path("Image-ExifTool-13.55/lib/Image/ExifTool.pm")
    ('lib', 'Image', 'ExifTool.pm')
    >>> installed_relative_path("Image-ExifTool-13.55/exiftool")
    ('exiftool',)
    >>> installed_relative_path("exiftool-13.55_64/exiftool(-k).exe")
    ('exiftool.exe',)
    >>> installed_relative_path("exiftool-13.55_64/exiftool_files/perl.exe")
    ('exiftool_files', 'perl.exe')
    >>> installed_relative_path("Image-ExifTool-13.55/html/index.html") is None
    True
    >>> installed_relative_path("exiftool-13.55_64/exiftool_files/../../evil.exe")
    Traceback (most recent call last):
    mapillary_tools.exceptions.MapillaryExiftoolInstallError: Unexpected file in the ExifTool release: 'exiftool-13.55_64/exiftool_files/../../evil.exe'
    """
    parts = PurePosixPath(name).parts
    relative = parts[1:]

    installed: tuple[str, ...]
    if relative in [("exiftool",), ("README",), ("README.txt",)]:
        installed = relative
    # The Windows executable runs as exiftool.exe on the command line
    elif relative == ("exiftool(-k).exe",):
        installed = ("exiftool.exe",)
    # The Perl modules, or the Perl that the Windows executable runs with
    elif 2 <= len(relative) and relative[0] in ["lib", "exiftool_files"]:
        installed = relative
    else:
        return None

    if any(part in ("/", "..") or "\\" in part or ":" in part for part in parts):
        raise exceptions.MapillaryExiftoolInstallError(
            f"Unexpected file in the ExifTool release: {name!r}"
        )

    return installed


def _extract(archive: Path, folder: Path) -> None:
    """
    Extract the files that ExifTool runs with from the release **archive** into
    **folder**
    """
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                relative = installed_relative_path(info.filename)
                if relative is not None:
                    with zf.open(info) as fp:
                        _write_file(folder.joinpath(*relative), fp)
    else:
        with tarfile.open(archive, "r:gz") as tf:
            for member in tf:
                # Neither links nor special files
                if not member.isfile():
                    continue
                relative = installed_relative_path(member.name)
                if relative is not None:
                    member_fp = tf.extractfile(member)
                    assert member_fp is not None, (
                        f"No content of the regular file {member.name}"
                    )
                    with member_fp:
                        _write_file(folder.joinpath(*relative), member_fp)

    executable = executable_path(folder)
    if not executable.is_file():
        raise exceptions.MapillaryExiftoolInstallError(
            f"No {executable.name} in {archive.name}"
        )
    if not _is_windows():
        executable.chmod(0o755)


def _write_file(path: Path, fp: T.IO[bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as output:
        shutil.copyfileobj(fp, output)


def _run_version(executable: Path) -> str:
    """
    The version that **executable** prints, as mapillary_tools runs it
    """
    try:
        process = subprocess.run(
            [str(executable), "-ver"],
            capture_output=True,
            text=True,
            timeout=VERIFY_TIMEOUT,
        )
    except subprocess.TimeoutExpired as ex:
        raise exceptions.MapillaryExiftoolInstallError(
            f"ExifTool did not print its version in {VERIFY_TIMEOUT} seconds"
        ) from ex

    if process.returncode != 0:
        raise exceptions.MapillaryExiftoolInstallError(
            f"ExifTool failed to print its version (exit code {process.returncode}): {process.stderr.strip()[-500:]}"
        )

    return process.stdout.strip()


def _verify(executable: Path, version: str) -> None:
    printed = _run_version(executable)
    if printed != version:
        raise exceptions.MapillaryExiftoolInstallError(
            f"ExifTool {version} printed version {printed[:100]!r}"
        )


def _move_into_place(staging: Path, folder: Path, replace: bool) -> None:
    if folder.is_symlink() or folder.exists():
        # Replaced if asked to, or if it has no ExifTool to run (e.g. removed
        # by an antivirus), but only if mapillary_tools installed it
        if replace or installed_exiftool() is None:
            if not _is_installed_by_mapillary_tools(folder):
                raise exceptions.MapillaryExiftoolInstallError(
                    f"{folder} exists, but mapillary_tools did not install ExifTool in it"
                )
            if not _remove_install(folder):
                LOG.warning("Failed to replace the ExifTool installed in %s", folder)

    try:
        os.rename(staging, folder)
    except OSError:
        # Installed meanwhile, by another process
        if installed_exiftool() is not None:
            return
        raise


def _remove_install(folder: Path) -> bool:
    """
    Remove the ExifTool installed in **folder**, unless it is running

    Moved away first, so that a folder half removed is never taken for an
    ExifTool installed: on Windows, a running ExifTool can be neither removed
    nor moved
    """
    trash = folder.with_name(f".trash-{uuid.uuid4().hex}")
    try:
        os.rename(folder, trash)
    except OSError as ex:
        LOG.debug("Failed to move %s to %s: %s", folder, trash, ex)
        return False
    _delete_install(trash)
    return True


def _delete_install(folder: Path) -> None:
    """
    Delete the folder that mapillary_tools installed ExifTool in, with its
    marker last, so that a folder that could be deleted only in part is still
    known to be one of them
    """
    marker = folder.joinpath(MARKER_FILENAME)
    try:
        children = list(folder.iterdir())
    except OSError as ex:
        LOG.debug("Failed to list %s: %s", folder, ex)
        return
    for child in children:
        if child == marker:
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            try:
                child.unlink()
            except OSError as ex:
                LOG.debug("Failed to delete %s: %s", child, ex)
    try:
        if list(folder.iterdir()) == [marker]:
            marker.unlink()
            folder.rmdir()
    except OSError as ex:
        LOG.debug("Failed to delete %s: %s", folder, ex)


def _remove_other_installs(folder: Path) -> None:
    """
    Remove the other ExifTool versions that mapillary_tools installed, and what
    is left of those that it failed to remove. Nothing else is removed
    """
    try:
        paths = list(folder.parent.iterdir())
    except OSError as ex:
        LOG.debug("Failed to list %s: %s", folder.parent, ex)
        return

    for path in paths:
        if path == folder or not _is_installed_by_mapillary_tools(path):
            continue
        if _TRASH_FOLDER_PATTERN.match(path.name):
            _delete_install(path)
        elif _INSTALL_FOLDER_PATTERN.match(path.name):
            if _remove_install(path):
                LOG.debug("Removed the ExifTool installed in %s", path)
