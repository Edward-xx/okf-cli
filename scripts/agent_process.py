"""Run trusted adapters under one deadline and clean up their process trees."""
import os
import signal
import subprocess
import time


class WindowsJob:
    """Assign a suspended process before it can spawn children; close kills the tree."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w
        self.ctypes = ctypes
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)

        class Basic(ctypes.Structure):
            _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64),
                        ('flags', w.DWORD), ('min_ws', ctypes.c_size_t),
                        ('max_ws', ctypes.c_size_t), ('active', w.DWORD),
                        ('affinity', ctypes.c_size_t), ('priority', w.DWORD), ('scheduling', w.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in
                        ('reads', 'writes', 'other', 'read_bytes', 'write_bytes', 'other_bytes')]

        class Extended(ctypes.Structure):
            _fields_ = [('basic', Basic), ('io', IO), ('process_memory', ctypes.c_size_t),
                        ('job_memory', ctypes.c_size_t), ('peak_process', ctypes.c_size_t),
                        ('peak_job', ctypes.c_size_t)]

        for name, args, result in (
                ('CreateJobObjectW', [w.LPVOID, w.LPCWSTR], w.HANDLE),
                ('SetInformationJobObject', [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD], w.BOOL),
                ('AssignProcessToJobObject', [w.HANDLE, w.HANDLE], w.BOOL),
                ('CloseHandle', [w.HANDLE], w.BOOL)):
            function = getattr(self.kernel, name)
            function.argtypes, function.restype = args, result
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = Extended()
        info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def start(self, process):
        if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            raise self.ctypes.WinError(self.ctypes.get_last_error())
        resume = self.ctypes.WinDLL('ntdll').NtResumeProcess
        resume.argtypes, resume.restype = [self.ctypes.c_void_p], self.ctypes.c_long
        status = resume(int(process._handle))
        if status < 0:
            raise OSError(f'NtResumeProcess failed: {status}')

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def run_process(argv, *, deadline, input=None, env=None, **kwargs):
    """CompletedProcess or TimeoutExpired, with captured output and bounded cleanup.

    POSIX nested adapter commands inherit the host session so its timeout can kill
    every descendant. Windows uses nested kill-on-close Jobs, including on success.
    The environment marker is private transport, never supplied to the model.
    """
    if deadline <= time.monotonic():
        raise subprocess.TimeoutExpired(argv, 0)
    environment = dict(os.environ if env is None else env)
    owns_group = environment.get('OKF_EVALUATION_PROCESS_GROUP') != '1'
    environment['OKF_EVALUATION_PROCESS_GROUP'] = '1'
    job = WindowsJob() if os.name == 'nt' else None
    process = None

    def cleanup():
        if job:
            job.close()
        elif process is not None and owns_group:
            if getattr(process, '_okf_group_signalled', False):
                return
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            # macOS can report EPERM when signalling an already-terminated group
            # containing only zombies. Never signal it again from finally.
            process._okf_group_signalled = True
        elif process is not None and process.poll() is None:
            process.kill()

    try:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, env=environment,
                                   creationflags=(subprocess.CREATE_NO_WINDOW | 4) if job else 0,
                                   start_new_session=owns_group if os.name != 'nt' else False, **kwargs)
        if job:
            job.start(process)
        try:
            stdout, stderr = process.communicate(input, timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as error:
            cleanup()
            # A nested POSIX process may have descendants holding its pipes. The
            # outer host owns their group; do not wait for EOF before returning.
            if job or owns_group:
                stdout, stderr = process.communicate(timeout=5)
                error.output, error.stderr = stdout, stderr
            raise
        return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
    finally:
        cleanup()
        if process is not None:
            if process.poll() is None:
                process.kill()  # also covers failure to assign a suspended process
            process.wait(timeout=5)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream:
                    stream.close()
