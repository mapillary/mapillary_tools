<!--
Copyright (c) Meta Platforms, Inc. and affiliates.

This source code is licensed under the BSD license found in the
LICENSE file in the root directory of this source tree.
-->

# Command reference

What each mapillary_tools command does, how to use it, and what to watch out for.
For the full list of options of the version you have installed, run `mapillary_tools COMMAND --help`.

- [Overview](#overview)
- [Common concepts](#common-concepts)
  - [Import paths](#import-paths)
  - [The description file](#the-description-file)
  - [Sequences and checks](#sequences-and-checks)
- [process_and_upload](#process_and_upload)
- [process](#process)
- [Geotag sources](#geotag-sources)
  - [--geotag_source](#--geotag_source)
  - [--video_geotag_source](#--video_geotag_source)
  - [GPX and NMEA tracks](#gpx-and-nmea-tracks)
  - [ExifTool](#exiftool)
- [upload](#upload)
- [sample_video](#sample_video)
- [video_process](#video_process)
- [video_process_and_upload](#video_process_and_upload)
- [authenticate](#authenticate)
- [check_upload_history](#check_upload_history)
- [zip](#zip)
- [install_exiftool](#install_exiftool)
- [Exit codes](#exit-codes)
- [Environment variables](#environment-variables)

## Overview

| Command                    | What it does                                                                                       |
| -------------------------- | -------------------------------------------------------------------------------------------------- |
| `process_and_upload`       | `process`, then `upload`. The command most users need.                                             |
| `process`                  | Reads the time and GPS position of images and videos, checks them, and writes the description file. |
| `upload`                   | Uploads the images and videos that `process` described.                                            |
| `sample_video`             | Extracts frames from videos as geotagged images. Needs FFmpeg.                                     |
| `video_process`            | `sample_video`, then `process` the frames.                                                         |
| `video_process_and_upload` | `video_process`, then `upload` the frames.                                                         |
| `authenticate`             | Adds, updates or deletes user profiles, and saves or deletes organization names.                   |
| `check_upload_history`     | Tells whether processed files were already uploaded from this computer.                            |
| `zip`                      | Writes processed image sequences into zip files, to upload later.                                  |
| `install_exiftool`         | Installs the ExifTool release that mapillary_tools pins, for `process` to run.                     |

Two options go before the command name: `--version`, and `--verbose` for debug logs, as in
`mapillary_tools --verbose process MY_CAPTURE_DIR`. After the command name, `--verbose` is rejected.

## Common concepts

### Import paths

The commands take one or more files or directories.

- Directories are searched recursively. `--skip_subfolders` reads only the top level. Hidden files and folders
  (names starting with `.`) are skipped.
- In a directory, files that are not supported images or videos are left out without a word.
- A file named on the command line that is not a supported image or video fails with
  `MapillaryUnsupportedFileError`. For an Insta360 `.insv` original, the error explains how to stitch it first.
  Sidecar and companion files (`.gpx`, `.nmea`, `.xml`, `.json`, `.thm`, `.lrv`, `.srt`, `.txt`, `.DS_Store` and
  the like) are skipped with a warning instead, so that `process DCIM/100GOPRO/*` works. Zip files are
  uploaded as they are.
- Images are JPEG files (`.jpg`, `.jpeg`, `.jpe`; `.tif`, `.tiff`, `.pgm`, `.pnm` and `.36p` are processed as
  images too) with a capture time and a GPS position (or a GPS track to place them on). Videos need GPS
  of their own, or a GPX or NMEA track, or GPS that ExifTool can read. See [Geotag sources](#geotag-sources).

### The description file

`process` writes a JSON array with one entry per file: its capture time, position, direction and device, or an
`error` entry that says why it failed. `upload` reads it. The format is defined by the
[image description schema](../schema/image_description_schema.json); you can edit or generate the file yourself.

- Where `process` writes it: `IMPORT_PATH/mapillary_image_description.json` when the only import path is a
  directory. With several import paths, or a single file, it goes to STDOUT, with a warning. `--desc_path PATH`
  sets the path, and `-` means STDOUT.
- `upload` reads it from the same default place, and needs `--desc_path` otherwise (`-` reads STDIN).
- File names in it are absolute. `upload` uploads the entries without an error whose files are under the import
  paths it is given, so do not move the files between `process` and `upload`.
- `process` writes it before it fails, so a later `upload` uploads the files that did not fail.
- `upload` checks every entry without an `error` against the schema, and stops at one that does not match (exit
  code 15). Entries with an `error` are not checked and not uploaded, but keep their `filetype`: `upload`
  crashes on an error entry without one.

### Sequences and checks

`process` groups images into sequences: by folder, camera (make, model and serial number) and image size, sorted
by capture time. Images in different folders never share a sequence. A sequence is split where:

- the time between two images exceeds `--cutoff_time` (60 s),
- the distance between two images exceeds `--cutoff_distance` (100 m),
- it reaches 1000 images, 110 GB or 6 gigapixels.

Then each file is checked. Files that fail a check get an error entry and are not uploaded:

| Check                                   | Applies to      | Error                                                                    |
| --------------------------------------- | --------------- | ------------------------------------------------------------------------ |
| Within `--duplicate_distance` (3 m) of the last image kept, and within `--duplicate_angle` (10°) of its direction | images | `MapillaryDuplicationError`, which does not fail the command |
| Position (0, 0)                         | images, videos  | `MapillaryNullIslandError`                                               |
| Average speed above 400 km/h            | sequences, videos | `MapillaryCaptureSpeedTooFastError`                                    |
| GPS positions that jump back and forth  | sequences       | `MapillaryZigZagError` (turn off with `--skip_zigzag_check`)             |
| All GPS points within 10 m              | videos          | `MapillaryStationaryVideoError`                                          |
| No GPS points                           | videos          | `MapillaryVideoGPSNotFoundError`                                         |
| GPS points too far apart in time for the uploaded video to store | videos | `MapillaryGPSPointsTooFarApartError`; a GPS timestamp is probably wrong |
| Larger than 110 GB                      | videos          | `MapillaryFileTooLargeError`                                             |

## process_and_upload

```sh
mapillary_tools process_and_upload IMPORT_PATH [IMPORT_PATH ...] [OPTIONS]
```

Runs [`process`](#process) and then [`upload`](#upload), and takes the options of both.

```sh
mapillary_tools process_and_upload MY_CAPTURE_DIR MY_VIDEO_DIR/*.mp4 \
    --user_name my_profile \
    --organization_name work
```

Gotchas:

- It logs in first, before processing (see [`upload`](#upload) for profiles and prompts).
- If any file fails to process, nothing is uploaded and the command exits with code 6. With
  `--skip_process_errors`, the files that did not fail are uploaded.
- It writes no description file, unless you give `--desc_path`.
- Zip files in the import paths (from the [`zip`](#zip) command) are uploaded as they are.

## process

```sh
mapillary_tools process IMPORT_PATH [IMPORT_PATH ...] [OPTIONS]
```

Reads the capture time and GPS position of each image and video from the [geotag sources](#geotag-sources),
groups the images into sequences, runs the [checks](#sequences-and-checks), and writes the
[description file](#the-description-file). It uploads nothing, and it does not change your files unless you
give an `--overwrite_*` option.

| Option                                 | Default                       | Description                                                                                         |
| -------------------------------------- | ----------------------------- | --------------------------------------------------------------------------------------------------- |
| `--skip_subfolders`                    |                               | Read only the top level of each directory.                                                          |
| `--filetypes TYPES`                    | all                           | Comma-separated: `image`, `video`, or one type of video (`gopro`, `camm`, `blackvue`). Also `--file_types`. |
| `--skip_process_errors`                |                               | Exit 0 when some files fail. They still get an error entry and are not uploaded.                    |
| `--desc_path PATH`                     | see above                     | Where to write the description file. `-` for STDOUT.                                                |
| `--process_report_path PATH`           |                               | Write a JSON report of the files found and the unsupported files skipped.                           |
| `--geotag_source SOURCE`               | `native`, `exiftool_runtime`  | Where to read times and positions from. Repeatable. See [Geotag sources](#geotag-sources).          |
| `--geotag_source_path PATH`            |                               | The track or XML file for the sources that read one.                                                |
| `--video_geotag_source SOURCE`         |                               | Geotag sources for videos only. Repeatable.                                                         |
| `--interpolation_offset_time SECONDS`  | 0                             | Seconds added to capture times to find positions on a GPX, NMEA or video track.                     |
| `--interpolation_use_gpx_start_time`   |                               | Place the first image, or the start of a video, at the first point of the track.                    |
| `--offset_time SECONDS`                | 0                             | Seconds added to image capture times after geotagging. Does not move images.                        |
| `--offset_angle DEGREES`               | 0                             | Degrees added to image directions.                                                                  |
| `--no_file_time_as_capture_time`       |                               | Fail an image with a GPS position but no capture time, instead of giving it its file time. See the gotchas below. |
| `--interpolate_directions`             |                               | Point each image at the next one, instead of using the direction from EXIF.                         |
| `--cutoff_time`, `--cutoff_distance`   | 60 s, 100 m                   | Where to split sequences.                                                                           |
| `--duplicate_distance`, `--duplicate_angle` | 3 m, 10°                 | When an image counts as a duplicate of the last image kept. `--duplicate_angle 360` ignores direction. |
| `--skip_zigzag_check`                  |                               | Do not fail sequences whose GPS zig-zags.                                                           |
| `--device_make`, `--device_model`      |                               | Override the camera make and model.                                                                 |
| `--overwrite_all_EXIF_tags`            |                               | Write the processed time, position, direction and orientation into the EXIF of the images. `--overwrite_EXIF_time_tag`, `--overwrite_EXIF_gps_tag`, `--overwrite_EXIF_direction_tag` and `--overwrite_EXIF_orientation_tag` write one each. |
| `--num_processes N`                    | number of CPUs                | Worker processes. 0 or less turns multiprocessing off.                                              |

```sh
# Images and videos with their own GPS
mapillary_tools process MY_CAPTURE_DIR

# Images geotagged from a GPX track, with the camera clock 8 hours ahead of the GPS
mapillary_tools process MY_IMAGE_DIR \
    --geotag_source gpx --geotag_source_path track.gpx \
    --interpolation_offset_time -28800

# Write a report of what was found and skipped
mapillary_tools process MY_CAPTURE_DIR --process_report_path report.json
```

The process report (version 1) has `discovered_file_count`, `processed_file_count` (the files with a supported
extension, counted before processing: including those that fail, and those that `--filetypes` leaves out),
`skipped_file_count`, `skipped_files` with the name, category, reason code and extension of each unsupported file,
and `warnings`: one entry for each warning about a file that was still geotagged, with its `filename`, `type`,
`message` and `vars` (such as the durations of a `MapillaryGPXAlignmentWarning`, the `file_time` and
`capture_time` of a `MapillaryFileTimeWarning`, or the times of a `MapillaryGPXIgnoredWarning`, see
[Geotag sources](#geotag-sources)). An unsupported file named on the
command line is always reported. Only `process` and `process_and_upload` list warnings. The report is written before
processing starts, and again with the warnings once geotagging has run. It holds absolute file names, so treat it
as private.

Gotchas:

- The command exits with code 6 if any file fails, after writing the description file.
- A directory with both images and videos processes both. Use `--filetypes image` or `--filetypes video` to
  pick one.
- Processing a video folder after [`video_process`](#video_process) also finds the frames it wrote into
  `mapillary_sampled_video_frames`, so `process_and_upload` would upload both the videos and their frames. Pass
  the videos themselves, or move the frames away.
- `--offset_time` shifts the capture times after geotagging, and leaves positions alone.
  `--interpolation_offset_time` shifts them before they are placed on a track, so it moves the images too. Both
  change the capture time that is uploaded: to fix a camera clock against a GPX, use
  `--interpolation_offset_time` alone.
- An image within 3 m of the last image kept, and pointing within 10° of its direction, is left out as a duplicate
  (`--duplicate_distance`, `--duplicate_angle`). Images without a direction are compared by distance alone. So
  images taken less than 3 m apart, as when walking or stopped at a red light, are thinned out: of images 2 m
  apart, every other one is left out.
- The `--overwrite_*` options modify your original images.
- An image with a GPS position of its own but no capture time that any source can read gets the earlier of its
  file modification and creation times (on Linux, the modification time), with a warning: a
  `MapillaryFileTimeWarning` in the process report. A downloaded, exported or copied file has the time of the copy,
  and images written in one go get times within seconds of each other: a sequence of them is uploaded with the time
  of the copy, or fails as too fast (`MapillaryCaptureSpeedTooFastError`, which then says that the times are file
  times). With `--no_file_time_as_capture_time`, such an image fails instead. An image placed on a GPX or NMEA
  track always fails without a capture time.
- Images whose only date is a placeholder, or before 1970, fail. So do images whose EXIF GPS latitude or longitude
  has minutes or seconds above 60 (`MapillaryInvalidGPSCoordinateError`), with `exiftool_runtime` and
  `exiftool_xml` too (ExifTool reads 47° 75' as 48° 15'), unless a `gpx` or `nmea` source geotags them.

## Geotag sources

### --geotag_source

Sources are tried in order. A file that a source finds no GPS for, places outside its track, or cannot read
because ExifTool or an XML file is missing, goes to the next source. A video that a GPX or NMEA track missed, but a
later source geotags, such as its own GPS, gets a `MapillaryGPXIgnoredWarning` for each track that missed it: the
miss, that the track was ignored, and what geotagged the video (for images, only a warning is logged). If no source
geotags a file, it gets the error of the
last one that tried, with two exceptions: if a GPX or NMEA track missed the file, that miss is reported
(`MapillaryOutsideGPXTrackError`, which says by how much); and the rejection of a video's own GPS is kept over a
later "GPX file not found". Other errors end the search:
a track file that is not valid, or has no time that can be read, fails the files it was to geotag, even if a
later source could have. A video whose own GPS is rejected as empty or noisy, or an image whose EXIF GPS has minutes
or seconds above 60, goes on only to `gpx` and `nmea` sources.
Repeat the option or separate sources with commas. The default is `native`, then `exiftool_runtime`.

| Source                          | Images                                                     | Videos                                                                         |
| ------------------------------- | ---------------------------------------------------------- | ------------------------------------------------------------------------------ |
| `native`                        | EXIF                                                       | The GPS of the video: GoPro (GPMF), CAMM, BlackVue, and Novatek-based dashcams; for a 70mai dashcam, its GPS log (`GPSData*.txt`) in the folder of the video (see below) |
| `exif`                          | EXIF                                                       | Cannot read videos                                                             |
| `exiftool_runtime` (`exiftool`) | Runs ExifTool on the image                                 | Runs ExifTool on the video                                                     |
| `exiftool_xml`                  | Reads the output of `exiftool -X`, by default `%g.xml` beside the file | The same                                                           |
| `gpx`                           | Places images on the GPX track by capture time (needs `--geotag_source_path`) | Places the video on the GPX track (by default `%g.gpx` beside it) |
| `nmea`                          | The same, from an NMEA log                                 | The same, by default `%g.nmea`                                                 |
| `gopro`, `camm`, `blackvue`     | Places frames that `sample_video` took from a video on the GPS track of that video, whatever its type (needs `--geotag_source_path` to the video or its folder) | Cannot read videos |

`--geotag_source_path PATH` gives the file to every source that reads one. A source can also be given as a JSON
object, to set its own options:

```sh
mapillary_tools process MY_CAPTURE_DIR \
    --geotag_source '{"source": "gpx", "source_path": "track.gpx", "filetypes": ["image"]}' \
    --geotag_source native
```

The keys are `source`, `filetypes`, `source_path`, `pattern` (see below), `interpolation_offset_time` and
`interpolation_use_gpx_start_time`.

Gotchas:

- A file that no source is given for fails. For example, `--geotag_source exif` on a folder with videos fails the
  videos, and a source limited with `"filetypes": ["image"]` leaves the videos without one.
- `gpx` and `nmea` for images need a single track file, given with `--geotag_source_path`. Without it, the
  command stops (exit code 2) when an image reaches the source.
- The GPS log of a 70mai dashcam is in UTC on some cameras and 8 hours behind UTC on others. The names of the
  clips, which have the time of the camera's clock, tell which, if that clock is set to local time. A clip whose
  log can't be told fails with a warning, as do the clips of a clock set to UTC with a log 8 hours behind, except
  from about 60°E to 180°E: there they are taken as a log in UTC in a zone at UTC+8, and get times 8 hours early.
- Some 70mai cameras log whole sessions without GPS time. The clips of such a session are timed by the camera's
  clock in their names, set by the clips with GPS time in the same logs, so they are placed to within a few
  seconds. Only clips with GPS time within 3 days by that clock, which agree on it, set it: without them, as
  after the clock was reset or changed, the clips fail with a warning. A change of the clock with the clips with
  GPS time all on one side of it is not noticed, and the clips on the other side are off by the change.

### --video_geotag_source

Geotag sources for videos only. They are tried before the `--geotag_source` sources, which then geotag the images
and the videos left. If `--geotag_source` is not given, images (including the frames that `video_process` samples)
are still geotagged by the default sources.

| Source                                | Reads                                                         | Default pattern |
| ------------------------------------- | ------------------------------------------------------------- | --------------- |
| `native` (`video`)                    | The GPS of the video, in any format that `native` reads       | none            |
| `gopro`, `camm`, `blackvue`           | The GPS of the video, only in videos of that type             | none            |
| `gpx`                                 | A GPX file                                                    | `%g.gpx`        |
| `nmea`                                | An NMEA log                                                   | `%g.nmea`       |
| `exiftool_xml`                        | An XML file written by `exiftool -X`                          | `%g.xml`        |
| `exiftool_runtime`                    | Runs ExifTool on the video, or on the file the pattern names  | `%f`            |

The pattern names the file to read, starting from the video file name: `%f` is the full name (`foo.mp4`), `%g`
the name without extension (`foo`), and `%e` the extension (`.mp4`). A relative pattern is relative to the folder
of the video. Whether a pattern is case-sensitive depends on the file system: `%g.gpx` finds `foo.GPX` on Windows
and, by default, on macOS, but not on Linux.

```sh
# foo.mp4 is geotagged from foo.gpx beside it
mapillary_tools process VIDEO_DIR --video_geotag_source gpx

# Stitched Insta360 videos: try a GPX first, then the GPS of the original .insv in the parent folder
mapillary_tools process VIDEO_DIR \
    --video_geotag_source gpx \
    --video_geotag_source '{"source": "exiftool_runtime", "pattern": "../%g.insv"}'
```

Gotchas:

- `gopro`, `camm` and `blackvue` fail videos of another type, and say so.
- `--geotag_source_path` overrides the patterns of `gpx` and `nmea`, also those given in JSON: every video is
  then placed on that one track.

### GPX and NMEA tracks

Images are placed on the track by their capture time; videos by the times of their frames.

- Only GPX track points (`<trkpt>`) are read: routes and waypoints are not. Points without a `<time>` are left out.
  A GPX file in which no track point has a time that can be read fails as `MapillaryInvalidGPXError`, which
  says why, as does a file that is not valid GPX. If only some times cannot be read, those points are left
  out with a warning.
- NMEA logs need GGA sentences, for the position and time of each fix, and RMC sentences, for the date.
  Malformed sentences are skipped with a warning.
- Files outside the track fail with `MapillaryOutsideGPXTrackError`: images captured before the track starts,
  after it ends, or in a gap of more than an hour between two points (such as between two trips in one file).
  Set `MAPILLARY_TOOLS_MAX_GPX_GAP_SECONDS` to allow longer gaps.
- GPS loggers, such as the Mapillary apps, start a new GPX track segment (`<trkseg>`) where they lost the GPS.
  `process` keeps such a gap inside a video in its description (`MAPGPSTrackGaps`), where the next segment starts
  more than 5 seconds (`MAPILLARY_TOOLS_MAX_GPX_SEGMENT_GAP_SECONDS`) after the previous one ends, with no point
  of another segment in between. Where the start or the end of the video falls in such a gap, the fixes on its far
  side are left out, and the video has no position until the first fix after the gap (or after the last one before
  it). The track of a video without a GPS clock that lasts twice as long as the video or more may be that of a
  timelapse, and keeps no gap.
  `upload` uploads such a video in pieces, one sequence for each part of the track between the gaps, cut from the
  video at its keyframes, without re-encoding it and without the video in the gaps. A part that fails a check of
  `process`, such as the stationary check, is left out. A video that cannot be cut, or whose keyframes are so far
  apart that the pieces would upload more than the whole video, is uploaded whole, as one sequence. Sampling
  (`video_process`) still places frames across these gaps.
- If the camera and GPS clocks differ, `--interpolation_offset_time N` adds N seconds to the capture times before
  placing them. It moves videos geotagged from a track too: in a folder with images and videos, an offset that
  fixes the image camera clock can push the videos off their tracks. Process the images alone with
  `--filetypes image`.
- `--interpolation_use_gpx_start_time` places the first image, or the start of each video, at the first point of
  the track (then the offset applies). Like the offset, it shifts the capture times of the images.

How a track is lined up with a video:

- A video with GPS of its own is synced to the track by its GPS clock, and in `process` the track is cut to the
  video.
- A video without a GPS clock of its own is assumed to start with the track, in `process` and in every kind of
  sampling, unless `video_process` is given its start time with `--video_start_time`. Its creation time,
  which comes from the camera's clock, is never used to place a track.
- When such a track lasts more than a minute longer or shorter than the video (and a longer one more than 1.5
  times as long), a `MapillaryGPXAlignmentWarning` says so: trim the track to the video, or sample the video
  with `video_process` and `--video_start_time`. The track of a timelapse is expected to last longer, and is
  uploaded whole. With `--interpolation_offset_time`, which places the video along the track, nothing is warned.
- `video_process` refuses a track that runs on past the end of the video for longer than the video lasts (more
  than twice as long as the video spans at `--video_duration_ratio`), as the video could start anywhere along
  it: `MapillaryGPXVideoStartUnknownError`, exit code 7. `--video_start_time` or `--interpolation_offset_time`
  places the video instead. The error says which option to use, and for a track shorter than a day, prints its
  start. With `--video_geotag_source gpx`, interval sampling writes the frames without positions instead, which
  then fail, and only logs the refusal as a warning. `--interpolation_use_gpx_start_time` refuses such a track too.
- `process` uploads a long track with the warning, as that of a timelapse, but refuses a track of a day or more
  (a log of several trips) unless the video lasts more than half as long.
- In `video_process`, give a timelapse without a GPS clock of its own (no GPS, or GPS positions without
  timestamps) `--video_duration_ratio`: the seconds of capture per second of video, such as 60 for one frame
  every 2 seconds played at 30 frames per second. It paces the capture times of the frames, in interval and in
  distance sampling, and for a camera that stamps its creation time at the end of the recording, it places the
  start that many times the video's duration before it. A Ricoh Theta X dates the first of its GPS positions by
  the GPS time of its fix, which places the start, and the ratio paces the rest.

### ExifTool

[ExifTool](https://exiftool.org/) reads GPS from many cameras that `native` does not. It is optional: install it
with [install_exiftool](#install_exiftool), or put it on the `PATH`, or set `MAPILLARY_TOOLS_EXIFTOOL_PATH`.
mapillary_tools runs, in this order:

1. `MAPILLARY_TOOLS_EXIFTOOL_PATH`, if it is set and not empty
2. the ExifTool that `install_exiftool` installed
3. `exiftool` on the `PATH`

mapillary_tools never downloads ExifTool by itself: only `install_exiftool` does.

Gotchas:

- Without ExifTool, files that `native` cannot read fail with `MapillaryExiftoolNotFoundError`, which may hide
  that they have no GPS at all.
- GPS points that ExifTool reads with a time more than an hour (`MAPILLARY_TOOLS_MAX_GPX_GAP_SECONDS`) from the
  rest of the track, such as a stale first fix of a dashcam, are left out with a warning.

## upload

```sh
mapillary_tools upload IMPORT_PATH [IMPORT_PATH ...] [--desc_path PATH] [OPTIONS]
```

Uploads the images (as sequences), videos and zip files under the import paths, using the
[description file](#the-description-file) that `process` wrote.

| Option                       | Default       | Description                                                                                       |
| ---------------------------- | ------------- | ------------------------------------------------------------------------------------------------- |
| `--desc_path PATH`           | see above     | The description file. `-` for STDIN.                                                              |
| `--user_name PROFILE`        |               | The profile to upload with (see [`authenticate`](#authenticate)).                                 |
| `--organization_key ID`      |               | Upload to the organization with this ID.                                                          |
| `--organization_name NAME`   |               | Upload to the organization saved under NAME in the profile. With `--organization_key ID`, save the ID under NAME. |
| `--num_upload_workers N`     | 4             | Concurrent image uploads.                                                                         |
| `--reupload`                 |               | Upload again what was uploaded before.                                                            |
| `--dry_run`                  |               | Write the uploads to a local folder instead of Mapillary (for testing). Also `--dryrun`.          |
| `--noresume`                 |               | Start interrupted uploads from the beginning.                                                     |
| `--nofinish`                 |               | Upload without finishing: nothing appears on Mapillary (for testing).                             |
| `--delete_after_upload`      |               | Delete the uploaded files once their uploads finished. **Deleted files cannot be restored** (see below). |

```sh
mapillary_tools process MY_CAPTURE_DIR
mapillary_tools upload MY_CAPTURE_DIR --user_name my_profile

# Save the organization ID under the name "work" once (or with authenticate), then use the name
mapillary_tools upload MY_CAPTURE_DIR --organization_key 1234567890 --organization_name work
mapillary_tools upload MY_CAPTURE_DIR --organization_name work
```

Gotchas:

- With no profile yet, it asks you to log in. With several profiles, it asks which one, unless you give
  `--user_name`. When it cannot prompt (no terminal, or `MAPILLARY_TOOLS_PROMPT_DISABLED=YES`), it fails instead.
- Image sequences, videos and zip files already uploaded from this computer are skipped. Files are looked up one
  by one: a sequence is skipped when all its images were uploaded, also as part of a larger sequence, and a
  sequence with one image added is uploaded whole again. A video or zip file is recognized by its file alone, even
  if a video's track changed or the file was renamed. The upload history is kept on this computer only.
  `--dry_run` neither reads nor writes it.
- To look a file up, `upload` compares its size with the sizes of the files uploaded before. Only when one
  matches does it read the file's fingerprint: 64 KiB from its start, middle and end. Files uploaded with earlier
  versions were recorded by checksum instead, so they are not found, and are uploaded once more.
- A file of the same size as an uploaded file that differs from it only outside these three blocks is taken as
  uploaded. Captures from cameras don't differ that way; `--reupload` uploads such a file anyway, and
  `--reupload --noresume` such a video (see below).
- An interrupted upload resumes where it stopped the next time you upload the same files. A video is not read
  whole to find its interrupted upload, which is keyed by the fingerprint of the video, where its frames are in it,
  and the track uploaded with it: `upload` reads it once, while uploading it. A video changed in place outside the
  three blocks, with its frames where they were, is taken as the one uploaded before: its interrupted upload
  resumes with the bytes uploaded before the change, and `--reupload` finishes its earlier upload again. Specify
  `--noresume` to upload it from the start. Interrupted video uploads of earlier versions start over, and so do
  those of a video edited in other ways since, even only in metadata that is not uploaded.
- `--organization_key` takes a numeric ID. Organization names are 2 to 32 letters, digits, `-` and `_`, starting
  with a letter, and are case-sensitive. Saving a name again with another ID replaces it.
- An image that fails to upload fails its whole sequence. A file that fails to read, such as one on a drive that was
  removed, fails the same way, also while it is uploaded. The other sequences, videos and zip files carry on, and
  the command still exits with code 0: check the upload summary. Connection errors, time-outs, authorization
  errors, other HTTP errors and unexpected API responses stop the command (exit codes 12, 13, 14, 16 and 17).
- An import path that is gone, such as a file deleted or moved since `process`, is skipped with an error, and
  the files of the others are uploaded. The upload summary counts the import paths skipped. The command stops
  (exit code 3) only when none of them is found.
- With `MAPILLARY_TOOLS_MAX_VIDEO_UPLOAD_SIZE` set (it is not by default), a video whose upload would be larger is
  uploaded in pieces of about equal length, one sequence for each, cut at its keyframes from its first GPS point to its
  last, without re-encoding it; so is a part of its track between gaps (see [GPX and NMEA tracks](#gpx-and-nmea-tracks)).
  A video that cannot be cut, or whose keyframes are so far apart that its pieces would upload a tenth more than it, is
  uploaded whole, with a warning.
- Uploading a folder of zip files also needs a description file: pass the one of the zipped images with
  `--desc_path`.
- `--delete_after_upload` deletes each image, video and zip file once Mapillary has confirmed that its upload
  finished: an image when its whole sequence has, and a video uploaded in pieces when all its pieces have, in the
  same run. **Files will be automatically deleted after they are uploaded.
  If something goes wrong, the original files cannot be restored.** It keeps the files that fail to process or
  upload, the files skipped as uploaded before (as found in the upload history), and the files that are not
  uploaded themselves, such as GPX tracks and the description file. It deletes nothing with `--dry_run` or
  `--nofinish`. A file that cannot be deleted is kept with a warning, and does not fail the upload.

## sample_video

```sh
mapillary_tools sample_video VIDEO_IMPORT_PATH [IMPORT_PATH] [OPTIONS]
```

Extracts frames from each video, with FFmpeg, as JPEG images with their capture time and, when known, their
position in EXIF.
By default it takes one frame every 3 m along the GPS track of the video (distance sampling). The frames of
`VIDEO_DIR/sub/foo.mp4` go into `IMPORT_PATH/sub/foo.mp4/`. `IMPORT_PATH` defaults to
`VIDEO_IMPORT_PATH/mapillary_sampled_video_frames` (beside the video, for a single video).

| Option                              | Default | Description                                                                                       |
| ----------------------------------- | ------- | ------------------------------------------------------------------------------------------------- |
| `--video_sample_distance METERS`    | 3       | Distance between frames. `-1` turns distance sampling off.                                        |
| `--video_sample_interval SECONDS`   |         | Time between frames, with `--video_sample_distance -1`.                                           |
| `--video_start_time TIME`           |         | Start time of the videos without a GPS clock, in ISO 8601 with a UTC offset (`2025-03-14T08:00:30+01:00`, or `2025-03-14T07:00:30Z` in UTC), or in UTC as `YYYY_MM_DD_HH_MM_SS_sss`. Sets the capture times of the frames; in `video_process`, also places the video on a GPX track. |
| `--video_duration_ratio RATIO`      | 1       | Seconds of capture per second of video, for a timelapse without a GPS clock.                      |
| `--skip_subfolders`                 |         | Read only the top level of `VIDEO_IMPORT_PATH`.                                                   |
| `--rerun`                           |         | Delete the frames of earlier runs and sample again.                                               |
| `--skip_sample_errors`              |         | Exit 0 when some videos fail to sample.                                                           |

Gotchas:

- FFmpeg (`ffmpeg` and `ffprobe`) must be installed, or set `MAPILLARY_TOOLS_FFMPEG_PATH` and
  `MAPILLARY_TOOLS_FFPROBE_PATH`.
- `sample_video` reads the GPS of the videos with the built-in readers only: not with ExifTool, nor from a GPX
  or NMEA track. For those, use [`video_process`](#video_process) with a geotag source.
- A video that was sampled before is skipped, even if the options changed. Give `--rerun` to sample it again.
- Distance sampling needs a GPS track: a video without one fails. Videos that fail do not stop the others; the
  command fails at the end, unless `--skip_sample_errors` is given.
- `--video_start_time` applies to every video in the command. To place several videos on one GPX track, run the
  command once for each video.
- An ISO 8601 `--video_start_time` needs a UTC offset: a time without one is refused. For a camera whose clock
  has no time zone and records local time, such as GoPro MAX, give the offset of that clock, such as `+01:00` for
  Central European Time; `Z` only if the clock is set to UTC.

## video_process

```sh
mapillary_tools video_process VIDEO_IMPORT_PATH [IMPORT_PATH] [OPTIONS]
```

Runs [`sample_video`](#sample_video), then [`process`](#process) on the frames, and takes the options of both,
but `--no_file_time_as_capture_time`: the frames get their times from the video, never from the files.
The description file goes into `IMPORT_PATH` by default.

```sh
# One frame every 5 m
mapillary_tools video_process VIDEO_DIR MY_FRAMES --video_sample_distance 5

# A video without GPS, along a GPX track, starting at a known time
mapillary_tools video_process MY_VIDEO.mp4 \
    --geotag_source gpx --geotag_source_path track.gpx \
    --video_start_time 2025-03-14T08:00:30+01:00
```

Gotchas:

- It processes the frames only, never the videos. It prints a warning that it sets `--filetypes image`.
- If some videos fail to sample, it still processes the frames of the others, then fails (exit code 7, or 6
  if frames failed to process as well).
  `--skip_sample_errors` skips those videos. Errors in processing the frames are skipped with
  `--skip_process_errors`.
- Unlike `process`, it does not look for a track beside each video by the default pattern: without
  `--geotag_source_path`, give the pattern, as in
  `--video_geotag_source '{"source": "gpx", "pattern": "%g.gpx"}'`.
- The frames go through the duplicate check of `process`: frames within 3 m of the last frame kept, in about the
  same direction, are left out. With `--video_sample_distance` below 3 m, or `--video_sample_interval` while moving
  slowly, give a smaller `--duplicate_distance` too to keep them all.

## video_process_and_upload

```sh
mapillary_tools video_process_and_upload VIDEO_IMPORT_PATH [IMPORT_PATH] [OPTIONS]
```

Runs [`video_process`](#video_process), then uploads the frames. It takes the options of both.

Gotchas:

- If any video fails to sample, nothing is uploaded, unless `--skip_sample_errors` is given.
- As with `process_and_upload`, it logs in first and writes no description file unless `--desc_path` is given.
- It does not take `--delete_after_upload`: it uploads the frames, not the videos.

## authenticate

```sh
mapillary_tools authenticate [--user_name PROFILE] [OPTIONS]
```

Logs in to Mapillary and saves the credentials as a profile in the config file
(a file in `~/.config/mapillary/configs/`, or the file that `MAPILLARY_CONFIG_PATH` names). It lists the existing profiles first, with the
organization names saved in each. It also saves and deletes the organization names of a profile.

| Option                       | Description                                                                         |
| ---------------------------- | ----------------------------------------------------------------------------------- |
| `--user_name PROFILE`        | The profile name: a local name of your choice, not necessarily your Mapillary user name. |
| `--user_email`, `--user_password` | Log in without prompts.                                                         |
| `--jwt TOKEN`                | Save a user access token instead of logging in.                                     |
| `--delete`                   | Delete the profile, or with `--organization_name NAME`, only that saved name.       |
| `--organization_key ID`      | With `--organization_name NAME`, save the organization ID under NAME in the profile. |
| `--organization_name NAME`   | The organization name to save, or with `--delete`, to delete.                       |

```sh
mapillary_tools authenticate --user_name my_profile
mapillary_tools authenticate --user_name my_profile --delete
mapillary_tools authenticate --user_name my_profile --organization_key 1234567890 --organization_name work
mapillary_tools authenticate --user_name my_profile --organization_name work --delete
```

Gotchas:

- Authenticating an existing profile again replaces its credentials, and keeps its saved organization names.
- Saving an organization name does not log an existing profile in again, unless `--jwt`, `--user_email` or
  `--user_password` is given. It checks the profile's token and looks up the organization ID on Mapillary, so it
  needs a connection. A new profile logs in first.
- Without a terminal, or with `MAPILLARY_TOOLS_PROMPT_DISABLED=YES`, give everything as options: missing values
  are an error instead of a prompt.

## check_upload_history

```sh
mapillary_tools check_upload_history IMPORT_PATH [IMPORT_PATH ...] [--desc_path PATH]
```

Tells whether the processed image sequences, videos and zip files were uploaded from this computer before. Takes
the same import paths and description file as `upload`, and prints a JSON array with one entry per sequence,
video or zip file: its file type, sequence UUID, an empty `sequence_md5sum` (no checksum is computed; kept for
compatibility), file names, `already_uploaded_filenames`, and `already_uploaded`, which is true only when all its
files are in the history. Files are looked up as `upload` looks them up, so `upload` skips the entries reported
as uploaded. A file is read only when a file of the same size was uploaded, and then only for its fingerprint.

It reads only the local upload history: it needs no login, makes no network requests, and changes nothing but
the index of the upload history, which it brings up to date to look files up faster.
Uploads from another computer, or with `--dry_run`, are not in it.

## zip

```sh
mapillary_tools zip IMPORT_PATH ZIP_DIR [--desc_path PATH]
```

Writes each processed image sequence under `IMPORT_PATH` into a zip file in `ZIP_DIR`, with the metadata in the
images. `upload` uploads zip files as they are, so they can be uploaded later. Reads the description file like
`upload`.

```sh
mapillary_tools process MY_IMAGE_DIR
mapillary_tools zip MY_IMAGE_DIR MY_ZIPS
mapillary_tools upload MY_ZIPS --desc_path MY_IMAGE_DIR/mapillary_image_description.json
```

## install_exiftool

```sh
mapillary_tools install_exiftool [--force]
```

Downloads the ExifTool release that this version of mapillary_tools pins, checks its SHA-256 checksum, installs it
in the user data folder (or `MAPILLARY_TOOLS_EXIFTOOL_INSTALL_DIR`) and prints the path of the executable. Then
`process` and the other commands run it (see [ExifTool](#exiftool)).

- Outside Windows, it installs the Perl distribution, which runs with the Perl on the `PATH`. On Windows, it installs
  the Windows executable.
- Nothing is downloaded if that version is installed already, unless `--force` is given, which installs it again.
- Each ExifTool version is installed in its own folder, `exiftool-VERSION`. Installing removes the other versions
  that `install_exiftool` installed, and nothing else. After upgrading to a mapillary_tools version that pins another
  ExifTool release, run `install_exiftool` again: until then, the ExifTool on the `PATH` runs.

## Exit codes

| Code | Meaning                                                                       |
| ---- | ----------------------------------------------------------------------------- |
| 0    | Success, including when errors were skipped with `--skip_*_errors`. `upload` also exits 0 when some files failed to upload |
| 1    | Unexpected error, logged with its traceback                                   |
| 2    | Invalid option or option value                                                |
| 3    | Import path or description file not found                                     |
| 4    | The description file is not valid JSON                                        |
| 6    | Some files failed to process                                                  |
| 7    | Some videos failed to sample                                                  |
| 8    | FFmpeg not found, or ExifTool failed to install                               |
| 12   | Connection error during upload                                                |
| 13   | Upload timed out                                                              |
| 14   | Not authorized: log in again with `authenticate`                              |
| 15   | An entry of the description file does not match the schema                    |
| 16   | HTTP error from the Mapillary API                                             |
| 17   | Unexpected response from the Mapillary API                                    |
| 130  | Interrupted                                                                   |

## Environment variables

| Variable                                   | Default                       | Description                                                  |
| ------------------------------------------ | ----------------------------- | ------------------------------------------------------------ |
| `MAPILLARY_CONFIG_PATH`                    | a file in `~/.config/mapillary/configs/` | The config file with the profiles: a file path, not a folder. |
| `MAPILLARY_TOOLS_PROMPT_DISABLED`          | `NO`                          | `YES` to never prompt, and fail instead.                     |
| `MAPILLARY_TOOLS_EXIFTOOL_PATH`            | not set                       | The ExifTool executable. See [ExifTool](#exiftool).          |
| `MAPILLARY_TOOLS_EXIFTOOL_INSTALL_DIR`     | in the user data folder       | Where `install_exiftool` installs ExifTool.                  |
| `MAPILLARY_TOOLS_FFMPEG_PATH`, `MAPILLARY_TOOLS_FFPROBE_PATH` | `ffmpeg`, `ffprobe` | The FFmpeg executables.                                  |
| `MAPILLARY_TOOLS_MAX_GPX_GAP_SECONDS`      | 3600                          | The longest gap in a GPX or NMEA track that files can be placed in, and how far from the rest of a track ExifTool points can be. |
| `MAPILLARY_TOOLS_MAX_GPX_SEGMENT_GAP_SECONDS` | 5                         | The longest time between two segments of a GPX track inside a video that `process` keeps no gap for. |
| `MAPILLARY_UPLOAD_HISTORY_PATH`            | in the user data folder       | Where the upload history is kept.                            |
| `MAPILLARY_TOOLS_MAX_VIDEO_UPLOAD_SIZE`    | `INF`                         | The largest upload of a video as one sequence: a larger one is uploaded in pieces (see [`upload`](#upload)). A size with a unit, `B`, `K`, `M` or `G` (powers of 1024), such as `32G`, of at least `1G`: a smaller one is raised to it, with a warning. `INF` for no limit. |
| `MAPILLARY_TOOLS_MAX_SEQUENCE_LENGTH`      | 1000                          | The most images in a sequence.                               |
| `MAPILLARY_TOOLS_MAX_CAPTURE_SPEED_KMH`    | 400                           | The fastest average speed that passes the speed check.       |
| `MAPILLARY_TOOLS_IMAGE_DESCRIPTION_FILENAME` | `mapillary_image_description.json` | The default name of the description file.            |
| `MAPILLARY_TOOLS_SAMPLED_VIDEO_FRAMES_FILENAME` | `mapillary_sampled_video_frames` | The default folder name for video frames.            |

The defaults of some options can also be set by environment variables, such as `MAPILLARY_TOOLS_CUTOFF_TIME`,
`MAPILLARY_TOOLS_CUTOFF_DISTANCE`, `MAPILLARY_TOOLS_DUPLICATE_DISTANCE`, `MAPILLARY_TOOLS_DUPLICATE_ANGLE` and
`MAPILLARY_TOOLS_VIDEO_SAMPLE_DISTANCE`.
