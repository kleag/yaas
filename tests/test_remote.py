"""Splitting for another application, over a local socket."""
import json
import os
import threading
import uuid

import pytest
from PySide6.QtCore import QThread, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from conftest import wait_until
from yaas import remote
from yaas.remote import RemoteJob
from yaas.worker import CANCELLED, DONE, FAILED


class FakeWorker(QThread):
    update_status = Signal(str)
    progress = Signal(int)
    view = Signal(str, object)
    job_finished = Signal(str, str)

    def __init__(self, waits=False):
        super().__init__()
        self.waits = waits
        self.cancelled = threading.Event()

    def cancel(self):
        self.cancelled.set()

    def run(self):
        self.update_status.emit("Séparation")
        self.progress.emit(50)
        self.view.emit("source", {"title": "Été", "path": "/tmp/x.flac", "peaks": [0.5],
                                  "duration": 2.0})
        self.view.emit("preview", {"stems": ["bass"], "bin": 3, "peaks": [[0.1, 0.2]]})
        if self.waits:
            self.cancelled.wait(10)
            self.job_finished.emit(CANCELLED, "Stopped")
            return
        self.view.emit("stems", [{"name": "bass", "path": "/out/Été_bass.wav", "peaks": [0.5]}])
        self.job_finished.emit(DONE, "")


@pytest.fixture
def connect(qapp, monkeypatch):
    monkeypatch.setattr(remote.shutil, "which", lambda name: "/usr/bin/" + name)
    server = QLocalServer()
    assert server.listen(f"yaas-test-{os.getpid()}-{uuid.uuid4().hex[:8]}"), server.errorString()
    socket = QLocalSocket()

    def connected():
        socket.connectToServer(server.fullServerName())
        assert socket.waitForConnected(5000)
        wait_until(server.hasPendingConnections)
        return socket, server.nextPendingConnection()
    yield connected
    server.close()


def test_events(connect):
    socket, peer = connect()
    worker, received = FakeWorker(), bytearray()
    peer.readyRead.connect(lambda: received.extend(peer.readAll().data()))
    job = RemoteJob(worker, socket)
    job.start()
    wait_until(lambda: b'"finished"' in received and received.endswith(b"\n"))
    events = [json.loads(line) for line in received.splitlines()]
    assert [event["event"] for event in events] == [
        "hello", "status", "progress", "source", "preview", "stems", "finished"]
    assert events[3] == {"event": "source", "title": "Été", "peaks": [0.5], "duration": 2.0}
    assert events[4] == {"event": "preview", "bins": 1000, "bin": 3, "stems": ["bass"],
                         "peaks": [[0.1, 0.2]]}
    assert events[5]["stems"] == [{"name": "bass", "path": "/out/Été_bass.wav"}]
    assert events[6]["state"] == DONE
    assert worker.wait(5000)


def test_disconnecting_cancels(connect):
    socket, peer = connect()
    worker = FakeWorker(waits=True)
    job = RemoteJob(worker, socket)
    job.start()
    wait_until(peer.bytesAvailable)
    assert not worker.cancelled.is_set()
    peer.disconnectFromServer()
    wait_until(worker.isFinished)
    assert worker.cancelled.is_set()


def test_without_ffmpeg(connect, monkeypatch):
    socket, peer = connect()
    monkeypatch.setattr(remote.shutil, "which", lambda name: None)
    worker = FakeWorker()
    job = RemoteJob(worker, socket)
    assert not job.start()
    wait_until(lambda: peer.bytesAvailable() and peer.peek(10000).data().count(b"\n") == 2)
    event = json.loads(peer.readAll().data().splitlines()[1])
    assert event["state"] == FAILED and "ffmpeg" in event["message"]
    assert not worker.isRunning()
