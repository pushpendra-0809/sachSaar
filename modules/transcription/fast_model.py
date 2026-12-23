"""One shared, cached Faster-Whisper model loader tuned for speed.

Speed-ups over loading a fresh CPU model on every call:
  * the model is loaded once per (size, device, compute type) and reused across calls and Streamlit reruns
  * an NVIDIA GPU is used automatically when CUDA works (float16), with a silent fallback to CPU int8
  * on CPU, every core is used (cpu_threads = os.cpu_count())

Environment overrides:
  SACHSAAR_ASR_DEVICE   auto (default) | cuda | cpu
  SACHSAAR_ASR_COMPUTE  compute type, e.g. float16, int8_float16, int8 (default: float16 on GPU, int8 on CPU)
  SACHSAAR_ASR_BEAM     beam size; 1 = greedy and fastest, 5 = most accurate (default 5)
"""
from __future__ import annotations

import logging
import os
import threading
from functools import lru_cache
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

DEFAULT_BEAM = 5
_lock = threading.Lock()
_dll_handles: list[Any] = []
_dll_dirs_registered: set[str] = set()


def _register_cuda_dlls() -> None:
    """On Windows, make pip-installed CUDA libraries (nvidia-cublas-cu12, nvidia-cudnn-cu12) findable."""
    if os.name != "nt":
        return
    import ctypes
    import site
    import sys

    roots = [*site.getsitepackages(), site.getusersitepackages(), *sys.path]
    extra_cuda = os.getenv("SACHSAAR_CUDA_DIR", "").strip()
    if extra_cuda:
        roots.insert(0, extra_cuda)
    found_dirs: list[str] = []
    for root in roots:
        nvidia = os.path.join(str(root), "nvidia")
        if not os.path.isdir(nvidia):
            continue
        for pkg in os.listdir(nvidia):
            for sub in ("bin", os.path.join("bin", "x64"), "lib"):
                bin_dir = os.path.join(nvidia, pkg, sub)
                if not os.path.isdir(bin_dir):
                    continue
                found_dirs.append(bin_dir)
                if bin_dir not in os.environ.get("PATH", ""):
                    os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")
                if bin_dir not in _dll_dirs_registered:
                    _dll_dirs_registered.add(bin_dir)
                    try:
                        _dll_handles.append(os.add_dll_directory(bin_dir))
                    except OSError:
                        pass
    # Preload core CUDA/cuDNN DLLs so CTranslate2's LoadLibraryA resolves them in-process.
    for dll_name in ("cublasLt64_12.dll", "cublas64_12.dll", "cudnn_ops64_9.dll", "cudnn_cnn64_9.dll", "cudnn64_9.dll"):
        for d in found_dirs:
            full = os.path.join(d, dll_name)
            if os.path.isfile(full):
                try:
                    ctypes.WinDLL(full)
                except OSError:
                    pass
                break


def beam_size(override: int | None = None) -> int:
    if override is not None:
        return max(1, int(override))
    try:
        return max(1, int(os.getenv("SACHSAAR_ASR_BEAM", DEFAULT_BEAM)))
    except ValueError:
        return DEFAULT_BEAM


def _cuda_available() -> bool:
    _register_cuda_dlls()
    try:
        import ctranslate2

        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def _candidates() -> list[tuple[str, str]]:
    wanted = os.getenv("SACHSAAR_ASR_DEVICE", "auto").strip().lower()
    compute = os.getenv("SACHSAAR_ASR_COMPUTE", "").strip().lower()
    out: list[tuple[str, str]] = []
    if wanted in ("auto", "cuda", "gpu") and _cuda_available():
        out += [("cuda", compute or "float16"), ("cuda", "int8_float16")]
    out.append(("cpu", compute if compute and wanted == "cpu" else "int8"))
    seen, unique = set(), []
    for c in out:
        if c not in seen:
            seen.add(c)
            unique.append(c)
    return unique


def _instantiate(model_size: str, kwargs: dict[str, Any]) -> Any:
    """Prefer an already-cached local model snapshot to avoid network stalls offline."""
    from faster_whisper import WhisperModel

    root = os.getenv("HF_HUB_CACHE", "").strip() or None
    if root:
        try:
            return WhisperModel(model_size, download_root=root, local_files_only=True, **kwargs)
        except Exception:
            pass
    try:
        return WhisperModel(model_size, local_files_only=True, **kwargs)
    except Exception:
        return WhisperModel(model_size, download_root=root, **kwargs)


@lru_cache(maxsize=4)
def _load(model_size: str) -> tuple[Any, str, str]:
    _register_cuda_dlls()
    last_err: Exception | None = None
    for device, compute in _candidates():
        try:
            kwargs: dict[str, Any] = {"device": device, "compute_type": compute}
            if device == "cpu":
                kwargs["cpu_threads"] = os.cpu_count() or 4
            model = _instantiate(model_size, kwargs)
            # Warm-up: proves the CUDA libraries (cuBLAS / cuDNN) really load, and primes kernels.
            segments, _ = model.transcribe(np.zeros(16000, dtype=np.float32), language="en", beam_size=1)
            list(segments)
            log.info("Faster-Whisper %s loaded on %s (%s)", model_size, device, compute)
            return model, device, compute
        except Exception as err:  # missing CUDA DLLs, unsupported compute type, out of GPU memory ...
            log.warning("Faster-Whisper %s on %s/%s unavailable: %s", model_size, device, compute, err)
            last_err = err
    raise RuntimeError(f"Could not load Faster-Whisper model '{model_size}': {last_err}")


def get_model(model_size: str, factory: Any = None) -> tuple[Any, str, str]:
    """Return (model, device, compute_type); loaded once and reused.

    ``factory`` is the WhisperModel class to use. When it is not the real Faster-Whisper class (a test double),
    it is called plainly on CPU int8 with no caching, GPU probing or warm-up.
    """
    if factory is None:
        from faster_whisper import WhisperModel as factory  # noqa: N813
    if not str(getattr(factory, "__module__", "")).startswith("faster_whisper"):
        return factory(model_size, device="cpu", compute_type="int8"), "cpu", "int8"
    with _lock:
        return _load(model_size)


def clear_cache() -> None:
    _load.cache_clear()
