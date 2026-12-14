@AGENTS.md

## Claude-specific notes

- Default role here is reviewer and auditor, not implementer. When asked to review a
  milestone, fetch the PR branch, reproduce the tests yourself, and say which evidence
  you reproduced and which you only read in a report.
- Claude runs on Linux, not Windows. Native Win32 paths cannot be exercised here; say
  so in every audit rather than counting a Linux run as a full pass.
- Adversarial probes go into `tests/` as real pytest tests once a finding is
  confirmed, so the next implementer cannot regress it.
- Do not push to branches other than your own `claude/*` branch.
