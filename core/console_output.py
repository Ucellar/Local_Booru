"""Keep Windows console backpressure out of the threads writing the journal."""

from queue import Full, Queue
from threading import Thread


class AsyncConsoleOutput:
    encoding = "utf-8"
    errors = "replace"

    def __init__(self, raw):
        self._raw = raw
        self._pending = Queue(maxsize=256)
        Thread(target=self._drain, daemon=True, name="windows-console-output").start()

    def write(self, text: str) -> int:
        try:
            self._pending.put_nowait(text)
        except Full:
            # The file handlers retain the journal. A selected console must
            # never apply backpressure to producers or grow this queue.
            pass
        return len(text)

    def flush(self) -> None:
        # The writer is unbuffered. Waiting for it here would block print()
        # and StreamHandler, which flush after nearly every write.
        pass

    def fileno(self) -> int:
        return self._raw.fileno()

    def isatty(self) -> bool:
        return True

    def _drain(self) -> None:
        while True:
            text = self._pending.get()
            try:
                pending = memoryview(text.replace("\r\n", "\n").replace("\n", "\r\n").encode(self.encoding, self.errors))
                while pending:
                    written = self._raw.write(pending)
                    if not written:
                        break
                    pending = pending[written:]
            except OSError:
                # A console closed during shutdown is an optional sink.
                pass


def install_windows_console_output(get_console_mode) -> None:
    import ctypes
    import msvcrt
    import sys

    def console_or_missing(stream) -> bool:
        if stream is None:
            return True
        try:
            handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
            mode = ctypes.c_ulong()
            return bool(get_console_mode(handle, ctypes.byref(mode)))
        except (AttributeError, OSError, ValueError):
            return False

    stdout = console_or_missing(sys.stdout)
    stderr = console_or_missing(sys.stderr)
    if stdout or stderr:
        # Own a separate unbuffered handle. A daemon blocked here must never
        # hold a Python standard stream's buffered lock during interpreter exit.
        raw = open("CONOUT$", "wb", buffering=0)
        output = AsyncConsoleOutput(raw)
        if stdout:
            sys.stdout = output
        if stderr:
            sys.stderr = output
