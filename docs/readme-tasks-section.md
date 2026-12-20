## Tasks

Each benchmark task lives under `tasks/<task_id>/` and separates what the agent
receives (`prompt.txt` and `repo/`) from hidden grading (`tests/` and
`test_hidden.sh`). This prevents the agent from reading or modifying the
grading suite while keeping visible `unittest` tests available inside `repo/`.

- **`task_01_bugfix`**: Fix compound negative duration parsing in `durations.py`
  while rejecting embedded signs and whitespace after a leading sign.
- **`task_02_refactor`**: Extract duplicated tax and coupon logic from `billing`
  into `billing/pricing.py`, add tiered coupons and `tax_exempt` support, and
  build a consolidated reporting module.

See [`tasks/README.md`](tasks/README.md) for the full task contract, grading
exit codes, and step-by-step instructions to add and validate new tasks with
`scripts/check_tasks.py`.
