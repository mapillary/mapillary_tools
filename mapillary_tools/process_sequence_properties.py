# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

from __future__ import annotations

import dataclasses
import functools
import itertools
import logging
import math
import os
import typing as T
from pathlib import Path

import construct as C
import humanize

from . import constants, exceptions, geo, types, utils
from .camm import camm_builder
from .mp4 import construct_mp4_parser as cparser, simple_mp4_parser as sparser
from .serializer.description import DescriptionJSONSerializer

LOG = logging.getLogger(__name__)


S = T.TypeVar("S")
R = T.TypeVar("R")
PointSequence = T.List[geo.PointLike]


def split_sequence_by(
    sequence: T.Iterable[S], reduce: T.Callable[[R, S], tuple[R, bool]], initial: R
) -> list[list[S]]:
    """
    Split a sequence into multiple subsequences based on a reduction function.

    The function processes each element through a reduce function that maintains
    state and determines whether to split the sequence at that point. When a split
    is triggered, a new subsequence starts with the current element.

    Args:
        sequence: An iterable of elements to split
        reduce: A function that takes (accumulated_state, current_element) and
               returns (new_state, should_split). If should_split is True,
               a new subsequence starts with the current element.
        initial: The initial state value passed to the reduce function

    Returns:
        A list of subsequences, where each subsequence is a list of elements

    Examples:
        >>> # Split on even numbers
        >>> def split_on_even(count, x):
        ...     return count + 1, x % 2 == 0
        >>> split_sequence_by([1, 3, 2, 4, 5, 6, 7], split_on_even, 0)
        [[1, 3], [2], [4, 5], [6, 7]]

        >>> # Split when sum exceeds threshold
        >>> def split_when_sum_exceeds_5(total, x):
        ...     total += x
        ...     return (x, True) if total > 5 else (total, False)
        >>> split_sequence_by([1, 2, 3, 4, 1, 2], split_when_sum_exceeds_5, 0)
        [[1, 2], [3], [4, 1], [2]]

        >>> # Split on specific values
        >>> def split_on_zero(_, x):
        ...     return None, x == 0
        >>> split_sequence_by([1, 2, 0, 3, 4, 0, 5], split_on_zero, None)
        [[1, 2], [0, 3, 4], [0, 5]]

        >>> # Empty sequence
        >>> split_sequence_by([], lambda s, x: (s, False), 0)
        []

        >>> # Single element
        >>> split_sequence_by([42], lambda s, x: (s, False), 0)
        [[42]]
    """

    output_sequences: list[list[S]] = []

    value = initial

    for element in sequence:
        value, should = reduce(value, element)

        if should:
            output_sequences.append([element])
        else:
            if output_sequences:
                output_sequences[-1].append(element)
            else:
                output_sequences.append([element])

    return output_sequences


def duplication_check(
    sequence: PointSequence,
    *,
    max_duplicate_distance: float,
    max_duplicate_angle: float,
) -> tuple[PointSequence, list[types.ErrorMetadata]]:
    """
    >>> duplication_check([], max_duplicate_distance=1, max_duplicate_angle=2)
    ([], [])
    """

    dedups: PointSequence = []
    dups: list[types.ErrorMetadata] = []

    it = iter(sequence)
    prev = next(it, None)

    if prev is None:
        return dedups, dups

    dedups.append(prev)

    for cur in it:
        # invariant: prev is processed
        distance = geo.gps_distance((prev.lat, prev.lon), (cur.lat, cur.lon))

        if prev.angle is not None and cur.angle is not None:
            angle_diff = geo.diff_bearing(prev.angle, cur.angle)
        else:
            angle_diff = None

        if distance <= max_duplicate_distance and (
            angle_diff is None or angle_diff <= max_duplicate_angle
        ):
            msg = f"Duplicate of its previous image in terms of distance <= {max_duplicate_distance} and angle <= {max_duplicate_angle}"
            ex = exceptions.MapillaryDuplicationError(
                msg,
                DescriptionJSONSerializer.as_desc(cur),
                distance=distance,
                angle_diff=angle_diff,
            )
            dup = types.describe_error_metadata(
                ex, cur.filename, filetype=types.FileType.IMAGE
            )
            dups.append(dup)
            # prev does not change
        else:
            dedups.append(cur)
            prev = cur
        # invariant: cur is processed

    return dedups, dups


def _check_null_island(
    sequence: PointSequence,
) -> tuple[PointSequence, list[types.ErrorMetadata]]:
    """
    Filter out images with null island (0, 0) GPS coordinates.

    Returns:
        Tuple of (valid images, error metadatas for null island images)
    """
    valid: PointSequence = []
    errors: list[types.ErrorMetadata] = []

    for image in sequence:
        if image.lat == 0 and image.lon == 0:
            ex = exceptions.MapillaryNullIslandError(
                "GPS coordinates in Null Island (0, 0)"
            )
            errors.append(
                types.describe_error_metadata(
                    exc=ex, filename=image.filename, filetype=types.FileType.IMAGE
                )
            )
        else:
            valid.append(image)

    return valid, errors


def _check_sequences_null_island(
    input_sequences: T.Sequence[PointSequence],
) -> tuple[list[PointSequence], list[types.ErrorMetadata]]:
    """Apply null island check to all sequences."""
    output_sequences: list[PointSequence] = []
    output_errors: list[types.ErrorMetadata] = []

    for sequence in input_sequences:
        output_sequence, errors = _check_null_island(sequence)
        if output_sequence:
            output_sequences.append(output_sequence)
        output_errors.extend(errors)

    if output_errors:
        LOG.info(
            f"Null island check: {len(output_errors)} images removed with (0, 0) coordinates"
        )

    return output_sequences, output_errors


def _group_images_by(
    image_metadatas: T.Iterable[types.ImageMetadata],
    group_key_func: T.Callable[[types.ImageMetadata], T.Hashable],
) -> dict[T.Hashable, list[types.ImageMetadata]]:
    grouped: dict[T.Hashable, list[types.ImageMetadata]] = {}
    for metadata in image_metadatas:
        grouped.setdefault(group_key_func(metadata), []).append(metadata)
    return grouped


def _interpolate_subsecs_for_sorting(sequence: PointSequence) -> None:
    """
    Update the timestamps to make sure they are unique and sorted
    in the same order by interpolating subseconds

    Examples:
        >>> def make_point(t):
        ...     return geo.Point(lat=0, lon=0, time=t, alt=None, angle=None)
        >>> points = [make_point(t) for t in [1, 1, 1, 1, 1, 2]]
        >>> _interpolate_subsecs_for_sorting(points)
        >>> [p.time for p in points]
        [1.0, 1.2, 1.4, 1.6, 1.8, 2]

        >>> points = [make_point(t) for t in [1.1]]
        >>> _interpolate_subsecs_for_sorting(points)
        >>> [p.time for p in points]
        [1.1]
    """

    gidx = 0
    for _, g in itertools.groupby(sequence, key=lambda point: int(point.time * 1e3)):
        # invariant gidx is the idx of g[0] in sequence
        group = list(g)
        if len(group) <= 1:
            gidx += len(group)
            continue

        t = sequence[gidx].time
        nt = min(
            (
                sequence[gidx + len(group)].time
                if gidx + len(group) < len(sequence)
                else math.floor(t + 1.0)
            ),
            math.floor(t + 1.0),
        )
        assert t <= nt, f"expect sorted but got {t} > {nt}"
        interval = (nt - t) / len(group)
        for idx, point in enumerate(group):
            point.time = group[0].time + idx * interval
        gidx = gidx + len(group)

    for cur, nxt in geo.pairwise(sequence):
        assert cur.time <= nxt.time, (
            f"sequence must be sorted but got {cur.time} > {nxt.time}"
        )


def _is_video_stationary(
    sequence: T.Sequence[geo.PointLike], max_radius_in_meters: float
) -> bool:
    if not sequence:
        return 0.0 <= max_radius_in_meters

    start = (sequence[0].lat, sequence[0].lon)
    for p in sequence:
        distance = geo.gps_distance(start, (p.lat, p.lon))
        if distance > max_radius_in_meters:
            return False

    return True


def _check_video_limits(
    video_metadatas: T.Iterable[types.VideoMetadata],
    max_sequence_filesize_in_bytes: int | None,
    max_capture_speed_kmh: float,
    max_radius_for_stationary_check: float,
) -> tuple[list[types.VideoMetadata], list[types.ErrorMetadata]]:
    output_video_metadatas: list[types.VideoMetadata] = []
    error_metadatas: list[types.ErrorMetadata] = []

    for video_metadata in video_metadatas:
        try:
            if video_metadata.track_gaps:
                video_metadata = _check_video_parts(
                    video_metadata,
                    max_capture_speed_kmh,
                    max_radius_for_stationary_check,
                )
            else:
                _check_video_not_stationary(
                    video_metadata.points, max_radius_for_stationary_check
                )

            if max_sequence_filesize_in_bytes is not None:
                video_filesize = (
                    utils.get_file_size(video_metadata.filename)
                    if video_metadata.filesize is None
                    else video_metadata.filesize
                )
                if video_filesize > max_sequence_filesize_in_bytes:
                    raise exceptions.MapillaryFileTooLargeError(
                        f"Video file size {humanize.naturalsize(video_filesize)} exceeds max allowed {humanize.naturalsize(max_sequence_filesize_in_bytes)}",
                    )

            if not video_metadata.track_gaps:
                _check_video_positions(video_metadata.points, max_capture_speed_kmh)

            # Fail here, where the process summary shows it, a video that
            # the upload would fail
            if len(video_metadata.points) >= 2:
                movie_timescale = _movie_timescale(video_metadata.filename)
                if movie_timescale is not None:
                    try:
                        camm_builder.check_point_times(
                            (p.time for p in video_metadata.points), movie_timescale
                        )
                    except camm_builder.SampleDurationOverflowError as ex:
                        raise exceptions.MapillaryGPSPointsTooFarApartError(
                            str(ex)
                        ) from ex
        except exceptions.MapillaryDescriptionError as ex:
            LOG.error(f"{_video_name(video_metadata)}: {ex}")
            error_metadatas.append(
                types.describe_error_metadata(
                    exc=ex,
                    filename=video_metadata.filename,
                    filetype=video_metadata.filetype,
                )
            )
        else:
            output_video_metadatas.append(video_metadata)

    return output_video_metadatas, error_metadatas


def _check_video_not_stationary(
    points: T.Sequence[geo.Point], max_radius_for_stationary_check: float
) -> None:
    """
    Raise MapillaryDescriptionError if the track of a video, or of a part of
    it uploaded as a sequence of its own, has no point, or stays in one place
    """
    # Not stationary: no position of it is known
    if not points:
        raise exceptions.MapillaryVideoGPSNotFoundError("No GPS points found")

    is_stationary = _is_video_stationary(
        points, max_radius_in_meters=max_radius_for_stationary_check
    )
    if is_stationary:
        raise exceptions.MapillaryStationaryVideoError("Stationary video")


def _check_video_positions(
    points: T.Sequence[geo.Point], max_capture_speed_kmh: float
) -> None:
    """
    Raise MapillaryDescriptionError if the track of a video, or of a part of
    it uploaded as a sequence of its own, has a position at Null Island, or
    moves too fast
    """
    contains_null_island = any(p.lat == 0 and p.lon == 0 for p in points)
    if contains_null_island:
        raise exceptions.MapillaryNullIslandError(
            "GPS coordinates in Null Island (0, 0)"
        )

    avg_speed_kmh = geo.avg_speed(points) * 3.6  # Convert m/s to km/h
    too_fast = len(points) >= 2 and avg_speed_kmh > max_capture_speed_kmh
    if too_fast:
        raise exceptions.MapillaryCaptureSpeedTooFastError(
            f"Capture speed {avg_speed_kmh:.3f} km/h exceeds max allowed {max_capture_speed_kmh:.3f} km/h",
        )


def _check_video_parts(
    video_metadata: types.VideoMetadata,
    max_capture_speed_kmh: float,
    max_radius_for_stationary_check: float,
) -> types.VideoMetadata:
    """
    Check each part of the track of a video between its gaps, which is
    uploaded as a sequence of its own (see types.VideoMetadata.track_gaps),
    and return the video with the parts that pass. A part with fewer than 2
    points, which places no frame, or one that fails a check, is left out
    with a warning, and the gaps on either side of it become one. Raise the
    error of the first part if none passes.
    """
    parts = types.split_track_at_gaps(video_metadata.points, video_metadata.track_gaps)
    passed: list[list[geo.Point]] = []
    first_error: exceptions.MapillaryDescriptionError | None = None
    for idx, part in enumerate(parts):
        try:
            if len(part) < 2:
                raise exceptions.MapillaryVideoGPSNotFoundError(
                    "Only 1 GPS point between gaps of the track"
                )
            _check_video_not_stationary(part, max_radius_for_stationary_check)
            _check_video_positions(part, max_capture_speed_kmh)
        except exceptions.MapillaryDescriptionError as ex:
            if first_error is None:
                first_error = ex
            LOG.warning(
                f"{_video_name(video_metadata)}: Leaving out part {idx + 1} of {len(parts)} between gaps of the track, from {round(part[0].time, 3)} to {round(part[-1].time, 3)} seconds into the video: {ex}"
            )
        else:
            passed.append(part)

    if not passed:
        if first_error is None:
            raise exceptions.MapillaryVideoGPSNotFoundError("No GPS points found")
        raise first_error

    return dataclasses.replace(
        video_metadata,
        points=[p for part in passed for p in part],
        track_gaps=[
            (before[-1].time, after[0].time) for before, after in geo.pairwise(passed)
        ],
    )


def _movie_timescale(video_path: Path) -> int | None:
    """
    The timescale in the mvhd box of the video, or None if it cannot be read
    """
    try:
        with video_path.open("rb") as fp:
            data = sparser.parse_mp4_data_first(fp, [b"moov", b"mvhd"])
        if data is None:
            return None
        return cparser.MovieHeaderBox.parse(data).timescale
    except (OSError, sparser.ParsingError, C.ConstructError) as ex:
        LOG.debug("Failed to read the timescale of %s: %s", video_path, ex)
        return None


def _video_name(video_metadata: types.VideoMetadata) -> str:
    return video_metadata.filename.name


def _check_sequences_by_limits(
    input_sequences: T.Sequence[PointSequence],
    max_capture_speed_kmh: float,
) -> tuple[list[PointSequence], list[types.ErrorMetadata]]:
    output_sequences: list[PointSequence] = []
    output_errors: list[types.ErrorMetadata] = []

    for sequence in input_sequences:
        avg_speed_kmh = geo.avg_speed(sequence) * 3.6  # Convert m/s to km/h
        too_fast = len(sequence) >= 2 and avg_speed_kmh > max_capture_speed_kmh

        if too_fast:
            message = f"Capture speed {avg_speed_kmh:.3f} km/h exceeds max allowed {max_capture_speed_kmh:.3f} km/h"
            file_timed = sum(1 for image in sequence if _has_file_time(image))
            if file_timed:
                message += (
                    f". The capture times of {file_timed} of the {len(sequence)} "
                    "images are their file times, as they have no capture time in "
                    "their metadata. File times are usually when the files were "
                    "exported, downloaded or copied, not when the images were "
                    "taken. Write the real capture times into the images instead"
                )
            error = exceptions.MapillaryCaptureSpeedTooFastError(message)
            LOG.error(f"{_sequence_name(sequence)}: {error}")
            for image in sequence:
                output_errors.append(
                    types.describe_error_metadata(
                        exc=error,
                        filename=image.filename,
                        filetype=types.FileType.IMAGE,
                    )
                )
        else:
            output_sequences.append(sequence)

    assert sum(len(s) for s in output_sequences) + len(output_errors) == sum(
        len(s) for s in input_sequences
    )

    return output_sequences, output_errors


def _has_file_time(image: types.ImageMetadata) -> bool:
    """
    Whether the image got its file time as its capture time (see
    MapillaryFileTimeWarning)
    """
    return any(
        isinstance(warning, exceptions.MapillaryFileTimeWarning)
        for warning in image.warnings
    )


def _sequence_name(sequence: T.Sequence[types.ImageMetadata]) -> str:
    if not sequence:
        return "N/A"
    image = sequence[0]
    return f"{image.filename.parent.name}/{image.filename.name}"


def _group_by_folder_and_camera(
    image_metadatas: list[types.ImageMetadata],
) -> list[list[types.ImageMetadata]]:
    grouped = _group_images_by(
        image_metadatas,
        lambda metadata: (
            str(metadata.filename.parent),
            metadata.MAPCameraUUID,
            metadata.MAPDeviceMake,
            metadata.MAPDeviceModel,
            metadata.width,
            metadata.height,
        ),
    )
    for key in grouped:
        LOG.debug(f"Grouped {len(grouped[key])} images by {key}")
    output_sequences = list(grouped.values())

    LOG.info(f"Created {len(output_sequences)} sequences by folders and cameras")

    return output_sequences


def _check_sequences_duplication(
    input_sequences: T.Sequence[PointSequence],
    duplicate_distance: float,
    duplicate_angle: float,
) -> tuple[list[PointSequence], list[types.ErrorMetadata]]:
    output_sequences: list[PointSequence] = []
    output_errors: list[types.ErrorMetadata] = []

    for sequence in input_sequences:
        output_sequence, errors = duplication_check(
            sequence,
            max_duplicate_distance=duplicate_distance,
            max_duplicate_angle=duplicate_angle,
        )
        assert len(sequence) == len(output_sequence) + len(errors)
        if output_sequence:
            output_sequences.append(output_sequence)
        output_errors.extend(errors)

    # All input images should be accounted for either in output sequences or errors
    assert sum(len(s) for s in output_sequences) + len(output_errors) == sum(
        len(s) for s in input_sequences
    )

    if output_errors:
        LOG.info(
            f"Duplication check: {len(output_errors)} image duplicates removed (with {duplicate_distance=} and {duplicate_angle=})"
        )

    return output_sequences, output_errors


def _check_sequences_zigzag(
    input_sequences: T.Sequence[PointSequence],
    window_size: int = 5,
    deviation_threshold: float = 0.8,
    min_deviations: int = 1,
    min_distance: float = 50.0,
) -> tuple[list[PointSequence], list[types.ErrorMetadata]]:
    """
    Check for zig-zag GPS patterns where images jump back and forth between locations.

    Detects spatial deviations - when an image returns closer to earlier images
    than the previous image was. This catches zig-zag patterns where the sequence
    jumps to a different location and then returns.

    Only marks deviation points as errors, keeping the main path intact.

    Args:
        input_sequences: List of image sequences to check
        window_size: Number of images to look back when checking for deviations
        deviation_threshold: Ratio threshold - if dist_curr < dist_prev * threshold,
                            it's considered a deviation
        min_deviations: Minimum number of deviation events to mark errors
        min_distance: Minimum distance (in meters) between consecutive images (prev to curr)
                     to consider for deviation detection. This filters out small-scale
                     movements like U-turns.
    """
    output_sequences: list[PointSequence] = []
    output_errors: list[types.ErrorMetadata] = []

    for sequence in input_sequences:
        if len(sequence) < window_size + 1:
            # Sequence too short to detect pattern
            output_sequences.append(sequence)
            continue

        # Track which indices are detected as deviations
        deviation_indices: set[int] = set()

        for i in range(window_size, len(sequence)):
            curr = sequence[i]
            prev = sequence[i - 1]
            ref = sequence[i - window_size]

            # Distance between consecutive images (prev to curr)
            dist_prev_curr = geo.gps_distance(
                (prev.lat, prev.lon), (curr.lat, curr.lon)
            )
            # Distance from current image back to reference
            dist_curr = geo.gps_distance((curr.lat, curr.lon), (ref.lat, ref.lon))
            # Distance from previous image to reference
            dist_prev = geo.gps_distance((prev.lat, prev.lon), (ref.lat, ref.lon))

            # Deviation: current is closer to reference than previous was
            # Only check if the jump between prev and curr is above min_distance
            if (
                dist_prev_curr > min_distance
                and dist_curr < dist_prev * deviation_threshold
            ):
                LOG.debug(
                    f"Zigzag detected at {prev.filename.name}: "
                    f"dist_curr={dist_curr:.1f}m < dist_prev={dist_prev:.1f}m * {deviation_threshold}, "
                    f"jump={dist_prev_curr:.1f}m"
                )

                # Mark prev as deviation (it's the point that jumped away)
                deviation_indices.add(i - 1)

                # Walk backwards from prev to ref+1 to find more deviation points
                # We're looking for deviations between prev and ref
                # Use the same check as above: compare distance to ref and jump to curr
                for j in range(i - 2, i - window_size, -1):  # Stop at ref+1
                    point_j = sequence[j]

                    # Distance from j to ref
                    dist_j_to_ref = geo.gps_distance(
                        (point_j.lat, point_j.lon), (ref.lat, ref.lon)
                    )
                    # Distance from j to curr
                    dist_j_to_curr = geo.gps_distance(
                        (point_j.lat, point_j.lon), (curr.lat, curr.lon)
                    )

                    # Same check as original: j is a deviation if it's farther from ref
                    # than curr is, and the jump from j to curr is significant
                    if (
                        dist_j_to_curr > min_distance
                        and dist_curr < dist_j_to_ref * deviation_threshold
                    ):
                        deviation_indices.add(j)
                        LOG.debug(
                            f"Backwards walk: {point_j.filename.name} also marked as deviation"
                        )
                    else:
                        # j is on the normal path, stop walking backwards
                        break

        if len(deviation_indices) >= min_deviations:
            # Create errors only for deviation points
            for idx in sorted(deviation_indices):
                image = sequence[idx]
                ex = exceptions.MapillaryZigZagError("GPS zig-zag deviation detected")
                LOG.error(f"{image.filename.name}: {ex}")
                output_errors.append(
                    types.describe_error_metadata(
                        exc=ex, filename=image.filename, filetype=types.FileType.IMAGE
                    )
                )

            # Keep non-deviation points in output sequence
            non_deviation_points = [
                sequence[idx]
                for idx in range(len(sequence))
                if idx not in deviation_indices
            ]
            if non_deviation_points:
                output_sequences.append(non_deviation_points)
        else:
            output_sequences.append(sequence)

    # Assertion to ensure all images accounted for
    assert sum(len(s) for s in output_sequences) + len(output_errors) == sum(
        len(s) for s in input_sequences
    )

    if output_errors:
        LOG.info(
            f"Zig-zag check: {len(output_errors)} images rejected due to GPS zig-zag patterns"
        )

    return output_sequences, output_errors


class SplitState(T.TypedDict, total=False):
    sequence_images: int
    sequence_file_size: int
    sequence_pixels: int
    image: types.ImageMetadata


def _should_split_by_max_sequence_images(
    state: SplitState,
    image: types.ImageMetadata,
    max_sequence_images: int,
    split: bool = False,
) -> tuple[SplitState, bool]:
    if not split:
        new_sequence_images = state.get("sequence_images", 0) + 1
        split = max_sequence_images < new_sequence_images
        if split:
            LOG.info(
                f"Split sequence at {image.filename.name}: too many images ({new_sequence_images} > {max_sequence_images})"
            )

    if split:
        new_sequence_images = 1

    state["sequence_images"] = new_sequence_images

    return state, split


def _should_split_by_cutoff_time(
    state: SplitState,
    image: types.ImageMetadata,
    cutoff_time: float,
    split: bool = False,
) -> tuple[SplitState, bool]:
    if not split:
        last_image = state.get("image")
        if last_image is not None:
            diff = image.time - last_image.time
            split = cutoff_time < diff
            if split:
                LOG.info(
                    f"Split sequence at {image.filename.name}: time gap too large ({diff:.6g} seconds > {cutoff_time:.6g} seconds)"
                )

    state["image"] = image

    return state, split


def _should_split_by_cutoff_distance(
    state: SplitState,
    image: types.ImageMetadata,
    cutoff_distance: float,
    split: bool = False,
) -> tuple[SplitState, bool]:
    if not split:
        last_image = state.get("image")
        if last_image is not None:
            diff = geo.gps_distance(
                (last_image.lat, last_image.lon), (image.lat, image.lon)
            )
            split = cutoff_distance < diff
            if split:
                LOG.info(
                    f"Split sequence at {image.filename.name}: distance gap too large ({diff:.6g} meters > {cutoff_distance:.6g} meters)"
                )

    state["image"] = image

    return state, split


def _should_split_by_max_sequence_filesize(
    state: SplitState,
    image: types.ImageMetadata,
    max_sequence_filesize_in_bytes: int,
    split: bool = False,
) -> tuple[SplitState, bool]:
    if image.filesize is None:
        filesize = os.path.getsize(image.filename)
    else:
        filesize = image.filesize

    if not split:
        new_sequence_file_size = state.get("sequence_file_size", 0) + filesize
        split = max_sequence_filesize_in_bytes < new_sequence_file_size
        if split:
            LOG.info(
                f"Split sequence at {image.filename.name}: filesize too large ({new_sequence_file_size} > {max_sequence_filesize_in_bytes})"
            )

    if split:
        new_sequence_file_size = filesize

    state["sequence_file_size"] = new_sequence_file_size

    return state, split


def _should_split_by_max_sequence_pixels(
    state: SplitState,
    image: types.ImageMetadata,
    max_sequence_pixels: int,
    split: bool = False,
) -> tuple[SplitState, bool]:
    # Default values if width/height not available
    width = 1024 if image.width is None else image.width
    height = 1024 if image.height is None else image.height
    pixels = width * height

    if not split:
        new_sequence_pixels = state.get("sequence_pixels", 0) + pixels
        split = max_sequence_pixels < new_sequence_pixels
        if split:
            LOG.info(
                f"Split sequence at {image.filename.name}: pixels too large ({new_sequence_pixels} > {max_sequence_pixels})"
            )

    if split:
        new_sequence_pixels = pixels

    state["sequence_pixels"] = new_sequence_pixels

    return state, split


def _split_sequences_by_limits(
    input_sequences: T.Sequence[PointSequence],
    max_sequence_filesize_in_bytes: int | None = None,
    max_sequence_pixels: int | None = None,
    max_sequence_images: int | None = None,
    cutoff_time: float | None = None,
    cutoff_distance: float | None = None,
) -> list[PointSequence]:
    should_splits = []

    if max_sequence_images is not None:
        should_splits.append(
            functools.partial(
                _should_split_by_max_sequence_images,
                max_sequence_images=max_sequence_images,
            )
        )

    if cutoff_time is not None:
        should_splits.append(
            functools.partial(_should_split_by_cutoff_time, cutoff_time=cutoff_time)
        )

    if cutoff_distance is not None:
        should_splits.append(
            functools.partial(
                _should_split_by_cutoff_distance, cutoff_distance=cutoff_distance
            )
        )

    if max_sequence_filesize_in_bytes is not None:
        should_splits.append(
            functools.partial(
                _should_split_by_max_sequence_filesize,
                max_sequence_filesize_in_bytes=max_sequence_filesize_in_bytes,
            )
        )

    if max_sequence_pixels is not None:
        should_splits.append(
            functools.partial(
                _should_split_by_max_sequence_pixels,
                max_sequence_pixels=max_sequence_pixels,
            )
        )

    def _should_split_agg(
        state: SplitState, image: types.ImageMetadata
    ) -> tuple[SplitState, bool]:
        split = False

        for should_split in should_splits:
            state, split = should_split(state, image, split=split)

        return state, split

    output_sequences = []
    for sequence in input_sequences:
        output_sequences.extend(
            split_sequence_by(
                sequence, _should_split_agg, initial=T.cast(SplitState, {})
            )
        )

    assert sum(len(s) for s in output_sequences) == sum(len(s) for s in input_sequences)

    if len(input_sequences) != len(output_sequences):
        LOG.info(f"Split sequences: {len(input_sequences)} -> {len(output_sequences)}")

    return output_sequences


def process_sequence_properties(
    metadatas: T.Sequence[types.MetadataOrError],
    cutoff_distance: float = constants.CUTOFF_DISTANCE,
    cutoff_time: float = constants.CUTOFF_TIME,
    interpolate_directions: bool = False,
    duplicate_distance: float = constants.DUPLICATE_DISTANCE,
    duplicate_angle: float = constants.DUPLICATE_ANGLE,
    max_capture_speed_kmh: float = constants.MAX_CAPTURE_SPEED_KMH,
    skip_zigzag_check: bool = False,
) -> list[types.MetadataOrError]:
    LOG.info("==> Processing sequences...")

    max_sequence_filesize_in_bytes = constants.MAX_SEQUENCE_FILESIZE
    max_sequence_pixels = constants.MAX_SEQUENCE_PIXELS

    error_metadatas: list[types.ErrorMetadata] = []
    image_metadatas: list[types.ImageMetadata] = []
    video_metadatas: list[types.VideoMetadata] = []

    for metadata in metadatas:
        if isinstance(metadata, types.ErrorMetadata):
            error_metadatas.append(metadata)
        elif isinstance(metadata, types.ImageMetadata):
            image_metadatas.append(metadata)
        elif isinstance(metadata, types.VideoMetadata):
            video_metadatas.append(metadata)
        else:
            raise ValueError(f"invalid metadata type: {metadata}")

    if video_metadatas:
        # Check limits for videos
        video_metadatas, video_error_metadatas = _check_video_limits(
            video_metadatas,
            max_sequence_filesize_in_bytes=max_sequence_filesize_in_bytes,
            max_capture_speed_kmh=max_capture_speed_kmh,
            max_radius_for_stationary_check=10.0,
        )
        error_metadatas.extend(video_error_metadatas)

    if image_metadatas:
        sequences: list[PointSequence]

        # Group by folder and camera
        sequences = _group_by_folder_and_camera(image_metadatas)

        # Make sure each sequence is sorted (in-place update)
        for sequence in sequences:
            sequence.sort(
                key=lambda metadata: metadata.sort_key(),
            )

        # Interpolate subseconds for same timestamps (in-place update)
        for sequence in sequences:
            _interpolate_subsecs_for_sorting(sequence)

        # Split sequences by max number of images, max filesize, max pixels, and cutoff time
        # NOTE: Do not split by distance here because it affects the speed limit check
        sequences = _split_sequences_by_limits(
            sequences,
            max_sequence_filesize_in_bytes=max_sequence_filesize_in_bytes,
            max_sequence_pixels=max_sequence_pixels,
            max_sequence_images=constants.MAX_SEQUENCE_LENGTH,
            cutoff_time=cutoff_time,
        )

        # Null island check
        sequences, errors = _check_sequences_null_island(sequences)
        error_metadatas.extend(errors)

        # Duplication check
        sequences, errors = _check_sequences_duplication(
            sequences,
            duplicate_distance=duplicate_distance,
            duplicate_angle=duplicate_angle,
        )
        error_metadatas.extend(errors)

        # Interpolate angles (in-place update)
        for sequence in sequences:
            if interpolate_directions:
                for image in sequence:
                    image.angle = None
            geo.interpolate_directions_if_none(sequence)

        # Check limits for sequences
        sequences, errors = _check_sequences_by_limits(
            sequences,
            max_capture_speed_kmh=max_capture_speed_kmh,
        )
        error_metadatas.extend(errors)

        # Check for zig-zag GPS patterns
        # NOTE: This is done after _check_sequences_null_island to filter zero coordinates
        if not skip_zigzag_check:
            sequences, errors = _check_sequences_zigzag(
                sequences,
                window_size=constants.ZIGZAG_WINDOW_SIZE,
                deviation_threshold=constants.ZIGZAG_DEVIATION_THRESHOLD,
                min_deviations=constants.ZIGZAG_MIN_DEVIATIONS,
                min_distance=constants.ZIGZAG_MIN_DISTANCE,
            )
            error_metadatas.extend(errors)

        # Split sequences by cutoff distance
        # NOTE: The speed limit check probably rejects most anomalies
        sequences = _split_sequences_by_limits(
            sequences, cutoff_distance=cutoff_distance
        )

        # Assign sequence UUIDs (in-place update)
        sequence_idx = 0
        for sequence in sequences:
            for image in sequence:
                # using incremental id as shorter "uuid", so we can save some space for the desc file
                image.MAPSequenceUUID = str(sequence_idx)
            sequence_idx += 1

        image_metadatas = []
        for sequence in sequences:
            image_metadatas.extend(sequence)

        assert sequence_idx == len(
            set(metadata.MAPSequenceUUID for metadata in image_metadatas)
        )

    results = error_metadatas + image_metadatas + video_metadatas

    assert len(metadatas) == len(results), (
        f"Expected {len(metadatas)} results but got {len(results)}"
    )

    return results
