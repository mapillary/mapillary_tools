# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

import atexit
import os
import shutil
import tempfile

# Tests never run the ExifTool that the install_exiftool command installed for
# the user: they run the exiftool on the PATH, or MAPILLARY_TOOLS_EXIFTOOL_PATH.
# Set before mapillary_tools is imported, for the tests and for the
# mapillary_tools commands that they run
if "MAPILLARY_TOOLS_EXIFTOOL_INSTALL_DIR" not in os.environ:
    _install_dir = tempfile.mkdtemp(prefix="mapillary_tools_tests_exiftool_")
    atexit.register(shutil.rmtree, _install_dir, ignore_errors=True)
    os.environ["MAPILLARY_TOOLS_EXIFTOOL_INSTALL_DIR"] = _install_dir
