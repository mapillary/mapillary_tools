# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

from __future__ import annotations

import datetime
import re
import subprocess
from pathlib import Path

import py.path
import pytest
from mapillary_tools import ffmpeg

from ..integration.fixtures import pytest_skip_if_not_ffmpeg_installed, setup_data


def test_ffmpeg_run_ok():
    pytest_skip_if_not_ffmpeg_installed()

    ff = ffmpeg.FFMPEG()
    ff.run_ffmpeg_non_interactive(["-version"])


@pytest.mark.xfail(
    reason="ffmpeg run_ffmpeg_non_interactive should raise FFmpegCalledProcessError",
    raises=ffmpeg.FFmpegCalledProcessError,
)
def test_ffmpeg_run_raise():
    pytest_skip_if_not_ffmpeg_installed()

    ff = ffmpeg.FFMPEG()
    ff.run_ffmpeg_non_interactive(["foo"])


def test_ffmpeg_extract_frames_ok(setup_data: py.path.local):
    pytest_skip_if_not_ffmpeg_installed()

    ff = ffmpeg.FFMPEG()

    video_path = Path(setup_data.join("videos/sample-5s.mp4"))

    sample_dir = Path(setup_data.join("videos/samples"))
    sample_dir.mkdir()

    ff.extract_frames_by_interval(video_path, sample_dir, sample_interval=1)

    results = list(ff.sort_selected_samples(sample_dir, video_path))
    assert len(results) == 6
    for idx, (file_idx, frame_paths) in enumerate(results):
        assert idx + 1 == file_idx
        assert 1 == len(frame_paths)
        assert frame_paths[0] is not None
        assert frame_paths[0].exists()

    results = list(ff.sort_selected_samples(sample_dir, video_path, ["0"]))
    assert len(results) == 6
    for idx, (file_idx, frame_paths) in enumerate(results):
        assert idx + 1 == file_idx
        assert 1 == len(frame_paths)
        assert frame_paths[0] is None


def test_ffmpeg_extract_frames_with_specifier_ok(setup_data: py.path.local):
    pytest_skip_if_not_ffmpeg_installed()

    ff = ffmpeg.FFMPEG()

    video_path = Path(setup_data.join("videos/sample-5s.mp4"))

    sample_dir = Path(setup_data.join("videos/samples"))
    sample_dir.mkdir()

    ff.extract_frames_by_interval(
        video_path,
        sample_dir,
        sample_interval=1,
        stream_specifier=0,
    )

    results = list(ff.sort_selected_samples(sample_dir, video_path, [0]))
    assert len(results) == 6
    for idx, (file_idx, frame_paths) in enumerate(results):
        assert idx + 1 == file_idx
        assert 1 == len(frame_paths)
        assert frame_paths[0] is not None
        assert frame_paths[0].exists()

    results = list(ff.sort_selected_samples(sample_dir, video_path, [1]))
    assert len(results) == 6
    for idx, (file_idx, frame_paths) in enumerate(results):
        assert idx + 1 == file_idx
        assert 1 == len(frame_paths)
        assert frame_paths[0] is None


def test_ffmpeg_extract_specified_frames_ok(setup_data: py.path.local):
    pytest_skip_if_not_ffmpeg_installed()

    ff = ffmpeg.FFMPEG()

    video_path = Path(setup_data.join("videos/sample-5s.mp4"))

    sample_dir = Path(setup_data.join("videos/samples"))
    sample_dir.mkdir()

    ff.extract_specified_frames(video_path, sample_dir, frame_indices={2, 9})

    results = list(ff.sort_selected_samples(sample_dir, video_path))
    assert len(results) == 2

    for idx, (file_idx, frame_paths) in enumerate(results):
        assert idx + 1 == file_idx
        assert frame_paths[0] is not None
        assert frame_paths[0].exists()


def test_ffmpeg_extract_specified_frames_empty_ok(setup_data: py.path.local):
    pytest_skip_if_not_ffmpeg_installed()

    ff = ffmpeg.FFMPEG()

    video_path = Path(setup_data.join("videos/sample-5s.mp4"))

    sample_dir = Path(setup_data.join("videos/samples"))
    sample_dir.mkdir()

    ff.extract_specified_frames(video_path, sample_dir, frame_indices=set())

    results = list(ff.sort_selected_samples(sample_dir, video_path))
    assert len(results) == 0


_EQ = re.compile(r"eq\(n\\,(\d+)\)")
_IF_LT = re.compile(r"if\(lt\(n\\,(\d+)\)\\,")


def _selects(expression: str, n: int) -> bool:
    """
    Evaluate an expression of generate_binary_search for frame number n, as
    the select filter does: true when it is nonzero
    """

    def parse(pos: int) -> tuple[bool, int]:
        if expression.startswith("0", pos):
            return False, pos + 1
        eq = _EQ.match(expression, pos)
        if eq is not None:
            return n == int(eq.group(1)), eq.end()
        if_lt = _IF_LT.match(expression, pos)
        assert if_lt is not None, f"Unexpected expression at {pos}: {expression}"
        then_value, pos = parse(if_lt.end())
        assert expression.startswith("\\,", pos)
        else_value, pos = parse(pos + 2)
        assert expression.startswith(")", pos)
        return (then_value if n < int(if_lt.group(1)) else else_value), pos + 1

    value, end = parse(0)
    assert end == len(expression), f"Trailing characters in {expression}"
    return value


@pytest.mark.parametrize(
    "frame_indices, expected",
    [
        ([3, 1], [1, 3]),
        ([10, 2, 7], [2, 7, 10]),
        ([5, 5, 5, 9], [5, 9]),
        ([144, 0, 89, 2, 89, 0], [0, 2, 89, 144]),
        (range(9, 0, -3), [3, 6, 9]),
        ([*range(150, 0, -7), *range(3, 150, 7)], list(range(3, 151, 7))),
    ],
)
def test_generate_binary_search_takes_frames_in_any_order_and_repeated(
    frame_indices, expected: list[int]
):
    expression = ffmpeg.FFMPEG.generate_binary_search(frame_indices)
    assert [n for n in range(200) if _selects(expression, n)] == expected
    assert expression == ffmpeg.FFMPEG.generate_binary_search(expected)


def test_probe_format_and_streams_ok(setup_data: py.path.local):
    pytest_skip_if_not_ffmpeg_installed()

    video_path = Path(setup_data.join("videos/sample-5s.mp4"))

    ff = ffmpeg.FFMPEG()
    probe_output = ff.probe_format_and_streams(video_path)
    probe = ffmpeg.Probe(probe_output)

    creation_time = probe.probe_video_creation_time()
    assert creation_time is None
    max_stream = probe.probe_video_with_max_resolution()
    assert max_stream is not None
    assert max_stream["index"] == 0
    assert max_stream["codec_type"] == "video"


def test_probe_format_and_streams_gopro_ok(setup_data: py.path.local):
    pytest_skip_if_not_ffmpeg_installed()

    video_path = Path(setup_data.join("gopro_data/hero8.mp4"))

    ff = ffmpeg.FFMPEG()
    probe_output = ff.probe_format_and_streams(video_path)
    probe = ffmpeg.Probe(probe_output)

    creation_time = probe.probe_video_creation_time()
    assert creation_time is not None
    assert datetime.datetime.isoformat(creation_time) == "2019-11-18T15:41:25+00:00"
    max_stream = probe.probe_video_with_max_resolution()
    assert max_stream is not None
    assert max_stream["index"] == 0
    assert max_stream["codec_type"] == "video"


def test_ffmpeg_not_exists():
    pytest_skip_if_not_ffmpeg_installed()

    ff = ffmpeg.FFMPEG()
    try:
        ff.extract_frames_by_interval(
            Path("not_exist_a"), Path("not_exist_b"), sample_interval=2
        )
    except ffmpeg.FFmpegCalledProcessError as ex:
        assert "STDERR:" not in str(ex)
    else:
        assert False, "FFmpegCalledProcessError not raised"

    ff = ffmpeg.FFMPEG(stderr=subprocess.PIPE)
    try:
        ff.extract_frames_by_interval(
            Path("not_exist_a"), Path("not_exist_b"), sample_interval=2
        )
    except ffmpeg.FFmpegCalledProcessError as ex:
        assert "STDERR:" in str(ex)
    else:
        assert False, "FFmpegCalledProcessError not raised"


def test_ffprobe_not_exists():
    pytest_skip_if_not_ffmpeg_installed()

    ff = ffmpeg.FFMPEG()
    try:
        x = ff.probe_format_and_streams(Path("not_exist_a"))
    except ffmpeg.FFmpegCalledProcessError as ex:
        # exc from linux
        assert "STDERR:" not in str(ex)
    except RuntimeError as ex:
        # exc from macos
        assert "Empty JSON ffprobe output with STDERR: None" == str(ex)
    else:
        assert False, "RuntimeError not raised"

    ff = ffmpeg.FFMPEG(stderr=subprocess.PIPE)
    try:
        x = ff.probe_format_and_streams(Path("not_exist_a"))
    except ffmpeg.FFmpegCalledProcessError as ex:
        # exc from linux
        assert "STDERR:" in str(ex)
    except RuntimeError as ex:
        # exc from macos
        assert (
            "Empty JSON ffprobe output with STDERR: b'not_exist_a: No such file or directory"
            in str(ex)
        )
    else:
        assert False, "RuntimeError not raised"


def _probe_with_video_stream(creation_time, duration) -> ffmpeg.Probe:
    return ffmpeg.Probe(
        {
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "codec_tag_string": "avc1",
                    "width": 2880,
                    "height": 1620,
                    "coded_width": 2880,
                    "coded_height": 1620,
                    "duration": duration,
                    "tags": {
                        "creation_time": creation_time,
                        "language": "und",
                        "handler_name": "Core Media Video",
                        "vendor_id": "[0][0][0][0]",
                        "encoder": "H.264",
                    },
                }
            ]
        }
    )


def test_probe():
    def test_creation_time(expected, probe_creation_time, probe_duration):
        probe = _probe_with_video_stream(probe_creation_time, probe_duration)
        assert expected == probe.probe_video_creation_time()
        assert float(probe_duration) == probe.probe_video_duration()

    # Whether the creation time marks the start or the end of the recording is
    # up to the caller, so the duration is not subtracted from it here
    test_creation_time(
        datetime.datetime(2023, 3, 7, 1, 35, 34, 123456, tzinfo=datetime.timezone.utc),
        "2023-03-07T01:35:34.123456Z",
        "4.933333",
    )
    test_creation_time(
        datetime.datetime(2023, 3, 7, 1, 35, 34, tzinfo=datetime.timezone.utc),
        "2023-03-07T01:35:34.000000Z",
        "4.933333",
    )
    test_creation_time(
        datetime.datetime(2023, 3, 7, 1, 35, 34),
        "2023-03-07 01:35:34",
        "4.933333",
    )


def test_probe_malformed_metadata():
    # Treated as missing rather than raised, so that sampling can fall back
    probe = _probe_with_video_stream("not a time", "N/A")
    assert probe.probe_video_creation_time() is None
    assert probe.probe_video_duration() is None

    for duration in ["nan", "inf", "-1"]:
        probe = _probe_with_video_stream("2023-03-07T01:35:34.000000Z", duration)
        assert probe.probe_video_duration() is None


def test_probe_falls_back_to_other_streams():
    probe = ffmpeg.Probe(
        {
            "streams": [
                {"index": 0, "codec_type": "video", "width": 1920, "height": 1080},
                {
                    "index": 1,
                    "codec_type": "audio",
                    "duration": "5.0",
                    "tags": {"creation_time": "2023-03-07T01:35:34.000000Z"},
                },
            ]
        }
    )
    assert probe.probe_video_creation_time() == datetime.datetime(
        2023, 3, 7, 1, 35, 34, tzinfo=datetime.timezone.utc
    )
    assert probe.probe_video_duration() == 5.0


def test_probe_format_tag():
    probe = ffmpeg.Probe(
        {"streams": [], "format": {"tags": {"make": "RICOH", "model": "RICOH THETA X"}}}
    )
    assert probe.probe_format_tag("make") == "RICOH"
    assert probe.probe_format_tag("model") == "RICOH THETA X"
    assert probe.probe_format_tag("firmware") is None
    assert ffmpeg.Probe({"streams": []}).probe_format_tag("make") is None


def _ffmpeg_with_version(version):
    ff = ffmpeg.FFMPEG()
    ff._version_probed = True
    ff._version = version
    return ff


def test_parse_ffmpeg_version():
    """Distro and build suffixes must not defeat the version match."""
    parse = ffmpeg._FFMPEG_VERSION_RE.match

    for line, expected in [
        ("ffmpeg version 9.0.1 Copyright (c) 2000-2026", (9, 0)),
        ("ffmpeg version 8.1.2 Copyright (c) 2000-2026", (8, 1)),
        ("ffmpeg version n7.1.5 Copyright (c) 2000-2025", (7, 1)),
        ("ffmpeg version 7.0.2-static https://johnvansickle.com/ffmpeg/", (7, 0)),
        ("ffmpeg version 6.1.1-3ubuntu5 Copyright (c) 2000-2023", (6, 1)),
    ]:
        matched = parse(line)
        assert matched is not None, line
        assert (int(matched.group(1)), int(matched.group(2))) == expected, line

    # Git and nightly builds do not report a release version
    assert parse("ffmpeg version N-121246-gd52c8dbc9d Copyright (c) 2000-2026") is None


def test_ffmpeg_version_is_probed_once():
    pytest_skip_if_not_ffmpeg_installed()

    ff = ffmpeg.FFMPEG()
    assert ff.get_version() == ff.get_version()
    assert ff._version_probed

    # An unreadable binary must not be mistaken for an old one
    with pytest.raises(ffmpeg.FFmpegNotFoundError):
        ffmpeg.FFMPEG(ffmpeg_path="not_exist_ffmpeg_binary").get_version()


def test_option_spelling_by_ffmpeg_version():
    """ffmpeg 9.0 dropped -filter_script, ffmpeg < 7.1 never had -/filter."""
    legacy_filter = ["-filter_script:v", "/tmp/f.txt"]
    modern_filter = ["-/filter:v", "/tmp/f.txt"]

    for version, expected in [
        ((6, 1), legacy_filter),
        ((7, 0), legacy_filter),
        ((7, 1), modern_filter),
        ((9, 0), modern_filter),
        # Unversioned git builds track master, so assume the modern spelling
        (None, modern_filter),
    ]:
        ff = _ffmpeg_with_version(version)
        assert ff._read_filter_from_file_args("/tmp/f.txt") == expected, version

    for version, expected in [
        ((5, 0), ["-vsync", "0"]),
        ((5, 1), ["-fps_mode", "passthrough"]),
        ((9, 0), ["-fps_mode", "passthrough"]),
        (None, ["-fps_mode", "passthrough"]),
    ]:
        ff = _ffmpeg_with_version(version)
        assert ff._passthrough_fps_args() == expected, version


def test_ffmpeg_extract_specified_frames_legacy_options_ok(setup_data: py.path.local):
    """The pre-7.1 spelling must still extract the same frames.

    ffmpeg 7.1 through 8.x accept both spellings, so on those binaries this
    pins the legacy branch; elsewhere it is skipped.
    """
    pytest_skip_if_not_ffmpeg_installed()

    if not (7, 1) <= (ffmpeg.FFMPEG().get_version() or (0, 0)) < (9, 0):
        pytest.skip("ffmpeg does not accept both the legacy and modern spellings")

    video_path = Path(setup_data.join("videos/sample-5s.mp4"))
    digests = []

    for version in [(7, 0), (7, 1)]:
        sample_dir = Path(setup_data.join(f"videos/samples_{version[0]}_{version[1]}"))
        sample_dir.mkdir()

        ff = _ffmpeg_with_version(version)
        ff.extract_specified_frames(video_path, sample_dir, frame_indices={2, 9})

        results = list(ff.sort_selected_samples(sample_dir, video_path))
        assert len(results) == 2, version
        digests.append(
            [p.read_bytes() for _, paths in results for p in paths if p is not None]
        )

    # Both spellings must select the same frames byte for byte
    assert digests[0] == digests[1]


@pytest.mark.parametrize(
    "sar, size",
    [
        # Pixels wider than tall widen the frames to the displayed width
        ("4/3", (320, 180)),
        # Pixels taller than wide heighten them to the displayed height
        ("3/4", (240, 240)),
        # Square pixels leave them as they are
        ("1/1", (240, 180)),
    ],
)
def test_ffmpeg_extract_frames_with_square_pixels(
    setup_data: py.path.local, sar: str, size: tuple[int, int]
):
    """Frames of an anamorphic video are written at its displayed aspect ratio."""
    pytest_skip_if_not_ffmpeg_installed()

    ff = ffmpeg.FFMPEG()

    video_path = Path(setup_data.join("videos/anamorphic.mp4"))
    ff.run_ffmpeg_non_interactive(
        [
            *["-hide_banner", "-loglevel", "error"],
            *["-i", str(setup_data.join("videos/sample-5s.mp4"))],
            "-an",
            *["-vf", f"scale=240:180,setsar={sar}"],
            *["-c:v", "mpeg4"],
            str(video_path),
        ]
    )
    video_stream = ffmpeg.Probe(
        ff.probe_format_and_streams(video_path)
    ).probe_video_with_max_resolution()
    assert video_stream is not None
    sample_aspect_ratio = video_stream["sample_aspect_ratio"]
    assert sample_aspect_ratio == sar.replace("/", ":")

    by_interval = Path(setup_data.join("videos/by_interval"))
    by_interval.mkdir()
    ff.extract_frames_by_interval(
        video_path,
        by_interval,
        sample_interval=2,
        sample_aspect_ratio=sample_aspect_ratio,
    )

    by_index = Path(setup_data.join("videos/by_index"))
    by_index.mkdir()
    ff.extract_specified_frames(
        video_path,
        by_index,
        frame_indices={2, 9},
        sample_aspect_ratio=sample_aspect_ratio,
    )

    for sample_dir, count in [(by_interval, 3), (by_index, 2)]:
        results = list(ff.sort_selected_samples(sample_dir, video_path))
        assert len(results) == count
        for _, [frame_path] in results:
            assert frame_path is not None
            [frame] = ff.probe_format_and_streams(frame_path)["streams"]
            assert (frame["width"], frame["height"]) == size


@pytest.mark.parametrize("sample_aspect_ratio", [None, "1:1", "0:1", "N/A"])
def test_frames_of_square_or_unknown_pixels_are_not_scaled(
    monkeypatch, tmp_path: Path, sample_aspect_ratio: str | None
):
    """Frames with square pixels, or a pixel shape ffprobe cannot tell, are extracted as before."""
    ff = _ffmpeg_with_version((8, 0))
    filters: list[str] = []

    def capture(cmd: list[str]) -> None:
        if "-vf" in cmd:
            filters.append(cmd[cmd.index("-vf") + 1])
        else:
            filters.append(Path(cmd[cmd.index("-/filter:v") + 1]).read_text())

    monkeypatch.setattr(ff, "run_ffmpeg_non_interactive", capture)

    video_path = tmp_path / "video.mp4"
    ff.extract_frames_by_interval(
        video_path, tmp_path, 2, sample_aspect_ratio=sample_aspect_ratio
    )
    ff.extract_specified_frames(
        video_path, tmp_path, {2, 9}, sample_aspect_ratio=sample_aspect_ratio
    )

    assert filters == [
        "fps=1/2",
        f"select={ffmpeg.FFMPEG.generate_binary_search([2, 9])}",
    ]


def test_frames_of_non_square_pixels_are_scaled(monkeypatch, tmp_path: Path):
    ff = _ffmpeg_with_version((8, 0))
    filters: list[str] = []

    def capture(cmd: list[str]) -> None:
        if "-vf" in cmd:
            filters.append(cmd[cmd.index("-vf") + 1])
        else:
            filters.append(Path(cmd[cmd.index("-/filter:v") + 1]).read_text())

    monkeypatch.setattr(ff, "run_ffmpeg_non_interactive", capture)

    video_path = tmp_path / "video.mp4"
    ff.extract_frames_by_interval(video_path, tmp_path, 2, sample_aspect_ratio="4:3")
    ff.extract_specified_frames(video_path, tmp_path, {2, 9}, sample_aspect_ratio="4:3")

    scale = ",".join(ffmpeg.FFMPEG._scale_to_square_pixels("4:3"))
    assert scale.startswith("scale=")
    assert scale.endswith(",setsar=1")
    assert filters == [
        f"fps=1/2,{scale}",
        f"select={ffmpeg.FFMPEG.generate_binary_search([2, 9])},{scale}",
    ]


def test_jpegapp_sidecar_option_is_hex_of_length_prefixed_records(tmp_path: Path):
    from mapillary_tools.exif_write import pack_jpeg_app_record, write_jpeg_app_sidecar

    payload = b"\xff\xe1\x00\x08Exif\x00\x00"
    sidecar = tmp_path / "side.bin"
    write_jpeg_app_sidecar(sidecar, [payload])
    assert sidecar.read_bytes() == pack_jpeg_app_record(payload)

    ff = ffmpeg.FFMPEG()
    args, path = ff._jpeg_bsf_cli(sidecar)
    try:
        assert args == ["-/bsf:v", str(path)]
        assert path.read_text(encoding="ascii") == (
            "jpegapp=sidecar=" + sidecar.read_bytes().hex()
        )
    finally:
        path.unlink()


def test_extract_specified_frames_uses_jpegapp_sidecar(tmp_path: Path, monkeypatch):
    from mapillary_tools.exif_write import pack_jpeg_app_record

    ff = ffmpeg.FFMPEG()
    monkeypatch.setattr(ff, "has_jpegapp_bsf", lambda: True)
    monkeypatch.setattr(ff, "_supports", lambda _version: True)
    payload = b"\xff\xe1\x00\x04XXXX"
    seen: dict[str, str] = {}

    def capture(cmd: list[str]) -> None:
        option = cmd.index("-/bsf:v")
        seen["bsf"] = Path(cmd[option + 1]).read_text(encoding="ascii")

    monkeypatch.setattr(ff, "run_ffmpeg_non_interactive", capture)
    injected = ff.extract_specified_frames(
        tmp_path / "clip.mp4",
        tmp_path,
        {3},
        jpeg_app_payloads=[payload],
    )
    assert injected is True
    assert seen["bsf"] == "jpegapp=sidecar=" + pack_jpeg_app_record(payload).hex()


def test_extract_specified_frames_without_jpegapp_leaves_exif(
    tmp_path: Path, monkeypatch
):
    ff = ffmpeg.FFMPEG()
    monkeypatch.setattr(ff, "has_jpegapp_bsf", lambda: False)
    monkeypatch.setattr(ff, "_supports", lambda _version: True)
    seen: dict[str, list[str]] = {}

    def capture(cmd: list[str]) -> None:
        seen["cmd"] = cmd

    monkeypatch.setattr(ff, "run_ffmpeg_non_interactive", capture)
    injected = ff.extract_specified_frames(
        tmp_path / "clip.mp4",
        tmp_path,
        {3},
        jpeg_app_payloads=[b"\xff\xe1\x00\x04XXXX"],
    )
    assert injected is False
    assert "-/bsf:v" not in seen["cmd"]


def test_blank_exif_app1_segment():
    from mapillary_tools.exif_write import ExifEdit

    edit = ExifEdit.blank()
    edit.add_make("GoPro")
    segment = edit.app1_segment()
    assert segment[:2] == b"\xff\xe1"
    assert int.from_bytes(segment[2:4], "big") == len(segment) - 2
    assert segment[4:10] == b"Exif\x00\x00"
