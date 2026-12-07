# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

import contextlib
import datetime
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import typing as T
from pathlib import Path

import py.path
import pytest
from mapillary_tools.geotag.video_extractors.gpx import GPXVideoExtractor
from mapillary_tools.geotag.video_extractors.native import NativeVideoExtractor

from .fixtures import (
    assert_contains_image_descs,
    EXECUTABLE,
    extract_all_uploaded_descs,
    run_command,
    run_process_and_upload_for_descs,
    run_process_for_descs,
    run_upload,
    setup_config,
    setup_data,
    setup_upload,
    USERNAME,
)


@pytest.mark.usefixtures("setup_config")
def test_upload_everything(setup_data: py.path.local, setup_upload: py.path.local):
    descs = run_process_and_upload_for_descs([str(setup_data)])

    uploaded_descs: list[dict] = sum(extract_all_uploaded_descs(Path(setup_upload)), [])
    assert len(uploaded_descs) > 0, "No data were uploaded"
    assert len([d for d in uploaded_descs if d["filetype"] == "camm"]) > 0
    assert len([d for d in uploaded_descs if d["filetype"] == "error"]) == 0
    assert len([d for d in uploaded_descs if d["filetype"] == "image"]) > 0

    # TODO: check video descs
    assert_contains_image_descs(descs, uploaded_descs)


@pytest.mark.usefixtures("setup_config")
def test_upload_video_with_gpx_running_past_both_ends(
    setup_data: py.path.local, setup_upload: py.path.local
):
    """
    The uploaded track keeps only the video, with a point interpolated at
    either end, from a GPX of a longer trip
    """
    video_path = setup_data.join("gopro_data").join("max-360mode.mp4")
    duration = 12.137125
    points = NativeVideoExtractor(Path(video_path)).extract().points
    clock = GPXVideoExtractor._read_video_clock(points)
    assert clock is not None
    video_start = clock.to_unix_time(0)
    # From 12.5 seconds before the video to about 47 seconds after it
    trkpts = "".join(
        f'<trkpt lat="{37.0 + i * 0.0001:.7f}" lon="-122.0"><time>'
        f"{datetime.datetime.fromtimestamp(video_start - 12.5 + i, datetime.timezone.utc).isoformat()}"
        "</time></trkpt>"
        for i in range(61)
    )
    gpx_file = setup_data.join("track.gpx")
    gpx_file.write(
        '<?xml version="1.0"?>\n'
        '<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">'
        f"<trk><trkseg>{trkpts}</trkseg></trk></gpx>\n"
    )

    run_process_and_upload_for_descs(
        [
            *["--geotag_source", "gpx"],
            *["--geotag_source_path", str(gpx_file)],
            str(video_path),
        ]
    )

    [[desc]] = extract_all_uploaded_descs(Path(setup_upload))
    track = desc["MAPGPSTrack"]
    # The GPX points recorded from 0.5 to 11.5 seconds, and one at either end
    assert len(track) == 14
    first, last = track[0], track[-1]
    assert first[0] == 0
    assert first[2] == pytest.approx(37.0 + 12.5 * 0.0001, abs=1e-7)
    assert first[5] == pytest.approx(video_start, abs=1e-3)
    assert last[0] == pytest.approx(duration * 1000, abs=1)
    assert last[5] == pytest.approx(video_start + duration, abs=1e-3)


@pytest.mark.usefixtures("setup_config")
def test_upload_image_dir(setup_data: py.path.local, setup_upload: py.path.local):
    descs = run_process_and_upload_for_descs(["--file_types=image", str(setup_data)])

    uploaded_descs: list[dict] = sum(extract_all_uploaded_descs(Path(setup_upload)), [])
    assert len(uploaded_descs) > 0, "No images were uploaded"

    assert_contains_image_descs(descs, uploaded_descs)


@pytest.mark.usefixtures("setup_config")
def test_upload_image_dir_twice(setup_data: py.path.local, setup_upload: py.path.local):
    descs = run_process_for_descs([str(setup_data)])

    # first upload
    first_descs = run_process_and_upload_for_descs(
        ["--file_types=image", str(setup_data)]
    )
    assert len([d for d in first_descs if d["filetype"] == "image"]) > 0
    first_uploaded_descs = extract_all_uploaded_descs(Path(setup_upload))
    assert_contains_image_descs(descs, sum(first_uploaded_descs, []))

    # expect the second upload to not produce new uploads
    second_descs = run_process_and_upload_for_descs(
        [
            "--file_types=image",
            str(setup_data),
            str(setup_data),
            str(setup_data.join("images/DSC00001.JPG")),
        ]
    )
    assert len([d for d in second_descs if d["filetype"] == "image"]) > 0
    second_uploaded_descs = extract_all_uploaded_descs(Path(setup_upload))
    assert_contains_image_descs(descs, sum(second_uploaded_descs, []))


@pytest.mark.usefixtures("setup_config")
def test_upload_wrong_descs(setup_data: py.path.local, setup_upload: py.path.local):
    descs = run_process_for_descs([str(setup_data)])

    descs.append(
        {
            "filename": str(setup_data.join("not_found")),
            "filetype": "image",
            "MAPLatitude": 1,
            "MAPLongitude": 181,
            "MAPCaptureTime": "1970_01_01_00_00_02_000",
            "MAPCompassHeading": {"TrueHeading": 17.0, "MagneticHeading": 17.0},
        },
    )

    desc_path = setup_data.join("mapillary_image_description.json")

    with open(desc_path, "w") as fp:
        fp.write(json.dumps(descs))

    with pytest.raises(subprocess.CalledProcessError) as ex:
        run_upload(
            [
                *["--desc_path", str(desc_path)],
                str(setup_data),
                str(setup_data),
                str(setup_data.join("images/DSC00001.JPG")),
            ]
        )

    assert ex.value.returncode == 15, ex.value.stderr


@pytest.mark.usefixtures("setup_config")
def test_upload_skips_files_deleted_after_process(
    setup_data: py.path.local, setup_upload: py.path.local
):
    video = setup_data.join("gopro_data").join("max-360mode.mp4")
    # No GPS: fails to process
    video_without_gps = setup_data.join("videos").join("sample-5s.mp4")
    image = setup_data.join("images").join("DSC00497.JPG")
    deleted_image = setup_data.join("images").join("DSC00001.JPG")
    import_paths = [str(p) for p in [video, video_without_gps, image, deleted_image]]
    descs = run_process_for_descs(import_paths)
    assert sorted((Path(d["filename"]).name, "error" in d) for d in descs) == [
        ("DSC00001.JPG", False),
        ("DSC00497.JPG", False),
        ("max-360mode.mp4", False),
        ("sample-5s.mp4", True),
    ]
    desc_path = setup_data.join("descs.json")
    desc_path.write(json.dumps(descs))

    # The video that failed to process and a processed image
    video_without_gps.remove()
    deleted_image.remove()

    result = run_upload(
        [*["--desc_path", str(desc_path)], *import_paths],
        capture_output=True,
        text=True,
    )

    for path in [video_without_gps, deleted_image]:
        assert f"Skipping {path}: import file or directory not found" in result.stderr
    assert "Skipped 2 import paths not found" in result.stderr
    uploads = extract_all_uploaded_descs(Path(setup_upload))
    assert sorted(
        desc["MAPFilename"] if desc["filetype"] == "image" else desc["filetype"]
        for upload in uploads
        for desc in upload
    ) == ["DSC00497.JPG", "camm"]

    # Nothing to upload
    with pytest.raises(subprocess.CalledProcessError) as ex:
        run_upload(
            [
                *["--desc_path", str(desc_path)],
                str(video_without_gps),
                str(deleted_image),
            ],
            capture_output=True,
            text=True,
        )
    assert ex.value.returncode == 3, ex.value.stderr
    # The error names both
    assert str(video_without_gps) in ex.value.stderr
    assert str(deleted_image) in ex.value.stderr


@contextlib.contextmanager
def _local_server(hold: bool) -> T.Iterator[T.Tuple[str, threading.Event]]:
    """
    A server that closes every connection at once, as a proxy that rejects
    them does, or with hold, keeps every connection open without answering,
    as a server that stopped responding does. Yields its URL, and an event
    set once it has accepted a connection
    """
    stop = threading.Event()
    connected = threading.Event()
    held: list[socket.socket] = []
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(0.1)

        def _serve():
            while not stop.is_set():
                try:
                    conn, _ = server.accept()
                except socket.timeout:
                    continue
                connected.set()
                if hold:
                    held.append(conn)
                else:
                    conn.close()

        thread = threading.Thread(target=_serve, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.getsockname()[1]}", connected
        finally:
            stop.set()
            thread.join()
            for conn in held:
                conn.close()


def _upload_and_press_ctrl_c(
    images: py.path.local, url: str, ready: T.Optional[threading.Event] = None
) -> None:
    """
    Upload the images to url, press Ctrl+C once ready is set, or else once
    the upload logs a retry, and assert that one Ctrl+C stops the upload
    """
    proc = subprocess.Popen(
        [*shlex.split(EXECUTABLE), "upload", str(images), "--user_name", USERNAME],
        env={
            **os.environ,
            "MAPILLARY_UPLOAD_ENDPOINT": f"{url}/mapillary_public_uploads",
            "MAPILLARY_GRAPH_API_ENDPOINT": url,
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    lines: list[str] = []
    retrying = threading.Event()
    if ready is None:
        ready = retrying

    def _read(stdout):
        for line in stdout:
            lines.append(line)
            if "Retrying in" in line:
                retrying.set()

    reader = threading.Thread(target=_read, args=(proc.stdout,), daemon=True)
    reader.start()

    try:
        deadline = time.monotonic() + 60
        while not ready.wait(0.1):
            if proc.poll() is not None or deadline < time.monotonic():
                break
        if ready.is_set():
            proc.send_signal(signal.SIGINT)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
    finally:
        running = proc.poll() is None
        if running:
            proc.kill()
            proc.wait()

    reader.join(10)
    output = "".join(lines)
    assert ready.is_set(), f"Never ready for Ctrl+C:\n{output}"
    assert not running, f"Still running 10 seconds after Ctrl+C:\n{output}"
    assert proc.returncode == 130, output


@pytest.mark.skipif(sys.platform == "win32", reason="SIGINT is POSIX only")
@pytest.mark.usefixtures("setup_config", "setup_upload")
def test_upload_stops_on_ctrl_c_while_retrying(setup_data: py.path.local):
    """
    One Ctrl+C stops an image upload that waits to retry, as it does when the
    upload service cannot be reached
    """
    images = setup_data.join("images")
    run_command([str(images)], "process")

    # Not a closed port: on some systems (such as the macOS runners) a
    # connection to one hangs until it times out instead of being refused
    with _local_server(hold=False) as (url, _):
        _upload_and_press_ctrl_c(images, url)


@pytest.mark.skipif(sys.platform == "win32", reason="SIGINT is POSIX only")
@pytest.mark.usefixtures("setup_config", "setup_upload")
def test_upload_stops_on_ctrl_c_in_a_request_that_hangs(setup_data: py.path.local):
    """
    One Ctrl+C stops an image upload in a request that gets no answer, which
    would take a minute to time out
    """
    images = setup_data.join("images")
    run_command([str(images)], "process")

    with _local_server(hold=True) as (url, connected):
        # Ctrl+C once a worker is in the request
        _upload_and_press_ctrl_c(images, url, ready=connected)
