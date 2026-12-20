# durations

Lightweight standard-library helpers for parsing and formatting human-readable
time durations using `datetime.timedelta`.

## Supported units

- `us`: microseconds
- `ms`: milliseconds
- `s`: seconds
- `m`: minutes
- `h`: hours
- `d`: days (24 hours)
- `w`: weeks (7 days)

## Running tests

```bash
python -m unittest discover -s tests -v
```
