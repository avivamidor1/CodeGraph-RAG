"""A package that re-exports, the way fastapi/__init__.py does."""

from . import routing
from ..core import helper
from .routing import *
from .routing import Router as Router
