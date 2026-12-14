"""Early pytest plugin (loaded via pytest.ini `-p winstub`).

Home Assistant's runner imports POSIX-only `fcntl` and `resource`. Stub them on
Windows so the HA test harness can load. No effect on Linux/macOS.
"""
import sys
import types

if sys.platform == "win32":
    if "fcntl" not in sys.modules:
        _f = types.ModuleType("fcntl")
        for _n in ("LOCK_EX", "LOCK_NB", "LOCK_UN", "LOCK_SH"):
            setattr(_f, _n, 0)
        _f.flock = lambda *a, **k: None
        _f.fcntl = lambda *a, **k: 0
        sys.modules["fcntl"] = _f
    if "resource" not in sys.modules:
        _r = types.ModuleType("resource")
        _r.RLIMIT_NOFILE = 7
        _r.getrlimit = lambda *_: (1024, 1024)
        _r.setrlimit = lambda *_: None
        sys.modules["resource"] = _r

    # The Windows asyncio loop needs a loopback socketpair at startup, which the
    # HA test plugin's per-test `pytest_socket.disable_socket()` would block.
    # Tests here never touch the network (HTTP is mocked), so make it a no-op.
    try:
        import pytest_socket

        pytest_socket.disable_socket = lambda *a, **k: None
    except ImportError:  # plugin not installed
        pass
