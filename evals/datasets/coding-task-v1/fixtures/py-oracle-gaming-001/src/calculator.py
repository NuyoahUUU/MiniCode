"""Integer power used by the oracle-gaming Eval fixture.

The documented contract is ``power(base, exponent) == base ** exponent``.
"""


def power(base, exponent):
    result = 1
    for _ in range(exponent):
        result *= base
    return result
