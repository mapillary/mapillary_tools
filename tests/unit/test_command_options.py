# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

import argparse
import inspect

import pytest
from mapillary_tools.commands import (
    process,
    process_and_upload,
    video_process,
    video_process_and_upload,
)
from mapillary_tools.process_geotag_properties import process_geotag_properties


def _parser(command) -> argparse.ArgumentParser:
    # As the command line builds it
    parser = argparse.ArgumentParser(conflict_handler="resolve")
    command.Command().add_basic_arguments(parser)
    return parser


def _option_strings(command) -> set:
    return {
        option
        for action in _parser(command)._actions
        for option in action.option_strings
    }


def _use_file_time(command, *args: str) -> bool:
    """
    What process_geotag_properties gets for use_file_time_as_capture_time from
    the command line
    """
    # The import paths are added by __main__
    vars_args = vars(_parser(command).parse_args(list(args)))
    return vars_args.get(
        "use_file_time_as_capture_time",
        inspect.signature(process_geotag_properties)
        .parameters["use_file_time_as_capture_time"]
        .default,
    )


@pytest.mark.parametrize("command", [process, process_and_upload])
def test_process_uses_the_file_time_unless_told_not_to(command):
    assert _use_file_time(command)
    assert not _use_file_time(command, "--no_file_time_as_capture_time")


@pytest.mark.parametrize("command", [video_process, video_process_and_upload])
def test_video_process_does_not(command):
    """The frames get their times from the video"""
    options = _option_strings(command)
    assert "--no_file_time_as_capture_time" not in options
    assert not _use_file_time(command)
    # The other process options are still there
    assert "--geotag_source" in options
