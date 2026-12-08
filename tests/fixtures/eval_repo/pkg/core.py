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


def describe(value):
    """Describe a number for the logs: negative, zero or positive, and its successor."""
    if value < 0:
        sign = "negative"
    elif value == 0:
        sign = "zero"
    else:
        sign = "positive"
    return f"{sign} number whose successor is {work(value)}"
