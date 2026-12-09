"""Every import form pass 2 handles."""

import collections.abc as cabc
import os.path
import typing
import pkg.sub.tools
import pkg.sub.tools as tools_mod
from typing import TYPE_CHECKING

from starlette.routing import Route

from pkg.api import Router, route
from pkg.api import routing as api_routing
from . import core
from .core import LIMIT
from .sub import tools
from .star_src import *
from os.path import *

if TYPE_CHECKING:
    from pkg.core import Base

try:
    import ujson
except ImportError:
    ujson = None

try:
    from pkg.core import Base as Model
except ImportError:
    Model = object

R = Router
Alias = api_routing.Router
first = core.first


def lazy():
    from pkg.sub.tools import tool as t

    return t()


def shadow(Router):
    return Router


def uses_global():
    global R
    return R


class Holder:
    from pkg.core import helper

    def method(self):
        return helper
