"""Provisioning and lifecycle management for an on-demand, GPU-enabled
extraction environment.

The packaged Windows/macOS/Linux installers bundle CPU-only torch (see
[tool.uv.sources] in pyproject.toml) to stay under GitHub Releases' 2GB
per-asset limit. This module lets a user with an NVIDIA/CUDA GPU opt back
into GPU acceleration from within the app, without redownloading the
installer: it provisions a separate, self-contained Python environment
(via the `uv` binary bundled into the frozen app) with CUDA-capable torch,
and `yaas.worker.Worker` runs extraction there as a subprocess instead of
in-process when it's ready.

NVIDIA CUDA has no macOS equivalent, so this separate environment is
Windows/Linux only; see `is_supported_platform()`. On Apple Silicon Macs no
extra environment is needed at all: PyTorch only publishes one macOS arm64
build, so even the "CPU-only" torch bundled into the dmg supports Apple's
Metal (MPS) backend, and the bundled onnxruntime ships CoreML support.
`audio_separator` picks both up automatically, and `separate_worker` does
the same for OpenUnmix; see `is_apple_silicon()` / `mps_available()`.
"""
import json
import os
import platform
import re
import shutil
import subprocess
import sys

from . import __version__

GPU_ENV_DIRNAME = "gpu-env"

# torch/torchaudio/torchcodec/torchvision are installed from PyTorch's own
# CUDA wheel index, unlike the CPU-only pin used for the frozen app's own
# build (see [tool.uv.sources] in pyproject.toml). Not from PyPI: its
# Windows torch wheels are CPU-only (only its Linux ones use CUDA).
TORCH_PACKAGES = ["torch", "torchaudio", "torchcodec", "torchvision"]
CUDA_INDEX_URL = "https://download.pytorch.org/whl/{variant}"
# Installed from PyPI in a second step, which keeps the CUDA torch above as
# it already satisfies their requirements.
BACKEND_PACKAGES = ["openunmix", "audio_separator[gpu]"]


def is_supported_platform():
    """NVIDIA CUDA doesn't exist on macOS; this feature is Windows/Linux only."""
    return sys.platform != "darwin"


def is_apple_silicon():
    return sys.platform == "darwin" and platform.machine() == "arm64"


def mps_available():
    """Whether the in-process (bundled) torch can use Apple's Metal (MPS)
    GPU backend. Needs no separate environment, unlike CUDA above."""
    try:
        import torch
    except ImportError:
        return False
    return torch.backends.mps.is_available()


def env_python(env_dir):
    if sys.platform == "win32":
        return os.path.join(env_dir, "Scripts", "python.exe")
    return os.path.join(env_dir, "bin", "python")


def _version_stamp_path(env_dir):
    return os.path.join(env_dir, ".yaas-version")


def find_uv_binary():
    """Locate the `uv` binary bundled into the frozen app. Falls back to a
    system-installed `uv` on PATH, so this also works in dev/source mode
    (not frozen with PyInstaller) without any extra setup."""
    exe_name = "uv.exe" if sys.platform == "win32" else "uv"
    if getattr(sys, "frozen", False):
        candidate = os.path.join(sys._MEIPASS, exe_name)
        if os.path.exists(candidate):
            return candidate
    return shutil.which("uv")


def _separate_worker_script():
    """Path to the standalone separate_worker.py *file* (not the importable
    module) so it can be handed to a different Python interpreter (the GPU
    env's) that doesn't have the `yaas` package installed at all."""
    if getattr(sys, "frozen", False):
        candidate = os.path.join(sys._MEIPASS, "separate_worker.py")
        if os.path.exists(candidate):
            return candidate
    return os.path.join(os.path.dirname(__file__), "separate_worker.py")


def status(env_dir):
    """Returns one of "not_installed", "stale", "ready"."""
    if not os.path.exists(env_python(env_dir)):
        return "not_installed"
    stamp_path = _version_stamp_path(env_dir)
    if not os.path.exists(stamp_path):
        return "stale"
    with open(stamp_path) as f:
        stamped_version = f.read().strip()
    if stamped_version != __version__:
        return "stale"
    return "ready"


def _run_streamed(cmd, status_cb):
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, bufsize=1)
    for line in proc.stdout:
        line = line.rstrip("\n")
        if line:
            status_cb(line)
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed (exit {proc.returncode}): {' '.join(cmd)}")


def cuda_wheel_variant():
    """The PyTorch CUDA build to install. cu126 runs on the widest range of
    NVIDIA GPUs and drivers, but has no kernels for Blackwell GPUs (compute
    capability 10 and up, e.g. RTX 50xx), which need CUDA 13 (cu130, driver
    580+). CUDA 13 in turn dropped the GPUs before Turing, so it's only used
    when nvidia-smi reports a Blackwell GPU."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=compute_cap", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return "cu126"
    caps = [float(c) for c in re.findall(r"\d+\.\d+", out)]
    return "cu130" if caps and max(caps) >= 10 else "cu126"


def check_cuda_available(env_dir):
    result = subprocess.run(
        [env_python(env_dir), "-c", "import torch; print(torch.cuda.is_available())"],
        capture_output=True, text=True, timeout=120)
    return result.returncode == 0 and result.stdout.strip() == "True"


def install(env_dir, status_cb):
    uv = find_uv_binary()
    if not uv:
        raise RuntimeError(
            "The 'uv' tool required to install GPU support was not found "
            "(neither bundled with this build nor available on PATH).")

    if os.path.exists(env_dir):
        status_cb("Removing previous GPU environment...")
        uninstall(env_dir)

    status_cb("Creating an isolated Python environment for GPU acceleration...")
    _run_streamed([uv, "venv", env_dir, "--python", "3.12"], status_cb)

    variant = cuda_wheel_variant()
    status_cb(f"Installing GPU-accelerated PyTorch ({variant}; this downloads "
              "several GB, please be patient)...")
    _run_streamed(
        [uv, "pip", "install", "--python", env_python(env_dir),
         "--index-url", CUDA_INDEX_URL.format(variant=variant), *TORCH_PACKAGES],
        status_cb)
    status_cb("Installing the separation backends...")
    _run_streamed(
        [uv, "pip", "install", "--python", env_python(env_dir), *BACKEND_PACKAGES],
        status_cb)

    with open(_version_stamp_path(env_dir), "w") as f:
        f.write(__version__)

    status_cb("Verifying GPU availability...")
    if check_cuda_available(env_dir):
        status_cb("GPU acceleration is ready: a CUDA-capable GPU was detected.")
    else:
        status_cb(
            "Installation finished, but no CUDA-capable GPU was detected on "
            "this machine (or its driver isn't set up). Extraction using "
            "this environment will still work, just on CPU.")


def uninstall(env_dir):
    shutil.rmtree(env_dir, ignore_errors=True)


def run_extraction(env_dir, flac_path, out_dir, backend, model, status_cb, progress_cb,
                   model_dir=None, on_start=None, preview_cb=None):
    """Runs separate_worker.py as a subprocess inside the GPU env, parsing
    its stdout protocol (YAAS_STATUS/YAAS_PROGRESS/YAAS_PREVIEW/YAAS_OUTPUT/
    YAAS_ERROR/YAAS_DONE) into the same status_cb/progress_cb/preview_cb callbacks the in-process
    path uses. on_start, if given, receives the Popen object, so the caller
    can kill it to cancel the extraction. Returns the written stems' paths."""
    cmd = [env_python(env_dir), _separate_worker_script(),
           flac_path, out_dir, "--backend", backend]
    if model:
        cmd += ["--model", model]
    if model_dir:
        cmd += ["--model-dir", model_dir]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, bufsize=1)
    if on_start is not None:
        on_start(proc)
    error_message = None
    output_files = []
    try:
        for line in proc.stdout:
            line = line.rstrip("\n")
            if line.startswith("YAAS_STATUS "):
                status_cb(line[len("YAAS_STATUS "):])
            elif line.startswith("YAAS_PROGRESS "):
                progress_cb(int(line[len("YAAS_PROGRESS "):]))
            elif line.startswith("YAAS_PREVIEW "):
                if preview_cb is not None:
                    preview_cb(json.loads(line[len("YAAS_PREVIEW "):]))
            elif line.startswith("YAAS_OUTPUT "):
                output_files.append(line[len("YAAS_OUTPUT "):])
            elif line.startswith("YAAS_ERROR "):
                error_message = line[len("YAAS_ERROR "):]
            elif line == "YAAS_DONE":
                pass
            elif line:
                status_cb(line)
    except BaseException:
        # A callback raised (Worker's do once cancelled): don't leave the
        # extraction running with no one listening.
        proc.kill()
        proc.wait()
        raise
    proc.wait()
    if error_message:
        raise RuntimeError(error_message)
    if proc.returncode != 0:
        raise RuntimeError(f"GPU extraction subprocess exited with code {proc.returncode}")
    return output_files
