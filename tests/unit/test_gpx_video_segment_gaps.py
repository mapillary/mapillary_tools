# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

"""
A GPS logger, such as that of the Mapillary apps, starts a new segment of its
GPX track where it lost the GPS. Process keeps such a gap inside a video in
its description (MAPGPSTrackGaps).
"""

from __future__ import annotations

import datetime
import typing as T
from pathlib import Path

import pytest
from mapillary_tools import constants, exceptions, types
from mapillary_tools.geotag.video_extractors.gpx import GPXVideoExtractor
from mapillary_tools.geotag.video_extractors.native import NativeVideoExtractor
from mapillary_tools.serializer.description import (
    DescriptionJSONSerializer,
    validate_video_desc,
)

_DATA = Path(__file__).resolve().parent.parent.joinpath("data")

# No GPS of its own, and 5.76 seconds long
NO_GPS_VIDEO = _DATA.joinpath("videos", "sample-5s.mp4")

# GPS of its own, and 12.137125 seconds long
GPS_VIDEO = _DATA.joinpath("gopro_data", "max-360mode.mp4")


def _gps_video_start() -> float:
    """The Unix time of the first frame of GPS_VIDEO, by its GPS clock"""
    points = NativeVideoExtractor(GPS_VIDEO).extract().points
    clock = GPXVideoExtractor._read_video_clock(points)
    assert clock is not None
    return clock.to_unix_time(0)


def _write_gpx(
    path: Path, start: float, segments: T.Sequence[T.Sequence[float]]
) -> Path:
    """
    A GPX track of a segment for each list of times (seconds from start),
    heading north at 10 m/s
    """

    def trkpt(t: float) -> str:
        time = datetime.datetime.fromtimestamp(start + t, datetime.timezone.utc)
        return f'<trkpt lat="{37.0 + t * 10 / 111_320:.7f}" lon="-122.0"><time>{time.isoformat()}</time></trkpt>'

    trksegs = "".join(
        f"<trkseg>{''.join(trkpt(t) for t in times)}</trkseg>" for times in segments
    )
    path.write_text(
        '<?xml version="1.0"?>\n'
        '<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">'
        f"<trk>{trksegs}</trk></gpx>\n"
    )
    return path


def _seconds(first: int, last: int) -> list[float]:
    return [float(t) for t in range(first, last + 1)]


class TestClockPlacedTrack:
    def _extract(self, tmp_path: Path, *segments, **kwargs) -> types.VideoMetadata:
        gpx = _write_gpx(tmp_path / "track.gpx", _gps_video_start(), segments)
        return GPXVideoExtractor(
            GPS_VIDEO, gpx, **{"clip_to_video": True, **kwargs}
        ).extract()

    def test_gap_between_segments_inside_the_video(self, tmp_path, caplog):
        metadata = self._extract(tmp_path, _seconds(-2, 3), _seconds(10, 14))

        assert metadata.track_gaps == [(pytest.approx(3.0), pytest.approx(10.0))]
        assert (
            "Found 2 track segments in the GPX file "
            f"{tmp_path / 'track.gpx'}. Will merge their points into one track by "
            "time for interpolation, keeping a gap of more than 5 seconds between "
            "two segments inside a video as a gap"
        ) in caplog.text
        # The times of the points on either side
        before, after = metadata.track_gaps[0]
        times = [p.time for p in metadata.points]
        assert times[times.index(before) + 1] == after

    def test_segments_a_few_fixes_apart_leave_no_gap(self, tmp_path, monkeypatch):
        metadata = self._extract(tmp_path, _seconds(-2, 3), _seconds(7, 14))
        assert metadata.track_gaps == []

        monkeypatch.setattr(constants, "MAX_GPX_SEGMENT_GAP_SECONDS", 3)
        metadata = self._extract(tmp_path, _seconds(-2, 3), _seconds(7, 14))
        assert metadata.track_gaps == [(pytest.approx(3.0), pytest.approx(7.0))]

    def test_gap_before_the_video_is_none_of_it(self, tmp_path):
        metadata = self._extract(tmp_path, _seconds(-20, -10), _seconds(1, 14))

        assert metadata.track_gaps == []

    def test_gap_after_the_video_is_none_of_it(self, tmp_path):
        metadata = self._extract(tmp_path, _seconds(-2, 11), _seconds(20, 30))

        assert metadata.track_gaps == []

    def test_overlapping_segments_leave_no_gap(self, tmp_path, monkeypatch):
        # As the tracks of two loggers merged into one file, one of them in
        # segments: neither ends where the other starts
        monkeypatch.setattr(constants, "MAX_GPX_SEGMENT_GAP_SECONDS", 3)
        metadata = self._extract(
            tmp_path, _seconds(-2, 14), _seconds(1, 3), _seconds(10, 12)
        )

        assert metadata.track_gaps == []

    def test_overlapping_segments_after_the_video_leave_the_gap(
        self, tmp_path, monkeypatch
    ):
        metadata = self._extract(
            tmp_path,
            _seconds(-2, 3),
            _seconds(10, 14),
            _seconds(3000, 3010),
            _seconds(3005, 3020),
        )

        assert metadata.track_gaps == [(pytest.approx(3.0), pytest.approx(10.0))]

    def test_segments_that_touch_leave_the_gap(self, tmp_path):
        # The next segment starts with the last fix of the one before
        metadata = self._extract(
            tmp_path, _seconds(-2, 3), _seconds(10, 11), _seconds(11, 14)
        )

        assert metadata.track_gaps == [(pytest.approx(3.0), pytest.approx(10.0))]

    def test_segment_that_ends_with_a_repeated_fix(self, tmp_path):
        metadata = self._extract(tmp_path, [*_seconds(-2, 3), 3.0], _seconds(10, 14))

        assert metadata.track_gaps == [(pytest.approx(3.0), pytest.approx(10.0))]

    def test_segments_out_of_order(self, tmp_path):
        metadata = self._extract(tmp_path, _seconds(10, 14), _seconds(-2, 3))

        assert metadata.track_gaps == [(pytest.approx(3.0), pytest.approx(10.0))]

    def test_segment_of_one_point(self, tmp_path, monkeypatch):
        monkeypatch.setattr(constants, "MAX_GPX_SEGMENT_GAP_SECONDS", 2)
        # And out of order
        metadata = self._extract(tmp_path, _seconds(10, 14), [6.0], _seconds(-2, 3))

        assert metadata.track_gaps == [
            (pytest.approx(3.0), pytest.approx(6.0)),
            (pytest.approx(6.0), pytest.approx(10.0)),
        ]

    def test_gap_across_the_start_of_the_video(self, tmp_path):
        metadata = self._extract(tmp_path, _seconds(-20, -3), _seconds(5, 20))

        # Nothing is known of where the video was until the first fix after
        # the gap: no position is interpolated across it
        assert metadata.track_gaps == []
        assert metadata.points[0].time == pytest.approx(5.0)
        assert metadata.points[-1].time == pytest.approx(12.137125)

    def test_gap_across_the_end_of_the_video(self, tmp_path):
        metadata = self._extract(tmp_path, _seconds(-5, 8), _seconds(15, 30))

        assert metadata.track_gaps == []
        assert metadata.points[0].time == pytest.approx(0.0)
        assert metadata.points[-1].time == pytest.approx(8.0)

    def test_no_gap_for_a_limit_that_is_no_number(self, tmp_path, monkeypatch):
        monkeypatch.setattr(constants, "MAX_GPX_SEGMENT_GAP_SECONDS", float("nan"))
        metadata = self._extract(tmp_path, _seconds(-2, 3), _seconds(4, 14))

        assert metadata.track_gaps == []

    def test_gaps_on_the_points_of_the_description(self, tmp_path):
        metadata = self._extract(
            tmp_path, _seconds(-2, 3), _seconds(10, 11), [11.4, 11.5, 11.6, 12, 13]
        )
        assert len(metadata.track_gaps) == 1

        desc = DescriptionJSONSerializer.as_desc(metadata)

        # Each gap is between two points of the track, to the millisecond, as
        # uploading the video splits its track at the gaps
        times = [point[0] for point in desc["MAPGPSTrack"]]
        assert [
            times.index(before) + 1 == times.index(after)
            for before, after in desc["MAPGPSTrackGaps"]
        ] == [True]

    def test_not_kept_for_sampling(self, tmp_path):
        """Only process keeps the gaps: sampling is not changed here"""
        metadata = self._extract(
            tmp_path, _seconds(-2, 3), _seconds(10, 14), clip_to_video=False
        )

        assert metadata.track_gaps == []


class TestTrackAssumedToStartWithTheVideo:
    START = datetime.datetime(2025, 3, 14, 7, 0, 0, tzinfo=datetime.timezone.utc)

    @pytest.fixture(autouse=True)
    def _short_gaps(self, monkeypatch):
        # The video is only 5.76 seconds long
        monkeypatch.setattr(constants, "MAX_GPX_SEGMENT_GAP_SECONDS", 1)

    def _extract(self, tmp_path: Path, *segments) -> types.VideoMetadata:
        gpx = _write_gpx(tmp_path / "track.gpx", self.START.timestamp(), segments)
        return GPXVideoExtractor(NO_GPS_VIDEO, gpx, clip_to_video=True).extract()

    def test_gap_between_segments_inside_the_video(self, tmp_path):
        metadata = self._extract(tmp_path, _seconds(0, 2), [3.5, 4.5, 5.5])

        assert metadata.track_gaps == [(2.0, 3.5)]

    def test_track_of_a_timelapse_leaves_no_gap(self, tmp_path):
        # Twice as long as the video: its frames are paced along all of it
        metadata = self._extract(tmp_path, _seconds(0, 2), [3.5 + t for t in range(10)])

        assert metadata.track_gaps == []
        assert metadata.points[-1].time == 12.5

    def test_gap_across_the_end_of_the_video(self, tmp_path):
        # The track runs on past the end of the video, which is 5.76 seconds
        # long, but not so far as that of a timelapse would
        metadata = self._extract(tmp_path, _seconds(0, 4), _seconds(7, 9))

        assert metadata.track_gaps == []
        assert [p.time for p in metadata.points] == _seconds(0, 4)


class TestDescription:
    def _metadata(self, track_gaps: list[tuple[float, float]]) -> types.VideoMetadata:
        metadata = GPXVideoExtractor(
            NO_GPS_VIDEO,
            _DATA.joinpath("gpx", "sf_30km_h.gpx"),
            clip_to_video=True,
        ).extract()
        metadata.track_gaps = track_gaps
        return metadata

    def test_gaps_in_milliseconds(self):
        metadata = self._metadata([(1.5, 3.25)])

        desc = DescriptionJSONSerializer.as_desc(metadata)

        assert desc["MAPGPSTrackGaps"] == [[1500, 3250]]
        validate_video_desc(desc)
        assert DescriptionJSONSerializer.from_desc(desc).track_gaps == [(1.5, 3.25)]

    def test_no_gaps_no_field(self):
        desc = DescriptionJSONSerializer.as_desc(self._metadata([]))

        assert "MAPGPSTrackGaps" not in desc
        assert DescriptionJSONSerializer.from_desc(desc).track_gaps == []

    @pytest.mark.parametrize("gaps", [[[1500]], [[1500, 3250, 5000]], [["1500", 3250]]])
    def test_invalid_gaps(self, gaps):
        desc = DescriptionJSONSerializer.as_desc(self._metadata([]))
        desc["MAPGPSTrackGaps"] = gaps

        with pytest.raises(exceptions.MapillaryMetadataValidationError):
            validate_video_desc(desc)
