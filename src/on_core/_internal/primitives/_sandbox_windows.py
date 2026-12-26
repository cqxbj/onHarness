"""Windows MXC shell sandbox backend (``wxc-exec.exe``, ProcessContainer).

Pure stdlib, Windows-only. Kept separate from the macOS Seatbelt and Linux
Bubblewrap backends so Windows binary lookup, ``--probe`` JSON parsing,
``MXC_CONFIG_BASE64`` request construction, and standalone installation stay
completely isolated.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .persistence import user_dir

WXC_EXEC_ENV_VAR = "ON_HARNESS_WXC_EXEC"
MXC_CONFIG_ENV_VAR = "MXC_CONFIG_BASE64"
DEFAULT_MXC_VERSION = "v1.3.0"

_PROBE_TIMEOUT_S = 3.0
_MXC_SCHEMA_VERSION = "1.0.0"
_WXC_FILENAME = "wxc-exec.exe"
_GITHUB_API_TAG = "https://api.github.com/repos/microsoft/mxc/releases/tags/{tag}"
_GITHUB_API_LATEST = "https://api.github.com/repos/microsoft/mxc/releases/latest"
_USER_AGENT = "onHarness-fetch-mxc"
_CONTENT_RANGE_RE = re.compile(r"bytes\s+\d+-\d+/(\d+)", re.IGNORECASE)
_TAIL_CACHE_BYTES = 128 * 1024
_READ_CHUNK_BYTES = 256 * 1024


# ---------------------------------------------------------------------------
# 1. Path & binary discovery
# ---------------------------------------------------------------------------


def _dedupe_strings(values: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in values:
        cleaned = raw.strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    return tuple(result)


def _normalize_win_path(raw: Path | str) -> str:
    text = str(raw).strip()
    if not text:
        return ""
    if any(ch in text for ch in ("\0", "\n", "\r")):
        raise ValueError(f"unsupported control character in sandbox path: {text!r}")
    if os.name == "nt":
        try:
            return str(Path(text).expanduser().resolve())
        except OSError:
            return text
    return text


def _bundled_wxc_candidates() -> tuple[Path, ...]:
    """Candidate locations where ``wxc-exec.exe`` may be bundled or cached."""
    here = Path(__file__).resolve()
    app_root = next(
        (parent for parent in here.parents if (parent / "pyproject.toml").is_file()),
        here.parents[3],
    )
    return (
        app_root / "bin" / _WXC_FILENAME,
        user_dir() / "bin" / _WXC_FILENAME,
    )


def resolve_wxc_exec() -> str | None:
    """Locate ``wxc-exec.exe`` via env override, bundled/cached bin, or PATH."""
    override = os.environ.get(WXC_EXEC_ENV_VAR, "").strip()
    if override:
        candidate = Path(override).expanduser()
        return str(candidate) if candidate.is_file() else None
    for candidate in _bundled_wxc_candidates():
        if candidate.is_file():
            return str(candidate)
    return shutil.which("wxc-exec") or shutil.which(_WXC_FILENAME)


def windows_temp_writable_dirs() -> tuple[str, ...]:
    """Canonical Windows temp directories needed by shells and dev tools."""
    candidates = [tempfile.gettempdir()]
    candidates.extend(val for var in ("TEMP", "TMP") if (val := os.environ.get(var, "").strip()))
    return _dedupe_strings([_normalize_win_path(item) for item in candidates])


def _drive_root(path_text: str) -> str:
    """Extract a Windows drive root like ``C:\\`` from an absolute path."""
    if len(path_text) >= 2 and path_text[1] == ":" and path_text[0].isalpha():
        return f"{path_text[0].upper()}:\\"
    return ""


def _windows_readonly_roots(writable_paths: Sequence[str], cwd: str) -> tuple[str, ...]:
    """Build drive-level read-only roots so host tools and reads stay accessible."""
    roots: list[str] = []
    if sys_drive := os.environ.get("SystemDrive", "").strip():
        roots.append(_drive_root(sys_drive + "\\"))
    roots.extend(_drive_root(p) for p in (*writable_paths, cwd))
    if os.name == "nt":
        # Include other mounted local drives so read-only inspection works across drives.
        try:
            import ctypes

            bitmask = int(ctypes.windll.kernel32.GetLogicalDrives())
            roots.extend(f"{chr(ord('A') + i)}:\\" for i in range(26) if bitmask & (1 << i))
        except Exception:  # noqa: BLE001 - best-effort drive enumeration
            pass
    return _dedupe_strings(roots) or ("C:\\",)


# ---------------------------------------------------------------------------
# 2. Probe, request builder, and command wrap
# ---------------------------------------------------------------------------


def _probe_payload_error(stdout: str) -> str | None:
    """Inspect ``wxc-exec.exe --probe`` JSON stdout and return a block reason if any."""
    text = stdout.strip()
    if not text:
        return None
    try:
        payload: Any = json.loads(text)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("needsDaclAugmentation"):
        return "Windows host requires one-time MXC DACL setup"
    probes = payload.get("probes")
    if isinstance(probes, dict) and probes.get("baseContainerApiPresent") is False:
        return "Windows ProcessContainer API unavailable"
    return None


def probe_mxc() -> tuple[bool, str, str | None, bool]:
    """Probe Windows MXC ``wxc-exec.exe --probe``: ``(enabled, reason, exe, installable)``."""
    exe = resolve_wxc_exec()
    if exe is None:
        if os.environ.get(WXC_EXEC_ENV_VAR, "").strip():
            return False, f"{WXC_EXEC_ENV_VAR} not found", None, False
        return False, "MXC (wxc-exec.exe) is not installed", None, True
    try:
        completed = subprocess.run(
            [exe, "--probe"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False, "wxc-exec.exe unavailable", None, False
    if completed.returncode != 0:
        return False, "wxc-exec.exe probe failed", None, False
    if error := _probe_payload_error(completed.stdout or ""):
        return False, error, None, False
    return True, "", exe, False


def mxc_request(
    command: str,
    cwd: Path | str,
    writable_dirs: Sequence[Path | str],
    *,
    comspec: str | None = None,
) -> dict[str, Any]:
    """Build a verified MXC v1.0.0 ``processcontainer`` request dictionary.

    Semantics mirror macOS Seatbelt and Linux bwrap: host filesystem reads and
    outbound network are allowed, while writes stay in ``writable_dirs`` + temp.
    """
    if "\0" in command:
        raise ValueError("NUL byte is not allowed in shell command")
    shell_exe = (comspec or os.environ.get("COMSPEC") or r"C:\Windows\System32\cmd.exe").strip()
    cwd_str = _normalize_win_path(cwd)
    rw_paths = _dedupe_strings(
        [*(_normalize_win_path(item) for item in writable_dirs), *windows_temp_writable_dirs()]
    )
    ro_paths = _windows_readonly_roots(rw_paths, cwd_str)
    # `/d` disables AutoRun registry commands; `/s` strips exactly the outer
    # quote pair so inner quotes in `command` pass through verbatim.
    return {
        "version": _MXC_SCHEMA_VERSION,
        "containment": "processcontainer",
        "process": {
            "commandLine": f'{shell_exe} /d /s /c "{command}"',
            "cwd": cwd_str,
            "inheritDefaultEnv": True,
        },
        "processContainer": {
            "capabilities": ["internetClient", "privateNetworkClientServer"],
        },
        "network": {
            "egress": {"default": "allow"},
        },
        "filesystem": {
            "readwritePaths": list(rw_paths),
            "readonlyPaths": list(ro_paths),
        },
    }


def wrap_mxc(
    executable: str,
    command: str,
    cwd: Path | str,
    writable_dirs: Sequence[Path | str],
    *,
    comspec: str | None = None,
) -> tuple[tuple[str, ...], dict[str, str]]:
    """Build ``(argv, extra_env)`` for ``wxc-exec.exe --config-env`` (no temp file)."""
    request = mxc_request(command, cwd, writable_dirs, comspec=comspec)
    encoded = base64.b64encode(
        json.dumps(request, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    return (executable, "--config-env"), {MXC_CONFIG_ENV_VAR: encoded}


# ---------------------------------------------------------------------------
# 3. Standalone wxc-exec.exe installer (HTTP Range partial ZIP + fallback)
# ---------------------------------------------------------------------------


def default_wxc_install_path() -> Path:
    """Default per-environment destination for ``wxc-exec.exe``."""
    return user_dir() / "bin" / _WXC_FILENAME


def detect_windows_arch() -> str:
    machine = (platform.machine() or os.environ.get("PROCESSOR_ARCHITECTURE") or "").lower()
    return "arm64" if ("arm64" in machine or "aarch64" in machine) else "x64"


def _resolve_mxc_asset_url(version: str) -> tuple[str, str, int]:
    url = _GITHUB_API_LATEST if version == "latest" else _GITHUB_API_TAG.format(tag=version)
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        release = json.loads(resp.read().decode("utf-8"))
    tag = str(release.get("tag_name") or version)
    for asset in release.get("assets") or ():
        name = str(asset.get("name") or "").lower()
        if "binaries" in name and name.endswith(".zip"):
            return tag, str(asset["browser_download_url"]), int(asset.get("size") or 0)
    raise RuntimeError(f"No binaries zip asset found in MXC release {tag}")


def _probe_range_support(url: str) -> tuple[str, int] | None:
    """Resolve redirects and return ``(final_url, total_size)`` if HTTP Range works."""
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, "Range": "bytes=0-0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        status = getattr(resp, "status", None) or resp.getcode()
        if status != 206:
            return None
        match = _CONTENT_RANGE_RE.match(resp.headers.get("Content-Range") or "")
        if not match:
            return None
        return resp.geturl() or url, int(match.group(1))


class _HttpRangeReader(io.RawIOBase):
    """Minimal seekable HTTP Range reader for ``zipfile.ZipFile`` partial extraction.

    Caches the tail window so ZIP central-directory parsing takes one request,
    then fetches only the target entry bytes instead of the entire archive.
    """

    def __init__(self, url: str, size: int) -> None:
        self._url = url
        self._size = size
        self._pos = 0
        self._tail_start = max(0, size - _TAIL_CACHE_BYTES)
        self._tail_buf: bytes | None = None

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._pos, io.SEEK_END: self._size}.get(whence)
        if base is None:
            raise ValueError(f"unsupported whence: {whence}")
        target = base + offset
        if target < 0:
            raise ValueError("negative seek position")
        self._pos = min(target, self._size)
        return self._pos

    def _fetch_range(self, start: int, end: int) -> bytes:
        req = urllib.request.Request(
            self._url,
            headers={"User-Agent": _USER_AGENT, "Range": f"bytes={start}-{end}"},
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            if status != 206:
                raise OSError(f"HTTP Range request returned status {status}")
            return resp.read()

    def read(self, size: int = -1) -> bytes:
        if self._pos >= self._size or size == 0:
            return b""
        remaining = self._size - self._pos
        want = remaining if size < 0 else min(size, remaining)
        start = self._pos
        if start >= self._tail_start:
            if self._tail_buf is None:
                self._tail_buf = self._fetch_range(self._tail_start, self._size - 1)
            rel = start - self._tail_start
            data = self._tail_buf[rel : rel + want]
        else:
            data = self._fetch_range(start, start + want - 1)
        self._pos += len(data)
        return data

    def readinto(self, buffer: Any) -> int:
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)


def _copy_stream(
    src: Any,
    dst: Any,
    total_bytes: int,
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> None:
    written = 0
    while chunk := src.read(_READ_CHUNK_BYTES):
        dst.write(chunk)
        written += len(chunk)
        if on_progress is not None:
            on_progress(written, total_bytes)


def _find_wxc_entry(zf: zipfile.ZipFile, arch: str, source_label: object) -> str:
    target_suffix = f"{arch.lower()}/{_WXC_FILENAME}"
    for name in zf.namelist():
        if name.replace("\\", "/").lower().endswith(target_suffix):
            return name
    raise RuntimeError(f"{target_suffix!r} not found in {source_label}")


def _extract_entry_atomic(
    zf: zipfile.ZipFile,
    entry_name: str,
    output_path: Path,
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> Path:
    """Stream one ZIP member to a temp file (verifying CRC32) and swap atomically."""
    info = zf.getinfo(entry_name)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = output_path.with_suffix(".exe.tmp")
    try:
        with zf.open(info, "r") as src, tmp_out.open("wb") as dst:
            _copy_stream(src, dst, info.file_size, on_progress=on_progress)
        os.replace(tmp_out, output_path)
    except BaseException:
        tmp_out.unlink(missing_ok=True)
        raise
    return output_path


def extract_wxc_exec(
    zip_path: Path,
    arch: str,
    output_path: Path,
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> Path:
    """Extract only ``<arch>/wxc-exec.exe`` from ``zip_path`` into ``output_path``."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        return _extract_entry_atomic(
            zf,
            _find_wxc_entry(zf, arch, zip_path),
            output_path,
            on_progress=on_progress,
        )


def install_wxc_exec(
    output_path: Path | None = None,
    *,
    version: str = DEFAULT_MXC_VERSION,
    arch: str | None = None,
    zip_path: Path | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> Path:
    """Install standalone ``wxc-exec.exe`` using HTTP Range partial ZIP fetch.

    Falls back to a full-archive download only when the server/proxy does not
    support HTTP ``Range`` requests (HTTP 206).
    """
    target_path = (output_path or default_wxc_install_path()).expanduser().resolve()
    target_arch = arch or detect_windows_arch()
    if zip_path is not None:
        local_zip = zip_path.expanduser().resolve()
        if not local_zip.is_file():
            raise FileNotFoundError(f"Zip file not found: {local_zip}")
        return extract_wxc_exec(local_zip, target_arch, target_path, on_progress=on_progress)

    _tag, download_url, size = _resolve_mxc_asset_url(version)
    if probed := _probe_range_support(download_url):
        final_url, total_zip_size = probed
        reader = io.BufferedReader(
            _HttpRangeReader(final_url, total_zip_size),
            buffer_size=1024 * 1024,
        )
        with zipfile.ZipFile(reader, "r") as zf:
            return _extract_entry_atomic(
                zf,
                _find_wxc_entry(zf, target_arch, final_url),
                target_path,
                on_progress=on_progress,
            )

    # Fallback when a proxy strips HTTP Range support.
    with tempfile.TemporaryDirectory(prefix="onharness-mxc-") as tmp_dir:
        temp_zip = Path(tmp_dir) / "mxc-release-binaries.zip"
        req = urllib.request.Request(download_url, headers={"User-Agent": _USER_AGENT})
        with urllib.request.urlopen(req, timeout=120) as resp, temp_zip.open("wb") as dst:
            _copy_stream(resp, dst, size, on_progress=on_progress)
        return extract_wxc_exec(temp_zip, target_arch, target_path)


# ---------------------------------------------------------------------------
# 4. CLI entry point (python -m on_core._internal.primitives._sandbox_windows)
# ---------------------------------------------------------------------------


def _cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fetch standalone wxc-exec.exe from microsoft/mxc releases."
    )
    parser.add_argument(
        "--version",
        default=DEFAULT_MXC_VERSION,
        help=f"MXC release tag or 'latest' (default: {DEFAULT_MXC_VERSION})",
    )
    parser.add_argument(
        "--arch",
        choices=("x64", "arm64"),
        default=detect_windows_arch(),
        help="Target Windows architecture (default: auto-detected)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=default_wxc_install_path(),
        help="Destination file path (default: <user_dir>/bin/wxc-exec.exe)",
    )
    parser.add_argument(
        "--zip",
        type=Path,
        default=None,
        help="Reuse an already downloaded mxc-release-binaries.zip",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite even if destination already exists",
    )
    args = parser.parse_args(argv)
    output_path: Path = args.output.expanduser().resolve()

    if output_path.is_file() and not args.force:
        size_mb = output_path.stat().st_size / (1024 * 1024)
        print(f"Already present: {output_path} ({size_mb:.2f} MB). Use --force to overwrite.")
        return 0

    last_pct = -10

    def _print_progress(done: int, total: int) -> None:
        nonlocal last_pct
        if total <= 0:
            return
        pct = int(done * 100 / total)
        if pct >= last_pct + 10 or done >= total:
            last_pct = pct
            print(
                f"  {pct:3d}% ({done / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB)",
                flush=True,
            )

    if args.zip is None:
        print(f"Installing MXC {args.version} ({args.arch})...")
    install_wxc_exec(
        output_path,
        version=args.version,
        arch=args.arch,
        zip_path=args.zip,
        on_progress=_print_progress,
    )
    size_mb = output_path.stat().st_size / (1024 * 1024)
    print(f"Installed: {output_path} ({size_mb:.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
