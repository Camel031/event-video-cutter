"""subprocess.run wrapper that retries transient Windows process-launch failures.

Under heavy batch load (many ffmpeg/ffprobe children spawned while Resolve renders
4K), Windows can fail to initialize a new process: the child exits immediately with
an NTSTATUS launch-failure code (e.g. 0xC0000142 STATUS_DLL_INIT_FAILED, from
desktop-heap / resource exhaustion) before the program runs at all. That is
transient, not a bad command, so a short backoff-and-retry recovers instead of
dropping the segment. Genuine non-zero exits (a real ffmpeg error) are re-raised
immediately.
"""
import subprocess
import time

# NTSTATUS codes meaning "the process could not start", as surfaced in
# CalledProcessError.returncode on Windows.
LAUNCH_FAILURE_CODES = frozenset(
    {
        0xC0000142,  # STATUS_DLL_INIT_FAILED (3221225794) - desktop heap exhausted
        0xC0000017,  # STATUS_NO_MEMORY (3221225495)
        0xC0000018,  # STATUS_CONFLICTING_ADDRESSES (3221225496)
    }
)


def run(cmd, *, retries: int = 4, base_delay: float = 2.0, sleep=time.sleep, **kwargs):
    """Like subprocess.run, but retry a transient process-launch failure.

    Only a CalledProcessError whose returncode is a known launch-failure NTSTATUS
    is retried (linear backoff: base_delay, 2*base_delay, ...); any other non-zero
    exit (a genuine ffmpeg/ffprobe error) is re-raised at once. kwargs pass straight
    through to subprocess.run; sleep is injectable for tests.
    """
    last = None
    for attempt in range(retries + 1):
        try:
            return subprocess.run(cmd, **kwargs)
        except subprocess.CalledProcessError as e:
            code = (e.returncode & 0xFFFFFFFF) if e.returncode is not None else None
            if code not in LAUNCH_FAILURE_CODES or attempt == retries:
                raise
            last = e
            sleep(base_delay * (attempt + 1))
    raise last
