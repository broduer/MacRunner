"""Shared fake for the Windows sign-in Run key in tests."""

from __future__ import annotations


class FakeStartupRegistry:
    def __init__(
        self,
        *,
        supported: bool = True,
        value: str | None = None,
        read_error: Exception | None = None,
        write_error: Exception | None = None,
        delete_error: Exception | None = None,
    ):
        self.is_supported = supported
        self.value = value
        self.read_error = read_error
        self.write_error = write_error
        self.delete_error = delete_error
        self.calls: list[object] = []

    def supported(self) -> bool:
        return self.is_supported

    def read(self) -> str | None:
        self.calls.append("read")
        if self.read_error is not None:
            raise self.read_error
        return self.value

    def write(self, command: str) -> None:
        self.calls.append(("write", command))
        if self.write_error is not None:
            raise self.write_error
        self.value = command

    def delete(self) -> None:
        self.calls.append("delete")
        if self.delete_error is not None:
            raise self.delete_error
        self.value = None
