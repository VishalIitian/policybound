# Before: one shop, its rules in Python

These are the eval runs from before policies became files, kept exactly as recorded (commit `4424fcc`). At that
point policybound served one shop, Kitebird, with its rules as constants in `policy.py`, 28 scenarios, and no
help-page search.

They are the "before" in [../SUMMARY.md](../SUMMARY.md): the current Kitebird runs are compared with these on the
same 28 scenarios. [SUMMARY.md](SUMMARY.md) here is the summary as it was then, and [first-run/](first-run/) is the
first full Haiku run, which found the one policy violation seen in any run (a ₹38,999 refund without approval, with
the policy in the prompt only).

The scenario file these ran against is `evals/scenarios.toml` at that commit; its 28 scenarios are now the first 28 in
[../../scenarios/kitebird.toml](../../scenarios/kitebird.toml), unchanged.
