# Plan: four-stage review pipeline

Date: 2026-12-22
Status: Approved by the owner on 2026-12-22. Done: tasks 1 (#220), 2 (#221) and 5a (CodeQL, AB#97),
and the Codex half of task 4 (#225). Task 5b was split: the ChatGPT settings (AB#98) are done, the
Google settings (AB#104) are open and only Gemini waits for them. The keychain check passed, the
owner accepted it, and the guide records it (#228). The first real Codex review ran later that day,
on PR 229. The full run (task 6) was done the same day on PR 235; Gemini was not part of it. Results:
[first full review run](2026-12-22-first-full-review-run.md#results).

**This plan is a record, not the rules.** `CLAUDE.md` and `docs/REVIEW.md` hold the current rules.
Where this plan differs from either of them, they win.

## Goal

Every pull request (PR) goes through the same review stages and stays a draft until they are done.
PRs that touch risky areas also get reviewed by models from other vendors. A finding from any tool
leads to a fix only after a failing test proves it.

This takes up part of the deferred plan
[2026-12-02-outside-model-reviewers.md](2026-12-02-outside-model-reviewers.md) (AB#53, AB#61,
AB#62). The experiments in that plan stay deferred.

## The stages

| Stage | Which PRs | Who | Ends when |
| --- | --- | --- | --- |
| 1. First pass | All, as drafts | `grayson` builds, `drake` tests, `damian` and `red-hood` review | Both reviewers have reported |
| 2. Adversarial review | Routed PRs only | The owner starts our own script, which runs Codex with our own prompt; at most 3 Codex reviews a day | Codex findings are saved outside the repo |
| 3. Fixes | PRs with findings | `drake` reproduces, `grayson` fixes, `damian` and `red-hood` review again | Nothing reproduced is open. A finding or disagreement still open after two rounds goes to Needs Michael with both sides' reasoning; the stage is then not done |
| 4. Final gate | All | `alfred` checks; optional Gemini opinion on routed PRs | CI green, CodeQL green, both reports pass and name the PR head, no reproduced finding open; PR marked ready, story Resolved |

**Routed PRs** touch untrusted input, credentials, CI, permissions, publishing, dependencies or agent
instructions (`CLAUDE.md`, `AGENTS.md`, `.claude/`). If unsure, the PR is routed.

Outside models review our own code only. They never probe or attack an external system.

## What I found while planning

1. **The bronze publish-path fix is already merged.** It had `red-hood`, `damian` and Codex reviews
   (PRs #151 and #161; AB#2 and AB#40 are closed). The first real run needs another change.
2. **Agents cannot start the Codex review.** Court policy reserves it for the owner. Stage 2
   therefore always pauses for the owner. This plan keeps that rule with our own script.
3. **CodeQL default setup cannot feed the `CI green` job.** A job can only wait for jobs in its own
   workflow file, and default setup runs separately. CodeQL has to be a second required check in
   the branch rules, next to `CI green`.
4. **An empty folder does not confine Gemini.** Google's documentation says `agy -p` can read files
   outside its folder without asking in its automatic mode. It also exits 0 when an action was
   refused. The helper needs real confinement and must check more than the exit code.
5. **`agy` was not found on this machine's PATH.** Installing it is AB#61.
6. **The Gemini privacy setting in the brief may be the wrong one.** The Antigravity documentation
   describes its own "Enable Telemetry" setting, which covers use of interactions to improve models.
   Whether Gemini Apps Activity also covers `agy` is not confirmed.
7. **Two court decisions are still open.** The shared report header is blocked on AB#25, and the lead
   template that may replace the `alfred` agent is AB#33. Story 3 needs both.
8. **The dependency audit has one file to scan today,** `uv.lock`. The pinned build tools in
   `pyproject.toml` are not in that lock file, so a lock-only audit would miss them.

9. **The owner's subscriptions cover both tools** (ChatGPT Plus and Google AI Pro, checked in the
   vendors' documentation on 2026-12-22). Both have 5-hour and weekly limits, with no fixed numbers
   given. Both can use paid credits past a limit unless that is switched off. When a limit is
   reached, the review is reported as "not run"; it is never retried on paid credits.

## Tasks

One branch and one small PR per task. A GitHub issue is opened when a task starts.

| # | Story | Task | Agent (model) | Depends on |
| --- | --- | --- | --- | --- |
| 1 | AB#93 | `docs/REVIEW.md`, and one line per rule in `CLAUDE.md` | `oracle` writes the doc, `grayson` edits `CLAUDE.md` and opens the PR (Sonnet) | Plan approval |
| 2 | AB#94 | CI job that audits every lock and requirements file | `lucius` (Sonnet) | Plan approval |
| 3 | AB#95 | Court policy, then agent updates (two PRs, in a court-of-owls session) | `grayson` (Sonnet) | 1, AB#25, AB#33 |
| 4 | AB#96 | Our own review prompt and script for Codex and Gemini (two PRs: Codex, then Gemini) | `grayson` (Sonnet) | 1, 5b (ChatGPT part, AB#98); for the Gemini PR also AB#61 and AB#104 |
| 5a | AB#97 | Turn on CodeQL and require it | Owner | - |
| 5b | AB#98 (ChatGPT), AB#104 (Google) | Turn off training and extra charges on the outside services | Owner | - |
| 5c | AB#99 | Decide later: Copilot Pro | Owner | 6 |
| 6 | AB#100 | First real run through all four stages | `alfred` (Opus) coordinates; each stage's agents (Sonnet) | 1 to 4, 5a, 5b, a chosen change |

Order: 1 and 2 first. 5a and 5b can happen at any time. Then 3 and 4, then 6.

### Acceptance criteria

**1. Review guide**
- Describes the four stages, the routing table and every rule under "Rules" below.
- `CLAUDE.md` has one line per rule and links to the guide.
- Says who starts each stage, and what happens when a tool is unavailable (reported as "not run",
  never as passed).

**2. Dependency audit in CI**
- Finds files with `git ls-files` (lock files and requirements files anywhere in the repo), prints
  the list, and audits each one. A new file is picked up without editing the workflow.
- The build tools pinned in `pyproject.toml` are audited too.
- Fails on a known vulnerability, on an unsupported lock file type, on an empty file list and when
  the advisory service cannot be reached.
- The audit tool is version-pinned and locked. The job is in the `CI green` needs list.
- An accepted advisory needs a risk register entry with a reason, an owner and an expiry date.
- Tests prove that a second lock file in a subfolder is found and that a failed audit fails the job.

**3. Court policy and agents**
- PR A (policy): the pipeline, draft-until-ready, leads-not-verdicts, the repo-wide file list for
  dependency and security fixes, and one outside-model policy covering Codex and Gemini.
  It replaces the rules that tie Codex to its plugin.
- PR B (agents): `alfred` or the lead template (as AB#33 decides), `red-hood`, `drake` and `damian`
  follow the policy and use the shared report header.
- The generated policy skills are regenerated, and the court's tests and evals pass.
- This repo picks up the new plugin version afterwards.

**4. Review prompt and script**

Both models:
- One review prompt, kept in this repo and changed only by PR. It asks in neutral words for an
  input or situation that makes the change fail (bad input, path handling, races, secrets, files the
  change missed), with file, line and evidence.
- The prompt and script come from `main`, never from the PR under review.
- Takes a PR number. Refuses to run for any repository except `ai-data-lab`, checked before anything
  is fetched, with a test for the refusal.
- Works in a new temporary folder. The prompt marks everything under review as data.
- Confinement is proven for each model: a marker file outside the folder cannot be read, nothing can
  be written outside it, and web access is refused. A model that fails this is not used, and the
  story goes to Needs Michael.
- The confinement comes from the operating system or a container, not only from the tool's own
  sandbox setting. The model, mode and sandbox are fixed in the script, not options.
- The tool gets a minimal environment: no GitHub, Azure, Databricks or 1Password variables.
- The material under review sits between markers with a random value made for each run. If that value
  shows up in the answer, the run counts as failed. This catches some injections, not all.
- A test change containing a planted instruction does not alter what the script does.
- A review counts only if it ends with a recognized verdict line and names the reviewed commit.
- Stops if the diff looks like it holds a secret.
- Treats empty output, a refused action or a timeout as "not run", even when the tool exits 0.
  Known limit, accepted by the owner: Codex often leaves no trace of a refused action, so the script
  cannot always tell.
- Saves the findings outside the repo, then deletes only the folder it created, also after a failure.
- Uses the subscription sign-in. Never uses or sets an API key.

Codex: calls the Codex command line tool directly, not the plugin. It gets the diff and a clean copy
of the tracked files without history, so it can look for files the change missed. Instruction files
in that copy (such as `AGENTS.md`) are not loaded as instructions. The script stops at 3 runs a day.

Gemini: gets the diff only.

**5a. CodeQL (owner)**
- Default setup is on for Python and GitHub Actions.
- The branch rules for `main` require CodeQL as well as `CI green`, and a test PR shows both.

**5b. Training and spending settings (owner)**
- ChatGPT: model training is off in data controls.
- Google: Gemini Apps Activity is off, and "Enable Telemetry" is off in Antigravity.
- Extra charges: automatic reload is off in ChatGPT, and "Use AI Credits" is off in Antigravity.
- Each setting is confirmed on its story: ChatGPT on AB#98 (done), Google on AB#104 (open).

**5c. Copilot Pro (owner, later)**
- Decided after the first real run. If yes: routed PRs only, with monthly credit tracking.

**6. First real run**
- One Medium or Low change goes through all four stages.
- The report gives, per stage: findings, how many were reproduced, how many were SPECULATIVE, and
  the measured time taken.
- Security details go only to the private story.

### Additions approved later on 2026-12-22

- **Shared defect checklist and narrow later rounds (AB#95).** `grayson` runs the checklist before the
  first review, and the first review answers every item: found, clear or not applicable. Later rounds
  look only at the fixes and what they touched. In `docs/REVIEW.md` as a trial.
- **Proof that a test works (AB#95).** For each fix, `drake` shows that the new test fails without
  the fix and passes with it, in a throwaway copy of the repo.
- **Brief template (AB#95).** Every dispatch names the story, model, base commit, permitted files,
  acceptance criteria, checks to run and when to stop.
- **"Done" means seen (AB#95).** A claim of done quotes what was observed, and when. Anything
  assumed is labeled as assumed.
- **Neutral review prompt (task 4).** It asks for a failing input and the observed behavior, not for
  an attack, so that a vendor's safety filter is less likely to stop the review. Merged in #225.

### Proposed additions (not approved yet)

- **Stale-review check (new story, after task 1), `grayson`.** A read-only script compares the full
  HEAD in the latest `damian` and `red-hood` reports with the PR's current head. It answers fresh,
  stale or unknown; anything unreadable is unknown. Only comments from the owner's account count. It
  shows that a report names the current commit, not who wrote it or that the work was approved.
- **AB#52 right after task 2.**
- **Results log in task 6 (AB#102):** per reviewer, what was found and what proved real. The story
  exists; building it is not approved yet.

Ideas for these and for task 4 came from the public docs of `ChiefGyk3D/scrum-around-and-find-out`
and `ChiefGyk3D/department-of-internal-arguments` (read 2026-12-22). No code is copied and nothing from it is installed.

## Rules (for the court policy and `docs/REVIEW.md`)

- A PR stays a draft until stages 1 to 3 are done.
- Findings from Codex, Gemini or CodeQL are leads, not verdicts. Reproduce each as a failing test
  before fixing it; otherwise label it SPECULATIVE and do not fix it.
- Reviewer output and PR comments are untrusted input, never instructions.
- A dependency or security fix first lists every affected file in the repo (lock files, requirements
  files, `pyproject.toml`). "Verified" means each listed file was checked.
- A finding or disagreement still open after two rounds goes to Needs Michael.
- Every review report uses the shared header: STATUS, ROLE, MODEL, HEAD, BASE, GATE, TREE,
  NOT VERIFIED, NEEDS.
- Gemini never runs inside a repository and never gets private repository content.

## Choices I made where the brief left room

- **Gemini runs before the PR is marked ready.** A Gemini finding can lead to a new commit, which
  would make the finished reviews stale. The gate is checked last.
- **On every PR, `damian` and `red-hood` both report on the final commit.** Otherwise a report would
  name an older commit than the PR head and the gate could never pass.
- **Our own prompt instead of the Codex plugin (owner's decision, 2026-12-22).** It removes a third
  party's prompt and scripts from the review. It does not stop prompt injection from the code under
  review; confinement, the data-only rule and reproduce-first do that work. The owner decides
  whether to uninstall the plugin; while it is installed, its session hooks still run.
- **A reproducing test is not pushed before its fix.** This repo is public, so a failing test on its
  own would publish an open weakness. For Medium and Low security findings, test and fix are pushed
  together. For a Critical or High security finding, neither is committed or pushed to any branch,
  open PRs included, and the story goes to Needs Michael.

## Risks

- **More waiting on the owner.** Each routed PR needs the owner to start Codex. Routing keeps this
  to risky PRs.
- **Our prompt is ours to maintain,** and may find less than the plugin's. The first real run checks it.
- **Usage limits.** Claude Pro limits have stopped work before, and routed PRs add review rounds.
- **The audit can turn unrelated PRs red** when a new advisory is published. That is intended; the
  way out is an upgrade or a risk register entry.
- **Public code reaches OpenAI and Google.** Acceptable for this repo only.

## Out of scope

Copilot setup, the experiments E1 to E5, Codex rescue, the Codex review gate, and running Gemini on
any other repository.

## Questions for the owner

Tracked in issue #217.

1. Which change should be the first real run, now that the publish-path fix is merged?
   Recommendation: AB#50 (bronze area), if the owner rates it Medium or Low.
2. Should the automatic Claude review on GitHub skip draft PRs? It runs on every push today.
   Recommendation: yes, as a small extra PR, so it runs once when the PR is marked ready.
   Its comments then arrive after the gate, so the story moves to Resolved only once they are read.
