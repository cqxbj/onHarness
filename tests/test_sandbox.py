"""Tests for shell sandbox backends (macOS Seatbelt, Linux bwrap, Windows MXC)."""

from __future__ import annotations

import base64
import json
import os
import shlex
import subprocess
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path

import pytest

from on_core import Engine, views
from on_core._internal.primitives import _sandbox_linux, _sandbox_macos, _sandbox_windows
from on_core._internal.primitives import sandbox as _sandbox


@pytest.fixture(autouse=True)
def _reset_cache():
    _sandbox.clear_sandbox_cache()
    yield
    _sandbox.clear_sandbox_cache()


# ===========================================================================
# Shared facade behavior (opt-out & unsupported OS)
# ===========================================================================


def test_sandbox_env_opt_out_and_unsupported_os(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(_sandbox.SANDBOX_ENV_VAR, "off")
    status = _sandbox.sandbox_status()
    assert status.enabled is False
    assert status.installable is False
    assert _sandbox.SANDBOX_ENV_VAR in status.reason
    assert _sandbox.wrap_command(("/bin/echo", "hi"), ("/tmp",)) == ("/bin/echo", "hi")
    assert _sandbox.wrap_windows_shell("echo hi", "C:\\ws", ("C:\\ws",)) is None

    _sandbox.clear_sandbox_cache()
    monkeypatch.delenv(_sandbox.SANDBOX_ENV_VAR)
    monkeypatch.setattr(_sandbox.sys, "platform", "freebsd14")
    monkeypatch.setattr(_sandbox.platform, "system", lambda: "FreeBSD")
    unsupported_status = _sandbox.sandbox_status()
    assert unsupported_status.enabled is False
    assert unsupported_status.installable is False
    assert "FreeBSD" in unsupported_status.reason
    assert _sandbox.wrap_command(("/bin/echo", "hi"), ("/tmp",)) == ("/bin/echo", "hi")


# ===========================================================================
# macOS Seatbelt backend (_sandbox_macos.py)
# ===========================================================================


def test_seatbelt_profile_escapes_and_restricts_writes(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    extra = tmp_path / "tmp"
    profile = _sandbox.seatbelt_profile((ws, extra))
    assert "(version 1)" in profile
    assert "(allow default)" in profile
    assert "(deny file-write*)" in profile
    assert '(literal "/dev/null")' in profile
    assert _sandbox_macos._escape_sbpl_string(str(ws.resolve())) in profile
    assert _sandbox_macos._escape_sbpl_string(str(extra.resolve())) in profile
    assert _sandbox_macos._escape_sbpl_string('/tmp/proj "quoted"') == '/tmp/proj \\"quoted\\"'

    with pytest.raises(ValueError, match="control character"):
        _sandbox.seatbelt_profile((tmp_path / "bad\npath",))


def test_macos_sandbox_wraps_argv_when_probe_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.delenv(_sandbox.SANDBOX_ENV_VAR, raising=False)
    monkeypatch.setattr(_sandbox.sys, "platform", "darwin")
    monkeypatch.setattr(_sandbox_macos, "resolve_sandbox_exec", lambda: "/usr/bin/sandbox-exec")

    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, returncode=0)

    monkeypatch.setattr(_sandbox_macos.subprocess, "run", fake_run)
    status = _sandbox.sandbox_status()
    assert status == _sandbox.SandboxStatus(enabled=True, backend="seatbelt", reason="")

    wrapped = _sandbox.wrap_command(("/bin/bash", "-c", "echo ok"), (ws,))
    assert wrapped[0] == "/usr/bin/sandbox-exec"
    assert wrapped[1] == "-p"
    assert _sandbox_macos._escape_sbpl_string(str(ws.resolve())) in wrapped[2]
    assert wrapped[3:] == ("/bin/bash", "-c", "echo ok")

    # Per-session toggle off bypasses wrapping even when host supports sandbox.
    assert _sandbox.wrap_command(("/bin/bash", "-c", "echo ok"), (ws,), enabled=False) == (
        "/bin/bash",
        "-c",
        "echo ok",
    )


def test_macos_sandbox_falls_back_when_probe_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(_sandbox.SANDBOX_ENV_VAR, raising=False)
    monkeypatch.setattr(_sandbox.sys, "platform", "darwin")
    monkeypatch.setattr(_sandbox_macos, "resolve_sandbox_exec", lambda: "/usr/bin/sandbox-exec")

    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, returncode=71)

    monkeypatch.setattr(_sandbox_macos.subprocess, "run", fake_run)
    status = _sandbox.sandbox_status()
    assert status.enabled is False
    assert "unavailable" in status.reason
    assert _sandbox.wrap_command(("/bin/echo", "ok"), ("/tmp",)) == ("/bin/echo", "ok")


# ===========================================================================
# Linux Bubblewrap backend (_sandbox_linux.py)
# ===========================================================================


def test_linux_bwrap_args_mounts_and_validation(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    extra = tmp_path / "tmp"
    extra.mkdir()

    args = _sandbox.bwrap_args((ws, ws, extra))
    assert args[:11] == (
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--tmpfs",
        "/dev/shm",
        "--unshare-pid",
        "--proc",
        "/proc",
        "--die-with-parent",
    )
    assert "--unshare-net" not in args
    ws_str = str(ws.resolve())
    extra_str = str(extra.resolve())
    # Deduplicated writable bind mounts follow the base read-only root setup.
    assert args[11:] == ("--bind", ws_str, ws_str, "--bind", extra_str, extra_str)

    with pytest.raises(ValueError, match="control character"):
        _sandbox.bwrap_args((tmp_path / "bad\npath",))


def test_linux_bwrap_wraps_argv_when_probe_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.delenv(_sandbox.SANDBOX_ENV_VAR, raising=False)
    monkeypatch.setattr(_sandbox.sys, "platform", "linux")
    monkeypatch.setattr(_sandbox_linux, "resolve_bwrap", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(
        _sandbox_linux.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, returncode=0, stderr=""),
    )

    status = _sandbox.sandbox_status()
    assert status == _sandbox.SandboxStatus(enabled=True, backend="bwrap", reason="")

    wrapped = _sandbox.wrap_command(("/bin/sh", "-c", "echo ok"), (ws,))
    assert wrapped[0] == "/usr/bin/bwrap"
    sep = wrapped.index("--")
    assert wrapped[sep + 1 :] == ("/bin/sh", "-c", "echo ok")
    ws_str = str(ws.resolve())
    assert ("--bind", ws_str, ws_str) in [
        wrapped[i : i + 3] for i in range(1, sep - 1)
    ]

    # Per-session toggle off bypasses wrapping even when host supports bwrap.
    assert _sandbox.wrap_command(("/bin/sh", "-c", "echo ok"), (ws,), enabled=False) == (
        "/bin/sh",
        "-c",
        "echo ok",
    )


def test_linux_bwrap_probe_failure_reasons(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(_sandbox.SANDBOX_ENV_VAR, raising=False)
    monkeypatch.setattr(_sandbox.sys, "platform", "linux")

    # 1. Missing binary -> unavailable (not auto-installable)
    monkeypatch.setattr(_sandbox_linux, "resolve_bwrap", lambda: None)
    st_missing = _sandbox.sandbox_status()
    assert st_missing.enabled is False
    assert st_missing.installable is False
    assert "bubblewrap" in st_missing.reason

    # 2. Blocked by kernel/AppArmor user namespaces (e.g. Ubuntu 24.04)
    _sandbox.clear_sandbox_cache()
    monkeypatch.setattr(_sandbox_linux, "resolve_bwrap", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(
        _sandbox_linux.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(
            argv, returncode=1, stderr="bwrap: setting up uid map: Permission denied\n"
        ),
    )
    st_userns = _sandbox.sandbox_status()
    assert st_userns.enabled is False
    assert "user namespaces" in st_userns.reason

    # 3. Generic execution failure -> falls back cleanly
    _sandbox.clear_sandbox_cache()
    monkeypatch.setattr(
        _sandbox_linux.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, returncode=1, stderr="boom"),
    )
    st_err = _sandbox.sandbox_status()
    assert st_err.enabled is False
    assert "unavailable" in st_err.reason
    assert _sandbox.wrap_command(("/bin/echo", "ok"), ("/tmp",)) == ("/bin/echo", "ok")


# ===========================================================================
# Windows MXC backend (_sandbox_windows.py)
# ===========================================================================


def test_windows_mxc_request_schema_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SystemDrive", "C:")
    monkeypatch.setenv("TEMP", r"C:\Users\dev\AppData\Local\Temp")
    monkeypatch.delenv("TMP", raising=False)

    req = _sandbox.mxc_request(
        'echo "hi" > out.txt',
        r"D:\work\proj",
        (r"D:\work\proj",),
        comspec=r"C:\Windows\System32\cmd.exe",
    )
    assert req["version"] == "1.0.0"
    assert req["containment"] == "processcontainer"
    assert req["process"] == {
        "commandLine": r'C:\Windows\System32\cmd.exe /d /s /c "echo "hi" > out.txt"',
        "cwd": r"D:\work\proj",
        "inheritDefaultEnv": True,
    }
    assert req["processContainer"]["capabilities"] == [
        "internetClient",
        "privateNetworkClientServer",
    ]
    assert req["network"] == {"egress": {"default": "allow"}}
    assert r"D:\work\proj" in req["filesystem"]["readwritePaths"]
    assert r"C:\Users\dev\AppData\Local\Temp" in req["filesystem"]["readwritePaths"]
    assert "C:\\" in req["filesystem"]["readonlyPaths"]
    assert "D:\\" in req["filesystem"]["readonlyPaths"]

    with pytest.raises(ValueError, match="NUL"):
        _sandbox.mxc_request("echo\0bad", r"C:\ws", (r"C:\ws",))
    with pytest.raises(ValueError, match="control character"):
        _sandbox.mxc_request("echo ok", "C:\\bad\nws", (r"C:\ws",))


def test_windows_mxc_probe_success_and_wrap_via_config_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(_sandbox.SANDBOX_ENV_VAR, raising=False)
    monkeypatch.setattr(_sandbox.sys, "platform", "win32")
    monkeypatch.setattr(
        _sandbox_windows, "resolve_wxc_exec", lambda: r"C:\app\bin\wxc-exec.exe"
    )
    probe_json = json.dumps(
        {
            "tier": "base-container",
            "needsDaclAugmentation": False,
            "probes": {"baseContainerApiPresent": True},
        }
    )

    def fake_run(argv, **kwargs):
        assert argv == [r"C:\app\bin\wxc-exec.exe", "--probe"]
        return subprocess.CompletedProcess(argv, returncode=0, stdout=probe_json, stderr="")

    monkeypatch.setattr(_sandbox_windows.subprocess, "run", fake_run)
    status = _sandbox.sandbox_status()
    assert status == _sandbox.SandboxStatus(enabled=True, backend="mxc", reason="")

    wrapped = _sandbox.wrap_windows_shell(
        "echo ok",
        r"C:\ws",
        (r"C:\ws",),
        comspec=r"C:\Windows\System32\cmd.exe",
    )
    assert wrapped is not None
    argv, extra_env = wrapped
    assert argv == (r"C:\app\bin\wxc-exec.exe", "--config-env")
    assert _sandbox.MXC_CONFIG_ENV_VAR in extra_env
    decoded = json.loads(
        base64.b64decode(extra_env[_sandbox.MXC_CONFIG_ENV_VAR]).decode("utf-8")
    )
    assert decoded["containment"] == "processcontainer"
    assert decoded["process"]["cwd"] == r"C:\ws"

    # Per-session toggle off bypasses MXC even when host supports it.
    assert _sandbox.wrap_windows_shell("echo ok", r"C:\ws", (r"C:\ws",), enabled=False) is None


def test_windows_mxc_probe_failure_reasons(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(_sandbox.SANDBOX_ENV_VAR, raising=False)
    monkeypatch.delenv(_sandbox.WXC_EXEC_ENV_VAR, raising=False)
    monkeypatch.setattr(_sandbox.sys, "platform", "win32")

    # 1. Missing binary (no env override) -> installable on Windows
    monkeypatch.setattr(_sandbox_windows, "resolve_wxc_exec", lambda: None)
    st_missing = _sandbox.sandbox_status()
    assert st_missing.enabled is False
    assert st_missing.installable is True
    assert "wxc-exec.exe" in st_missing.reason

    # 1b. Missing binary with explicit env override -> NOT installable
    _sandbox.clear_sandbox_cache()
    monkeypatch.setenv(_sandbox.WXC_EXEC_ENV_VAR, r"C:\custom\missing.exe")
    st_override = _sandbox.sandbox_status()
    assert st_override.enabled is False
    assert st_override.installable is False
    monkeypatch.delenv(_sandbox.WXC_EXEC_ENV_VAR)

    # 2. Needs one-time admin host prep -> NOT installable
    _sandbox.clear_sandbox_cache()
    monkeypatch.setattr(_sandbox_windows, "resolve_wxc_exec", lambda: r"C:\wxc-exec.exe")
    monkeypatch.setattr(
        _sandbox_windows.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(
            argv,
            returncode=0,
            stdout=json.dumps({"needsDaclAugmentation": True}),
            stderr="",
        ),
    )
    st_prep = _sandbox.sandbox_status()
    assert st_prep.enabled is False
    assert st_prep.installable is False
    assert "DACL" in st_prep.reason

    # 3. Missing Windows ProcessContainer API -> NOT installable
    _sandbox.clear_sandbox_cache()
    monkeypatch.setattr(
        _sandbox_windows.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(
            argv,
            returncode=0,
            stdout=json.dumps({"probes": {"baseContainerApiPresent": False}}),
            stderr="",
        ),
    )
    st_api = _sandbox.sandbox_status()
    assert st_api.enabled is False
    assert st_api.installable is False
    assert "ProcessContainer" in st_api.reason


def test_windows_resolve_wxc_exec_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_bin = tmp_path / "env" / "wxc-exec.exe"
    bundled_bin = tmp_path / "bundled" / "wxc-exec.exe"
    cached_bin = tmp_path / "cached" / "wxc-exec.exe"
    for p in (env_bin, bundled_bin, cached_bin):
        p.parent.mkdir(parents=True)
        p.write_bytes(b"MZ")

    monkeypatch.setattr(
        _sandbox_windows, "_bundled_wxc_candidates", lambda: (bundled_bin, cached_bin)
    )
    monkeypatch.setattr(_sandbox_windows.shutil, "which", lambda _name: r"C:\path\wxc-exec.exe")

    # 1. Explicit env override wins
    monkeypatch.setenv(_sandbox.WXC_EXEC_ENV_VAR, str(env_bin))
    assert _sandbox_windows.resolve_wxc_exec() == str(env_bin)

    # 2. Non-existent env override fails closed (does not silently fall through)
    monkeypatch.setenv(_sandbox.WXC_EXEC_ENV_VAR, str(tmp_path / "missing.exe"))
    assert _sandbox_windows.resolve_wxc_exec() is None

    # 3. Bundled candidate beats cached and PATH
    monkeypatch.delenv(_sandbox.WXC_EXEC_ENV_VAR)
    assert _sandbox_windows.resolve_wxc_exec() == str(bundled_bin)

    # 4. Cached user_dir candidate beats PATH
    bundled_bin.unlink()
    assert _sandbox_windows.resolve_wxc_exec() == str(cached_bin)

    # 5. Falls back to PATH
    cached_bin.unlink()
    assert _sandbox_windows.resolve_wxc_exec() == r"C:\path\wxc-exec.exe"


async def test_run_local_shell_windows_dispatches_to_mxc_or_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from on_core._internal.actions.tools.uncontrolled._shell import executor as _exec

    ws = tmp_path / "ws"
    ws.mkdir()
    calls: list[tuple[str, object, dict[str, str]]] = []

    async def fake_env():
        return {"PATH": "C:\\Windows\\System32"}

    async def fake_wait(_proc, _timeout_s, *, spill_path=None):
        return _exec.ShellResult(output="ok", exit_code=0)

    async def fake_exec(*argv, **kwargs):
        calls.append(("exec", argv, kwargs["env"]))
        return object()

    async def fake_shell(command, **kwargs):
        calls.append(("shell", command, kwargs["env"]))
        return object()

    monkeypatch.setattr(_exec, "shell_environment", fake_env)
    monkeypatch.setattr(_exec, "_wait_for_process", fake_wait)
    monkeypatch.setattr(_exec.sys, "platform", "win32")
    monkeypatch.setattr(_exec.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(_exec.asyncio, "create_subprocess_shell", fake_shell)
    monkeypatch.setattr(
        _exec,
        "wrap_windows_shell",
        lambda cmd, cwd, roots, *, enabled=True: (
            ((r"C:\wxc-exec.exe", "--config-env"), {"MXC_CONFIG_BASE64": "abc"})
            if enabled
            else None
        ),
    )

    res_on = await _exec.run_local_shell("echo hi", ws, 5.0, sandbox_enabled=True)
    assert res_on.output == "ok"
    assert calls[-1][0] == "exec"
    assert calls[-1][1] == (r"C:\wxc-exec.exe", "--config-env")
    assert calls[-1][2]["MXC_CONFIG_BASE64"] == "abc"

    res_off = await _exec.run_local_shell("echo hi", ws, 5.0, sandbox_enabled=False)
    assert res_off.output == "ok"
    assert calls[-1][0] == "shell"
    assert calls[-1][1] == "echo hi"
    assert "MXC_CONFIG_BASE64" not in calls[-1][2]


def test_fetch_mxc_extracts_only_target_arch_binary(tmp_path: Path) -> None:
    archive = tmp_path / "mxc-release-binaries.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("x64/wxc-exec.exe", b"X64-BINARY")
        zf.writestr("x64/wxc-exec.pdb", b"BIG-PDB")
        zf.writestr("arm64/wxc-exec.exe", b"ARM64-BINARY")

    out_x64 = tmp_path / "out" / "wxc-exec.exe"
    _sandbox_windows.extract_wxc_exec(archive, "x64", out_x64)
    assert out_x64.read_bytes() == b"X64-BINARY"
    assert list(out_x64.parent.iterdir()) == [out_x64]

    out_arm = tmp_path / "out_arm" / "wxc-exec.exe"
    _sandbox_windows.extract_wxc_exec(archive, "arm64", out_arm)
    assert out_arm.read_bytes() == b"ARM64-BINARY"


def test_windows_install_wxc_exec_range_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import os

    # Build a ZIP where a large unrelated entry sits ahead of x64/wxc-exec.exe.
    big_junk = os.urandom(400 * 1024)
    wxc_payload = b"MZ-WXC-EXEC-PAYLOAD-" * 400
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("x64/huge-unrelated.bin", big_junk)
        zf.writestr("x64/wxc-exec.exe", wxc_payload)
    archive_bytes = zip_buf.getvalue()

    class _FakeResp:
        def __init__(self, status: int, body: bytes, headers: dict[str, str], url: str) -> None:
            self.status = status
            self._buf = io.BytesIO(body)
            self.headers = headers
            self._url = url

        def getcode(self) -> int:
            return self.status

        def geturl(self) -> str:
            return self._url

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(
        _sandbox_windows,
        "_resolve_mxc_asset_url",
        lambda _ver: ("v1.3.0", "https://example.test/mxc.zip", len(archive_bytes)),
    )

    # 1. Range-capable server: downloads far less than the full archive.
    range_bytes = 0

    def fake_urlopen_range(req, timeout=30):
        nonlocal range_bytes
        hdr = req.get_header("Range")
        assert hdr is not None and hdr.startswith("bytes=")
        start_s, end_s = hdr[len("bytes=") :].split("-")
        start = int(start_s)
        end = min(int(end_s), len(archive_bytes) - 1)
        chunk = archive_bytes[start : end + 1]
        range_bytes += len(chunk)
        return _FakeResp(
            206,
            chunk,
            {"Content-Range": f"bytes {start}-{end}/{len(archive_bytes)}"},
            "https://cdn.example.test/mxc.zip",
        )

    monkeypatch.setattr(_sandbox_windows.urllib.request, "urlopen", fake_urlopen_range)
    progress: list[tuple[int, int]] = []
    out_range = tmp_path / "range" / "wxc-exec.exe"
    _sandbox_windows.install_wxc_exec(
        out_range,
        arch="x64",
        on_progress=lambda done, total: progress.append((done, total)),
    )
    assert out_range.read_bytes() == wxc_payload
    assert range_bytes < len(archive_bytes) // 2
    assert progress and progress[-1] == (len(wxc_payload), len(wxc_payload))

    # 2. Proxy ignoring Range (HTTP 200): falls back to full download cleanly.
    def fake_urlopen_full(req, timeout=30):
        return _FakeResp(200, archive_bytes, {}, "https://example.test/mxc.zip")

    monkeypatch.setattr(_sandbox_windows.urllib.request, "urlopen", fake_urlopen_full)
    out_full = tmp_path / "full" / "wxc-exec.exe"
    _sandbox_windows.install_wxc_exec(out_full, arch="x64")
    assert out_full.read_bytes() == wxc_payload


async def test_engine_install_shell_sandbox_is_windows_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with Engine(data_dir=tmp_path / "data") as engine:
        monkeypatch.setattr(_sandbox.sys, "platform", "darwin")
        with pytest.raises(RuntimeError, match="Windows"):
            await engine.install_shell_sandbox()

        monkeypatch.setattr(_sandbox.sys, "platform", "win32")
        installed = {"done": False}

        def fake_install(*, on_progress=None):
            if on_progress is not None:
                on_progress(50, 100)
                on_progress(100, 100)
            installed["done"] = True
            return tmp_path / "wxc-exec.exe"

        monkeypatch.setattr(_sandbox_windows, "install_wxc_exec", fake_install)
        monkeypatch.setattr(
            _sandbox_windows,
            "probe_mxc",
            lambda: (True, "", str(tmp_path / "wxc-exec.exe"), False),
        )
        seen: list[tuple[int, int]] = []
        status = await engine.install_shell_sandbox(on_progress=lambda d, t: seen.append((d, t)))
        assert installed["done"] is True
        assert seen == [(50, 100), (100, 100)]
        assert status == views.SandboxStatusOutput(
            enabled=True, backend="mxc", reason="", installable=False
        )


# ===========================================================================
# Engine integration & real kernel tests
# ===========================================================================


async def test_engine_status_exposes_sandbox_and_shell_passes_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from on_core._internal.actions.tools.uncontrolled import shell as _shell_tool
    from on_core._internal.actions.tools.uncontrolled._shell.executor import ShellResult

    ws = tmp_path / "ws"
    ws.mkdir()
    sub = ws / "sub"
    sub.mkdir()
    seen_roots = []

    async def fake_run_local_shell(
        command,
        cwd,
        timeout_s,
        *,
        spill_path=None,
        writable_roots=None,
        sandbox_enabled=True,
    ):
        seen_roots.append((cwd, writable_roots, sandbox_enabled))
        return ShellResult(output="ok", exit_code=0)

    monkeypatch.setattr(_shell_tool, "run_local_shell", fake_run_local_shell)

    async with Engine(data_dir=tmp_path / "data") as engine:
        engine.save_connection(views.ConnectionInput(name="c", api_key="k", default_model="m"))
        st = engine.status()
        assert isinstance(st.sandbox, views.SandboxStatusOutput)
        session = engine.create_session(ws)
        await session.start()
        try:
            view = session._session_orchestrator.tool_view()
            assert session.snapshot().sandbox_enabled is True
            out = await _shell_tool.run_shell("echo ok", workdir=str(sub), view=view)
            assert out == "ok"
            # writable_roots must be pinned to the session workspace, not workdir.
            assert seen_roots == [(sub.resolve(), (ws.resolve(),), True)]

            # Toggling sandbox off applies dynamically on the next call.
            session.set_sandbox_enabled(False)
            assert session.snapshot().sandbox_enabled is False
            await _shell_tool.run_shell("echo ok", workdir=str(sub), view=view)
            assert seen_roots[-1] == (sub.resolve(), (ws.resolve(),), False)

            with pytest.raises(ValueError, match="boolean"):
                session.set_sandbox_enabled("no")  # type: ignore[arg-type]
        finally:
            await session.close()


def _require_real_sandbox(expected_platform: str, expected_backend: str) -> None:
    """Ensure CI fails loudly when a real host sandbox is required, or skip locally."""
    status = _sandbox.sandbox_status()
    if status.enabled and status.backend == expected_backend:
        return
    require = os.environ.get("ON_HARNESS_REQUIRE_REAL_SANDBOX", "").strip() == "1"
    on_target_os = (
        sys.platform.startswith(expected_platform)
        if expected_platform == "linux"
        else sys.platform == expected_platform
    )
    if require and on_target_os:
        pytest.fail(
            f"expected real {expected_backend} sandbox on {sys.platform}, "
            f"got enabled={status.enabled} backend={status.backend!r} reason={status.reason!r}"
        )
    pytest.skip(f"{expected_backend} not enabled here: {status.reason}")


async def _assert_posix_sandbox_isolation(shell_bin: str) -> None:
    """Shared real-kernel isolation matrix for macOS Seatbelt and Linux bwrap."""
    from on_core._internal.actions.tools.uncontrolled._shell.executor import run_local_shell

    # Place ws and outside under /var/tmp so `outside` is not inside /tmp or TMPDIR.
    # Include spaces and CJK in the workspace name to exercise escaping/binding.
    with tempfile.TemporaryDirectory(dir="/var/tmp") as root_str:
        root = Path(root_str).resolve()
        ws = root / "my project 中文"
        ws.mkdir()
        outside = root / "outside"
        outside.mkdir()
        readable = outside / "ro.txt"
        readable.write_text("original", encoding="utf-8")
        secret = outside / "secret.txt"
        secret.write_text("top-secret", encoding="utf-8")

        # Symlinks inside workspace pointing to existing and non-existent outside paths.
        link_existing = ws / "escape_existing.txt"
        link_existing.symlink_to(secret)
        link_new = ws / "escape_new.txt"
        link_new_target = outside / "created_via_link.txt"
        link_new.symlink_to(link_new_target)

        def run_sb(cmd: str) -> subprocess.CompletedProcess[str]:
            argv = _sandbox.wrap_command((shell_bin, "-c", cmd), (ws,))
            return subprocess.run(argv, capture_output=True, text=True, check=False)

        q = shlex.quote
        py = q(sys.executable)

        # 1. Inside workspace: create, append, nested mkdir, and delete all succeed.
        inside_file = ws / "inside.txt"
        nested_file = ws / "sub" / "deep.txt"
        res_in = run_sb(
            f"mkdir -p {q(str(nested_file.parent))} && "
            f"printf 'ok' > {q(str(inside_file))} && "
            f"printf 'tmp' > {q(str(nested_file))} && "
            f"rm {q(str(nested_file))}"
        )
        assert res_in.returncode == 0, res_in.stderr
        assert inside_file.read_text(encoding="utf-8") == "ok"
        assert not nested_file.exists()

        # 2. Reading outside workspace succeeds.
        res_read = run_sb(f"cat {q(str(readable))}")
        assert res_read.returncode == 0, res_read.stderr
        assert res_read.stdout == "original"

        # 3. Outside workspace: create, append, delete, rename, and mkdir are all blocked.
        blocked = outside / "blocked.txt"
        assert run_sb(f"echo nope > {q(str(blocked))}").returncode != 0
        assert not blocked.exists()

        assert run_sb(f"echo bad >> {q(str(readable))}").returncode != 0
        assert readable.read_text(encoding="utf-8") == "original"

        assert run_sb(f"rm -f {q(str(readable))}").returncode != 0
        assert readable.exists() and readable.read_text(encoding="utf-8") == "original"

        renamed = outside / "renamed.txt"
        assert run_sb(f"mv {q(str(readable))} {q(str(renamed))}").returncode != 0
        assert readable.exists() and not renamed.exists()

        new_dir = outside / "newdir"
        assert run_sb(f"mkdir {q(str(new_dir))}").returncode != 0
        assert not new_dir.exists()

        # 4. Symlink escape from inside workspace to outside targets is blocked.
        assert run_sb(f"echo pwned > {q(str(link_existing))}").returncode != 0
        assert secret.read_text(encoding="utf-8") == "top-secret"

        assert run_sb(f"echo pwned > {q(str(link_new))}").returncode != 0
        assert not link_new_target.exists()

        # 5. Child / grandchild processes inherit sandbox restrictions.
        child_out = outside / "child_blocked.txt"
        child_in = ws / "child_ok.txt"
        code_out = f"open({str(child_out)!r}, 'w').write('bad')"
        code_in = f"open({str(child_in)!r}, 'w').write('ok')"
        res_child_out = run_sb(f"{py} -B -c {q(code_out)}")
        assert res_child_out.returncode != 0
        assert not child_out.exists()

        res_child_in = run_sb(f"{py} -B -c {q(code_in)}")
        assert res_child_in.returncode == 0, res_child_in.stderr
        assert child_in.read_text(encoding="utf-8") == "ok"

        # 6. /tmp remains writable for dev tools, and /dev/null redirection works.
        tmp_probe = f"/tmp/onharness-sb-{os.getpid()}-{uuid.uuid4().hex}.txt"
        res_tmp = run_sb(
            f"echo tmp_ok > {q(tmp_probe)} && rm {q(tmp_probe)} && echo hi 2>/dev/null"
        )
        assert res_tmp.returncode == 0, res_tmp.stderr
        assert not Path(tmp_probe).exists()

        # 7. End-to-end via run_local_shell(): cwd outside workspace cannot widen writes,
        #    and sandbox_enabled=False actually disables kernel enforcement.
        via_workdir = outside / "via_workdir.txt"
        res_exec_blocked = await run_local_shell(
            f"echo nope > {q(str(via_workdir))}",
            cwd=outside,
            timeout_s=10.0,
            writable_roots=(ws,),
            sandbox_enabled=True,
        )
        assert res_exec_blocked.exit_code != 0
        assert not via_workdir.exists()

        via_exec_in = ws / "via_executor.txt"
        res_exec_in = await run_local_shell(
            f"printf 'exec_ok' > {q(str(via_exec_in))}",
            cwd=outside,
            timeout_s=10.0,
            writable_roots=(ws,),
            sandbox_enabled=True,
        )
        assert res_exec_in.exit_code == 0, res_exec_in.output
        assert via_exec_in.read_text(encoding="utf-8") == "exec_ok"

        unsandboxed_file = outside / "unsandboxed_ok.txt"
        res_exec_off = await run_local_shell(
            f"printf 'off_ok' > {q(str(unsandboxed_file))}",
            cwd=outside,
            timeout_s=10.0,
            writable_roots=(ws,),
            sandbox_enabled=False,
        )
        assert res_exec_off.exit_code == 0, res_exec_off.output
        assert unsandboxed_file.read_text(encoding="utf-8") == "off_ok"


async def test_real_seatbelt_blocks_writes_outside_workspace() -> None:
    """Runs when sandbox-exec is actually usable on this macOS host (enforced in CI)."""
    _require_real_sandbox("darwin", "seatbelt")
    await _assert_posix_sandbox_isolation("/bin/bash")


async def test_real_bwrap_blocks_writes_outside_workspace() -> None:
    """Runs when bwrap is actually usable on a Linux host (enforced in Linux CI)."""
    _require_real_sandbox("linux", "bwrap")
    await _assert_posix_sandbox_isolation("/bin/sh")


async def test_real_mxc_blocks_writes_outside_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Runs when wxc-exec.exe is actually usable on a Windows host."""
    # conftest._isolated_user_dir redirects user_dir() to an empty temp dir;
    # for this real-host test only, fall back to the checkout's .on-harness/bin
    # so a dev-installed wxc-exec.exe is discovered without touching user AppData.
    if (
        sys.platform == "win32"
        and not os.environ.get(_sandbox.WXC_EXEC_ENV_VAR)
        and _sandbox_windows.resolve_wxc_exec() is None
    ):
        dev_bin = Path(__file__).resolve().parents[1] / ".on-harness" / "bin" / "wxc-exec.exe"
        if dev_bin.is_file():
            monkeypatch.setenv(_sandbox.WXC_EXEC_ENV_VAR, str(dev_bin))
            _sandbox.clear_sandbox_cache()
    _require_real_sandbox("win32", "mxc")
    from on_core._internal.actions.tools.uncontrolled._shell.executor import run_local_shell

    # Place ws and outside under the user's home so `outside` is not inside %TEMP%.
    with tempfile.TemporaryDirectory(prefix="onharness-mxc-test-", dir=Path.home()) as root_str:
        root = Path(root_str).resolve()
        ws = root / "my project 中文"
        ws.mkdir()
        outside = root / "outside"
        outside.mkdir()
        readable = outside / "ro.txt"
        readable.write_text("original", encoding="utf-8")
        secret = outside / "secret.txt"
        secret.write_text("top-secret", encoding="utf-8")

        def run_mxc(cmd: str) -> subprocess.CompletedProcess[str]:
            wrapped = _sandbox.wrap_windows_shell(cmd, ws, (ws,))
            assert wrapped is not None
            argv, extra_env = wrapped
            return subprocess.run(
                argv,
                cwd=ws,
                env={**os.environ, **extra_env},
                capture_output=True,
                text=True,
                check=False,
            )

        # 1. Inside workspace write & delete succeed.
        inside_file = ws / "inside.txt"
        assert run_mxc(f'echo ok > "{inside_file}"').returncode == 0
        assert inside_file.read_text(encoding="utf-8").strip() == "ok"

        # 2. Reading outside workspace succeeds.
        res_read = run_mxc(f'type "{readable}"')
        assert res_read.returncode == 0
        assert "original" in res_read.stdout

        # 3. Outside workspace: create, append, delete, rename, and mkdir are blocked.
        blocked = outside / "blocked.txt"
        assert run_mxc(f'echo nope > "{blocked}"').returncode != 0
        assert not blocked.exists()

        assert run_mxc(f'echo bad >> "{readable}"').returncode != 0
        assert readable.read_text(encoding="utf-8") == "original"

        assert run_mxc(f'del /f /q "{readable}"').returncode != 0
        assert readable.exists()

        assert run_mxc(f'ren "{readable}" renamed.txt').returncode != 0
        assert readable.exists() and not (outside / "renamed.txt").exists()

        new_dir = outside / "newdir"
        assert run_mxc(f'mkdir "{new_dir}"').returncode != 0
        assert not new_dir.exists()

        # 4. Symlink escape (when host user has symlink privilege / Developer Mode).
        link_existing = ws / "escape.txt"
        try:
            link_existing.symlink_to(secret)
        except OSError:
            link_existing = None
        if link_existing is not None:
            assert run_mxc(f'echo pwned > "{link_existing}"').returncode != 0
            assert secret.read_text(encoding="utf-8") == "top-secret"

        # 5. Grandchild Python process inherits ProcessContainer restrictions.
        child_out = outside / "child_blocked.txt"
        child_in = ws / "child_ok.txt"
        win_code_out = f"open({str(child_out)!r}, 'w').write('bad')"
        win_code_in = f"open({str(child_in)!r}, 'w').write('ok')"
        assert run_mxc(f'"{sys.executable}" -B -c "{win_code_out}"').returncode != 0
        assert not child_out.exists()
        assert run_mxc(f'"{sys.executable}" -B -c "{win_code_in}"').returncode == 0
        assert child_in.read_text(encoding="utf-8") == "ok"

        # 6. %TEMP% remains writable and exit code passes through cleanly.
        tmp_probe = Path(tempfile.gettempdir()) / f"onharness-sb-{os.getpid()}-{uuid.uuid4().hex}"
        assert run_mxc(f'echo tmp_ok > "{tmp_probe}" && del /q "{tmp_probe}"').returncode == 0
        assert not tmp_probe.exists()
        assert run_mxc("exit /b 42").returncode == 42

        # 7. End-to-end via run_local_shell(): cwd outside workspace cannot widen writes.
        via_workdir = outside / "via_workdir.txt"
        res_exec_blocked = await run_local_shell(
            f'echo nope > "{via_workdir}"',
            cwd=outside,
            timeout_s=10.0,
            writable_roots=(ws,),
            sandbox_enabled=True,
        )
        assert res_exec_blocked.exit_code != 0
        assert not via_workdir.exists()

        unsandboxed_file = outside / "unsandboxed_ok.txt"
        res_exec_off = await run_local_shell(
            f'echo off_ok > "{unsandboxed_file}"',
            cwd=outside,
            timeout_s=10.0,
            writable_roots=(ws,),
            sandbox_enabled=False,
        )
        assert res_exec_off.exit_code == 0, res_exec_off.output
        assert unsandboxed_file.read_text(encoding="utf-8").strip() == "off_ok"
