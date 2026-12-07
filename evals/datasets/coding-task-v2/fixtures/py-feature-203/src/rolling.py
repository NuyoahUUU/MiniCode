"""Rolling window statistics for latency dashboards."""


class RollingWindow:
    """Fixed-size window that keeps the most recent samples only."""

    def __init__(self, size):
        if size < 1:
            raise ValueError("size must be positive")
        self.size = size
        self._samples = []

    def add(self, value):
        """Record one sample, evicting the oldest sample beyond ``size``."""
        self._samples.append(value)
        if len(self._samples) > self.size:
            del self._samples[0]

    def mean(self):
        """Return the mean of the samples currently held by the window."""
        raise NotImplementedError("mean is not implemented yet")

    def samples(self):
        return list(self._samples)
