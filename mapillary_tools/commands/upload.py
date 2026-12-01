# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the BSD license found in the
# LICENSE file in the root directory of this source tree.

import inspect

from .. import constants
from ..authenticate import fetch_user_items
from ..upload import upload
from .process import bold_text


class Command:
    name = "upload"
    help = "Upload processed data to Mapillary"

    @staticmethod
    def add_common_upload_options(group):
        group.add_argument(
            "--user_name",
            help="The Mapillary user account to upload to.",
            required=False,
        )
        group.add_argument(
            "--organization_key",
            help="The Mapillary organization ID to upload to. Add --organization_name NAME to save the ID under NAME in the user profile.",
            default=None,
            required=False,
        )
        group.add_argument(
            "--organization_name",
            help="Upload to the organization saved under this name in the user profile. To save a name, give it with the organization ID: --organization_key ID --organization_name NAME. Names are 2 to 32 letters, numbers, hyphens and underscores, starting with a letter.",
            default=None,
            required=False,
        )
        group.add_argument(
            "--num_upload_workers",
            help="Number of concurrent upload workers for uploading images. [default: %(default)s]",
            default=constants.MAX_IMAGE_UPLOAD_WORKERS,
            type=int,
            required=False,
        )
        group.add_argument(
            "--reupload",
            help="Re-upload data that has already been uploaded.",
            action="store_true",
            default=False,
            required=False,
        )
        group.add_argument(
            "--dry_run",
            "--dryrun",
            help="[DEVELOPMENT] Simulate upload by sending data to a local directory instead of Mapillary servers. Uses a temporary directory by default unless specified by MAPILLARY_UPLOAD_ENDPOINT environment variable.",
            action="store_true",
            default=False,
            required=False,
        )
        group.add_argument(
            "--nofinish",
            help="[DEVELOPMENT] Upload data without finalizing. The data will NOT be stored permanently or appear on the Mapillary website.",
            action="store_true",
            default=False,
            required=False,
        )
        group.add_argument(
            "--noresume",
            help="[DEVELOPMENT] Start upload from the beginning, ignoring any previously interrupted upload sessions.",
            action="store_true",
            default=False,
            required=False,
        )

    def add_basic_arguments(self, parser, delete_after_upload: bool = True):
        group = parser.add_argument_group(bold_text("UPLOAD OPTIONS"))
        group.add_argument(
            "--desc_path",
            help=f'Path to the description file with processed image and video metadata (from process command). Use "-" for STDIN. [default: {{IMPORT_PATH}}/{constants.IMAGE_DESCRIPTION_FILENAME}]',
            default=None,
            required=False,
        )
        Command.add_common_upload_options(group)
        if delete_after_upload:
            group.add_argument(
                "--delete_after_upload",
                help="Delete each image, video and zip file from the disk once Mapillary has confirmed that its upload finished. An image is deleted only when its whole sequence has finished, and a video uploaded in pieces only when all its pieces have. Kept: files that fail to process or upload, files skipped because the upload history says they were uploaded before, and files that are not uploaded themselves, such as GPX tracks and the description file. Nothing is deleted with --dry_run or --nofinish. WARNING: Files will be automatically deleted after they are uploaded. If something goes wrong, the original files cannot be restored.",
                action="store_true",
                default=False,
                required=False,
            )

    def run(self, vars_args: dict):
        if "user_items" not in vars_args:
            user_items_args = {
                k: v
                for k, v in vars_args.items()
                if k in inspect.getfullargspec(fetch_user_items).args
            }
            vars_args["user_items"] = fetch_user_items(**user_items_args)

        upload(
            **{
                k: v
                for k, v in vars_args.items()
                if k in inspect.getfullargspec(upload).args
            }
        )
