"""用 Windows Job Object 回收本次运行的进程树。"""

from contextlib import contextmanager
from pathlib import Path
import subprocess

import win32api
import win32con
import win32job


@contextmanager
def process_job(command, *, cwd, env, stdin, stdout, stderr):
    job = win32job.CreateJobObject(None, "")
    try:
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        with Path(stdin).open("rb") as payload, Path(stdout).open("wb") as out, Path(stderr).open("wb") as err:
            process = subprocess.Popen(command, cwd=cwd, env=env, stdin=payload, stdout=out, stderr=err,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                access = win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE
                handle = win32api.OpenProcess(access, False, process.pid)
                try:
                    win32job.AssignProcessToJobObject(job, handle)
                finally:
                    handle.Close()
                yield process
            finally:
                win32job.TerminateJobObject(job, 1)
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
    finally:
        job.Close()
