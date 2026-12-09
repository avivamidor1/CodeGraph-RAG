"""Annotations that name no class whose methods the value has (Stage 4.7's fix)."""

import types
import typing

from fastapi import Depends


def no_types(value: typing.Any, mod: types.ModuleType, fn: typing.Callable):
    value.keys()
    mod.anything()
    fn.method()


def outer(mod: types.ModuleType):
    def read_root(c=Depends(mod.dependency_c)):
        return c

    return read_root


class Store:
    def keys(self):
        return []


def builtin_named(value):
    return value.keys()


def same_line(path: str):
    path = path.rstrip("/")
    return path


def augmented():
    message = "start"
    message += helper_text()
    return message.rstrip()


def helper_text():
    return "x"
