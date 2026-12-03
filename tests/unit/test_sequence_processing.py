# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

from __future__ import annotations

import itertools
import typing as T
from pathlib import Path

import py.path
import pytest
from mapillary_tools import (
    exceptions,
    geo,
    process_geotag_properties as pgp,
    process_sequence_properties as psp,
    types,
)
from mapillary_tools.mp4 import construct_mp4_parser as cparser
from mapillary_tools.serializer import description


def _make_image_metadata(
    filename: Path,
    lng: float,
    lat: float,
    time: float,
    angle: float | None = None,
    filesize: int = 0,
    **kwargs,
) -> types.ImageMetadata:
    return types.ImageMetadata(
        filename=filename.resolve(),
        filesize=filesize,
        lon=lng,
        lat=lat,
        time=time,
        alt=None,
        angle=angle,
        **kwargs,
    )


def test_find_sequences_by_folder(tmpdir: py.path.local):
    curdir = tmpdir.mkdir("hello1").mkdir("world2")
    sequence: T.List[types.MetadataOrError] = [
        types.ErrorMetadata(
            filename=Path("error.jpg"),
            filetype=types.FileType.IMAGE,
            error=Exception("an error"),
        ),
        # s1
        _make_image_metadata(
            Path(curdir) / Path("hello/foo.jpg"), 1.00001, 1.00001, 2, 11
        ),
        _make_image_metadata(
            Path(curdir) / Path("./hello/bar.jpg"),
            1.00002,
            1.00002,
            8,
            22,
        ),
        _make_image_metadata(
            Path(curdir) / Path("hello/a.jpg"), 1.00002, 1.00002, 9, 33
        ),
        # s2
        _make_image_metadata(Path(curdir) / Path("hello.jpg"), 1.00002, 1.00002, 2, 11),
        _make_image_metadata(Path(curdir) / Path("./foo.jpg"), 1.00001, 1.00001, 3, 22),
        _make_image_metadata(Path(curdir) / Path("a.jpg"), 1.00001, 1.00001, 1, 33),
        # s3
        _make_image_metadata(
            Path(curdir) / Path("./../foo.jpg"), 1.00001, 1.00001, 19, 11
        ),
        _make_image_metadata(
            Path(curdir) / Path("../bar.jpg"), 1.00002, 1.00002, 28, 22
        ),
    ]
    metadatas = psp.process_sequence_properties(
        sequence,
        cutoff_distance=1000000,
        cutoff_time=10000,
        interpolate_directions=False,
        duplicate_distance=0,
        duplicate_angle=0,
    )
    assert len(metadatas) == len(sequence)
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]

    actual_metadata: T.Dict[str, T.List[types.ImageMetadata]] = {}
    for d in image_metadatas:
        actual_metadata.setdefault(d.MAPSequenceUUID or "", []).append(d)

    for s in actual_metadata.values():
        for c, n in geo.pairwise(s):
            assert c.time <= n.time

    actual_sequences = sorted(
        list(actual_metadata.values()), key=lambda s: str(s[0].filename)
    )
    assert 3 == len(actual_sequences)

    assert [
        (Path(curdir) / Path("../foo.jpg")).resolve(),
        (Path(curdir) / Path("../bar.jpg")).resolve(),
    ] == [d.filename for d in actual_sequences[0]]
    assert [
        Path(curdir) / Path("a.jpg"),
        Path(curdir) / Path("hello.jpg"),
        Path(curdir) / Path("foo.jpg"),
    ] == [d.filename for d in actual_sequences[1]]
    assert [
        Path(curdir) / Path("hello/foo.jpg"),
        Path(curdir) / Path("hello/bar.jpg"),
        Path(curdir) / Path("hello/a.jpg"),
    ] == [d.filename for d in actual_sequences[2]]


def test_find_sequences_by_camera(tmpdir: py.path.local):
    curdir = tmpdir.mkdir("hello1").mkdir("world2")
    sequence: T.List[types.MetadataOrError] = [
        # s1
        _make_image_metadata(
            Path(curdir) / Path("hello.jpg"),
            1.00002,
            1.00002,
            2,
            11,
            MAPDeviceMake="foo",
            MAPDeviceModel="bar",
            width=1,
            height=1,
        ),
        _make_image_metadata(
            Path(curdir) / Path("foo.jpg"),
            1.00001,
            1.00001,
            3,
            22,
            MAPDeviceMake="foo",
            MAPDeviceModel="bar",
            width=1,
            height=1,
        ),
        # s2
        _make_image_metadata(
            Path(curdir) / Path("a.jpg"),
            1.00002,
            1.00002,
            1,
            33,
            MAPDeviceMake="foo",
            MAPDeviceModel="bar2",
            width=1,
            height=1,
        ),
        # s3
        _make_image_metadata(
            Path(curdir) / Path("b.jpg"),
            1.00001,
            1.00001,
            1,
            33,
            MAPDeviceMake="foo",
            MAPDeviceModel="bar2",
            width=1,
            height=2,
        ),
    ]
    metadatas = psp.process_sequence_properties(
        sequence,
    )
    uuids = set(
        d.MAPSequenceUUID for d in metadatas if isinstance(d, types.ImageMetadata)
    )
    assert len(uuids) == 3


def test_find_sequences_by_camera_uuid(tmpdir: py.path.local):
    """Test that images are grouped by MAPCameraUUID when available."""
    curdir = tmpdir.mkdir("camera_uuid_test")
    sequence: T.List[types.MetadataOrError] = [
        # s1 - camera with UUID "CAMERA_A"
        _make_image_metadata(
            Path(curdir) / Path("img1.jpg"),
            1.00001,
            1.00001,
            1,
            11,
            MAPDeviceMake="Canon",
            MAPDeviceModel="EOS R5",
            MAPCameraUUID="CAMERA_A_SERIAL",
            width=1920,
            height=1080,
        ),
        _make_image_metadata(
            Path(curdir) / Path("img2.jpg"),
            1.00002,
            1.00002,
            2,
            22,
            MAPDeviceMake="Canon",
            MAPDeviceModel="EOS R5",
            MAPCameraUUID="CAMERA_A_SERIAL",
            width=1920,
            height=1080,
        ),
        # s2 - different camera with UUID "CAMERA_B" but same make/model
        _make_image_metadata(
            Path(curdir) / Path("img3.jpg"),
            1.00003,
            1.00003,
            3,
            33,
            MAPDeviceMake="Canon",
            MAPDeviceModel="EOS R5",
            MAPCameraUUID="CAMERA_B_SERIAL",
            width=1920,
            height=1080,
        ),
        _make_image_metadata(
            Path(curdir) / Path("img4.jpg"),
            1.00004,
            1.00004,
            4,
            44,
            MAPDeviceMake="Canon",
            MAPDeviceModel="EOS R5",
            MAPCameraUUID="CAMERA_B_SERIAL",
            width=1920,
            height=1080,
        ),
        # s3 - camera without UUID (should be grouped separately from cameras with UUIDs)
        _make_image_metadata(
            Path(curdir) / Path("img5.jpg"),
            1.00005,
            1.00005,
            5,
            55,
            MAPDeviceMake="Canon",
            MAPDeviceModel="EOS R5",
            MAPCameraUUID=None,
            width=1920,
            height=1080,
        ),
    ]
    metadatas = psp.process_sequence_properties(
        sequence,
        cutoff_distance=1000000,
        cutoff_time=10000,
        interpolate_directions=False,
        duplicate_distance=0,
        duplicate_angle=0,
    )
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]

    # Group by sequence UUID to verify the sequences
    sequences_by_uuid: T.Dict[str, T.List[types.ImageMetadata]] = {}
    for d in image_metadatas:
        sequences_by_uuid.setdefault(d.MAPSequenceUUID or "", []).append(d)

    # Should have 3 sequences: CAMERA_A, CAMERA_B, and None
    assert len(sequences_by_uuid) == 3

    # Verify each sequence has images from only one camera
    for seq in sequences_by_uuid.values():
        camera_uuids = set(img.MAPCameraUUID for img in seq)
        assert len(camera_uuids) == 1, (
            f"Sequence contains images from multiple cameras: {camera_uuids}"
        )


def test_sequences_sorted(tmpdir: py.path.local):
    curdir = tmpdir.mkdir("hello1").mkdir("world2")
    sequence: T.List[types.ImageMetadata] = [
        # s1
        _make_image_metadata(Path(curdir) / Path("./c.jpg"), 1, 1, 1),
        _make_image_metadata(Path(curdir) / Path("a.jpg"), 1.00001, 1.00001, 2),
        _make_image_metadata(Path(curdir) / Path("b.jpg"), 1.00002, 1.00002, 2),
        _make_image_metadata(Path(curdir) / Path("c.jpg"), 1.00002, 1.00002, 2.1),
        _make_image_metadata(Path(curdir) / Path("d.jpg"), 1.00002, 1.00002, 2.1),
        _make_image_metadata(Path(curdir) / Path("e.jpg"), 1.00002, 1.00002, 2.2),
        _make_image_metadata(Path(curdir) / Path("f.jpg"), 1.00002, 1.00002, 2.25003),
        _make_image_metadata(Path(curdir) / Path("g.jpg"), 1.00002, 1.00002, 2.25009),
        _make_image_metadata(Path(curdir) / Path("x.jpg"), 1.00002, 1.00002, 2.26),
        _make_image_metadata(Path(curdir) / Path("y.jpg"), 1.00002, 1.00002, 4),
        _make_image_metadata(Path(curdir) / Path("z.jpg"), 1.00002, 1.00002, 4.399),
        _make_image_metadata(Path(curdir) / Path("ha.jpg"), 1.00002, 1.00002, 4.399999),
        _make_image_metadata(Path(curdir) / Path("ha.jpg"), 1.00002, 1.00002, 4.399999),
        _make_image_metadata(Path(curdir) / Path("ha.jpg"), 1.00002, 1.00002, 4.4),
    ]
    metadatas = psp.process_sequence_properties(
        sequence,
        cutoff_distance=100,
        cutoff_time=10,
        interpolate_directions=False,
        duplicate_distance=0,
        duplicate_angle=0,
    )
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]
    expected = [
        1,
        2.0,
        2.05,
        2.1,
        2.15,
        2.2,
        2.25003,
        2.255015,
        2.26,
        4,
        4.399,
        4.399333333333334,
        4.399666666666667,
        4.4,
    ]
    for x, y in zip(expected, [x.time for x in image_metadatas]):
        assert abs(x - y) < 0.00001, (x, y)


def test_cut_sequences(tmpdir: py.path.local):
    curdir = tmpdir.mkdir("hello11").mkdir("world22")
    sequence: T.List[types.ImageMetadata] = [
        # s1
        _make_image_metadata(Path(curdir) / Path("./c.jpg"), 1, 1, 1),
        _make_image_metadata(Path(curdir) / Path("a.jpg"), 1.00001, 1.00001, 2),
        _make_image_metadata(Path(curdir) / Path("b.jpg"), 1.00002, 1.00002, 2),
        # s2
        _make_image_metadata(Path(curdir) / Path("foo/b.jpg"), 1.00090, 1.00090, 2),
        _make_image_metadata(Path(curdir) / Path("foo/a.jpg"), 1.00091, 1.00091, 3),
        # s3
        _make_image_metadata(Path(curdir) / Path("../a.jpg"), 1.00092, 1.00092, 19),
        _make_image_metadata(Path(curdir) / Path("../b.jpg"), 1.00093, 1.00093, 28),
    ]
    metadatas = psp.process_sequence_properties(
        sequence,
        cutoff_distance=100,
        cutoff_time=10,
        interpolate_directions=False,
        duplicate_distance=0,
        duplicate_angle=0,
    )
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]
    actual_seqs = []
    for key, seq in itertools.groupby(image_metadatas, key=lambda d: d.MAPSequenceUUID):
        actual_seqs.append(list(seq))
    assert len(actual_seqs) == 3
    actual_seqs.sort(key=lambda d: d[0].time)
    assert [img.filename for img in sequence[0:3]] == [
        img.filename for img in actual_seqs[0]
    ]
    assert [img.filename for img in sequence[3:5]] == [
        img.filename for img in actual_seqs[1]
    ]
    assert [img.filename for img in sequence[5:7]] == [
        img.filename for img in actual_seqs[2]
    ]


def test_duplication(tmpdir: py.path.local):
    curdir = tmpdir.mkdir("hello111").mkdir("world222")
    sequence = [
        # s1
        _make_image_metadata(Path(curdir) / Path("./a.jpg"), 1, 1, 1, angle=0),
        _make_image_metadata(
            Path(curdir) / Path("./b.jpg"), 1.00001, 1.00001, 2, angle=1
        ),
        _make_image_metadata(
            Path(curdir) / Path("./c.jpg"), 1.00002, 1.00002, 3, angle=-1
        ),
        _make_image_metadata(
            Path(curdir) / Path("./d.jpg"), 1.00003, 1.00003, 4, angle=-2
        ),
        _make_image_metadata(
            Path(curdir) / Path("./e.jpg"), 1.00009, 1.00009, 5, angle=5
        ),
        _make_image_metadata(
            Path(curdir) / Path("./f.jpg"), 1.00090, 1.00090, 6, angle=5
        ),
        _make_image_metadata(
            Path(curdir) / Path("./d.jpg"), 1.00091, 1.00091, 7, angle=-1
        ),
    ]
    metadatas = psp.process_sequence_properties(
        sequence,
        cutoff_distance=100000,
        cutoff_time=100,
        interpolate_directions=False,
        duplicate_distance=100,
        duplicate_angle=5,
    )
    assert len(metadatas) == len(sequence)
    error_metadatas = [d for d in metadatas if isinstance(d, types.ErrorMetadata)]
    assert len(error_metadatas) == 4
    assert set(d.filename for d in sequence[1:-2]) == set(
        Path(d.error.desc["filename"])
        for d in error_metadatas  # type: ignore
    )


@pytest.mark.parametrize(
    "meters, angles, duplicate",
    [
        (2.0, (0, 0), True),
        (2.9, (0, 9), True),
        (3.1, (0, 0), False),
        (2.0, (0, 11), False),
        # Without a direction, by distance alone
        (2.9, (None, None), True),
        (3.1, (None, None), False),
    ],
)
def test_duplicate_defaults(
    tmpdir: py.path.local,
    meters: float,
    angles: tuple[float | None, float | None],
    duplicate: bool,
):
    """
    By default, as in the mobile apps, an image within 3 m of the image before
    it, and within 10° of its direction, is a duplicate
    """
    lat = 1.0 + meters / 110_574
    assert geo.gps_distance((1.0, 1.0), (lat, 1.0)) == pytest.approx(meters, abs=0.01)
    sequence = [
        _make_image_metadata(Path(tmpdir) / "a.jpg", 1.0, 1.0, 1, angle=angles[0]),
        _make_image_metadata(Path(tmpdir) / "b.jpg", 1.0, lat, 2, angle=angles[1]),
    ]

    metadatas = psp.process_sequence_properties(sequence)

    errors = [m.error for m in metadatas if isinstance(m, types.ErrorMetadata)]
    if duplicate:
        [error] = errors
        assert isinstance(error, exceptions.MapillaryDuplicationError)
        assert error.desc["filename"] == str(sequence[1].filename)
    else:
        assert errors == []


def test_interpolation(tmpdir: py.path.local):
    curdir = tmpdir.mkdir("hello222").mkdir("world333")
    sequence: T.List[types.Metadata] = [
        # s1
        _make_image_metadata(
            Path(curdir) / Path("./a.jpg"), 0.00002, 0.00001, 3, angle=344
        ),
        _make_image_metadata(
            Path(curdir) / Path("./b.jpg"), 0.00001, 0.00001, 4, angle=22
        ),
        _make_image_metadata(
            Path(curdir) / Path("./c.jpg"), 0.00001, 0.00000, 5, angle=-123
        ),
        _make_image_metadata(
            Path(curdir) / Path("./d.jpg"), 0.00001, 0.00000, 1, angle=2
        ),
        _make_image_metadata(
            Path(curdir) / Path("./e.jpg"), 0.00002, 0.00000, 2, angle=123
        ),
        types.VideoMetadata(
            Path("test_video.mp4"),
            types.FileType.IMAGE,
            points=[],
            make="hello",
            model="world",
            filesize=123,
        ),
    ]
    metadatas = psp.process_sequence_properties(
        sequence,
        cutoff_distance=1000000000,
        cutoff_time=100,
        interpolate_directions=True,
        duplicate_distance=100,
        duplicate_angle=5,
    )
    assert 6 == len(metadatas)
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]
    image_metadatas.sort(key=lambda d: d.time)
    assert [90, 0, 270, 180, 180] == [
        int(metadata.angle)
        for metadata in image_metadatas
        if metadata.angle is not None
    ]


def test_subsec_interpolation(tmpdir: py.path.local):
    curdir = tmpdir.mkdir("hello222").mkdir("world333")
    sequence: T.List[types.Metadata] = [
        # s1
        _make_image_metadata(Path(curdir) / Path("./a.jpg"), 0.00001, 0.00001, 0.0, 1),
        _make_image_metadata(Path(curdir) / Path("./b.jpg"), 0.00000, 0.00001, 1.0, 11),
        _make_image_metadata(Path(curdir) / Path("./c.jpg"), 0.00001, 0.00001, 1.0, 22),
        _make_image_metadata(Path(curdir) / Path("./d.jpg"), 0.00001, 0.00001, 1.0, 33),
        _make_image_metadata(Path(curdir) / Path("./e.jpg"), 0.00001, 0.00000, 2.0, 44),
    ]
    metadatas = psp.process_sequence_properties(
        sequence,
        cutoff_distance=1000000000,
        cutoff_time=100,
        interpolate_directions=True,
        duplicate_distance=100,
        duplicate_angle=5,
    )

    assert 5 == len(metadatas)
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]
    image_metadatas.sort(key=lambda d: d.time)

    assert [0, 1, 1.3, 1.6, 2] == [
        int(metadata.time * 10) / 10 for metadata in image_metadatas
    ]


def test_interpolation_single(tmpdir: py.path.local):
    curdir = tmpdir.mkdir("hello77").mkdir("world88")
    sequence = [
        # s1
        _make_image_metadata(Path(curdir) / Path("./a.jpg"), 0.2, 0.3, 1, angle=123),
    ]
    metadatas = psp.process_sequence_properties(
        sequence,
        cutoff_distance=1000000000,
        cutoff_time=100,
        interpolate_directions=True,
        duplicate_distance=100,
        duplicate_angle=5,
    )
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]
    assert [0] == [
        int(metadata.angle)
        for metadata in image_metadatas
        if metadata.angle is not None
    ]


IMPORT_PATH = "tests/unit/data"


@pytest.fixture
def setup_data(tmpdir: py.path.local):
    data_path = tmpdir.mkdir("data")
    source = py.path.local(IMPORT_PATH)
    source.copy(data_path)
    yield data_path
    if tmpdir.check():
        tmpdir.remove(ignore_errors=True)


def test_process_finalize(setup_data):
    test_exif = setup_data.join("test_exif.jpg")
    corrupt_exif = setup_data.join("corrupt_exif.jpg")
    # toobig = _make_image_metadata(Path(corrupt_exif), 1, 1, 4, angle=22)
    # toobig.MAPDeviceModel = "iPhone 11" * 100000
    sequence: T.List[types.MetadataOrError] = [
        _make_image_metadata(Path(test_exif), 1, 1, 3, angle=344),
        _make_image_metadata(Path(corrupt_exif), 1000, 1, 4, angle=22),
        types.VideoMetadata(
            Path(setup_data.join("test_video.mp4")),
            types.FileType.IMAGE,
            points=[],
            make="hello",
            model="world",
        ),
        # toobig,
    ]
    pytest.raises(
        exceptions.MapillaryProcessError, lambda: pgp.process_finalize([], sequence)
    )
    # pgp.process_finalize([], sequence, skip_process_errors=True)
    actual = pgp.process_finalize(
        [],
        sequence,
        overwrite_all_EXIF_tags=True,
        overwrite_EXIF_time_tag=True,
        overwrite_EXIF_gps_tag=True,
        overwrite_EXIF_direction_tag=True,
        overwrite_EXIF_orientation_tag=True,
        offset_time=-1.0,
        offset_angle=33.0,
        skip_process_errors=True,
    )
    expected = [
        {
            "filename": str(test_exif),
            "filetype": "image",
            "filesize": 0,
            "MAPFilename": "test_exif.jpg",
            "MAPLatitude": 1,
            "MAPLongitude": 1,
            "MAPCaptureTime": "1970_01_01_00_00_02_000",
            "MAPCompassHeading": {"TrueHeading": 17.0, "MagneticHeading": 17.0},
            "md5sum": None,
        },
        {
            "error": {
                "type": "MapillaryMetadataValidationError",
                "message": "1000 is greater than the maximum of 180",
            },
            "filename": str(corrupt_exif),
            "filetype": "image",
        },
        {
            "error": {
                "type": "MapillaryMetadataValidationError",
                "message": "'image' is not one of ['camm', 'gopro', 'blackvue', 'video']",
            },
            "filename": str(setup_data.join("test_video.mp4")),
            "filetype": "image",
        },
        # {
        #     "error": {
        #         "type": "error",
        #         "message": "'H' format requires 0 <= number <= 65535",
        #     },
        #     "filename": str(corrupt_exif),
        #     "filetype": "image",
        # },
    ]
    assert expected == [
        description.DescriptionJSONSerializer.as_desc(d) for d in actual
    ]


def test_cut_by_pixels(tmpdir: py.path.local):
    sequence: T.List[types.Metadata] = [
        # s2
        _make_image_metadata(
            Path(tmpdir) / Path("./a.jpg"),
            2,
            2,
            1,
            angle=344,
            width=2,
            height=2,
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./b.jpg"),
            2.00001,
            2.00001,
            20,
            angle=344,
            width=2,
            height=2,
        ),
        # s1
        _make_image_metadata(
            Path(tmpdir) / Path("./c.jpg"),
            2.00002,
            2.00002,
            30,
            angle=344,
            width=int(6e9),
            height=2,
        ),
    ]
    metadatas = psp.process_sequence_properties(
        sequence,
        cutoff_distance=1000000000,
        cutoff_time=100,
        interpolate_directions=True,
        duplicate_distance=1,
        duplicate_angle=5,
    )
    assert (
        len(
            set(
                m.MAPSequenceUUID
                for m in metadatas
                if isinstance(m, types.ImageMetadata)
            )
        )
        == 2
    )


def test_video_error(tmpdir: py.path.local):
    sequence: T.List[types.Metadata] = [
        types.VideoMetadata(
            Path(tmpdir) / Path("test_video_null_island.mp4"),
            types.FileType.VIDEO,
            points=[
                geo.Point(1, -0.00001, -0.00001, 1, angle=None),
                geo.Point(1, 0, 0, 1, angle=None),
                geo.Point(1, 0.00010, 0.00010, 1, angle=None),
            ],
            make="hello",
            model="world",
            filesize=123,
        ),
        types.VideoMetadata(
            Path(tmpdir) / Path("test_video_too_fast.mp4"),
            types.FileType.VIDEO,
            points=[
                geo.Point(1, 1, 1, 1, angle=None),
                geo.Point(1.1, 1.00001, 1.00001, 1, angle=None),
                geo.Point(10, 1, 3, 1, angle=None),
            ],
            make="hello",
            model="world",
            filesize=123,
        ),
        types.VideoMetadata(
            Path(tmpdir) / Path("test_video_file_too_large.mp4"),
            types.FileType.VIDEO,
            points=[
                geo.Point(1, 1, 1, 1, angle=None),
                geo.Point(2, 1.0002, 1.0002, 1, angle=None),
            ],
            make="hello",
            model="world",
            filesize=1024 * 1024 * 1024 * 200,
        ),
        types.VideoMetadata(
            Path(tmpdir) / Path("test_good.mp4"),
            types.FileType.VIDEO,
            points=[
                geo.Point(1, 1, 1, 1, angle=None),
                geo.Point(2, 1.0002, 1.0002, 1, angle=None),
            ],
            make="hello",
            model="world",
            filesize=123,
        ),
    ]
    metadatas = psp.process_sequence_properties(
        sequence,
        cutoff_distance=1000000000,
        cutoff_time=100,
        interpolate_directions=True,
        duplicate_distance=100,
        duplicate_angle=5,
    )
    metadata_by_filename = {m.filename.name: m for m in metadatas}
    assert isinstance(metadata_by_filename["test_good.mp4"], types.VideoMetadata)
    assert isinstance(
        metadata_by_filename["test_video_null_island.mp4"], types.ErrorMetadata
    ) and isinstance(
        metadata_by_filename["test_video_null_island.mp4"].error,
        exceptions.MapillaryNullIslandError,
    )
    assert isinstance(
        metadata_by_filename["test_video_file_too_large.mp4"], types.ErrorMetadata
    ) and isinstance(
        metadata_by_filename["test_video_file_too_large.mp4"].error,
        exceptions.MapillaryFileTooLargeError,
    )
    assert isinstance(
        metadata_by_filename["test_video_too_fast.mp4"], types.ErrorMetadata
    ) and isinstance(
        metadata_by_filename["test_video_too_fast.mp4"].error,
        exceptions.MapillaryCaptureSpeedTooFastError,
    )


def test_video_without_points_is_not_stationary(tmpdir: py.path.local):
    """No position of it is known, as when a GPX gave it none"""
    [metadata] = psp.process_sequence_properties(
        [
            types.VideoMetadata(
                Path(tmpdir) / "no_points.mp4",
                types.FileType.VIDEO,
                points=[],
                make="hello",
                model="world",
                filesize=123,
            )
        ]
    )

    assert isinstance(metadata, types.ErrorMetadata)
    assert isinstance(metadata.error, exceptions.MapillaryVideoGPSNotFoundError)
    assert str(metadata.error) == "No GPS points found"


def _write_empty_mp4(path: Path, timescale: int) -> None:
    mvhd: cparser.BoxDict = {
        "type": b"mvhd",
        "data": {
            "creation_time": 0,
            "modification_time": 0,
            "timescale": timescale,
            "duration": 10 * timescale,
        },
    }
    path.write_bytes(
        cparser.MP4WithoutSTBLBuilderConstruct.build_boxlist(
            [{"type": b"ftyp", "data": b"test"}, {"type": b"moov", "data": [mvhd]}]
        )
    )


@pytest.mark.parametrize(
    "timescale, times, too_far_apart",
    [
        # 79740 s is 4784400000 ticks of 1/60000 s, more than 32 bits can hold
        (60000, [0, 79740], True),
        (60000, [79740, 0], True),
        # Just within what 32 bits can hold
        (60000, [0, 71582.788], False),
        # Timescales below 1000 are raised to 1000: up to 49.7 days
        (1000, [0, 79740], False),
        (600, [0, 79740], False),
        (1000, [0, 4294967.296], True),
        # Points before the start of the video are left out of the upload
        (60000, [-79740, 0, 10], False),
    ],
)
def test_video_points_too_far_apart(
    tmpdir: py.path.local, timescale: int, times: list[float], too_far_apart: bool
):
    video_path = Path(tmpdir) / "video.mp4"
    _write_empty_mp4(video_path, timescale)
    video = types.VideoMetadata(
        video_path,
        types.FileType.VIDEO,
        points=[
            geo.Point(time, 1 + idx * 0.001, 1, None, angle=None)
            for idx, time in enumerate(times)
        ],
        filesize=123,
    )

    [metadata] = psp.process_sequence_properties([video])

    if too_far_apart:
        assert isinstance(metadata, types.ErrorMetadata)
        assert isinstance(metadata.error, exceptions.MapillaryGPSPointsTooFarApartError)
        assert str(metadata.error).startswith(
            "The GPS timestamps of the video jump by "
            f"{max(times) / 3600:.1f} hours between 0.000 s and {max(times):.3f} s"
        )
    else:
        assert isinstance(metadata, types.VideoMetadata)


def test_video_points_too_far_apart_unreadable_video(tmpdir: py.path.local):
    # Without the timescale of the video, nothing is checked
    for name, content in [("missing.mp4", None), ("not_an_mp4.mp4", b"not an mp4")]:
        video_path = Path(tmpdir) / name
        if content is not None:
            video_path.write_bytes(content)
        video = types.VideoMetadata(
            video_path,
            types.FileType.VIDEO,
            points=[
                geo.Point(0, 1, 1, None, angle=None),
                geo.Point(79740, 1.001, 1, None, angle=None),
            ],
            filesize=123,
        )
        [metadata] = psp.process_sequence_properties([video])
        assert isinstance(metadata, types.VideoMetadata)


def test_image_null_island(tmpdir: py.path.local):
    """Test that only images with (0,0) coordinates get errors, not the whole sequence."""
    curdir = tmpdir.mkdir("null_island_test")
    sequence: T.List[types.MetadataOrError] = [
        # Image at null island - should get error
        _make_image_metadata(Path(curdir) / Path("null_island.jpg"), 0, 0, 1, angle=10),
        # Valid images in same folder - should pass through
        _make_image_metadata(
            Path(curdir) / Path("valid1.jpg"), 1.00001, 1.00001, 2, angle=20
        ),
        _make_image_metadata(
            Path(curdir) / Path("valid2.jpg"), 1.00002, 1.00002, 3, angle=30
        ),
    ]
    metadatas = psp.process_sequence_properties(
        sequence,
        cutoff_distance=1000000,
        cutoff_time=100,
        interpolate_directions=False,
        duplicate_distance=0.1,
        duplicate_angle=5,
    )
    metadata_by_filename = {m.filename.name: m for m in metadatas}

    # Null island image should have an error
    assert isinstance(metadata_by_filename["null_island.jpg"], types.ErrorMetadata), (
        "Null island image should be an ErrorMetadata"
    )
    assert isinstance(
        metadata_by_filename["null_island.jpg"].error,
        exceptions.MapillaryNullIslandError,
    ), "Error should be MapillaryNullIslandError"

    # Valid images should pass through as ImageMetadata
    assert isinstance(metadata_by_filename["valid1.jpg"], types.ImageMetadata), (
        "Valid image should pass through"
    )
    assert isinstance(metadata_by_filename["valid2.jpg"], types.ImageMetadata), (
        "Valid image should pass through"
    )


def test_split_sequence_by_filesize(tmpdir):
    sequence: T.List[types.Metadata] = [
        # s1
        _make_image_metadata(
            Path(tmpdir) / Path("./a.jpg"), 2, 2, 1, filesize=110 * 1024 * 1024 * 1024
        ),
        # s2
        _make_image_metadata(
            Path(tmpdir) / Path("./b.jpg"), 2.0001, 2.0001, 2, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./c.jpg"), 2.0002, 2.0002, 2, filesize=1
        ),
    ]

    metadatas = psp.process_sequence_properties(sequence)
    assert 2 == len({m.MAPSequenceUUID for m in metadatas})  # type: ignore


def test_split_sequence_by_image_count(tmpdir):
    max_allowed_images = 1000

    sequence = []
    for i in range(1, max_allowed_images + 1):
        image = _make_image_metadata(
            Path(tmpdir) / Path(f"./a{i}.jpg"),
            1 + i * 0.0001,
            1 + i * 0.0001,
            i,
            filesize=1,
        )
        sequence.append(image)

    metadatas = psp.process_sequence_properties(sequence)
    assert 1 == len({m.MAPSequenceUUID for m in metadatas}), metadatas  # type: ignore


def test_split_sequence_by_image_count_split(tmpdir):
    max_allowed_images = 1000

    sequence = []
    for i in range(1, max_allowed_images + 2):
        image = _make_image_metadata(
            Path(tmpdir) / Path(f"./a{i}.jpg"),
            1 + i * 0.0001,
            1 + i * 0.0001,
            i,
            filesize=1,
        )
        sequence.append(image)

    metadatas = psp.process_sequence_properties(sequence)
    assert 2 == len({m.MAPSequenceUUID for m in metadatas}), metadatas  # type: ignore


def test_split_sequence_by_cutoff_time(tmpdir):
    sequence: T.List[types.Metadata] = [
        # s1
        _make_image_metadata(Path(tmpdir) / Path("./a.jpg"), 1, 1, 1, filesize=1),
        # s2
        _make_image_metadata(
            Path(tmpdir) / Path("./b.jpg"), 1.0001, 1.0001, 600, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./c.jpg"), 1.0002, 1.0002, 601, filesize=1
        ),
    ]

    metadatas = psp.process_sequence_properties(sequence)
    assert 2 == len({m.MAPSequenceUUID for m in metadatas}), metadatas  # type: ignore


def test_split_sequence_no_split(tmpdir):
    sequence: T.List[types.Metadata] = [
        # s1
        _make_image_metadata(Path(tmpdir) / Path("./a.jpg"), 1, 1, 1),
        # s2
        _make_image_metadata(Path(tmpdir) / Path("./b.jpg"), 1.0001, 1.0001, 2),
        # s3
        _make_image_metadata(Path(tmpdir) / Path("./c.jpg"), 1.0002, 1.0002, 3),
    ]

    metadatas = psp.process_sequence_properties(sequence)
    assert 1 == len({m.MAPSequenceUUID for m in metadatas}), metadatas  # type: ignore


def test_zigzag_detection_straight_path(tmpdir: py.path.local):
    """Test that a straight path does not trigger zig-zag detection."""
    # Create a sequence moving in a straight line (increasing lat)
    sequence = [
        _make_image_metadata(
            Path(tmpdir) / Path(f"./img{i}.jpg"),
            1.0,
            1.0 + i * 0.0001,  # Moving north in a straight line
            i,
            filesize=1,
        )
        for i in range(10)
    ]

    metadatas = psp.process_sequence_properties(sequence)
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]
    error_metadatas = [d for d in metadatas if isinstance(d, types.ErrorMetadata)]

    # All images should pass (no zig-zag detected)
    assert len(image_metadatas) == 10
    assert len(error_metadatas) == 0


def test_zigzag_detection_deviation(tmpdir: py.path.local):
    """Test that a zig-zag pattern with deviation is detected.

    Only the deviation points should be marked as errors, not the entire sequence.
    """
    # Create a sequence that moves forward then jumps back
    # Images 0-4: moving forward (normal path)
    # Images 5-6: jump to a different location (deviations)
    # Images 7-9: jump back near images 0-4 (normal path continues)
    sequence = [
        # Moving forward on street 1
        _make_image_metadata(
            Path(tmpdir) / Path("./img0.jpg"), 1.0, 1.0000, 0, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img1.jpg"), 1.0, 1.0001, 1, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img2.jpg"), 1.0, 1.0002, 2, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img3.jpg"), 1.0, 1.0003, 3, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img4.jpg"), 1.0, 1.0004, 4, filesize=1
        ),
        # Jump to parallel street 2 (far away) - these are deviations
        _make_image_metadata(
            Path(tmpdir) / Path("./img5.jpg"), 1.001, 1.0005, 5, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img6.jpg"), 1.001, 1.0006, 6, filesize=1
        ),
        # Jump back near street 1 (normal path continues)
        _make_image_metadata(
            Path(tmpdir) / Path("./img7.jpg"), 1.0, 1.0007, 7, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img8.jpg"), 1.0, 1.0008, 8, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img9.jpg"), 1.0, 1.0009, 9, filesize=1
        ),
    ]

    metadatas = psp.process_sequence_properties(sequence)
    error_metadatas = [d for d in metadatas if isinstance(d, types.ErrorMetadata)]
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]

    # Zig-zag should be detected - only deviation points should be errors
    zigzag_errors = [
        d
        for d in error_metadatas
        if isinstance(d.error, exceptions.MapillaryZigZagError)
    ]

    # Exactly img5 and img6 should be errors (the deviation points)
    error_filenames = {d.filename.name for d in zigzag_errors}
    expected_errors = {"img5.jpg", "img6.jpg"}
    assert error_filenames == expected_errors, (
        f"Expected errors: {expected_errors}, got: {error_filenames}"
    )

    # Exactly img0-img4 and img7-img9 should be preserved (the normal path)
    preserved_filenames = {d.filename.name for d in image_metadatas}
    expected_preserved = {
        "img0.jpg",
        "img1.jpg",
        "img2.jpg",
        "img3.jpg",
        "img4.jpg",
        "img7.jpg",
        "img8.jpg",
        "img9.jpg",
    }
    assert preserved_filenames == expected_preserved, (
        f"Expected preserved: {expected_preserved}, got: {preserved_filenames}"
    )


def test_zigzag_detection_skip_flag(tmpdir: py.path.local):
    """Test that skip_zigzag_check=True bypasses the check."""
    # Same zig-zag pattern as above
    sequence = [
        _make_image_metadata(
            Path(tmpdir) / Path("./img0.jpg"), 1.0, 1.0000, 0, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img1.jpg"), 1.0, 1.0001, 1, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img2.jpg"), 1.0, 1.0002, 2, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img3.jpg"), 1.0, 1.0003, 3, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img4.jpg"), 1.0, 1.0004, 4, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img5.jpg"), 1.001, 1.0005, 5, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img6.jpg"), 1.001, 1.0006, 6, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img7.jpg"), 1.0, 1.0007, 7, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img8.jpg"), 1.0, 1.0008, 8, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img9.jpg"), 1.0, 1.0009, 9, filesize=1
        ),
    ]

    metadatas = psp.process_sequence_properties(sequence, skip_zigzag_check=True)
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]
    zigzag_errors = [
        d
        for d in metadatas
        if isinstance(d, types.ErrorMetadata)
        and isinstance(d.error, exceptions.MapillaryZigZagError)
    ]

    # With skip flag, no zig-zag errors should be raised
    assert len(zigzag_errors) == 0
    # Note: duplication check may remove some images
    assert len(image_metadatas) > 0


def test_zigzag_detection_short_sequence(tmpdir: py.path.local):
    """Test that sequences shorter than window_size+1 are skipped."""
    # Create a short sequence (less than window_size + 1 = 6 images)
    sequence = [
        _make_image_metadata(
            Path(tmpdir) / Path(f"./img{i}.jpg"),
            1.0,
            1.0 + i * 0.0001,
            i,
            filesize=1,
        )
        for i in range(5)
    ]

    metadatas = psp.process_sequence_properties(sequence)
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]
    zigzag_errors = [
        d
        for d in metadatas
        if isinstance(d, types.ErrorMetadata)
        and isinstance(d.error, exceptions.MapillaryZigZagError)
    ]

    # Short sequence should not be checked for zig-zag
    assert len(zigzag_errors) == 0
    assert len(image_metadatas) == 5


def test_zigzag_detection_uturn_not_triggered(tmpdir: py.path.local):
    """Test that a U-turn (small distance < 50m) does not trigger zig-zag detection.

    U-turns are legitimate captures where the camera goes down a street,
    turns around, and comes back. The min_distance threshold (50m) should
    filter these out since the deviation distances are small.

    At the equator: 0.0001 degrees ≈ 11 meters
    So the distances in this test are ~11-33m, below the 50m threshold.
    """
    sequence = [
        # Going forward (each step ~11m)
        _make_image_metadata(
            Path(tmpdir) / Path("./img0.jpg"), 1.0, 1.0000, 0, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img1.jpg"), 1.0, 1.0001, 1, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img2.jpg"), 1.0, 1.0002, 2, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img3.jpg"), 1.0, 1.0003, 3, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img4.jpg"), 1.0, 1.0004, 4, filesize=1
        ),
        # U-turn - coming back (each step ~11m, total deviation ~33m < 50m threshold)
        _make_image_metadata(
            Path(tmpdir) / Path("./img5.jpg"), 1.0, 1.0003, 5, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img6.jpg"), 1.0, 1.0002, 6, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img7.jpg"), 1.0, 1.0001, 7, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img8.jpg"), 1.0, 1.0000, 8, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img9.jpg"), 1.0, 0.9999, 9, filesize=1
        ),
    ]

    metadatas = psp.process_sequence_properties(sequence)
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]
    zigzag_errors = [
        d
        for d in metadatas
        if isinstance(d, types.ErrorMetadata)
        and isinstance(d.error, exceptions.MapillaryZigZagError)
    ]

    # U-turn should NOT trigger zig-zag detection (distances < 50m threshold)
    assert len(zigzag_errors) == 0
    assert len(image_metadatas) > 0


def test_capture_speed_exceeds_limit(tmpdir: py.path.local):
    """Test that sequences with speed exceeding the limit are rejected."""
    # Create a sequence that moves very fast (> 400 km/h)
    # At the equator: 0.01 degrees ≈ 1.11 km
    # Moving 0.01 degrees in 1 second = 1.11 km/s = 4000 km/h (well above 400 km/h limit)
    sequence = [
        _make_image_metadata(
            Path(tmpdir) / Path("./fast1.jpg"), 1.0, 1.0, 0, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./fast2.jpg"), 1.0, 1.01, 1, filesize=1
        ),
    ]

    metadatas = psp.process_sequence_properties(sequence)
    error_metadatas = [d for d in metadatas if isinstance(d, types.ErrorMetadata)]

    # All images should be rejected due to speed limit
    assert len(error_metadatas) == 2
    assert all(
        isinstance(d.error, exceptions.MapillaryCaptureSpeedTooFastError)
        for d in error_metadatas
    )


def test_zigzag_backwards_walk_single_deviation(tmpdir: py.path.local):
    """Test backwards walk with a single deviation point.

    When only one point deviates and comes back, only that point should be marked.
    """
    # 0.001 degrees ≈ 111 meters, well above 50m threshold
    # Use 10 second gaps to stay under speed limit (111m / 10s = 11.1 m/s = 40 km/h)
    sequence = [
        # Normal path
        _make_image_metadata(
            Path(tmpdir) / Path("./img0.jpg"), 1.0, 1.0000, 0, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img1.jpg"), 1.0, 1.0010, 10, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img2.jpg"), 1.0, 1.0020, 20, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img3.jpg"), 1.0, 1.0030, 30, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img4.jpg"), 1.0, 1.0040, 40, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img5.jpg"), 1.0, 1.0050, 50, filesize=1
        ),
        # Single deviation - jumps far away
        _make_image_metadata(
            Path(tmpdir) / Path("./img6.jpg"), 1.010, 1.0060, 60, filesize=1
        ),
        # Comes back to normal path
        _make_image_metadata(
            Path(tmpdir) / Path("./img7.jpg"), 1.0, 1.0070, 70, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img8.jpg"), 1.0, 1.0080, 80, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img9.jpg"), 1.0, 1.0090, 90, filesize=1
        ),
    ]

    metadatas = psp.process_sequence_properties(sequence)
    error_metadatas = [d for d in metadatas if isinstance(d, types.ErrorMetadata)]
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]

    zigzag_errors = [
        d
        for d in error_metadatas
        if isinstance(d.error, exceptions.MapillaryZigZagError)
    ]

    # Exactly img6 should be an error (the single deviation point)
    error_filenames = {d.filename.name for d in zigzag_errors}
    expected_errors = {"img6.jpg"}
    assert error_filenames == expected_errors, (
        f"Expected errors: {expected_errors}, got: {error_filenames}"
    )

    # Exactly img0-img5 and img7-img9 should be preserved (the normal path)
    preserved_filenames = {d.filename.name for d in image_metadatas}
    expected_preserved = {
        "img0.jpg",
        "img1.jpg",
        "img2.jpg",
        "img3.jpg",
        "img4.jpg",
        "img5.jpg",
        "img7.jpg",
        "img8.jpg",
        "img9.jpg",
    }
    assert preserved_filenames == expected_preserved, (
        f"Expected preserved: {expected_preserved}, got: {preserved_filenames}"
    )


def test_zigzag_backwards_walk_multiple_deviations(tmpdir: py.path.local):
    """Test backwards walk with multiple consecutive deviation points.

    When multiple consecutive points deviate, the backwards walk should
    identify all of them.
    """
    # 0.001 degrees ≈ 111 meters, well above 50m threshold
    # Use 10 second gaps to stay under speed limit (111m / 10s = 11.1 m/s = 40 km/h)
    sequence = [
        # Normal path
        _make_image_metadata(
            Path(tmpdir) / Path("./img0.jpg"), 1.0, 1.0000, 0, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img1.jpg"), 1.0, 1.0010, 10, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img2.jpg"), 1.0, 1.0020, 20, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img3.jpg"), 1.0, 1.0030, 30, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img4.jpg"), 1.0, 1.0040, 40, filesize=1
        ),
        # Multiple consecutive deviations - jump to different street
        _make_image_metadata(
            Path(tmpdir) / Path("./img5.jpg"), 1.010, 1.0050, 50, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img6.jpg"), 1.010, 1.0060, 60, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img7.jpg"), 1.010, 1.0070, 70, filesize=1
        ),
        # Comes back to normal path
        _make_image_metadata(
            Path(tmpdir) / Path("./img8.jpg"), 1.0, 1.0080, 80, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img9.jpg"), 1.0, 1.0090, 90, filesize=1
        ),
        _make_image_metadata(
            Path(tmpdir) / Path("./img10.jpg"), 1.0, 1.0100, 100, filesize=1
        ),
    ]

    metadatas = psp.process_sequence_properties(sequence)
    error_metadatas = [d for d in metadatas if isinstance(d, types.ErrorMetadata)]
    image_metadatas = [d for d in metadatas if isinstance(d, types.ImageMetadata)]

    zigzag_errors = [
        d
        for d in error_metadatas
        if isinstance(d.error, exceptions.MapillaryZigZagError)
    ]

    # Exactly img5, img6, img7 should be errors (the deviation points)
    error_filenames = {d.filename.name for d in zigzag_errors}
    expected_errors = {"img5.jpg", "img6.jpg", "img7.jpg"}
    assert error_filenames == expected_errors, (
        f"Expected errors: {expected_errors}, got: {error_filenames}"
    )

    # Exactly img0-img4 and img8-img10 should be preserved (the normal path)
    preserved_filenames = {d.filename.name for d in image_metadatas}
    expected_preserved = {
        "img0.jpg",
        "img1.jpg",
        "img2.jpg",
        "img3.jpg",
        "img4.jpg",
        "img8.jpg",
        "img9.jpg",
        "img10.jpg",
    }
    assert preserved_filenames == expected_preserved, (
        f"Expected preserved: {expected_preserved}, got: {preserved_filenames}"
    )


def _file_time_warning() -> exceptions.MapillaryFileTimeWarning:
    return exceptions.MapillaryFileTimeWarning(
        "no capture time",
        file_time="modification",
        capture_time="1970_01_01_00_00_00_000",
    )


@pytest.mark.parametrize("file_timed", [0, 1, 2])
def test_capture_speed_error_says_when_times_are_file_times(
    tmpdir: py.path.local, file_timed: int
):
    """
    Images given their file times, for want of a capture time, that are too
    fast for their positions: the error says where the times came from,
    and only then
    """
    sequence = [
        _make_image_metadata(
            Path(tmpdir) / f"image{i}.jpg",
            1.0,
            1.0 + i * 0.01,
            i,
            filesize=1,
            warnings=[_file_time_warning()] if i < file_timed else [],
        )
        for i in range(2)
    ]

    metadatas = psp.process_sequence_properties(sequence)

    errors = [m.error for m in metadatas if isinstance(m, types.ErrorMetadata)]
    assert len(errors) == 2
    for error in errors:
        assert isinstance(error, exceptions.MapillaryCaptureSpeedTooFastError)
        assert str(error).startswith("Capture speed ")
        if file_timed:
            assert str(error).endswith(
                f"km/h. The capture times of {file_timed} of the 2 images are their "
                "file times, as they have no capture time in their metadata. File "
                "times are usually when the files were exported, downloaded or "
                "copied, not when the images were taken. Write the real capture "
                "times into the images instead"
            )
        else:
            assert str(error).endswith(" km/h")
