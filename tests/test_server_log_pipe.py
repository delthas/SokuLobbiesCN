"""Exercise the production Linux stdout writer without reading its pipe."""
import subprocess
import sys


for close_reader in (False, True):
    child = subprocess.Popen(
        [sys.argv[1], "--log-pipe-child"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if close_reader:
        child.stdout.close()
    try:
        result = child.wait(timeout=8)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
        raise AssertionError("log writer hung with blocked/closed stdout")
    details = child.stderr.read().decode("utf-8", errors="replace")
    assert result == 0, details
    assert "log pipe child completed" in details, details
    child.stderr.close()
    if not close_reader:
        child.stdout.close()
    print("PASS", "closed stdout / SIGPIPE" if close_reader else "full stdout pipe / bounded shutdown")
