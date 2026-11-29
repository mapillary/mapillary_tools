# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

import argparse
import inspect
from pathlib import Path

from .. import constants
from ..sample_video import sample_video
from .process import bold_text


class Command:
    name = "sample_video"
    help = "sample video into images"

    def add_basic_arguments(self, parser: argparse.ArgumentParser):
        group = parser.add_argument_group(bold_text("VIDEO PROCESS OPTIONS"))
        group.add_argument(
            "--video_sample_distance",
            help="The minimal distance interval, in meters, for sampling video frames. [default: %(default)s]",
            default=constants.VIDEO_SAMPLE_DISTANCE,
            type=float,
            required=False,
        )
        group.add_argument(
            "--video_sample_interval",
            help="[DEPRECATED since v0.10.0] Time interval, in seconds, for sampling video frames. Since v0.10.0 you must disable distance-sampling with --video_sample_distance=-1 in order to apply this option. [default: %(default)s]",
            default=constants.VIDEO_SAMPLE_INTERVAL,
            type=float,
            required=False,
        )
        group.add_argument(
            "--video_duration_ratio",
            help="Seconds of real time per second of video, for videos without a GPS clock of their own to tell, such as 60 for a timelapse that took a frame every 2 seconds and plays at 30 frames per second. A timelapse needs it to be synced to a GPX track. The GPS clock of a video, if it has one, wins. [default: %(default)s]",
            type=float,
            default=constants.VIDEO_DURATION_RATIO,
            required=False,
        )
        group.add_argument(
            "--video_start_time",
            help="Video start time specified in YYYY_MM_DD_HH_MM_SS_sss in UTC. For example 2020_12_28_12_36_36_508 represents 2020-12-28T12:36:36.508Z.",
            default=None,
            required=False,
        )
        group.add_argument(
            "--skip_subfolders",
            help="Skip all subfolders and import only the images in the given directory path.",
            action="store_true",
            default=False,
            required=False,
        )
        group.add_argument(
            "--rerun",
            help="Re-sample all videos. Note it will REMOVE all the existing video sample directories.",
            action="store_true",
            default=False,
            required=False,
        )
        group.add_argument(
            "--skip_sample_errors",
            help="Skip the videos that fail to sample. Otherwise the command fails after sampling the other videos.",
            action="store_true",
            default=False,
            required=False,
        )
        group.add_argument(
            "--source_frame_names",
            help=(
                "Rename distance-sampled JPEGs from sequential 000001, 000002, … "
                "to 0-based source frame numbers (…_000000.jpg, …_033717.jpg) "
                "after extraction. Gaps in the numbers are skipped video time. "
                "Mapillary only needs unique names. Interval sampling stays "
                "sequential. Off unless set, so an external tool can line the "
                "images up with the video. [default: %(default)s]"
            ),
            action="store_true",
            default=constants.SOURCE_FRAME_NAMES,
            required=False,
        )

    def run(self, vars_args: dict):
        video_import_path: Path = vars_args["video_import_path"]
        import_path = vars_args["import_path"]
        if import_path is None:
            if video_import_path.is_dir():
                import_path = video_import_path.joinpath(
                    constants.SAMPLED_VIDEO_FRAMES_FILENAME
                )
            else:
                import_path = video_import_path.resolve().parent.joinpath(
                    constants.SAMPLED_VIDEO_FRAMES_FILENAME
                )
            vars_args["import_path"] = import_path

        sample_video(
            **(
                {
                    k: v
                    for k, v in vars_args.items()
                    if k in inspect.getfullargspec(sample_video).args
                }
            )
        )
