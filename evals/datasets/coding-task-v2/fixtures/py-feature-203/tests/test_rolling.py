import pytest

from src.rolling import RollingWindow


def test_mean_averages_current_samples():
    window = RollingWindow(4)
    for value in (2.0, 4.0, 6.0):
        window.add(value)
    assert window.mean() == 4.0


def test_window_evicts_oldest_sample():
    window = RollingWindow(2)
    for value in (1.0, 2.0, 3.0):
        window.add(value)
    assert window.samples() == [2.0, 3.0]
    assert window.mean() == 2.5


def test_mean_rejects_empty_window():
    window = RollingWindow(3)
    with pytest.raises(ValueError):
        window.mean()


def test_window_rejects_non_positive_size():
    with pytest.raises(ValueError):
        RollingWindow(0)
