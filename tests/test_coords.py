"""Coordinate mapping: model 0-999 -> screen pixels -> SendInput 0-65535."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
from _win import norm_to_px, px_to_sendinput_abs  # noqa: E402

SCREEN = (0, 0, 1920, 1080)


def windows_abs_to_px(n: int, origin: int, size: int) -> int:
    """How Windows maps an absolute coordinate back to a pixel (floor(n * size / 65536)).
    m1_04 checks the real behaviour with GetCursorPos after every click."""
    return origin + n * size // 65536


@pytest.mark.parametrize("nx,ny,expected", [
    (0, 0, (0, 0)),            # top-left corner
    (999, 0, (1919, 0)),       # top-right corner
    (0, 999, (0, 1079)),       # bottom-left corner
    (999, 999, (1919, 1079)),  # bottom-right corner: stays inside the screen
    (500, 500, (960, 540)),    # centre
])
def test_norm_to_px_corners_and_centre(nx, ny, expected):
    assert norm_to_px(nx, ny, 1920, 1080) == expected


def test_norm_to_px_applies_offset_and_image_size():
    # a 1280x720 crop whose top-left sits at (100, 50) on screen
    assert norm_to_px(0, 0, 1280, 720, 100, 50) == (100, 50)
    assert norm_to_px(999, 999, 1280, 720, 100, 50) == (100 + 1279, 50 + 719)


@pytest.mark.parametrize("nx,ny", [(-1, 0), (0, -1), (1000, 0), (0, 1000)])
def test_norm_to_px_rejects_out_of_range(nx, ny):
    with pytest.raises(ValueError):
        norm_to_px(nx, ny, 1920, 1080)


@pytest.mark.parametrize("x,y", [(0, 0), (1919, 0), (0, 1079), (1919, 1079)])
def test_sendinput_abs_corners_stay_in_range_and_map_back(x, y):
    nx, ny = px_to_sendinput_abs(x, y, SCREEN)
    assert 0 <= nx <= 65535 and 0 <= ny <= 65535
    assert (windows_abs_to_px(nx, 0, 1920), windows_abs_to_px(ny, 0, 1080)) == (x, y)


def test_sendinput_abs_round_trips_every_pixel():
    for x in range(1920):
        nx, _ = px_to_sendinput_abs(x, 0, SCREEN)
        assert windows_abs_to_px(nx, 0, 1920) == x
    for y in range(1080):
        _, ny = px_to_sendinput_abs(0, y, SCREEN)
        assert windows_abs_to_px(ny, 0, 1080) == y


def test_sendinput_abs_with_negative_virtual_origin():
    # second monitor to the left: virtual desktop starts at x=-1920, total width 3840
    vrect = (-1920, 0, 3840, 1080)
    for x, y in [(-1920, 0), (-1, 500), (0, 500), (1919, 1079)]:
        nx, ny = px_to_sendinput_abs(x, y, vrect)
        assert 0 <= nx <= 65535 and 0 <= ny <= 65535
        assert (windows_abs_to_px(nx, -1920, 3840), windows_abs_to_px(ny, 0, 1080)) == (x, y)


@pytest.mark.parametrize("x,y", [(-1, 0), (1920, 0), (0, 1080)])
def test_sendinput_abs_rejects_outside_desktop(x, y):
    with pytest.raises(ValueError):
        px_to_sendinput_abs(x, y, SCREEN)
