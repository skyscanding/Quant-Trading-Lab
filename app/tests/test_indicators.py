import pytest

from gridapp.indicators import macd, moving_average, rsi


@pytest.mark.parametrize("n", [0, 1, 5])
def test_short_flat_series(n):
    assert macd([7] * n) == ([0] * n, [0] * n, [0] * n)
    assert rsi([7] * n) == [None] * n


def test_average_uses_bars_before_visible_window():
    values = moving_average(range(200))
    assert values[:2] == [0, 0.5]
    assert values[-140] == 50.5 and values[-1] == 189.5


def test_macd_first_close_seed_and_signal():
    # A rise of 351 gives first EMA increments of 54 and 26.
    line, signal, histogram = macd([10, 361, 361])
    third = 28 + 297 * 2 / 13 - 325 * 2 / 27
    assert line == pytest.approx([0, 28, third])
    assert signal == pytest.approx([0, 5.6, 4.48 + third / 5])
    assert histogram == pytest.approx([0, 22.4, third - signal[-1]])


def test_wilder_initial_average_and_smoothing():
    assert rsi([1, 3, 1, 2, 1], 2) == [None, None, 50, pytest.approx(200 / 3), 40]
    assert rsi(range(15)) == [None] * 14 + [100]
    assert rsi(range(15, 0, -1))[-1] == 0
    assert rsi([4] * 16)[14:] == [50, 50]
