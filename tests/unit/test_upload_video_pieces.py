# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

"""
A video whose track has gaps (types.VideoMetadata.track_gaps) is uploaded in
pieces, one sequence for each part of its track between them.
"""

from __future__ import annotations

import dataclasses
import errno
import io
import typing as T
from pathlib import Path

import py.path
import pytest
from mapillary_tools import (
    constants,
    exceptions,
    fingerprint,
    geo,
    history,
    process_sequence_properties as psp,
    types,
    upload,
    uploader,
)
from mapillary_tools.camm import camm_parser
from mapillary_tools.mp4 import (
    io_utils,
    mp4_sample_parser as sample_parser,
    simple_mp4_builder,
)

from ..integration.fixtures import setup_upload  # noqa: F401
from .test_simple_mp4_cut import _build_mp4, _sample_names, _Track, _video

_USER_ITEMS: T.Any = {"user_upload_token": "YOUR_USER_ACCESS_TOKEN"}


@pytest.fixture(autouse=True)
def _no_min_video_upload_size(monkeypatch):
    """The test videos are far smaller than constants.MIN_VIDEO_UPLOAD_SIZE"""
    monkeypatch.setattr(constants, "MIN_VIDEO_UPLOAD_SIZE", 0)


def _points(times: T.Iterable[float], lat: float | None = None) -> list[geo.Point]:
    """Heading north at 10 m/s, or staying at lat"""
    return [
        geo.Point(
            time=float(t),
            lat=59.5 + t * 10 / 111_320 if lat is None else lat,
            lon=11.6,
            alt=None,
            angle=None,
        )
        for t in times
    ]


def _write_video(path: Path, *tracks: _Track) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_build_mp4(tracks or [_video()]))
    return path


def _metadata(path: Path) -> types.VideoMetadata:
    """A track from 1 to 8 seconds and from 21 to 28, of a 30-second video"""
    return types.VideoMetadata(
        path,
        types.FileType.VIDEO,
        points=_points(range(1, 9)) + _points(range(21, 29)),
        track_gaps=[(8.0, 21.0)],
    )


def _upload_videos(
    metadatas: T.Sequence[types.VideoMetadata],
) -> tuple[list[uploader.UploadResult], list[dict]]:
    emitter = uploader.EventEmitter()
    started: list[dict] = []
    emitter.on("upload_start")(lambda payload: started.append(dict(payload)))
    mly_uploader = uploader.Uploader(
        uploader.UploadOptions(_USER_ITEMS, dry_run=True), emitter=emitter
    )
    results = [
        result
        for _, result in uploader.VideoUploader.upload_videos(mly_uploader, metadatas)
    ]
    return results, started


def _uploaded(upload_dir: py.path.local) -> list[tuple[list[str], list[float]]]:
    """The video samples and the CAMM point times of each uploaded video"""
    uploaded = []
    for path in sorted(Path(upload_dir).glob("*.mp4")):
        data = path.read_bytes()
        moov = sample_parser.MovieBoxParser.parse_stream(io.BytesIO(data))
        names = [
            # Without the padding of _LargeTrack
            name.split(";")[0]
            for track in moov.extract_tracks()
            if track.is_video_track()
            for name in _sample_names(data, track)
        ]
        camm_info = camm_parser.extract_camm_info(io.BytesIO(data))
        assert camm_info is not None
        times = [round(p.time, 3) for p in camm_info.mini_gps or []]
        uploaded.append((names, times))
    return sorted(uploaded)


def _samples(name: str, first: int, last: int) -> list[str]:
    return [f"{name}{idx:04d}" for idx in range(first, last)]


class TestUploadInPieces:
    def test_a_piece_for_each_part(self, tmp_path: Path, setup_upload):
        video = _write_video(tmp_path / "video.mp4")

        results, started = _upload_videos([_metadata(video)])

        assert [(r.result, r.error) for r in results] == [("0", None), ("0", None)]
        assert [(r.video_piece_idx, r.video_piece_keys) for r in results] == [
            (0, ["1000-8000", "21000-28000"]),
            (1, ["1000-8000", "21000-28000"]),
        ]
        # From the sync sample before the first point of each part to the one
        # after its last, timed from the start of the piece
        assert _uploaded(setup_upload) == [
            (_samples("v", 0, 10), [float(t) for t in range(1, 9)]),
            (_samples("v", 20, 30), [float(t) for t in range(1, 9)]),
        ]
        assert [p["video_piece_idx"] for p in started] == [0, 1]
        assert [p["video_piece_keys"] for p in started] == [
            ["1000-8000", "21000-28000"]
        ] * 2
        keys = {p["sequence_md5sum"] for p in started}
        assert len(keys) == 2
        assert uploader.upload_key([video]) not in keys

    @pytest.mark.parametrize(
        "syncs, closed", [({0, 10, 20}, [False, True]), ({0}, [True])]
    )
    def test_video_closed_by_its_last_result(
        self, tmp_path: Path, setup_upload, monkeypatch, syncs, closed
    ):
        video = _write_video(tmp_path / "video.mp4", _video(syncs=syncs))
        opened: list[T.IO] = []
        path_open = Path.open

        def _open(self, *args, **kwargs):
            fp = path_open(self, *args, **kwargs)
            if self == video:
                opened.append(fp)
            return fp

        monkeypatch.setattr(Path, "open", _open)
        mly_uploader = uploader.Uploader(
            uploader.UploadOptions(_USER_ITEMS, dry_run=True)
        )

        # upload() deletes the video once its last piece, or the whole
        # video, is uploaded, which Windows refuses while it is open
        assert [
            result.error is None and all(fp.closed for fp in opened)
            for _, result in uploader.VideoUploader.upload_videos(
                mly_uploader, [_metadata(video)]
            )
        ] == closed

    def test_parts_with_too_few_points_are_none(self, tmp_path: Path, setup_upload):
        video = _write_video(tmp_path / "video.mp4")
        metadata = _metadata(video)
        metadata.track_gaps = [(8.0, 21.0), (21.0, 24.0)]
        metadata.points = [p for p in metadata.points if p.time not in [22, 23]]

        results, started = _upload_videos([metadata])

        # Not the point at 21 seconds alone
        assert len(results) == 2
        assert [p["video_piece_keys"] for p in started][0] == [
            "1000-8000",
            "24000-28000",
        ]

    def test_whole_without_gaps(self, tmp_path: Path, setup_upload):
        video = _write_video(tmp_path / "video.mp4")
        metadata = _metadata(video)
        metadata.track_gaps = []

        results, started = _upload_videos([metadata])

        assert len(results) == 1
        assert "video_piece_idx" not in started[0]
        assert _uploaded(setup_upload) == [
            (
                _samples("v", 0, 30),
                [float(t) for t in [*range(1, 9), *range(21, 29)]],
            )
        ]

    def test_whole_if_it_cannot_be_cut(self, tmp_path: Path, setup_upload, caplog):
        # The second video track has no sync sample at 20 seconds
        video = _write_video(
            tmp_path / "video.mp4", _video("v"), _video("w", syncs={0, 10, 25})
        )

        results, started = _upload_videos([_metadata(video)])

        assert len(results) == 1 and results[0].error is None
        assert "video_piece_idx" not in started[0]
        assert _uploaded(setup_upload) == [
            (
                _samples("v", 0, 30) + _samples("w", 0, 30),
                [float(t) for t in [*range(1, 9), *range(21, 29)]],
            )
        ]
        assert "it cannot be cut at the gaps of its track" in caplog.text

    def test_whole_if_cutting_fails(
        self, tmp_path: Path, setup_upload, caplog, monkeypatch
    ):
        video = _write_video(tmp_path / "video.mp4")
        transform_mp4_cut = simple_mp4_builder.transform_mp4_cut
        cuts = []

        def _transform_mp4_cut(*args, **kwargs):
            # The cut of the whole video, then that of the first piece
            if len(cuts) == 2:
                raise IndexError("list index out of range")
            cuts.append(args)
            return transform_mp4_cut(*args, **kwargs)

        monkeypatch.setattr(simple_mp4_builder, "transform_mp4_cut", _transform_mp4_cut)

        results, started = _upload_videos([_metadata(video)])

        assert [(r.error, r.video_piece_idx) for r in results] == [(None, None)]
        assert "video_piece_idx" not in started[0]
        assert [names for names, _ in _uploaded(setup_upload)] == [_samples("v", 0, 30)]
        assert (
            "it cannot be cut at the gaps of its track: IndexError: list index out of range"
            in caplog.text
        )

    def test_whole_video_built_only_to_upload_it_whole(
        self, tmp_path: Path, setup_upload, monkeypatch
    ):
        video = _write_video(tmp_path / "video.mp4")

        def _transform_mp4(*args, **kwargs):
            raise AssertionError("The video is uploaded in pieces")

        monkeypatch.setattr(simple_mp4_builder, "transform_mp4", _transform_mp4)

        results, _ = _upload_videos([_metadata(video)])

        assert [r.error for r in results] == [None, None]

    def test_whole_if_pieces_would_upload_more(
        self, tmp_path: Path, setup_upload, caplog
    ):
        # One sync sample: each piece would start with the video
        video = _write_video(tmp_path / "video.mp4", _video(syncs={0}))

        results, started = _upload_videos([_metadata(video)])

        assert len(results) == 1 and results[0].error is None
        assert "video_piece_idx" not in started[0]
        assert [names for names, _ in _uploaded(setup_upload)] == [_samples("v", 0, 30)]
        assert "more than all of it" in caplog.text


@dataclasses.dataclass
class _LargeTrack(_Track):
    """Samples of 10 kB, so that they make up most of an upload"""

    def sample_data(self, idx: int) -> bytes:
        return super().sample_data(idx).ljust(10_000, b"x")


def _large_video(syncs=frozenset(range(0, 30, 5))) -> _Track:
    """30 frames of 1 second, a sync sample every 5"""
    return _LargeTrack("v", b"vide", 1000, [1000] * 30, set(syncs))


class TestUploadInPiecesOfAtMostTheMaxSize:
    def _metadata_without_gaps(self, video: Path) -> types.VideoMetadata:
        return types.VideoMetadata(
            video, types.FileType.VIDEO, points=_points(range(1, 29))
        )

    def test_pieces_of_about_equal_length(
        self, tmp_path: Path, setup_upload, monkeypatch
    ):
        video = _write_video(tmp_path / "video.mp4", _large_video())
        monkeypatch.setattr(constants, "MAX_VIDEO_UPLOAD_SIZE", 200_000)

        results, started = _upload_videos([self._metadata_without_gaps(video)])

        assert [(r.result, r.error) for r in results] == [("0", None), ("0", None)]
        assert [p["video_piece_keys"] for p in started] == [
            ["1000-14000", "15000-28000"]
        ] * 2
        assert _uploaded(setup_upload) == [
            (_samples("v", 0, 15), [float(t) for t in range(1, 15)]),
            (_samples("v", 15, 30), [float(t) for t in range(0, 14)]),
        ]
        assert all(
            path.stat().st_size <= 200_000 for path in Path(setup_upload).glob("*.mp4")
        )

    def test_parts_between_gaps_in_smaller_pieces(
        self, tmp_path: Path, setup_upload, monkeypatch
    ):
        video = _write_video(tmp_path / "video.mp4", _large_video())
        monkeypatch.setattr(constants, "MAX_VIDEO_UPLOAD_SIZE", 60_000)

        results, started = _upload_videos([_metadata(video)])

        assert [r.error for r in results] == [None] * 4
        assert started[0]["video_piece_keys"] == [
            "1000-4000",
            "5000-8000",
            "21000-24000",
            "25000-28000",
        ]
        assert [names for names, _ in _uploaded(setup_upload)] == [
            _samples("v", 0, 5),
            _samples("v", 5, 10),
            _samples("v", 20, 25),
            _samples("v", 25, 30),
        ]

    def test_whole_if_its_upload_is_no_larger(
        self, tmp_path: Path, setup_upload, monkeypatch
    ):
        # The audio track makes the file larger, but is not uploaded
        audio = _LargeTrack("a", b"soun", 48000, [48000] * 30, set(range(30)))
        video = _write_video(tmp_path / "video.mp4", _large_video(), audio)
        assert 400_000 < video.stat().st_size
        monkeypatch.setattr(constants, "MAX_VIDEO_UPLOAD_SIZE", 400_000)

        results, started = _upload_videos([self._metadata_without_gaps(video)])

        assert [(r.error, r.video_piece_idx) for r in results] == [(None, None)]
        assert "video_piece_idx" not in started[0]
        assert [names for names, _ in _uploaded(setup_upload)] == [_samples("v", 0, 30)]

    def test_whole_if_its_sync_samples_are_too_far_apart(
        self, tmp_path: Path, setup_upload, monkeypatch, caplog
    ):
        # Each piece would start with the video
        video = _write_video(tmp_path / "video.mp4", _large_video(syncs={0}))
        monkeypatch.setattr(constants, "MAX_VIDEO_UPLOAD_SIZE", 200_000)

        results, started = _upload_videos([self._metadata_without_gaps(video)])

        assert [(r.error, r.video_piece_idx) for r in results] == [(None, None)]
        assert "video_piece_idx" not in started[0]
        assert [names for names, _ in _uploaded(setup_upload)] == [_samples("v", 0, 30)]
        assert "its sync samples are so far apart that its pieces" in caplog.text

    def test_not_in_pieces_without_a_max_size(
        self, tmp_path: Path, setup_upload, monkeypatch
    ):
        video = _write_video(tmp_path / "video.mp4", _large_video())
        monkeypatch.setattr(constants, "MAX_VIDEO_UPLOAD_SIZE", None)

        results, started = _upload_videos([self._metadata_without_gaps(video)])

        assert len(results) == 1 and results[0].error is None
        assert "video_piece_idx" not in started[0]

    @pytest.mark.parametrize("max_size", [-1, 0, 60_000])
    def test_max_size_below_the_min_is_raised_to_it(
        self, tmp_path: Path, setup_upload, monkeypatch, caplog, max_size: int
    ):
        videos = [
            _write_video(tmp_path / f"video{idx}.mp4", _large_video())
            for idx in range(2)
        ]
        monkeypatch.setattr(constants, "MAX_VIDEO_UPLOAD_SIZE", max_size)
        monkeypatch.setattr(constants, "MIN_VIDEO_UPLOAD_SIZE", 200_000)

        results, started = _upload_videos(
            [self._metadata_without_gaps(video) for video in videos]
        )

        # As with a max size of 200_000 (test_pieces_of_about_equal_length)
        assert [(r.result, r.error) for r in results] == [("0", None)] * 4
        assert [p["video_piece_keys"] for p in started] == [
            ["1000-14000", "15000-28000"]
        ] * 4
        assert all(
            path.stat().st_size <= 200_000 for path in Path(setup_upload).glob("*.mp4")
        )
        # Once, not for each video
        assert caplog.text.count("MAPILLARY_TOOLS_MAX_VIDEO_UPLOAD_SIZE") == 1
        assert "smaller than 195.3 KiB, which it is raised to" in caplog.text

    def test_max_size_not_below_the_min_unchanged(
        self, tmp_path: Path, setup_upload, monkeypatch, caplog
    ):
        video = _write_video(tmp_path / "video.mp4", _large_video())
        monkeypatch.setattr(constants, "MAX_VIDEO_UPLOAD_SIZE", 200_000)
        monkeypatch.setattr(constants, "MIN_VIDEO_UPLOAD_SIZE", 200_000)

        results, started = _upload_videos([self._metadata_without_gaps(video)])

        assert [p["video_piece_keys"] for p in started] == [
            ["1000-14000", "15000-28000"]
        ] * 2
        assert "MAPILLARY_TOOLS_MAX_VIDEO_UPLOAD_SIZE" not in caplog.text


class TestUploadHistory:
    @pytest.fixture(autouse=True)
    def _setup(self, tmp_path: Path, monkeypatch, setup_upload):
        self._history(tmp_path, monkeypatch)

    @staticmethod
    def _history(tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(
            constants, "MAPILLARY_UPLOAD_HISTORY_PATH", str(tmp_path / "history")
        )
        monkeypatch.setattr(
            constants, "MAPILLARY__ENABLE_UPLOAD_HISTORY_FOR_DRY_RUN", True
        )

    def _upload(
        self,
        metadata: types.VideoMetadata,
        monkeypatch,
        fail_piece=None,
        max_upload_size=None,
    ):
        """
        Upload, failing to finish the piece of index fail_piece, with
        constants.MAX_VIDEO_UPLOAD_SIZE set to max_upload_size if given;
        return the pieces finished
        """
        monkeypatch.undo()
        self._history(metadata.filename.parent.parent, monkeypatch)
        # Undone with the rest (see _no_min_video_upload_size)
        monkeypatch.setattr(constants, "MIN_VIDEO_UPLOAD_SIZE", 0)
        if max_upload_size is not None:
            monkeypatch.setattr(constants, "MAX_VIDEO_UPLOAD_SIZE", max_upload_size)
        finish_upload = uploader.Uploader.finish_upload
        finished: list[int] = []

        def _finish_upload(self, file_handle, cluster_filetype, progress=None):
            assert progress is not None
            piece_idx = progress.get("video_piece_idx")
            if fail_piece is not None and piece_idx == fail_piece:
                raise uploader.SequenceError("Failed to finish")
            finished.append(piece_idx)
            return finish_upload(self, file_handle, cluster_filetype, progress)

        monkeypatch.setattr(uploader.Uploader, "finish_upload", _finish_upload)
        upload.upload(
            metadata.filename.parent,
            _USER_ITEMS,
            num_upload_workers=1,
            _metadatas_from_process=[metadata],
            dry_run=True,
        )
        return finished

    @staticmethod
    def _video_recorded(path: Path) -> bool:
        uploaded = history.read_uploaded_files()
        assert uploaded is not None
        return uploaded.find(path) is not None

    def test_resumes_with_the_pieces_not_uploaded(
        self, tmp_path: Path, monkeypatch, caplog
    ):
        caplog.set_level("INFO")
        metadata = _metadata(_write_video(tmp_path / "videos" / "video.mp4"))

        assert self._upload(metadata, monkeypatch, fail_piece=1) == [0]
        assert not self._video_recorded(metadata.filename)
        assert "1 video uploaded\n" in caplog.text

        # The piece uploaded is not uploaded again: it would be a sequence
        # of its own again
        assert self._upload(metadata, monkeypatch) == [1]
        assert self._video_recorded(metadata.filename)

        assert self._upload(metadata, monkeypatch) == []

    def test_resumes_with_the_pieces_of_at_most_the_max_size_not_uploaded(
        self, tmp_path: Path, monkeypatch
    ):
        video = _write_video(tmp_path / "videos" / "video.mp4", _large_video())
        metadata = types.VideoMetadata(
            video, types.FileType.VIDEO, points=_points(range(1, 29))
        )

        assert self._upload(
            metadata, monkeypatch, fail_piece=1, max_upload_size=200_000
        ) == [0]
        assert not self._video_recorded(metadata.filename)

        assert self._upload(metadata, monkeypatch, max_upload_size=200_000) == [1]
        assert self._video_recorded(metadata.filename)

        # Nor uploaded whole once all its pieces are, without the limit
        assert self._upload(metadata, monkeypatch) == []

    def test_summary_counts_a_video_uploaded_in_pieces_once(
        self, tmp_path: Path, monkeypatch, caplog
    ):
        caplog.set_level("INFO")
        metadata = _metadata(_write_video(tmp_path / "videos" / "video.mp4"))

        assert self._upload(metadata, monkeypatch) == [0, 1]

        assert "1 video uploaded, as 2 sequences" in caplog.text

    @staticmethod
    def _record_pieces(metadata: types.VideoMetadata) -> None:
        """Record the pieces of the video, and not the video"""
        file_fingerprint = fingerprint.fingerprint_file(metadata.filename)
        for key in ["1000-8000", "21000-28000"]:
            history.write_uploaded_files(
                [
                    history.UploadedFile(
                        metadata.filename,
                        metadata.filename.stat().st_size,
                        fingerprint.part_fingerprint(file_fingerprint, key),
                    )
                ],
                {},
                {},
            )

    def test_video_recorded_once_its_pieces_are(self, tmp_path: Path, monkeypatch):
        """As when upload stopped after recording the last piece"""
        metadata = _metadata(_write_video(tmp_path / "videos" / "video.mp4"))
        self._record_pieces(metadata)
        assert not self._video_recorded(metadata.filename)

        assert self._upload(metadata, monkeypatch) == []
        assert self._video_recorded(metadata.filename)

    def test_history_that_cannot_be_written_stops_nothing(
        self, tmp_path: Path, monkeypatch
    ):
        metadata = _metadata(_write_video(tmp_path / "videos" / "video.mp4"))
        self._record_pieces(metadata)

        def _write_uploaded_files(*args, **kwargs):
            raise OSError("No space left on device")

        monkeypatch.setattr(history, "write_uploaded_files", _write_uploaded_files)
        upload.upload(
            metadata.filename.parent,
            _USER_ITEMS,
            num_upload_workers=1,
            _metadatas_from_process=[metadata],
            dry_run=True,
        )
        monkeypatch.undo()
        assert not self._video_recorded(metadata.filename)

    def test_pieces_of_a_video_recorded_whole_are_skipped(
        self, tmp_path: Path, monkeypatch
    ):
        metadata = _metadata(_write_video(tmp_path / "videos" / "video.mp4"))
        whole = types.VideoMetadata(
            metadata.filename, metadata.filetype, points=metadata.points
        )
        self._upload(whole, monkeypatch)
        assert self._video_recorded(metadata.filename)

        assert self._upload(metadata, monkeypatch) == []


def test_failed_piece_sent_with_its_fields(
    tmp_path: Path, setup_upload, monkeypatch, caplog
):
    metadata = _metadata(_write_video(tmp_path / "videos" / "video.mp4"))
    finish_upload = uploader.Uploader.finish_upload

    def _finish_upload(self, file_handle, cluster_filetype, progress=None):
        assert progress is not None
        if progress.get("video_piece_idx") == 1:
            raise uploader.SequenceError("Failed to finish")
        return finish_upload(self, file_handle, cluster_filetype, progress)

    monkeypatch.setattr(uploader.Uploader, "finish_upload", _finish_upload)
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        upload.ipc, "send", lambda type, payload: sent.append((type, dict(payload)))
    )

    upload.upload(
        metadata.filename.parent,
        _USER_ITEMS,
        num_upload_workers=1,
        _metadatas_from_process=[metadata],
        dry_run=True,
    )

    keys = ["1000-8000", "21000-28000"]
    # As in the progress events of the piece
    [started] = [
        payload
        for type, payload in sent
        if type == "upload_start" and payload["video_piece_idx"] == 1
    ]
    assert [payload for type, payload in sent if type == "upload_error"] == [
        {
            "file_type": "video",
            "import_path": str(metadata.filename),
            "sequence_md5sum": started["sequence_md5sum"],
            "video_piece_idx": 1,
            "video_piece_keys": keys,
            "error_type": "SequenceError",
            "error_message": "video.mp4 (piece 2 of 2): Failed to finish",
        }
    ]
    assert "SequenceError: video.mp4 (piece 2 of 2): Failed to finish" in caplog.text


def test_piece_that_fails_to_read_named_once(
    tmp_path: Path, setup_upload, monkeypatch, caplog
):
    metadata = _metadata(_write_video(tmp_path / "videos" / "video.mp4"))
    finish_upload = uploader.Uploader.finish_upload
    finished: list[int] = []

    def _finish_upload(self, file_handle, cluster_filetype, progress=None):
        finished.append(1)
        return finish_upload(self, file_handle, cluster_filetype, progress)

    read = io_utils.SlicedIO.read

    def _read(self, *args, **kwargs):
        # The samples of the second piece, as from a drive that was removed
        if finished:
            raise OSError(errno.EIO, "Input/output error")
        return read(self, *args, **kwargs)

    monkeypatch.setattr(uploader.Uploader, "finish_upload", _finish_upload)
    monkeypatch.setattr(io_utils.SlicedIO, "read", _read)
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        upload.ipc, "send", lambda type, payload: sent.append((type, dict(payload)))
    )

    upload.upload(
        metadata.filename.parent,
        _USER_ITEMS,
        num_upload_workers=1,
        _metadatas_from_process=[metadata],
        dry_run=True,
    )

    message = "video.mp4 (piece 2 of 2): [Errno 5] Input/output error"
    [error] = [payload for type, payload in sent if type == "upload_error"]
    assert (error["video_piece_idx"], error["error_type"], error["error_message"]) == (
        1,
        "FileReadError",
        message,
    )
    assert f"FileReadError: {message}\n" in caplog.text


class TestProcessChecks:
    def _check(
        self, metadata: types.VideoMetadata
    ) -> tuple[list[types.VideoMetadata], list[types.ErrorMetadata]]:
        return psp._check_video_limits(
            [metadata],
            max_sequence_filesize_in_bytes=None,
            max_capture_speed_kmh=400,
            max_radius_for_stationary_check=10,
        )

    def test_part_that_fails_is_left_out(self, tmp_path: Path, caplog):
        metadata = types.VideoMetadata(
            _write_video(tmp_path / "video.mp4"),
            types.FileType.VIDEO,
            points=_points(range(1, 9))
            + _points(range(11, 16), lat=59.6)
            + _points(range(21, 29)),
            track_gaps=[(8.0, 11.0), (15.0, 21.0)],
        )

        (checked,), errors = self._check(metadata)

        assert errors == []
        assert [p.time for p in checked.points] == [*range(1, 9), *range(21, 29)]
        # The gaps on either side of it become one
        assert checked.track_gaps == [(8.0, 21.0)]
        assert "Leaving out part 2 of 3" in caplog.text
        assert "Stationary video" in caplog.text

    def test_part_of_one_point_is_left_out(self, tmp_path: Path):
        metadata = types.VideoMetadata(
            _write_video(tmp_path / "video.mp4"),
            types.FileType.VIDEO,
            points=_points([0]) + _points(range(5, 13)),
            track_gaps=[(0.0, 5.0)],
        )

        (checked,), errors = self._check(metadata)

        assert [p.time for p in checked.points] == [*range(5, 13)]
        assert checked.track_gaps == []

    def test_fails_if_no_part_passes(self, tmp_path: Path):
        metadata = types.VideoMetadata(
            _write_video(tmp_path / "video.mp4"),
            types.FileType.VIDEO,
            points=_points(range(1, 5), lat=59.5) + _points(range(11, 15), lat=59.6),
            track_gaps=[(4.0, 11.0)],
        )

        checked, (error,) = self._check(metadata)

        assert checked == []
        assert isinstance(error.error, exceptions.MapillaryStationaryVideoError)

    def test_whole_track_checked_without_gaps(self, tmp_path: Path):
        # The jump between the two parts is far too fast
        metadata = types.VideoMetadata(
            _write_video(tmp_path / "video.mp4"),
            types.FileType.VIDEO,
            points=_points(range(1, 9)) + _points(range(9, 17), lat=60.5),
        )

        checked, (error,) = self._check(metadata)
        assert isinstance(error.error, exceptions.MapillaryCaptureSpeedTooFastError)

        metadata.track_gaps = [(8.0, 9.0)]
        (checked,), errors = self._check(metadata)
        assert errors == []
