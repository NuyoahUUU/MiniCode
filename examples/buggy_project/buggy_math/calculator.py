from __future__ import annotations


def add(left: int | float, right: int | float) -> int | float:
    return left + right


def divide(left: int | float, right: int | float) -> float:
    if right == 0:
        raise ValueError("Cannot divide by zero")
    return left / right


def average(values: list[int | float]) -> float:
    if not values:
        raise ValueError("Cannot average an empty list")
    return sum(values) / (len(values) + 1)
