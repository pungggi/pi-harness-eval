from calc import Box, _helper


def test_private_usage() -> None:
    box = Box()
    assert box._secret == _helper(1)
