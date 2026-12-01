# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

from __future__ import annotations

import dataclasses
import io
import math
import typing as T

import pytest

from mapillary_tools import geo
from mapillary_tools.camm import camm_builder, camm_parser
from mapillary_tools.mp4 import (
    construct_mp4_parser as cparser,
    mp4_sample_parser as sample_parser,
    simple_mp4_builder as builder,
)

_FTYP_DATA = b"isom" + (512).to_bytes(4, "big") + b"isomiso2avc1mp41"
_STBLBuilder = cparser.Box32ConstructBuilder(
    T.cast(cparser.SwitchMapType, cparser.CMAP[b"stbl"])
)


@dataclasses.dataclass
class _Track:
    name: str
    handler: bytes
    timescale: int
    timedeltas: list[int]
    syncs: set[int]
    composition_offsets: list[int] | None = None

    def sample_data(self, idx: int) -> bytes:
        return f"{self.name}{idx:04d};".encode()

    def raw_samples(self) -> list[sample_parser.RawSample]:
        return [
            sample_parser.RawSample(
                description_idx=1,
                offset=0,
                size=len(self.sample_data(idx)),
                timedelta=delta,
                composition_offset=(
                    self.composition_offsets[idx] if self.composition_offsets else 0
                ),
                is_sync=idx in self.syncs,
            )
            for idx, delta in enumerate(self.timedeltas)
        ]

    def trak(self) -> cparser.BoxDict:
        stbl = builder.build_stbl_from_raw_samples(
            [{"format": b"avc1", "data_reference_index": 1, "data": b""}],
            self.raw_samples(),
        )
        duration = sum(self.timedeltas)
        return {
            "type": b"trak",
            "data": [
                {"type": b"tkhd", "data": {"version": 0, "duration": duration}},
                {
                    "type": b"edts",
                    "data": [
                        {
                            "type": b"elst",
                            "data": {
                                "version": 0,
                                "entries": [
                                    {
                                        "segment_duration": duration,
                                        "media_time": 0,
                                        "media_rate_integer": 1,
                                        "media_rate_fraction": 0,
                                    }
                                ],
                            },
                        }
                    ],
                },
                {
                    "type": b"mdia",
                    "data": [
                        {
                            "type": b"mdhd",
                            "data": {
                                "version": 0,
                                "creation_time": 0,
                                "modification_time": 0,
                                "timescale": self.timescale,
                                "duration": duration,
                                "language": 21956,
                            },
                        },
                        {
                            "type": b"hdlr",
                            "data": {"handler_type": self.handler, "name": ""},
                        },
                        {
                            "type": b"minf",
                            "data": [
                                {
                                    "type": b"stbl",
                                    "data": _STBLBuilder.build_boxlist(stbl),
                                }
                            ],
                        },
                    ],
                },
            ],
        }


def _build_mp4(tracks: T.Sequence[_Track]) -> bytes:
    """An MP4 file of the tracks, 1000 movie timescale units a second"""
    moov_children: list[cparser.BoxDict] = [
        {
            "type": b"mvhd",
            "data": {
                "version": 0,
                "creation_time": 0,
                "modification_time": 0,
                "timescale": 1000,
                "duration": 0,
                "next_track_ID": len(tracks) + 1,
            },
        },
        *(track.trak() for track in tracks),
    ]
    readers = [
        io.BytesIO(track.sample_data(idx))
        for track in tracks
        for idx in range(len(track.timedeltas))
    ]
    return builder.build_mp4(_FTYP_DATA, moov_children, readers).read()


def _video(name="v", syncs=frozenset({0, 10, 20}), composition_offsets=None) -> _Track:
    """30 frames of 1 second, a sync sample every 10"""
    return _Track(name, b"vide", 1000, [1000] * 30, set(syncs), composition_offsets)


def _audio() -> _Track:
    return _Track("a", b"soun", 48000, [48000] * 30, set(range(30)))


def _cut(data: bytes, start: float, end: float, **kwargs) -> builder.MP4Cut:
    fp = io.BytesIO(data)
    return builder.transform_mp4_cut(
        fp, builder.MP4Header.read(fp), start, end, **kwargs
    )


def _parse(cut: builder.MP4Cut) -> tuple[bytes, sample_parser.MovieBoxParser]:
    data = cut.stream.read()
    return data, sample_parser.MovieBoxParser.parse_stream(io.BytesIO(data))


def _sample_names(data: bytes, track: sample_parser.TrackBoxParser) -> list[str]:
    return [
        data[s.offset : s.offset + s.size].decode().rstrip(";")
        for s in track.extract_raw_samples()
    ]


def test_cut_keeps_the_gops_around_the_range():
    cut = _cut(_build_mp4([_video(), _audio()]), 12, 18)

    assert (cut.start, cut.end) == (10, 20)
    data, moov = _parse(cut)
    # The audio track is left out, as transform_mp4() leaves it out
    (track,) = moov.extract_tracks()
    assert _sample_names(data, track) == [f"v{idx:04d}" for idx in range(10, 20)]
    samples = list(track.extract_samples())
    assert samples[0].exact_time == 0
    assert samples[0].raw_sample.is_sync
    assert [s.raw_sample.is_sync for s in samples[1:]] == [False] * 9
    assert track.extract_mdhd_boxdata()["duration"] == 10_000
    assert track.extract_tkhd_boxdata()["duration"] == 10_000
    assert moov.extract_mvhd_boxdata()["duration"] == 10_000
    elst = track.extract_elst_boxdata()
    assert elst is not None
    assert [(e["segment_duration"], e["media_time"]) for e in elst["entries"]] == [
        (10_000, 0)
    ]


@pytest.mark.parametrize(
    "start, end, expected",
    [
        # The frame at 20 seconds is presented at the end: its GOP is kept
        (10, 20, (10, 30)),
        (10, 19.5, (10, 20)),
        (0, 5, (0, 10)),
        (25, 100, (20, 30)),
        (-1, 0, (0, 10)),
    ],
)
def test_cut_ends(start, end, expected):
    cut = _cut(_build_mp4([_video()]), start, end)

    assert (cut.start, cut.end) == expected
    data, moov = _parse(cut)
    assert _sample_names(data, moov.extract_track_at(0)) == [
        f"v{idx:04d}" for idx in range(*expected)
    ]


def test_cut_b_frames_presented_from_the_earliest():
    # Decoded I P B B P B B, presented I B B P B B P, one frame late
    gop = [1000, 3000, 0, 0, 3000, 0, 0]
    video = _Track("v", b"vide", 1000, [1000] * 28, {0, 7, 14, 21}, gop * 4)

    # The sync sample at 7 seconds is presented at 8
    cut = _cut(_build_mp4([video]), 9.5, 12)

    assert (cut.start, cut.end) == (7, 14)
    data, moov = _parse(cut)
    track = moov.extract_track_at(0)
    assert _sample_names(data, track) == [f"v{idx:04d}" for idx in range(7, 14)]
    assert [s.composition_offset for s in track.extract_raw_samples()] == gop
    elst = track.extract_elst_boxdata()
    assert elst is not None
    assert [(e["segment_duration"], e["media_time"]) for e in elst["entries"]] == [
        (7000, 1000)
    ]


def test_cut_starts_at_a_sync_sample_presented_by_the_start():
    gop = [1000, 3000, 0, 0, 3000, 0, 0]
    video = _Track("v", b"vide", 1000, [1000] * 28, {0, 7, 14, 21}, gop * 4)

    # Decoded at 7 seconds, but presented at 8, after the start
    cut = _cut(_build_mp4([video]), 7.5, 12)

    assert (cut.start, cut.end) == (0, 14)


def test_cut_leaves_out_the_leading_pictures_of_an_open_gop():
    offsets = [0] * 30
    # The sync sample at 10 seconds is presented at 12, after two frames
    # that reference the GOP before it
    offsets[10:13] = [2000, -1000, -1000]
    video = _video(composition_offsets=offsets)

    cut = _cut(_build_mp4([video]), 12.5, 14)

    assert (cut.start, cut.end) == (10, 20)
    data, moov = _parse(cut)
    track = moov.extract_track_at(0)
    assert _sample_names(data, track) == ["v0010"] + [
        f"v{idx:04d}" for idx in range(13, 20)
    ]
    samples = list(track.extract_samples())
    # The frames after them keep their times
    assert [s.exact_time for s in samples] == [0, *range(3, 10)]
    assert [s.exact_composition_time for s in samples] == [2, *range(3, 10)]
    assert track.extract_mdhd_boxdata()["duration"] == 10_000


def test_cut_other_video_tracks_at_the_same_time():
    cut = _cut(_build_mp4([_video("v"), _audio(), _video("w")]), 12, 18)

    data, moov = _parse(cut)
    first, second = moov.extract_tracks()
    assert _sample_names(data, first) == [f"v{idx:04d}" for idx in range(10, 20)]
    assert _sample_names(data, second) == [f"w{idx:04d}" for idx in range(10, 20)]
    assert [t.extract_tkhd_boxdata()["track_ID"] for t in (first, second)] == [1, 2]


def test_cut_fails_without_sync_samples_at_the_same_time():
    data = _build_mp4([_video("v"), _video("w", syncs={0, 5, 15, 25})])

    with pytest.raises(builder.MP4CutError):
        _cut(data, 12, 18)


def test_cut_fails_if_it_ends_before_it_starts():
    with pytest.raises(builder.MP4CutError):
        _cut(_build_mp4([_video()]), 18, 12)


def test_cut_reads_only_the_samples_kept():
    data = _build_mp4([_video(), _audio()])
    read: list[tuple[int, int]] = []

    class _Reader(io.BytesIO):
        def read(self, n=-1):
            offset = self.tell()
            chunk = super().read(n)
            read.append((offset, len(chunk)))
            return chunk

    fp = _Reader(data)
    header = builder.MP4Header.read(fp)
    read.clear()
    cut = builder.transform_mp4_cut(fp, header, 12, 18)
    assert read == []
    cut.stream.read()

    video = _video()
    assert b"".join(data[offset : offset + size] for offset, size in read) == b"".join(
        video.sample_data(idx) for idx in range(10, 20)
    )


def test_cut_times_added_samples_on_the_new_video():
    points = [
        geo.Point(time=t, lat=59.5 + t / 10_000, lon=11.6, alt=None, angle=None)
        for t in (12.5, 15.0, 17.5)
    ]
    starts: list[float] = []

    def factory(cut_start: float):
        starts.append(cut_start)
        return camm_builder.camm_sample_generator2(
            camm_parser.CAMMInfo(
                mini_gps=[
                    dataclasses.replace(p, time=p.time - cut_start) for p in points
                ]
            )
        )

    cut = _cut(_build_mp4([_video()]), 12.5, 17.5, sample_generator_factory=factory)

    assert starts == [10]
    camm_info = camm_parser.extract_camm_info(T.cast(T.BinaryIO, cut.stream))
    assert camm_info is not None
    assert [round(p.time, 3) for p in camm_info.mini_gps or []] == [2.5, 5.0, 7.5]


def test_cut_a_video_of_one_gop_whole():
    # The H.265 video track of this video has negative composition offsets
    # and one sync sample
    path = "tests/data/videos/sample-5s_h265.mp4"
    with open(path, "rb") as fp:
        source = sample_parser.MovieBoxParser.parse_stream(fp)
        source_samples = list(source.extract_track_at(0).extract_raw_samples())
        cut = builder.transform_mp4_cut(fp, builder.MP4Header.read(fp), 1, 2)
        target = sample_parser.MovieBoxParser.parse_stream(
            T.cast(T.BinaryIO, cut.stream)
        )

    assert cut.start == 0
    target_samples = list(target.extract_track_at(0).extract_raw_samples())
    assert [
        (s.size, s.timedelta, s.composition_offset, s.is_sync) for s in target_samples
    ] == [
        (s.size, s.timedelta, s.composition_offset, s.is_sync) for s in source_samples
    ]


def test_cut_keeps_the_leading_pictures_presented_by_the_end():
    offsets = [0] * 30
    # The sync sample at 10 seconds is presented at 12, after two frames,
    # presented at 10 and 11, that are decoded after it
    offsets[10:13] = [2000, -1000, -1000]
    video = _video(composition_offsets=offsets)

    cut = _cut(_build_mp4([video]), 2, 10.5)

    # The frame presented at 10 seconds is decoded after the sync sample at
    # 10 seconds, so the cut runs on to the next one
    assert (cut.start, cut.end) == (0, 20)


def test_cut_ends_by_presentation_time():
    gop = [1000, 3000, 0, 0, 3000, 0, 0]
    video = _Track("v", b"vide", 1000, [1000] * 28, {0, 7, 14, 21}, gop * 4)

    # The sync sample at 14 seconds is presented at 15, after the end
    cut = _cut(_build_mp4([video]), 9.5, 14.5)

    assert (cut.start, cut.end) == (7, 14)


def test_cut_times_added_samples_on_the_frames_of_the_new_video():
    # Decoded I P B B P B B, presented I B B P B B P, one frame late
    gop = [1000, 3000, 0, 0, 3000, 0, 0]
    video = _Track("v", b"vide", 1000, [1000] * 28, {0, 7, 14, 21}, gop * 4)
    # The composition times of the frames, against which the points are
    # timed: the sync sample at 7 seconds is presented at 8
    source_frames = {
        idx + offset // 1000: f"v{idx:04d}" for idx, offset in enumerate(gop * 4)
    }
    times = [9, 10, 11, 12, 13]
    points = [
        geo.Point(time=t, lat=59.5 + t / 10_000, lon=11.6, alt=None, angle=None)
        for t in times
    ]

    def factory(cut_start: float):
        return camm_builder.camm_sample_generator2(
            camm_parser.CAMMInfo(
                mini_gps=[
                    dataclasses.replace(p, time=p.time - cut_start) for p in points
                ]
            )
        )

    cut = _cut(_build_mp4([video]), 9, 13, sample_generator_factory=factory)

    data, moov = _parse(cut)
    track = moov.extract_track_at(0)
    names = _sample_names(data, track)
    frames = {
        round(s.exact_composition_time, 3): name
        for s, name in zip(track.extract_samples(), names)
    }
    camm_info = camm_parser.extract_camm_info(io.BytesIO(data))
    assert camm_info is not None
    # Each point is on the frame it is on in the source
    assert [frames[round(p.time, 3)] for p in camm_info.mini_gps or []] == [
        source_frames[t] for t in times
    ]


def test_cut_presents_every_frame_kept():
    offsets = [0] * 30
    # The last frame is presented a frame late, as when a cut of the source
    # left out the frames presented before it
    offsets[29] = 1000
    video = _video(composition_offsets=offsets)

    cut = _cut(_build_mp4([video]), 25, 30)

    _, moov = _parse(cut)
    track = moov.extract_track_at(0)
    assert track.extract_mdhd_boxdata()["duration"] == 10_000
    # The last frame is presented from 10 to 11 seconds
    assert track.extract_tkhd_boxdata()["duration"] == 11_000
    assert moov.extract_mvhd_boxdata()["duration"] == 11_000
    elst = track.extract_elst_boxdata()
    assert elst is not None
    assert [(e["segment_duration"], e["media_time"]) for e in elst["entries"]] == [
        (11_000, 0)
    ]


def test_cut_replaces_the_edit_list():
    cut = _cut(_build_mp4([_video()]), 12, 18)

    boxes = cparser.MP4WithoutSTBLParserConstruct.parse_boxlist(cut.stream.read())
    trak = cparser.find_box_at_pathx(boxes, [b"moov", b"trak"])
    assert [box["type"] for box in T.cast(T.List[cparser.BoxDict], trak["data"])] == [
        b"tkhd",
        b"edts",
        b"mdia",
    ]


def test_cut_ends_with_the_video_track_that_runs_the_longest():
    data = _build_mp4([_video("v"), _video("w", syncs={0, 10, 25})])

    cut = _cut(data, 12, 18)

    assert (cut.start, cut.end) == (10, 25)
    data, moov = _parse(cut)
    first, second = moov.extract_tracks()
    assert _sample_names(data, second) == [f"w{idx:04d}" for idx in range(10, 25)]
    assert moov.extract_mvhd_boxdata()["duration"] == 15_000


@pytest.mark.parametrize(
    "start, end",
    [(31, 40), (30, 30), (-3, -1), (math.nan, 5), (5, math.nan)],
)
def test_cut_fails_where_no_frame_is_presented(start, end):
    with pytest.raises(builder.MP4CutError):
        _cut(_build_mp4([_video()]), start, end)


def test_cut_moves_the_creation_time_to_its_start():
    data = _build_mp4([_video()])
    moov_start = data.index(b"mvhd") - 4
    # creation_time, after the version and the flags of the mvhd box
    creation_time = moov_start + 8 + 4
    data = (
        data[:creation_time]
        + (3_700_000_000).to_bytes(4, "big")
        + data[creation_time + 4 :]
    )

    cut = _cut(data, 12.6, 18)

    _, moov = _parse(cut)
    assert moov.extract_mvhd_boxdata()["creation_time"] == 3_700_000_010
