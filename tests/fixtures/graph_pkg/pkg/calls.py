"""Calls and bases for pass 3: one per resolution rule and unresolved reason."""

import typing
from typing import Annotated, Optional

from starlette.routing import Router as StarletteRouter

from pkg import core
from pkg.api import routing as api_routing
from pkg.core import Base, Router, helper

T = typing.TypeVar("T")
SomeVar = typing.NamedTuple("SomeVar", [])


class Service(StarletteRouter):
    def __init__(self, router: Router, base: Optional[Base] = None) -> None:
        super().__init__()
        self.router = router
        self.engine: core.Base = core.Base("x")
        self.child = Router()
        self.callback = helper

    def run(self) -> None:
        self.prepare()
        self.add_route("/")
        self.router.describe()
        self.engine.describe()
        self.child.make(1)
        self.callback()

        def inner():
            return self.prepare()

        inner()

    def prepare(self):
        return helper(1)

    @classmethod
    def create(cls):
        return cls()


class Plain:
    def __init__(self):
        super().__init__()


class Child(Base, metaclass=type):
    def go(self, request: "Router", maybe: Base | None, wrapped: Annotated[Base, "meta"], other):
        request.describe()
        maybe.describe()
        wrapped.describe()
        other.only_here()
        other.run()
        other.not_defined_anywhere()
        self.describe()
        Base.describe(self)
        Router.describe(self)
        core.helper(2)
        api_routing.route()
        typing.cast(int, 1)
        len([])
        ", ".join([])
        other()
        handlers = {}
        handlers["x"]()
        missing_function()
        Router().make(1)
        [f(1) for f in other]
        (lambda g: g())(1)


class Unique:
    def only_here(self):
        return 1

    def run(self):
        return 2


class Outer:
    class Inner:
        pass


class UsesInner(Outer.Inner):
    pass


class Box(typing.Generic[T]):
    pass


class FromVar(SomeVar):
    pass


class FromCall(typing.NamedTuple("X", [])):
    pass


class FromMissing(NotDefined):
    pass


class Error(Exception):
    pass


class DiamondA(Base):
    pass


class DiamondB(Base):
    def describe(self):
        return "b"


class Diamond(DiamondA, DiamondB):
    def show(self):
        return self.describe()


app = Router()
app.make(1)


@helper(3)
def decorated(x=helper(4)) -> None:
    pass


class Holder2:
    def __init__(self):
        self.stored = helper
        self.cache = {}

    def use(self, other):
        items = []
        items.append(1)
        self.cache.get("k")
        copied = typing.cast(int, other)
        copied.refresh()
        other.stored()


class HasStored:
    def stored(self):
        return 1
