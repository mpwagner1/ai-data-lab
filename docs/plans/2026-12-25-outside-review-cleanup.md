# Plan: clean up the leftovers in the outside review script

Date: 2026-12-25
Status: Approved by the owner in the session on 2026-12-26, with points 10, 11 and 12 accepted as they are and one pull request for everything.
Story: AB#138 (it numbers the points 1 to 15; the same numbers are used here)

## Goal

Earlier reviews left 14 small points about `scripts/outside_review.py`, the script that sends a pull
request to Codex. All are rated Low. This plan fixes them together, or records that the owner accepts
them. It also adds one review rule the owner asked for (point 7).

This repo is public, so points 6, 12 and 13 are named by area and severity only. Their details are on
the story.

## Where each point stands on `main` (8a910e4)

Checked by reading the code. The existing tests for interrupts and kept answers pass (66). Task 2
confirms each point with a test.

| # | Point | On `main` | Proposal |
| --- | --- | --- | --- |
| 1 | A second Ctrl+C lost the kept answer | Looks fixed by PR 247; tests cover it | Confirm, no change |
| 2 | Ctrl+C just after the success line prints a second result line | Still open; the second line no longer says "not run" in the cases read | Fix |
| 3 | The guide does not say exactly when an answer is kept | Half fixed: after a read error the answer is now kept. When the event log is over its size limit it is still removed, and the guide does not say so | Correct the guide, keep the behaviour |
| 4 | When only a log cannot be saved, the message does not name the findings that were saved | Still open | Fix |
| 5 | If Codex cannot start, the message still says it was called | Still open | Fix |
| 6 | Local file handling, Low | Still open | Fix |
| 7 | Review rule: a finding in an area on the "touches security" list always goes to `red-hood` | Not in the guide yet | Add |
| 8 | A test helper misses one way of changing permissions | Still open | Fix |
| 9 | A state folder that cannot be searched gives an unexpected error, not a clear reason | Still open | Fix |
| 10 | A results folder its owner cannot read is refused; it used to be repaired | Still so | Accept |
| 11 | A state folder its owner cannot read is refused; it used to work | Still so | Accept |
| 12 | Local file handling, Low | Still open | Accept |
| 13 | Local file handling, Low | Still open | Fix |
| 14 | After an interrupt, the message can say the results folder was not checked although it was | Still open | Fix the wording |
| 15 | An interrupt at the start of the cleanup can leave the temporary folder without a message | Still open | Make the gap smaller; it cannot be closed fully |

## Decisions for the owner

1. **Accept points 10, 11 and 12?** Recommended: yes. In each case the run stops before anything is
   sent. For 10 and 11 the owner can correct the folder's permissions by hand; repairing it in the
   script would bring back handling that PR 243 removed on purpose. The reason for 12 is on the story.
2. **One pull request for everything?** Recommended: yes. Point 7 is a separate subject, but a second
   pull request would need its own full set of reviews.

## Tasks

One GitHub issue, one branch and one draft pull request. The pull request is routed: it changes the
script that sends code to an outside model, and the review rules.

| # | Task | Agent (model) | Depends on | Done when |
| --- | --- | --- | --- | --- |
| 1 | Move the reporting and cleanup code out of `scripts/outside_review.py` into its own module. Nothing else changes | `grayson` (Sonnet) | Approval | The script is well under 500 lines; the new module is loaded and compared with `main` like the others; tests change only where they name the moved code; related tests pass; commit is local |
| 2 | Write a failing test for each point to be fixed in code (2, 4, 5, 6, 9, 13, 14, 15). Fix the test helper (8). Confirm point 1 and the two halves of point 3 | `drake` (Sonnet) | 1 | Each new test fails for the stated reason, or the report says why none can be written; nothing is pushed |
| 3 | Fix those points. Update `docs/REVIEW.md` for 3, 5 and 14. Add the rule of point 7 to `docs/REVIEW.md` and make `CLAUDE.md` agree. Go through the defect checklist. Open the draft pull request | `grayson` (Sonnet) | 2 | New tests and the full suite pass; no file reaches 500 lines; the guide says exactly when an answer is kept; tests and fixes are pushed together; public text follows the area and severity rule |
| 4 | First review | `damian`, then `red-hood` (Sonnet) | 3 | Both report on the current commit; checklist answered |
| 5 | Codex review | The owner starts it | 4 | Completed, or "not run" and the owner decides |
| 6 | Fixes, if needed: at most two rounds | `drake`, `grayson`, `damian`; `red-hood` if security is touched | 4, 5 | No reproduced finding left open |
| 7 | Final gate, then merge | `alfred` checks, the owner merges | 6 | CI and CodeQL green, story Resolved, then merged |

If no failing test can be written for a point, that point is not fixed. It goes to the owner, as
`docs/REVIEW.md` says.

## Not in this plan

- New features in the script, or a change to what is sent to Codex.
- The Gemini script (AB#96), the Claude settings (AB#106) and AB#105.
