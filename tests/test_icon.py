import tkinter as tk

from stt import icon


def pixel(data: bytes, size: int, x: int, y: int) -> tuple[int, ...]:
    at = (y * size + x) * 4
    return tuple(data[at : at + 4])


def test_icon_is_a_white_microphone_on_a_coloured_tile_with_clear_corners():
    data = icon.rgba((220, 40, 40), 48)
    assert len(data) == 48 * 48 * 4
    assert pixel(data, 48, 0, 0)[3] == 0
    assert pixel(data, 48, 24, 18) == (255, 255, 255, 255)
    r, g, b, a = pixel(data, 48, 5, 40)
    assert a == 255 and r > 200 and g < 90 and b < 90


def test_argb_is_the_same_picture_in_another_order():
    r, g, b, a = pixel(icon.rgba(icon.BLUE, 24), 24, 3, 12)
    assert pixel(icon.argb(icon.BLUE, 24), 24, 3, 12) == (a, r, g, b)


def test_tk_reads_the_png(tk_root):
    image = tk.PhotoImage(master=tk_root, data=icon.png(icon.BLUE, 32))
    assert (image.width(), image.height()) == (32, 32)
    assert image.get(16, 12) == (255, 255, 255)
    assert image.transparency_get(0, 0)
