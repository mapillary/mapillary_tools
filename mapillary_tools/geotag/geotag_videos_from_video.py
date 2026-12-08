# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

from __future__ import annotations

import sys
import typing as T
from pathlib import Path

if sys.version_info >= (3, 12):
    from typing import override
else:
    from typing_extensions import override

from ..types import FileType
from .base import GeotagVideosFromGeneric
from .video_extractors.native import NativeVideoExtractor


class GeotagVideosFromVideo(GeotagVideosFromGeneric):
    def __init__(
        self,
        filetypes: set[FileType] | None = None,
        num_processes: int | None = None,
        # --video_duration_ratio, for the tracks that it paces (see
        # CAMMVideoExtractor)
        duration_ratio: float = 1.0,
    ):
        super().__init__(num_processes=num_processes)
        self.filetypes = filetypes
        self.duration_ratio = duration_ratio

    @override
    def _generate_video_extractors(
        self, video_paths: T.Sequence[Path]
    ) -> T.Sequence[NativeVideoExtractor]:
        return [
            NativeVideoExtractor(
                path, filetypes=self.filetypes, duration_ratio=self.duration_ratio
            )
            for path in video_paths
        ]
