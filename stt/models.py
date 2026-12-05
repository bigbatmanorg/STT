"""The local speech model: download, verify, install, remove.

The package is pinned by the bundled ``model_manifest.json`` (copied from the
``bigbatmanorg/stt-models`` release): archive URL, size and SHA-256, and the
size and SHA-256 of every file inside. Install steps:

1. Download into ``<root>/<id>.tar.zst.part``; an existing part is resumed with an
   HTTP Range request. The finished archive must match the pinned size and hash.
2. Decompress (zstd, up to 1 GiB window as the package needs) and read the tar as a
   stream. Only the listed regular files are accepted, under the one top folder,
   each with its listed size and hash; anything else stops the install.
3. Files go into a private staging folder, which is renamed to ``<root>/<id>`` only
   when all of them are verified; then the archive is deleted.

Nothing from the package is executed. A crash leaves at most the ``.part`` file
(resumed next time) and a staging folder (removed by ``cleanup``).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tarfile
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files as package_files
from pathlib import Path, PurePosixPath
from typing import Any

from . import AppError

CHUNK = 1 << 20
TIMEOUT = 30.0  # seconds without data before a download is given up
WINDOW = 1 << 30  # zstd window the package was compressed with (--long=30)
STAMP = "installed.json"
Progress = Callable[[str, int, int], None]  # phase, done, total


class Cancelled(AppError):
    pass


@dataclass(frozen=True)
class Manifest:
    data: dict[str, Any]

    @classmethod
    def bundled(cls) -> Manifest:
        return cls(json.loads(package_files("stt").joinpath("model_manifest.json").read_text("utf-8")))

    @property
    def model_id(self) -> str:
        return str(self.data["model_id"])

    @property
    def files(self) -> dict[str, dict[str, Any]]:
        return dict(self.data["files"])

    @property
    def installed_size(self) -> int:
        return sum(int(f["size"]) for f in self.files.values())

    @property
    def archive_size(self) -> int:
        return int(self.data["archive_size"])

    @property
    def languages(self) -> dict[str, str]:
        return dict(self.data["languages"])


@dataclass(frozen=True)
class ModelPaths:
    root: Path
    offline_encoder: Path
    streaming_encoder: Path
    decoder: Path
    joiner: Path
    tokens: Path


class ModelManager:
    def __init__(self, root: Path, manifest: Manifest | None = None, opener: Any = None):
        self.root = root
        self.manifest = manifest or Manifest.bundled()
        self._open = opener or urllib.request.urlopen
        self._lock = threading.Lock()

    # ------------------------------------------------------------ paths and state

    @property
    def target(self) -> Path:
        return self.root / self.manifest.model_id

    @property
    def part(self) -> Path:
        return self.root / f"{self.manifest.model_id}.tar.zst.part"

    @property
    def staging(self) -> Path:
        return self.root / f".staging-{self.manifest.model_id}"

    def installed(self) -> bool:
        """Installed and complete (stamp present, every file with its size)."""
        if not (self.target / STAMP).is_file():
            return False
        for name, spec in self.manifest.files.items():
            path = self.target / name
            if not path.is_file() or path.stat().st_size != int(spec["size"]):
                return False
        return True

    def paths(self) -> ModelPaths:
        if not self.installed():
            raise AppError("The local model is not installed. Open Settings and press Download model.")
        m, t = self.manifest.data, self.target
        return ModelPaths(
            root=t,
            offline_encoder=t / m["offline_encoder"],
            streaming_encoder=t / m["streaming_encoder"],
            decoder=t / m["decoder"],
            joiner=t / m["joiner"],
            tokens=t / m["tokens"],
        )

    def partial_bytes(self) -> int:
        try:
            return self.part.stat().st_size
        except FileNotFoundError:
            return 0

    def space_needed(self) -> int:
        """Free bytes the remaining install needs (rest of the archive + files)."""
        return self.manifest.archive_size - self.partial_bytes() + self.manifest.installed_size

    def cleanup(self) -> None:
        """Remove a staging folder left by an interrupted install."""
        shutil.rmtree(self.staging, ignore_errors=True)

    def remove(self) -> None:
        with self._lock:
            self.cleanup()
            self.part.unlink(missing_ok=True)
            shutil.rmtree(self.target, ignore_errors=True)

    # ------------------------------------------------------------ install

    def install(self, progress: Progress, cancel: threading.Event) -> None:
        """Download (or resume), verify and install. Raises AppError or Cancelled."""
        if not self._lock.acquire(blocking=False):
            raise AppError("The model is already being downloaded.")
        try:
            if self.installed():
                return
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            free = shutil.disk_usage(self.root).free
            if free < self.space_needed():
                raise AppError(
                    f"Not enough free disk space for the model: {gb(self.space_needed())} needed in "
                    f"{self.root}, {gb(free)} free."
                )
            self._download(progress, cancel)
            self._verify_archive(progress, cancel)
            self._unpack(progress, cancel)
            self.part.unlink(missing_ok=True)
        finally:
            self._lock.release()

    def _download(self, progress: Progress, cancel: threading.Event) -> None:
        total = self.manifest.archive_size
        have = self.partial_bytes()
        if have > total:  # not ours or corrupt: start again
            self.part.unlink()
            have = 0
        if have == total:
            return
        headers = {"User-Agent": "STT-model-download"}
        if have:
            headers["Range"] = f"bytes={have}-"
        request = urllib.request.Request(str(self.manifest.data["url"]), headers=headers)
        try:
            response = self._open(request, timeout=TIMEOUT)
        except urllib.error.HTTPError as exc:
            if exc.code == 416:  # range not satisfiable: the part is unusable
                self.part.unlink(missing_ok=True)
            raise AppError(f"The model download failed: the server answered HTTP {exc.code}.") from exc
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise AppError(
                f"Cannot reach the model download server: {reason}. Check the connection."
            ) from exc
        with response:
            status = getattr(response, "status", 200)
            if have and status != 206:  # server ignored the range: start over
                have = 0
            mode = "ab" if have else "wb"
            try:
                with open(self.part, mode) as out:
                    done = have
                    progress("download", done, total)
                    while True:
                        if cancel.is_set():
                            raise Cancelled("The model download was cancelled; it resumes next time.")
                        chunk = response.read(CHUNK)
                        if not chunk:
                            break
                        done += len(chunk)
                        if done > total:
                            raise AppError("The model download is larger than expected; it was stopped.")
                        out.write(chunk)
                        progress("download", done, total)
            except OSError as exc:  # includes timeouts and disk errors
                raise AppError(
                    f"The model download was interrupted: {exc}. Press Download to resume."
                ) from exc
        if self.partial_bytes() != total:
            raise AppError("The model download ended early. Press Download to resume.")

    def _verify_archive(self, progress: Progress, cancel: threading.Event) -> None:
        total = self.manifest.archive_size
        digest = hashlib.sha256()
        done = 0
        with open(self.part, "rb") as f:
            while chunk := f.read(CHUNK):
                if cancel.is_set():
                    raise Cancelled("Verification was cancelled.")
                digest.update(chunk)
                done += len(chunk)
                progress("verify", done, total)
        if digest.hexdigest() != self.manifest.data["archive_sha256"]:
            self.part.unlink(missing_ok=True)
            raise AppError(
                "The downloaded model is damaged (checksum mismatch) and was deleted. Download it again."
            )

    def _unpack(self, progress: Progress, cancel: threading.Event) -> None:
        import zstandard

        expected = self.manifest.files
        top = PurePosixPath(str(self.manifest.data["top_dir"]))
        total = self.manifest.installed_size
        self.cleanup()
        self.staging.mkdir(mode=0o700)
        seen: set[str] = set()
        done = 0
        try:
            with open(self.part, "rb") as raw:
                reader = zstandard.ZstdDecompressor(max_window_size=WINDOW).stream_reader(raw)
                with tarfile.open(fileobj=reader, mode="r|") as tar:
                    for member in tar:
                        if cancel.is_set():
                            raise Cancelled("Installation was cancelled.")
                        name = _member_name(member.name, top)
                        if member.isdir() and name in ("", *_dirs(expected)):
                            continue
                        if not member.isfile() or name not in expected or name in seen:
                            raise AppError(
                                f"The model package contains an unexpected entry: {member.name!r}."
                            )
                        spec = expected[name]
                        if member.size != int(spec["size"]):
                            raise AppError(f"The model file {name} has the wrong size.")
                        source = tar.extractfile(member)
                        if source is None:
                            raise AppError(f"The model file {name} cannot be read.")
                        path = self.staging / name
                        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                        digest = hashlib.sha256()
                        with open(path, "wb") as out:
                            while chunk := source.read(CHUNK):
                                if cancel.is_set():
                                    raise Cancelled("Installation was cancelled.")
                                digest.update(chunk)
                                out.write(chunk)
                                done += len(chunk)
                                progress("install", done, total)
                        if digest.hexdigest() != spec["sha256"]:
                            raise AppError(f"The model file {name} is damaged (checksum mismatch).")
                        seen.add(name)
            missing = sorted(set(expected) - seen)
            if missing:
                raise AppError("The model package is incomplete; missing: " + ", ".join(missing) + ".")
            (self.staging / STAMP).write_text(
                json.dumps(
                    {
                        "model_id": self.manifest.model_id,
                        "archive_sha256": self.manifest.data["archive_sha256"],
                    }
                )
            )
            shutil.rmtree(self.target, ignore_errors=True)
            self.staging.rename(self.target)
        except zstandard.ZstdError as exc:
            self.part.unlink(missing_ok=True)
            raise AppError(f"The model package cannot be decompressed ({exc}); it was deleted.") from exc
        except tarfile.TarError as exc:
            self.part.unlink(missing_ok=True)
            raise AppError(f"The model package is not a valid archive ({exc}); it was deleted.") from exc
        finally:
            self.cleanup()


def _member_name(name: str, top: PurePosixPath) -> str:
    """Path inside the top folder ('' for the folder itself); '?' marks anything outside."""
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        return "?" + name
    if path == top:
        return ""
    try:
        return str(path.relative_to(top))
    except ValueError:
        return "?" + name


def _dirs(files: dict[str, Any]) -> set[str]:
    return {str(p) for name in files for p in PurePosixPath(name).parents if str(p) != "."}


def gb(size: int) -> str:
    return f"{size / 1e9:.1f} GB"
