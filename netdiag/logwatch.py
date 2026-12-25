"""Incremental reader for Minecraft latest.log."""
from __future__ import annotations

from pathlib import Path


class LogWatcher:
    def __init__(self, path):
        self.path = Path(path) if path else None
        self.offset = 0
        self._partial = ""
        self.initial_lines = []
        self._prepare()

    def _prepare(self):
        if not self.path:
            return
        try:
            if not self.path.is_file():
                return
            size = self.path.stat().st_size
            with self.path.open("rb") as fh:
                start = max(0, size - 8192)
                fh.seek(start)
                data = fh.read()
            lines = data.decode("utf-8", errors="replace").splitlines()
            self.initial_lines = [line for line in lines[-15:] if line.strip()]
            self.offset = size
        except Exception:
            self.initial_lines = []
            self.offset = 0

    def poll(self):
        """Return newly appended complete lines since the previous call."""
        if not self.path:
            return []
        try:
            if not self.path.is_file():
                return []
            size = self.path.stat().st_size
            if size < self.offset:
                self.offset = 0
                self._partial = ""
            if size == self.offset:
                return []
            with self.path.open("rb") as fh:
                fh.seek(self.offset)
                data = fh.read()
            self.offset += len(data)
            if not data:
                return []
            text = self._partial + data.decode("utf-8", errors="replace")
            lines = text.splitlines()
            if text and not text.endswith(("\n", "\r")):
                if lines:
                    self._partial = lines.pop()
                else:
                    self._partial = text
                    lines = []
            else:
                self._partial = ""
            return lines
        except Exception:
            return []
