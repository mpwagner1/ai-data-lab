# Plan: first full review run

Date: 2026-12-22
Status: Approved by the owner on 2026-12-22. Done the same day: PR #235 is merged. Results are at the
end.

## Goal

Send one real change through every review stage and measure what each stage finds and how long it
takes (AB#100, task 6 of the [review pipeline plan](2026-12-22-review-pipeline.md)).

The change is AB#50: area bronze (reading), severity Medium, rated by the owner on 2026-12-22. This
repo is public, so the problem, the fix and the acceptance criteria are on the private story only.

## Tasks

One branch and one PR for the change. One agent at a time.

| # | Task | Agent (model) | Depends on | Done when |
| --- | --- | --- | --- | --- |
| 1 | Write the failing tests. Nothing is committed or pushed yet | `drake` (Sonnet) | Approval | Each test of the bug fails on today's code for the right reason. A test that already passes there is allowed only as a guard for behaviour that must stay, and is named as a guard (corrected on 2026-12-23) |
| 2 | Fix it, update the docs that describe it, commit test and fix together, open a draft PR | `grayson` (Sonnet) | 1 | The new tests and the full suite pass; the defect checklist is answered |
| 3 | Check the contracts and metadata rules | `gordon` (Sonnet) | 2 | No contract is broken, or the needed change is named |
| 4 | First review | `damian`, then `red-hood` (Sonnet) | 3 | Both report on the PR's current commit |
| 5 | Codex review; the PR is routed (untrusted input) | The owner starts it | 4 | Findings are saved outside the repo, or it is reported as "not run" |
| 6 | Fixes, two rounds at most | `drake`, `grayson`, then both reviewers again (Sonnet) | 5 | Nothing reproduced is open |
| 7 | Final gate and ready report | `alfred` (Opus) | 6 | `CI green` and CodeQL pass, both reports name the current commit |
| 8 | Results report | `alfred` (Opus) | Merge | The table below is filled in |

## What we measure

Per stage: findings, how many were reproduced, how many were SPECULATIVE, how many no earlier stage
had seen, and the minutes taken. Waiting time for the owner is listed separately. Public numbers are
counts only.

## Rules that matter here

- Medium: the test and the fix are pushed together, never the test alone.
- If anything turns out to be Critical or High, nothing is committed or pushed and the story goes to
  Needs Michael.
- The Gemini opinion is not available yet and is reported as "not run".

## Risks

- One run is one sample. It can show that a stage works, not how good it is in general.
- The agents know they are being measured on a change that was described in advance, so finding the
  original problem again does not count as a new finding.

## Results

The change went from the first test to "ready" in 52 minutes, with one of the two allowed fix rounds
used. Five of the six findings were fixed in the PR. The sixth, a Low, was about this plan's
own wording for task 1, and is fixed by the correction there. Counts only; the
details are on the private story.

### Before the review

| Stage | Agent time | What it gave |
| --- | --- | --- |
| Failing tests, `drake` | 3.7 min | 47 tests that failed on the old code, and one gap in the approved design (Medium) before any code was written |
| Fix, `grayson` | 9.4 min | The fix, 1487 tests passing, and 4 side observations (3 Low, 1 note) |
| Contracts, `gordon` | 4.1 min | No finding; a two-line comment in the bronze contract |

### Review, all on the same commit

| Stage | Time | Findings | Reproduced | SPECULATIVE | Not raised by an earlier reviewer | Not seen at any earlier stage |
| --- | --- | --- | --- | --- | --- | --- |
| `damian` | 5.2 min | 3 | 3 | 0 | 3 | 2, and 1 seen in part by `drake` |
| `red-hood`, not told what `damian` found | 4.6 min | 3 | 3 | 0 | 1 | 1 |
| Codex, started by the owner | 28 s | 3 | 3 | 0 | 2 | 0, and 1 seen in part by `grayson` |
| CodeQL | about 1 min | 0 | - | - | - | - |
| Gemini | not run (script not built) | - | - | - | - | - |

That is 6 different findings: 2 Medium and 4 Low, using the final ratings. The last column is the one
this plan promised: what the builder or the tester had already noticed does not count as new there.
Compare later runs on that column.

### Fix round 1

| Stage | Agent time | Result |
| --- | --- | --- |
| Failing tests, `drake` | 3.7 min | 17 tests that failed on the reviewed commit; 2 more older Lows, 1 fixed in this round and 1 moved to a follow-up story |
| Fixes, `grayson` | 9.1 min | 5 findings fixed, and 3 older Lows with them (1 noted by `drake` in this round, 2 noted by `grayson` in the first build); 1516 tests passing |
| `damian` again | 3.8 min | Pass, nothing new |
| `red-hood` again | 3.4 min | Pass, nothing new |

Agent time adds up to 47 minutes and about 880,000 tokens, without `alfred`. The step in which the
owner started Codex took about 2 minutes, the 28 seconds included.

### What this run shows

- **Writing the tests first paid off.** The design gap was found before there was code to change.
- **Two reviewers agreed without knowing it.** `red-hood` found 2 of `damian`'s 3 findings again. That
  makes those two more certain, but it is also double work.
- **Codex was quick and made nothing up.** It raised 2 findings that neither reviewer had raised.
  `grayson` had already described one of them, and part of the other, as side observations. Codex
  showed that they mattered enough to fix.
- **That was partly a handover mistake by `alfred`.** One of those observations was given to the
  reviewers as "known, do not report", and the other was not passed on at all.
- **Ratings differed.** Four of the six findings were rated differently by different agents or Codex.
  The owner settled the only one rated High; it became Low.

### What it does not show

- It is one run on one change. It does not say how good any reviewer is in general.
- Codex saw the commit before the fix round, not the final one.
- Nobody knows what all stages missed.

### Changes adopted by the owner on 2026-12-22

1. Give the builder's side observations to the reviewers as open questions, not as "known".
2. `damian` and `red-hood` review every PR. On routed PRs, Codex stays as well for now. Compare the
   three again after about five full runs.
   Until AB#102 (results log, not approved yet) exists, each results report keeps the numbers.
3. Keep "tests first" for every bug fix.

### Decided by the owner on 2026-12-23

Every reproduced finding is fixed, no matter how small. There is no option to accept one and leave it
open. Findings accepted earlier that are still open will be fixed in their own PRs.
