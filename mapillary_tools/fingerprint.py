# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

"""
Fingerprints identify files in the upload history without reading them whole,
and key interrupted video uploads (see uploader._stream_key()).

A fingerprint is a BLAKE2b hash of the file size and of three blocks of the
file: at the start, in the middle and at the end. A file no larger than the
three blocks is hashed whole. Every block of a compressed image or video
differs from one capture to another, and an MP4 index sits at one end of the
file, so two different captures of the same size do not share a fingerprint
in practice. Computing one takes three small reads, whatever the file size.

Two files of the same size that differ only outside the three blocks have
the same fingerprint: one is taken as the other in the upload history.
"""

from __future__ import annotations

import hashlib
import io
import typing as T
from pathlib import Path

BLOCK_SIZE = 64 * 1024

# Hashed along, so that no other hash of the same bytes is taken for a
# fingerprint, and a new way to fingerprint can be told apart
_PERSONALIZATION = b"mly-fingerprint1"

FINGERPRINT_LENGTH = 32


def fingerprint_file(path: Path) -> str:
    """Return the fingerprint of the file, as 32 hexadecimal digits"""
    with path.open("rb") as fp:
        return fingerprint_fp(fp)


def fingerprint_fp(fp: T.BinaryIO) -> str:
    """
    Return the fingerprint of the content of a seekable binary stream, such
    as an open file, as 32 hexadecimal digits
    """
    hasher = hashlib.blake2b(digest_size=16, person=_PERSONALIZATION)
    size = fp.seek(0, io.SEEK_END)
    hasher.update(size.to_bytes(8, "little"))
    if size <= 3 * BLOCK_SIZE:
        fp.seek(0)
        hasher.update(fp.read())
    else:
        for offset in (0, (size - BLOCK_SIZE) // 2, size - BLOCK_SIZE):
            fp.seek(offset)
            hasher.update(fp.read(BLOCK_SIZE))
    return hasher.hexdigest()


def combine_fingerprints(fingerprints: T.Iterable[str]) -> str:
    """Return a fingerprint for files taken together, in this order"""
    hasher = hashlib.blake2b(digest_size=16, person=_PERSONALIZATION)
    for fingerprint in fingerprints:
        hasher.update(fingerprint.encode("ascii"))
    return hasher.hexdigest()


def part_fingerprint(file_fingerprint: str, part: str) -> str:
    """
    Return a fingerprint for a part of a file, such as a piece of a video
    uploaded on its own, named by **part**
    """
    hasher = hashlib.blake2b(digest_size=16, person=_PERSONALIZATION)
    hasher.update(file_fingerprint.encode("ascii"))
    hasher.update(b"\0")
    hasher.update(part.encode("utf-8"))
    return hasher.hexdigest()


_LOWERCASE_HEXDIGITS = frozenset("0123456789abcdef")


def is_fingerprint(value: T.Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == FINGERPRINT_LENGTH
        and set(value) <= _LOWERCASE_HEXDIGITS
    )
