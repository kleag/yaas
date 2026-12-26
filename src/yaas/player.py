"""The player: the waves of a job's original audio and stems, and their
synchronized playback."""
import os

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QScrollArea,
                               QSizePolicy, QStyle, QToolButton, QVBoxLayout,
                               QWidget)

from .audio import Mixer, stem_sort_key

# Broad except: on Linux, it links to system sound libraries which may be
# missing. The waves are still worth showing.
try:
    from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices, QtAudio
    HAS_AUDIO_OUTPUT = True
except Exception as ex:
    print(f"Playback unavailable: {ex}")
    HAS_AUDIO_OUTPUT = False

FRAME_BYTES = 4  # 16-bit stereo
BUFFER_S = 0.3
FEED_INTERVAL_MS = 30

ORIGINAL_COLOR = "#8a8f98"
STEM_COLORS = {
    "vocals": "#e0559a", "drums": "#e8873a", "bass": "#4f8fe6",
    "guitar": "#3dae6b", "piano": "#a06be0", "other": "#2fa8b5",
}


def open_sink(rate):
    """Returns the started audio output and the device to write to."""
    if not HAS_AUDIO_OUTPUT:
        raise RuntimeError("Qt's audio output could not be loaded")
    device = QMediaDevices.defaultAudioOutput()
    if device.isNull():
        raise RuntimeError("no audio output device")
    audio_format = QAudioFormat()
    audio_format.setSampleRate(rate)
    audio_format.setChannelCount(2)
    audio_format.setSampleFormat(QAudioFormat.Int16)
    sink = QAudioSink(device, audio_format)
    sink.setBufferSize(int(rate * BUFFER_S) * FRAME_BYTES)
    output = sink.start()
    if output is None or sink.error() != QtAudio.NoError:
        raise RuntimeError(f"the audio output failed to start ({sink.error()})")
    return sink, output


class Playback(QWidget):
    """Plays a Mixer by feeding the audio output from a timer, on the UI
    thread. (An invisible widget only to be owned by the panel.)"""
    # The playing position, in seconds.
    moved = Signal(float)
    # Whether it plays.
    changed = Signal(bool)
    failed = Signal(str)

    def __init__(self, parent=None, sink_factory=open_sink):
        super().__init__(parent)
        self.hide()
        self._sink_factory = sink_factory
        self._mixer = self._sink = self._output = None
        self._pending = b""
        self._timer = QTimer(self, interval=FEED_INTERVAL_MS)
        self._timer.timeout.connect(self._feed)

    @property
    def playing(self):
        return self._mixer is not None

    def play(self, paths, audible, seconds):
        self.stop()
        try:
            self._mixer = Mixer(paths)
            self._mixer.audible = set(audible)
            self._mixer.seek(seconds * self._mixer.rate)
            self._sink, self._output = self._sink_factory(self._mixer.rate)
        except Exception as ex:
            self._release()
            self.failed.emit(f"Can't play: {ex}")
            return
        self._timer.start()
        self.changed.emit(True)
        self._feed()

    def stop(self):
        if self.playing:
            self._release()
            self.changed.emit(False)

    def seek(self, seconds):
        if self.playing:
            self._mixer.seek(seconds * self._mixer.rate)
            self._pending = b""

    def set_audible(self, audible):
        if self.playing:
            self._mixer.audible = set(audible)

    def _release(self):
        self._timer.stop()
        if self._sink is not None:
            self._sink.reset()
            self._sink.deleteLater()
        if self._mixer is not None:
            self._mixer.close()
        self._mixer = self._sink = self._output = None
        self._pending = b""

    def _buffered_bytes(self):
        return max(0, self._sink.bufferSize() - self._sink.bytesFree()) + len(self._pending)

    @Slot()
    def _feed(self):
        try:
            free = self._sink.bytesFree()
            if free > len(self._pending):
                self._pending += self._mixer.read((free - len(self._pending)) // FRAME_BYTES)
            if self._pending:
                written = self._output.write(self._pending)
                self._pending = self._pending[max(0, written):]
        except Exception as ex:
            self.stop()
            self.failed.emit(f"Playback stopped: {ex}")
            return
        buffered = self._buffered_bytes() // FRAME_BYTES
        if self._mixer.position >= self._mixer.frames and not buffered:
            self.stop()
            self.moved.emit(0.0)
            return
        self.moved.emit(max(0, self._mixer.position - buffered) / self._mixer.rate)


def draw_wave(painter, peaks, color, columns, width, height):
    """Draws the pixel columns (a range) of a wave `width` wide. Peaks which
    are None, not known yet, are left blank."""
    middle = height / 2
    for x in columns:
        first = x * len(peaks) // width
        last = max(first + 1, (x + 1) * len(peaks) // width)
        # The highest of the peaks sharing this column.
        peak = max((p for p in peaks[first:last] if p is not None), default=None)
        if peak is not None:
            half = max(0.5, peak * (middle - 2))
            painter.fillRect(QRectF(x, middle - half, 1, 2 * half), color)


class WaveView(QWidget):
    """One wave."""
    seek = Signal(float)  # where the user clicked, 0-1

    def __init__(self, color):
        super().__init__()
        self.color = QColor(color)
        self.peaks = []
        self.cursor = 0.0
        self.dimmed = False
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_peaks(self, peaks):
        self.peaks = peaks
        self.update()

    def set_cursor(self, fraction):
        old, self.cursor = self.cursor, fraction
        for x in (old, fraction):
            self.update(int(x * self.width()) - 2, 0, 5, self.height())

    def set_dimmed(self, dimmed):
        self.dimmed = dimmed
        self.update()

    def mousePressEvent(self, event):
        self._seek_to(event)

    def mouseMoveEvent(self, event):
        self._seek_to(event)

    def _seek_to(self, event):
        if event.buttons() & Qt.LeftButton:
            self.seek.emit(min(1.0, max(0.0, event.position().x() / max(1, self.width()))))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(event.rect(), self.palette().color(QPalette.Base))
        width = self.width()
        color = QColor(self.color)
        if self.dimmed:
            color.setAlpha(70)
        columns = range(max(0, event.rect().left()), min(width, event.rect().right() + 1))
        draw_wave(painter, self.peaks, color, columns, width, self.height())
        painter.fillRect(QRectF(int(self.cursor * width), 0, 1, self.height()),
                         self.palette().color(QPalette.Text))


class RemainingOriginal(QWidget):
    """During the separation, what remains of the original's wave: drawn over
    all the stems' rows, right of the point the model got to. Clicks go
    through it, to the rows."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.peaks = []
        self.start = 0.0  # 0-1
        self.wave = None  # any of the rows' WaveViews, to align with
        parent.installEventFilter(self)
        self.hide()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Resize:
            self.resize(watched.size())
        return False

    def show_from(self, start, peaks, wave):
        self.start, self.peaks, self.wave = start, peaks, wave
        self.resize(self.parentWidget().size())
        self.show()
        self.raise_()
        self.update()

    def clear(self):
        self.hide()
        self.wave = None

    def paintEvent(self, event):
        if self.wave is None:
            return
        painter = QPainter(self)
        painter.translate(self.wave.mapTo(self.parentWidget(), QPoint(0, 0)).x(), 0)
        width, height = self.wave.width(), self.height()
        first = int(self.start * width)
        painter.fillRect(first, 0, width - first, height, self.palette().color(QPalette.Base))
        draw_wave(painter, self.peaks, QColor(ORIGINAL_COLOR), range(first, width),
                  width, height)
        cursor = int(self.wave.cursor * width)
        if cursor >= first:
            painter.fillRect(cursor, 0, 1, height, self.palette().color(QPalette.Text))


class TrackRow(QWidget):
    """A track's name, Mute and Solo buttons, and wave."""
    mix_changed = Signal()

    def __init__(self, name, color, mixable):
        super().__init__()
        self.name = name
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        label = QLabel(name.capitalize())
        layout.addWidget(label)
        self.mute = self._button("M", f"Mute {name}")
        self.solo = self._button("S", f"Only play {name} (and other soloed stems)")
        for button in (self.mute, self.solo):
            button.setVisible(mixable)
            layout.addWidget(button)
        # Keep the waves in place when the buttons appear.
        buttons = 2 * (self.mute.sizeHint().width() + layout.spacing())
        label.setFixedWidth(64 + (0 if mixable else buttons))
        self.wave = WaveView(color)
        # Lower while separating, for the original drawn over all the rows
        # to fit without scrolling.
        self.wave.setMinimumHeight(34 if mixable else 14)
        layout.addWidget(self.wave, 1)

    def _button(self, text, tooltip):
        button = QToolButton()
        button.setText(text)
        button.setToolTip(tooltip)
        button.setCheckable(True)
        button.toggled.connect(self.mix_changed)
        return button


def _format_time(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02}"


class PlayerPanel(QWidget):
    """Shows a job's take (see jobs.Take): the original's wave, which the
    stems' gradually replace, from left to right, as they're computed: at
    12%, the stems fill the left 12%, and the original the other 88%."""
    failed = Signal(str)

    def __init__(self, parent=None, sink_factory=open_sink):
        super().__init__(parent)
        self.job = None
        self.take = None
        self.rows = []
        self._rows_key = None
        self._position = 0.0
        self._duration = 0.0

        self.play_button = QToolButton()
        self.play_button.clicked.connect(self.toggle)
        self.title = QLabel()
        self.title.setTextFormat(Qt.PlainText)
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.take_combo = QComboBox()
        self.take_combo.setToolTip("The playlist's video to show")
        self.take_combo.activated.connect(self._take_chosen)
        self.take_combo.hide()
        self.time = QLabel()

        header = QHBoxLayout()
        header.addWidget(self.play_button)
        header.addWidget(self.title, 1)
        header.addWidget(self.take_combo, 1)
        header.addWidget(self.time)

        content = QWidget()
        self.rows_layout = QVBoxLayout(content)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(2)
        self.remaining = RemainingOriginal(content)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        scroll.setMinimumHeight(60)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(header)
        layout.addWidget(scroll, 1)

        self.playback = Playback(self, sink_factory)
        self.playback.moved.connect(self._moved)
        self.playback.changed.connect(self._playing_changed)
        self.playback.failed.connect(self.failed)
        self.show_job(None)

    # What is shown

    def show_job(self, job):
        """Shows the job's latest take. Call it again when they change."""
        same_job = job is self.job
        takes = job.takes if job is not None else []
        # In a playlist, follow the video being processed, unless the user
        # is looking at, or listening to, another one.
        was_last = (not same_job or self.take is None
                    or self.take_combo.currentIndex() == self.take_combo.count() - 1)
        self.job = job
        if same_job and self.take in takes and (self.playback.playing or not was_last):
            take = self.take
        else:
            take = takes[-1] if takes else None
        if not same_job or self.take_combo.count() != len(takes):
            self.take_combo.clear()
            self.take_combo.addItems([t.title for t in takes])
        if take is not None:
            self.take_combo.setCurrentIndex(takes.index(take))
        self.take_combo.setVisible(len(takes) > 1)
        self.title.setVisible(len(takes) <= 1)
        self._show_take(take)

    @Slot(int)
    def _take_chosen(self, index):
        self._show_take(self.job.takes[index])

    def _show_take(self, take):
        if take is not self.take:
            self.playback.stop()
            self.take = take
            self._rows_key = None
            self._position = 0.0
        if take is not None:
            self.title.setText(take.title)
        elif self.job is not None:
            self.title.setText(self.job.title)
        else:
            self.title.setText("The waves of the audio being split appear here.")
        self._update_rows()
        self._update_controls()

    def _tracks(self):
        """(name, color, peaks) of the rows to show."""
        take = self.take
        if take is None:
            return []
        if take.stems:
            return [(s["name"], STEM_COLORS.get(s["name"], ORIGINAL_COLOR), s["peaks"])
                    for s in take.stems]
        if take.previews:
            return [(name, STEM_COLORS.get(name, ORIGINAL_COLOR),
                     take.previews[name])
                    for name in sorted(take.previews, key=stem_sort_key)]
        return [("original", ORIGINAL_COLOR, take.source_peaks)]

    def _update_rows(self):
        tracks = self._tracks()
        final = bool(self.take and self.take.stems)
        key = (final, [track[0] for track in tracks])
        if key != self._rows_key:
            self._rows_key = key
            for row in self.rows:
                self.rows_layout.removeWidget(row)
                row.hide()
                row.deleteLater()
            self.rows = []
            for name, color, _peaks in tracks:
                row = TrackRow(name, color, mixable=final)
                row.mix_changed.connect(self._mix_changed)
                row.wave.seek.connect(self._seek)
                self.rows.append(row)
                self.rows_layout.addWidget(row)
            if final and self.playback.playing:
                # The original was playing: go on with the stems.
                self._play()
        for row, (_name, _color, peaks) in zip(self.rows, tracks):
            row.wave.set_peaks(peaks)
        if self.take is not None and self.take.previews:
            self.remaining.show_from(self.take.separated, self.take.source_peaks,
                                     self.rows[0].wave)
        else:
            self.remaining.clear()
        self._show_position()

    # Playback

    def _paths(self):
        take = self.take
        if take is None:
            return []
        if take.stems:
            return [stem["path"] for stem in take.stems]
        return [take.source_path] if take.source_path else []

    def _audible(self):
        if not (self.take and self.take.stems):
            return {0}
        soloed = {i for i, row in enumerate(self.rows) if row.solo.isChecked()}
        return soloed or {i for i, row in enumerate(self.rows) if not row.mute.isChecked()}

    @Slot()
    def toggle(self):
        if self.playback.playing:
            self.playback.stop()
        else:
            self._play()

    def _play(self):
        paths = self._paths()
        if paths:
            self.playback.play(paths, self._audible(), self._position)

    @Slot()
    def _mix_changed(self):
        audible = self._audible()
        for i, row in enumerate(self.rows):
            row.wave.set_dimmed(i not in audible)
        self.playback.set_audible(audible)

    @Slot(float)
    def _seek(self, fraction):
        if not self._duration:
            return
        self._position = fraction * self._duration
        self._show_position()
        self.playback.seek(self._position)

    @Slot(float)
    def _moved(self, seconds):
        self._position = seconds
        self._show_position()

    @Slot(bool)
    def _playing_changed(self, _playing):
        self._update_controls()

    def _show_position(self):
        self._duration = self.take.duration if self.take else 0.0
        fraction = min(1.0, self._position / self._duration) if self._duration else 0.0
        for row in self.rows:
            row.wave.set_cursor(fraction)
        self.remaining.update()
        self.time.setText(f"{_format_time(self._position)} / {_format_time(self._duration)}"
                          if self._duration else "")

    def _update_controls(self):
        playing = self.playback.playing
        self.play_button.setIcon(self.style().standardIcon(
            QStyle.SP_MediaPause if playing else QStyle.SP_MediaPlay))
        self.play_button.setToolTip("Pause" if playing else "Play")
        self.play_button.setEnabled(
            playing or any(os.path.exists(path) for path in self._paths()))
