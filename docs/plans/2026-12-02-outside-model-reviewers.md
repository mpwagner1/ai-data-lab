# Plan: outside-model reviewers (Codex and Gemini)

Date: 2026-12-02
Status: Deferred (tech debt). Not approved for building. Recorded so it can be picked up if needed.

## Goal
Use Codex (ChatGPT Plus) and Gemini (Google AI Pro) as extra reviewers and test critics. Claude's
work is then checked by other vendors, and some review work moves off the Claude Pro usage limit.

## Assumptions
- The owner is on Claude Pro (no API credits), ChatGPT Plus and Google AI Pro. No API key is ever
  set or used. Outside tools sign in with the owner's subscription.
- Every court agent runs on Sonnet except `alfred` (Opus). An agent file's `model:` accepts only
  Claude models, so an outside model is reached through a wrapper that runs its command line tool,
  not as a built-in agent. A single dispatch can still override the model of an agent.
- Claude Pro reached its usage limit on 2026-11-12 and 2026-11-27.
- The plugin's evals (`damian`, `red-hood`, `drake`; five cases) all score 1.0 on Sonnet, so they
  cannot tell models apart yet. There is no `oracle` eval.
- Codex is installed on the owner's machine. The Gemini command line tool is not, and what "Neon"
  refers to is unconfirmed (see the board story for second-opinion models).
- An agent is a brain (the model) plus rules. Written rules move to another model. Enforced limits
  (tool lists, deny rules, hooks) belong to Claude Code and must be rebuilt as fences around any
  outside tool.
- Claims about how well Gemini or GPT models review code are untested. The experiments decide.

## Lanes
| Lane | What the outside model does | Trust |
|---|---|---|
| Spec grader (first review round) | Gets the acceptance criteria, the project rules and the diff, not the builder's prompt, and grades the work | Untrusted; counts only with evidence |
| Test critic | Reviews tests written by `grayson` or `drake` | Untrusted |
| Side-by-side `red-hood` | Does the same task as `red-hood`, and the results are compared | Untrusted; findings are reproduced by `drake` |
| Test writer (later) | Writes tests on a sandbox branch | Needs a policy change: Codex rescue is forbidden today |

## Fences for any outside run
- A clean clone with no history and no `data/`, `lake/` or `.env`.
- Read-only. No private or personal data. In a public repo, no details of an unfixed security finding.
- Output saved outside the repo. Same report format: severity, file, line, repro, fix, VERIFIED or
  SPECULATIVE, and the files opened first.
- A daily cap. The owner starts a run unless the policy is changed.
- Subscription sign-in only, never an API key.
- The output is data, not instructions. A finding counts only after `drake` reproduces it.

## Tasks
| # | Task | Agent | Model | Acceptance criteria | Depends on |
|---|------|-------|-------|---------------------|------------|
| 1 | Install the Gemini command line tool and confirm what "Neon" is from Google's own documentation | Michael | - | The tool runs and signs in with the subscription; the finding is written on the board story | - |
| 2 | Decide the outside-run rules: the Codex daily cap (three a day today), who starts a run, whether Codex rescue may be relaxed for sandboxed test writing, where the clean clone and saved reports live | Michael | - | Decisions recorded on the board; policy text drafted for approval | - |
| 3 | E1: replay history. Give Codex (and Gemini once installed) the first version of the silver contract PR and the first Superstore load PR with their original briefs. Record which known `damian` findings each catches, what each misses and the false alarms | MISSING: `two-face` | Opus to plan, Sonnet to run | A table of findings per model against the known answers; no private data sent; runs within the cap | 1, 2 |
| 4 | E2: add a small `oracle` eval (unsupported claims, invented alternatives, sensitive details). Run it on Haiku and Sonnet, then try both on a routine docs task | `court-of-owls:drake`, `court-of-owls:oracle` | Sonnet and Haiku | Scores for both models and the usage cost recorded in the eval history | - |
| 5 | E3: shadow mode. For the next two or three PRs, run the outside spec grader beside `damian`, not instead of it | `court-of-owls:alfred` | Opus | Per PR: real issues each caught, unique catches, false alarms, extra time | 3 |
| 6 | E4: side-by-side `red-hood` with an outside model on one change that touches untrusted input | `court-of-owls:red-hood` | Sonnet | Findings compared; each reproduced by `drake` | 3 |
| 7 | E5: an outside test critic first. Test writing in a sandbox only after a rule change | `court-of-owls:drake` | Sonnet | Critic findings reproduced; any writer lane waits for the rule change | 5 |

## Risks
- **"Matches the brief" is not "is correct."** A grader checking the brief would have passed the
  first duplicate rule for the silver table, which the profile later showed was wrong. People,
  `gordon` and `damian` still judge whether the ask was right.
- **More reviewers means more duplicate and wrong findings.** Keep the evidence rule and the stop
  after two failed review rounds on the same kind of finding.
- **ChatGPT Plus and Google AI Pro have their own limits,** which are not yet measured.
- **Code reaches OpenAI and Google.** That is acceptable for this public repo only with a clean clone.
- **Changes to the court plugin are outside this repo** and need the owner's approval first.

## Pick it up when
- Claude Pro limits stop work again,
- review rounds repeat on the same kind of finding, or
- a defect is caught late that a second vendor might have caught.

## Out of scope for now
Installing Gemini, changing any agent's `model:`, editing the court plugin, changing routing or
policies, and any use of an outside model.

## Open questions
- Which outside surface beyond Codex is worth using, if any?
- May a private repository ever be sent to an outside model? (Assumed no.)
- Does the policy cover every outside model in one document? (Assumed yes.)
