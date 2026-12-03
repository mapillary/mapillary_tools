# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

from __future__ import annotations

import datetime
import logging
import struct
from pathlib import Path

import pytest

from mapillary_tools import (
    exceptions,
    process_geotag_properties as pgp,
    sample_video,
    seventymai_log_parser,
    types,
)
from mapillary_tools.geotag.video_extractors.gpx import GPXVideoExtractor
from mapillary_tools.geotag.video_extractors.native import NativeVideoExtractor

CLIP = "NO20240601-121500-000123F.MP4"
PREVIOUS_CLIP = "NO20240601-121400-000122F.MP4"
NEXT_CLIP = "NO20240601-121600-000124F.MP4"

# The start of the clip by the GPS clock
START = 1717236900


def _box(box_type: bytes, data: bytes) -> bytes:
    return struct.pack(">I", 8 + len(data)) + box_type + data


def _build_video(duration: float) -> bytes:
    """A video with no GPS of its own, as 70mai clips are, of the given duration"""
    ftyp = _box(b"ftyp", b"mp42\x00\x00\x00\x00isomavc1mp42")
    mvhd = struct.pack(">4xIIII", 0, 0, 1000, int(duration * 1000)).ljust(100, b"\x00")
    return ftyp + _box(b"moov", _box(b"mvhd", mvhd))


def _position(t: int) -> tuple[float, float]:
    # As the log writes them, to 6 decimals
    return (
        round(47.3769 + (t - START) * 0.0001, 6),
        round(8.5417 + (t - START) * 0.0002, 6),
    )


def _row(t: int, clip: str = CLIP, status: str = "A", behind: int = 0) -> str:
    # Some cameras log the time "behind" seconds behind UTC
    lat, lon = _position(t)
    return f"{t - behind},{status},{lat:.6f},{lon:.6f},11500,2388,-81,9,40,{clip},0,0,0"


def _rows(times, clip: str = CLIP, behind: int = 0) -> list[str]:
    return [_row(t, clip, behind=behind) for t in times]


def _no_fix_row(clip: str = CLIP) -> str:
    # A camera without a fix writes a placeholder time and no position
    return f"1609430400,V,0.000000,0.000000,0,0,0.00,0.00,0.00,{clip},0,0,0"


def _write(
    folder: Path,
    lines: list[str],
    name: str = "GPSData000001.txt",
    header: bool = True,
) -> None:
    # The camera writes "$V02" each time it starts logging
    folder.joinpath(name).write_text(
        "\n".join(["$V02", *lines] if header else lines) + "\n"
    )


def _clip(folder: Path, name: str = CLIP, duration: float = 60.0) -> Path:
    video_path = folder / name
    video_path.write_bytes(_build_video(duration))
    return video_path


def _extract(video_path: Path) -> list[tuple[float, float, float, float | None]]:
    points = NativeVideoExtractor(video_path).extract().points
    return [(p.time, p.lat, p.lon, p.epoch_time) for p in points]  # type: ignore


def _expected(times, start_time: float) -> list[tuple[float, float, float, float]]:
    return [(t - start_time, *_position(t), float(t)) for t in times]


# The rows of a clip recorded in the middle of a recording: a row every 1.5
# seconds, sometimes a stale fix repeated (START + 4)
CLIP_TIMES = [START + t for t in (0, 1, 3, 4, 6, 7, 9, 10, 12, 13)] + [
    START + t for t in range(15, 60, 2)
]


def test_clip_recorded_with_a_fix(tmp_path: Path):
    video_path = _clip(tmp_path)
    _write(
        tmp_path,
        [
            *_rows(range(START - 60, START, 2), PREVIOUS_CLIP),
            *_rows(CLIP_TIMES[:4]),
            _row(START + 4),
            # Not valid fixes, nor rows of the log
            _no_fix_row(),
            _row(START + 5, status="V"),
            f"{START + 5},A,0.000000,0.000000,0,0,0,0,0,{CLIP},0,0,0",
            f"{START + 5},A, 0.000000,      nan,0,0,0,0,0,{CLIP},0,0,0",
            f"-28801,A,47.377400,8.542700,0,0,0,0,0,{CLIP},0,0,0",
            f"{START + 5},A,47.377400,8.542700,0,0,0,{CLIP},0,0,0",
            f"x,A,47.377400,8.542700,0,0,0,0,0,{CLIP},0,0,0",
            *_rows(CLIP_TIMES[4:]),
            "0,V, 0.000000,      nan,-1,45,0,0,0,0,0,0,0",
            *_rows(range(START + 60, START + 120, 2), NEXT_CLIP),
        ],
    )

    # The first fix marks the start of the clip
    assert _extract(video_path) == _expected(CLIP_TIMES, START)

    metadata = NativeVideoExtractor(video_path).extract()
    assert metadata.filetype == types.FileType.VIDEO
    # Only 70mai dashcams write the log, and they record no model
    assert metadata.make == "70mai" and metadata.model is None


@pytest.mark.parametrize(
    "before",
    [
        [],
        # Rows that name no clip, nor are rows of the log
        ["0,V, 0.000000,      nan,-1,45,0,0,0,0,0,0,0", "1717236800,A,47.3"],
        # The camera logged another recording before
        [*_rows(range(START - 3600, START - 3540, 2), PREVIOUS_CLIP), "$V02"],
    ],
)
def test_first_fix_came_late(tmp_path: Path, before: list[str]):
    # A camera that is switched on records before it has a fix, and some
    # write no rows until then
    video_path = _clip(tmp_path)
    times = [t for t in CLIP_TIMES if START + 20 <= t]
    _write(tmp_path, [*before, *_rows(times)])

    # The last fix marks the end of the clip
    assert _extract(video_path) == _expected(times, times[-1] - 60.0)


def test_short_clip_at_the_top_of_a_log_without_header(tmp_path: Path):
    # A log without "$V02" continues one that is not there, such as one cut or
    # rotated away, so its first rows don't tell when the camera got a fix
    video_path = _clip(tmp_path)
    times = [t for t in CLIP_TIMES if START + 20 <= t]
    _write(tmp_path, _rows(times), header=False)

    assert _extract(video_path) == _expected(times, times[0])


def test_clip_ended_early(tmp_path: Path):
    # The camera stopped recording, and logging, 20 seconds into the clip.
    # Its fixes span much less than the clip, but the camera had a fix when it
    # started the clip: it logged the previous one
    video_path = _clip(tmp_path)
    times = [t for t in CLIP_TIMES if t <= START + 20]
    _write(
        tmp_path,
        [
            *_rows(range(START - 60, START, 2), PREVIOUS_CLIP),
            *_rows(times),
            "$V02",
            *_rows(range(START + 100, START + 160, 2), NEXT_CLIP),
        ],
    )

    # The first fix marks the start of the clip
    assert _extract(video_path) == _expected(times, times[0])


def test_clip_logged_across_a_restart_of_the_log(tmp_path: Path):
    # Where its rows start tells whether the camera had a fix at its start
    video_path = _clip(tmp_path)
    times = [t for t in CLIP_TIMES if t <= START + 10 or START + 30 <= t <= START + 40]
    _write(
        tmp_path,
        [
            *_rows(range(START - 60, START, 2), PREVIOUS_CLIP),
            *_rows(t for t in times if t <= START + 10),
            "$V02",
            *_rows(t for t in times if START + 30 <= t),
        ],
    )

    assert _extract(video_path) == _expected(times, times[0])


def test_short_clip_at_the_top_of_the_next_log(tmp_path: Path):
    # The next log continues the previous one, without "$V02"
    video_path = _clip(tmp_path)
    times = [t for t in CLIP_TIMES if t <= START + 20]
    _write(tmp_path, _rows(range(START - 60, START, 2), PREVIOUS_CLIP))
    _write(tmp_path, _rows(times), name="GPSData000002.txt", header=False)

    assert _extract(video_path) == _expected(times, times[0])


def test_first_fix_came_a_few_seconds_late(tmp_path: Path):
    # As late as a stall of the GPS in the middle of a recording
    video_path = _clip(tmp_path)
    times = [t for t in CLIP_TIMES if START + 6 <= t]
    _write(tmp_path, _rows(times))

    assert _extract(video_path) == _expected(times, times[0])


@pytest.mark.parametrize(
    "no_fix_row",
    [
        _no_fix_row(),
        # Placeholder times of a position without the time of the GPS
        f"1609430400,A,47.376900,8.541700,0,0,0.00,0.00,0.00,{CLIP},0,0,0",
        f"-28801,A,47.376900,8.541700,0,0,0,0,0,{CLIP},0,0,0",
    ],
)
def test_rows_without_a_fix_before_the_first_fix(tmp_path: Path, no_fix_row: str):
    # Others write rows without a fix until then
    video_path = _clip(tmp_path)
    times = [t for t in CLIP_TIMES if START + 3 <= t]
    _write(tmp_path, [no_fix_row, no_fix_row, *_rows(times)])

    assert _extract(video_path) == _expected(times, times[-1] - 60.0)


def test_rows_without_a_fix_after_the_last_fix(tmp_path: Path):
    # The camera lost its fix before the end of the clip
    video_path = _clip(tmp_path)
    times = [t for t in CLIP_TIMES if t < START + 30]
    _write(tmp_path, [*_rows(times), _no_fix_row(), _no_fix_row()])

    assert _extract(video_path) == _expected(times, times[0])


def test_rows_without_a_fix_at_both_ends(tmp_path: Path):
    video_path = _clip(tmp_path)
    _write(tmp_path, [_no_fix_row(), *_rows(CLIP_TIMES[5:-5]), _no_fix_row()])

    with pytest.raises(exceptions.MapillaryVideoGPSNotFoundError):
        NativeVideoExtractor(video_path).extract()


def test_fixes_span_a_few_seconds_more_than_the_clip(tmp_path: Path):
    video_path = _clip(tmp_path, duration=57.5)
    _write(tmp_path, _rows(CLIP_TIMES))
    assert _extract(video_path) == _expected(CLIP_TIMES, START)

    # Placed by the last fix, those that span more than the clip are left out
    _write(tmp_path, [_no_fix_row(), *_rows(CLIP_TIMES)])
    assert _extract(video_path) == _expected(CLIP_TIMES[2:], CLIP_TIMES[-1] - 57.5)


def test_fixes_span_much_more_than_the_clip(tmp_path: Path):
    video_path = _clip(tmp_path, duration=2.0)
    _write(tmp_path, _rows(CLIP_TIMES))

    with pytest.raises(exceptions.MapillaryVideoGPSNotFoundError):
        NativeVideoExtractor(video_path).extract()


def test_no_rows_of_the_clip(tmp_path: Path):
    video_path = _clip(tmp_path)
    with pytest.raises(exceptions.MapillaryVideoGPSNotFoundError):
        NativeVideoExtractor(video_path).extract()

    _write(tmp_path, [*_rows(CLIP_TIMES, PREVIOUS_CLIP), _no_fix_row()])
    with pytest.raises(exceptions.MapillaryVideoGPSNotFoundError):
        NativeVideoExtractor(video_path).extract()


@pytest.mark.parametrize(
    "logged_name",
    [
        "NO20240601-121500-000123F.MP4",
        # A camera that leaves characters of a longer name behind
        "NO20240601-121500-000123F.MP44",
        "NO20240601-121500-000123F.mp4",
        "no20240601-121500-000123f.MP4",
    ],
)
def test_clip_names(tmp_path: Path, logged_name: str):
    video_path = _clip(tmp_path, name="NO20240601-121500-000123F.mp4")
    _write(tmp_path, _rows(CLIP_TIMES, logged_name))

    assert _extract(video_path) == _expected(CLIP_TIMES, START)


REAR_CLIP = "NO20240601-121500-000123B.MP4"


@pytest.mark.parametrize("logged_name", [CLIP, "NO20240601-121500-000123F.MP44"])
def test_rear_clip_takes_the_rows_of_the_front_clip(tmp_path: Path, logged_name: str):
    # The logs name the clips of the front camera only
    video_path = _clip(tmp_path, name=REAR_CLIP)
    _write(
        tmp_path,
        [
            *_rows(range(START - 60, START, 2), PREVIOUS_CLIP),
            *_rows(CLIP_TIMES, logged_name),
            *_rows(range(START + 60, START + 120, 2), NEXT_CLIP),
        ],
    )

    assert _extract(video_path) == _expected(CLIP_TIMES, START)


def test_clip_with_rows_of_its_own_takes_them(tmp_path: Path):
    video_path = _clip(tmp_path, name=REAR_CLIP)
    rear_times = [t for t in CLIP_TIMES if t <= START + 30]
    _write(tmp_path, [*_rows(CLIP_TIMES), *_rows(rear_times, REAR_CLIP)])

    assert _extract(video_path) == _expected(rear_times, START)


@pytest.mark.parametrize(
    "logged_names",
    [
        # Started a second later
        ["NO20240601-121501-000123F.MP4"],
        # Another number
        ["NO20240601-121500-000124F.MP4"],
        # Two clips of other cameras
        [CLIP, "NO20240601-121500-000123I.MP4"],
    ],
)
def test_rear_clip_without_one_front_clip(tmp_path: Path, logged_names: list[str]):
    video_path = _clip(tmp_path, name=REAR_CLIP)
    _write(tmp_path, [row for name in logged_names for row in _rows(CLIP_TIMES, name)])

    with pytest.raises(exceptions.MapillaryVideoGPSNotFoundError):
        NativeVideoExtractor(video_path).extract()


def test_rows_continued_in_the_next_log(tmp_path: Path):
    video_path = _clip(tmp_path)
    _write(tmp_path, _rows(CLIP_TIMES[:10]), name="GPSData000001.txt")
    _write(tmp_path, _rows(CLIP_TIMES[10:]), name="gpsdata000002.TXT")
    # Not a log
    _write(tmp_path, _rows([START - 30]), name="notes.txt")

    assert _extract(video_path) == _expected(CLIP_TIMES, START)


EIGHT_HOURS = 8 * 3600


@pytest.mark.parametrize("behind", [0, EIGHT_HOURS])
@pytest.mark.parametrize(
    "lat, lon, zone",
    [
        # Zurich, in summer, as the other tests
        (47.3769, 8.5417, 2),
        # Santiago de Compostela, in summer, far west of the zone
        (42.88, -8.54, 2),
        # Kashgar, China, far west of the zone
        (39.47, 75.99, 8),
        (55.16, 61.40, 5),
        (53.90, 27.56, 3),
        # New York, in summer
        (40.71, -74.01, -4),
        (21.31, -157.86, -10),
        # Apia, Samoa: across the date line
        (-13.83, -171.76, 13),
        # Sydney, in winter
        (-33.87, 151.21, 10),
    ],
)
def test_log_clock(tmp_path: Path, lat: float, lon: float, zone: int, behind: int):
    # The file name of the clip has the time of the camera's clock, in local
    # time. Some cameras log the GPS time in UTC, others 8 hours behind
    clock = datetime.datetime.fromtimestamp(
        START + zone * 3600, tz=datetime.timezone.utc
    )
    name = clock.strftime("NO%Y%m%d-%H%M%S-000123F.MP4")
    video_path = _clip(tmp_path, name=name)
    _write(
        tmp_path,
        [
            f"{t - behind},A,{lat:.6f},{lon:.6f},0,0,0,0,0,{name},0,0,0"
            for t in CLIP_TIMES
        ],
    )

    points = NativeVideoExtractor(video_path).extract().points
    assert [(p.time, p.epoch_time) for p in points] == [  # type: ignore
        (float(t - START), float(t)) for t in CLIP_TIMES
    ]


def test_clip_without_a_clock_takes_that_of_the_other_clips(tmp_path: Path):
    # Recorded before the camera set its clock, which started at 2021-01-01
    name = "NO20210101-000512-000123F.MP4"
    video_path = _clip(tmp_path, name=name)
    _write(
        tmp_path,
        [
            *_rows(range(START - 60, START, 2), PREVIOUS_CLIP, behind=EIGHT_HOURS),
            *_rows(CLIP_TIMES, name, behind=EIGHT_HOURS),
            *_rows(range(START + 60, START + 120, 2), NEXT_CLIP, behind=EIGHT_HOURS),
        ],
    )

    assert _extract(video_path) == _expected(CLIP_TIMES, START)


def test_clip_name_decides_over_the_other_clips(tmp_path: Path):
    # Logged in UTC after an update of the camera, after clips logged 8 hours
    # behind, in the next log
    video_path = _clip(tmp_path)
    _write(
        tmp_path,
        [
            *_rows(range(START - 3600, START - 3540, 2), PREVIOUS_CLIP, EIGHT_HOURS),
            *_rows(range(START - 3540, START - 3480, 2), NEXT_CLIP, EIGHT_HOURS),
        ],
    )
    _write(tmp_path, _rows(CLIP_TIMES), name="GPSData000002.txt")

    assert _extract(video_path) == _expected(CLIP_TIMES, START)


@pytest.mark.parametrize(
    "lat, lon, behind, clips",
    [
        # San Francisco, with the camera's clock in the time of China (UTC+8):
        # 16 hours ahead of the log, which is UTC-8 a day later
        (37.77, -122.42, EIGHT_HOURS, ["NO20240601-181500-000123F.MP4"]),
        # Zurich, with the camera's clock in the time of China and a log in
        # UTC: as a log 8 hours behind in a zone at UTC+0
        (47.3769, 8.5417, 0, ["NO20240601-181500-000123F.MP4"]),
        # London in winter (UTC+0), with a log 8 hours behind: the same
        (51.51, -0.13, EIGHT_HOURS, ["NO20240601-101500-000123F.MP4"]),
        # Zurich: a clip without a clock, and clips that tell opposite clocks
        (
            47.3769,
            8.5417,
            EIGHT_HOURS,
            [
                "NO20210101-000512-000123F.MP4",
                "NO20240601-121400-000122F.MP4",
                "NO20240601-041600-000124F.MP4",
            ],
        ),
    ],
)
def test_clock_not_told(
    tmp_path: Path, caplog, lat: float, lon: float, behind: int, clips: list[str]
):
    video_path = _clip(tmp_path, name=clips[0])
    times = {clips[0]: CLIP_TIMES}
    times.update({clip: [START + 60 * n] for n, clip in enumerate(clips[1:], 1)})
    _write(
        tmp_path,
        [
            f"{t - behind},A,{lat:.6f},{lon:.6f},0,0,0,0,0,{clip},0,0,0"
            for clip, clip_times in times.items()
            for t in clip_times
        ],
    )

    with caplog.at_level(logging.WARNING, logger=seventymai_log_parser.LOG.name):
        with pytest.raises(exceptions.MapillaryVideoGPSNotFoundError):
            NativeVideoExtractor(video_path).extract()
    assert "8 hours behind UTC" in caplog.text


def test_clip_at_utc_0_takes_the_clock_of_the_other_clips(tmp_path: Path):
    # Recorded at UTC+0 (as in the UK in winter), with a log 8 hours behind,
    # which its name does not tell: the other clips in the log, at UTC+1 (as in
    # summer), do
    name = "NO20240601-101500-000123F.MP4"
    video_path = _clip(tmp_path, name=name)
    summer_clips = ["NO20240601-111400-000122F.MP4", "NO20240601-111600-000124F.MP4"]
    _write(
        tmp_path,
        [
            *_rows(CLIP_TIMES, name, behind=EIGHT_HOURS),
            *[
                _row(START + 60 * n, clip, behind=EIGHT_HOURS)
                for n, clip in enumerate(summer_clips, 1)
            ],
        ],
    )

    assert _extract(video_path) == _expected(CLIP_TIMES, START)


# Some cameras log whole sessions with positions but without GPS time (-28801).
# Their clips are timed by the camera's clock in their names, which here is 2
# hours (UTC+2) and 20 seconds ahead of UTC, and the rows of a clip, which the
# camera writes every 2 seconds here


def _camera_name(utc: int, number: int, ahead: int = 2 * 3600 + 20) -> str:
    clock = datetime.datetime.fromtimestamp(utc + ahead, tz=datetime.timezone.utc)
    return clock.strftime(f"NO%Y%m%d-%H%M%S-{number:06d}F.MP4")


def _untimed_row(t: int, clip: str) -> str:
    lat, lon = _position(t)
    return f"-28801,A,{lat:.6f},{lon:.6f},11500,2388,-81,9,40,{clip},0,0,0"


def _timed_session(
    start: int, clips: int, behind: int = 0, ahead: int = 2 * 3600 + 20
) -> list[str]:
    # A session of one-minute clips with GPS time, from the UTC time start
    return [
        "$V02",
        *(
            _row(t, _camera_name(start + 60 * n, 100 + n, ahead), behind=behind)
            for n in range(clips)
            for t in range(start + 60 * n, start + 60 * n + 60, 2)
        ),
    ]


UNTIMED_CLIP = _camera_name(START, 123)


def _expected_untimed(times, start_time: float):
    return [(t - start_time, *_position(t), float(t)) for t in times]


@pytest.mark.parametrize("behind", [0, EIGHT_HOURS])
def test_clip_without_gps_time(tmp_path: Path, behind: int):
    video_path = _clip(tmp_path, name=UNTIMED_CLIP)
    times = range(START, START + 60, 2)
    _write(
        tmp_path,
        [
            *_timed_session(START - 3600, 4, behind=behind),
            "$V02",
            *(
                _untimed_row(t, _camera_name(START - 60, 122))
                for t in range(START - 60, START, 2)
            ),
            *(_untimed_row(t, UNTIMED_CLIP) for t in times),
        ],
        header=False,
    )

    # The first row is the start of the clip, by the camera's clock
    assert _extract(video_path) == _expected_untimed(times, START)


def test_clip_without_gps_time_takes_the_nearest_clock(tmp_path: Path):
    # The camera's clock drifts: 40 seconds more ahead two days later
    video_path = _clip(tmp_path, name=_camera_name(START, 123, ahead=7260))
    times = range(START, START + 60, 2)
    _write(
        tmp_path,
        [
            *_timed_session(START - 2 * 86400, 8, ahead=7220),
            *_timed_session(START - 3600, 8, ahead=7260),
            "$V02",
            *(
                _untimed_row(t, _camera_name(START - 60, 122, 7260))
                for t in range(START - 60, START, 2)
            ),
            *(_untimed_row(t, _camera_name(START, 123, 7260)) for t in times),
        ],
        header=False,
    )

    assert _extract(video_path) == _expected_untimed(times, START)


def test_clip_without_gps_time_at_the_start_of_a_session(tmp_path: Path):
    # The camera started logging 44 seconds into the clip, and logged up to its end
    video_path = _clip(tmp_path, name=UNTIMED_CLIP)
    times = range(START + 44, START + 61, 2)
    _write(
        tmp_path,
        [
            *_timed_session(START - 3600, 4),
            "$V02",
            *(_untimed_row(t, UNTIMED_CLIP) for t in times),
        ],
        header=False,
    )

    # The last row is the end of the clip
    assert _extract(video_path) == _expected_untimed(times, START)


@pytest.mark.parametrize("late_clip_first", [True, False])
def test_clock_not_set_by_a_clip_whose_first_fix_came_late(
    tmp_path: Path, late_clip_first: bool
):
    # A clip whose first fix came 30 seconds in: at the start of a session, or
    # after rows without a fix. Its first fix is not its start
    late = _camera_name(START - 3600, 100)
    late_rows = [
        *([] if late_clip_first else [_no_fix_row(late)] * 15),
        *(_row(t, late) for t in range(START - 3570, START - 3540, 2)),
    ]
    full = [
        _row(t, _camera_name(START - 3540, 101))
        for t in range(START - 3540, START - 3480, 2)
    ]
    first = (
        []
        if late_clip_first
        else [
            _row(t, _camera_name(START - 3660, 99))
            for t in range(START - 3660, START - 3600, 2)
        ]
    )
    video_path = _clip(tmp_path, name=UNTIMED_CLIP)
    times = range(START, START + 60, 2)
    _write(
        tmp_path,
        [
            *first,
            *late_rows,
            *full,
            "$V02",
            *(_untimed_row(t, UNTIMED_CLIP) for t in times),
        ],
    )

    assert _extract(video_path) == _expected_untimed(times, START)


CLOCK_SET_BACK = 3600 + 20


@pytest.mark.parametrize(
    "name, lines, reason",
    [
        # No clip with GPS time to set the camera's clock by
        (
            UNTIMED_CLIP,
            [*(_untimed_row(t, UNTIMED_CLIP) for t in range(START, START + 60, 2))],
            "within 3 days",
        ),
        # The camera's clock was reset to the start of 2021: the clips with
        # GPS time are years away by that clock
        (
            "NO20210101-000200-000123F.MP4",
            [
                *_timed_session(START - 3600, 4),
                "$V02",
                *(
                    _untimed_row(t, "NO20210101-000200-000123F.MP4")
                    for t in range(START, START + 60, 2)
                ),
            ],
            "within 3 days",
        ),
        # The camera's clock was set back an hour before the clip: the clips
        # with GPS time before it and after it disagree
        (
            _camera_name(START, 123, CLOCK_SET_BACK),
            [
                *_timed_session(START - 7200, 6),
                "$V02",
                *(
                    _untimed_row(t, _camera_name(START, 123, CLOCK_SET_BACK))
                    for t in range(START, START + 60, 2)
                ),
                *_timed_session(START + 3600, 3, ahead=CLOCK_SET_BACK),
            ],
            "clock changed",
        ),
        # The same, with all the clips with GPS time before the clip: the ones
        # that would set the clock disagree
        (
            _camera_name(START, 123, CLOCK_SET_BACK),
            [
                *_timed_session(START - 7200, 4),
                *_timed_session(START - 1800, 3, ahead=CLOCK_SET_BACK),
                "$V02",
                *(
                    _untimed_row(t, _camera_name(START, 123, CLOCK_SET_BACK))
                    for t in range(START, START + 60, 2)
                ),
            ],
            "clock changed",
        ),
        # A name without the time of the camera's clock
        (
            "clip.MP4",
            [
                *_timed_session(START - 3600, 4),
                "$V02",
                *(_untimed_row(t, "clip.MP4") for t in range(START, START + 60, 2)),
            ],
            "no time of the camera's clock",
        ),
        # Rows that span much more than the clip
        (
            UNTIMED_CLIP,
            [
                *_timed_session(START - 3600, 4),
                "$V02",
                *(_untimed_row(t, UNTIMED_CLIP) for t in range(START, START + 120, 2)),
            ],
            "rows span",
        ),
    ],
)
def test_clip_without_gps_time_not_placed(
    tmp_path: Path, caplog, name: str, lines: list[str], reason: str
):
    video_path = _clip(tmp_path, name=name)
    _write(tmp_path, ["$V02", *lines], header=False)

    with caplog.at_level(logging.WARNING, logger=seventymai_log_parser.LOG.name):
        with pytest.raises(exceptions.MapillaryVideoGPSNotFoundError):
            NativeVideoExtractor(video_path).extract()
    assert "Ignoring the GPS log of" in caplog.text
    assert reason in caplog.text


def test_make_and_model_of_the_clip_kept(tmp_path: Path):
    # A clip that records a make and model of its own keeps them
    video_path = _clip(tmp_path)
    data = video_path.read_bytes()
    udta = _box(b"udta", _box(b"@mak", b"Acme") + _box(b"@mod", b"Dash 1"))
    ftyp_size = struct.unpack(">I", data[:4])[0]
    moov = data[ftyp_size + 8 :]
    video_path.write_bytes(data[:ftyp_size] + _box(b"moov", moov + udta))
    _write(tmp_path, _rows(CLIP_TIMES))

    metadata = NativeVideoExtractor(video_path).extract()
    assert (metadata.make, metadata.model) == ("Acme", "Dash 1")


def test_log_read_once_for_all_its_clips(tmp_path: Path):
    _write(
        tmp_path,
        [*_rows(CLIP_TIMES), *_rows(range(START + 60, START + 120, 2), NEXT_CLIP)],
    )
    seventymai_log_parser._index_log.cache_clear()

    assert _extract(_clip(tmp_path)) == _expected(CLIP_TIMES, START)
    assert _extract(_clip(tmp_path, name=NEXT_CLIP)) == _expected(
        range(START + 60, START + 120, 2), START + 60
    )
    assert seventymai_log_parser._index_log.cache_info().misses == 1


def test_file_types(tmp_path: Path):
    video_path = _clip(tmp_path)
    _write(tmp_path, _rows(CLIP_TIMES))

    assert NativeVideoExtractor(video_path, filetypes={types.FileType.VIDEO}).extract()
    # Not one of the native file types
    with pytest.raises(exceptions.MapillaryVideoGPSNotFoundError):
        NativeVideoExtractor(video_path, filetypes={types.FileType.CAMM}).extract()


def test_process(tmp_path: Path):
    video_path = _clip(tmp_path)
    _write(tmp_path, _rows(CLIP_TIMES))

    [metadata] = pgp.process_geotag_properties(
        tmp_path,
        None,
        geotag_source=[],
        geotag_source_path=None,
        video_geotag_source=[],
    )

    assert isinstance(metadata, types.VideoMetadata), metadata
    assert metadata.filename == video_path
    assert [(p.time, p.lat, p.lon) for p in metadata.points] == [
        (t - START, *_position(t)) for t in CLIP_TIMES
    ]


def test_sample_video_reads_the_clock(tmp_path: Path):
    video_path = _clip(tmp_path)
    _write(tmp_path, _rows(CLIP_TIMES))

    points = sample_video._read_telemetry(video_path)
    assert sample_video._gps_clock_start_time(
        points
    ) == datetime.datetime.fromtimestamp(START, tz=datetime.timezone.utc)


def test_gpx_sync(tmp_path: Path):
    video_path = _clip(tmp_path)
    _write(tmp_path, _rows(CLIP_TIMES))
    gpx_path = tmp_path / "track.gpx"
    gpx_path.write_text(
        '<gpx version="1.1" creator="test"><trk><trkseg>'
        '<trkpt lat="47.1" lon="8.1"><time>2024-06-01T10:14:50Z</time></trkpt>'
        '<trkpt lat="47.2" lon="8.2"><time>2024-06-01T10:15:00Z</time></trkpt>'
        '<trkpt lat="47.3" lon="8.3"><time>2024-06-01T10:15:10Z</time></trkpt>'
        "</trkseg></trk></gpx>"
    )
    # The GPX track is placed by the GPS clock of the log
    video_metadata = GPXVideoExtractor(video_path, gpx_path).extract()
    assert [p.time for p in video_metadata.points] == [-10.0, 0.0, 10.0]
