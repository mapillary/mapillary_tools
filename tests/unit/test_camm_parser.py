# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

import dataclasses
import datetime
import io
import typing as T
from pathlib import Path

import piexif
import pytest
from mapillary_tools import geo, sample_video, telemetry, types, uploader
from mapillary_tools.camm import camm_builder, camm_parser
from mapillary_tools.geotag import factory
from mapillary_tools.geotag.options import SourceOption, SourceType, VideoSyncOption
from mapillary_tools.geotag.video_extractors.gpx import GPXVideoExtractor
from mapillary_tools.geotag.video_extractors.native import (
    CAMMVideoExtractor,
    NativeVideoExtractor,
)
from mapillary_tools.mp4 import (
    construct_mp4_parser as cparser,
    mp4_sample_parser as sample_parser,
    simple_mp4_builder,
)


def test_filter_points_by_edit_list():
    assert [] == list(camm_parser._filter_telemetry_by_elst_segments([], []))
    points = [
        geo.Point(time=0, lat=0, lon=0, alt=None, angle=None),
        geo.Point(time=0.23, lat=0, lon=0, alt=None, angle=None),
        geo.Point(time=0.29, lat=0, lon=0, alt=None, angle=None),
        geo.Point(time=0.31, lat=0, lon=0, alt=None, angle=None),
    ]
    assert points == list(camm_parser._filter_telemetry_by_elst_segments(points, []))
    assert [dataclasses.replace(p, time=p.time + 4.4) for p in points] == list(
        camm_parser._filter_telemetry_by_elst_segments(points, [(-1, 3), (-1, 4.4)])
    )

    assert [
        geo.Point(time=0.23 + 4.4, lat=0, lon=0, alt=None, angle=None),
        geo.Point(time=0.31 + 4.4, lat=0, lon=0, alt=None, angle=None),
    ] == list(
        camm_parser._filter_telemetry_by_elst_segments(
            points, [(-1, 3), (-1, 4.4), (0.21, 0.04), (0.30, 0.04)]
        )
    )

    assert [
        geo.Point(time=0.29 + 4.4, lat=0, lon=0, alt=None, angle=None),
        geo.Point(time=0.31 + 4.4, lat=0, lon=0, alt=None, angle=None),
    ] == list(
        camm_parser._filter_telemetry_by_elst_segments(points, [(-1, 4.4), (0.24, 0.3)])
    )


# TODO: use CAMMInfo as input
def encode_decode_empty_camm_mp4(metadata: types.VideoMetadata) -> types.VideoMetadata:
    movie_timescale = 1_000_000

    mvhd: cparser.BoxDict = {
        "type": b"mvhd",
        "data": {
            "creation_time": 1,
            "modification_time": 2,
            "timescale": movie_timescale,
            "duration": int(36000 * movie_timescale),
        },
    }

    empty_mp4: T.List[cparser.BoxDict] = [
        {"type": b"ftyp", "data": b"test"},
        {"type": b"moov", "data": [mvhd]},
    ]
    src = cparser.MP4WithoutSTBLBuilderConstruct.build_boxlist(empty_mp4)
    input_camm_info = uploader.VideoUploader.prepare_camm_info(metadata)
    target_fp = simple_mp4_builder.transform_mp4(
        io.BytesIO(src), camm_builder.camm_sample_generator2(input_camm_info)
    )

    # extract points
    camm_info = camm_parser.extract_camm_info(T.cast(T.BinaryIO, target_fp))

    assert camm_info is not None

    # return metadata
    return types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=T.cast(T.List[geo.Point], camm_info.gps or camm_info.mini_gps),
        make=camm_info.make,
        model=camm_info.model,
    )


def approximate(expected, actual):
    assert len(expected) == len(actual)

    for x, y in zip(expected, actual):
        x = dataclasses.asdict(x)
        y = dataclasses.asdict(y)

        keys = set([*x.keys(), *y.keys()])
        for k in keys:
            if isinstance(x[k], float):
                assert abs(x[k] - y[k]) < 10e-6
            else:
                assert x[k] == y[k]


def test_build_and_parse_points():
    points = [
        geo.Point(time=-0.1, lat=0.01, lon=0.2, alt=None, angle=None),
        geo.Point(time=0.1, lat=0.01, lon=0.2, alt=None, angle=None),
        geo.Point(time=0.23, lat=0.001, lon=0.21, alt=None, angle=None),
        geo.Point(time=0.29, lat=0.002, lon=0.203, alt=None, angle=None),
        geo.Point(time=0.31, lat=0.0025, lon=0.2004, alt=None, angle=None),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=points,
    )
    x = encode_decode_empty_camm_mp4(metadata)
    approximate(
        [
            geo.Point(time=0.1, lat=0.01, lon=0.2, alt=-1.0, angle=None),
            geo.Point(time=0.23, lat=0.001, lon=0.21, alt=-1.0, angle=None),
            geo.Point(time=0.29, lat=0.002, lon=0.203, alt=-1.0, angle=None),
            geo.Point(time=0.31, lat=0.0025, lon=0.2004, alt=-1.0, angle=None),
        ],
        x.points,
    )


def test_build_and_parse_camm_gps_points():
    points = [
        telemetry.CAMMGPSPoint(
            time=-0.1,
            lat=0.01,
            lon=0.2,
            alt=None,
            angle=None,
            epoch_time=1.1,
            gps_fix_type=1,
            horizontal_accuracy=3.3,
            vertical_accuracy=4.4,
            velocity_east=5.5,
            velocity_north=6.6,
            velocity_up=7.7,
            speed_accuracy=8.0,
        ),
        telemetry.CAMMGPSPoint(
            time=0.1,
            lat=0.01,
            lon=0.2,
            alt=None,
            angle=None,
            epoch_time=1.2,
            gps_fix_type=1,
            horizontal_accuracy=3.3,
            vertical_accuracy=4.4,
            velocity_east=5.5,
            velocity_north=6.6,
            velocity_up=7.7,
            speed_accuracy=8.0,
        ),
        telemetry.CAMMGPSPoint(
            time=0.23,
            lat=0.001,
            lon=0.21,
            alt=None,
            angle=None,
            epoch_time=1.3,
            gps_fix_type=1,
            horizontal_accuracy=3.3,
            vertical_accuracy=4.4,
            velocity_east=5.5,
            velocity_north=6.6,
            velocity_up=7.7,
            speed_accuracy=8.0,
        ),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=points,
    )
    x = encode_decode_empty_camm_mp4(metadata)
    approximate(
        [
            telemetry.CAMMGPSPoint(
                time=0.1,
                lat=0.01,
                lon=0.2,
                alt=-1,
                angle=None,
                epoch_time=1.2,
                gps_fix_type=1,
                horizontal_accuracy=3.3,
                vertical_accuracy=4.4,
                velocity_east=5.5,
                velocity_north=6.6,
                velocity_up=7.7,
                speed_accuracy=8.0,
            ),
            telemetry.CAMMGPSPoint(
                time=0.23,
                lat=0.001,
                lon=0.21,
                alt=-1,
                angle=None,
                epoch_time=1.3,
                gps_fix_type=1,
                horizontal_accuracy=3.3,
                vertical_accuracy=4.4,
                velocity_east=5.5,
                velocity_north=6.6,
                velocity_up=7.7,
                speed_accuracy=8.0,
            ),
        ],
        x.points,
    )


def test_build_and_parse_single_points():
    points = [
        geo.Point(time=1.2, lat=0.01, lon=0.2, alt=None, angle=None),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=points,
    )
    x = encode_decode_empty_camm_mp4(metadata)
    approximate(
        [
            geo.Point(time=1.2, lat=0.01, lon=0.2, alt=-1.0, angle=None),
        ],
        x.points,
    )


def test_build_and_parse_single_point_0():
    points = [
        geo.Point(time=0, lat=0.01, lon=0.2, alt=None, angle=None),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=points,
    )
    x = encode_decode_empty_camm_mp4(metadata)
    approximate(
        [
            geo.Point(time=0, lat=0.01, lon=0.2, alt=-1.0, angle=None),
        ],
        x.points,
    )


def test_build_and_parse_single_point_neg():
    points = [
        geo.Point(time=-1.2, lat=0.01, lon=0.2, alt=None, angle=None),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=points,
    )
    x = encode_decode_empty_camm_mp4(metadata)
    approximate([], x.points)


def test_build_and_parse_start_early():
    points = [
        geo.Point(time=-1, lat=0.01, lon=0.2, alt=None, angle=None),
        geo.Point(time=1.2, lat=0.01, lon=0.2, alt=None, angle=None),
        geo.Point(time=1.4, lat=0.01, lon=0.2, alt=None, angle=None),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=points,
    )
    x = encode_decode_empty_camm_mp4(metadata)
    approximate(
        [
            geo.Point(time=1.2, lat=0.01, lon=0.2, alt=-1, angle=None),
            geo.Point(time=1.4, lat=0.01, lon=0.2, alt=-1, angle=None),
        ],
        x.points,
    )


def test_build_and_parse2():
    points = [
        geo.Point(time=0.1, lat=0.01, lon=0.2, alt=None, angle=None),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=points,
        make="test_make汉字",
        model="test_model汉字",
    )
    x = encode_decode_empty_camm_mp4(metadata)
    assert x.make == "test_make汉字"
    assert x.model == "test_model汉字"
    approximate(
        [geo.Point(time=0.09999999988358468, lat=0.01, lon=0.2, alt=-1.0, angle=None)],
        x.points,
    )


def test_build_and_parse9():
    points = [
        geo.Point(time=0.0, lat=0.01, lon=0.2, alt=None, angle=None),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=points,
        make="test_make汉字",
        model="test_model汉字",
    )
    x = encode_decode_empty_camm_mp4(metadata)
    assert [geo.Point(time=0.0, lat=0.01, lon=0.2, alt=-1.0, angle=None)] == x.points


def test_build_and_parse10():
    points = [
        geo.Point(time=0.0, lat=0.01, lon=0.2, alt=None, angle=None),
        geo.Point(time=0.1, lat=0.03, lon=0.2, alt=None, angle=None),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=points,
        make="test_make汉字",
        model="test_model汉字",
    )
    x = encode_decode_empty_camm_mp4(metadata)
    approximate(
        [
            geo.Point(time=0.0, lat=0.01, lon=0.2, alt=-1.0, angle=None),
            geo.Point(time=0.1, lat=0.03, lon=0.2, alt=-1.0, angle=None),
        ],
        x.points,
    )


def test_build_and_parse3():
    points = []
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=points,
        make="test_make汉字",
        model="test_model汉字",
    )
    x = encode_decode_empty_camm_mp4(metadata)
    assert [] == x.points


def test_camm_trak_carries_mvhd_timestamps():
    """Verify that creation_time and modification_time from the source video's
    mvhd are carried into the CAMM track's tkhd and mdhd boxes."""
    movie_timescale = 1_000_000
    src_creation_time = 3_692_845_200  # 2021-01-01 in MP4 epoch
    src_modification_time = 3_692_845_300

    mvhd: cparser.BoxDict = {
        "type": b"mvhd",
        "data": {
            "creation_time": src_creation_time,
            "modification_time": src_modification_time,
            "timescale": movie_timescale,
            "duration": int(36000 * movie_timescale),
        },
    }

    empty_mp4: T.List[cparser.BoxDict] = [
        {"type": b"ftyp", "data": b"test"},
        {"type": b"moov", "data": [mvhd]},
    ]
    src = cparser.MP4WithoutSTBLBuilderConstruct.build_boxlist(empty_mp4)

    points = [
        geo.Point(time=0.1, lat=0.01, lon=0.2, alt=None, angle=None),
        geo.Point(time=0.2, lat=0.02, lon=0.3, alt=None, angle=None),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=points,
    )
    input_camm_info = uploader.VideoUploader.prepare_camm_info(metadata)
    target_fp = simple_mp4_builder.transform_mp4(
        io.BytesIO(src), camm_builder.camm_sample_generator2(input_camm_info)
    )

    # Parse the output MP4 and find the CAMM track
    movie = sample_parser.MovieBoxParser.parse_stream(T.cast(T.BinaryIO, target_fp))
    camm_track = None
    for track in movie.extract_tracks():
        descs = track.extract_sample_descriptions()
        if any(d.get("format") == b"camm" for d in descs):
            camm_track = track
            break

    assert camm_track is not None, "CAMM track not found in output MP4"

    tkhd = camm_track.extract_tkhd_boxdata()
    assert tkhd["creation_time"] == src_creation_time
    assert tkhd["modification_time"] == src_modification_time

    mdhd = camm_track.extract_mdhd_boxdata()
    assert mdhd["creation_time"] == src_creation_time
    assert mdhd["modification_time"] == src_modification_time


def test_build_and_parse_gpx_sourced_camm_gps_points():
    """Test CAMMGPSPoint objects as created from GPX data (zeroed accuracy/velocity)."""
    points = [
        telemetry.CAMMGPSPoint(
            time=0.0,
            lat=37.7749,
            lon=-122.4194,
            alt=10.0,
            angle=None,
            epoch_time=1706000000.0,
            gps_fix_type=3,
            horizontal_accuracy=0.0,
            vertical_accuracy=0.0,
            velocity_east=0.0,
            velocity_north=0.0,
            velocity_up=0.0,
            speed_accuracy=0.0,
        ),
        telemetry.CAMMGPSPoint(
            time=1.0,
            lat=37.7750,
            lon=-122.4195,
            alt=11.0,
            angle=None,
            epoch_time=1706000001.0,
            gps_fix_type=3,
            horizontal_accuracy=0.0,
            vertical_accuracy=0.0,
            velocity_east=0.0,
            velocity_north=0.0,
            velocity_up=0.0,
            speed_accuracy=0.0,
        ),
        telemetry.CAMMGPSPoint(
            time=2.0,
            lat=37.7751,
            lon=-122.4196,
            alt=12.0,
            angle=None,
            epoch_time=1706000002.0,
            gps_fix_type=3,
            horizontal_accuracy=0.0,
            vertical_accuracy=0.0,
            velocity_east=0.0,
            velocity_north=0.0,
            velocity_up=0.0,
            speed_accuracy=0.0,
        ),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=points,
    )
    x = encode_decode_empty_camm_mp4(metadata)
    # Verify points round-trip with epoch_time preserved
    assert len(x.points) == 3
    for original, decoded in zip(points, x.points):
        assert isinstance(decoded, telemetry.CAMMGPSPoint)
        decoded_camm = T.cast(telemetry.CAMMGPSPoint, decoded)
        assert abs(original.epoch_time - decoded_camm.epoch_time) < 10e-6
        assert abs(original.time - decoded_camm.time) < 10e-6
        assert abs(original.lat - decoded_camm.lat) < 10e-6
        assert abs(original.lon - decoded_camm.lon) < 10e-6


def test_prepare_camm_info_gpspoint_with_epoch_time():
    """GPSPoint with valid epoch_time should be converted to CAMMGPSPoint and routed to camm_info.gps."""
    points = [
        telemetry.GPSPoint(
            time=0.0,
            lat=37.7749,
            lon=-122.4194,
            alt=10.0,
            angle=None,
            epoch_time=1706000000.0,
            fix=telemetry.GPSFix.FIX_3D,
            precision=1.5,
            ground_speed=5.0,
        ),
        telemetry.GPSPoint(
            time=1.0,
            lat=37.7750,
            lon=-122.4195,
            alt=11.0,
            angle=None,
            epoch_time=1706000001.0,
            fix=telemetry.GPSFix.FIX_2D,
            precision=2.0,
            ground_speed=6.0,
        ),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.GOPRO,
        points=points,
    )
    camm_info = uploader.VideoUploader.prepare_camm_info(metadata)

    # Should be routed to gps (type 6), not mini_gps (type 5)
    assert camm_info.gps is not None
    assert len(camm_info.gps) == 2
    assert camm_info.mini_gps is None

    # Verify conversion preserved fields
    for original, converted in zip(points, camm_info.gps):
        assert isinstance(converted, telemetry.CAMMGPSPoint)
        assert converted.lat == original.lat
        assert converted.lon == original.lon
        assert converted.alt == original.alt
        assert converted.time == original.time
        # Both point types carry Unix time, so the value passes through
        assert converted.epoch_time == original.epoch_time
        assert converted.get_unix_time() == original.epoch_time

    # Verify fix type was correctly converted from GPSFix enum
    assert camm_info.gps[0].gps_fix_type == 3  # FIX_3D.value
    assert camm_info.gps[1].gps_fix_type == 2  # FIX_2D.value


def test_prepare_camm_info_gpspoint_without_epoch_time():
    """GPSPoint without epoch_time should remain in mini_gps (type 5)."""
    points = [
        telemetry.GPSPoint(
            time=0.0,
            lat=37.7749,
            lon=-122.4194,
            alt=10.0,
            angle=None,
            epoch_time=None,
            fix=telemetry.GPSFix.FIX_3D,
            precision=1.5,
            ground_speed=5.0,
        ),
        telemetry.GPSPoint(
            time=1.0,
            lat=37.7750,
            lon=-122.4195,
            alt=11.0,
            angle=None,
            epoch_time=0,
            fix=telemetry.GPSFix.FIX_2D,
            precision=2.0,
            ground_speed=6.0,
        ),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.GOPRO,
        points=points,
    )
    camm_info = uploader.VideoUploader.prepare_camm_info(metadata)

    # Should stay in mini_gps (type 5)
    assert camm_info.gps is None
    assert camm_info.mini_gps is not None
    assert len(camm_info.mini_gps) == 2


def test_prepare_camm_info_gpspoint_no_fix():
    """GPSPoint with epoch_time but fix=None should infer fix type from altitude."""
    point_with_alt = telemetry.GPSPoint(
        time=0.0,
        lat=37.7749,
        lon=-122.4194,
        alt=10.0,
        angle=None,
        epoch_time=1706000000.0,
        fix=None,
        precision=None,
        ground_speed=None,
    )
    point_without_alt = telemetry.GPSPoint(
        time=1.0,
        lat=37.7750,
        lon=-122.4195,
        alt=None,
        angle=None,
        epoch_time=1706000001.0,
        fix=None,
        precision=None,
        ground_speed=None,
    )
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.GOPRO,
        points=[point_with_alt, point_without_alt],
    )
    camm_info = uploader.VideoUploader.prepare_camm_info(metadata)

    assert camm_info.gps is not None
    assert len(camm_info.gps) == 2
    # With altitude -> 3D fix
    assert camm_info.gps[0].gps_fix_type == 3
    # Without altitude -> 2D fix
    assert camm_info.gps[1].gps_fix_type == 2


def test_prepare_camm_info_mixed_point_types():
    """Test that mixed point types are correctly routed."""
    points: T.List[geo.Point] = [
        # CAMMGPSPoint -> gps
        telemetry.CAMMGPSPoint(
            time=0.0,
            lat=37.7749,
            lon=-122.4194,
            alt=10.0,
            angle=None,
            epoch_time=1706000000.0,
            gps_fix_type=3,
            horizontal_accuracy=1.0,
            vertical_accuracy=2.0,
            velocity_east=0.1,
            velocity_north=0.2,
            velocity_up=0.3,
            speed_accuracy=0.5,
        ),
        # GPSPoint with epoch_time -> converted to CAMMGPSPoint -> gps
        telemetry.GPSPoint(
            time=1.0,
            lat=37.7750,
            lon=-122.4195,
            alt=11.0,
            angle=None,
            epoch_time=1706000001.0,
            fix=telemetry.GPSFix.FIX_3D,
            precision=1.5,
            ground_speed=5.0,
        ),
        # GPSPoint without epoch_time -> mini_gps
        telemetry.GPSPoint(
            time=2.0,
            lat=37.7751,
            lon=-122.4196,
            alt=12.0,
            angle=None,
            epoch_time=None,
            fix=telemetry.GPSFix.FIX_3D,
            precision=1.5,
            ground_speed=5.0,
        ),
        # geo.Point -> mini_gps
        geo.Point(
            time=3.0,
            lat=37.7752,
            lon=-122.4197,
            alt=13.0,
            angle=None,
        ),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.CAMM,
        points=points,
    )
    camm_info = uploader.VideoUploader.prepare_camm_info(metadata)

    # 2 points in gps (CAMMGPSPoint + converted GPSPoint)
    assert camm_info.gps is not None
    assert len(camm_info.gps) == 2
    # Both were already Unix time, so both pass through unchanged
    assert camm_info.gps[0].epoch_time == 1706000000.0
    assert camm_info.gps[1].epoch_time == 1706000001.0

    # 2 points in mini_gps (GPSPoint without epoch + geo.Point)
    assert camm_info.mini_gps is not None
    assert len(camm_info.mini_gps) == 2


def test_prepare_camm_info_gpspoint_roundtrip():
    """GPSPoint with epoch_time should round-trip through CAMM encode/decode with timestamp preserved."""
    points = [
        telemetry.GPSPoint(
            time=0.0,
            lat=37.7749,
            lon=-122.4194,
            alt=10.0,
            angle=None,
            epoch_time=1706000000.0,
            fix=telemetry.GPSFix.FIX_3D,
            precision=1.5,
            ground_speed=5.0,
        ),
        telemetry.GPSPoint(
            time=1.0,
            lat=37.7750,
            lon=-122.4195,
            alt=11.0,
            angle=None,
            epoch_time=1706000001.0,
            fix=telemetry.GPSFix.FIX_3D,
            precision=2.0,
            ground_speed=6.0,
        ),
    ]
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.GOPRO,
        points=points,
    )
    x = encode_decode_empty_camm_mp4(metadata)

    # Should come back as CAMMGPSPoint with epoch time preserved
    assert len(x.points) == 2
    for original, decoded in zip(points, x.points):
        assert isinstance(decoded, telemetry.CAMMGPSPoint)
        decoded_camm = T.cast(telemetry.CAMMGPSPoint, decoded)
        # The wall clock timestamp survives the Unix -> GPS -> Unix round trip
        assert abs(original.epoch_time - decoded_camm.get_unix_time()) < 10e-6
        assert abs(original.lat - decoded_camm.lat) < 10e-6
        assert abs(original.lon - decoded_camm.lon) < 10e-6


def _extract_camm_info_from_points(
    points: T.Sequence[geo.Point],
) -> camm_parser.CAMMInfo:
    """Build an in-memory CAMM mp4 out of points and parse it back."""
    movie_timescale = 1_000_000

    mvhd: cparser.BoxDict = {
        "type": b"mvhd",
        "data": {
            "creation_time": 1,
            "modification_time": 2,
            "timescale": movie_timescale,
            "duration": int(36000 * movie_timescale),
        },
    }
    empty_mp4: T.List[cparser.BoxDict] = [
        {"type": b"ftyp", "data": b"test"},
        {"type": b"moov", "data": [mvhd]},
    ]
    src = cparser.MP4WithoutSTBLBuilderConstruct.build_boxlist(empty_mp4)

    metadata = types.VideoMetadata(
        Path(""), filetype=types.FileType.CAMM, points=list(points)
    )
    input_camm_info = uploader.VideoUploader.prepare_camm_info(metadata)
    target_fp = simple_mp4_builder.transform_mp4(
        io.BytesIO(src), camm_builder.camm_sample_generator2(input_camm_info)
    )

    camm_info = camm_parser.extract_camm_info(T.cast(T.BinaryIO, target_fp))
    assert camm_info is not None
    return camm_info


def test_extract_camm_info_routes_gps_points_to_gps():
    """CAMMGPSPoint is a subclass of geo.Point, so type 6 must be tested first
    or every GPS point silently lands in mini_gps (type 5)."""
    camm_info = _extract_camm_info_from_points(
        [
            telemetry.CAMMGPSPoint(
                time=0.0,
                lat=37.7749,
                lon=-122.4194,
                alt=10.0,
                angle=None,
                epoch_time=1470558405.0,
                gps_fix_type=3,
                horizontal_accuracy=0.0,
                vertical_accuracy=0.0,
                velocity_east=0.0,
                velocity_north=0.0,
                velocity_up=0.0,
                speed_accuracy=0.0,
            )
        ]
    )
    assert camm_info.gps is not None
    assert len(camm_info.gps) == 1
    assert isinstance(camm_info.gps[0], telemetry.CAMMGPSPoint)
    assert not camm_info.mini_gps


def test_extract_camm_info_routes_plain_points_to_mini_gps():
    camm_info = _extract_camm_info_from_points(
        [geo.Point(time=0.0, lat=37.7749, lon=-122.4194, alt=10.0, angle=None)]
    )
    assert not camm_info.gps
    assert camm_info.mini_gps is not None
    assert len(camm_info.mini_gps) == 1
    assert type(camm_info.mini_gps[0]) is geo.Point


def test_camm_gps_timestamps_round_trip_as_unix():
    """process -> build CAMM -> re-read must return the input timestamps.

    mapillary_tools writes Unix time into the CAMM type 6 time_gps_epoch
    field whatever the make, so the serializer must not convert. Makes that
    record GPS time are covered in test_gps_epoch.py.
    """
    unix_times = [1655503450.5, 1655503451.5]
    points = [
        telemetry.CAMMGPSPoint(
            time=float(idx),
            lat=37.7749 + idx * 1e-4,
            lon=-122.4194,
            alt=10.0,
            angle=None,
            epoch_time=unix_time,
            gps_fix_type=3,
            horizontal_accuracy=0.0,
            vertical_accuracy=0.0,
            velocity_east=0.0,
            velocity_north=0.0,
            velocity_up=0.0,
            speed_accuracy=0.0,
        )
        for idx, unix_time in enumerate(unix_times)
    ]
    metadata = types.VideoMetadata(
        Path(""), filetype=types.FileType.CAMM, points=points
    )

    decoded = encode_decode_empty_camm_mp4(metadata).points

    assert [T.cast(telemetry.CAMMGPSPoint, p).epoch_time for p in decoded] == unix_times
    assert [p.get_unix_time() for p in decoded] == unix_times


def test_gpspoint_timestamps_round_trip_as_unix():
    """The same, for GoPro/BlackVue/NMEA sources converted on the way out."""
    unix_time = 1655503450.5
    metadata = types.VideoMetadata(
        Path(""),
        filetype=types.FileType.GOPRO,
        points=[
            telemetry.GPSPoint(
                time=0.0,
                lat=37.7749,
                lon=-122.4194,
                alt=10.0,
                angle=None,
                epoch_time=unix_time,
                fix=telemetry.GPSFix.FIX_3D,
                precision=None,
                ground_speed=None,
            )
        ],
    )

    decoded = encode_decode_empty_camm_mp4(metadata).points

    assert T.cast(telemetry.CAMMGPSPoint, decoded[0]).epoch_time == unix_time


@pytest.mark.parametrize("movie_timescale", [600, 1000, 30000, 90000])
@pytest.mark.parametrize("rate", [1, 5, 10, 18.17])
def test_sample_times_do_not_drift(movie_timescale: int, rate: float):
    points = [
        geo.Point(time=i / rate, lat=0.01, lon=0.2, alt=None, angle=None)
        for i in range(int(600 * rate))
    ]
    media_timescale = camm_builder._media_timescale(movie_timescale)

    time = 0
    for point, sample in zip(
        points, camm_builder.convert_telemetry_to_raw_samples(points, media_timescale)
    ):
        # Off by half a tick at most, also at the end of the track
        assert abs(time / media_timescale - point.time) <= 0.501 / media_timescale
        time += sample.timedelta


def test_sample_duration_overflow():
    def _point(time: float) -> geo.Point:
        return geo.Point(time=time, lat=1, lon=1, alt=None, angle=None)

    # The longest sample duration that fits 32 bits
    samples = list(
        camm_builder.convert_telemetry_to_raw_samples(
            [_point(0), _point(simple_mp4_builder.UINT32_MAX)], 1
        )
    )
    assert [simple_mp4_builder.UINT32_MAX, 0] == [s.timedelta for s in samples]

    # A tick longer fails with an error naming both points, not an assertion
    with pytest.raises(
        camm_builder.SampleDurationOverflowError,
        match=r"The GPS timestamps of the video jump by 1193046\.5 hours between "
        r"0\.000 s and 4294967296\.000 s",
    ):
        list(
            camm_builder.convert_telemetry_to_raw_samples(
                [_point(0), _point(simple_mp4_builder.UINT32_MAX + 1)], 1
            )
        )


# 2022-08-27T05:09:23Z
_RMKN_GPS_TIME = datetime.datetime(
    2022, 8, 27, 5, 9, 23, tzinfo=datetime.timezone.utc
).timestamp()

# 43.7749 N, 11.25495 E, as EXIF writes them
_RMKN_GPS_POSITION = {
    piexif.GPSIFD.GPSLatitudeRef: b"N",
    piexif.GPSIFD.GPSLatitude: ((43, 1), (46, 1), (2964, 100)),
    piexif.GPSIFD.GPSLongitudeRef: b"E",
    piexif.GPSIFD.GPSLongitude: ((11, 1), (15, 1), (1782, 100)),
}


def _rmkn(gps: T.Optional[dict] = None) -> bytes:
    """An RMKN box payload: an EXIF block (TIFF, without the Exif header)"""
    if gps is None:
        gps = {
            piexif.GPSIFD.GPSDateStamp: b"2022:08:27",
            piexif.GPSIFD.GPSTimeStamp: ((5, 1), (9, 1), (23, 1)),
            piexif.GPSIFD.GPSStatus: b"A",
            **_RMKN_GPS_POSITION,
        }
    exif = piexif.dump({"0th": {piexif.ImageIFD.Make: b"RICOH"}, "GPS": gps})
    assert exif.startswith(b"Exif\x00\x00")
    return exif[len(b"Exif\x00\x00") :]


def _udta(*boxes: T.Tuple[bytes, bytes]) -> list:
    """The udta children of a video, as MovieBoxParser.extract_udta_boxdata reads them"""
    data = b"".join(
        cparser.Box32ConstructBuilder({}).Box.build({"type": t, "data": d})
        for t, d in boxes
    )
    return cparser.Box64ConstructBuilder({}).parse_boxlist(data)


def test_extract_rmkn_gps_fix():
    udta = _udta((b"@mak", b"RICOH"), (b"RMKN", _rmkn()))
    fix = camm_parser._extract_rmkn_gps_fix(udta)
    assert fix is not None
    assert fix.unix_time == _RMKN_GPS_TIME
    assert fix.lat == pytest.approx(43.7749)
    assert fix.lon == pytest.approx(11.25495)


def test_extract_rmkn_gps_fix_without_fix():
    void = {
        piexif.GPSIFD.GPSDateStamp: b"2022:08:27",
        piexif.GPSIFD.GPSTimeStamp: ((5, 1), (9, 1), (23, 1)),
        piexif.GPSIFD.GPSStatus: b"V",
        **_RMKN_GPS_POSITION,
    }
    assert camm_parser._extract_rmkn_gps_fix(_udta((b"RMKN", _rmkn(void)))) is None
    # A camera without a fix when the recording starts writes no GPS time
    assert camm_parser._extract_rmkn_gps_fix(_udta((b"RMKN", _rmkn({})))) is None
    no_position = {
        piexif.GPSIFD.GPSDateStamp: b"2022:08:27",
        piexif.GPSIFD.GPSTimeStamp: ((5, 1), (9, 1), (23, 1)),
    }
    assert (
        camm_parser._extract_rmkn_gps_fix(_udta((b"RMKN", _rmkn(no_position)))) is None
    )


def test_extract_rmkn_gps_fix_without_rmkn():
    assert camm_parser._extract_rmkn_gps_fix(_udta((b"@mak", b"RICOH"))) is None
    assert camm_parser._extract_rmkn_gps_fix(_udta((b"RMKN", b"not exif"))) is None


def _write_camm_mp4(
    path: Path, points: T.Sequence[geo.Point], udta: T.Sequence[T.Tuple[bytes, bytes]]
) -> None:
    """Write a CAMM mp4 of points whose moov holds a udta box of the given children"""
    movie_timescale = 1_000_000
    mvhd: cparser.BoxDict = {
        "type": b"mvhd",
        "data": {
            "creation_time": 1,
            "modification_time": 2,
            "timescale": movie_timescale,
            "duration": int(36000 * movie_timescale),
        },
    }
    empty_mp4: T.List[cparser.BoxDict] = [
        {"type": b"ftyp", "data": b"test"},
        {"type": b"moov", "data": [mvhd]},
    ]
    src = cparser.MP4WithoutSTBLBuilderConstruct.build_boxlist(empty_mp4)
    metadata = types.VideoMetadata(
        Path(""), filetype=types.FileType.CAMM, points=list(points)
    )
    camm_generator = camm_builder.camm_sample_generator2(
        uploader.VideoUploader.prepare_camm_info(metadata)
    )

    # transform_mp4 keeps only mvhd and the video tracks of the source moov, so
    # add the udta next to the CAMM track, as the sample generator adds that
    def _generator(fp, moov_children):
        yield from camm_generator(fp, moov_children)
        moov_children.append(
            {"type": b"udta", "data": [{"type": t, "data": d} for t, d in udta]}
        )

    target_fp = simple_mp4_builder.transform_mp4(io.BytesIO(src), _generator)
    path.write_bytes(target_fp.read())


# The first sample is the fix in _rmkn()
_MINI_GPS = [
    geo.Point(time=0.863, lat=43.7749, lon=11.25495, alt=57.9, angle=None),
    geo.Point(time=1.865, lat=43.7749028, lon=11.2549611, alt=58.6, angle=None),
    geo.Point(time=2.867, lat=43.7749167, lon=11.2549694, alt=None, angle=None),
]


def test_camm_extractor_stamps_mini_gps_by_rmkn(tmp_path: Path):
    video = tmp_path / "theta.mp4"
    _write_camm_mp4(video, _MINI_GPS, [(b"RMKN", _rmkn())])

    points = CAMMVideoExtractor(video).extract().points

    assert [type(p) for p in points] == [telemetry.CAMMGPSPoint] * 3
    for point, mini in zip(points, _MINI_GPS):
        # The fix dates the first sample, not the start of the video
        assert point.get_unix_time() == pytest.approx(
            _RMKN_GPS_TIME + mini.time - _MINI_GPS[0].time, abs=1e-3
        )
        assert point.time == pytest.approx(mini.time, abs=1e-3)
        assert point.lat == pytest.approx(mini.lat)
        assert point.lon == pytest.approx(mini.lon)


def test_camm_extractor_keeps_mini_gps_if_rmkn_fix_is_elsewhere(tmp_path: Path):
    video = tmp_path / "theta.mp4"
    # The first sample is 22 m north of the fix
    elsewhere = [dataclasses.replace(p, lat=p.lat + 0.0002) for p in _MINI_GPS[1:]]
    _write_camm_mp4(video, elsewhere, [(b"RMKN", _rmkn())])

    points = CAMMVideoExtractor(video).extract().points

    assert [type(p) for p in points] == [geo.Point] * 2
    assert all(p.get_unix_time() is None for p in points)


def test_camm_extractor_keeps_mini_gps_without_rmkn(tmp_path: Path):
    video = tmp_path / "theta.mp4"
    _write_camm_mp4(video, _MINI_GPS, [(b"@mak", b"RICOH")])

    points = CAMMVideoExtractor(video).extract().points

    assert [type(p) for p in points] == [geo.Point] * 3
    assert all(p.get_unix_time() is None for p in points)


def test_camm_extractor_prefers_type_6_timestamps_to_rmkn(tmp_path: Path):
    video = tmp_path / "camm.mp4"
    epoch_time = _RMKN_GPS_TIME + 3600
    gps = [
        telemetry.CAMMGPSPoint(
            time=float(i),
            lat=43.7749,
            lon=11.25495,
            alt=57.9,
            angle=None,
            epoch_time=epoch_time + i,
            gps_fix_type=3,
            horizontal_accuracy=0.0,
            vertical_accuracy=0.0,
            velocity_east=0.0,
            velocity_north=0.0,
            velocity_up=0.0,
            speed_accuracy=0.0,
        )
        for i in range(3)
    ]
    _write_camm_mp4(video, gps, [(b"RMKN", _rmkn())])

    points = CAMMVideoExtractor(video).extract().points

    assert [p.get_unix_time() for p in points] == pytest.approx(
        [epoch_time, epoch_time + 1, epoch_time + 2], abs=1e-3
    )


def _rmkn_paced(ratio: float) -> T.List[float]:
    """The GPS times of _MINI_GPS dated by the fix in _rmkn(), at ratio"""
    return [
        _RMKN_GPS_TIME + (mini.time - _MINI_GPS[0].time) * ratio for mini in _MINI_GPS
    ]


def test_camm_extractor_paces_mini_gps_by_the_duration_ratio(tmp_path: Path):
    """
    The fix dates the first sample only, so a timelapse runs at
    --video_duration_ratio from it
    """
    video = tmp_path / "theta.mp4"
    _write_camm_mp4(video, _MINI_GPS, [(b"RMKN", _rmkn())])

    for points in [
        CAMMVideoExtractor(video, duration_ratio=10).extract().points,
        NativeVideoExtractor(video, duration_ratio=10).extract().points,
    ]:
        assert [p.get_unix_time() for p in points] == pytest.approx(
            _rmkn_paced(10), abs=1e-3
        )
        assert [p.time for p in points] == pytest.approx(
            [mini.time for mini in _MINI_GPS], abs=1e-3
        )


def test_camm_extractor_ignores_the_duration_ratio_for_type_6(tmp_path: Path):
    """Type 6 samples have GPS times of their own, which pace the video"""
    video = tmp_path / "camm.mp4"
    gps = [
        telemetry.CAMMGPSPoint(
            time=float(i),
            lat=43.7749,
            lon=11.25495,
            alt=57.9,
            angle=None,
            epoch_time=_RMKN_GPS_TIME + i,
            gps_fix_type=3,
            horizontal_accuracy=0.0,
            vertical_accuracy=0.0,
            velocity_east=0.0,
            velocity_north=0.0,
            velocity_up=0.0,
            speed_accuracy=0.0,
        )
        for i in range(3)
    ]
    _write_camm_mp4(video, gps, [(b"RMKN", _rmkn())])

    points = CAMMVideoExtractor(video, duration_ratio=10).extract().points

    assert [p.get_unix_time() for p in points] == pytest.approx(
        [_RMKN_GPS_TIME, _RMKN_GPS_TIME + 1, _RMKN_GPS_TIME + 2], abs=1e-3
    )


def test_the_duration_ratio_reaches_the_tracks_that_sampling_reads(tmp_path: Path):
    """
    Distance sampling reads the track through the factory, interval sampling
    reads the telemetry, and GPX sync reads the clock to place a GPX by: all at
    the --video_duration_ratio that sample_video gives them
    """
    video = tmp_path / "theta.mp4"
    _write_camm_mp4(video, _MINI_GPS, [(b"RMKN", _rmkn())])
    video_sync = VideoSyncOption(duration_ratio=10)

    native = SourceOption(SourceType.NATIVE, num_processes=0, video_sync=video_sync)
    [metadata] = factory.process([video], [native])
    assert isinstance(metadata, types.VideoMetadata)
    gpx = GPXVideoExtractor(video, tmp_path / "track.gpx", video_sync=video_sync)
    native_metadata, _ = gpx._extract_native_video_metadata()

    for points in [
        metadata.points,
        sample_video._read_telemetry(video, 10),
        native_metadata.points,
    ]:
        assert [p.get_unix_time() for p in points] == pytest.approx(
            _rmkn_paced(10), abs=1e-3
        )

    # process has no --video_duration_ratio, and reads it at 1x
    [metadata] = factory.process(
        [video], [SourceOption(SourceType.NATIVE, num_processes=0)]
    )
    assert isinstance(metadata, types.VideoMetadata)
    assert [p.get_unix_time() for p in metadata.points] == pytest.approx(
        _rmkn_paced(1), abs=1e-3
    )
    native_metadata, _ = GPXVideoExtractor(
        video, tmp_path / "track.gpx"
    )._extract_native_video_metadata()
    assert [p.get_unix_time() for p in native_metadata.points] == pytest.approx(
        _rmkn_paced(1), abs=1e-3
    )
