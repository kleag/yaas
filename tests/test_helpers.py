import shutil
import subprocess

import numpy
import pytest
import soundfile

from yturl2mp3.helpers import (
    convert_local_to_flac, is_valid_playlist_url, is_valid_video_url)

VIDEO_ID = "dQw4w9WgXcQ"


@pytest.mark.parametrize("url", [
    f"https://www.youtube.com/watch?v={VIDEO_ID}",
    f"https://www.youtube.com/watch?v={VIDEO_ID}&list=PL123&index=2",
    f"https://www.youtube.com/watch?app=desktop&v={VIDEO_ID}",
    f"https://www.youtube.fr/watch?v={VIDEO_ID}",
    f"https://www.youtube.co.uk/watch?v={VIDEO_ID}",
    f"https://m.youtube.com/watch?v={VIDEO_ID}",
    f"https://music.youtube.com/watch?v={VIDEO_ID}",
    f"https://youtube.com/watch?v={VIDEO_ID}",
    f"https://www.youtube.com/shorts/{VIDEO_ID}",
    f"https://www.youtube.com/live/{VIDEO_ID}",
    f"https://youtu.be/{VIDEO_ID}",
    f"https://youtu.be/{VIDEO_ID}?t=42",
])
def test_valid_video_urls(url):
    assert is_valid_video_url(url)
    assert not is_valid_playlist_url(url)


@pytest.mark.parametrize("url", [
    "",
    "https://www.youtube.com",
    "https://www.youtube.com/",
    "https://www.youtube.com/results?search_query=bass",
    "https://www.youtube.com/watch?v=short",
    "https://www.youtube.com/@SomeChannel",
    f"https://www.notyoutube.com/watch?v={VIDEO_ID}",
    f"https://www.youtube.com.evil.example/watch?v={VIDEO_ID}",
    f"ftp://www.youtube.com/watch?v={VIDEO_ID}",
])
def test_invalid_video_urls(url):
    assert not is_valid_video_url(url)


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/playlist?list=PLx0sYbCqOb8TBPRdmBHs5Iftvv9TPboYG",
    "https://music.youtube.com/playlist?list=OLAK5uy_abc",
    "https://www.youtube.com/playlist?si=xyz&list=PL123",
])
def test_valid_playlist_urls(url):
    assert is_valid_playlist_url(url)
    assert not is_valid_video_url(url)


def test_invalid_playlist_urls():
    assert not is_valid_playlist_url("https://www.youtube.com/playlist")
    assert not is_valid_playlist_url("https://www.youtube.com/feed/playlists")


needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


@needs_ffmpeg
@pytest.mark.parametrize("channels, subtype", [
    (1, "PCM_16"), (2, "PCM_24"), (2, "FLOAT"), (6, "PCM_16")])
def test_convert_local_to_flac(tmp_path, channels, subtype):
    tone = 0.25 * numpy.sin(2 * numpy.pi * 440 * numpy.arange(48000) / 48000)
    source, flac = tmp_path / "in.wav", tmp_path / "out.flac"
    soundfile.write(source, numpy.stack([tone] * channels, axis=1), 48000, subtype=subtype)
    convert_local_to_flac(str(source), str(flac))
    data, rate = soundfile.read(flac)
    assert rate == 48000
    assert data.shape == (48000, 2)
    if channels == 2:
        assert numpy.allclose(data[:, 0], tone, atol=1e-3)
    else:
        # Up/downmixing may change the level, but not the signal.
        assert numpy.corrcoef(data[:, 0], tone)[0, 1] > 0.99


@needs_ffmpeg
def test_convert_local_to_flac_not_audio(tmp_path):
    source = tmp_path / "notes.mp3"
    source.write_text("not audio")
    with pytest.raises(RuntimeError, match="Could not read audio from notes.mp3") as ex:
        convert_local_to_flac(str(source), str(tmp_path / "out.flac"))
    assert len(str(ex.value).splitlines()) == 1


@needs_ffmpeg
def test_convert_local_to_flac_silent_video(tmp_path):
    source = tmp_path / "silent.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=1",
                    "-c:v", "mpeg4", str(source)], check=True)
    with pytest.raises(RuntimeError, match="^No audio track in silent.mkv$"):
        convert_local_to_flac(str(source), str(tmp_path / "out.flac"))
