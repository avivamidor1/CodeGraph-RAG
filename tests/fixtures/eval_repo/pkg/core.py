"""A tiny library for the evaluation build tests."""

import os

TIMEOUT = 30


class Base:
    """The base class."""

    def run(self):
        return helper()


class Child(Base):
    def run(self):
        return os.getpid()


def helper():
    def inner():
        return work(1)

    return inner()


def work(x):
    """Add one."""
    return x + 1
