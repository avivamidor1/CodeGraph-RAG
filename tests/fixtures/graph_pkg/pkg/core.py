"""Definitions, scopes and bindings for pass 1."""

__all__ = ["Base", "Router"]
__all__ += ("helper",)

LIMIT: int = 10
first = second = object()
left, (middle, right) = 1, (2, 3)


class Base:
    """A base class."""

    kind: str = "base"

    def __init__(self, name: str) -> None:
        self.name = name
        self.items: list[str] = []

    def describe(self) -> str:
        return self.name


class Router(Base):
    def __init__(self, prefix: str = "") -> None:
        super().__init__("router")
        self.prefix = prefix
        self.child = Base("child")

    @staticmethod
    def make(value):
        value.extra = 1
        return Router()

    @classmethod
    def build(cls, *args, key: str, **options):
        return cls()

    class Config:
        strict = True


def helper(x, y: int = 2):
    def inner(z):
        return z + x

    total = 0
    for i, j in [(1, 2)]:
        total += i + j
    with open("f") as handle:
        pass
    try:
        pass
    except ValueError as err:
        pass
    if (found := inner(1)) is not None:
        pass
    squares = [k * k for k in range(3)]
    return inner


def helper(x):  # redefined: helper@2
    return x


if LIMIT:

    def conditional():
        return 1

else:

    def conditional():  # conditional@2
        return 2


def outer():
    global LIMIT

    class Local:
        def method(self):
            return 1

    return Local
