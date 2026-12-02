# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

"""
Read the GPS of a 70mai dashcam clip from the GPS log that the camera writes beside
its clips (GPSData000001.txt): the clips themselves have no GPS that can be read.

The log is text: a line "$V02" each time the camera starts logging, then a row per
fix, for many clips and hours:

    1717236900,A,47.376900,8.541700,9000,1250,-81,9,40,NO20240601-121500-000123F.MP4,0,0,0

The columns are the Unix time of the fix, the fix status (A: valid), the latitude and
the longitude in degrees, the course in centidegrees, the speed in cm/s, three
unknown values, the clip being recorded, and three unknown values. Rows that are not
valid fixes have no position, or a placeholder time (0, -28801, the start of 2021),
or null island. Some cameras write such rows, naming the clip, until they have a
fix. Others write none, or name no clip in them ("0").

The Unix time is UTC on some cameras, and 8 hours behind UTC on others, whose
firmware takes the UTC time of the GPS for the local time of China (UTC+8). The
file name of a clip tells which, if the camera's clock is set to local time: it is
the time of that clock at the start of the clip, so the difference from the time
of its first fix is the time zone where it was recorded, once the log's time is
UTC. Time zones are within about 3 hours of the solar time of their longitude, and
the two clocks are 8 hours apart, so at most one gives a zone that fits. A clip
whose name fits neither, as when the camera's clock was not set, takes the clock
that most of the other clips in the logs fit. If none fits, the log is not used.

A clock that is not set to local time can fit the wrong one. Set to the time of
China, as the camera's placeholder times are (the start of 2021 in China), with a
log in UTC, it reads as a log 8 hours behind in a zone at UTC+0, which fits from
about 60°W to 60°E. So that reading is not counted: such a clip takes the clock of
the other clips, if they tell. A log 8 hours behind in a zone at UTC+0 (the UK in
winter, Iceland, West Africa) is not told by its own clip names either. A clock in
UTC with a log 8 hours behind reads as a log 8 hours behind in a zone at UTC+0,
which is not counted, or as a log in UTC in a zone at UTC+8, which fits only from
about 60°E to 180°E. So it is not told, except there: it can't be told from a log
in UTC in China (UTC+8), and is taken as such, 8 hours early.

The rows name the clips of the front camera (NO20240601-121500-000123F.MP4). A clip
of another camera, such as the rear one (...000123B.MP4), is recorded with the front
clip of the same name but for the letter of its camera, so it takes the rows of
that clip if the logs name no clip of its own.

Some cameras log whole sessions without the time of the GPS: their rows have a
position, but a placeholder time (-28801). The clips of such a session are timed by
the camera's clock in their names, as set by the clips with GPS time in the logs
that started nearest to them by that clock, as it drifts seconds a day: the clock
is the time in the name of such a clip less the time of its first fix. Rows are
placed in the clip as the camera writes them, every second or two (as in those
clips), with a fix or not, from the start of the clip. Unless it is the first clip
after "$V02" and its rows span much less than it: then they run up to its end.
Only clips with GPS time within 3 days of the clip by the camera's clock set it,
and only if they agree within a minute, the nearest before and after it included.
So a clip whose clock was reset, or changed (as for summer time) between it and
those clips, is not placed, nor one without such clips: the log is not used. A
change with the clips with GPS time all on one side of it is not noticed: the
clips on the other side are off by the change.

The rows carry the GPS time of the fixes, not their time in the video. A camera
that has a fix when a clip starts, as in the middle of a recording, writes the first
row of the clip within about a second of its start, and the last within a few
seconds of its end: it writes a row every 1 to 1.5 seconds, and repeats a stale fix
while its GPS stalls, for up to 5 seconds. So the first fix of the clip is taken as
its start. A camera that is switched on records before it has a fix: its first fix
comes seconds, at times minutes, into the clip. Then the last fix of the clip is
taken as its end instead, if the camera wrote rows without a fix that name the clip
before its first fix, or if the clip is the first that the camera logged after it
started logging ("$V02") and its fixes span much less than the clip. Any other clip
whose fixes span much less ended early, as the camera stopped recording it: the
next line of the log is "$V02".
"""

from __future__ import annotations

import collections
import datetime
import functools
import logging
import math
import os
import re
import statistics
import typing as T
from pathlib import Path

import construct as C

from . import telemetry
from .mp4 import construct_mp4_parser as cparser, simple_mp4_parser as sparser

LOG = logging.getLogger(__name__)

# GPSData000001.txt, GPSData000002.txt, ... compared case-insensitively
_LOG_NAME_PREFIX = "gpsdata"
_LOG_NAME_SUFFIX = ".txt"

_NUM_COLUMNS = 13
_CLIP_COLUMN = 9

# The fixes of the first clip that the camera logged after it started logging
# span all of it but for a stall of its GPS, up to 6 seconds in the logs seen,
# if it had a fix from the start of the clip. If its first fix came late, as
# when the camera was switched on, they span at least 9 seconds less
_MAX_MISSING_SECONDS = 8.0

# Where the first run of the rows of a clip is in a log: right after "$V02" (or
# after rows that name no clip), where the camera started logging, or elsewhere:
# after rows of another clip, or at the top of a log without "$V02", which
# continues a log
_AFTER_HEADER = "header"
_AFTER_CLIP = "clip"

# The fixes may span a few seconds more than the clip, as the camera may repeat
# the last fix of the previous clip as the first of the next. More than this,
# they are not of the clip as it is (e.g. a timelapse)
_MAX_EXCESS_SECONDS = 5.0

# The time that some cameras write in the rows before they have the time of the
# GPS: the start of 2021 in China (UTC+8). Others write 0 or -28801
_PLACEHOLDER_TIME = 1609430400

# The seconds to add to the times of a log to make them UTC: none, or 8 hours
# if the camera takes the UTC time of its GPS for the local time of China
_CLOCK_SHIFTS = (0, 8 * 3600)

# Time zones are within about 3 hours of the solar time of their longitude (most
# in west China: UTC+8 at 74°E, where the sun says UTC+5), and from UTC-12 to
# UTC+14
_MAX_ZONE_FROM_SOLAR_HOURS = 4.0
_MIN_ZONE_HOURS = -12.0
_MAX_ZONE_HOURS = 14.0

# A clock in the time of China (UTC+8) with a log in UTC reads as a log 8 hours
# behind in a zone at UTC+0, give or take the drift of the clock
_MAX_DRIFT_HOURS = 0.5

# A clip without GPS time is timed by the camera's clock as set by this many clips
# with GPS time nearest to it (see _camera_clock), and by the rows they write
# every second or so, which needs that many rows of each
_CLOCK_SAMPLES = 5
_MIN_PERIOD_ROWS = 5

# The camera's clock drifts seconds a day (up to about 5 on the cameras seen), and
# may be reset (to the start of 2021) or changed (as for summer time). So only the
# clips with GPS time that started at most 3 days before or after the clip by
# that clock set it, which keeps the drift to about 15 seconds (on a log with
# sessions without GPS time, the 5th nearest is at most 11 hours away), and only
# if they agree within a minute: those that set it, and the nearest before and
# after the clip
_MAX_CLOCK_SAMPLE_SECONDS = 3 * 86400
_MAX_CLOCK_SPREAD_SECONDS = 60.0

# The time of the camera's clock at the start of a clip, in its file name
# (NO20240601-121500-000123F.MP4)
_CLIP_CLOCK_PATTERN = re.compile(r"[a-z]*(\d{8}-\d{6})(?!\d)")

# A clip name (casefolded) that ends with the letter of its camera, after its
# number: F for the front camera
_CAMERA_LETTER_PATTERN = re.compile(r"([a-z]*\d{8}-\d{6}-\d+)[a-z]")


class _Row(T.NamedTuple):
    # (Unix time, latitude, longitude), or None if the row is not a valid fix
    fix: tuple[int, float, float] | None
    # (latitude, longitude) of a row with a valid position, with or without a
    # time (see _untimed_points)
    position: tuple[float, float] | None = None


class _LogIndex(T.NamedTuple):
    # The byte ranges of the runs of lines that name each clip, and where each
    # run is (see _AFTER_HEADER)
    runs: dict[str, list[tuple[int, int, str]]]
    # The seconds to add to the times of each clip to make them UTC, as its
    # file name tells (see _clock_shift_of_clip), for the clips whose name tells
    clock_shifts: dict[str, int]
    # The clips by their name without the letter of their camera (see
    # _front_clip_key)
    clips_by_name: dict[str, list[str]]
    # (time of the camera's clock in its name, that time minus the time of its
    # first fix in the log, name) of the clips that continue a recording (see
    # _camera_clock)
    clock_samples: list[tuple[float, float, str]]


def extract_points(video_path: Path) -> list[telemetry.GPSPoint] | None:
    """
    Return the GPS points of the clip from the logs in its folder, sorted by time,
    or None if there are no logs, no valid fixes of the clip in them, or they do
    not fit the clip, or the clip names in them do not tell whether their times are
    UTC. Point time is the time in the video, and epoch_time is the Unix time of
    the fix, in UTC.
    """
    folder = video_path.parent
    try:
        log_paths = _find_log_paths(folder, folder.stat().st_mtime_ns)
    except OSError as ex:
        LOG.debug("Unable to list %s for GPS logs: %s", folder, ex)
        return None

    if not log_paths:
        return None

    logs: list[tuple[Path, _LogIndex]] = []
    for log_path in log_paths:
        try:
            logs.append((log_path, _load_index(log_path)))
        except OSError as ex:
            LOG.warning("Unable to read the GPS log %s: %s", log_path, ex)
    indices = [index for _, index in logs]

    key = video_path.stem.casefold()
    if not any(key in index.runs for index in indices):
        # The logs name the clips of the front camera only: a clip of another
        # camera takes the rows of the front clip that started with it
        front_key = _front_clip_key(key, indices)
        if front_key is None:
            LOG.debug("No rows of %s in the GPS logs %s", video_path.name, log_paths)
            return None
        LOG.debug(
            "Reading the GPS of %s from the rows of %s in the GPS logs",
            video_path.name,
            front_key,
        )
        key = front_key

    # The rows of the clip in the order the camera wrote them, which may be
    # continued in the next log, and whether they are the first rows that the
    # camera wrote after it started logging
    rows: list[_Row] = []
    first_logged: bool | None = None
    for log_path, index in logs:
        try:
            clip_rows, begins = _read_clip_rows(log_path, index, key)
        except OSError as ex:
            LOG.warning("Unable to read the GPS log %s: %s", log_path, ex)
            continue
        if first_logged is None and begins is not None:
            first_logged = begins == _AFTER_HEADER
        rows.extend(clip_rows)

    fix_indices = [idx for idx, row in enumerate(rows) if row.fix is not None]
    if not fix_indices:
        if any(row.position is not None for row in rows):
            return _untimed_points(video_path, key, rows, first_logged, logs)
        LOG.debug("No fixes of %s in the GPS logs %s", video_path.name, log_paths)
        return None

    duration = _read_duration(video_path)
    if duration is None:
        return None

    # The positions by time, without the stale fixes that the camera repeats
    fixes: dict[int, tuple[float, float]] = {}
    for idx in fix_indices:
        fix = rows[idx].fix
        assert fix is not None
        fixes.setdefault(fix[0], (fix[1], fix[2]))
    times = sorted(fixes)

    span = times[-1] - times[0]
    if duration + _MAX_EXCESS_SECONDS < span:
        LOG.warning(
            "Ignoring the GPS log of %s: its fixes span %d seconds, more than the %.1f seconds of the video",
            video_path.name,
            span,
            duration,
        )
        return None

    no_fix_at_start = 0 < fix_indices[0]
    no_fix_at_end = fix_indices[-1] < len(rows) - 1
    if no_fix_at_start and no_fix_at_end:
        LOG.warning(
            "Ignoring the GPS log of %s: the camera had no fix at the start nor at the end of the clip, so its fixes cannot be placed in the video",
            video_path.name,
        )
        return None

    clock_shift = _clock_shift(key, indices)
    if clock_shift is None:
        LOG.warning(
            "Ignoring the GPS log of %s: some 70mai cameras log the GPS time 8 hours behind UTC, and the clip names in the log, which have the time of the camera's clock, do not tell whether this one does",
            video_path.name,
        )
        return None
    if clock_shift:
        LOG.debug(
            "Adding %d hours to the times of %s in the GPS log",
            clock_shift // 3600,
            video_path.name,
        )

    if no_fix_at_start or (
        first_logged and not no_fix_at_end and _MAX_MISSING_SECONDS < duration - span
    ):
        # The camera got its first fix after it started recording the clip
        start_time = float(times[-1]) - duration
    else:
        start_time = float(times[0])

    return [
        telemetry.GPSPoint(
            time=t - start_time,
            lat=fixes[t][0],
            lon=fixes[t][1],
            alt=None,
            angle=None,
            epoch_time=float(t + clock_shift),
            fix=None,
            precision=None,
            ground_speed=None,
        )
        for t in times
        # Leave out the fixes that span more than the clip: the CAMM track of
        # the upload starts at time 0
        if start_time <= t
    ]


def _untimed_points(
    video_path: Path,
    key: str,
    rows: list[_Row],
    first_logged: bool | None,
    logs: T.Sequence[tuple[Path, _LogIndex]],
) -> list[telemetry.GPSPoint] | None:
    """
    The points of a clip whose rows have positions but no GPS time, as some
    cameras log whole sessions without it (see _camera_clock)
    """
    duration = _read_duration(video_path)
    if duration is None:
        return None

    camera_time = _camera_time(key)
    try:
        if camera_time is None:
            raise _ClockUnknown("its name has no time of the camera's clock")
        clock_ahead, period = _camera_clock(camera_time, logs)
    except _ClockUnknown as ex:
        LOG.warning(
            "Ignoring the GPS log of %s: its rows have positions but no GPS time, and %s",
            video_path.name,
            ex,
        )
        return None
    LOG.debug(
        "Timing the GPS log of %s by the camera's clock, %.0f seconds ahead of UTC, and a row every %.2f seconds",
        video_path.name,
        clock_ahead,
        period,
    )

    span = (len(rows) - 1) * period
    if duration + _MAX_EXCESS_SECONDS < span:
        LOG.warning(
            "Ignoring the GPS log of %s: its rows span %.0f seconds, more than the %.1f seconds of the video",
            video_path.name,
            span,
            duration,
        )
        return None

    # The first row of the clip is its start, as the camera writes a row every
    # period from then, with a fix or not. Unless the clip is the first that the
    # camera logged after it started logging, and its rows span much less than
    # the clip: then it started logging after it started recording it
    if first_logged and _MAX_MISSING_SECONDS < duration - span:
        first_row_time = duration - span
    else:
        first_row_time = 0.0

    # The camera's clock at the start of the clip, as UTC
    start_epoch = camera_time - clock_ahead
    points = []
    for idx, row in enumerate(rows):
        if row.position is None:
            continue
        t = first_row_time + idx * period
        points.append(
            telemetry.GPSPoint(
                time=t,
                lat=row.position[0],
                lon=row.position[1],
                alt=None,
                angle=None,
                epoch_time=start_epoch + t,
                fix=None,
                precision=None,
                ground_speed=None,
            )
        )
    return points


class _ClockUnknown(Exception):
    """Why the camera's clock can't be set for a clip without GPS time"""


def _camera_clock(
    camera_time: float, logs: T.Sequence[tuple[Path, _LogIndex]]
) -> tuple[float, float]:
    """
    How many seconds the camera's clock is ahead of UTC at the time of the clip
    by that clock, and the seconds between the rows that the camera writes, from
    the clips with GPS time in the logs that started nearest to it by that clock:
    clips that continue a recording, and whose rows are all fixes (see
    _row_period), so that their first fix is their start. Raises _ClockUnknown
    if no such clip is near enough, or they disagree (see
    _MAX_CLOCK_SAMPLE_SECONDS)
    """
    indices = [index for _, index in logs]
    candidates = sorted(
        (
            (abs(sample_time - camera_time), sample_time, ahead, other, log_path)
            for log_path, index in logs
            for sample_time, ahead, other in index.clock_samples
            if abs(sample_time - camera_time) <= _MAX_CLOCK_SAMPLE_SECONDS
        ),
        key=lambda candidate: candidate[0],
    )

    used: list[tuple[float, float]] = []
    # How far ahead the clock is by the nearest clip before the clip, and after
    before: float | None = None
    after: float | None = None
    for _, sample_time, ahead, other, log_path in candidates:
        if len(used) == _CLOCK_SAMPLES and before is not None and after is not None:
            break
        shift = _clock_shift(other, indices)
        if shift is None:
            continue
        period = _sample_period(log_path, other)
        if period is None:
            continue
        ahead -= shift
        if len(used) < _CLOCK_SAMPLES:
            used.append((ahead, period))
        if before is None and sample_time <= camera_time:
            before = ahead
        if after is None and camera_time <= sample_time:
            after = ahead

    if not used:
        raise _ClockUnknown(
            f"no clip in the logs has the GPS time to set the camera's clock by, within {_MAX_CLOCK_SAMPLE_SECONDS // 86400} days of it by that clock"
        )

    aheads = [ahead for ahead, _ in used]
    around = [*aheads, *(ahead for ahead in (before, after) if ahead is not None)]
    if _MAX_CLOCK_SPREAD_SECONDS < max(around) - min(around):
        raise _ClockUnknown(
            f"the camera's clock changed near it: the clips with GPS time around it have it from {min(around):.0f} to {max(around):.0f} seconds ahead of UTC"
        )

    return statistics.median(aheads), statistics.median(period for _, period in used)


def _sample_period(log_path: Path, key: str) -> float | None:
    """The seconds between the rows of a clip in the log (see _row_period)"""
    try:
        stat = log_path.stat()
        return _cached_sample_period(log_path, stat.st_size, stat.st_mtime_ns, key)
    except OSError:
        return None


@functools.lru_cache(maxsize=8192)
def _cached_sample_period(
    log_path: Path, size: int, mtime_ns: int, key: str
) -> float | None:
    index = _index_log(log_path, size, mtime_ns)
    rows, _ = _read_clip_rows(log_path, index, key)
    return _row_period(rows)


def _row_period(rows: list[_Row]) -> float | None:
    """
    The seconds between the rows of a clip whose rows are all fixes, or None if
    they are not, or too few

    >>> rows = [_Row(fix=(t, 1.0, 1.0)) for t in (0, 1, 3, 4, 6, 7, 9)]
    >>> _row_period(rows)
    1.5
    """
    times = [row.fix[0] for row in rows if row.fix is not None]
    if len(times) < _MIN_PERIOD_ROWS or len(times) != len(rows):
        return None
    if times[-1] <= times[0]:
        return None
    return (times[-1] - times[0]) / (len(rows) - 1)


@functools.lru_cache(maxsize=64)
def _find_log_paths(folder: Path, mtime_ns: int) -> list[Path]:
    """
    The GPS logs in the folder (GPSData000001.txt, ...), in the order of their
    names. The modification time of the folder is part of the cache key
    """
    with os.scandir(folder) as entries:
        names = [
            entry.name
            for entry in entries
            if entry.name.casefold().startswith(_LOG_NAME_PREFIX)
            and entry.name.casefold().endswith(_LOG_NAME_SUFFIX)
            and entry.is_file()
        ]
    return [folder / name for name in sorted(names, key=str.casefold)]


def _load_index(log_path: Path) -> _LogIndex:
    stat = log_path.stat()
    return _index_log(log_path, stat.st_size, stat.st_mtime_ns)


def _read_clip_rows(
    log_path: Path, index: _LogIndex, key: str
) -> tuple[list[_Row], str | None]:
    """
    The rows of the clip in the log, and where their first run is in it (see
    _AFTER_HEADER), or None if the log has no rows of the clip
    """
    runs = index.runs.get(key)
    if not runs:
        return [], None

    rows: list[_Row] = []
    with log_path.open("rb") as fp:
        for start, end, _ in runs:
            fp.seek(start)
            for line in fp.read(end - start).splitlines():
                row = _parse_row(line)
                if row is not None:
                    rows.append(row)
    return rows, runs[0][2]


@functools.lru_cache(maxsize=16)
def _index_log(log_path: Path, size: int, mtime_ns: int) -> _LogIndex:
    """
    Index the log by clip: the byte ranges of the runs of lines that name each
    clip, where each run is (see _AFTER_HEADER), and the clock that the name of
    each clip tells. A log may be tens of MB and is read by every clip it covers,
    so it is read once. The size and the modification time of the log are part
    of the cache key
    """
    runs: dict[str, list[tuple[int, int, str]]] = {}
    # The time and the longitude of the first fix of each clip
    first_fixes: dict[str, tuple[int, float]] = {}

    with log_path.open("rb") as fp:
        offset = 0
        run_name: bytes | None = None
        run_key: str | None = None
        run_start = 0
        run_where = position = _AFTER_CLIP
        for line in fp:
            fields = line.split(b",", _CLIP_COLUMN + 1)
            name = fields[_CLIP_COLUMN] if _CLIP_COLUMN < len(fields) - 1 else None
            if name != run_name:
                if run_key is not None:
                    runs.setdefault(run_key, []).append((run_start, offset, run_where))
                    position = _AFTER_CLIP
                run_name = name
                run_key = None if name is None else _clip_key(name)
                run_start = offset
                run_where = position
            if run_key is not None and run_key not in first_fixes:
                row = _parse_row(line)
                if row is not None and row.fix is not None:
                    first_fixes[run_key] = (row.fix[0], row.fix[2])
            if line.startswith(b"$"):
                position = _AFTER_HEADER
            offset += len(line)
        if run_key is not None:
            runs.setdefault(run_key, []).append((run_start, offset, run_where))

    clock_shifts: dict[str, int] = {}
    clock_samples: list[tuple[float, float, str]] = []
    for key, (unix_time, lon) in first_fixes.items():
        shift = _clock_shift_of_clip(key, unix_time, lon)
        if shift is not None:
            clock_shifts[key] = shift
        # The first fix of a clip that continues a recording is its start, give
        # or take a second, if all its rows are fixes (see _camera_clock)
        camera_time = _camera_time(key)
        if camera_time is not None and runs[key][0][2] == _AFTER_CLIP:
            clock_samples.append((camera_time, camera_time - unix_time, key))

    clips_by_name: dict[str, list[str]] = {}
    for key in runs:
        unlettered = _clip_name_without_camera(key)
        if unlettered is not None:
            clips_by_name.setdefault(unlettered, []).append(key)

    return _LogIndex(
        runs=runs,
        clock_shifts=clock_shifts,
        clock_samples=clock_samples,
        clips_by_name=clips_by_name,
    )


def _clock_shift_of_clip(key: str, unix_time: int, lon: float) -> int | None:
    """
    The seconds to add to the time of the first fix of a clip, at the longitude,
    to make it UTC, as the name of the clip tells: the shift that makes the time
    of the camera's clock in the name a time zone of the longitude. None if the
    name has no time, or no shift makes it one, as when the clock was not set to
    the local time, or only 8 hours does, with a zone at UTC+0, as a clock in the
    time of China does with a log in UTC

    The clip starts at 12:15 at 8.5°E: a log at 10:15 is UTC (zone UTC+2), and a
    log at 02:15 is 8 hours behind it

    >>> _clock_shift_of_clip("no20240601-121500-000123f", 1717236900, 8.5)
    0
    >>> _clock_shift_of_clip("no20240601-121500-000123f", 1717236900 - 8 * 3600, 8.5)
    28800
    >>> _clock_shift_of_clip("no20210101-000000-000123f", 1717236900, 8.5) is None
    True
    >>> _clock_shift_of_clip("no20240601-181500-000123f", 1717236900, 8.5) is None
    True
    """
    clock_time = _camera_time(key)
    if clock_time is None:
        return None

    solar_zone_hours = lon / 15
    for shift in _CLOCK_SHIFTS:
        zone_hours = (clock_time - (unix_time + shift)) / 3600
        if not (_MIN_ZONE_HOURS <= zone_hours <= _MAX_ZONE_HOURS):
            continue
        if shift and abs(zone_hours) < _MAX_DRIFT_HOURS:
            # As likely a clock in the time of China with a log in UTC
            continue
        # Across the date line, UTC+13 is 1 hour from the sun's UTC-11
        hours = abs((zone_hours - solar_zone_hours + 12) % 24 - 12)
        if hours < _MAX_ZONE_FROM_SOLAR_HOURS:
            return shift
    return None


def _front_clip_key(key: str, indices: T.Sequence[_LogIndex]) -> str | None:
    """
    The clip in the logs that has the name of the clip but for the letter of its
    camera at the end (F for the front camera), as the logs name the clips of the
    front camera only. None if the logs name no such clip, or more than one

    >>> index = _LogIndex(
    ...     runs={"no20240601-121500-000123f": []},
    ...     clock_shifts={},
    ...     clock_samples=[],
    ...     clips_by_name={"no20240601-121500-000123": ["no20240601-121500-000123f"]},
    ... )
    >>> _front_clip_key("no20240601-121500-000123b", [index])
    'no20240601-121500-000123f'
    >>> _front_clip_key("no20240601-121501-000123b", [index]) is None
    True
    """
    name = _clip_name_without_camera(key)
    if name is None:
        return None
    candidates = {
        other
        for index in indices
        for other in index.clips_by_name.get(name, ())
        if other != key
    }
    return candidates.pop() if len(candidates) == 1 else None


def _clip_name_without_camera(key: str) -> str | None:
    """
    The name of a clip without the letter of its camera at its end, or None if
    the name does not end with one

    >>> _clip_name_without_camera("no20240601-121500-000123f")
    'no20240601-121500-000123'
    >>> _clip_name_without_camera("clip") is None
    True
    """
    match = _CAMERA_LETTER_PATTERN.fullmatch(key)
    return None if match is None else match.group(1)


def _camera_time(key: str) -> float | None:
    """
    The time of the camera's clock in the name of a clip, as if it were UTC, or
    None if the name has none

    >>> _camera_time("no20240601-121500-000123f")
    1717244100.0
    """
    match = _CLIP_CLOCK_PATTERN.match(key)
    if match is None:
        return None
    try:
        clock = datetime.datetime.strptime(match.group(1), "%Y%m%d-%H%M%S")
    except ValueError:
        return None
    return clock.replace(tzinfo=datetime.timezone.utc).timestamp()


def _clock_shift(key: str, indices: T.Sequence[_LogIndex]) -> int | None:
    """
    The seconds to add to the times of the clip in the logs to make them UTC: as
    its name tells, or else as most of the clips in the logs tell. None if they
    don't tell, or are split evenly
    """
    for index in indices:
        if key in index.clock_shifts:
            return index.clock_shifts[key]

    votes = collections.Counter(
        shift for index in indices for shift in index.clock_shifts.values()
    )
    ranked = votes.most_common(2)
    if not ranked or (len(ranked) == 2 and ranked[0][1] == ranked[1][1]):
        return None
    return ranked[0][0]


def _clip_key(name: bytes) -> str | None:
    """
    The clip that a row names, as the stem of its file name, or None if the row
    names none. Some cameras leave characters of a longer name after the extension

    >>> _clip_key(b"NO20240601-121500-000123F.MP44")
    'no20240601-121500-000123f'
    >>> _clip_key(b"NO20240601-121500-000123F.mp4")
    'no20240601-121500-000123f'
    >>> _clip_key(b"0") is None
    True
    """
    text = name.strip().decode("latin-1")
    if "." not in text:
        return None
    stem = text.rsplit(".", 1)[0]
    if not stem:
        return None
    return stem.casefold()


def _parse_row(line: bytes) -> _Row | None:
    """
    Parse a row of the log, or return None if it is malformed

    >>> _parse_row(b"1717236900,A,47.376900,8.541700,9000,1250,-81,9,40,NO20240601-121500-000123F.MP4,0,0,0")
    _Row(fix=(1717236900, 47.3769, 8.5417), position=(47.3769, 8.5417))
    >>> _parse_row(b"1609430400,V,0.000000,0.000000,0,0,0.00,0.00,0.00,NO20240601-121500-000123F.mp4,0,0,0")
    _Row(fix=None, position=None)
    >>> _parse_row(b"-28801,A,47.376900,8.541700,9000,1250,100,1,-18,NO20240601-121500-000123F.MP4,0,0,0")
    _Row(fix=None, position=(47.3769, 8.5417))
    >>> _parse_row(b"1609430400,A,47.376900,8.541700,9000,1250,100,1,-18,NO20240601-121500-000123F.MP4,0,0,0")
    _Row(fix=None, position=(47.3769, 8.5417))
    >>> _parse_row(b"1717236900,A,47.376900,8.5417") is None
    True
    """
    fields = line.strip().split(b",")
    if len(fields) != _NUM_COLUMNS:
        return None

    try:
        unix_time = int(fields[0])
        lat = float(fields[2])
        lon = float(fields[3])
    except ValueError:
        return None

    if (
        fields[1].strip().upper() != b"A"
        or not (math.isfinite(lat) and math.isfinite(lon))
        or not (-90 <= lat <= 90 and -180 <= lon <= 180)
        or (lat == 0 and lon == 0)
    ):
        return _Row(fix=None)

    if unix_time <= 0 or unix_time == _PLACEHOLDER_TIME:
        # A position without the time of the GPS
        return _Row(fix=None, position=(lat, lon))

    return _Row(fix=(unix_time, lat, lon), position=(lat, lon))


def _read_duration(video_path: Path) -> float | None:
    try:
        with video_path.open("rb") as fp:
            data = sparser.parse_mp4_data_first(fp, [b"moov", b"mvhd"])
        if data is None:
            return None
        mvhd = cparser.MovieHeaderBox.parse(data)
    except (OSError, sparser.ParsingError, C.ConstructError) as ex:
        LOG.debug("Unable to read the duration of %s: %s", video_path, ex)
        return None

    if not mvhd.timescale or mvhd.duration <= 0:
        return None
    return mvhd.duration / mvhd.timescale
