# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

from __future__ import annotations

import json
import logging
import os
import sys
import time
import typing as T
import uuid
from pathlib import Path

import humanize
import requests
from tqdm import tqdm

from . import (
    api_v4,
    config,
    constants,
    exceptions,
    fingerprint,
    history,
    history_index,
    http,
    ipc,
    types,
    uploader,
    utils,
    VERSION,
)
from .serializer.description import DescriptionJSONSerializer
from .types import FileType

JSONDict = T.Dict[str, T.Union[str, int, float, None]]


class UploadHistoryCheckResult(T.TypedDict):
    file_type: str
    sequence_uuid: str | None
    sequence_md5sum: str
    filenames: list[str]
    already_uploaded_filenames: list[str]
    already_uploaded: bool


LOG = logging.getLogger(__name__)


class UploadedAlready(uploader.SequenceError):
    pass


def upload(
    import_path: Path | T.Sequence[Path],
    user_items: config.UserItem,
    num_upload_workers: int,
    desc_path: str | None = None,
    _metadatas_from_process: T.Sequence[types.MetadataOrError] | None = None,
    reupload: bool = False,
    dry_run: bool = False,
    nofinish: bool = False,
    noresume: bool = False,
    skip_subfolders: bool = False,
    delete_after_upload: bool = False,
) -> None:
    LOG.info("==> Uploading...")

    # Delete only what Mapillary stores: a dry run or an unfinished upload
    # stores nothing
    delete_uploaded = delete_after_upload and not dry_run and not nofinish
    if delete_uploaded:
        LOG.warning(
            "Files will be automatically deleted after they are uploaded "
            "(--delete_after_upload). If something goes wrong, the original "
            "files cannot be restored."
        )
    elif delete_after_upload:
        LOG.warning(
            "No files will be deleted, despite --delete_after_upload: %s",
            "nothing is uploaded to Mapillary with --dry_run"
            if dry_run
            else "the uploads are not finished with --nofinish",
        )

    import_paths = _normalize_import_paths(import_path)

    metadatas = _load_descs(_metadatas_from_process, import_paths, desc_path)

    config.UserItemSchemaValidator.validate(user_items)

    # The files to upload: the processed files found in the import paths. The
    # upload history records these, not every file of the description file
    candidates = _find_upload_candidates(
        metadatas, import_paths, skip_subfolders=skip_subfolders
    )

    try:
        upload_options = uploader.UploadOptions(
            user_items,
            dry_run=dry_run,
            nofinish=nofinish,
            noresume=noresume,
            num_upload_workers=num_upload_workers,
        )
    except ValueError as ex:
        raise exceptions.MapillaryBadParameterError(str(ex)) from ex

    # Setup the emitter -- the order matters here

    emitter = uploader.EventEmitter()

    uploaded: history.UploadedFilesLookup | None = None

    # Check duplications first
    if not _is_history_disabled(dry_run):
        upload_run_params: JSONDict = {
            # Null if multiple paths provided
            "import_path": str(import_path) if isinstance(import_path, Path) else None,
            "organization_key": user_items.get("MAPOrganizationKey"),
            "user_key": user_items.get("MAPSettingsUserKey"),
            "version": VERSION,
            "run_at": time.time(),
        }
        uploaded = _setup_history(
            emitter,
            upload_run_params,
            candidates.image_metadatas,
            reupload=reupload,
            nofinish=nofinish,
        )

    # Set up tdqm
    _setup_tdqm(emitter)

    # Now stats is empty but it will collect during ALL uploads
    stats = _setup_api_stats(emitter)

    # Send the progress via IPC, and log the progress in debug mode
    _setup_ipc(emitter)

    mly_uploader = uploader.Uploader(upload_options, emitter=emitter)

    results = _gen_upload_everything(mly_uploader, candidates)

    send_upload_error = _setup_upload_error_ipc(candidates)

    upload_successes = 0
    upload_errors: list[Exception] = []
    # The images that upload uploads, by sequence, as it groups them
    sequences = (
        types.group_and_sort_images(candidates.image_metadatas)
        if delete_uploaded
        else {}
    )
    deleted_count = 0
    not_deleted_count = 0
    # How many pieces of each video uploaded in pieces have finished
    finished_pieces: dict[Path, int] = {}

    # The real uploading happens sequentially here
    try:
        for key, result in results:
            if result.error is not None:
                upload_error = _continue_or_fail(result.error)
                upload_name: str | None = None
                if result.video_piece_idx is not None or (
                    isinstance(upload_error, OSError) and upload_error.filename is None
                ):
                    # Unlike an error opening a file, an error reading it does
                    # not name the file, and few errors name the piece of a
                    # video that they failed
                    upload_name = _upload_name(key, result)
                    # Such as uploader.FileReadError, which names its upload
                    if str(upload_error).startswith(f"{upload_name}: "):
                        upload_name = None
                log_exception(upload_error, upload_name=upload_name)
                if not isinstance(upload_error, UploadedAlready):
                    send_upload_error(key, result, upload_error, upload_name)
                upload_errors.append(upload_error)
            else:
                upload_successes += 1
                if delete_uploaded and _finishes_its_files(
                    key, result, finished_pieces
                ):
                    # Mapillary confirmed the upload with its cluster ID,
                    # and the upload history (on upload_finished) is done
                    # with the files
                    deleted, not_deleted = _delete_uploaded_files(
                        _uploaded_file_paths(key, sequences)
                    )
                    deleted_count += deleted
                    not_deleted_count += not_deleted

    except Exception as ex:
        # Fatal error: log and raise
        _api_logging_failed(_summarize(stats), ex, dry_run=dry_run)
        raise ex

    else:
        _api_logging_finished(_summarize(stats), dry_run=dry_run)

    finally:
        if uploaded is not None:
            uploaded.close()
        # We collected stats after every upload is finished
        assert upload_successes == len(stats), (
            f"Expect {upload_successes} success but got {stats}"
        )
        _show_upload_summary(
            stats, upload_errors, missing_import_paths=candidates.missing_import_paths
        )
        if delete_uploaded:
            LOG.info(f"{deleted_count} uploaded files deleted")
            if not_deleted_count:
                LOG.warning(
                    f"{not_deleted_count} uploaded files could not be deleted (see the warnings above)"
                )


def _history_check_result(
    file_type: types.FileType,
    sequence_uuid: str | None,
    sequence_md5sum: str,
    filenames: T.Iterable[Path],
    already_uploaded_filenames: T.Iterable[Path],
) -> UploadHistoryCheckResult:
    filename_strings = [str(filename) for filename in filenames]
    already_uploaded_filename_strings = [
        str(filename) for filename in already_uploaded_filenames
    ]
    return {
        "file_type": file_type.value,
        "sequence_uuid": sequence_uuid,
        "sequence_md5sum": sequence_md5sum,
        "filenames": filename_strings,
        "already_uploaded_filenames": already_uploaded_filename_strings,
        "already_uploaded": (
            bool(filename_strings)
            and len(already_uploaded_filename_strings) == len(filename_strings)
        ),
    }


def check_upload_history(
    import_path: Path | T.Sequence[Path],
    desc_path: str | None = None,
    skip_subfolders: bool = False,
    _metadatas_from_process: T.Sequence[types.MetadataOrError] | None = None,
) -> list[UploadHistoryCheckResult]:
    """
    Return upload-history matches without uploading or changing history.

    Files are looked up as upload looks them up: a file was uploaded if an
    uploaded file had the same size and fingerprint (see fingerprint.py). A
    file is read only when an uploaded file had its size, and then only for
    its fingerprint. No checksum is computed: sequence_md5sum is empty, and
    kept for the callers that expect it.
    """
    import_paths = _normalize_import_paths(import_path)
    metadatas = _load_descs(_metadatas_from_process, import_paths, desc_path)
    candidates = _find_upload_candidates(
        metadatas, import_paths, skip_subfolders=skip_subfolders
    )
    uploaded = history_index.open_uploaded_files()
    try:
        return _check_upload_history(candidates, uploaded)
    finally:
        if uploaded is not None:
            uploaded.close()


def _check_upload_history(
    candidates: _UploadCandidates, uploaded: history.UploadedFilesLookup | None
) -> list[UploadHistoryCheckResult]:
    fingerprints: dict[Path, str] = {}

    def find_uploaded(filenames: T.Sequence[Path]) -> list[Path]:
        if uploaded is None:
            return []
        return [
            filename
            for filename in filenames
            if uploaded.find(filename, fingerprints) is not None
        ]

    results: list[UploadHistoryCheckResult] = []

    for sequence_uuid, sequence in types.group_and_sort_images(
        candidates.image_metadatas
    ).items():
        filenames = [metadata.filename for metadata in sequence]
        results.append(
            _history_check_result(
                types.FileType.IMAGE,
                sequence_uuid,
                "",
                filenames,
                find_uploaded(filenames),
            )
        )

    for video_metadata in sorted(
        candidates.video_metadatas, key=lambda metadata: metadata.filename
    ):
        filenames = [video_metadata.filename]
        results.append(
            _history_check_result(
                video_metadata.filetype, None, "", filenames, find_uploaded(filenames)
            )
        )

    for zip_path in sorted(candidates.zip_paths):
        results.append(
            _history_check_result(
                types.FileType.ZIP, None, "", [zip_path], find_uploaded([zip_path])
            )
        )

    return results


def zip_images(import_path: Path, zip_dir: Path, desc_path: str | None = None):
    if not import_path.is_dir():
        raise exceptions.MapillaryFileNotFoundError(
            f"Import directory not found: {import_path}"
        )

    metadatas = _load_valid_metadatas_from_desc_path([import_path], desc_path)

    if not metadatas:
        LOG.warning("No images or videos found in %s", desc_path)
        return

    image_metadatas = [
        metadata for metadata in metadatas if isinstance(metadata, types.ImageMetadata)
    ]

    uploader.ZipUploader.zip_images(image_metadatas, zip_dir)


def log_exception(ex: Exception, upload_name: str | None = None) -> None:
    if LOG.isEnabledFor(logging.DEBUG):
        exc_info = ex
    else:
        exc_info = None

    message = f"{ex.__class__.__name__}: {_readable_error(ex, upload_name)}"

    if isinstance(ex, UploadedAlready):
        LOG.info(message)
    else:
        LOG.error(message, exc_info=exc_info)


def _readable_error(ex: Exception, upload_name: str | None = None) -> str:
    """The message of the error as logged, without the name of the error"""
    if isinstance(ex, UploadedAlready):
        return str(ex)
    elif isinstance(ex, requests.HTTPError):
        return http.readable_http_error(ex)
    elif isinstance(ex, api_v4.HTTPContentError):
        return f"{ex}: {http.readable_http_response(ex.response)}"
    elif upload_name is not None:
        return f"{upload_name}: {ex}"
    else:
        return str(ex)


def _is_history_disabled(dry_run: bool) -> bool:
    # There is no way to read/write history if the path is not set
    if not constants.MAPILLARY_UPLOAD_HISTORY_PATH:
        return True

    if dry_run:
        # When dry_run mode is on, we disable history by default
        # However, we need dry_run for tests, so we added MAPILLARY__ENABLE_UPLOAD_HISTORY_FOR_DRY_RUN
        # and when it is on, we enable history regardless of dry_run
        if constants.MAPILLARY__ENABLE_UPLOAD_HISTORY_FOR_DRY_RUN:
            return False
        else:
            return True

    return False


def _setup_history(
    emitter: uploader.EventEmitter,
    upload_run_params: JSONDict,
    image_metadatas: T.Sequence[types.ImageMetadata],
    reupload: bool,
    nofinish: bool,
) -> history.UploadedFilesLookup:
    """
    Skip the image sequences, videos and zip files found in the upload
    history, and record the uploaded ones. Return the files recorded, to close
    when the upload is done. A sequence is found when each of
    its images is: an uploaded file had the same size and fingerprint (see
    fingerprint.py), so that a file whose size no uploaded file had is not read.
    """
    uploaded = history_index.open_uploaded_files() or history.UploadedFiles()
    # Computed to look the files up, and reused to record them
    fingerprints: dict[Path, str] = {}
    # The images that upload uploads, by sequence, as it groups them
    sequences = types.group_and_sort_images(image_metadatas)

    def uploaded_filenames(payload: uploader.Progress) -> list[Path]:
        """The images of the sequence, or the video or zip file"""
        sequence_uuid = payload.get("sequence_uuid")
        if sequence_uuid is not None:
            return [metadata.filename for metadata in sequences.get(sequence_uuid, [])]
        import_path = payload.get("import_path")
        assert import_path is not None, f"import_path has to be set for {payload}"
        return [Path(import_path)]

    def skip_or_reupload(payload: uploader.Progress, uploaded_at: float | None) -> None:
        upload_name = uploader.Uploader._upload_name(payload)
        if uploaded_at is not None:
            ago = f"{humanize.naturaldelta(time.time() - uploaded_at)} ago ({time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(uploaded_at))})"
            if reupload:
                LOG.info(f"Reuploading {upload_name}, despite being uploaded {ago}")
            else:
                raise UploadedAlready(f"Skipping {upload_name}, already uploaded {ago}")
        elif reupload:
            LOG.info(f"Reuploading {upload_name}, despite already being uploaded")
        else:
            raise UploadedAlready(f"Skipping {upload_name}, already uploaded")

    @emitter.on("upload_start")
    def check_duplication(payload: uploader.Progress):
        found: list[str] = []
        for filename in uploaded_filenames(payload):
            try:
                file_fingerprint = uploaded.find(filename, fingerprints)
            except OSError as ex:
                LOG.warning("Failed to look %s up in upload history: %s", filename, ex)
                return
            if file_fingerprint is None:
                check_video_piece(payload)
                return
            found.append(file_fingerprint)

        if found:
            uploaded_ats = [
                uploaded_at
                for file_fingerprint in found
                if (uploaded_at := uploaded.last_uploaded_at(file_fingerprint))
                is not None
            ]
            skip_or_reupload(payload, max(uploaded_ats, default=None))

    def video_piece_fingerprints(payload: uploader.Progress) -> list[str] | None:
        """
        The fingerprints of the pieces of a video uploaded in pieces, each
        recorded on its own, in order, or None for any other upload
        """
        keys = payload.get("video_piece_keys")
        if keys is None:
            return None
        (filename,) = uploaded_filenames(payload)
        file_fingerprint = fingerprints.get(filename)
        if file_fingerprint is None:
            file_fingerprint = fingerprint.fingerprint_file(filename)
            fingerprints[filename] = file_fingerprint
        return [fingerprint.part_fingerprint(file_fingerprint, key) for key in keys]

    def check_video_piece(payload: uploader.Progress) -> None:
        """
        Skip a piece of a video found in the upload history, where the video
        is not: an upload of the video that stopped after some of its pieces
        """
        try:
            piece_fingerprints = video_piece_fingerprints(payload)
        except OSError as ex:
            LOG.warning(
                "Failed to look %s up in upload history: %s",
                payload.get("import_path"),
                ex,
            )
            return
        if piece_fingerprints is None:
            return
        piece_fingerprint = piece_fingerprints[payload["video_piece_idx"]]
        if not uploaded.is_recorded(piece_fingerprint):
            return
        try:
            record_video_if_complete(payload, piece_fingerprints)
        except OSError:
            LOG.warning(
                "Error writing upload history for %s",
                uploader.Uploader._upload_name(payload),
                exc_info=True,
            )
        skip_or_reupload(payload, uploaded.last_uploaded_at(piece_fingerprint))

    def record_video_if_complete(
        payload: uploader.Progress, piece_fingerprints: list[str]
    ) -> None:
        """
        Record a video uploaded in pieces as uploaded, as any other video,
        once all of its pieces are
        """
        if not all(uploaded.is_recorded(fp) for fp in piece_fingerprints):
            return
        (filename,) = uploaded_filenames(payload)
        record(
            [
                history.UploadedFile(
                    filename, utils.get_file_size(filename), fingerprints[filename]
                )
            ],
            payload,
        )

    def record(files: list[history.UploadedFile], payload: uploader.Progress) -> None:
        history.write_uploaded_files(
            files, upload_run_params, T.cast(JSONDict, payload)
        )
        uploaded_at = payload.get("upload_end_time")
        uploaded.add(
            files,
            uploaded_at if isinstance(uploaded_at, (int, float)) else None,
        )

    @emitter.on("upload_finished")
    def write_history(payload: uploader.Progress):
        if nofinish:
            return

        try:
            piece_fingerprints = video_piece_fingerprints(payload)
            if piece_fingerprints is None:
                files = [
                    history.UploadedFile(
                        filename,
                        utils.get_file_size(filename),
                        fingerprints.get(filename)
                        or fingerprint.fingerprint_file(filename),
                    )
                    for filename in uploaded_filenames(payload)
                ]
                record(files, payload)
            else:
                # Recorded on its own: the video is once all its pieces are
                (filename,) = uploaded_filenames(payload)
                record(
                    [
                        history.UploadedFile(
                            filename,
                            utils.get_file_size(filename),
                            piece_fingerprints[payload["video_piece_idx"]],
                        )
                    ],
                    payload,
                )
                record_video_if_complete(payload, piece_fingerprints)
        except OSError:
            LOG.warning(
                "Error writing upload history for %s",
                uploader.Uploader._upload_name(payload),
                exc_info=True,
            )

    return uploaded


def _setup_tdqm(emitter: uploader.EventEmitter) -> None:
    upload_pbar: tqdm | None = None

    @emitter.on("upload_start")
    def upload_start(payload: uploader.Progress) -> None:
        nonlocal upload_pbar

        if upload_pbar is not None:
            upload_pbar.close()

        nth = payload["sequence_idx"] + 1
        total = payload["total_sequence_count"]
        import_path: str | None = payload.get("import_path")
        filetype = payload.get("file_type", "unknown").upper()
        if import_path is None:
            desc = f"Uploading {filetype} ({nth}/{total})"
        else:
            desc = (
                f"Uploading {filetype} {os.path.basename(import_path)} ({nth}/{total})"
            )
        piece_idx = payload.get("video_piece_idx")
        piece_keys = payload.get("video_piece_keys")
        if piece_idx is not None and piece_keys is not None:
            desc += f" piece {piece_idx + 1}/{len(piece_keys)}"
        upload_pbar = tqdm(
            total=payload["entity_size"],
            desc=desc,
            unit="B",
            unit_scale=True,
            unit_divisor=1024,
            initial=payload.get("offset", 0),
            disable=LOG.isEnabledFor(logging.DEBUG),
        )

    @emitter.on("upload_fetch_offset")
    def upload_fetch_offset(payload: uploader.Progress) -> None:
        assert upload_pbar is not None, (
            "progress_bar must be initialized in upload_start"
        )
        begin_offset = payload.get("begin_offset", 0)
        if begin_offset is not None and begin_offset > 0:
            if upload_pbar.total is not None:
                progress_percent = (begin_offset / upload_pbar.total) * 100
                upload_pbar.write(
                    f"Resuming upload at {begin_offset=} ({progress_percent:3.0f}%)",
                    file=sys.stderr,
                )
            else:
                upload_pbar.write(
                    f"Resuming upload at {begin_offset=}", file=sys.stderr
                )
            upload_pbar.reset()
            upload_pbar.update(begin_offset)
            upload_pbar.refresh()

    @emitter.on("upload_progress")
    def upload_progress(payload: uploader.Progress) -> None:
        assert upload_pbar is not None, (
            "progress_bar must be initialized in upload_start"
        )
        upload_pbar.update(payload["chunk_size"])
        upload_pbar.refresh()

    @emitter.on("upload_end")
    @emitter.on("upload_failed")
    def upload_end(_: uploader.Progress) -> None:
        nonlocal upload_pbar
        if upload_pbar:
            upload_pbar.close()
        upload_pbar = None


def _setup_ipc(emitter: uploader.EventEmitter):
    @emitter.on("upload_start")
    def upload_start(payload: uploader.Progress):
        type: uploader.EventName = "upload_start"
        LOG.debug(f"{type.upper()}: {json.dumps(payload)}")
        ipc.send(type, payload)

    @emitter.on("upload_fetch_offset")
    def upload_fetch_offset(payload: uploader.Progress) -> None:
        type: uploader.EventName = "upload_fetch_offset"
        LOG.debug(f"{type.upper()}: {json.dumps(payload)}")
        ipc.send(type, payload)

    @emitter.on("upload_progress")
    def upload_progress(payload: uploader.Progress):
        type: uploader.EventName = "upload_progress"

        if LOG.isEnabledFor(logging.DEBUG):
            # In debug mode, we want to see the progress every 30 seconds
            # instead of every chunk (which is too verbose)
            INTERVAL_SECONDS = 30
            now = time.time()
            last_upload_progress_debug_at: float | None = T.cast(T.Dict, payload).get(
                "_last_upload_progress_debug_at"
            )
            if (
                last_upload_progress_debug_at is None
                or last_upload_progress_debug_at + INTERVAL_SECONDS < now
            ):
                LOG.debug(f"{type.upper()}: {json.dumps(payload)}")
                T.cast(T.Dict, payload)["_last_upload_progress_debug_at"] = now

        ipc.send(type, payload)

    @emitter.on("upload_end")
    def upload_end(payload: uploader.Progress) -> None:
        type: uploader.EventName = "upload_end"
        LOG.debug(f"{type.upper()}: {json.dumps(payload)}")
        ipc.send(type, payload)

    @emitter.on("upload_failed")
    def upload_failed(payload: uploader.Progress) -> None:
        type: uploader.EventName = "upload_failed"
        LOG.debug(f"{type.upper()}: {json.dumps(payload)}")
        ipc.send(type, payload)


def _setup_upload_error_ipc(
    candidates: _UploadCandidates,
) -> T.Callable[
    [str | types.VideoMetadata | Path, uploader.UploadResult, Exception, str | None],
    None,
]:
    """
    Return the function that sends the "upload_error" event of a failed
    upload, with its error as logged, so that the parent process (such as
    Desktop Uploader) can tell the user which uploads failed and why.

    It is sent once for each image sequence, video (or piece of a video, with
    the fields of the piece as in its progress events) or zip file that fails
    while the other uploads carry on, whether it failed before its "upload_start"
    (such as a video that can't be opened) or after it. "upload_failed" is sent
    only for a failure after "upload_start", and carries no error. It is not
    sent for the uploads skipped as already uploaded, nor for an error that
    stops the upload, which then exits with a non-zero code.
    """
    # The image count of each sequence as uploaded, counted when a sequence
    # fails, as grouping many images takes long
    sequence_image_counts: dict[str, int] | None = None

    def send_upload_error(
        key: str | types.VideoMetadata | Path,
        result: uploader.UploadResult,
        error: Exception,
        upload_name: str | None,
    ) -> None:
        nonlocal sequence_image_counts

        payload: dict[str, T.Any]
        if isinstance(key, types.VideoMetadata):
            payload = {
                "file_type": key.filetype.value,
                "import_path": str(key.filename),
            }
            if result.video_piece_idx is not None and result.video_piece_keys:
                payload["sequence_md5sum"] = uploader.upload_key(
                    [key.filename], part=result.video_piece_keys[result.video_piece_idx]
                )
                payload["video_piece_idx"] = result.video_piece_idx
                payload["video_piece_keys"] = result.video_piece_keys
        elif isinstance(key, Path):
            payload = {"file_type": FileType.ZIP.value, "import_path": str(key)}
        else:
            if sequence_image_counts is None:
                sequence_image_counts = {
                    sequence_uuid: len(sequence)
                    for sequence_uuid, sequence in types.group_and_sort_images(
                        candidates.image_metadatas
                    ).items()
                }
            payload = {
                "file_type": FileType.IMAGE.value,
                "sequence_uuid": key,
                "sequence_image_count": sequence_image_counts.get(key, 0),
            }
        payload["error_type"] = error.__class__.__name__
        payload["error_message"] = _readable_error(error, upload_name)

        LOG.debug(f"UPLOAD_ERROR: {json.dumps(payload)}")
        ipc.send("upload_error", payload)

    return send_upload_error


class _APIStats(uploader.Progress, total=False):
    # timestamp on upload_start
    upload_start_time: float

    # timestamp on upload_end
    upload_end_time: float

    # timestamp on upload_fetch_offset
    upload_last_restart_time: float

    # total time without time waiting for retries
    upload_total_time: float

    # first offset (used to calculate the total uploaded size)
    upload_first_offset: int


def _setup_api_stats(emitter: uploader.EventEmitter):
    all_stats: list[_APIStats] = []

    @emitter.on("upload_start")
    def collect_start_time(payload: _APIStats) -> None:
        now = time.time()
        payload["upload_start_time"] = now
        payload["upload_total_time"] = 0
        # These filed should be initialized in upload events like "upload_fetch_offset"
        # but since we disabled them for uploading images, so we initialize them here
        payload["upload_last_restart_time"] = now
        payload["upload_first_offset"] = 0

    @emitter.on("upload_fetch_offset")
    def collect_restart_time(payload: _APIStats) -> None:
        payload["upload_last_restart_time"] = time.time()
        payload["upload_first_offset"] = min(
            payload["offset"], payload.get("upload_first_offset", payload["offset"])
        )

    @emitter.on("upload_retrying")
    def collect_retrying(payload: _APIStats):
        # could be None if it failed to fetch offset
        restart_time = payload.get("upload_last_restart_time")
        if restart_time is not None:
            payload["upload_total_time"] += time.time() - restart_time
            # reset the restart time
            del payload["upload_last_restart_time"]

    @emitter.on("upload_end")
    def collect_end_time(payload: _APIStats) -> None:
        now = time.time()
        payload["upload_end_time"] = now
        payload["upload_total_time"] += now - payload["upload_last_restart_time"]

    @emitter.on("upload_finished")
    def append_stats(payload: _APIStats) -> None:
        all_stats.append(payload)

    return all_stats


def _summarize(stats: T.Sequence[_APIStats]) -> dict:
    total_image_count = sum(s.get("sequence_image_count", 0) for s in stats)
    total_uploaded_sequence_count = len(stats)
    # Note that stats[0]["total_sequence_count"] not always same as total_uploaded_sequence_count

    total_uploaded_size = sum(
        s["entity_size"] - s.get("upload_first_offset", 0) for s in stats
    )
    total_uploaded_size_mb = total_uploaded_size / (1024 * 1024)

    total_upload_time = sum(s["upload_total_time"] for s in stats)
    try:
        speed = total_uploaded_size_mb / total_upload_time
    except ZeroDivisionError:
        speed = 0

    total_entity_size = sum(s["entity_size"] for s in stats)
    total_entity_size_mb = total_entity_size / (1024 * 1024)

    upload_summary = {
        "images": total_image_count,
        # TODO: rename sequences to total uploads
        "sequences": total_uploaded_sequence_count,
        "size": round(total_entity_size_mb, 4),
        "uploaded_size": round(total_uploaded_size_mb, 4),
        "speed": round(speed, 4),
        "time": round(total_upload_time, 4),
    }

    return upload_summary


def _show_upload_summary(
    stats: T.Sequence[_APIStats],
    errors: T.Sequence[Exception],
    missing_import_paths: T.Sequence[Path] = (),
):
    LOG.info("==> Upload summary")

    if missing_import_paths:
        count = len(missing_import_paths)
        LOG.info(
            f"Skipped {count} import {'path' if count == 1 else 'paths'} not found"
        )

    errors_by_type: dict[type[Exception], list[Exception]] = {}
    for error in errors:
        errors_by_type.setdefault(type(error), []).append(error)

    for error_type, error_list in errors_by_type.items():
        if error_type is UploadedAlready:
            LOG.info(
                f"Skipped {len(error_list)} already uploaded sequences (use --reupload to force re-upload)",
            )
        else:
            LOG.info(f"{len(error_list)} uploads failed due to {error_type.__name__}")

    if stats:
        grouped: dict[str, list[_APIStats]] = {}
        for stat in stats:
            grouped.setdefault(stat.get("file_type", "unknown"), []).append(stat)

        for file_type, typed_stats in grouped.items():
            if file_type == FileType.IMAGE.value:
                LOG.info(f"{len(typed_stats)} sequences uploaded")
            else:
                # A video uploaded in pieces is uploaded as several sequences
                file_count = len({stat.get("import_path") for stat in typed_stats})
                if file_count < len(typed_stats):
                    LOG.info(
                        f"{file_count} {file_type} uploaded, as {len(typed_stats)} sequences"
                    )
                else:
                    LOG.info(f"{len(typed_stats)} {file_type} uploaded")

        summary = _summarize(stats)
        LOG.info(f"{humanize.naturalsize(summary['size'] * 1024 * 1024)} read in total")
        LOG.info(
            f"{humanize.naturalsize(summary['uploaded_size'] * 1024 * 1024)} uploaded"
        )
        LOG.info(f"{summary['time']:.3f} seconds upload time")
    else:
        LOG.info("Nothing uploaded. Bye.")


def _api_logging_finished(summary: dict, dry_run: bool = False):
    if dry_run:
        return

    if constants.MAPILLARY_DISABLE_API_LOGGING:
        return

    action: api_v4.ActionType = "upload_finished_upload"

    with api_v4.create_client_session(disable_logging=True) as client_session:
        try:
            api_v4.log_event(client_session, action, summary)
        except requests.HTTPError as exc:
            LOG.warning(
                f"HTTPError from logging action {action}: {http.readable_http_error(exc)}"
            )
        except Exception:
            LOG.warning(f"Error from logging action {action}", exc_info=True)


def _api_logging_failed(payload: dict, exc: Exception, dry_run: bool = False):
    if dry_run:
        return

    if constants.MAPILLARY_DISABLE_API_LOGGING:
        return

    payload_with_reason = {**payload, "reason": exc.__class__.__name__}
    action: api_v4.ActionType = "upload_failed_upload"

    with api_v4.create_client_session(disable_logging=True) as client_session:
        try:
            api_v4.log_event(client_session, action, payload_with_reason)
        except requests.HTTPError as exc:
            LOG.warning(
                f"HTTPError from logging action {action}: {http.readable_http_error(exc)}"
            )
        except Exception:
            LOG.warning(f"Error from logging action {action}", exc_info=True)


class _UploadCandidates(T.NamedTuple):
    image_metadatas: list[types.ImageMetadata]
    video_metadatas: list[types.VideoMetadata]
    zip_paths: list[Path]
    # The import paths skipped because they were not found
    missing_import_paths: tuple[Path, ...] = ()


def _iterate_import_files(
    import_paths: T.Sequence[Path], skip_subfolders: bool
) -> T.Generator[Path, None, None]:
    for path in import_paths:
        if path.is_dir():
            yield from utils.iterate_files(path, not skip_subfolders)
        else:
            yield path


def _find_upload_candidates(
    metadatas: T.Sequence[types.Metadata],
    import_paths: T.Sequence[Path],
    skip_subfolders: bool,
) -> _UploadCandidates:
    resolver = utils.PathResolver()
    found_image_paths: set[Path] = set()
    found_video_paths: set[Path] = set()
    # Resolved path to the path found, in the order found
    found_zip_paths: dict[Path, Path] = {}

    # Skip the import paths that are gone, such as files deleted or moved since
    # they were processed, and upload the files of the others
    existing_import_paths: list[Path] = []
    missing_import_paths: list[Path] = []
    for import_path in import_paths:
        if _import_path_exists(import_path):
            existing_import_paths.append(import_path)
        else:
            LOG.error("Skipping %s: import file or directory not found", import_path)
            missing_import_paths.append(import_path)

    # Look through the import paths once for all file types, and show the
    # progress, as it takes long for many files or on network drives
    with tqdm(
        desc="Finding files",
        unit=" files",
        disable=LOG.isEnabledFor(logging.DEBUG),
    ) as pbar:
        for path in _iterate_import_files(existing_import_paths, skip_subfolders):
            if utils.is_image_file(path):
                found_image_paths.add(resolver.resolve(path))
            elif utils.is_video_file(path):
                found_video_paths.add(resolver.resolve(path))
            elif path.suffix.lower() == ".zip":
                found_zip_paths.setdefault(resolver.resolve(path), path)
            pbar.update(1)

    image_metadatas: list[types.ImageMetadata] = []
    video_metadatas: list[types.VideoMetadata] = []
    for metadata in metadatas:
        if isinstance(metadata, types.ImageMetadata):
            if resolver.resolve(metadata.filename) in found_image_paths:
                image_metadatas.append(metadata)
        elif isinstance(metadata, types.VideoMetadata):
            if resolver.resolve(metadata.filename) in found_video_paths:
                video_metadatas.append(metadata)

    zip_paths: list[Path] = []
    for zip_path in found_zip_paths.values():
        if zip_path.name.startswith("._"):
            # The AppleDouble file (._NAME) that macOS writes beside a file it
            # copies to a drive that cannot hold its metadata: named like a
            # zip file, but none. A folder scan never finds it, as it is hidden
            LOG.warning(
                "Skipping %s, which is not a supported image or video", zip_path
            )
            continue
        zip_paths.append(zip_path)
    return _UploadCandidates(
        image_metadatas, video_metadatas, zip_paths, tuple(missing_import_paths)
    )


def _gen_upload_everything(
    mly_uploader: uploader.Uploader, candidates: _UploadCandidates
):
    # Upload images
    image_uploader = uploader.ImageSequenceUploader(
        mly_uploader.upload_options, emitter=mly_uploader.emitter
    )
    yield from image_uploader.upload_images(candidates.image_metadatas)

    # Upload videos
    yield from uploader.VideoUploader.upload_videos(
        mly_uploader, candidates.video_metadatas
    )

    # Upload zip files
    yield from uploader.ZipUploader.upload_zipfiles(mly_uploader, candidates.zip_paths)


def _upload_name(
    key: str | types.VideoMetadata | Path, result: uploader.UploadResult | None = None
) -> str:
    """
    The name of an upload of _gen_upload_everything by its key and result, as
    Uploader._upload_name names it: the sequence UUID, or the video (and its
    piece) or zip file
    """
    if isinstance(key, types.VideoMetadata):
        if (
            result is not None
            and result.video_piece_idx is not None
            and result.video_piece_keys
        ):
            return f"{key.filename.name} (piece {result.video_piece_idx + 1} of {len(result.video_piece_keys)})"
        return key.filename.name
    elif isinstance(key, Path):
        return key.name
    else:
        return f"sequence_{key}"


def _uploaded_file_paths(
    key: str | types.VideoMetadata | Path,
    sequences: dict[str, list[types.ImageMetadata]],
) -> list[Path]:
    """
    The files of an upload, from its key in _gen_upload_everything: all the
    images of a sequence (by its UUID), or a video or zip file
    """
    if isinstance(key, types.VideoMetadata):
        return [key.filename]
    elif isinstance(key, Path):
        return [key]
    else:
        return [metadata.filename for metadata in sequences.get(key, [])]


def _finishes_its_files(
    key: str | types.VideoMetadata | Path,
    result: uploader.UploadResult,
    finished_pieces: dict[Path, int],
) -> bool:
    """
    Whether a finished upload, of the files of **key**, finishes their
    uploads. That of a piece of a video does only if all its pieces have
    finished, as counted in **finished_pieces**: the video is kept if one of
    them fails, or is skipped as uploaded before, to upload it again
    """
    if result.video_piece_keys is None or not isinstance(key, types.VideoMetadata):
        return True
    finished = finished_pieces.get(key.filename, 0) + 1
    finished_pieces[key.filename] = finished
    return finished == len(result.video_piece_keys)


def _delete_uploaded_files(paths: T.Sequence[Path]) -> tuple[int, int]:
    """
    Delete the files of a finished upload. A file that cannot be deleted does
    not fail the upload: it is kept with a warning. Return how many files
    were deleted, and how many not
    """
    deleted = 0
    not_deleted = 0
    for path in paths:
        try:
            os.remove(path)
        except OSError as ex:
            not_deleted += 1
            LOG.warning("Failed to delete the uploaded file %s: %s", path, ex)
        else:
            deleted += 1
            LOG.info("Deleted the uploaded file %s", path)
    return deleted, not_deleted


def _normalize_import_paths(import_path: Path | T.Sequence[Path]) -> list[Path]:
    import_paths: list[Path]

    if isinstance(import_path, Path):
        import_paths = [import_path]
    else:
        assert isinstance(import_path, list)
        import_paths = import_path

    import_paths = list(utils.deduplicate_paths(import_paths))

    # Fail early when none is found. One that is gone while others are found,
    # such as a file deleted since it was processed, is skipped when finding
    # the files to upload
    if import_paths and not any(_import_path_exists(path) for path in import_paths):
        if len(import_paths) == 1:
            raise exceptions.MapillaryFileNotFoundError(
                f"Import file or directory not found: {import_paths[0]}"
            )
        raise exceptions.MapillaryFileNotFoundError(
            f"None of the {len(import_paths)} import files or directories was found: "
            + ", ".join(str(path) for path in import_paths)
        )

    return import_paths


def _import_path_exists(path: Path) -> bool:
    # Unlike Path.is_file() before Python 3.14, os.path.isfile() does not raise
    # for a path it cannot look at, such as in a folder that cannot be searched
    return os.path.isfile(path) or os.path.isdir(path)


def _continue_or_fail(ex: Exception) -> Exception:
    """
    Wrap the exception, or re-raise if it is a fatal error (i.e. there is no point to continue)
    """

    if isinstance(ex, uploader.SequenceError):
        return ex

    # Certain files not found or no permission
    if isinstance(ex, (FileNotFoundError, PermissionError)):
        return ex

    # Certain metadatas are not valid
    if isinstance(ex, exceptions.MapillaryMetadataValidationError):
        return ex

    # Fatal error: this is thrown after all retries
    if isinstance(ex, requests.ConnectionError):
        raise exceptions.MapillaryUploadConnectionError(str(ex)) from ex

    # Fatal error: this is thrown after all retries
    if isinstance(ex, requests.Timeout):
        raise exceptions.MapillaryUploadTimeoutError(str(ex)) from ex

    # Fatal error:
    if isinstance(ex, requests.HTTPError) and isinstance(
        ex.response, requests.Response
    ):
        if api_v4.is_auth_error(ex.response):
            raise exceptions.MapillaryUploadUnauthorizedError(
                api_v4.extract_auth_error_message(ex.response)
            ) from ex
        raise ex

    # Certain files could not be read, such as files on a drive that was
    # removed. Other OSErrors stop the upload: the exceptions of requests not
    # handled above (such as ChunkedEncodingError), and the connection errors
    # and time-outs that requests did not wrap, which come from elsewhere, such
    # as ETIMEDOUT reading a network drive or EPIPE writing to a closed stderr
    if isinstance(ex, OSError) and not isinstance(
        ex, (requests.RequestException, ConnectionError, TimeoutError)
    ):
        return ex

    raise ex


def _load_descs(
    _metadatas_from_process: T.Sequence[types.MetadataOrError] | None,
    import_paths: T.Sequence[Path],
    desc_path: str | None,
) -> list[types.Metadata]:
    metadatas: list[types.Metadata]

    if _metadatas_from_process is not None:
        metadatas, _ = types.separate_errors(_metadatas_from_process)
    else:
        metadatas = _load_valid_metadatas_from_desc_path(import_paths, desc_path)

    # Make sure all metadatas have sequence uuid assigned
    # It is used to find the right sequence when writing upload history
    missing_sequence_uuid = str(uuid.uuid4())
    for metadata in metadatas:
        if isinstance(metadata, types.ImageMetadata):
            if metadata.MAPSequenceUUID is None:
                metadata.MAPSequenceUUID = missing_sequence_uuid

    for metadata in metadatas:
        assert isinstance(metadata, (types.ImageMetadata, types.VideoMetadata))
        if isinstance(metadata, types.ImageMetadata):
            assert metadata.MAPSequenceUUID is not None

    return metadatas


def _load_valid_metadatas_from_desc_path(
    import_paths: T.Sequence[Path], desc_path: str | None
) -> list[types.Metadata]:
    if desc_path is None:
        desc_path = _find_desc_path(import_paths)

    if desc_path == "-":
        return _deserialize_desc_stream(sys.stdin.buffer, desc_path)

    if not os.path.isfile(desc_path):
        raise exceptions.MapillaryFileNotFoundError(
            f"Description file not found: {desc_path}"
        )
    with open(desc_path, "rb") as fp:
        return _deserialize_desc_stream(fp, desc_path)


def _deserialize_desc_stream(fp: T.IO[bytes], desc_path: str) -> list[types.Metadata]:
    try:
        descs = json.load(fp)
    except json.JSONDecodeError as ex:
        raise exceptions.MapillaryInvalidDescriptionFile(
            f"Invalid JSON stream from {desc_path}: {ex}"
        ) from ex

    # Show the progress, as validating every entry takes long for large
    # description files
    metadatas: list[types.Metadata] = []
    with tqdm(
        descs,
        desc="Loading the description file",
        unit=" entries",
        disable=LOG.isEnabledFor(logging.DEBUG),
    ) as pbar:
        for desc in pbar:
            if "error" not in desc:
                metadatas.append(DescriptionJSONSerializer.from_desc(desc))
    return metadatas


def _find_desc_path(import_paths: T.Sequence[Path]) -> str:
    if len(import_paths) == 1 and import_paths[0].is_dir():
        return str(import_paths[0].joinpath(constants.IMAGE_DESCRIPTION_FILENAME))

    if 1 < len(import_paths):
        raise exceptions.MapillaryBadParameterError(
            "The description path must be specified (with --desc_path) when uploading multiple paths"
        )
    else:
        raise exceptions.MapillaryBadParameterError(
            "The description path must be specified (with --desc_path) when uploading a single file"
        )
