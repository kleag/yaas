"""What the player needs from audio files, free of Qt: overview peaks to draw
their waves, and a mixer playing several stems in sync."""
import os
import re

import numpy
import soundfile

from .separate_worker import PREVIEW_BINS

# The order stems are shown in, whatever order the model writes them in.
STEM_ORDER = ["vocals", "drums", "bass", "guitar", "piano", "other"]


def read_peaks(path, bins=PREVIEW_BINS):
    """The file's overview: at most `bins` absolute peaks (0-1), one per
    slice of equal duration."""
    with soundfile.SoundFile(path) as f:
        size = max(1, -(-f.frames // bins))
        return [round(float(numpy.abs(block).max(initial=0.0)), 3)
                for block in f.blocks(blocksize=size, dtype="float32")]


def read_duration(path):
    """In seconds."""
    return soundfile.info(path).duration


def stem_name(path):
    """"song_(Vocals)_BS-Roformer-SW.wav" (audio_separator) or
    "song_vocals.wav" (OpenUnmix) -> "vocals"."""
    base = os.path.splitext(os.path.basename(path))[0]
    names = re.findall(r"_\(([^()]+)\)", base)
    return (names[-1] if names else base.rsplit("_", 1)[-1]).lower()


def stem_sort_key(name):
    return (STEM_ORDER.index(name) if name in STEM_ORDER else len(STEM_ORDER), name)


class Mixer:
    """Reads the sum of several files of the same sample rate, as 16-bit
    stereo. The files are only open while the mixer exists: on Windows, an
    open file can't be replaced or removed."""

    def __init__(self, paths):
        self._files = []
        try:
            for path in paths:
                self._files.append(soundfile.SoundFile(path))
        except Exception:
            self.close()
            raise
        self.rate = self._files[0].samplerate
        self.frames = max(f.frames for f in self._files)
        self.position = 0
        # Indices of the files to hear.
        self.audible = set(range(len(self._files)))

    def seek(self, frame):
        self.position = min(max(0, int(frame)), self.frames)
        for f in self._files:
            f.seek(min(self.position, f.frames))

    def read(self, frames):
        """Up to `frames` frames, as bytes; empty at the end."""
        frames = min(frames, self.frames - self.position)
        mix = numpy.zeros((frames, 2), dtype="float32")
        for i, f in enumerate(self._files):
            # Muted files are read too, to stay in sync.
            data = f.read(frames, dtype="float32", always_2d=True)
            if i in self.audible:
                mix[:len(data)] += data[:, :2]  # mono is broadcast to both
        self.position += frames
        return (numpy.clip(mix, -1.0, 1.0) * 32767).astype("<i2").tobytes()

    def close(self):
        for f in self._files:
            f.close()
        self._files = []
