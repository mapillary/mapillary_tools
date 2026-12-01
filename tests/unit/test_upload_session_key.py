# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

"""
An upload is keyed by its content, to resume it where it stopped. A video with
its CAMM track is keyed without reading it whole: it is read once, to upload
it.
"""

from __future__ import annotations

import hashlib
import io
import shutil
import typing as T
from pathlib import Path

from mapillary_tools import fingerprint, geo, types, uploader
from mapillary_tools.camm import camm_builder, camm_parser
from mapillary_tools.mp4 import io_utils, simple_mp4_builder

from ..integration.fixtures import setup_upload  # noqa: F401

_VIDEO = (
    Path(__file__).resolve().parent.parent.joinpath("data", "gopro_data", "hero8.mp4")
)


class _CountingFile(io.BufferedReader):
    """A file that counts the bytes read from it"""

    bytes_read = 0

    def read(self, size: int | None = -1) -> bytes:
        data = super().read(size)
        self.bytes_read += len(data)
        return data


def _points(lat: float = 37.0) -> list[geo.Point]:
    return [
        geo.Point(time=t, lat=lat + t / 10_000, lon=-122.0, alt=None, angle=None)
        for t in range(5)
    ]


def _key(path: Path, points: T.Sequence[geo.Point] | None = None) -> tuple[str, int]:
    """The key of the upload of the video with the points, and the bytes read for it"""
    with _CountingFile(io.FileIO(path, "rb")) as fp:
        stream = simple_mp4_builder.transform_mp4(
            fp,
            camm_builder.camm_sample_generator2(
                camm_parser.CAMMInfo(mini_gps=list(points or _points()))
            ),
        )
        fp.bytes_read = 0
        return uploader._stream_key(stream), fp.bytes_read


def test_video_read_for_its_fingerprint_only():
    key, bytes_read = _key(_VIDEO)

    assert len(key) == 32
    assert _VIDEO.stat().st_size > 1_000_000
    assert bytes_read == 3 * fingerprint.BLOCK_SIZE


def test_same_video_same_key(tmp_path: Path):
    copy = tmp_path / "copy.mp4"
    shutil.copyfile(_VIDEO, copy)

    # Also under another name, as a resumed upload of a copied file
    assert _key(copy)[0] == _key(_VIDEO)[0]


def test_another_track_another_key():
    assert _key(_VIDEO, _points(lat=38.0))[0] != _key(_VIDEO)[0]


def test_another_fingerprint_another_key(tmp_path: Path):
    changed = tmp_path / "changed.mp4"
    data = bytearray(_VIDEO.read_bytes())
    # A byte of the samples in the middle block of the fingerprint, the same
    # size
    data[(len(data) - fingerprint.BLOCK_SIZE) // 2 + 100] ^= 0xFF
    changed.write_bytes(bytes(data))

    assert fingerprint.fingerprint_file(changed) != fingerprint.fingerprint_file(_VIDEO)
    assert _key(changed)[0] != _key(_VIDEO)[0]


def _slices_key(fp: T.BinaryIO, *slices: tuple[int, int]) -> str:
    return uploader._stream_key(
        io_utils.ChainedIO(
            [
                io.BytesIO(b"the same header"),
                *(io_utils.SlicedIO(fp, offset, size) for offset, size in slices),
            ]
        )
    )


def test_slices_keyed_by_where_they_are():
    # As the pieces of a video with a track that does not move, whose CAMM
    # samples are the same: only where their samples are tells them apart
    with _VIDEO.open("rb") as fp:
        key = _slices_key(fp, (1000, 500), (2000, 500))

        assert _slices_key(fp, (1000, 500), (2000, 500)) == key
        assert _slices_key(fp, (1000, 500), (3000, 500)) != key
        assert _slices_key(fp, (1000, 500), (2000, 600)) != key
        assert _slices_key(fp, (1000, 500)) != key


def test_other_streams_keyed_by_their_checksum():
    data = b"a zip file, or any upload that is not chained from slices of files"

    assert uploader._stream_key(io.BytesIO(data)) == hashlib.md5(data).hexdigest()


def test_video_uploaded_under_its_key(setup_upload):
    metadata = types.VideoMetadata(_VIDEO, types.FileType.VIDEO, points=_points())
    mly_uploader = uploader.Uploader(
        uploader.UploadOptions(
            {"user_upload_token": "YOUR_USER_ACCESS_TOKEN"}, dry_run=True
        )
    )

    ((_, result),) = uploader.VideoUploader.upload_videos(mly_uploader, [metadata])

    assert result.error is None
    with uploader.VideoUploader.build_camm_stream(metadata) as camm_fp:
        key = uploader._stream_key(camm_fp)
        camm_fp.seek(0)
        expected = camm_fp.read()
    uploaded = Path(setup_upload) / f"mly_tools_{key}.mp4"
    assert uploaded.read_bytes() == expected
