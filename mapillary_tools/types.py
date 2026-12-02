# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

from __future__ import annotations

import abc
import dataclasses
import enum
import hashlib
import typing as T
import uuid
from pathlib import Path

from . import exceptions, geo, utils


class FileType(enum.Enum):
    IMAGE = "image"
    ZIP = "zip"
    # VIDEO is a superset of all NATIVE_VIDEO_FILETYPES below.
    # It also contains the videos that external geotag source (e.g. exiftool) supports
    VIDEO = "video"
    BLACKVUE = "blackvue"
    CAMM = "camm"
    GOPRO = "gopro"


NATIVE_VIDEO_FILETYPES = {
    FileType.BLACKVUE,
    FileType.CAMM,
    FileType.GOPRO,
}


@dataclasses.dataclass
class ImageMetadata(geo.Point):
    filename: Path
    # filetype should be always FileType.IMAGE
    md5sum: str | None = None
    width: int | None = None
    height: int | None = None
    filesize: int | None = None

    # Fields starting with MAP* will be written to the image EXIF
    MAPSequenceUUID: str | None = None
    MAPDeviceMake: str | None = None
    MAPDeviceModel: str | None = None
    MAPGPSAccuracyMeters: float | None = None
    MAPCameraUUID: str | None = None
    MAPOrientation: int | None = None
    MAPFilename: str | None = None
    # What geotagging warned of about the image, for the process report
    warnings: list[exceptions.MapillaryProcessWarning] = dataclasses.field(
        default_factory=list, compare=False, repr=False
    )

    def update_md5sum(self, image_data: T.BinaryIO | None = None) -> None:
        if self.md5sum is None:
            if image_data is None:
                with self.filename.open("rb") as fp:
                    self.md5sum = utils.md5sum_fp(fp).hexdigest()
            else:
                self.md5sum = utils.md5sum_fp(image_data).hexdigest()

    def sort_key(self):
        """
        For sorting images in a sequence
        """
        return (self.time, self.filename.name)


@dataclasses.dataclass
class VideoMetadata:
    filename: Path
    filetype: FileType
    points: T.Sequence[geo.Point]
    md5sum: str | None = None
    make: str | None = None
    model: str | None = None
    filesize: int | None = None
    camera_uuid: str | None = None
    # What geotagging warned of about the video, for the process report
    warnings: list[exceptions.MapillaryProcessWarning] = dataclasses.field(
        default_factory=list, compare=False, repr=False
    )
    # The gaps of the track inside the video, where the GPS was lost: the
    # video times (seconds) of the points on either side of each, in time
    # order. Set by geotagging from a GPX track, which says where the GPS was
    # lost by starting a new segment
    track_gaps: list[tuple[float, float]] = dataclasses.field(default_factory=list)

    def update_md5sum(self) -> None:
        if self.md5sum is None:
            with self.filename.open("rb") as fp:
                self.md5sum = utils.md5sum_fp(fp).hexdigest()


def split_track_at_gaps(
    points: T.Iterable[geo.Point], gaps: T.Iterable[tuple[float, float]]
) -> list[list[geo.Point]]:
    """
    The parts of a track between its gaps (see VideoMetadata.track_gaps), in
    time order. A point inside a gap is in no part, and no part is empty

    >>> p = lambda t: geo.Point(time=t, lat=0, lon=0, alt=None, angle=None)
    >>> [[q.time for q in part] for part in split_track_at_gaps([p(0), p(1), p(5), p(6), p(9)], [(1, 5), (6, 9)])]
    [[0, 1], [5, 6], [9]]
    >>> [[q.time for q in part] for part in split_track_at_gaps([p(0), p(1), p(3), p(5)], [(1, 5), (8, 9)])]
    [[0, 1], [5]]
    >>> [[q.time for q in part] for part in split_track_at_gaps([p(2), p(5)], [(0, 1)])]
    [[2, 5]]
    """
    sorted_gaps = sorted(gaps)
    parts: list[list[geo.Point]] = [[]]
    gap_idx = 0
    for point in sorted(points, key=lambda p: p.time):
        while gap_idx < len(sorted_gaps) and sorted_gaps[gap_idx][1] <= point.time:
            gap_idx += 1
            parts.append([])
        if gap_idx < len(sorted_gaps) and sorted_gaps[gap_idx][0] < point.time:
            continue
        parts[-1].append(point)
    return [part for part in parts if part]


@dataclasses.dataclass
class ErrorMetadata:
    filename: Path
    # None for a file that is neither an image nor a video
    filetype: FileType | None
    error: Exception


ImageMetadataOrError = T.Union[ImageMetadata, ErrorMetadata]
VideoMetadataOrError = T.Union[VideoMetadata, ErrorMetadata]
Metadata = T.Union[ImageMetadata, VideoMetadata]
MetadataOrError = T.Union[Metadata, ErrorMetadata]


class BaseSerializer(abc.ABC):
    @classmethod
    @abc.abstractmethod
    def serialize(cls, metadatas: T.Sequence[MetadataOrError]) -> bytes:
        raise NotImplementedError()

    @classmethod
    @abc.abstractmethod
    def deserialize(cls, data: bytes) -> list[Metadata]:
        raise NotImplementedError()

    @classmethod
    def deserialize_stream(cls, data: T.IO[bytes]) -> list[Metadata]:
        return cls.deserialize(data.read())


def combine_filetype_filters(
    a: set[FileType] | None, b: set[FileType] | None
) -> set[FileType] | None:
    """
    >>> combine_filetype_filters({FileType.CAMM}, {FileType.GOPRO})
    set()

    >>> combine_filetype_filters({FileType.CAMM}, {FileType.GOPRO, FileType.VIDEO})
    {<FileType.CAMM: 'camm'>}

    >>> combine_filetype_filters({FileType.GOPRO}, {FileType.GOPRO, FileType.VIDEO})
    {<FileType.GOPRO: 'gopro'>}

    >>> combine_filetype_filters({FileType.GOPRO}, {FileType.VIDEO})
    {<FileType.GOPRO: 'gopro'>}

    >>> expected = {FileType.CAMM, FileType.GOPRO}
    >>> combine_filetype_filters({FileType.CAMM, FileType.GOPRO}, {FileType.VIDEO}) == expected
    True

    >>> expected = {FileType.CAMM, FileType.GOPRO, FileType.BLACKVUE, FileType.VIDEO}
    >>> combine_filetype_filters({FileType.VIDEO}, {FileType.VIDEO}) == expected
    True
    """

    if a is None:
        return b

    if b is None:
        return a

    # VIDEO is a superset of NATIVE_VIDEO_FILETYPES,
    # so we add NATIVE_VIDEO_FILETYPES to each set for intersection later

    if FileType.VIDEO in a:
        a = a | NATIVE_VIDEO_FILETYPES

    if FileType.VIDEO in b:
        b = b | NATIVE_VIDEO_FILETYPES

    return a.intersection(b)


M = T.TypeVar("M")


def separate_errors(
    metadatas: T.Iterable[M | ErrorMetadata],
) -> tuple[list[M], list[ErrorMetadata]]:
    good: list[M] = []
    bad: list[ErrorMetadata] = []

    for metadata in metadatas:
        if isinstance(metadata, ErrorMetadata):
            bad.append(metadata)
        else:
            good.append(metadata)

    return good, bad


def describe_error_metadata(
    exc: Exception, filename: Path, filetype: FileType | None
) -> ErrorMetadata:
    return ErrorMetadata(filename=filename, filetype=filetype, error=exc)


def group_and_sort_images(
    metadatas: T.Iterable[ImageMetadata],
) -> dict[str, list[ImageMetadata]]:
    # group metadatas by uuid
    sequences_by_uuid: dict[str, list[ImageMetadata]] = {}
    missing_sequence_uuid = str(uuid.uuid4())
    for metadata in metadatas:
        if metadata.MAPSequenceUUID is None:
            sequence_uuid = missing_sequence_uuid
        else:
            sequence_uuid = metadata.MAPSequenceUUID
        sequences_by_uuid.setdefault(sequence_uuid, []).append(metadata)

    # deduplicate and sort metadatas per uuid
    sorted_sequences_by_uuid = {}
    for sequence_uuid, sequence in sequences_by_uuid.items():
        dedups = {metadata.filename.resolve(): metadata for metadata in sequence}
        sorted_sequences_by_uuid[sequence_uuid] = sorted(
            dedups.values(),
            key=lambda metadata: metadata.sort_key(),
        )
    return sorted_sequences_by_uuid


def update_sequence_md5sum(sequence: T.Iterable[ImageMetadata]) -> str:
    md5 = hashlib.md5()
    for metadata in sequence:
        metadata.update_md5sum()
        assert isinstance(metadata.md5sum, str), "md5sum should be calculated"
        md5.update(metadata.md5sum.encode("utf-8"))
    return md5.hexdigest()
