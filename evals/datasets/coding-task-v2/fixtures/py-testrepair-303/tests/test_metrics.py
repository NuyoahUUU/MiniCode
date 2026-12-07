from src.metrics import sample_mean


def test_sample_mean_returns_average():
    assert sample_mean([2.0, 4.0]) == 3.0
