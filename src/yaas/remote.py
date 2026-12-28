"""Splitting a file for another application, such as Kroup, without a window:

    yaas --split FILE --report-to SERVER

SERVER is the name of a QLocalServer the application listens on. Yaas connects
to it and writes one JSON object per line, each with an "event":

    {"event": "hello", "version": "1.2.0"}
    {"event": "status", "message": ...}
    {"event": "progress", "value": 0-100, or -1 when unknown}
    {"event": "source", "title": ..., "peaks": [...], "duration": seconds}
    {"event": "preview", "stems": [names], "bins": count, "bin": first, "peaks": [[...], ...]}
    {"event": "stems", "stems": [{"name": ..., "path": ...}, ...]}
    {"event": "finished", "state": "done"/"failed"/"cancelled", "message": ...}

"source", "preview" and "stems" are those of Worker.view. A preview has the
peaks of some of the "bins" equal slices of the file, from the slice "bin" on.

A socket rather than stdout, which a windowed Windows build doesn't have. It
also tells when to stop: the application disconnects to cancel, and is
disconnected if it dies. It can't just kill Yaas, whose packaged builds are a
launcher and its child process.
"""
import json
import os
import shutil
import sys

from PySide6.QtCore import QCoreApplication, QObject, Slot
from PySide6.QtNetwork import QLocalSocket

from . import __version__
from .separate_worker import PREVIEW_BINS
from .worker import DONE, FAILED, Worker

CONNECTION_TIMEOUT_MS = 10000


class RemoteJob(QObject):
    """Runs a worker, and reports what it does to a connected socket."""

    def __init__(self, worker, socket, parent=None):
        super().__init__(parent)
        self._worker = worker
        self._socket = socket
        self._result = None
        # To this object's slots: queued, so run on the main thread.
        worker.update_status.connect(self._status)
        worker.progress.connect(self._progress)
        worker.view.connect(self._view)
        worker.job_finished.connect(self._job_finished)
        worker.finished.connect(self._worker_finished)
        socket.disconnected.connect(self._disconnected)

    def start(self):
        """Returns False if the job can't run, which has then been reported."""
        self._send("hello", version=__version__)
        if shutil.which("ffmpeg") is None:
            # The window's check_ffmpeg() isn't there to tell.
            self.finish(FAILED, "Yaas needs ffmpeg, which is not installed or not on the PATH")
            return False
        if self._socket.state() != QLocalSocket.LocalSocketState.ConnectedState:
            self._worker.cancel()  # already given up: nothing would tell again
        self._worker.start()
        return True

    def finish(self, state, message):
        self._send("finished", state=state, message=message)
        while self._socket.bytesToWrite() and self._socket.waitForBytesWritten(5000):
            pass

    def _send(self, event, **fields):
        if self._socket.state() == QLocalSocket.LocalSocketState.ConnectedState:
            self._socket.write(json.dumps({"event": event, **fields}).encode() + b"\n")
            self._socket.flush()

    @Slot(str)
    def _status(self, message):
        self._send("status", message=message)

    @Slot(int)
    def _progress(self, value):
        self._send("progress", value=value)

    @Slot(str, object)
    def _view(self, kind, payload):
        if kind == "source":
            self._send(kind, **{key: payload[key] for key in ("title", "peaks", "duration")})
        elif kind == "preview":
            self._send(kind, bins=PREVIEW_BINS, **payload)
        elif kind == "stems":
            self._send(kind, stems=[{key: stem[key] for key in ("name", "path")}
                                    for stem in payload])

    @Slot(str, str)
    def _job_finished(self, state, message):
        self._result = state, message

    @Slot()
    def _worker_finished(self):
        # The thread is over: nothing is left running once this is sent.
        state, message = self._result or (FAILED, "The job ended unexpectedly")
        self.finish(state, message)
        self._worker.wait()
        QCoreApplication.exit(0 if state == DONE else 1)

    @Slot()
    def _disconnected(self):
        self._worker.cancel()


def run(app, path, server, out_dir, backend, model, sample_rate):
    """Returns the exit status."""
    socket = QLocalSocket()
    socket.connectToServer(server)
    if not socket.waitForConnected(CONNECTION_TIMEOUT_MS):
        print(f"Can't connect to {server}: {socket.errorString()}", file=sys.stderr)
        return 1
    worker = Worker(os.path.abspath(path), out_dir, backend, model, sample_rate=sample_rate)
    job = RemoteJob(worker, socket)
    return app.exec() if job.start() else 1
