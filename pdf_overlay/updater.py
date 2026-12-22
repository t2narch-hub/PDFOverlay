"""In-app online Auto-Updater for portable Windows PDFOverlayTool.exe via GitHub Releases.

Checks lightweight `version.json` published alongside `PDFOverlayTool.exe` on GitHub Releases
(zero API rate-limit via `releases/download/latest/version.json`), streams updates with live
progress + SHA-256 verification, and performs safe atomic `.exe` self-replacement with
automatic rollback on Windows.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal

from . import __build_sha__, __build_time__, __version__

DEFAULT_UPDATE_MANIFEST_URL = (
    "https://github.com/t2narch-hub/PDFOverlay/releases/download/latest/version.json"
)
DEFAULT_RELEASE_PAGE_URL = "https://github.com/t2narch-hub/PDFOverlay/releases/tag/latest"
_USER_AGENT = f"PDFOverlay-Updater/{__version__}"


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    commit_sha: str
    build_time: str
    download_url: str
    sha256: str = ""
    size_bytes: int = 0
    notes: str = ""
    release_page_url: str = DEFAULT_RELEASE_PAGE_URL

    @property
    def display_label(self) -> str:
        if self.commit_sha and self.commit_sha != "dev":
            return f"v{self.version} ({self.commit_sha[:7]})"
        return f"v{self.version}"


def is_frozen_exe() -> bool:
    return bool(getattr(sys, "frozen", False))


def current_exe_path() -> Optional[Path]:
    if not is_frozen_exe():
        return None
    return Path(sys.executable).resolve()


def current_version_label() -> str:
    if __build_sha__ and __build_sha__ != "dev":
        return f"v{__version__} ({__build_sha__[:7]})"
    return f"v{__version__} (dev)"


def parse_version_tuple(version_str: str) -> tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", version_str or "")]
    return tuple(nums) if nums else (0,)


def parse_release_manifest(data: dict[str, Any]) -> ReleaseInfo:
    version = str(data.get("version", "")).strip().lstrip("vV")
    commit_sha = str(data.get("commit_sha", "")).strip().lower()[:12]
    build_time = str(data.get("build_time", "")).strip()
    download_url = str(data.get("download_url", "")).strip()
    sha256 = str(data.get("sha256", "")).strip().lower()
    try:
        size_bytes = int(data.get("size_bytes", 0) or 0)
    except (TypeError, ValueError):
        size_bytes = 0
    notes = str(data.get("notes", "")).strip()
    release_page = (
        str(data.get("release_page_url", DEFAULT_RELEASE_PAGE_URL)).strip()
        or DEFAULT_RELEASE_PAGE_URL
    )

    if not version or not download_url:
        raise ValueError("Invalid update manifest: missing version or download_url")

    return ReleaseInfo(
        version=version,
        commit_sha=commit_sha,
        build_time=build_time,
        download_url=download_url,
        sha256=sha256,
        size_bytes=size_bytes,
        notes=notes,
        release_page_url=release_page,
    )


def is_update_available(
    current_version: str,
    current_sha: str,
    current_build_time: str,
    remote: ReleaseInfo,
) -> bool:
    """Return True iff `remote` is strictly newer than the running build."""
    cur_v = parse_version_tuple(current_version)
    rem_v = parse_version_tuple(remote.version)
    if rem_v > cur_v:
        return True
    if rem_v < cur_v:
        return False

    c_sha = (current_sha or "").strip().lower()[:7]
    r_sha = (remote.commit_sha or "").strip().lower()[:7]
    if not r_sha or not c_sha or c_sha == "dev":
        return False
    if r_sha == c_sha:
        return False
    if current_build_time and remote.build_time:
        return remote.build_time > current_build_time
    return True


def fetch_release_manifest(
    manifest_url: str = DEFAULT_UPDATE_MANIFEST_URL,
    timeout: float = 10.0,
) -> ReleaseInfo:
    req = urllib.request.Request(
        manifest_url,
        headers={"User-Agent": _USER_AGENT, "Cache-Control": "no-cache"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    return parse_release_manifest(json.loads(raw))


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(262_144), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def default_update_staging_dir() -> Path:
    """Stage downloaded updates in %TEMP%/PDFOverlayUpdate so Desktop/OneDrive stays clean and unlocked."""
    return Path(tempfile.gettempdir()) / "PDFOverlayUpdate"


def can_overwrite_exe(exe_path: Path) -> bool:
    """Return True if the directory containing `exe_path` is writable by the current user."""
    parent = Path(exe_path).parent
    probe = parent / f".pdfoverlay_write_test_{os.getpid()}.tmp"
    try:
        probe.write_bytes(b"")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def cleanup_old_update_artifacts(exe_path: Optional[Path] = None) -> None:
    """Remove leftover `.bak` / `.old` / `.part` / `_update.exe` artifacts after a previous self-update."""
    target = exe_path or current_exe_path()
    if target is not None:
        parent = target.parent
        for name in (
            f"{target.name}.bak",
            f"{target.name}.old",
            "PDFOverlayTool_update.exe.part",
            "PDFOverlayTool_update.exe",
        ):
            p = parent / name
            if p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass

    # Also clean stale staged files in %TEMP%/PDFOverlayUpdate (keep last_update.log for diagnostics)
    staging = default_update_staging_dir()
    if staging.is_dir():
        for name in (
            "PDFOverlayTool_update.exe.part",
            "PDFOverlayTool_update.exe",
            "PDFOverlayTool.exe.bak",
        ):
            p = staging / name
            if p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass


def _ps_quote(value: str) -> str:
    """Return a PowerShell single-quoted literal (immune to $, (), &, %, spaces, Unicode)."""
    return "'" + str(value).replace("'", "''") + "'"


def _clean_relaunch_env(base_env: Optional[dict[str, str]] = None) -> dict[str, str]:
    """Strip PyInstaller --onefile internal env vars so the relaunched EXE boots cleanly."""
    src = dict(os.environ if base_env is None else base_env)
    mei_dir = str(getattr(sys, "_MEIPASS", "") or "").lower()
    cleaned: dict[str, str] = {}
    for k, v in src.items():
        ku = k.upper()
        if (
            ku.startswith("_MEI")
            or ku.startswith("_PYI_")
            or ku in (
                "TCL_LIBRARY",
                "TK_LIBRARY",
                "QT_PLUGIN_PATH",
                "QT_QPA_PLATFORM_PLUGIN_PATH",
                "PYTHONHOME",
                "PYTHONPATH",
            )
        ):
            continue
        if ku == "PATH":
            parts = [
                p
                for p in v.split(os.pathsep)
                if p
                and "\\_mei" not in p.lower()
                and "/_mei" not in p.lower()
                and (not mei_dir or p.lower().rstrip("\\/") != mei_dir.rstrip("\\/"))
            ]
            cleaned[k] = os.pathsep.join(parts)
        else:
            cleaned[k] = v
    return cleaned


def build_windows_updater_ps1(
    current_exe: Path,
    new_exe: Path,
    pid: int,
    parent_pid: Optional[int] = None,
    log_path: Optional[Path] = None,
    relaunch: bool = True,
) -> str:
    """Generate a robust PowerShell self-updater for Windows portable PyInstaller --onefile EXEs.

    Handles:
    - True detached sleeping (`Start-Sleep` works with hidden/no-console processes, unlike `timeout.exe`).
    - Waiting for BOTH child Python PID and PyInstaller parent bootloader PID + matching EXE paths.
    - Unicode / Vietnamese / spaces / parentheses paths (e.g. OneDrive Business Desktop).
    - Transient locks from OneDrive sync, Windows Defender, or `_MEI` cleanup (retries up to 30s).
    - In-place copy overwrite (preserves Desktop icon position) with rename fallback + atomic rollback.
    """
    cur_q = _ps_quote(str(Path(current_exe)))
    new_q = _ps_quote(str(Path(new_exe)))
    bak_path = Path(new_exe).parent / f"{Path(current_exe).name}.bak"
    bak_q = _ps_quote(str(bak_path))
    old_path = Path(current_exe).parent / f"{Path(current_exe).name}.old"
    old_q = _ps_quote(str(old_path))
    log_q = _ps_quote(str(log_path or (default_update_staging_dir() / "last_update.log")))
    ppid_val = int(parent_pid) if parent_pid and int(parent_pid) > 0 and int(parent_pid) != int(pid) else 0
    relaunch_flag = "$true" if relaunch else "$false"

    return (
        "$ErrorActionPreference = 'Stop'\r\n"
        f"$Cur = {cur_q}\r\n"
        f"$New = {new_q}\r\n"
        f"$Bak = {bak_q}\r\n"
        f"$Old = {old_q}\r\n"
        f"$Log = {log_q}\r\n"
        f"$ChildPid = {int(pid)}\r\n"
        f"$ParentPid = {ppid_val}\r\n"
        f"$DoRelaunch = {relaunch_flag}\r\n"
        "\r\n"
        "function Write-Log([string]$Msg) {\r\n"
        "    try {\r\n"
        "        $dir = Split-Path -Parent $Log\r\n"
        "        if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }\r\n"
        "        Add-Content -LiteralPath $Log -Value (\"[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $Msg\") -Encoding UTF8\r\n"
        "    } catch {}\r\n"
        "}\r\n"
        "\r\n"
        "Write-Log \"Updater started: Cur=$Cur New=$New ChildPid=$ChildPid ParentPid=$ParentPid\"\r\n"
        "\r\n"
        "# 1. Wait for child Python process AND PyInstaller parent bootloader process to exit\r\n"
        "$curNorm = $Cur.ToLowerInvariant()\r\n"
        "for ($i = 0; $i -lt 90; $i++) {\r\n"
        "    $alive = $false\r\n"
        "    if (Get-Process -Id $ChildPid -ErrorAction SilentlyContinue) { $alive = $true }\r\n"
        "    if (-not $alive -and $ParentPid -gt 0) {\r\n"
        "        $pp = Get-Process -Id $ParentPid -ErrorAction SilentlyContinue\r\n"
        "        if ($pp) {\r\n"
        "            try {\r\n"
        "                if ($pp.Path -and $pp.Path.ToLowerInvariant() -eq $curNorm) { $alive = $true }\r\n"
        "            } catch {}\r\n"
        "        }\r\n"
        "    }\r\n"
        "    if (-not $alive) { break }\r\n"
        "    Start-Sleep -Milliseconds 500\r\n"
        "}\r\n"
        "Start-Sleep -Milliseconds 600\r\n"
        "\r\n"
        "# 2. Backup existing EXE into staging folder before overwriting\r\n"
        "$hasBackup = $false\r\n"
        "if (Test-Path -LiteralPath $Cur) {\r\n"
        "    try {\r\n"
        "        [System.IO.File]::Copy($Cur, $Bak, $true)\r\n"
        "        $hasBackup = $true\r\n"
        "    } catch {\r\n"
        "        Write-Log \"Backup warning: $($_.Exception.Message)\"\r\n"
        "    }\r\n"
        "}\r\n"
        "\r\n"
        "# 3. Overwrite target EXE with 30s retry loop (handles PyInstaller _MEI, OneDrive & Defender locks)\r\n"
        "$expectedSize = (Get-Item -LiteralPath $New).Length\r\n"
        "$swapped = $false\r\n"
        "for ($attempt = 1; $attempt -le 60; $attempt++) {\r\n"
        "    try {\r\n"
        "        [System.IO.File]::Copy($New, $Cur, $true)\r\n"
        "        if ((Get-Item -LiteralPath $Cur).Length -eq $expectedSize) {\r\n"
        "            $swapped = $true\r\n"
        "            Write-Log \"Replaced in-place on attempt $attempt\"\r\n"
        "            break\r\n"
        "        }\r\n"
        "    } catch {\r\n"
        "        # Fallback: Windows allows renaming a read-locked EXE (e.g. OneDrive/Explorer preview) in same dir\r\n"
        "        try {\r\n"
        "            if (Test-Path -LiteralPath $Old) { Remove-Item -LiteralPath $Old -Force -ErrorAction SilentlyContinue }\r\n"
        "            if (Test-Path -LiteralPath $Cur) {\r\n"
        "                [System.IO.File]::Move($Cur, $Old)\r\n"
        "            }\r\n"
        "            [System.IO.File]::Copy($New, $Cur, $true)\r\n"
        "            if ((Get-Item -LiteralPath $Cur).Length -eq $expectedSize) {\r\n"
        "                $swapped = $true\r\n"
        "                Write-Log \"Replaced via rename-fallback on attempt $attempt\"\r\n"
        "                Remove-Item -LiteralPath $Old -Force -ErrorAction SilentlyContinue\r\n"
        "                break\r\n"
        "            }\r\n"
        "        } catch {\r\n"
        "            if (-not (Test-Path -LiteralPath $Cur) -and (Test-Path -LiteralPath $Old)) {\r\n"
        "                try { [System.IO.File]::Move($Old, $Cur) } catch {}\r\n"
        "            }\r\n"
        "            if ($attempt -eq 1 -or ($attempt % 10 -eq 0)) {\r\n"
        "                Write-Log \"Attempt $attempt locked: $($_.Exception.Message)\"\r\n"
        "            }\r\n"
        "        }\r\n"
        "    }\r\n"
        "    Start-Sleep -Milliseconds 500\r\n"
        "}\r\n"
        "\r\n"
        "if ($swapped) {\r\n"
        "    Remove-Item -LiteralPath $New -Force -ErrorAction SilentlyContinue\r\n"
        "    Remove-Item -LiteralPath $Bak -Force -ErrorAction SilentlyContinue\r\n"
        "    Remove-Item -LiteralPath $Old -Force -ErrorAction SilentlyContinue\r\n"
        "} else {\r\n"
        "    Write-Log 'ERROR: Failed to replace EXE after 60 attempts; rolling back.'\r\n"
        "    if (-not (Test-Path -LiteralPath $Cur) -and $hasBackup -and (Test-Path -LiteralPath $Bak)) {\r\n"
        "        try { [System.IO.File]::Copy($Bak, $Cur, $true) } catch {}\r\n"
        "    }\r\n"
        "}\r\n"
        "\r\n"
        "# 4. Relaunch updated EXE cleanly from its folder\r\n"
        "if ($DoRelaunch -and (Test-Path -LiteralPath $Cur)) {\r\n"
        "    try {\r\n"
        "        $workDir = Split-Path -Parent $Cur\r\n"
        "        Start-Process -FilePath $Cur -WorkingDirectory $workDir\r\n"
        "        Write-Log 'Relaunched EXE successfully.'\r\n"
        "    } catch {\r\n"
        "        Write-Log \"Relaunch error: $($_.Exception.Message)\"\r\n"
        "    }\r\n"
        "}\r\n"
    )


def build_windows_updater_script(current_exe: Path, new_exe: Path, pid: int) -> str:
    """Legacy batch helper (fixed to use ping instead of broken detached timeout.exe + UTF-8 chcp 65001)."""
    cur_str = str(Path(current_exe))
    new_str = str(Path(new_exe))
    bak_str = f"{cur_str}.bak"
    return (
        "@echo off\r\n"
        "chcp 65001 >NUL 2>&1\r\n"
        "setlocal EnableExtensions\r\n"
        f"set \"PID={int(pid)}\"\r\n"
        f"set \"CUR={cur_str}\"\r\n"
        f"set \"NEW={new_str}\"\r\n"
        f"set \"BAK={bak_str}\"\r\n"
        "set /a WAIT_TRIES=0\r\n"
        ":wait_exit\r\n"
        "tasklist /FI \"PID eq %PID%\" 2>NUL | find /I \"%PID%\" >NUL\r\n"
        "if not errorlevel 1 (\r\n"
        "  set /a WAIT_TRIES+=1\r\n"
        "  if %WAIT_TRIES% GEQ 45 goto force_swap\r\n"
        "  ping -n 2 127.0.0.1 >NUL\r\n"
        "  goto wait_exit\r\n"
        ")\r\n"
        ":force_swap\r\n"
        "ping -n 2 127.0.0.1 >NUL\r\n"
        "set /a MOVE_TRIES=0\r\n"
        ":try_backup\r\n"
        "if exist \"%BAK%\" del /f /q \"%BAK%\" >NUL 2>&1\r\n"
        "move /y \"%CUR%\" \"%BAK%\" >NUL 2>&1\r\n"
        "if errorlevel 1 (\r\n"
        "  set /a MOVE_TRIES+=1\r\n"
        "  if %MOVE_TRIES% GEQ 30 goto abort_update\r\n"
        "  ping -n 2 127.0.0.1 >NUL\r\n"
        "  goto try_backup\r\n"
        ")\r\n"
        "move /y \"%NEW%\" \"%CUR%\" >NUL 2>&1\r\n"
        "if errorlevel 1 (\r\n"
        "  move /y \"%BAK%\" \"%CUR%\" >NUL 2>&1\r\n"
        "  goto abort_update\r\n"
        ")\r\n"
        "start \"\" \"%CUR%\"\r\n"
        "goto cleanup\r\n"
        ":abort_update\r\n"
        "if exist \"%CUR%\" start \"\" \"%CUR%\"\r\n"
        ":cleanup\r\n"
        "(goto) 2>NUL & del /f /q \"%~f0\" >NUL 2>&1\r\n"
    )


def launch_windows_self_update(
    current_exe: Path,
    new_exe: Path,
    pid: Optional[int] = None,
    parent_pid: Optional[int] = None,
    relaunch: bool = True,
) -> Path:
    """Write and spawn the detached PowerShell Windows self-replace script with a clean environment."""
    if sys.platform != "win32":
        raise RuntimeError("Automatic EXE self-replacement is only supported on Windows.")

    child_pid = pid or os.getpid()
    ppid = parent_pid if parent_pid is not None else os.getppid()
    staging = default_update_staging_dir()
    staging.mkdir(parents=True, exist_ok=True)
    log_path = staging / "last_update.log"

    ps1_text = build_windows_updater_ps1(
        current_exe=current_exe,
        new_exe=new_exe,
        pid=child_pid,
        parent_pid=ppid,
        log_path=log_path,
        relaunch=relaunch,
    )
    script_path = staging / f"pdfoverlay_updater_{child_pid}.ps1"
    # UTF-8 with BOM ensures Windows PowerShell 5.1 reads Vietnamese / Unicode paths accurately!
    script_path.write_text(ps1_text, encoding="utf-8-sig")

    clean_env = _clean_relaunch_env()
    creationflags = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
        ],
        creationflags=creationflags,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        env=clean_env,
    )
    return script_path


class _UpdaterSignals(QObject):
    check_finished = Signal(bool, object, str)
    download_progress = Signal(int, int)
    download_finished = Signal(str, object, str)


class _CheckUpdateTask(QRunnable):
    def __init__(self, manifest_url: str, manual: bool, signals: _UpdaterSignals) -> None:
        super().__init__()
        self.manifest_url = manifest_url
        self.manual = manual
        self.signals = signals

    def run(self) -> None:
        try:
            info = fetch_release_manifest(self.manifest_url)
            try:
                self.signals.check_finished.emit(self.manual, info, "")
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.check_finished.emit(self.manual, None, str(exc))
            except RuntimeError:
                pass


class _DownloadUpdateTask(QRunnable):
    def __init__(
        self,
        info: ReleaseInfo,
        dest_dir: Path,
        cancel_event: threading.Event,
        signals: _UpdaterSignals,
    ) -> None:
        super().__init__()
        self.info = info
        self.dest_dir = Path(dest_dir)
        self.cancel_event = cancel_event
        self.signals = signals

    def run(self) -> None:
        part_path = self.dest_dir / "PDFOverlayTool_update.exe.part"
        final_path = self.dest_dir / "PDFOverlayTool_update.exe"
        try:
            self.dest_dir.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(
                self.info.download_url,
                headers={"User-Agent": _USER_AGENT},
            )
            hasher = hashlib.sha256()
            received = 0
            with urllib.request.urlopen(req, timeout=30.0) as resp:
                cl = resp.headers.get("Content-Length")
                total = int(cl) if (cl and cl.isdigit()) else self.info.size_bytes
                with part_path.open("wb") as fh:
                    while True:
                        if self.cancel_event.is_set():
                            raise InterruptedError("Download cancelled")
                        chunk = resp.read(262_144)
                        if not chunk:
                            break
                        fh.write(chunk)
                        hasher.update(chunk)
                        received += len(chunk)
                        try:
                            self.signals.download_progress.emit(received, max(total, received))
                        except RuntimeError:
                            return

            if self.info.sha256:
                actual = hasher.hexdigest().lower()
                if actual != self.info.sha256.lower():
                    raise ValueError(
                        f"SHA-256 checksum mismatch (expected {self.info.sha256[:12]}..., got {actual[:12]}...)"
                    )

            part_path.replace(final_path)
            try:
                self.signals.download_finished.emit(str(final_path), self.info, "")
            except RuntimeError:
                pass
        except Exception as exc:
            if part_path.exists():
                try:
                    part_path.unlink()
                except OSError:
                    pass
            try:
                self.signals.download_finished.emit("", self.info, str(exc))
            except RuntimeError:
                pass


class AppUpdateController(QObject):
    """Main-thread Qt controller for non-blocking update checks and verified downloads."""

    update_available = Signal(object)
    up_to_date = Signal(str)
    check_failed = Signal(str)
    download_progress = Signal(int, int)
    download_ready = Signal(str, object)
    download_failed = Signal(str)

    def __init__(
        self,
        manifest_url: str = DEFAULT_UPDATE_MANIFEST_URL,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.manifest_url = manifest_url
        self._pool = QThreadPool.globalInstance()
        self._closed = False
        self._checking = False
        self._downloading = False
        self._cancel_event = threading.Event()
        self.latest_release: Optional[ReleaseInfo] = None

        self._signals = _UpdaterSignals(self)
        self._signals.check_finished.connect(
            self._on_check_finished, Qt.ConnectionType.QueuedConnection
        )
        self._signals.download_progress.connect(
            self._on_download_progress, Qt.ConnectionType.QueuedConnection
        )
        self._signals.download_finished.connect(
            self._on_download_finished, Qt.ConnectionType.QueuedConnection
        )

    def shutdown(self) -> None:
        self._closed = True
        self._cancel_event.set()

    def check_async(self, manual: bool = False) -> None:
        if self._closed or self._checking:
            return
        if not manual and not is_frozen_exe():
            return
        self._checking = True
        self._pool.start(_CheckUpdateTask(self.manifest_url, manual, self._signals))

    def download_update_async(
        self, info: ReleaseInfo, dest_dir: Optional[Path] = None
    ) -> None:
        if self._closed or self._downloading:
            return
        target_dir = dest_dir if dest_dir is not None else default_update_staging_dir()
        self._downloading = True
        self._cancel_event = threading.Event()
        self._pool.start(
            _DownloadUpdateTask(info, target_dir, self._cancel_event, self._signals)
        )

    def cancel_download(self) -> None:
        self._cancel_event.set()

    def _on_check_finished(self, manual: bool, info: object, error_msg: str) -> None:
        self._checking = False
        if self._closed:
            return
        if error_msg or not isinstance(info, ReleaseInfo):
            if manual:
                self.check_failed.emit(error_msg or "Unable to reach update server.")
            return
        self.latest_release = info
        if is_update_available(__version__, __build_sha__, __build_time__, info):
            self.update_available.emit(info)
        elif manual:
            self.up_to_date.emit(current_version_label())

    def _on_download_progress(self, received: int, total: int) -> None:
        if not self._closed:
            self.download_progress.emit(received, total)

    def _on_download_finished(
        self, staged_path: str, info: object, error_msg: str
    ) -> None:
        self._downloading = False
        if self._closed:
            return
        if error_msg or not staged_path:
            self.download_failed.emit(error_msg or "Download failed.")
            return
        self.download_ready.emit(staged_path, info)
