from pkg.core import Router


def test_router():
    assert Router().prefix == ""
