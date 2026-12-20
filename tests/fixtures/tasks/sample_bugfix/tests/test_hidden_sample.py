# HIDDEN_MARKER_DO_NOT_LEAK_7f3c9a
from app import add


def test_add_positive():
    assert add(2, 3) == 5


def test_add_negative():
    assert add(-4, 7) == 3
