"""The player panel, with a fake audio output."""
import numpy
import pytest
import soundfile

try:
    from PySide6.QtWidgets import QApplication
except ImportError as ex:  # e.g. no libEGL on a headless machine
    pytest.skip(f"QtWidgets unavailable: {ex}", allow_module_level=True)

from conftest import wait_until
from yaas.jobs import Job, Take
from yaas.player import ORIGINAL_COLOR, PlayerPanel


class FakeSink:
    """Plays 1000 frames each time it's asked for room."""
    size = 4000 * 4

    def __init__(self):
        self.buffered = 0
        self.written = b""

    def bufferSize(self):
        return self.size

    def bytesFree(self):
        self.buffered = max(0, self.buffered - 4000)
        return self.size - self.buffered

    def write(self, data):
        self.written += data
        self.buffered += len(data)
        return len(data)

    def reset(self):
        pass

    deleteLater = reset


@pytest.fixture
def sinks():
    return []


@pytest.fixture
def panel(qapp, sinks):
    if not isinstance(qapp, QApplication):
        pytest.skip("needs a QApplication")

    def factory(rate):
        sinks.append(FakeSink())
        return sinks[-1], sinks[-1]
    panel = PlayerPanel(sink_factory=factory)
    yield panel
    panel.playback.stop()


def make_job(tmp_path, frames=8000):
    def write(name, value):
        path = str(tmp_path / f"{name}.wav")
        soundfile.write(path, numpy.full((frames, 2), value, dtype="float32"), 8000)
        return path
    job = Job("/music/song.mp3", "song.mp3", str(tmp_path), "openunmix", None)
    job.takes.append(Take("song", write("source", 0.1), [0.1] * 1000, frames / 8000))
    stems = [{"name": name, "path": write(name, 0.2), "peaks": [0.2] * 1000}
             for name in ("drums", "vocals")]
    return job, stems


def names(panel):
    return [row.name for row in panel.rows]


def test_original_is_replaced_by_the_stems(panel, tmp_path):
    job, stems = make_job(tmp_path)
    take = job.takes[0]
    panel.show_job(job)
    assert names(panel) == ["original"]

    take.add_preview({"stems": ["drums", "vocals"], "bin": 0, "peaks": [[0.2] * 10] * 2})
    panel.show_job(job)
    assert names(panel) == ["vocals", "drums"]
    wave = panel.rows[0].wave
    assert wave.peaks[9:11] == [0.2, None]
    assert take.separated == 0.01
    assert not panel.remaining.isHidden()
    assert panel.rows[0].mute.isHidden()

    take.set_stems(stems)
    panel.show_job(job)
    assert names(panel) == ["vocals", "drums"]
    assert not panel.rows[0].mute.isHidden()
    assert panel.remaining.isHidden()
    panel.resize(400, 200)
    panel.grab()  # paints

    panel.show_job(None)
    assert names(panel) == [] and not panel.play_button.isEnabled()


def test_plays_to_the_end(panel, sinks, tmp_path):
    job, _stems = make_job(tmp_path)
    panel.show_job(job)
    panel.toggle()
    assert panel.playback.playing
    wait_until(lambda: not panel.playback.playing)
    assert len(sinks[0].written) == 8000 * 4


def test_playback_goes_on_with_the_stems(panel, sinks, tmp_path):
    job, stems = make_job(tmp_path, frames=80000)
    panel.show_job(job)
    panel._seek(0.5)
    panel.toggle()
    job.takes[0].set_stems(stems)
    panel.show_job(job)
    assert panel.playback.playing and len(sinks) == 2
    assert panel._position >= 5.0
    panel.rows[1].solo.setChecked(True)
    assert panel.playback._mixer.audible == {1}
    panel.rows[1].solo.setChecked(False)
    panel.rows[0].mute.setChecked(True)
    assert panel.playback._mixer.audible == {1}


def test_playback_failure_is_reported(panel, tmp_path):
    job, _stems = make_job(tmp_path)
    job.takes[0].source_path = str(tmp_path / "gone.wav")
    messages = []
    panel.failed.connect(messages.append)
    panel.show_job(job)
    assert not panel.play_button.isEnabled()
    panel._play()
    assert not panel.playback.playing and "Can't play" in messages[0]


def test_seeking_while_playing_keeps_the_audio_output(panel, sinks, tmp_path):
    job, _stems = make_job(tmp_path, frames=80000)
    panel.show_job(job)
    panel.toggle()
    for fraction in (0.2, 0.4, 0.6):
        panel._seek(fraction)
    assert panel.playback._mixer.position == 48000
    assert panel.playback.playing and len(sinks) == 1


def test_original_remains_right_of_the_progress_point(panel, tmp_path):
    job, _stems = make_job(tmp_path)
    take = job.takes[0]
    take.source_peaks = [0.9] * 1000
    take.add_preview({"stems": ["drums", "vocals"], "bin": 0, "peaks": [[0.0] * 120] * 2})
    panel.resize(1000, 300)
    panel.show()
    panel.show_job(job)
    wait_until(lambda: panel.rows[0].wave.width() > 500)
    wave, content = panel.rows[0].wave, panel.remaining.parentWidget()
    image = content.grab().toImage()
    left = wave.mapTo(content, wave.rect().topLeft()).x()
    # Between the two rows' middles: only the original's wave is that high.
    y = int(content.height() * 0.4)

    def color_at(fraction):
        return image.pixelColor(int(left + fraction * wave.width()), y).name()
    assert color_at(0.10) != ORIGINAL_COLOR
    assert color_at(0.14) == ORIGINAL_COLOR and color_at(0.9) == ORIGINAL_COLOR
