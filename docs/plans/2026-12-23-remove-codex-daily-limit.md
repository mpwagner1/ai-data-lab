# Plan: remove the daily limit on Codex reviews

Date: 2026-12-23
Status: Done for this repo (PR #239, merged 2026-12-23). Task 6 is still open and follows with AB#95.

## Goal

The owner can start as many Codex reviews a day as his ChatGPT plan allows. Today our own script stops
after three. That limit is ours, not OpenAI's.

## What stays the same

- Only the owner starts a review, in a terminal, and types the PR number to confirm.
- Codex reviews routed PRs only, after `red-hood`, through our own script and prompt.
- When the plan's allowance is used up, the review is "not run". It is never retried on paid credits.
- The sandbox proof, the time limit and the size limits for each review.
- The script stops before it sends anything if it cannot write to its results folder. Today the run
  counter happens to check the state folder, so its removal needs a check of its own (added when the
  work started).

## What we give up

The script no longer stops the owner from using up the allowance he also needs for his own ChatGPT
work. The owner decides that each time he starts a review.

## Tasks

One PR in this repo, after PR #237 is merged, because both change `CLAUDE.md` and `docs/REVIEW.md`.

| # | Task | Agent (model) | Depends on | Done when |
| --- | --- | --- | --- | --- |
| 1 | Write the failing test: a fourth review on the same day starts normally | `drake` (Sonnet) | #237 merged | It fails on today's script because of the daily limit |
| 2 | Remove the limit and the run counter from `scripts/outside_review.py`, and the tests that only cover them. Update `CLAUDE.md` and `docs/REVIEW.md`. Open a draft PR | `grayson` (Sonnet) | 1 | The new test and the full suite pass; a used-up allowance is still "not run"; a results folder that cannot be written stops the run before Codex is called; no current rule in this repo names a daily limit; old plans stay as they are |
| 3 | First review | `damian`, then `red-hood` (Sonnet) | 2 | Both report on the PR's current commit, with nothing open |
| 4 | Codex review. The PR is routed: it changes agent instructions and the script that starts an outside service | The owner starts it | 3 | Completed, or "not run" and the owner decides |
| 5 | Merge | The owner | 4 | Merged |
| 6 | Remove the same limit from the court-of-owls routing policy, as part of AB#95 | Own court-of-owls session | Owner opens that session | The policy no longer names a daily limit |

## Until task 6 is done

`AGENTS.md` says the stricter rule wins, and the court policy still says three a day. Task 2 therefore
adds one line to the guide: for this repo, the owner removed the daily limit, and the court policy
follows with AB#95.
