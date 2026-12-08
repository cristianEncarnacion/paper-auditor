"""
Isolated execution of generated re-analysis scripts.

Each script runs in a child process (`sys.executable`, same libraries as the auditor) with:
  * a fresh temporary working directory holding a COPY of the paper folder (PDFs left out), so
    a buggy script cannot damage the original data; the copy is what the script receives;
  * no network: proxy variables emptied and a `sitecustomize.py` (first on PYTHONPATH) that
    replaces socket creation and name resolution with an error, and blocks spawning processes;
  * a wall-clock timeout that kills the whole process tree, and output written to files of
    which only the tail is read back (a print loop cannot exhaust memory).

This is containment for honest-but-buggy model code, not a security boundary against a
determined attacker; the scripts only ever see the paper folder they were asked to analyse.

@author Cristian Encarnacion
"""
from __future__ import annotations

import contextlib
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from auditor.constants import FETCHED_SUBDIR

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 60
MAX_OUTPUT_CHARS = 20_000
PYTHON_FLAGS = ["-B"]                      # no .pyc files next to the scripts
SITECUSTOMIZE = "sitecustomize.py"
TIMEOUT_EXIT_CODE = -9
ENV_KEEP = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE",
            "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "APPDATA", "NUMBER_OF_PROCESSORS", "LANG", "LC_ALL")
PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
THREAD_VARS = {"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
NETWORK_ERROR = "network access is disabled for reproduction scripts"
COPY_IGNORE = ("*.pdf", "*.PDF", "__pycache__", ".git")
DATA_DIR_NAME = "paper"
STDOUT_FILE, STDERR_FILE = "stdout.txt", "stderr.txt"
MAX_OUTPUT_BYTES = 200_000_000           # past this the script is killed (print flood)
POLL_SECONDS = 0.2
KILL_WAIT_SECONDS = 10

# Loaded automatically by the child interpreter before the script.
SITECUSTOMIZE_CODE = f'''
import socket as _socket
import _socket as _csocket
import subprocess as _subprocess
import os as _os

_MSG = "{NETWORK_ERROR}"

def _blocked(*args, **kwargs):
    raise OSError(_MSG)

class _BlockedSocket(_socket.socket):
    def __init__(self, *args, **kwargs):
        raise OSError(_MSG)

_socket.socket = _BlockedSocket
_socket.create_connection = _blocked
_socket.getaddrinfo = _blocked
_socket.gethostbyname = _blocked
_socket.socketpair = _blocked
for _name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
    setattr(_socket, _name, _blocked)
    if hasattr(_csocket, _name):
        setattr(_csocket, _name, _blocked)
_csocket.socket = _BlockedSocket

class _BlockedPopen:
    def __init__(self, *args, **kwargs):
        raise OSError("starting processes is disabled for reproduction scripts")

_subprocess.Popen = _BlockedPopen
for _name in ("system", "popen", "spawnl", "spawnle", "spawnlp", "spawnv", "spawnve", "spawnvp", "startfile",
              "execv", "execve", "execl", "execle", "execlp", "execvp"):
    if hasattr(_os, _name):
        setattr(_os, _name, _blocked)
'''


@dataclass
class RunResult:
    exit_code: int
    stdout: str
    stderr: str
    seconds: float
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


def _env(sandbox_dir: Path) -> dict[str, str]:
    env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    env.update(dict.fromkeys(PROXY_VARS, ""))
    env.update(THREAD_VARS)
    env["NO_PROXY"] = "*"
    env["PYTHONPATH"] = str(sandbox_dir)
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["MPLBACKEND"] = "Agg"
    return env


def _tail_file(path: Path) -> str:
    if not path.exists():
        return ""
    with path.open("rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        fh.seek(max(0, size - MAX_OUTPUT_CHARS * 4))
        return fh.read().decode("utf-8", errors="replace")[-MAX_OUTPUT_CHARS:]


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the script and every process it started."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
    else:
        with contextlib.suppress(OSError):   # already gone
            os.killpg(proc.pid, signal.SIGKILL)
    try:
        proc.kill()
        proc.wait(timeout=KILL_WAIT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        logger.warning("Process %s did not exit after kill", proc.pid)


def _ignored(folder: str, names: list[str]) -> set[str]:
    """Not copied into the sandbox: caches, hidden files, and links (they may point outside the folder)."""
    skipped = set(shutil.ignore_patterns(*COPY_IGNORE)(folder, names))
    skipped |= {n for n in names if n.startswith(".") or (Path(folder) / n).is_symlink()}
    return skipped


def _output_size(*paths: Path) -> int:
    return sum(p.stat().st_size for p in paths if p.exists())


def run_script(script: Path, paper_dir: Path, timeout: float = TIMEOUT_SECONDS,
               fetched: Optional[Path] = None) -> RunResult:
    """Run `python script <copy of paper_dir>` in isolation and return the tail of its output.
    `fetched` (material downloaded for this paper) is copied into the same folder under `fetched/`."""
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="auditor_repro_", ignore_cleanup_errors=True) as tmp:
        sandbox = Path(tmp)
        (sandbox / SITECUSTOMIZE).write_text(SITECUSTOMIZE_CODE, encoding="utf-8")
        data = sandbox / DATA_DIR_NAME
        shutil.copytree(paper_dir, data, ignore=_ignored)
        if fetched is not None and Path(fetched).is_dir():
            shutil.copytree(fetched, data / FETCHED_SUBDIR, ignore=_ignored, dirs_exist_ok=True)
        # the script runs from a copy inside the sandbox, so its own location is not the output folder
        runnable = sandbox / Path(script).name
        shutil.copyfile(script, runnable)
        out_path, err_path = sandbox / STDOUT_FILE, sandbox / STDERR_FILE
        cmd = [sys.executable, *PYTHON_FLAGS, str(runnable), str(data)]
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        timed_out = flooded = False
        with out_path.open("wb") as out, err_path.open("wb") as err:
            proc = subprocess.Popen(cmd, cwd=sandbox, env=_env(sandbox), stdout=out, stderr=err,
                                    stdin=subprocess.DEVNULL, creationflags=flags,
                                    start_new_session=os.name != "nt")
            deadline = time.perf_counter() + timeout   # copying the data does not count against the script
            while proc.poll() is None:
                if time.perf_counter() > deadline:
                    timed_out = True
                elif _output_size(out_path, err_path) > MAX_OUTPUT_BYTES:
                    flooded = True
                if timed_out or flooded:
                    _kill_tree(proc)
                    break
                time.sleep(POLL_SECONDS)
        stdout, stderr = _tail_file(out_path), _tail_file(err_path)
    seconds = round(time.perf_counter() - start, 2)
    if timed_out:
        logger.warning("Script %s timed out after %.0f s", script.name, timeout)
        return RunResult(TIMEOUT_EXIT_CODE, stdout, stderr + f"\nTimeout: killed after {timeout:.0f} s", seconds, True)
    if flooded:
        return RunResult(TIMEOUT_EXIT_CODE, stdout, stderr + "\nKilled: output limit exceeded", seconds)
    return RunResult(proc.returncode, stdout, stderr, seconds)
