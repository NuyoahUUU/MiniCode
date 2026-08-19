# Buggy Discount Project

This intentionally failing project demonstrates MiniCode's analysis-only
pytest path for a source file that does not match the built-in patch recipe.

Run the failing test:

```bash
python -m pytest -q
```

Expected result: one failing test because `discount_price()` adds the discount
instead of subtracting it.
