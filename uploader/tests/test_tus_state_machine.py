"""Stateful property test of the tus upload lifecycle.

Hypothesis drives random sequences of tus requests and clock jumps against one
account's uploads and checks them against a model of what the protocol promises:
the bytes the server accepted, in order, and nothing else. After every step the
offset each open upload reports, the bytes on disk and the model agree, and no
upload directory exists without an open upload.

HYPOTHESIS_PROFILE=thorough runs many more and longer programs than the default ``ci``.
"""

import base64
import hashlib
import os
import shutil
import tempfile
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import cast
from unittest.mock import patch

from django.conf import settings as django_settings
from django.db import transaction
from django.db.models import F
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule, run_state_machine_as_test

from files.models import Media
from files.tasks import cleanup_orphaned_uploads
from uploader import tus
from uploader.models import UploadSession
from users.models import User

PROFILES = {
    "ci": settings(
        max_examples=40,
        stateful_step_count=25,
        deadline=None,
        database=None,
        print_blob=True,
        suppress_health_check=[HealthCheck.too_slow],
    ),
    "thorough": settings(
        max_examples=600,
        stateful_step_count=60,
        deadline=None,
        database=None,
        print_blob=True,
        suppress_health_check=[HealthCheck.too_slow],
    ),
}

RETENTION = timedelta(hours=24)
# No sum of these equals RETENTION, so an upload is never idle for exactly the retention period,
# where the result would depend on the milliseconds the requests themselves took.
CLOCK_STEPS = (timedelta(hours=5), timedelta(hours=13), timedelta(hours=25))
# Uploads take several chunks, so programs spend most steps on partly sent uploads.
MIN_LENGTH = 4
MAX_LENGTH = 24
MAX_CHUNK = 6
MAX_UPLOADS = 4
# Rules pick an upload by its position among the uploads they apply to, so every draw is usable
# and a counterexample shrinks to the first one.
INDEX = st.integers(min_value=0, max_value=MAX_UPLOADS - 1)
# Several reads per request body, so an oversize body is refused after some of it was written.
READ_SIZE = 4
TUS_HEADERS = {"HTTP_TUS_RESUMABLE": "1.0.0"}
OFFSET_TYPE = "application/offset+octet-stream"
FINGERPRINT = "b" * 64


class State(StrEnum):
    """What the protocol says an upload is; each value but REAPED is the stored status."""

    OPEN = "open"
    COMPLETE = "complete"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    REAPED = "reaped"


@dataclass
class Upload:
    url: str
    uuid: str
    length: int
    accepted: bytearray = field(default_factory=bytearray)
    state: State = State.OPEN
    idle: timedelta = timedelta(0)
    media_url: str = ""

    @property
    def stale(self):
        return self.state is State.OPEN and self.idle > RETENTION

    @property
    def remaining(self):
        return self.length - len(self.accepted)


def upload_rows():
    return UploadSession.objects  # pyright: ignore[reportAttributeAccessIssue]


def media_rows():
    return Media.objects  # pyright: ignore[reportAttributeAccessIssue]


def pick(uploads, index):
    return uploads[index % len(uploads)]


def sha256(data):
    return hashlib.sha256(data).hexdigest()


class TusUploadMachine(RuleBasedStateMachine):
    def __init__(self):
        super().__init__()
        self.media_root = tempfile.mkdtemp()
        self.overrides = ExitStack()
        self.overrides.enter_context(override_settings(MEDIA_ROOT=self.media_root, ORPHANED_UPLOAD_CLEANUP_HOURS=24))
        self.overrides.enter_context(patch.object(Media, "media_init", return_value=None))
        self.overrides.enter_context(patch.object(tus, "READ_SIZE", READ_SIZE))
        self.savepoint = transaction.savepoint_create()
        self.created: list[Upload] = []
        self.media_pks: set[int] = set()
        self.client = Client()
        try:
            owner = User.objects.create_user(username="owner", email="owner@example.org")  # pyright: ignore[reportAttributeAccessIssue]
            owner.advancedUser = True
            owner.save()
            self.client.force_login(owner)
        except BaseException:
            # Hypothesis calls teardown only for a machine that was built.
            self.teardown()
            raise

    def teardown(self):
        transaction.savepoint_rollback(self.savepoint)
        self.overrides.close()
        shutil.rmtree(self.media_root, ignore_errors=True)

    def send(self, method, url, body=b"", **headers) -> HttpResponse:
        return cast(HttpResponse, self.client.generic(method, url, body, **TUS_HEADERS, **headers))  # pyright: ignore[reportArgumentType]

    def send_patch(self, upload, claimed, body):
        # The test client drops the content type of an empty body unless it is passed as a header.
        return self.send(
            "PATCH",
            upload.url,
            body,
            CONTENT_TYPE=OFFSET_TYPE,
            content_type=OFFSET_TYPE,
            HTTP_UPLOAD_OFFSET=str(claimed),
        )

    def chunks_root(self):
        return os.path.join(self.media_root, django_settings.CHUNKS_DIR)

    def uploads_root(self):
        return os.path.join(self.media_root, django_settings.UPLOAD_DIR)

    def data_file(self, upload):
        return os.path.join(self.chunks_root(), upload.uuid, "data")

    def disk_bytes(self, upload):
        try:
            with open(self.data_file(upload), "rb") as data:
                return data.read()
        except FileNotFoundError:
            return None

    def opened(self):
        return [upload for upload in self.created if upload.state is State.OPEN]

    def unreaped(self):
        return [upload for upload in self.created if upload.state is not State.REAPED]

    def ended(self):
        return [upload for upload in self.created if upload.state is not State.OPEN]

    @staticmethod
    def entries(root):
        return set(os.listdir(root)) if os.path.isdir(root) else set()

    @precondition(lambda self: len(self.opened()) < MAX_UPLOADS)
    @rule(length=st.integers(min_value=MIN_LENGTH, max_value=MAX_LENGTH))
    def create(self, length):
        metadata = ",".join(
            f"{key} {base64.b64encode(value.encode()).decode()}"
            for key, value in {"filename": "clip.mp4", "fingerprint": FINGERPRINT}.items()
        )
        response = self.send(
            "POST", reverse("uploader:tus"), HTTP_UPLOAD_LENGTH=str(length), HTTP_UPLOAD_METADATA=metadata
        )
        assert response.status_code == 201, response.content
        url = response["Location"]
        upload = Upload(url=url, uuid=url.rstrip("/").rsplit("/", 1)[-1], length=length)
        self.created.append(upload)

    @precondition(lambda self: self.opened())
    @rule(index=INDEX, chunk=st.binary(min_size=1, max_size=MAX_CHUNK))
    def patch_valid_chunk(self, index, chunk):
        upload = pick(self.opened(), index)
        self.patch(upload, len(upload.accepted), chunk[: upload.remaining])

    @precondition(lambda self: self.opened())
    @rule(index=INDEX, filler=st.binary(min_size=1, max_size=1))
    def finalize(self, index, filler):
        upload = pick(self.opened(), index)
        self.patch(upload, len(upload.accepted), filler * upload.remaining)

    @precondition(lambda self: self.opened())
    @rule(
        index=INDEX,
        behind=st.booleans(),
        distance=st.integers(min_value=1, max_value=MAX_LENGTH),
        chunk=st.binary(min_size=1, max_size=MAX_LENGTH),
    )
    def patch_wrong_offset(self, index, behind, distance, chunk):
        started = [upload for upload in self.opened() if upload.accepted]
        if behind and started:
            upload = pick(started, index)
            claimed = len(upload.accepted) - 1 - (distance - 1) % len(upload.accepted)
        else:
            upload = pick(self.opened(), index)
            claimed = len(upload.accepted) + distance
        self.patch(upload, claimed, chunk)

    @precondition(lambda self: self.opened())
    @rule(
        index=INDEX,
        extra=st.integers(min_value=1, max_value=MAX_LENGTH),
        filler=st.binary(min_size=1, max_size=1),
    )
    def patch_oversize_chunk(self, index, extra, filler):
        upload = pick(self.opened(), index)
        self.patch(upload, len(upload.accepted), filler * (upload.remaining + extra))

    @precondition(lambda self: self.ended())
    @rule(index=INDEX, chunk=st.binary(max_size=MAX_LENGTH))
    def patch_ended_upload(self, index, chunk):
        upload = pick(self.ended(), index)
        self.patch(upload, len(upload.accepted), chunk)

    @precondition(lambda self: self.created)
    @rule(index=INDEX)
    def head(self, index):
        upload = pick(self.created, index)
        response = self.send("HEAD", upload.url)
        if self.refused(upload, response):
            return
        assert response.status_code == 200
        assert int(response["Upload-Offset"]) == len(upload.accepted)
        assert int(response["Upload-Length"]) == upload.length
        if upload.state is State.COMPLETE:
            assert response["X-Media-Url"] == upload.media_url

    @precondition(lambda self: self.created)
    @rule(index=INDEX)
    def cancel(self, index):
        upload = pick(self.created, index)
        media_before = media_rows().count()
        response = self.send("DELETE", upload.url)
        if self.refused(upload, response):
            return
        assert response.status_code == 204
        upload.state = State.CANCELLED
        assert not os.path.exists(os.path.join(self.chunks_root(), upload.uuid))
        # Termination ends the upload, not the media a completed upload created.
        assert media_rows().count() == media_before

    @precondition(lambda self: self.unreaped())
    @rule(step=st.sampled_from(CLOCK_STEPS))
    def advance_clock(self, step):
        """Move every timestamp the server and the cleanup task read back by ``step``."""
        upload_rows().update(updated_at=F("updated_at") - step, created_at=F("created_at") - step)
        seconds = step.total_seconds()
        for root in (self.chunks_root(), self.uploads_root()):
            for name in self.entries(root):
                path = os.path.join(root, name)
                stat = os.stat(path)
                os.utime(path, (stat.st_atime - seconds, stat.st_mtime - seconds))
        for upload in self.created:
            upload.idle += step

    @precondition(lambda self: any(upload.idle > RETENTION for upload in self.unreaped()))
    @rule()
    def run_reaper(self):
        result = cleanup_orphaned_uploads()
        assert result["errors"] == []
        for upload in self.created:
            if upload.state is not State.REAPED and upload.idle > RETENTION:
                upload.state = State.REAPED
        assert not upload_rows().filter(uuid__in=[u.uuid for u in self.created if u.state is State.REAPED]).exists()

    def refused(self, upload, response):
        """Check the answer every request gets for an upload that no longer takes requests."""
        if upload.state is State.REAPED:
            assert response.status_code == 404, response.status_code
            return True
        if upload.stale:
            assert response.status_code == 410, response.status_code
            upload.state = State.EXPIRED
            return True
        if upload.state in (State.CANCELLED, State.EXPIRED):
            assert response.status_code == 410, response.status_code
            return True
        return False

    def patch(self, upload, claimed, body):
        before = self.disk_bytes(upload)
        response = self.send_patch(upload, claimed, body)
        if self.refused(upload, response):
            assert self.disk_bytes(upload) is None
            return
        if upload.state is State.COMPLETE:
            # A replay of the final request, after its response was lost, answers with the same media.
            if claimed == upload.length:
                assert response.status_code == 204, response.status_code
                assert response["X-Media-Url"] == upload.media_url
            else:
                assert response.status_code == 409, response.status_code
            return
        if claimed != len(upload.accepted):
            assert self.disk_bytes(upload) == before, (self.disk_bytes(upload), before)
            assert response.status_code == 409, response.status_code
            return
        # Activity is recorded before the body is read, so a refused oversize body also counts.
        upload.idle = timedelta(0)
        if len(body) > upload.remaining:
            assert self.disk_bytes(upload) == before, (self.disk_bytes(upload), before)
            assert response.status_code == 413, response.status_code
            return
        assert response.status_code == 204, response.status_code
        upload.accepted += body
        assert int(response["Upload-Offset"]) == len(upload.accepted)
        if upload.remaining == 0:
            self.check_completed(upload, response)

    def check_completed(self, upload, response):
        upload.state = State.COMPLETE
        new_media = list(media_rows().exclude(pk__in=self.media_pks))
        assert len(new_media) == 1, new_media
        media = new_media[0]
        self.media_pks.add(media.pk)
        upload.media_url = response["X-Media-Url"]
        assert upload.media_url == media.get_absolute_url()
        with media.media_file.open("rb") as stored:
            assert sha256(stored.read()) == sha256(bytes(upload.accepted))

    @invariant()
    def stored_statuses_match_the_model(self):
        stored = dict(upload_rows().values_list("uuid", "status"))
        expected = {u.uuid: u.state.value for u in self.created if u.state is not State.REAPED}
        assert {str(uuid): status for uuid, status in stored.items()} == expected

    @invariant()
    def open_upload_offset_is_its_bytes_on_disk(self):
        for upload in self.created:
            if upload.state is not State.OPEN:
                continue
            on_disk = self.disk_bytes(upload)
            assert on_disk == bytes(upload.accepted), (on_disk, bytes(upload.accepted))
            if not upload.stale:
                response = self.send("HEAD", upload.url)
                assert response.status_code == 200, response.status_code
                assert int(response["Upload-Offset"]) == len(upload.accepted)

    @invariant()
    def only_open_uploads_hold_files(self):
        assert self.entries(self.chunks_root()) == {u.uuid for u in self.created if u.state is State.OPEN}
        assert self.entries(self.uploads_root()) == set()

    @invariant()
    def each_completed_upload_made_one_media(self):
        assert media_rows().count() == len(self.media_pks)


class TusUploadStateMachineTests(TestCase):
    def test_upload_lifecycle_keeps_offsets_bytes_and_files_consistent(self):
        profile = os.environ.get("HYPOTHESIS_PROFILE", "ci")
        run_state_machine_as_test(TusUploadMachine, settings=PROFILES[profile])
