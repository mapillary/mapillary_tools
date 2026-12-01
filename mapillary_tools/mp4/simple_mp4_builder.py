# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

from __future__ import annotations

import dataclasses
import io
import itertools
import math
import typing as T

from . import (
    construct_mp4_parser as cparser,
    io_utils,
    mp4_sample_parser as sample_parser,
    simple_mp4_parser as sparser,
)
from .construct_mp4_parser import BoxDict
from .mp4_sample_parser import RawSample

"""
Variable naming conventions:

- *_box: a BoxDict
- *_children: a list of child BoxDicts under the parent box
- *_boxdata: BoxDict["data"]
- *_data: the data in bytes of a box (without the header (type and size))
- *_typed_data: the data in bytes of a box (with the header (type and size))
"""


UINT32_MAX = 2**32 - 1
UINT64_MAX = 2**64 - 1


def _build_stsd(descriptions: T.Sequence[T.Any]) -> BoxDict:
    return {
        "type": b"stsd",
        "data": {
            "entries": descriptions,
        },
    }


def _build_stsz(sizes: T.Sequence[int]) -> BoxDict:
    same_size = all(sz == sizes[0] for sz in sizes)
    if sizes and same_size:
        data = {
            "sample_size": sizes[0],
            "sample_count": len(sizes),
            "entries": [],
        }
    else:
        data = {
            "sample_size": 0,
            "sample_count": len(sizes),
            "entries": sizes,
        }

    return {
        "type": b"stsz",
        "data": data,
    }


@dataclasses.dataclass
class _SampleChunk:
    __slots__ = ("samples_per_chunk", "sample_description_index", "offset")
    samples_per_chunk: int
    sample_description_index: int
    offset: int


def _build_chunks(raw_samples: T.Iterable[RawSample]) -> list[_SampleChunk]:
    chunks: list[_SampleChunk] = []
    prev_raw_sample = None

    for raw_sample in raw_samples:
        if (
            # if it has the sampe description index as the previous sample
            (
                chunks
                and raw_sample.description_idx == chunks[-1].sample_description_index
            )
            # if it is next to the previous sample (contiguous)
            and (
                prev_raw_sample
                and raw_sample.offset == prev_raw_sample.offset + prev_raw_sample.size
            )
        ):
            # add this sample to the current chunk
            chunks[-1].samples_per_chunk += 1
        else:
            chunks.append(
                _SampleChunk(1, raw_sample.description_idx, raw_sample.offset)
            )

        prev_raw_sample = raw_sample

    return chunks


def _build_stsc(raw_samples: T.Iterable[RawSample]) -> BoxDict:
    chunks = _build_chunks(raw_samples)
    return {
        "type": b"stsc",
        "data": {
            "entries": [
                {
                    "first_chunk": idx + 1,
                    "samples_per_chunk": chunk.samples_per_chunk,
                    "sample_description_index": chunk.sample_description_index,
                }
                for idx, chunk in enumerate(chunks)
            ],
        },
    }


@dataclasses.dataclass
class _CompressedSampleDelta:
    __slots__ = ("sample_count", "sample_delta")
    # make sure dataclasses.asdict() produce the result as SampleSizeBox expects
    sample_count: int
    sample_delta: int


def _build_stts(sample_deltas: T.Iterable[int]) -> BoxDict:
    # compress deltas
    compressed: list[_CompressedSampleDelta] = []
    for delta in sample_deltas:
        if compressed and delta == compressed[-1].sample_delta:
            compressed[-1].sample_count += 1
        else:
            compressed.append(_CompressedSampleDelta(1, delta))

    return {
        "type": b"stts",
        "data": {
            "entries": [dataclasses.asdict(td) for td in compressed],
        },
    }


@dataclasses.dataclass
class _CompressedSampleCompositionOffset:
    __slots__ = ("sample_count", "sample_offset")
    # make sure dataclasses.asdict() produce the result as CompositionTimeToSampleBox expects
    # SO DO NOT RENAME THE PROPERTIES BELOW
    sample_count: int
    sample_offset: int


def _build_ctts(sample_composition_offsets: T.Iterable[int]) -> BoxDict:
    # compress offsets
    compressed: list[_CompressedSampleCompositionOffset] = []
    has_negative_offsets = False
    for offset in sample_composition_offsets:
        if offset < 0:
            has_negative_offsets = True
            # The parser reads the offsets as signed (H.264 and H.265 have
            # negative ones), but CompositionTimeToSampleBox writes them
            # unsigned, so write the same 32 bits as unsigned
            offset &= 0xFFFFFFFF
        if compressed and offset == compressed[-1].sample_offset:
            compressed[-1].sample_count += 1
        else:
            compressed.append(_CompressedSampleCompositionOffset(1, offset))

    return {
        "type": b"ctts",
        "data": {
            # Only version 1 has signed offsets
            "version": 1 if has_negative_offsets else 0,
            "entries": [dataclasses.asdict(td) for td in compressed],
        },
    }


def _build_co64(raw_samples: T.Iterable[RawSample]) -> BoxDict:
    chunks = _build_chunks(raw_samples)
    return {
        "type": b"co64",
        "data": {
            "entries": [chunk.offset for chunk in chunks],
        },
    }


def _build_stss(is_syncs: T.Iterable[bool]) -> BoxDict:
    return {
        "type": b"stss",
        "data": {
            "entries": [idx + 1 for idx, is_sync in enumerate(is_syncs) if is_sync],
        },
    }


def build_stbl_from_raw_samples(
    descriptions: T.Sequence[T.Any], raw_samples: T.Iterable[RawSample]
) -> list[BoxDict]:
    # raw_samples could be iterator so convert to list
    raw_samples = list(raw_samples)
    # It is recommended that the boxes within the Sample Table Box be in the following order:
    # Sample Description, Time to Sample, Sample to Chunk, Sample Size, Chunk Offset.

    boxes = [
        _build_stsd(descriptions),
        _build_stts((s.timedelta for s in raw_samples)),
        _build_stsc(raw_samples),
        _build_stsz([s.size for s in raw_samples]),
        # always build as co64 to make sure moov box size is independent of chunk offsets for the same sample list
        # so we can calculate the moov box size in advance
        _build_co64(raw_samples),
    ]
    if any(s.composition_offset for s in raw_samples):
        boxes.append(_build_ctts((s.composition_offset for s in raw_samples)))
    if any(not s.is_sync for s in raw_samples):
        boxes.append(_build_stss((s.is_sync for s in raw_samples)))
    return boxes


def _filter_trak_boxes(
    boxes: T.Iterable[BoxDict],
) -> T.Generator[BoxDict, None, None]:
    for box in boxes:
        if box["type"] == b"trak":
            yield box


def _is_video_trak(box: BoxDict) -> bool:
    hdlr = cparser.find_box_at_pathx(box, [b"trak", b"mdia", b"hdlr"])
    return T.cast(T.Dict[str, T.Any], hdlr["data"])["handler_type"] == b"vide"


def _update_all_trak_tkhd(moov_chilren: T.Sequence[BoxDict]) -> None:
    # an integer that uniquely identifies this track over the entire life-time of this presentation.
    # Track IDs are never re-used and cannot be zero.
    track_ID = 1

    for box in _filter_trak_boxes(moov_chilren):
        tkhd = cparser.find_box_at_pathx(box, [b"trak", b"tkhd"])
        d = T.cast(T.Dict[str, T.Any], tkhd["data"])
        d["track_ID"] = track_ID
        track_ID += 1

    mvhd = cparser.find_box_at_pathx(moov_chilren, [b"mvhd"])
    T.cast(T.Dict[str, T.Any], mvhd["data"])["next_track_ID"] = track_ID


_STBLChildrenBuilderConstruct = cparser.Box32ConstructBuilder(
    T.cast(cparser.SwitchMapType, cparser.CMAP[b"stbl"])
)


def _update_sbtl_sample_offsets(trak: BoxDict, sample_offset: int) -> int:
    assert trak["type"] == b"trak"

    # new samples with offsets updated
    repositioned_samples = []
    for sample in iterate_samples([trak]):
        repositioned_samples.append(
            sample_parser.RawSample(
                description_idx=sample.description_idx,
                offset=sample_offset,
                size=sample.size,
                timedelta=sample.timedelta,
                composition_offset=sample.composition_offset,
                is_sync=sample.is_sync,
            )
        )
        sample_offset += sample.size
    stbl_box = cparser.find_box_at_pathx(trak, [b"trak", b"mdia", b"minf", b"stbl"])
    descriptions, _ = sample_parser.extract_raw_samples_from_stbl_data(
        T.cast(bytes, stbl_box["data"])
    )
    stbl_children_boxes = build_stbl_from_raw_samples(
        descriptions, repositioned_samples
    )
    stbl_box["data"] = _STBLChildrenBuilderConstruct.build_boxlist(stbl_children_boxes)

    return sample_offset


def iterate_samples(
    moov_children: T.Iterable[BoxDict],
) -> T.Generator[sample_parser.RawSample, None, None]:
    for box in moov_children:
        if box["type"] == b"trak":
            stbl_box = cparser.find_box_at_pathx(
                box, [b"trak", b"mdia", b"minf", b"stbl"]
            )
            _, raw_samples_iter = sample_parser.extract_raw_samples_from_stbl_data(
                T.cast(bytes, stbl_box["data"])
            )
            yield from raw_samples_iter


def _build_mdat_header_data(mdat_size: int) -> bytes:
    if UINT32_MAX < mdat_size + 8:
        return cparser.BoxHeader64.build(
            {
                "size": mdat_size + 16,
                "type": b"mdat",
            }
        )
    else:
        return cparser.BoxHeader32.build(
            {
                "size": mdat_size + 8,
                "type": b"mdat",
            }
        )


def _filter_moov_children_boxes(
    children: T.Iterable[BoxDict],
) -> T.Generator[BoxDict, None, None]:
    for box in children:
        if box["type"] == b"trak":
            if _is_video_trak(box):
                yield box
        elif box["type"] == b"mvhd":
            yield box


def find_movie_timescale(moov_children: T.Sequence[BoxDict]) -> int:
    mvhd = cparser.find_box_at_pathx(moov_children, [b"mvhd"])
    return T.cast(T.Dict, mvhd["data"])["timescale"]


def _build_moov_typed_data(moov_children: T.Sequence[BoxDict]) -> bytes:
    return cparser.MP4WithoutSTBLBuilderConstruct.build_box(
        {
            "type": b"moov",
            "data": moov_children,
        }
    )


_MOOVChildrenParserConstruct = cparser.Box64ConstructBuilder(
    T.cast(cparser.SwitchMapType, cparser.MP4_WITHOUT_STBL_CMAP[b"moov"])
)


def transform_mp4(
    src_fp: T.BinaryIO,
    sample_generator: T.Callable[[T.BinaryIO, list[BoxDict]], T.Iterator[io.IOBase]]
    | None = None,
) -> io_utils.ChainedIO:
    # extract ftyp
    src_fp.seek(0)
    ftyp_data = sparser.parse_mp4_data_firstx(src_fp, [b"ftyp"])

    # extract moov
    src_fp.seek(0)
    moov_data = sparser.parse_mp4_data_firstx(src_fp, [b"moov"])
    moov_children = _MOOVChildrenParserConstruct.parse_boxlist(moov_data)

    # filter tracks in moov
    moov_children = list(_filter_moov_children_boxes(moov_children))

    # extract video samples
    source_samples = list(iterate_samples(moov_children))
    sample_readers: list[io.IOBase] = [
        io_utils.SlicedIO(src_fp, sample.offset, sample.size)
        for sample in source_samples
    ]
    if sample_generator is not None:
        sample_readers.extend(sample_generator(src_fp, moov_children))

    _update_all_trak_tkhd(moov_children)

    return build_mp4(ftyp_data, moov_children, sample_readers)


class MP4CutError(ValueError):
    """The video cannot be cut where asked (see transform_mp4_cut())"""


@dataclasses.dataclass(frozen=True)
class MP4Header:
    """
    The data of the ftyp and moov boxes of an MP4 file, read once to cut the
    file more than once (see transform_mp4_cut())
    """

    ftyp_data: bytes
    moov_data: bytes

    @classmethod
    def read(cls, src_fp: T.BinaryIO) -> MP4Header:
        src_fp.seek(0)
        ftyp_data = sparser.parse_mp4_data_firstx(src_fp, [b"ftyp"])
        src_fp.seek(0)
        moov_data = sparser.parse_mp4_data_firstx(src_fp, [b"moov"])
        return cls(ftyp_data=ftyp_data, moov_data=moov_data)


@dataclasses.dataclass(frozen=True)
class MP4Cut:
    """A part of a video, as transform_mp4_cut() cuts it"""

    stream: io_utils.ChainedIO
    # Where the part starts and ends in the source video, in seconds of the
    # time of its first video track (see transform_mp4_cut()): the decoding
    # times of the first sample kept, and of the end of the last one, of the
    # video track that runs the longest
    start: float
    end: float


@dataclasses.dataclass(frozen=True)
class _TrackCut:
    timescale: int
    # The samples of the track, in decoding order
    samples: list[RawSample]
    # The samples kept: samples[start:end]
    start: int
    end: int

    @property
    def start_time(self) -> float:
        return sum(s.timedelta for s in self.samples[: self.start]) / self.timescale

    @property
    def duration(self) -> int:
        """In the media timescale"""
        return sum(s.timedelta for s in self.samples[self.start : self.end])

    @property
    def end_time(self) -> float:
        return self.start_time + self.duration / self.timescale


def _composition_times(samples: T.Sequence[RawSample]) -> list[int]:
    """The composition times of samples in decoding order, edit lists aside"""
    return [
        dt + s.composition_offset
        for dt, s in zip(
            itertools.accumulate((s.timedelta for s in samples), initial=0), samples
        )
    ]


def _plan_track_cut(trak: BoxDict, start: float, end: float) -> _TrackCut:
    """
    The samples of the track to keep to present it from **start** to **end**
    (seconds from the decoding time of its first sample): from the last sync
    sample decoded and presented by **start**, to the first sync sample from
    which every sample is presented after **end**, left out. The leading
    pictures of an open GOP are decoded after its sync sample, but presented
    before it, maybe by **end**
    """
    mdhd = cparser.find_box_at_pathx(trak, [b"trak", b"mdia", b"mdhd"])
    timescale = T.cast(T.Dict[str, T.Any], mdhd["data"])["timescale"]
    stbl_box = cparser.find_box_at_pathx(trak, [b"trak", b"mdia", b"minf", b"stbl"])
    _, raw_samples = sample_parser.extract_raw_samples_from_stbl_data(
        T.cast(bytes, stbl_box["data"])
    )
    samples = list(raw_samples)
    if not samples:
        # As in a fragmented MP4, whose samples are listed after its moov box
        raise MP4CutError("The video track lists no samples")

    start_ts, end_ts = start * timescale, end * timescale
    composition_times = _composition_times(samples)
    presentation_end = max(
        ct + s.timedelta for ct, s in zip(composition_times, samples)
    )
    if presentation_end <= start_ts or end_ts < min(composition_times):
        raise MP4CutError(
            f"The video track presents no frame from {start} to {end} seconds"
        )

    start_idx = 0
    dt = 0
    for idx, s in enumerate(samples):
        if start_ts < dt:
            break
        if s.is_sync and composition_times[idx] <= start_ts:
            start_idx = idx
        dt += s.timedelta

    # The earliest composition time of each sample and those decoded after it
    later_min = composition_times[:]
    for idx in range(len(samples) - 2, -1, -1):
        later_min[idx] = min(later_min[idx], later_min[idx + 1])
    end_idx = next(
        (
            idx
            for idx in range(start_idx + 1, len(samples))
            if samples[idx].is_sync and end_ts < later_min[idx]
        ),
        len(samples),
    )

    return _TrackCut(timescale, samples, start_idx, end_idx)


def _drop_leading_pictures(samples: T.Sequence[RawSample]) -> list[RawSample]:
    """
    Leave out the samples, after the first one (a sync sample), that are
    presented before it. In an open GOP they reference the GOP before, which
    is not kept, so no decoder could show them. Each one's duration goes to
    the sample before it, so the samples after it keep their times
    """
    if not samples:
        return []
    first_composition_time = samples[0].composition_offset
    kept: list[RawSample] = [samples[0]]
    dt = samples[0].timedelta
    for s in samples[1:]:
        if not s.is_sync and dt + s.composition_offset < first_composition_time:
            kept[-1] = kept[-1]._replace(timedelta=kept[-1].timedelta + s.timedelta)
        else:
            kept.append(s)
        dt += s.timedelta
    return kept


def _set_duration(boxdata: dict[str, T.Any], duration: int) -> None:
    boxdata["duration"] = duration
    if UINT32_MAX < duration:
        boxdata["version"] = 1


def _apply_track_cut(trak: BoxDict, movie_timescale: int, cut: _TrackCut) -> int:
    """
    Keep only the samples of the cut in the track, with its durations and
    edit list set to them. Return its duration in the movie timescale
    """
    kept = _drop_leading_pictures(cut.samples[cut.start : cut.end])

    stbl_box = cparser.find_box_at_pathx(trak, [b"trak", b"mdia", b"minf", b"stbl"])
    descriptions, _ = sample_parser.extract_raw_samples_from_stbl_data(
        T.cast(bytes, stbl_box["data"])
    )
    stbl_box["data"] = _STBLChildrenBuilderConstruct.build_boxlist(
        build_stbl_from_raw_samples(descriptions, kept)
    )

    # Whatever edits the source had, present the part from its first frame
    # to its last: one edit from the earliest composition time
    composition_times = _composition_times(kept)
    earliest = min(composition_times)
    presentation_duration = (
        max(ct + s.timedelta for ct, s in zip(composition_times, kept)) - earliest
    )
    movie_duration = presentation_duration * movie_timescale // cut.timescale

    mdhd = cparser.find_box_at_pathx(trak, [b"trak", b"mdia", b"mdhd"])
    _set_duration(
        T.cast(T.Dict[str, T.Any], mdhd["data"]), sum(s.timedelta for s in kept)
    )
    # That of its edits
    tkhd = cparser.find_box_at_pathx(trak, [b"trak", b"tkhd"])
    _set_duration(T.cast(T.Dict[str, T.Any], tkhd["data"]), movie_duration)

    trak_children = T.cast(T.List[BoxDict], trak["data"])
    trak_children[:] = [box for box in trak_children if box["type"] != b"edts"]
    elst: BoxDict = {
        "type": b"elst",
        "data": {
            "version": 1,
            "entries": [
                {
                    "segment_duration": movie_duration,
                    "media_time": earliest,
                    "media_rate_integer": 1,
                    "media_rate_fraction": 0,
                }
            ],
        },
    }
    # Right after tkhd, as ISO/IEC 14496-12 orders them
    trak_children.insert(1, {"type": b"edts", "data": [elst]})

    return movie_duration


def transform_mp4_cut(
    src_fp: T.BinaryIO,
    header: MP4Header,
    start: float,
    end: float,
    sample_generator_factory: T.Callable[
        [float], T.Callable[[T.BinaryIO, list[BoxDict]], T.Iterator[io.IOBase]]
    ]
    | None = None,
) -> MP4Cut:
    """
    Like transform_mp4(), but keep only the part of the video from **start**
    to **end**, in seconds from the decoding time of the first sample of its
    first video track: the time that the samples of a CAMM track have
    against it, edit lists aside. **header** is that of **src_fp**.

    The part starts at a sync sample decoded and presented by **start**, and
    ends before the first sync sample from which every frame is presented
    after **end**: every frame presented in between decodes from the samples
    kept, and no frame is encoded again. The source is read for those
    samples only. Other video tracks, such as the second lens of a 360
    camera, are cut at the same time, and end at a sync sample of their own,
    which may be later; raise MP4CutError if no sync sample of theirs is
    there, or if a video track presents no frame from **start** to **end**.

    The part starts at time 0 of the new video. **sample_generator_factory**
    is called with its start in the source (MP4Cut.start), and returns the
    sample generator of transform_mp4(), to time the samples that it adds
    on the new video. The creation time of the new video is that of the
    source plus its start, in whole seconds as the movie header gives it.
    """
    if math.isnan(start) or math.isnan(end):
        raise MP4CutError(f"The cut has no time: from {start} to {end}")
    if end < start:
        raise MP4CutError(f"The cut ends ({end}) before it starts ({start})")

    moov_children = _MOOVChildrenParserConstruct.parse_boxlist(header.moov_data)
    moov_children = list(_filter_moov_children_boxes(moov_children))
    movie_timescale = find_movie_timescale(moov_children)

    traks = list(_filter_trak_boxes(moov_children))
    if not traks:
        raise MP4CutError("No video track found")

    track_cuts = [_plan_track_cut(trak, start, end) for trak in traks]
    first_cut = track_cuts[0]
    cut_start = first_cut.start_time
    for cut in track_cuts[1:]:
        # Within a millisecond, as the tracks may have other timescales
        if 0.001 < abs(cut.start_time - cut_start):
            raise MP4CutError(
                f"The video tracks have no sync sample at the same time near {start} seconds: {cut_start} and {cut.start_time} seconds"
            )

    movie_duration = max(
        _apply_track_cut(trak, movie_timescale, cut)
        for trak, cut in zip(traks, track_cuts)
    )
    mvhd = cparser.find_box_at_pathx(moov_children, [b"mvhd"])
    mvhd_data = T.cast(T.Dict[str, T.Any], mvhd["data"])
    _set_duration(mvhd_data, movie_duration)
    # Zero if unknown
    if mvhd_data.get("creation_time"):
        mvhd_data["creation_time"] += round(cut_start)
        if UINT32_MAX < mvhd_data["creation_time"]:
            mvhd_data["version"] = 1

    sample_readers: list[io.IOBase] = [
        io_utils.SlicedIO(src_fp, sample.offset, sample.size)
        for sample in iterate_samples(moov_children)
    ]
    if sample_generator_factory is not None:
        sample_readers.extend(
            sample_generator_factory(cut_start)(src_fp, moov_children)
        )

    _update_all_trak_tkhd(moov_children)

    return MP4Cut(
        stream=build_mp4(header.ftyp_data, moov_children, sample_readers),
        start=cut_start,
        end=max(cut.end_time for cut in track_cuts),
    )


def build_mp4(
    ftyp_data: bytes,
    moov_children: T.Sequence[BoxDict],
    sample_readers: T.Iterable[io.IOBase],
) -> io_utils.ChainedIO:
    ftyp_typed_data = cparser.MP4WithoutSTBLBuilderConstruct.build_box(
        {"type": b"ftyp", "data": ftyp_data}
    )
    mdat_body_size = sum(sample.size for sample in iterate_samples(moov_children))
    # moov_children should be immutable since here
    new_moov_typed_data = _rewrite_and_build_moov_typed_data(
        len(ftyp_typed_data), moov_children
    )
    return io_utils.ChainedIO(
        [
            # ftyp
            io.BytesIO(ftyp_typed_data),
            # moov
            io.BytesIO(new_moov_typed_data),
            # mdat
            io.BytesIO(_build_mdat_header_data(mdat_body_size)),
            *sample_readers,
        ]
    )


def _rewrite_and_build_moov_typed_data(
    moov_offset: int, moov_children: T.Sequence[BoxDict]
) -> bytes:
    # build moov for calculating moov size
    sample_offset = 0
    for box in _filter_trak_boxes(moov_children):
        sample_offset = _update_sbtl_sample_offsets(box, sample_offset)
    moov_typed_data = _build_moov_typed_data(moov_children)
    moov_typed_data_size = len(moov_typed_data)

    # mdat header size
    mdat_body_size = sum(sample.size for sample in iterate_samples(moov_children))
    mdat_header_data = _build_mdat_header_data(mdat_body_size)

    # build moov for real
    sample_offset = moov_offset + len(moov_typed_data) + len(mdat_header_data)
    for box in _filter_trak_boxes(moov_children):
        sample_offset = _update_sbtl_sample_offsets(box, sample_offset)
    moov_typed_data = _build_moov_typed_data(moov_children)
    assert len(moov_typed_data) == moov_typed_data_size, (
        f"{len(moov_typed_data)} != {moov_typed_data_size}"
    )

    return moov_typed_data
