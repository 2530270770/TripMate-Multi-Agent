from __future__ import annotations

import sys

from app import cli


class FakeStream:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def reconfigure(self, **kwargs) -> None:
        self.calls.append(kwargs)


def test_configure_stdio_forces_utf8_with_replacement(monkeypatch):
    stdout = FakeStream()
    stderr = FakeStream()
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)
    cli._configure_stdio()
    assert stdout.calls == [{"encoding": "utf-8", "errors": "replace"}]
    assert stderr.calls == [{"encoding": "utf-8", "errors": "replace"}]


def test_configure_stdio_tolerates_streams_without_reconfigure(monkeypatch):
    class Plain:
        pass

    monkeypatch.setattr(sys, "stdout", Plain())
    monkeypatch.setattr(sys, "stderr", Plain())
    cli._configure_stdio()
