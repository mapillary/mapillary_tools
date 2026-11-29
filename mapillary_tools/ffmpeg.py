# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

# pyre-ignore-all-errors[5, 24]
from __future__ import annotations

import datetime
import json
import logging
import math
import os
import re
import subprocess
import sys
import tempfile
import typing as T
from pathlib import Path

LOG = logging.getLogger(__name__)
_MAX_STDERR_LENGTH = 2048


def _unlink_quiet(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink()
    except FileNotFoundError:
        pass


# ffmpeg keeps deprecated CLI options around for a few releases and then drops
# them, so the spelling we can use depends on the binary we find at runtime.

# "-/opt", which reads an option value from a file, was added in ffmpeg 7.1.
# The same release deprecated -filter_script, and ffmpeg 9.0 removed it.
_READ_OPTION_FROM_FILE_MIN_VERSION = (7, 1)

# -fps_mode was added in ffmpeg 5.1, deprecating -vsync.
_FPS_MODE_MIN_VERSION = (5, 1)

# Matches "ffmpeg version 7.1.5", "ffmpeg version n7.1.5" and
# "ffmpeg version 6.1.1-3ubuntu5". Git and nightly builds report things like
# "ffmpeg version N-121246-gd52c8dbc9d", which deliberately do not match.
_FFMPEG_VERSION_RE = re.compile(r"^ffmpeg version n?(\d+)\.(\d+)")


class StreamTag(T.TypedDict):
    creation_time: str
    language: str


class Stream(T.TypedDict):
    codec_name: str
    codec_tag_string: str
    codec_type: str
    duration: str
    height: int
    index: int
    tags: StreamTag
    width: int
    r_frame_rate: str
    avg_frame_rate: str
    nb_frames: str
    sample_aspect_ratio: str


class Format(T.TypedDict, total=False):
    tags: dict[str, str]


class ProbeOutput(T.TypedDict, total=False):
    streams: list[Stream]
    format: Format


class FFmpegNotFoundError(Exception):
    pass


def _truncate_begin(s: str) -> str:
    if _MAX_STDERR_LENGTH < len(s):
        return "..." + s[-_MAX_STDERR_LENGTH:]
    else:
        return s


def _truncate_end(s: str) -> str:
    if _MAX_STDERR_LENGTH < len(s):
        return s[:_MAX_STDERR_LENGTH] + "..."
    else:
        return s


class FFmpegCalledProcessError(Exception):
    def __init__(self, ex: subprocess.CalledProcessError):
        self.inner_ex = ex

    def __str__(self) -> str:
        msg = str(self.inner_ex)
        if self.inner_ex.stderr is not None:
            try:
                stderr = self.inner_ex.stderr.decode("utf-8")
            except UnicodeDecodeError:
                stderr = str(self.inner_ex.stderr)
            msg += f"\nSTDERR: {_truncate_begin(stderr)}"
        return msg


class FFMPEG:
    FRAME_EXT = ".jpg"

    def __init__(
        self,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        stderr: int | None = None,
    ) -> None:
        """
        Initialize FFMPEG wrapper with paths to ffmpeg and ffprobe binaries.

        Args:
            ffmpeg_path: Path to ffmpeg binary executable
            ffprobe_path: Path to ffprobe binary executable
            stderr: Parameter passed to subprocess.run to control stderr capture.
                   Use subprocess.PIPE to capture stderr, None to inherit from parent
        """
        self.ffmpeg_path = ffmpeg_path
        self.ffprobe_path = ffprobe_path
        self.stderr = stderr
        self._version: tuple[int, int] | None = None
        self._version_probed = False
        self._has_jpegapp: bool | None = None

    def get_version(self) -> tuple[int, int] | None:
        """
        Return the (major, minor) version of the ffmpeg binary, or None if it
        can not be determined (git and nightly builds do not report one).

        The result is cached, so ffmpeg is only asked once per instance.
        """
        if not self._version_probed:
            self._version_probed = True
            self._version = self._probe_version()
        return self._version

    def _probe_version(self) -> tuple[int, int] | None:
        try:
            completed = subprocess.run(
                [self.ffmpeg_path, "-version"],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            raise FFmpegNotFoundError(
                f'The ffmpeg command "{self.ffmpeg_path}" not found'
            )
        except subprocess.CalledProcessError:
            LOG.warning("Failed to read the ffmpeg version from %s", self.ffmpeg_path)
            return None

        first_line = completed.stdout.decode("utf-8", errors="replace").splitlines()
        matched = _FFMPEG_VERSION_RE.match(first_line[0]) if first_line else None
        if matched is None:
            LOG.debug("Unable to parse the ffmpeg version from %s", self.ffmpeg_path)
            return None

        return (int(matched.group(1)), int(matched.group(2)))

    def _supports(self, min_version: tuple[int, int]) -> bool:
        """
        Whether the ffmpeg binary is new enough for a given option spelling.

        Builds that do not report a version are assumed to be new, because in
        practice they are git or nightly builds tracking master.
        """
        version = self.get_version()
        if version is None:
            return True
        return version >= min_version

    def probe_format_and_streams(self, video_path: Path) -> ProbeOutput:
        """
        Probe video file to extract format and stream information using ffprobe.

        Args:
            video_path: Path to the video file to probe

        Returns:
            Dictionary containing streams and format information from ffprobe

        Raises:
            FFmpegNotFoundError: If ffprobe binary is not found
            FFmpegCalledProcessError: If ffprobe command fails
            RuntimeError: If output cannot be decoded or parsed as JSON
        """
        cmd: list[str] = [
            "-hide_banner",
            "-show_format",
            "-show_streams",
            str(video_path),
        ]
        return T.cast(ProbeOutput, self._run_ffprobe_json(cmd))

    def extract_frames_by_interval(
        self,
        video_path: Path,
        sample_dir: Path,
        sample_interval: float,
        stream_specifier: int | str = "v",
        sample_aspect_ratio: str | None = None,
    ) -> None:
        """
        Extract frames from video at regular time intervals using fps filter.

        Args:
            video_path: Path to input video file
            sample_dir: Directory where extracted frame images will be saved
            sample_interval: Time interval between extracted frames in seconds
            stream_specifier: Stream specifier to target specific stream(s).
                              Can be an integer (stream index) or "v" (all video streams)
                              See https://ffmpeg.org/ffmpeg.html#Stream-specifiers-1
            sample_aspect_ratio: The sample aspect ratio of the stream, as ffprobe
                                 reports it (e.g. "4:3"). See _scale_to_square_pixels

        Raises:
            FFmpegNotFoundError: If ffmpeg binary is not found
            FFmpegCalledProcessError: If ffmpeg command fails
        """
        self._validate_stream_specifier(stream_specifier)

        sample_prefix = sample_dir.joinpath(video_path.stem)
        stream_selector = ["-map", f"0:{stream_specifier}"]
        output_template = f"{sample_prefix}_{stream_specifier}_%06d{self.FRAME_EXT}"

        cmd: list[str] = [
            # Global options should be specified first
            *["-hide_banner"],
            # Input 0
            *["-i", str(video_path)],
            # Select stream
            *stream_selector,
            # Filter videos
            *[
                "-vf",
                ",".join(
                    [
                        f"fps=1/{sample_interval}",
                        *self._scale_to_square_pixels(sample_aspect_ratio),
                    ]
                ),
            ],
            # Video quality level (or the alias -q:v)
            # -q:v=1 is the best quality but larger image sizes
            # see https://stackoverflow.com/a/10234065
            # *["-qscale:v", "1", "-qmin", "1"],
            *["-qscale:v", "2"],
            # Output
            output_template,
        ]

        self.run_ffmpeg_non_interactive(cmd)

    @classmethod
    def generate_binary_search(cls, frame_indices: T.Iterable[int]) -> str:
        """
        Generate a binary search expression for ffmpeg select filter.

        Creates an optimized filter expression that uses binary search logic
        to efficiently select specific frame numbers from a video stream.

        Args:
            frame_indices: Frame numbers to select, in any order and with any repeated

        Returns:
            FFmpeg filter expression string using binary search logic

        Examples:
            >>> FFMPEG.generate_binary_search([])
            '0'
            >>> FFMPEG.generate_binary_search([1])
            'eq(n\\\\,1)'
            >>> FFMPEG.generate_binary_search([1, 2])
            'if(lt(n\\\\,2)\\\\,eq(n\\\\,1)\\\\,eq(n\\\\,2))'
            >>> FFMPEG.generate_binary_search([1, 2, 3])
            'if(lt(n\\\\,2)\\\\,eq(n\\\\,1)\\\\,if(lt(n\\\\,3)\\\\,eq(n\\\\,2)\\\\,eq(n\\\\,3)))'
            >>> FFMPEG.generate_binary_search([3, 1, 2, 1])
            'if(lt(n\\\\,2)\\\\,eq(n\\\\,1)\\\\,if(lt(n\\\\,3)\\\\,eq(n\\\\,2)\\\\,eq(n\\\\,3)))'
        """
        return cls._binary_search(sorted(set(frame_indices)))

    @classmethod
    def _binary_search(cls, sorted_frame_indices: list[int]) -> str:
        """
        The binary search over frame numbers that must be sorted and distinct:
        it misses any frame that is out of order
        """

        length = len(sorted_frame_indices)

        if length == 0:
            return "0"

        if length == 1:
            return f"eq(n\\,{sorted_frame_indices[0]})"

        middle_idx = length // 2
        left = cls._binary_search(sorted_frame_indices[:middle_idx])
        right = cls._binary_search(sorted_frame_indices[middle_idx:])

        return f"if(lt(n\\,{sorted_frame_indices[middle_idx]})\\,{left}\\,{right})"

    def extract_specified_frames(
        self,
        video_path: Path,
        sample_dir: Path,
        frame_indices: set[int],
        stream_specifier: int | str = "v",
        sample_aspect_ratio: str | None = None,
        jpeg_app_payloads: list[bytes] | None = None,
    ) -> bool:
        """
        Extract specific frames from video by frame number using select filter.

        Uses a binary search filter expression to efficiently select only the
        specified frame numbers from the video stream.

        Args:
            video_path: Path to input video file
            sample_dir: Directory where extracted frame images will be saved
            frame_indices: Set of specific frame numbers to extract (0-based)
            stream_specifier: Stream specifier to target specific stream(s).
                              Can be an integer (stream index) or "v" (all video streams)
                              See https://ffmpeg.org/ffmpeg.html#Stream-specifiers-1
            sample_aspect_ratio: The sample aspect ratio of the stream, as ffprobe
                                 reports it (e.g. "4:3"). See _scale_to_square_pixels
            jpeg_app_payloads: Optional JPEG APP segments, one per selected frame
                               in sorted-index order. Inserted with jpegapp when
                               that bitstream filter is available.

        Returns:
            True when jpegapp inserted the segments. False leaves EXIF to the caller.

        Raises:
            FFmpegNotFoundError: If ffmpeg binary is not found
            FFmpegCalledProcessError: If ffmpeg command fails

        Note:
            Frame indices are 0-based but ffmpeg output files are numbered starting from 1.
            Creates temporary filter script file on Windows to avoid command line length limits.
        """

        self._validate_stream_specifier(stream_specifier)

        if not frame_indices:
            return False

        sample_prefix = sample_dir.joinpath(video_path.stem)
        stream_selector = ["-map", f"0:{stream_specifier}"]
        output_template = f"{sample_prefix}_{stream_specifier}_%06d{self.FRAME_EXT}"

        eqs = self.generate_binary_search(frame_indices)

        injected = False
        sidecar_path: Path | None = None
        bsf_path: Path | None = None
        bsf_args: list[str] = []
        if jpeg_app_payloads:
            if len(jpeg_app_payloads) != len(frame_indices):
                raise RuntimeError(
                    f"jpeg APP sidecar has {len(jpeg_app_payloads)} records "
                    f"but {len(frame_indices)} frames"
                )
            if self.has_jpegapp_bsf() and self._supports(
                _READ_OPTION_FROM_FILE_MIN_VERSION
            ):
                sidecar_path = self._write_jpeg_app_sidecar_temp(jpeg_app_payloads)
                try:
                    bsf_args, bsf_path = self._jpeg_bsf_cli(sidecar_path)
                except Exception:
                    _unlink_quiet(sidecar_path)
                    raise
                injected = True

        # https://github.com/mapillary/mapillary_tools/issues/503
        if sys.platform in ["win32"]:
            delete = False
        else:
            delete = True

        try:
            # The select filter could be large and
            # the maximum command line length for the CreateProcess function is 32767 characters
            # https://devblogs.microsoft.com/oldnewthing/20031210-00/?p=41553
            with tempfile.NamedTemporaryFile(mode="w+", delete=delete) as select_file:
                try:
                    select_file.write(
                        ",".join(
                            [
                                f"select={eqs}",
                                *self._scale_to_square_pixels(sample_aspect_ratio),
                            ]
                        )
                    )
                    select_file.flush()
                    # If not close, error "The process cannot access the file because it is being used by another process"
                    if not delete:
                        select_file.close()
                    cmd: list[str] = [
                        # Global options should be specified first
                        *["-hide_banner"],
                        # Input 0
                        *["-i", str(video_path)],
                        # Select stream
                        *stream_selector,
                        # Filter videos
                        *[
                            *self._read_filter_from_file_args(select_file.name),
                            # Each frame is passed with its timestamp from the demuxer to the muxer
                            *self._passthrough_fps_args(),
                            # Set the number of video frames to output (this is an optimization to let ffmpeg stop early)
                            *["-frames:v", str(len(frame_indices))],
                        ],
                        # Video quality level (or the alias -q:v)
                        # see https://stackoverflow.com/a/10234065
                        *["-qscale:v", "2"],
                        # jpegapp reads jpegapp=sidecar=<hex> from this file. The
                        # hex of one ride does not fit on the Windows command line.
                        *bsf_args,
                        # output
                        output_template,
                    ]
                    self.run_ffmpeg_non_interactive(cmd)
                finally:
                    if not delete:
                        try:
                            os.remove(select_file.name)
                        except FileNotFoundError:
                            pass
            return injected
        finally:
            _unlink_quiet(sidecar_path)
            _unlink_quiet(bsf_path)

    def has_jpegapp_bsf(self) -> bool:
        """True when this ffmpeg provides jpegapp and its sidecar option."""
        if self._has_jpegapp is not None:
            return self._has_jpegapp
        try:
            completed = subprocess.run(
                [self.ffmpeg_path, "-hide_banner", "-h", "bsf=jpegapp"],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=20,
            )
            text = completed.stdout.decode("utf-8", "replace")
            ok = "Unknown bitstream filter" not in text and "sidecar" in text.lower()
        except (FileNotFoundError, subprocess.SubprocessError, OSError):
            ok = False
        self._has_jpegapp = ok
        if ok:
            LOG.debug("ffmpeg bitstream filter jpegapp is available")
        return ok

    def _write_jpeg_app_sidecar_temp(self, payloads: list[bytes]) -> Path:
        from .exif_write import write_jpeg_app_sidecar

        fd, name = tempfile.mkstemp(prefix="mly_jpegapp_", suffix=".bin")
        os.close(fd)
        path = Path(name)
        try:
            write_jpeg_app_sidecar(path, payloads)
        except Exception:
            _unlink_quiet(path)
            raise
        return path

    def _jpeg_bsf_cli(self, sidecar: Path) -> tuple[list[str], Path]:
        """Load ``jpegapp=sidecar=<hex>`` from a file via ``-/bsf:v``."""
        text = "jpegapp=sidecar=" + sidecar.read_bytes().hex()
        fd, name = tempfile.mkstemp(prefix="mly_jpegapp_bsf_", suffix=".txt")
        os.close(fd)
        path = Path(name)
        try:
            path.write_bytes(text.encode("ascii"))
        except Exception:
            _unlink_quiet(path)
            raise
        return ["-/bsf:v", str(path)], path

    @classmethod
    def sort_selected_samples(
        cls,
        sample_dir: Path,
        video_path: Path,
        selected_stream_specifiers: list[int | str] | None = None,
    ) -> list[tuple[int, list[Path | None]]]:
        """
        Group extracted frame samples by frame index across multiple streams.

        Groups frames so that the Nth group contains all frames from the selected
        streams at frame index N, allowing synchronized access to multi-stream frames.

        Args:
            sample_dir: Directory containing extracted frame files
            video_path: Original video file path (used to match frame filenames)
            selected_stream_specifiers: List of stream specifiers to include in output.
                                       Can contain integers (stream indices) or "v" (all video streams).
                                       If None, defaults to ["v"]

        Returns:
            List of tuples where each tuple contains:
            - frame_idx (int): The frame index
            - sample_paths (list[Path | None]): Paths to frame files from each selected stream,
              or None if no frame exists for that stream at this index

        Note:
            Output is sorted by frame index in ascending order.
        """
        if selected_stream_specifiers is None:
            selected_stream_specifiers = ["v"]

        for stream_specifier in selected_stream_specifiers:
            cls._validate_stream_specifier(stream_specifier)

        stream_samples: dict[int, list[tuple[str, Path]]] = {}
        for stream_specifier, frame_idx, sample_path in cls.iterate_samples(
            sample_dir, video_path
        ):
            stream_samples.setdefault(frame_idx, []).append(
                (str(stream_specifier), sample_path)
            )

        selected: list[tuple[int, list[Path | None]]] = []
        for frame_idx in sorted(stream_samples.keys()):
            indexed_by_specifier = {
                specifier: sample_path
                for specifier, sample_path in stream_samples[frame_idx]
            }
            selected_sample_paths = [
                indexed_by_specifier.get(str(specifier))
                for specifier in selected_stream_specifiers
            ]
            selected.append((frame_idx, selected_sample_paths))
        return selected

    @classmethod
    def iterate_samples(
        cls, sample_dir: Path, video_path: Path
    ) -> T.Generator[tuple[str, int, Path], None, None]:
        """
        Iterate over all extracted frame samples in a directory.

        Searches for frame files matching the expected naming pattern and yields
        information about each frame including stream specifier, frame index, and file path.

        Args:
            sample_dir: Directory containing extracted frame files
            video_path: Original video file path (used to match frame filenames)

        Yields:
            Tuple containing:
            - stream_specifier (str): Stream specifier (number or "v")
            - frame_idx (int): Frame index (0-based or 1-based depending on extraction method)
            - sample_path (Path): Path to the frame image file

        Note:
            Expected filename pattern: {video_stem}_{stream_specifier}_{frame_idx:06d}.jpg
            where stream_specifier can be a number or "v" for video streams.
        """
        sample_basename_pattern = re.compile(
            rf"""
            ^{re.escape(video_path.stem)}  # Match the video stem
            _(?P<stream_specifier>\d+|v)   # Stream specifier can be a number or "v"
            _(?P<frame_idx>\d+)$           # Frame index, can be 0-padded
            """,
            re.X,
        )
        for sample_path in sample_dir.iterdir():
            result = cls._extract_stream_frame_idx(
                sample_path.name, sample_basename_pattern
            )
            if result is not None:
                stream_specifier, frame_idx = result
                yield (stream_specifier, frame_idx, sample_path)

    @classmethod
    def _scale_to_square_pixels(cls, sample_aspect_ratio: str | None) -> list[str]:
        """
        The filters that scale the frames of a stream with non-square pixels
        to square ones, so that they are written at the aspect ratio the
        video is displayed at. A JPEG keeps only a density hint for the
        pixel shape, which most viewers ignore. The frames are stretched
        along one side, never shrunk along the other, so no detail is lost.

        Frames of a stream with square pixels, or whose pixel shape is
        unknown ("0:1" or not reported), are written as they are decoded.

        Examples:
            >>> FFMPEG._scale_to_square_pixels("4:3")
            ['scale=w=if(gt(sar\\\\,1)\\\\,round(iw*sar/2)*2\\\\,iw):h=if(lt(sar\\\\,1)\\\\,round(ih/sar/2)*2\\\\,ih)', 'setsar=1']
            >>> FFMPEG._scale_to_square_pixels("1:1")
            []
            >>> FFMPEG._scale_to_square_pixels("0:1")
            []
            >>> FFMPEG._scale_to_square_pixels(None)
            []
        """
        if not sample_aspect_ratio:
            return []

        try:
            num, den = (int(x) for x in sample_aspect_ratio.split(":"))
        except ValueError:
            return []

        if num <= 0 or den <= 0 or num == den:
            return []

        # sar is that of the frames as decoded, which ffmpeg may have rotated
        # since the stream was probed. The stretched side is rounded to an
        # even size, as 4:2:0 chroma subsampling halves it
        return [
            "scale=w=if(gt(sar\\,1)\\,round(iw*sar/2)*2\\,iw)"
            ":h=if(lt(sar\\,1)\\,round(ih/sar/2)*2\\,ih)",
            "setsar=1",
        ]

    def _read_filter_from_file_args(self, filter_path: str) -> list[str]:
        """
        Arguments that apply a video filter graph read from a file.

        ffmpeg 9.0 removed -filter_script, so newer binaries get the -/opt
        syntax that replaced it in 7.1.
        """
        if self._supports(_READ_OPTION_FROM_FILE_MIN_VERSION):
            return ["-/filter:v", filter_path]
        return ["-filter_script:v", filter_path]

    def _passthrough_fps_args(self) -> list[str]:
        """
        Arguments that pass every frame through with its demuxer timestamp.

        -vsync has been deprecated since ffmpeg 5.1 in favour of -fps_mode.
        """
        if self._supports(_FPS_MODE_MIN_VERSION):
            return ["-fps_mode", "passthrough"]
        return ["-vsync", "0"]

    def run_ffmpeg_non_interactive(self, cmd: list[str]) -> None:
        """
        Execute ffmpeg command in non-interactive mode.

        Runs ffmpeg with the given command arguments, automatically adding
        the -nostdin flag to prevent interactive prompts.

        Args:
            cmd: List of command line arguments to pass to ffmpeg

        Raises:
            FFmpegNotFoundError: If ffmpeg binary is not found
            FFmpegCalledProcessError: If ffmpeg command fails
        """
        full_cmd: list[str] = [self.ffmpeg_path, "-nostdin", *cmd]
        LOG.info(f"Running ffmpeg: {' '.join(full_cmd)}")
        try:
            subprocess.run(full_cmd, check=True, stderr=self.stderr)
        except FileNotFoundError:
            raise FFmpegNotFoundError(
                f'The ffmpeg command "{self.ffmpeg_path}" not found'
            )
        except subprocess.CalledProcessError as ex:
            raise FFmpegCalledProcessError(ex) from ex

    @classmethod
    def _extract_stream_frame_idx(
        cls, sample_basename: str, pattern: T.Pattern[str]
    ) -> tuple[str, int] | None:
        """
        Extract stream specifier and frame index from sample basename

        Returns:
            If returning None, it means the basename does not match the pattern

        Examples:
            * basename GX010001_v_000000.jpg will extract ("v", 0)
            * basename GX010001_1_000002.jpg will extract ("1", 2)
        """
        image_no_ext, ext = os.path.splitext(sample_basename)
        if ext.lower() != cls.FRAME_EXT.lower():
            return None

        match = pattern.match(image_no_ext)
        if not match:
            return None

        stream_specifier = match.group("stream_specifier")

        # Convert 0-padded numbers to int
        # e.g. 000000 -> 0
        # e.g. 000001 -> 1
        frame_idx_str = match.group("frame_idx")
        frame_idx_str = frame_idx_str.lstrip("0") or "0"

        try:
            frame_idx = int(frame_idx_str)
        except ValueError:
            return None

        return stream_specifier, frame_idx

    def _run_ffprobe_json(self, cmd: list[str]) -> dict:
        full_cmd: list[str] = [self.ffprobe_path, "-print_format", "json", *cmd]
        LOG.info(f"Extracting video information: {' '.join(full_cmd)}")
        try:
            completed = subprocess.run(
                full_cmd, check=True, stdout=subprocess.PIPE, stderr=self.stderr
            )
        except FileNotFoundError:
            raise FFmpegNotFoundError(
                f'The ffprobe command "{self.ffprobe_path}" not found'
            )
        except subprocess.CalledProcessError as ex:
            raise FFmpegCalledProcessError(ex) from ex

        try:
            stdout = completed.stdout.decode("utf-8")
        except UnicodeDecodeError:
            raise RuntimeError(
                f"Error decoding ffprobe output as unicode: {_truncate_end(str(completed.stdout))}"
            )

        try:
            output = json.loads(stdout)
        except json.JSONDecodeError:
            raise RuntimeError(
                f"Error JSON decoding ffprobe output: {_truncate_end(stdout)}"
            )

        # This check is for macOS:
        # ffprobe -hide_banner -print_format json not_exists
        # you will get exit code == 0 with the following stdout and stderr:
        # {
        # }
        # not_exists: No such file or directory
        if not output:
            raise RuntimeError(
                f"Empty JSON ffprobe output with STDERR: {_truncate_begin(str(completed.stderr))}"
            )

        return output

    @classmethod
    def _validate_stream_specifier(cls, stream_specifier: int | str) -> None:
        if isinstance(stream_specifier, str):
            if stream_specifier in ["v"]:
                pass
            else:
                try:
                    int(stream_specifier)
                except ValueError:
                    raise ValueError(f"Invalid stream specifier: {stream_specifier}")


class Probe:
    probe_output: ProbeOutput

    def __init__(self, probe_output: ProbeOutput) -> None:
        """
        Initialize Probe with ffprobe output data.

        Args:
            probe_output: Dictionary containing streams and format information from ffprobe
        """
        self.probe_output = probe_output

    def probe_video_creation_time(self) -> datetime.datetime | None:
        """
        Read the creation time the camera stamped into the stream metadata.

        Searches video streams first, then falls back to other stream types.
        Whether the creation time marks the start or the end of the recording
        depends on the camera (see sample_video._creation_time_to_start_time).

        Returns:
            Creation time as datetime object, or None if cannot be determined

        Note:
            Prioritizes video streams with highest resolution when multiple exist.
        """
        for stream in self._iterate_streams_by_priority():
            creation_time = self.extract_stream_creation_time(stream)
            if creation_time is not None:
                return creation_time

        return None

    def probe_video_duration(self) -> float | None:
        """
        Read the duration of the video in seconds from the stream metadata.

        Searches the streams in the same order as probe_video_creation_time.

        Returns:
            Duration in seconds, or None if cannot be determined
        """
        for stream in self._iterate_streams_by_priority():
            duration = self.extract_stream_duration(stream)
            if duration is not None:
                return duration

        return None

    def probe_format_tag(self, key: str) -> str | None:
        """
        Read a tag of the container, such as "make" or "model".

        Returns:
            The tag value, or None if the container does not have the tag
        """
        return self.probe_output.get("format", {}).get("tags", {}).get(key)

    def _iterate_streams_by_priority(self) -> T.Generator[Stream, None, None]:
        # Video streams by resolution, from the highest, then the other streams
        video_streams = self.probe_video_streams()
        video_streams.sort(
            key=lambda s: s.get("width", 0) * s.get("height", 0), reverse=True
        )
        yield from video_streams

        for stream in self.probe_output.get("streams", []):
            if stream.get("codec_type") != "video":
                yield stream

    def probe_video_streams(self) -> list[Stream]:
        """
        Extract all video streams from the probe output.

        Returns:
            List of video stream dictionaries containing metadata like codec,
            dimensions, frame rate, etc.
        """
        streams = self.probe_output.get("streams", [])
        return [stream for stream in streams if stream.get("codec_type") == "video"]

    def probe_video_with_max_resolution(self) -> Stream | None:
        """
        Find the video stream with the highest resolution.

        Sorts all video streams by width × height and returns the one with
        the largest resolution.

        Returns:
            Stream dictionary for the highest resolution video stream,
            or None if no video streams exist
        """
        video_streams = self.probe_video_streams()
        video_streams.sort(
            key=lambda s: s.get("width", 0) * s.get("height", 0), reverse=True
        )
        if not video_streams:
            return None
        return video_streams[0]

    @classmethod
    def extract_stream_creation_time(cls, stream: Stream) -> datetime.datetime | None:
        """
        Read the creation time of a specific stream.

        Args:
            stream: Stream dictionary containing metadata including tags

        Returns:
            Creation time as datetime object, or None if it is missing or malformed

        Note:
            Handles multiple datetime formats including ISO format and custom patterns.
        """
        creation_time_str = stream.get("tags", {}).get("creation_time")
        LOG.debug("Extracted video creation time: %s", creation_time_str)
        if creation_time_str is None:
            return None
        try:
            return datetime.datetime.fromisoformat(creation_time_str)
        except ValueError:
            pass
        try:
            return datetime.datetime.strptime(
                creation_time_str, "%Y-%m-%dT%H:%M:%S.%f%z"
            )
        except ValueError:
            LOG.warning("Ignoring malformed video creation time: %s", creation_time_str)
            return None

    @classmethod
    def extract_stream_duration(cls, stream: Stream) -> float | None:
        """
        Read the duration of a specific stream in seconds.

        Args:
            stream: Stream dictionary containing metadata

        Returns:
            Duration in seconds, or None if it is missing or malformed
        """
        duration_str = stream.get("duration")
        LOG.debug("Extracted video duration: %s", duration_str)
        if duration_str is None:
            return None
        try:
            duration = float(duration_str)
        except ValueError:
            return None
        if not math.isfinite(duration) or duration < 0:
            return None
        return duration
