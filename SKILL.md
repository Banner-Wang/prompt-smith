---
name: prompt-smith
description: Write, optimize, and test prompts through automatic, measured iteration. Use when the user wants to "write a prompt", "optimize a prompt", "improve a prompt", "test a prompt", "reduce hallucination/repetition/length drift", "make a prompt follow instructions better", or run an automatic prompt-tuning loop. Builds an eval suite, establishes a baseline, then iterates one hypothesis at a time — keeping changes that raise the score and reverting ones that don't — until it converges.
allowed-tools:
  - Read
  - Write
  - Edit
  - Bash
  - Grep
  - Glob
  - AskUserQuestion
---

# Prompt Smith

Optimizing a prompt by eyeballing one output and rewriting on vibes is how prompts quietly regress. This skill replaces that with a **measured iteration loop**: every change is a hypothesis tested against a fixed eval suite, kept only if the score goes up. It is model-agnostic — the thing that runs the prompt and the thing that judges output are pluggable external commands.

It covers both halves of prompt work through **one** pipeline:
- **AUTHORING** — writing a prompt from scratch. You draft `v0` using the authoring principles, then harden it in the loop. Writing without then measuring is just vibes with extra steps — the draft is an *entry point*, not the finish line.
- **ITERATION** — improving a prompt that already exists. You start from the existing version as `v0` and go straight into the loop.

The only difference is where `v0` comes from. From BASELINE onward the two are identical, which is why this is one skill, not two.

## The core loop

```
              ┌─ author v0 (from scratch) ─┐
FRAME ────────┤                            ├─ BASELINE ─ [ DIAGNOSE → HYPOTHESIZE → EDIT → MEASURE → KEEP/REVERT ]* ─ CONVERGE
              └─ adopt v0 (existing prompt)┘                    ↑_____________________________________________________|
```

The bracketed block repeats. Each pass changes **one thing**, re-runs the **same** suite, and compares against the current best. This is the entire discipline — the rest of this document is how to execute each step well.

> **Non-negotiable rules**
> 1. **Never change the prompt and the eval suite in the same iteration.** If the suite is wrong, fix it in its own step and re-baseline. Otherwise you can't attribute a score change to anything.
> 2. **One hypothesis per iteration.** Bundling three edits means a score drop tells you nothing about which edit caused it.
> 3. **Keep the baseline frozen.** All iterations compare to the same suite and same runner. Change either and prior scores are void.
> 4. **A change that doesn't raise the score gets reverted**, even if it "reads better." The suite is the authority; if you trust your taste over the suite, the suite is incomplete — go fix the suite (step FRAME/DIAGNOSE), don't override it.

## Workspace layout

All work for one optimization run lives in a self-contained directory so it's inspectable and resumable:

```
<workdir>/
  config.env              # one place to declare both models (runner + judge); keys by env-var NAME
  suite.yaml              # the eval suite (cases + asserts + judge rubric) — FROZEN once baselined
  runner.sh               # pluggable: turns a prompt into model output (reads config.env)
  judge.sh                # pluggable: scores output against a rubric (reads config.env; optional)
  prompts/
    v0.md                 # baseline (the starting prompt)
    v1.md, v2.md, ...     # one file per iteration — never edit in place
  runs/
    v0.json, v1.json ...  # full eval result per version (each stamped with suite_hash)
  registry.jsonl          # machine-readable ledger: one line per version (score, hypothesis, decision, suite_hash)
  LOG.md                  # human-readable narrative ledger (the "why")
```

Pick `<workdir>` from context. If the project already has a versioned prompt directory (e.g. `prompts/<name>/v1.md` with a `current.txt` pointer), reuse it and put `config.env`/`suite.yaml`/`runs/`/`registry.jsonl`/`LOG.md` alongside, rather than inventing a parallel tree. Otherwise default to `./prompt-smith/<name>/`.

The bundled scripts are the engine — you do not reimplement evaluation logic in the conversation:
- `scripts/run_eval.py` — render → run → score → report; stamps each run with a `suite_hash`.
- `scripts/diff_runs.py` — per-case diff; **refuses to compare two runs scored against different suites** (different `suite_hash`) unless `--force`.
- `scripts/registry.py` — append/query the structured ledger (`record`, `log`, `best`, `show`).

**Two ledgers, two readers.** `registry.jsonl` is for machines (query "which version won", "what was v3's hypothesis") and `LOG.md` is for humans (the narrative reasoning). Keep both — they don't replace each other.

---

## Step 1 — FRAME (align on the need)

Before any prompt text exists, get the *intent* explicit. Ask the user only what you can't infer from context (use AskUserQuestion for genuine forks; otherwise state your assumption and proceed). This step is the same whether you're authoring from scratch or optimizing — you're agreeing on what "good" means before you can measure it.

- **Task & success criteria.** What is the prompt for, and what does a *good* output look like — concretely enough to test? "More natural" is not testable; "≤45 words, no repeated opener from last turn, stays in first person" is.
- **Failure modes to fix / avoid.** When optimizing: what's wrong *now*? When authoring: what are the known traps for this kind of prompt? Each named failure (repetition, length drift, identity confusion, format breakage, refusal, hallucination) becomes one or more eval cases.
- **Representative inputs.** Real samples beat synthetic ones. If the project already has scene/sample data and prior prompt versions, they're the source of truth — mine them for cases and for the failures the existing versions already document.

## Step 1a — RULES (align on the constraints)

Turn the intent into explicit rules, sorted by how they'll be measured. This sorting *is* the design work — it forces "make it good" into checkable commitments.

- **Hard constraints** → deterministic asserts (word/line caps, required/forbidden strings, JSON validity, regex). Anything objectively pass/fail.
- **Soft qualities** → judge rubric (tone, coherence, persona fidelity, helpfulness). Anything that needs judgment.
- **Out of scope** → state what you're explicitly *not* optimizing, so it doesn't sneak into the suite later and move the goalposts.

Confirm this list with the user before building the suite — a rule you both missed here becomes a failure mode you never test. This applies to from-scratch work too: aligning on rules *before* writing v0 is exactly the "align requirements → align rules → plan → write" order, not an afterthought.

## Step 1b — PLAN (turn rules into the suite, get sign-off)

The plan for a prompt **is its eval suite.** Building it before writing the prompt is what stops authoring from collapsing into "write a version and hope."

1. Draft `suite.yaml` from the RULES (see `references/test-cases.md` for schema and `assets/suite.template.yaml` to copy): one case per failure mode, hard constraints as asserts, soft qualities as a judge rubric. Include cases a good prompt should *already* pass — they're your regression guard.
2. Set up the models. Copy `assets/config.template.env` to `<workdir>/config.env` and fill in the **runner** (the model that runs the prompt under test) and, if using LLM-as-judge, the **judge** (a strong model that scores output). Ask the user which provider/model to use for each (AskUserQuestion) and write the config for them — don't make them hunt through docs. Keys are referenced by env-var *name*, never stored in the file. Copy `assets/runner.sh` and `assets/judge.sh` alongside; they read `config.env` and branch on provider, so you never edit them to switch models. See `references/runners.md`.
3. **Smoke-test the runner and judge on one case before trusting the suite** — a broken runner reads as a terrible prompt:
   ```bash
   echo '{"prompt":"Say exactly: hello world","case":"smoke","vars":{}}' | bash <workdir>/runner.sh
   echo '{"output":"hello world","rubric":"says hello world","prompt":"","case":"smoke","vars":{}}' | bash <workdir>/judge.sh
   ```
4. **Show the user the case list for approval before proceeding** — this is the cheap checkpoint. The suite is the contract both halves of the work are graded against; agreeing on it now is far cheaper than discovering after ten iterations that it tested the wrong thing.

This is the from-scratch flow you'd expect — *align need → align rules → plan → write* — with the plan made concrete and runnable rather than prose. When optimizing an existing prompt, you do the same: the suite is still the plan, you just already have a `v0` to point it at.

## Step 1c — DRAFT v0 (authoring only; skip if a prompt already exists)

If the user already has a prompt, copy it to `prompts/v0.md` and go to BASELINE. Otherwise draft `v0` now, *after* the suite — so you're writing toward an agreed target, not guessing at one. Draft from the principles in `references/authoring.md`:

- **Start short.** Write the smallest prompt that could plausibly pass the suite — two or three sentences beats a screenful. You'll *add* constraints later only when a failing case proves you need them. A long first draft hides which lines actually matter.
- **Point, don't re-describe.** Reference where the answer lives ("follow the format in the previous version", "match the persona in the character sheet") instead of re-explaining context the model can read.
- **Prefer a built-in feedback loop over more rules.** If the output can self-check (a verify step, a format the runner validates), that beats spelling out every instruction.
- **Embed a plan/approval step only if the prompt drives a multi-step task** — for agentic/task prompts, having the model "make a plan and confirm before acting" is the highest-ROI line. This is a property of the *prompt's runtime behavior*, distinct from the planning *you* just did in Step 1b — a single-shot reply template has nothing to plan at runtime, so don't embed it there.

A first draft is a **hypothesis, not a deliverable.** Don't polish it — get it to BASELINE fast so the suite, not your taste, tells you what to fix.

## Step 2 — BASELINE

The suite, runner, and `v0` all exist now (from Step 1b/1c). This step just establishes the starting score everything else is measured against.

1. Run the suite on `v0`:
   ```bash
   python3 scripts/run_eval.py <workdir>/suite.yaml --prompt <workdir>/prompts/v0.md --out <workdir>/runs/v0.json
   ```
2. Record the baseline in **both** ledgers — the structured one (machine-queryable) and `LOG.md` (the narrative):
   ```bash
   python3 scripts/registry.py record <workdir> --version v0 --decision BASELINE \
       --reason "initial baseline" --run runs/v0.json
   ```
   `run_eval.py` stamps each result with a `suite_hash`; `registry.py` reads the score and that hash straight out of the run JSON, so the ledger can never disagree with the actual eval. This is the number every later version is judged against — once recorded, the suite and runner are **frozen**.
3. **If the baseline already passes everything**, one of two things is true: there's nothing to optimize (you're done), or — far more likely for a fresh suite — the suite is too lax. Tighten the asserts/rubric, re-baseline, and only then proceed.

A noisy runner (high temperature, sampling) makes single-sample scores jitter. If a score moves by less than run-to-run noise, treat it as no change. For decisions near the threshold, run the suite 2–3× — see `references/iteration-loop.md` on noise.

## Step 3 — THE ITERATION LOOP

Repeat until CONVERGE. Each pass:

1. **DIAGNOSE** — Open the lowest-scoring cases in the current best `runs/vN.json`. Read the actual outputs and the failed asserts / judge reasons. Find the *single most impactful* failure pattern. Don't guess from the prompt text — look at what the model actually produced.
2. **HYPOTHESIZE** — State, in `LOG.md`, one specific cause and one specific edit you predict will fix it. "Model drops the user as the actor in actions → add an explicit subject-anchoring rule near the output instructions → expect the identity-confusion cases to rise." A hypothesis you can't phrase as cause→edit→expected-effect isn't ready to test.
3. **EDIT** — Copy the current best to `prompts/v{N+1}.md` and make **only** that one change. Apply the prompt-engineering techniques in `references/optimization-techniques.md` (instruction placement & cache-friendliness, positive over negative framing, few-shot exemplars, decomposition, constraint anchoring). Never edit a version in place — each version is an immutable record.
4. **MEASURE** — Run the **same** suite on the new version:
   ```bash
   python3 scripts/run_eval.py <workdir>/suite.yaml --prompt <workdir>/prompts/v{N+1}.md --out <workdir>/runs/v{N+1}.json
   ```
   Then diff against the current best to see *which cases moved*:
   ```bash
   python3 scripts/diff_runs.py <workdir>/runs/vBEST.json <workdir>/runs/v{N+1}.json
   ```
   `diff_runs.py` refuses (exit 2) if the two runs carry different `suite_hash` values — that means the suite changed and the scores aren't comparable. Don't `--force` past it; re-baseline instead (see the break-the-loop protocol).
5. **KEEP / REVERT** —
   - Aggregate up **and** no case regressed below threshold → **keep**; this is the new best.
   - Aggregate up but a previously-passing case broke → you traded one failure for another. Usually **revert** and target the original failure more surgically; the regression means your edit had a side effect.
   - Aggregate flat or down → **revert**. The hypothesis was wrong. Record *why* you think it failed — that knowledge shapes the next hypothesis.
6. **LOG** — Record the iteration in **both** ledgers, whatever the outcome:
   ```bash
   python3 scripts/registry.py record <workdir> --version v{N+1} --parent vBEST \
       --hypothesis "cause → edit → expected" --decision KEPT_or_REVERTED \
       --reason "what the diff showed" --run runs/v{N+1}.json
   ```
   Then append the human-readable entry to `LOG.md`. Reverted attempts are as valuable as kept ones — both ledgers keep you from re-trying dead ends. `registry.py log` shows the whole history; `registry.py best` returns the current best version on the active suite.

### Stuck? (the break-the-loop protocol)
If **two consecutive hypotheses fail**, stop tweaking. The problem is likely not where you're looking:
- Re-read the *raw outputs*, not the prompt. Is the failure even what you think it is?
- Is the **suite** miscalibrated — asserting something the task doesn't actually need, or a judge rubric that's punishing good output? If so, fix the suite in its own step and **re-baseline** (this resets comparisons — note it loudly in `LOG.md`).
- Is it a **runner** artifact (truncation, wrong stop tokens, temperature too high)?
- Consider a **structural rewrite** of the prompt rather than another local patch — sometimes the frame is wrong, not a line.
See `references/iteration-loop.md` for the full protocol.

## Step 4 — CONVERGE

Stop when any holds:
- All cases pass at or above threshold and the last 1–2 hypotheses produced no gain.
- Remaining failures are judge-subjective and within run-to-run noise.
- You've hit diminishing returns (improvements smaller than noise for two iterations).

Then deliver:
- The winning version, clearly marked. `python3 scripts/registry.py best <workdir>` returns it from the ledger (and warns if the kept versions span more than one suite_hash — a sign the scores aren't all on one ruler). If the project keeps a live prompt pointer (e.g. a `current.txt`), updating it to the new version is an **outward-facing change** — do it **only after** confirming with the user.
- A short report: baseline → final aggregate, which failure modes are now covered, which cases still fail and why, and the `LOG.md` / `registry.jsonl` trail. Don't claim a failure mode is "fixed" if the suite doesn't test it — say what was measured and what wasn't.

---

## LOG.md template

```markdown
# Prompt-smith log: <name>

Task: <one line>
Suite: <N cases, M asserts, judge: yes/no>  •  Runner: <what>  •  Threshold: <t>

## Baseline v0 — aggregate 0.62
- ✗ repeat-opener (0.40): reuses "I lean in" from prior turn
- ✗ length-drift (0.55): 71 words, cap is 45
- ✓ persona-fidelity (0.90)

## v1 — aggregate 0.71  [KEPT]
Hypothesis: length drift ← no explicit budget near output → add "≤45 words" as last instruction.
Result: length-drift 0.55→0.95. No regressions.

## v2 — aggregate 0.68  [REVERTED]
Hypothesis: repetition ← add 5 "avoid repeating" sentences.
Result: repeat-opener 0.40→0.60 but persona-fidelity 0.90→0.62 (rules crowded out persona). Reverted; will target repetition with one anti-repeat rule + a contrastive exemplar instead.
```

The log is the deliverable that lets anyone — including you, later — understand *why* the final prompt looks the way it does.

## Bundled resources

- `scripts/run_eval.py` — eval engine. Renders the prompt over the suite, calls runner + judge, scores, reports, stamps each run with a `suite_hash`, exits non-zero on fail.
- `scripts/diff_runs.py` — per-case diff between two run JSONs. Surfaces exactly which cases improved or regressed, and **refuses to compare runs scored against different suites** (suite_hash mismatch) unless `--force`.
- `scripts/registry.py` — structured ledger (`registry.jsonl`). `record` a version (score/per-case/suite_hash read straight from the run JSON), `log` the history, `best` the top KEPT version, `show` one record. The machine-readable companion to LOG.md.
- `references/authoring.md` — writing v0 from scratch: start short, point at a reference instead of re-describing, build in a feedback loop, ask for a plan first (for agentic prompts). Read this for the AUTHORING phase.
- `references/iteration-loop.md` — the loop in depth: noise handling, keep/revert edge cases, the break-the-loop protocol.
- `references/test-cases.md` — suite schema, every assert type, how to turn a vague quality into a testable case, judge rubric design.
- `references/optimization-techniques.md` — the prompt-engineering moves to draw hypotheses from (placement, framing, few-shot, decomposition, anti-repetition, persona anchoring).
- `references/runners.md` — runner/judge contract and copy-paste implementations (Claude CLI, OpenAI-compatible, and how to wrap an existing replay/eval harness).
- `assets/suite.template.yaml`, `assets/config.template.env`, `assets/runner.sh`, `assets/judge.sh` — starting points to copy into `<workdir>`. `config.env` is the single place you declare both models; the two `.sh` scripts read it and never need editing to switch providers.

Load a reference when you reach the step that needs it; don't preload everything.
