"""Deterministic simulation of chunked encoding, its merge lock, worker deaths and HLS dispatch.

docs/technical/formal/ChunkedEncoding.tla checks the protocol as a model, and
docs/technical/statecharts/chunked-encoding.md draws it. This test runs the real code of that
protocol on PostgreSQL: Media.encode, chunkize_media, encode_media with EncodingTask.on_failure,
the post_save merge through finalize_chunk_group, check_running_states,
recover_stalled_chunk_groups, dispatch_deferred_encodings and create_hls.

Only the edges are simulated: ffmpeg, mp4hls and md5sum, the Celery broker (a queue that a seeded
random generator draws from), the clock (virtual, so a TTL or a stale heartbeat passes without
waiting), and the Redis cache (a dictionary whose keys expire on that clock).

Each schedule draws, at every ffmpeg or mp4hls call, whether to hard-kill the worker there
(SIGKILL: no finally block runs and Celery does not redeliver the acked task), to stop ffmpeg as a
warm shutdown does (SIGTERM), to evict a held lock as Redis can, or to run another queued task
before the call returns, which interleaves workers without threads.
"""

import os
import random
import tempfile
from collections import Counter
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from celery import Task
from celery.exceptions import MaxRetriesExceededError, Retry
from django.conf import settings
from django.core.files.base import ContentFile
from django.db import connection
from django.db.models.signals import post_save
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from files import models, tasks
from files.exceptions import VideoEncodingError
from files.models import EncodeProfile, Encoding, Media
from files.tests.helpers import create_test_media, create_test_user

# basedpyright runs without Django or Celery types here, so it cannot see the managers and fields
# Django adds to a model or the methods Celery adds to a task; these names give it Any instead.
encode_media = cast(Any, tasks.encode_media)
chunkize_media = cast(Any, tasks.chunkize_media)
create_hls = cast(Any, tasks.create_hls)
check_running_states = cast(Any, tasks.check_running_states)
dispatch_deferred_encodings = cast(Any, tasks.dispatch_deferred_encodings)
recover_stalled_chunk_groups = cast(Any, tasks.recover_stalled_chunk_groups)
encoding_rows = cast(Any, Encoding).objects

SCHEDULES = 60
CHUNKS_PER_GROUP = 2
# One profile is chunked. Another h264 profile publishes once during the run, as the re-encode of a
# second profile does, so create_hls runs for two causes that can overlap, as in the model.
CHUNKED_RESOLUTION = 720
OTHER_RESOLUTION = 480
OTHER_PROFILE_PUBLISHES_WITHIN = 30 * 60
MAX_CRASHES_PER_SCHEDULE = 2
# A schedule reaches about ten ffmpeg or mp4hls calls. Drawn from its seed, it kills the worker at
# one or two of calls 2 to FAULT_WINDOW + 1, and stops ffmpeg with a warm shutdown at another call.
# The first call splits the media; a kill there leaves nothing to encode, so later calls are drawn.
FAULT_WINDOW = 8
# The issue asks for at least 50 schedules that kill a worker.
MIN_SCHEDULES_WITH_A_KILL = 50
MAX_NESTED_TASKS = 2
EVICTION_CHANCE = 0.04
NESTING_CHANCE = 0.5
# Every fourth schedule lets Redis evict a live lock. Two merges or two create_hls runs may then
# overlap, as the model shows with LiveExpiry, so those schedules check only the end state.
EVICTING_SCHEDULE_EVERY = 4
# check_running_states and recover_stalled_chunk_groups run on the beat schedule in cms/settings.py.
# The deferred drain runs every minute there; it runs with check_running_states here, which only
# delays when a deferred encode would start.
CHECK_RUNNING_STATES_EVERY = 10 * 60
RECOVER_STALLED_GROUPS_EVERY = 30 * 60
HORIZON = timedelta(days=3)
SIGTERM_OUTPUT = "Exiting normally, received signal 15."
LOCK_FAMILIES = ("chunk_finalisation", "hls_coordination")


class HardKill(BaseException):
    """The worker process dies here. BaseException, so no `except Exception` in the code catches it."""

    def __init__(self, actor: Actor):
        super().__init__(actor.job.name)
        self.actor = actor


@dataclass
class Job:
    eta: float
    seq: int
    name: str
    args: tuple
    kwargs: dict
    retries: int = 0
    beat: bool = False


@dataclass
class Actor:
    job: Job
    dying: bool = False


class VirtualClock:
    def __init__(self, start: datetime):
        self.start = start
        self.elapsed = 0.0

    def now(self) -> datetime:
        return self.start + timedelta(seconds=self.elapsed)

    def time(self) -> float:
        return self.start.timestamp() + self.elapsed


class FakeCache:
    """One cache family on a store whose keys expire on the virtual clock, as Redis keys do.

    A worker that is being killed runs no code, so its finally blocks write nothing here.
    """

    def __init__(self, sim: Simulation, family: str):
        self.sim = sim
        self.family = family

    def _live(self, key: str) -> Any:
        entry = self.sim.store.get((self.family, key))
        if entry is None:
            return None
        value, expires_at = entry
        if expires_at is not None and expires_at <= self.sim.clock.elapsed:
            del self.sim.store[(self.family, key)]
            return None
        return value

    def _expiry(self, timeout: float | None) -> float | None:
        return None if timeout is None else self.sim.clock.elapsed + timeout

    def get(self, key: str, default: Any = None, **_options: Any) -> Any:
        value = self._live(key)
        return default if value is None else value

    def add(self, key: str, value: Any, timeout: float | None = None, **_options: Any) -> bool:
        if self.sim.current_is_dying():
            return False
        if key.startswith("create_hls_lock_"):
            self.sim.hls_lock_tried_since_kill = True
        if self._live(key) is not None:
            return False
        self.sim.store[(self.family, key)] = (value, self._expiry(timeout))
        return True

    def set(self, key: str, value: Any, timeout: float | None = None, **_options: Any) -> bool:
        if self.sim.current_is_dying():
            return False
        self.sim.store[(self.family, key)] = (value, self._expiry(timeout))
        return True

    def delete(self, key: str, **_options: Any) -> bool:
        if self.sim.current_is_dying():
            return False
        return self.sim.store.pop((self.family, key), None) is not None


@dataclass
class Report:
    """What the schedules exercised, so the test fails if the draws stop reaching a path."""

    schedules: int = 0
    events: Counter = field(default_factory=Counter)
    schedules_with: Counter = field(default_factory=Counter)


class Simulation:
    def __init__(self, seed: int, media: Media, chunked_profile: EncodeProfile, other_profile: EncodeProfile):
        self.seed = seed
        self.rng = random.Random(seed)
        self.media = media
        self.chunked_profile = chunked_profile
        self.other_profile = other_profile
        self.clock = VirtualClock(timezone.now())
        self.store: dict[tuple[str, str], tuple[Any, float | None]] = {}
        self.queue: list[Job] = []
        self.stack: list[Actor] = []
        self.seq = 0
        kills = self.rng.sample(range(2, FAULT_WINDOW + 2), self.rng.randint(1, MAX_CRASHES_PER_SCHEDULE))
        self.kill_at = set(kills)
        self.sigterm_at = self.rng.choice([call for call in range(1, FAULT_WINDOW + 1) if call not in kills])
        self.calls = 0
        self.evicts = seed % EVICTING_SCHEDULE_EVERY == EVICTING_SCHEDULE_EVERY - 1
        self.events: Counter = Counter()
        self.active_merges: Counter = Counter()
        self.published_groups: Counter = Counter()
        self.active_hls = 0
        # A killed create_hls holder loses its own request (a documented gap), but a run that tries
        # the lock after it must still bring HLS up to date.
        self.hls_holder_killed = False
        self.hls_lock_tried_since_kill = False
        self.hls_generations: dict[str, list[str]] = {}
        self.violations: list[str] = []
        self.trace: list[str] = []

    # The broker

    def enqueue(self, name: str, args: tuple, kwargs: dict, countdown: float = 0, retries: int = 0, beat=False):
        if self.current_is_dying():
            return  # a dying worker sends nothing
        self.seq += 1
        self.queue.append(Job(self.clock.elapsed + countdown, self.seq, name, args, kwargs, retries, beat))

    def apply_async(self, task: Task, args=None, kwargs=None, countdown=None, **_options: Any):
        if task.name in {"encode_media", "chunkize_media", "create_hls"}:
            self.enqueue(task.name, tuple(args or ()), dict(kwargs or {}), countdown or 0)
        return SimpleNamespace(id=f"sim-{self.seq}")

    def ready_jobs(self) -> list[Job]:
        return sorted((job for job in self.queue if job.eta <= self.clock.elapsed), key=lambda job: job.seq)

    def current_is_dying(self) -> bool:
        return bool(self.stack) and self.stack[-1].dying

    # The edges call this, and it decides what happens to the worker there

    def point(self, kind: str) -> str | None:
        actor = self.stack[-1]
        if self.evicts and self.rng.random() < EVICTION_CHANCE:
            held = sorted(key for key in self.store if key[0] in LOCK_FAMILIES and "lock" in key[1])
            if held:
                del self.store[self.rng.choice(held)]
                self.record("lock evicted")
        self.calls += 1
        if self.calls in self.kill_at:
            self.record(f"worker killed in {kind}")
            actor.dying = True
            raise HardKill(actor)
        # A warm shutdown lets a task finish; ffmpeg exits 255. mp4hls ignores it, and so does a retry,
        # whose second failure would fail the encode as the protocol intends.
        if self.calls == self.sigterm_at and kind != "mp4hls" and actor.job.retries == 0:
            self.record(f"ffmpeg stopped by warm shutdown in {kind}")
            return "sigterm"
        if len(self.stack) <= MAX_NESTED_TASKS and self.rng.random() < NESTING_CHANCE:
            ready = self.ready_jobs()
            if ready:
                job = self.rng.choice(ready)
                self.queue.remove(job)
                self.record("task interleaved")
                self.run_job(job)
        return None

    # The workers

    def record(self, event: str):
        self.events[event] += 1
        self.note(event)

    def note(self, text: str):
        self.trace.append(f"{self.clock.elapsed:>7.0f}s {'  ' * len(self.stack)}{text}")

    def run_job(self, job: Job):
        actor = Actor(job)
        self.note(f"{job.name}{list(job.args[2:3])} retries={job.retries}" if job.name == "encode_media" else job.name)
        self.stack.append(actor)
        try:
            self._execute(job)
        except HardKill as kill:
            if kill.actor is not actor:
                raise
        finally:
            self.stack.pop()

    def _execute(self, job: Job):
        if job.name == "encode_media":
            self._run_encode(job)
        elif job.name == "chunkize_media":
            chunkize_media.push_request(id=f"sim-{job.seq}")
            try:
                chunkize_media.run(*job.args, **job.kwargs)
            except Exception:
                self.record("chunkize_media raised")
            finally:
                chunkize_media.pop_request()
        elif job.name == "create_hls":
            create_hls.run(*job.args, **job.kwargs)
        elif job.name == "other_profile_published":
            self._publish_other_rendition()
        elif job.name == "check_running_states":
            # Celery beat sends the next run on its own clock, whatever happens to this one.
            self.enqueue(job.name, (), {}, CHECK_RUNNING_STATES_EVERY, beat=True)
            check_running_states.run()
            dispatch_deferred_encodings.run()
        elif job.name == "recover_stalled_chunk_groups":
            self.enqueue(job.name, (), {}, RECOVER_STALLED_GROUPS_EVERY, beat=True)
            recover_stalled_chunk_groups.run()

    def _run_encode(self, job: Job):
        """Run encode_media as one worker process does, with on_failure called as Celery calls it."""
        task = encode_media
        # A worker process keeps the task object, and encode_media binds the running encoding on it.
        bound = {name: getattr(task, name) for name in ("encoding", "media") if hasattr(task, name)}
        task.push_request(id=f"sim-{job.seq}", retries=job.retries)
        try:
            task.run(*job.args, **job.kwargs)
        except Retry:
            pass
        except Exception as error:
            task.on_failure(error, f"sim-{job.seq}", job.args, job.kwargs, None)
        finally:
            task.pop_request()
            for name in ("encoding", "media"):
                if name in bound:
                    setattr(task, name, bound[name])
                elif hasattr(task, name):
                    delattr(task, name)

    def _publish_other_rendition(self):
        """Publish a rendition of the other profile as encode_media does, which sends create_hls again."""
        rendition: Any = Encoding(media=self.media, profile=self.other_profile, status="success", progress=100)
        rendition.media_file.save(f"other_{self.seq}.mp4", ContentFile(b"other rendition"))
        models._retire_superseded_encodings(rendition)

    def retry(self, exc=None, countdown=None, max_retries=None, **_options: Any):
        """Task.retry: send the task again with its retry count raised, or fail once retries run out."""
        request = encode_media.request
        if max_retries is not None and request.retries >= max_retries:
            raise exc if exc is not None else MaxRetriesExceededError()
        job = self.stack[-1].job
        self.enqueue(job.name, job.args, job.kwargs, countdown or 0, retries=request.retries + 1)
        raise Retry(exc=exc)

    # The run

    def run(self):
        self.enqueue("check_running_states", (), {}, CHECK_RUNNING_STATES_EVERY, beat=True)
        self.enqueue("recover_stalled_chunk_groups", (), {}, RECOVER_STALLED_GROUPS_EVERY, beat=True)
        self.enqueue("other_profile_published", (), {}, self.rng.uniform(0, OTHER_PROFILE_PUBLISHES_WITHIN))
        self.media.encode(profiles=[self.chunked_profile])
        while self.clock.now() - self.clock.start < HORIZON:
            ready = self.ready_jobs()
            if ready:
                job = self.rng.choice(ready)
                self.queue.remove(job)
                self.run_job(job)
                continue
            if self.settled():
                return
            self.clock.elapsed = min(job.eta for job in self.queue)
        self.violations.append(f"did not settle within {HORIZON}")

    def settled(self) -> bool:
        if any(not job.beat for job in self.queue):
            return False
        encodings = encoding_rows.filter(media=self.media)
        return (
            not encodings.filter(status__in=["pending", "running"]).exists()
            and not encodings.filter(chunk=True).exists()
        )

    # The simulated edges

    def merge_chunks(self, original: Callable, instance: Any, chunks: list[Encoding]):
        """Count the merges that run at once and the groups published, around the real _merge_chunks."""
        self.active_merges[instance.profile_id] += 1
        try:
            if self.active_merges[instance.profile_id] > 1 and not self.evicts:
                self.violations.append(f"two merges of profile {instance.profile_id} ran at once")
            original(instance, chunks)
        finally:
            self.active_merges[instance.profile_id] -= 1
        self.published_groups[(instance.profile_id, instance.chunks_info)] += 1
        if self.published_groups[(instance.profile_id, instance.chunks_info)] > 1 and not self.evicts:
            self.violations.append(f"a chunk group of profile {instance.profile_id} was published twice")

    def concat(self, command: list[str]) -> dict:
        if self.point("concat") == "sigterm":
            return {"error": SIGTERM_OUTPUT}  # ffmpeg exits 255, so run_command sets no "out"
        with open(command[-1], "wb") as output:
            output.write(b"merged rendition")
        return {"out": ""}

    def chunkize_command(self, command: list[str], cwd: str | None = None) -> dict:
        if command[0] == "md5sum":
            return {"out": f"d41d8cd98f00b204e9800998ecf8427e  {command[1]}"}
        if self.point("chunkize") == "sigterm":
            return {"error": SIGTERM_OUTPUT}  # ffmpeg exits 255, so chunkize_media falls back to plain encodes
        segment_name = command[-1]
        names = [segment_name % index for index in range(CHUNKS_PER_GROUP)]
        for name in names:
            with open(os.path.join(cwd or ".", name), "wb") as chunk:
                chunk.write(b"chunk")
        return {"out": "", "error": "\n".join(f"Opening '{name}' for writing" for name in names)}

    def mp4hls(self, command: list[str], **_options: Any) -> SimpleNamespace:
        output_dir = next(arg.split("=", 1)[1] for arg in command if arg.startswith("--output-dir="))
        self.active_hls += 1
        try:
            if self.active_hls > 1 and not self.evicts:
                self.violations.append("two create_hls runs generated HLS at once")
            try:
                self.point("mp4hls")
            except HardKill:
                self.hls_holder_killed = True
                self.hls_lock_tried_since_kill = False
                raise
            os.makedirs(output_dir)
            with open(os.path.join(output_dir, "master.m3u8"), "w") as playlist:
                playlist.write("#EXTM3U\n")
            self.hls_generations[output_dir] = sorted(arg for arg in command[1:] if not arg.startswith("--"))
        finally:
            self.active_hls -= 1
        return SimpleNamespace(returncode=0, stderr=b"")

    def encoder(self) -> SimulatedEncoder:
        return SimulatedEncoder(self)


class SimulatedEncoder:
    """FFmpegBackend: two lines of output, then the encoded file."""

    def __init__(self, sim: Simulation):
        self.sim = sim

    def encode(self, command: list[str]):
        for _ in range(2):
            if self.sim.point("encode") == "sigterm":
                raise VideoEncodingError(SIGTERM_OUTPUT)
            yield "frame=1 fps=25"
        with open(command[-1], "wb") as output:
            output.write(b"encoded chunk")

    def terminate_process(self):
        pass


def one_pass(*_args: Any, output_filename: str, **_kwargs: Any) -> list[list[str]]:
    return [[settings.FFMPEG_COMMAND, output_filename]]


def forbidden_sleep(_seconds: float):
    raise AssertionError("the simulation runs on a virtual clock; code under test must not sleep")


class EncodingSimulationTests(TransactionTestCase):
    def setUp(self):
        tmpdir = self.enterContext(tempfile.TemporaryDirectory())
        mp4hls = os.path.join(tmpdir, "mp4hls")
        open(mp4hls, "w").close()
        self.enterContext(
            override_settings(
                MEDIA_ROOT=tmpdir,
                TEMP_DIRECTORY=tmpdir,
                HLS_DIR=os.path.join(tmpdir, "hls"),
                MP4HLS_COMMAND=mp4hls,
            )
        )
        # Saving a media refreshes its search vector, listing counters and storage usage, which the
        # protocol never reads; skipping them keeps 60 schedules inside the time a PR check allows.
        for media_receiver in (models.media_save, models.media_storage_usage_save):
            post_save.disconnect(media_receiver, sender=Media)
            self.addCleanup(post_save.connect, media_receiver, sender=Media)
        self.enterContext(patch("files.models.encoding._schedule_storage_usage_refresh_for_media"))
        # Every write commits on its own, as in a worker. A test database needs no durable commits,
        # and waiting for each WAL flush would cost more than the rest of the run.
        with connection.cursor() as cursor:
            cursor.execute("SET synchronous_commit TO OFF")

        def reset_synchronous_commit():
            with connection.cursor() as cursor:
                cursor.execute("RESET synchronous_commit")

        self.addCleanup(reset_synchronous_commit)
        self.chunked_profile, self.other_profile = (
            cast(Any, EncodeProfile).objects.create(
                name=f"{resolution}p", extension="mp4", codec="h264", resolution=resolution
            )
            for resolution in (CHUNKED_RESOLUTION, OTHER_RESOLUTION)
        )

    def _new_media(self, seed: int) -> Media:
        media = create_test_media(create_test_user(username=f"simulation_{seed}", password=None))
        stored_name = (
            cast(Any, Media)._meta.get_field("media_file").storage.save(f"original_{seed}.mp4", ContentFile(b"x"))
        )
        Media.objects.filter(pk=media.pk).update(
            media_file=stored_name, duration=settings.CHUNKIZE_VIDEO_DURATION * 2, video_height=0, media_info="{}"
        )
        media.refresh_from_db()
        return media

    def _simulated_edges(self, sim: Simulation) -> ExitStack:
        stack = ExitStack()
        merge_chunks = models._merge_chunks
        for family, targets in {
            "chunk_finalisation": (
                "files.models.encoding.chunk_finalisation_cache",
                "files.tasks.encoding.chunk_finalisation_cache",
            ),
            "hls_coordination": ("files.tasks.hls.hls_coordination_cache",),
            "scheduled_task_lock": (
                "files.tasks.encoding.scheduled_task_lock_cache",
                "files.tasks.maintenance.scheduled_task_lock_cache",
            ),
        }.items():
            for target in targets:
                stack.enter_context(patch(target, FakeCache(sim, family)))
        fake_time = SimpleNamespace(time=sim.clock.time, sleep=forbidden_sleep)
        for target, replacement in {
            "django.utils.timezone.now": sim.clock.now,
            "files.tasks.encoding.time": fake_time,
            "files.tasks.media_cleanup.time": fake_time,
            "files.models.media.time": fake_time,
            "files.models.encoding.time": fake_time,
            "files.tasks.encoding.subprocess": SimpleNamespace(run=sim.mp4hls, TimeoutExpired=TimeoutError),
            "files.tasks.hls.subprocess": SimpleNamespace(run=sim.mp4hls, TimeoutExpired=TimeoutError),
            "files.tasks.transcription.subprocess": SimpleNamespace(run=sim.mp4hls, TimeoutExpired=TimeoutError),
            "files.tasks.encoding.run_command": sim.chunkize_command,
            "files.helpers.run_command": sim.concat,
            "files.models.encoding._merge_chunks": lambda instance, chunks: sim.merge_chunks(
                merge_chunks, instance, chunks
            ),
            "files.tasks.encoding.produce_ffmpeg_commands": one_pass,
            "files.tasks.encoding.FFmpegBackend": sim.encoder,
            "files.tasks.encoding.media_file_info": lambda _path: {"is_video": True},
            "files.helpers.media_file_info": lambda _path: {"is_video": True, "video_duration": sim.media.duration},
            "files.tasks.encoding.kill_ffmpeg_process": lambda _path: None,
            # The stale merge directory sweep compares real file times with the clock; no merge here outlives it.
            "files.tasks.encoding.remove_stale_chunk_merge_dirs": lambda: 0,
        }.items():
            stack.enter_context(patch(target, replacement))
        stack.enter_context(patch.object(Task, "apply_async", lambda task, *a, **kw: sim.apply_async(task, *a, **kw)))
        stack.enter_context(patch.object(encode_media, "retry", sim.retry))
        return stack

    def _end_state_problems(self, sim: Simulation) -> list[str]:
        problems = list(sim.violations)
        encodings = encoding_rows.filter(media=sim.media)
        held = encodings.filter(status__in=["pending", "running"], task_dispatched=True).count()
        if held:
            problems.append(f"{held} encodes still hold a concurrency slot")
        if encodings.filter(chunk=True).exists():
            problems.append("chunk rows are left over")
        chunkize_killed = sim.events["worker killed in chunkize"] > 0
        for profile in (self.chunked_profile, self.other_profile):
            renditions = list(encodings.filter(profile=profile, chunk=False))
            if profile == self.chunked_profile and chunkize_killed and not renditions:
                continue  # a killed chunkize_media loses its encode, as the model's lostEncode allows
            if [rendition.status for rendition in renditions] != ["success"]:
                problems.append(f"profile {profile.name} ends with {[r.status for r in renditions]}, not one success")
            elif not os.path.exists(renditions[0].media_file.path):
                problems.append(f"the rendition of profile {profile.name} has no file")
        if not sim.hls_holder_killed or sim.hls_lock_tried_since_kill:
            published = sorted(e.media_file.path for e in encodings.filter(status="success", chunk=False))
            sim.media.refresh_from_db()
            hls_dir = (
                os.path.dirname(os.path.join(settings.MEDIA_ROOT, str(sim.media.hls_file)))
                if sim.media.hls_file
                else ""
            )
            if published and sim.hls_generations.get(hls_dir) != published:
                problems.append(f"HLS serves {sim.hls_generations.get(hls_dir)}, not the renditions {published}")
        return problems

    def test_every_schedule_releases_its_slots_and_publishes_one_rendition_and_current_hls(self):
        report = Report()
        for seed in range(SCHEDULES):
            with self.subTest(seed=seed):
                sim = Simulation(seed, self._new_media(seed), self.chunked_profile, self.other_profile)
                with self._simulated_edges(sim):
                    sim.run()
                    problems = self._end_state_problems(sim)
                report.schedules += 1
                report.events.update(sim.events)
                report.schedules_with.update(set(sim.events))
                if any(event.startswith("worker killed") for event in sim.events):
                    report.schedules_with["any worker killed"] += 1
                rows = encoding_rows.filter(media=sim.media).order_by("pk")
                states = [(row.pk, row.profile_id, row.chunk, row.status, row.task_dispatched) for row in rows]
                trace = "\n".join(sim.trace)
                self.assertEqual(problems, [], f"seed {seed}; rows {states}; trace:\n{trace}")
        self.assertEqual(report.schedules, SCHEDULES)
        self.assertGreaterEqual(report.schedules_with["any worker killed"], MIN_SCHEDULES_WITH_A_KILL)
        for event in (
            "worker killed in encode",
            "worker killed in concat",
            "worker killed in mp4hls",
            "ffmpeg stopped by warm shutdown in encode",
            "ffmpeg stopped by warm shutdown in concat",
            "lock evicted",
            "task interleaved",
        ):
            self.assertGreater(report.schedules_with[event], 0, f"no schedule reached: {event}")
