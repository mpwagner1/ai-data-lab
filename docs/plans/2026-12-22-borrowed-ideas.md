# Plan: ideas to borrow for ai-data-lab and court-of-owls

Date: 2026-12-22
Status: C1 to C4 and C9 are approved (AB#95). A1 and A3 have stories (AB#101, AB#102), created at the
owner's request; building them is not approved yet. The rest is proposed.
Already in this repo: the checklist (C1), narrow later rounds (C3) and the report header (C5), in
`docs/REVIEW.md`. The matching changes to the court plugin are not built.

## Goal

Improve our own tools with ideas from two public projects by ChiefGyk3D:
`scrum-around-and-find-out` and `department-of-internal-arguments`. We keep our own agents and
rules, install nothing and copy no text or code.

## How far to trust the evidence

These are one person's results from small samples. His pilot had 12 tasks on one day, and his
review counts were tagged by keyword. Treat each idea as a trial and measure it here.

## Ideas for ai-data-lab

| # | Idea | Why | Agent | Size |
| --- | --- | --- | --- | --- |
| A1 | **Check that our safety tests work.** In a throwaway copy, remove one bronze safety check at a time and see whether a test fails. Report the checks no test protects. | His reviews found 14 checks in one module that could be deleted with every test still passing. We have never looked. | `drake` | Medium |
| A2 | **Add the rule to `docs/TESTING.md`:** every safety check has a test that fails when the check is removed. | Keeps A1 from coming back. | `oracle` | Small |
| A3 | **Results log with fixed fields:** story, PR, reviewer, round, findings, how many were real, minutes. Counts only. | `docs/plans/log.md` is prose, so we cannot count which reviewer earns its cost. | `grayson` | Small |
| A4 | **Read-only check of the branch rules,** run by the owner: `CI green` and CodeQL required, force pushes off. | Settings can change without a commit. Agents are not allowed to use `gh api`. | `lucius` | Small |
| A5 | **"Unknown" is not "success".** When a write to a cloud service times out, report the result as unknown and check before trying again. | Blind retries create duplicates. Matters once the lake moves to cloud storage. | `gordon`, `grayson` | Later |

## Ideas for court-of-owls

| # | Idea | Why | Where | Size |
| --- | --- | --- | --- | --- |
| C1 | **Shared defect checklist.** The builder uses it before review, and round one answers every item. | In his 22 review rounds, 43 of 44 later findings were of types a first-round checklist covers. | AB#95 | Medium |
| C2 | **Prove each fix.** Undo the fix in a throwaway copy, see the test fail, restore it, see it pass, and show a clean tree. | A test that passes either way protects nothing. | AB#95 | Small |
| C3 | **Narrow second reviews.** Round two checks the listed findings and what the fix touched. If it fails, ask whether the design is wrong before patching again. | Fixes create new defects: 15 of 44 later findings were in code a fix had added. | AB#95 | Small |
| C4 | **Standard brief** with story, model, base commit, permitted files, checks and stop conditions. | An agent starts with no memory of the conversation. | AB#95 | Small |
| C5 | **Shared report header.** | The lead can log and check a report without rereading it. | AB#25 | Decided there |
| C6 | **Dispatch check as a hook.** Warn when a brief names no story, or when a forbidden agent is used. Warn only at first; block later if it proves accurate. | Written rules are forgotten. Our own log shows rows added in batches instead of at each dispatch. | New story | Medium |
| C7 | **One access table per role:** may it write, use the network, see secrets, post publicly? A test compares the table with the agent files. | Today this is spread over the agent files. | New story | Medium |
| C8 | **New eval: a test that cannot fail.** `damian` must notice it. | Shows whether C2 works. | New story | Small |
| C9 | **"Done" means seen.** A claim of done quotes what was observed, and when. Anything assumed is labeled as assumed. | A successful command is not proof that the result works. | AB#95 | Small |

## Already in place

Two separate verdicts, a clean-tree proof, checking install scripts before running PR code, an eval
history that goes stale when prompts change, a two-round limit, and private handling of security
findings.

## Not taking

- His installers, hooks, scripts and board tools.
- An agent that merges PRs.
- Extra roles and knowledge packs outside our work.
- Local models, usage-based routing and hardware-key approvals: too much upkeep for a few repos.
- Up to five or six review rounds. We keep two.

## Order

1. C1 to C4 and C9 with the review pipeline (AB#95), because they shape how reviews run.
2. A1, then A2. A1 needs none of the other work and may find real gaps.
3. A3 before the first real run (AB#100), so the run is measured.
4. C8, then C6 and C7.
5. A4 after CodeQL is on (AB#97). A5 with the cloud lake work.

A1 may show unprotected safety checks. This repo is public, so its details go only to the private
story, under the usual rules for security findings.

## Not reviewed

His source code, the wiki, and most of his knowledge packs. The review covered both READMEs and the
main docs pages on roles, reviews, lessons, sandboxing and enforcement.
