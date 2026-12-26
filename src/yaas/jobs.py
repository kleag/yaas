"""The job queue: jobs are added while another one runs, and run one at a
time, in order, each on its own `Worker` thread.

Kept free of widgets so the queueing logic can be tested without a window;
`MainWindow` only renders the jobs and forwards the user's actions.
"""
import re

from PySide6.QtCore import QObject, Signal, Slot

from .audio import stem_sort_key
from .separate_worker import PREVIEW_BINS
from .worker import CANCELLED, DONE, FAILED, Worker, is_local_file

QUEUED = "queued"
RUNNING = "running"


def page_title_to_job_title(title):
    """"(3) Artist - Song - YouTube" -> "Artist - Song"."""
    title = re.sub(r"^\(\d+\)\s*", "", title or "")
    return re.sub(r"\s*-\s*YouTube( Music)?$", "", title).strip()


class Take:
    """What the player shows of a video or file: its original, then its
    stems. A playlist's job has one per video."""

    def __init__(self, title, path, peaks, duration):
        self.title = title
        # The decoded original, None once the job has removed it.
        self.source_path = path
        self.source_peaks = peaks
        self.duration = duration  # in seconds
        # While separating: name -> PREVIEW_BINS peaks, None where the model
        # hasn't got to yet.
        self.previews = {}
        # Once written: [{"name", "path", "peaks"}].
        self.stems = []

    def add_preview(self, preview):
        start = preview["bin"]
        for name, peaks in zip(preview["stems"], preview["peaks"]):
            bins = self.previews.setdefault(name, [None] * PREVIEW_BINS)
            bins[start:start + len(peaks)] = peaks

    @property
    def separated(self):
        """How far the previews go, 0-1."""
        return min((bins.index(None) if None in bins else len(bins)
                    for bins in self.previews.values()), default=0) / PREVIEW_BINS

    def set_stems(self, stems):
        self.stems = sorted(stems, key=lambda stem: stem_sort_key(stem["name"]))
        self.source_path = None
        self.previews = {}


class Job:
    """One URL (or local file's absolute path) to split, with the output folder, model and stems sample rate
    it was queued with: changing the settings afterwards only affects jobs
    queued later."""

    def __init__(self, url, title, out_dir, backend, model, sample_rate=None):
        self.url = url
        self.title = title or url
        self.out_dir = out_dir
        self.backend = backend
        self.model = model
        self.sample_rate = sample_rate
        self.state = QUEUED
        self.message = ""
        self.outputs = []
        self.takes = []

    @property
    def is_local(self):
        return is_local_file(self.url)

    @property
    def finished(self):
        return self.state in (DONE, FAILED, CANCELLED)


class JobQueue(QObject):
    job_added = Signal(object)
    job_changed = Signal(object)
    job_removed = Signal(object)
    # Status messages and progress of the running job.
    status = Signal(str)
    # The running job's takes changed.
    view_changed = Signal(object)
    progress = Signal(int)
    # Whether a job is running.
    busy_changed = Signal(bool)

    def __init__(self, worker_factory=Worker, parent=None):
        super().__init__(parent)
        self._worker_factory = worker_factory
        self.jobs = []
        self.current = None
        self._worker = None

    @property
    def busy(self):
        return self._worker is not None

    def add(self, job):
        self.jobs.append(job)
        self.job_added.emit(job)
        self._start_next()

    def remove(self, job):
        """Removes a job that isn't running."""
        if job is self.current or job not in self.jobs:
            return
        self.jobs.remove(job)
        self.job_removed.emit(job)

    def clear_finished(self):
        for job in [j for j in self.jobs if j.finished]:
            self.remove(job)

    def stop_current(self):
        """Stops the running job; the next queued one then starts."""
        if self._worker is not None:
            self._worker.cancel()

    def shutdown(self, timeout_ms):
        """Drops the queued jobs and stops the running one, waiting up to
        timeout_ms for it. Returns whether no job is running anymore."""
        for job in [j for j in self.jobs if j.state == QUEUED]:
            self.remove(job)
        if self._worker is None:
            return True
        self._worker.cancel()
        return self._worker.wait(timeout_ms)

    def _start_next(self):
        if self._worker is not None:
            return
        job = next((j for j in self.jobs if j.state == QUEUED), None)
        if job is None:
            return
        self.current = job
        job.state = RUNNING
        self.job_changed.emit(job)
        worker = self._worker_factory(job.url, job.out_dir, job.backend, job.model,
                                      sample_rate=job.sample_rate)
        # Signal to signal and to this object's slots: queued connections,
        # delivered on the UI thread.
        worker.update_status.connect(self.status)
        worker.progress.connect(self.progress)
        worker.view.connect(self._update_view)
        worker.job_finished.connect(self._job_finished)
        worker.finished.connect(self._worker_finished)
        self._worker = worker
        self.busy_changed.emit(True)
        worker.start()

    @Slot(str, object)
    def _update_view(self, kind, payload):
        takes = self.current.takes
        if kind == "source":
            takes.append(Take(**payload))
        elif kind == "preview":
            takes[-1].add_preview(payload)
        elif kind == "stems":
            takes[-1].set_stems(payload)
        self.view_changed.emit(self.current)

    @Slot(str, str)
    def _job_finished(self, state, message):
        job = self.current
        job.state = state
        job.message = message
        job.outputs = list(self._worker.outputs)

    @Slot()
    def _worker_finished(self):
        # QThread.finished rather than job_finished: the thread must really
        # be over before its Worker is dropped.
        job = self.current
        if job.state == RUNNING:  # run() died without reporting
            job.state = FAILED
            job.message = job.message or "The job ended unexpectedly"
        for take in job.takes:
            take.source_path = None  # removed with the job's work folder
            take.previews = {}  # incomplete if the job didn't succeed
        self.view_changed.emit(job)
        self._worker.deleteLater()
        self._worker = None
        self.current = None
        self.job_changed.emit(job)
        self.busy_changed.emit(False)
        self._start_next()
