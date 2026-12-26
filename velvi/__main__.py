"""Velvi application entry point."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
import signal
import sys
import threading

# Under pythonw.exe on Windows, stdout/stderr are None; libraries like tqdm/transformers
# or print() calls will crash unless routed to os.devnull.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from PySide6.QtWidgets import QApplication

from .config import LOG_PATH
from .controller import ReaderController
from .ui.pulse import pulse_icon
from .win_hooks import SingleInstanceGuard


def _configure_logging() -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    root_log = logging.getLogger("velvi")
    if root_log.handlers:
        return
    root_log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    fh = RotatingFileHandler(str(LOG_PATH), maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    root_log.addHandler(fh)
    if sys.stderr is not None and getattr(sys.stderr, "name", "") != os.devnull:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        root_log.addHandler(sh)


def _set_windows_identity() -> None:
    """Give the taskbar its own group even when launched through pythonw."""
    if sys.platform != "win32":
        return
    import ctypes

    try:
        set_id = ctypes.OleDLL("shell32").SetCurrentProcessExplicitAppUserModelID
        set_id.argtypes = [ctypes.c_wchar_p]
        set_id("Blagine.Velvi")
    except OSError as exc:
        logging.getLogger("velvi").warning("Could not set taskbar identity: %s", exc)


def main() -> int:
    _configure_logging()
    log = logging.getLogger("velvi")

    def _sys_excepthook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            return
        log.error("Uncaught exception:", exc_info=(exc_type, exc_value, exc_tb))

    def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
        log.error(
            "Uncaught thread exception in %s:",
            getattr(args.thread, "name", "unknown"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _sys_excepthook
    threading.excepthook = _thread_excepthook

    guard = SingleInstanceGuard()
    if not guard.acquire():
        log.info("Velvi is already running; exiting duplicate instance.")
        return 0

    _set_windows_identity()
    app = QApplication(sys.argv)
    app.setApplicationName("Velvi")
    app.setWindowIcon(pulse_icon())
    app.setQuitOnLastWindowClosed(False)

    controller = ReaderController(app)
    controller.start()

    # Allow clean Ctrl+C shutdown when run from terminal
    signal.signal(signal.SIGINT, lambda *_: controller.shutdown())

    try:
        return app.exec()
    finally:
        guard.release()


if __name__ == "__main__":
    raise SystemExit(main())
