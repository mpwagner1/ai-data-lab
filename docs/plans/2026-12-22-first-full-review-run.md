# Plan: first full review run

Date: 2026-12-22
Status: Proposed. Waiting for the owner's approval. No code has changed.

## Goal

Send one real change through every review stage and measure what each stage finds and how long it
takes (AB#100, task 6 of the [review pipeline plan](2026-12-22-review-pipeline.md)).

The change is AB#50: area bronze (reading), severity Medium, rated by the owner on 2026-12-22. This
repo is public, so the problem, the fix and the acceptance criteria are on the private story only.

## Tasks

One branch and one PR for the change. One agent at a time.

| # | Task | Agent (model) | Depends on | Done when |
| --- | --- | --- | --- | --- |
| 1 | Write the failing tests. Nothing is committed or pushed yet | `drake` (Sonnet) | Approval | Each test fails on today's code for the right reason |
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
