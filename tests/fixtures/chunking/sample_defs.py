"""A sample module for the chunker tests. Line numbers are asserted, so append only."""

from typing import TYPE_CHECKING, overload


def plain(x: int, y: int = 2) -> int:
    """Add two numbers.

    Returns the sum.
    """
    return x + y


async def fetch(url: str) -> bytes:
    return b""


@decorator_one
@decorator_two(
    "arg",  # a comment inside the decorator
)
def decorated(
    a,  # first
    b: "str" = "x",
    *args,
    **kwargs,
) -> None:
    r"""Raw docstring with \n kept."""


class Widget(Base, metaclass=Meta):
    """A widget."""

    size: int = 1

    def __init__(self, size: int) -> None:
        self.size = size

    @property
    def value(self) -> int:
        return self.size

    @value.setter
    def value(self, new: int) -> None:
        self.size = new

    @staticmethod
    def _helper() -> None:
        def inner():
            return 1

        return inner()

    async def __aenter__(self): ...

    class Config:
        frozen = True

        def describe(self):
            f"""not a docstring {self}"""


@overload
def convert(x: int) -> int: ...
@overload
def convert(x: str) -> str: ...
def convert(x):
    return x


if TYPE_CHECKING:
    def maybe() -> None: ...
else:
    def maybe() -> None:
        pass


def factory():
    class Made:
        def method(self):
            def deepest():
                pass

            return deepest

    return Made


def __private_mangled(): pass


def _private(): pass


def test_looks_like_a_test():
    def helper():
        pass


class TestSuite:
    def check(self):
        pass
