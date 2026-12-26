import numpy
import pytest
import soundfile
import torch

from yaas.audio import Mixer, read_peaks, stem_name
from yaas.jobs import Take
from yaas.separate_worker import PREVIEW_BINS, _preview


def write(path, value, frames, rate=44100, channels=2):
    soundfile.write(path, numpy.full((frames, channels), value, dtype="float32"), rate,
                    subtype="FLOAT")
    return str(path)


def samples(data):
    return numpy.frombuffer(data, dtype="<i2").reshape(-1, 2) / 32767


@pytest.mark.parametrize("path, name", [
    ("/out/song_(Vocals)_BS-Roformer-SW.wav", "vocals"),
    ("/out/My (Live) song_(Remix)_(Drums)_htdemucs_6s.wav", "drums"),
    ("/out/song_bass.wav", "bass"),
])
def test_stem_name(path, name):
    assert stem_name(path) == name


def test_read_peaks(tmp_path):
    data = numpy.zeros(44100, dtype="float32")
    data[22050:] = -0.5
    soundfile.write(tmp_path / "a.wav", data, 44100, subtype="FLOAT")
    peaks = read_peaks(str(tmp_path / "a.wav"), bins=10)
    assert peaks == [0.0] * 5 + [0.5] * 5


def test_mixer_sums_audible_files_in_sync(tmp_path):
    mixer = Mixer([write(tmp_path / "a.wav", 0.25, 100),
                   write(tmp_path / "b.wav", 0.5, 60, channels=1)])
    assert samples(mixer.read(50)) == pytest.approx(0.75, abs=1e-3)
    mixer.audible = {1}
    data = samples(mixer.read(1000))  # b ends 10 frames later, a 50
    assert len(data) == 50
    assert data[:10] == pytest.approx(0.5, abs=1e-3)
    assert not data[10:].any()
    assert mixer.read(10) == b""
    mixer.audible = {0, 1}
    mixer.seek(55)
    assert samples(mixer.read(5)) == pytest.approx(0.75, abs=1e-3)
    mixer.close()


def test_previews_of_overlapping_chunks_cover_the_track():
    total, size, step = 100_003, 30_000, 7_000
    take = Take("song", "/work/song.flac", [], 1.0)
    track = torch.linspace(0, 0.9, total).repeat(2, 2, 1)
    track[1] = 0.1
    starts = [*range(0, total - size, step), total - size]
    for start in starts:
        take.add_preview(_preview(["Vocals", "Drums"], track[..., start:start + size],
                                  start, total))
    assert list(take.previews) == ["vocals", "drums"]
    vocals = take.previews["vocals"]
    assert len(vocals) == PREVIEW_BINS
    assert vocals == pytest.approx(numpy.linspace(0, 0.9, PREVIEW_BINS), abs=3e-3)
    assert take.previews["drums"] == pytest.approx([0.1] * PREVIEW_BINS)


def test_preview_of_a_first_chunk_leaves_the_rest_unknown():
    take = Take("song", "/work/song.flac", [], 1.0)
    take.add_preview(_preview(["vocals"], torch.ones(1, 2, 2500), 0, 10_000))
    vocals = take.previews["vocals"]
    assert vocals[:250] == [1.0] * 250 and vocals[250:] == [None] * 750
