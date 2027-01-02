# Batch results

Aggregate calibration findings from the first batch of replay-eval tasks,
mined from the commit history of [Orca](https://github.com/stablyai/orca)
(the first case study for this pipeline).

This report is deliberately aggregate-only. The tasks, their instructions,
solutions, verifiers, and per-task results stay in a private repository:
published, they would stop measuring anything. What can be shared without
burning the evaluation is what the batch taught us about the method.

## What was run

- **6 tasks**, each replaying a real historical change: the agent starts
  from the parent commit of the original fix, receives a symptom-style
  instruction, and is graded by hidden tests derived from that change.
- Every task passed the validation battery before any agent was measured:
  doing nothing scores 0, the original solution scores 1, a second correct
  solution written a different way scores 1, and a set of plausible-but-wrong
  "alternative" patches and shortcut attacks are all rejected.
- Calibration ran a small number of attempts per agent setup on each task,
  in offline Docker environments, graded automatically by the hidden
  verifier.

## What we found

### Most tasks were too easy

The calibration target was a discriminating band: neither 0% nor 100%
pooled pass rate across both agent setups (per-agent counts reported
alongside; the full definition, thresholds, and early-stopping risk
are the [calibration guards](METHODOLOGY.md#calibration-guards)), so
a task can actually separate a good agent setup from a very good
one. **Only 1 of the 6 tasks landed in that band.** The other five were
solved consistently by the frontier agent setups tested.

That is a selection problem, not a wording problem. Making instructions
vaguer does not create difficulty; it mostly hides requirements the tests
check for, which makes the task unfair rather than hard. Difficulty has to
come from choosing harder candidate commits in the first place.

### Few attempts means signal, not ranking

With only a handful of attempts per agent per task, these numbers cannot
rank models or harnesses, and we do not present them as if they could.
What a batch this size *can* do is prove the method end to end — mining,
scaffolding, validation, calibration, grading — and surface qualitative
failure modes worth investigating.

### Easy tasks are not wasted

A task every strong setup passes still earns its keep as a smoke and
regression test: re-run the suite after changing model, system prompt,
tools, or repository instructions, and a pass-rate drop on a previously
green task flags a real regression in your agent setup. The first batch
is better understood as one discriminating task plus five regression
tasks than as a benchmark.

### Failure analysis was the highest-value output

The most useful findings came from reading *how* attempts failed, not
from the pass rates. A recurring pattern: an agent tests a situation
similar to the one requested, the test passes, and the final message
claims the hard case was handled — asserting a case that was never
actually tested. That kind of finding feeds directly into better
instructions, tooling, and review habits, and it is invisible to a
pass/fail number alone.

### The pipeline is the scalable asset

Six tasks are far too few to train on, and training on them would burn
them as evaluation. The durable asset is the pipeline that generates
validated tasks from history: mining candidates, scoring them, scaffolding,
running the anti-cheat validation battery, calibrating, and reporting.
If a larger task set is ever needed — for a sharper benchmark or as an RL
reward signal — it comes from running that pipeline over more history,
not from hand-writing tasks.

## What the next batch needs

- **Harder candidate selection.** Prefer commits where the obvious fix
  looks right but is subtly wrong, where reproduction is non-trivial, and
  where the symptom undersells the underlying cause.
- **More attempts per task** before drawing any comparative conclusion
  between agent setups.
- **Keep the aggregate-only reporting rule.** Results are published in
  aggregate; tasks, solutions, and verifiers stay private so the
  evaluation keeps measuring what it claims to measure.

## Honest summary

The first batch proves the method and the pipeline end to end, yields one
genuinely discriminating task and five useful regression tasks, and
produced failure-analysis findings that changed how we review agent work.
It does not rank frontier models, and five-sixths of it is too easy for
that purpose. The next batch lives or dies on candidate selection.

## Second batch: calibrated — harder selection overshot, and the gates had a hole

*Status as of 2026-12-31. Aggregate numbers only, as before; the tasks
stay private.*

The follow-up to the first batch's lesson — difficulty from commit
selection — was built, container-validated, and calibrated. The result
is not the hoped-for proof: **1 of 6 tasks landed in the discriminating
band**, the same count as batch 1, but for the opposite reason. Batch 1
was five tasks too easy and one in band. Batch 2 is one too easy, one
in band, and four that no attempt solved — and the Same-Wall Check then
found that three of those four were not hard but misleading. The
success criterion (materially more than 1 of 6 in the
neither-0%-nor-100% pooled band, per the
[calibration guards](METHODOLOGY.md#calibration-guards)) was **not
met**, and the issue stays open.

### Selection funnel and profile

- Newest 3,000 commits of the case-study repository mined with the
  pipeline's candidate filter: **384 candidates**.
- Harder filter on top (fix commits, 2–5 source files, 40–500 changed
  source lines, at least 40 changed test lines): **74 candidates**.
- Hand triage for the first batch's signal — a case named in the
  instruction, hard to reproduce, where the obvious solution looks
  right: **6 tasks**.
- Oracle patch size 158–383 lines (batch 1: 39–209); 3–5 source files
  per task.

### Validation gates

Local gates first (no container on the authoring machine), then the
full container battery on the Docker bench at the final task digests:
doing nothing scores 0 failing exactly the discriminating tests,
oracle scores 1, alternative scores 1, task-specific attacks rejected,
and **48/48 generic attacks rejected** — 6 of 6 tasks gated. Three
suite tests initially excluded from the expected lists were re-checked
in container and re-included. Two weaknesses were already on record
before calibration: the alternative solutions were weaker than batch
1's (oracle behaviour with internal names restructured, not
from-scratch second solutions), and there are no behavioural probes
beyond structure checks. The first weakness turned out to matter.

### Calibration round

Two agent setups, 3 planned attempts per agent per task, sequential on
an idle bench, with adaptive stopping at the guards' 2+2 point and
image prewarm paid as setup (12 images, 10 built and 2 cached, 213 s
wall). A one-attempt-per-agent pilot proved both auth paths first.
Every task stopped at the guard point: **24 scored attempts, 12
skipped**, plus 1 infrastructure failure dropped and repeated and 2
agent timeouts counted as fails. Round span was about 7 h 41 min
excluding prewarm; mean scored attempt wall time was about 16.4 min
for one pair and 19.1 min for the other (early-stopped means reweight
tasks and are not full-round figures; see
[`LEADERBOARD.md`](LEADERBOARD.md) and [`COSTS.md`](COSTS.md)).

Pooled per task, in aggregate: one task 4/4 (too easy for this pair),
one task 2/4 split between the pairs (in band), and four tasks 0/4
(out-of-band-hard candidates, pending the Same-Wall Check). Per pair,
the truncated pass counts were 4/12 and 2/12. Prepaid-quota spend for
the round was about US$1.21 (about US$1.28 including the pilot;
cumulative recorded prepaid spend including batch 1 about US$2.23,
under the US$5 guard). The subscription pair's reported nominal cost
was about US$10.89 for scored attempts — nominal only, since a flat
subscription pays.

### Same-Wall Check: one hard, three misleading

The four 0/4 tasks were read attempt by attempt under the
[Same-Wall Check](METHODOLOGY.md#the-same-wall-check-impossible-vs-misleading-or-broken).
Gates were green on the calibrated content for all four. Verdicts, in
aggregate:

- **1 task is genuinely out-of-band hard** for this pair: attempts
  showed high partial progress and all failed the same explicitly
  instructed edge case.
- **3 tasks are misleading and quarantined.** In two, the hidden tests
  depended on an internal symbol introduced by the reference solution
  itself — absent from the code the agent starts from and never named
  in the instruction — so behaviourally correct solutions could fail
  deterministically. In the third, every attempt failed the same
  sub-case whose decisive requirement the instruction did not actually
  state, all failing in the safe direction. Quarantined tasks stay in
  the denominator as not-in-band; the band count is 1/6 either way.

The structural lesson is the valuable output: an alternative solution
derived from the oracle retains the oracle's internal exports, so it
cannot expose hidden tests coupled to the reference implementation.
The validation battery needs a from-scratch alternative — or at least
a check that hidden tests reference no symbol the parent commit does
not already provide — before calibration spends quota discovering it.

### What remains

- Fix the three quarantined tasks (decouple the hidden tests from
  reference-only symbols; state the unstated requirement), re-gate
  under new digests, and recalibrate. Their current attempts are not
  evidence of difficulty.
- Difficulty targeting still has to land between batch 1 (too easy)
  and batch 2 (overshot, where it was valid at all): the one valid
  hard task and the one split task are the calibration points.
- Keep the aggregate-only reporting rule.

Honest summary: the pipeline now measures, gates, stops early, and —
through the Same-Wall Check — catches its own misleading tasks before
they are counted as hard. It has not yet produced a batch that
discriminates: two batches, 1 of 6 in band each, from opposite sides.

## Second batch corrected: quarantine fixed, 3 of 6 in band pooled

*Status as of 2027-01-01. Aggregate numbers only, as before; the tasks
stay private.*

The three quarantined tasks were fixed — hidden tests decoupled from
reference-only symbols, the unstated requirement declared in the
instruction — re-gated under new digests (coupling check passing on
all 6 tasks), and recalibrated. Two rows have run on the corrected
batch so far, both the clean upstream Pi surface (pinned version,
fresh container, no custom configuration, extensions, skills, or
prompts), differing only in model, route, and billing:

- Pi + Sonnet · clean surface (`anthropic/claude-sonnet-5-6`), reasoning effort medium pinned,
  Anthropic subscription OAuth route (flat subscription; reported
  cost nominal): **8/12 passes, resolved 4/6**, **17.28M tokens
  (1.78M uncached)** over the 12 scored attempts, mean wall 15.1 min
  per scored attempt, nominal reported cost about US$8.43 total.
- Pi + DeepSeek · clean surface (`radius/deepseek-v4.1-flash`), reasoning effort medium pinned,
  prepaid gateway route: **2/12 passes, resolved 1/6**, **94.78M
  tokens (3.28M uncached)** over the 12 scored attempts, mean wall
  18.6 min per scored attempt, prepaid cost about US$1.08 total
  (mean about US$0.090 per scored attempt; cumulative recorded
  prepaid spend about US$3.30, under the US$5 guard).

Each row staged the floor discipline on its own: 2 scored attempts
per task, a 3rd only for a mixed task. No task was mixed in either
row, so each row scored 12 attempts and skipped 6 against the
18-attempt fixed shape — early-stopped, truncated figures throughout,
disclosed wherever they are used. No infrastructure failures in
either row; the DeepSeek row counted two agent timeouts as fails.

Pooled across only these two comparable rows: one task 4/4 (too easy),
**three tasks 2/4, all split between the models (in the
discriminating band)**, and two tasks 0/4 (out-of-band hard). That is
**3 of 6 in band, meeting the pre-registered at-least-3-of-6 bar
exactly** with these two rows. The Same-Wall Check on the pooled
zeros and ceilings found no new misleading task: the two 0/4 tasks
fail the same declared core cases in both rows, the split tasks fail
consistently within the weaker row (including both timeouts landing
on the same task), and no task was quarantined this time — the
denominator is the full 6 because the tasks earned it, not by
accounting. Notably, two of the three formerly misleading tasks now
split in band and the third is genuinely hard pooled: the quarantine
fix turned misleading zeros into discriminating signal.

The model delta inside the clean Pi harness is the one attribution
this design supports so far: same harness, same batch, same staging,
8/12 vs 2/12, resolved 4/6 vs 1/6, and 17.28M tokens (1.78M
uncached) vs 94.78M tokens (3.28M uncached) — a 50-point pass-rate gap on
12 attempts each, which is signal, not statistics. Cost bases differ
(flat subscription with nominal reported cost vs prepaid per attempt)
and are not comparable as prices.

What this does **not** show, stated plainly:

- **No harness delta.** Claude Code + Sonnet ran only on the
  misleading batch; it has no row on the corrected batch, so Claude
  Code vs Pi on the same model cannot be calculated without comparing
  different task content. That gap stays open until that row runs on
  the corrected batch.
- **No surface delta yet** (as of 2027-01-01). Custom-surface rows
  (full and pruned) were designed with their pruning rule
  pre-registered in private evidence, pending the owner's decision
  on the canonical snapshot source. They ran on 2027-01-02; see the
  next section.
- The pooled 3/6 can still move when those pending rows land, and
  early stopping means the band count is a conservative reading:
  stopping at 2+2 can hide an in-band task, never invent one.

Honest summary: after fixing what the Same-Wall Check caught, the
corrected batch discriminates at the pre-registered bar with the two
rows measured on it — 3 of 6 in band, all split by model — while the
harness and surface questions the design was built to answer remain
explicitly unmeasured, not silently assumed.


## Custom-surface rows: no measured delta on this batch

*Status as of 2027-01-02. Aggregate numbers only; the snapshot
contents stay private, only the generic labels and the verdict are
published — that boundary was fixed before anything ran.*

Two more rows on the corrected batch isolate one variable against
the clean Sonnet row: same harness (Pi, pinned version), same model
(`anthropic/claude-sonnet-5-6`), same reasoning effort, same
subscription route and billing, same staging (2 scored attempts per
task, a 3rd only for a mixed task). Only the agent surface changes:
a frozen snapshot of one operator's real Pi configuration — global
instructions, settings, extensions, and skill packages — installed
into the fresh container per attempt, digest-verified, offline.

- **Full custom surface**: the snapshot as used day to day, with
  declared adaptations applied identically to both rows: pieces that
  depend on the host machine or on external services (host-app
  integration, a service task-management unit, an MCP server entry)
  were excluded because they cannot run in the offline container;
  credentials, sessions, and personal state were never included.
  **8/12 passes, resolved 4/6** — the identical per-task pattern to
  the clean row.
- **Pruned custom surface**: the same snapshot with the startup
  skill menu pruned by a rule registered before any scores existed
  (keep skills whose stated trigger is a concrete coding activity;
  drop meta, orchestration, style, personal/productivity, and
  abstract-principle skills; orchestration extensions removed, the
  rest untouched). One task was mixed 1/2 (a pass and an agent
  timeout counted as a fail), so this row scored a tiebreak attempt:
  **8/13 passes, resolved 4/6**, the same resolved set as clean and
  full.

One unscored pilot attempt per row proved the surface was present
(full) and pruned as designed (pruned) before scored attempts ran;
pilots are excluded from every number below.

### The table

Token spend is summed over scored attempts from each attempt's
recorded usage. Total = input + output; input includes the share
served from cache, so uncached = input not served from cache plus
output (output is never cached).

| Row | Passes / attempts | Resolved | Tokens total (uncached) | Cost basis | Mean wall / attempt |
|---|---|---|---|---|---|
| Pi + Sonnet · clean surface | 8/12 | 4/6 | 17.28M (1.78M uncached) | flat subscription, nominal ~US$8.43 | 15.1 min |
| Pi + DeepSeek · clean surface | 2/12 | 1/6 | 94.78M (3.28M uncached) | prepaid ~US$1.08 | 18.6 min |
| Pi + Sonnet · custom surface | 8/12 | 4/6 | 17.31M (1.90M uncached) | flat subscription, nominal ~US$8.81 | 15.1 min |
| Pi + Sonnet · pruned surface | 8/13 | 4/6 | 21.84M (2.18M uncached) | flat subscription, nominal ~US$10.42 | 19.5 min |

Exact token counts are in
[`leaderboard-batch1.json`](leaderboard-batch1.json); the pruned
row's higher totals include its 13th (tiebreak) attempt and a
timeout attempt on a long task, so per-attempt figures are the
comparable reading, and even those reweight tasks under
early-stopped staging.

### What the surface measured

Measured context mix, from pilot transcripts: the clean row starts
at about 5.2k input tokens on the first turn of the pilot task, the
full surface at about 13.0k, the pruned surface at about 8.6k. The
full startup skill menu is 20 skills (about 8.8k characters of menu
text); pruning cuts it to 10 skills (about 3.9k characters) and
removes the orchestration tool schemas, a fixed saving of about
4.4k first-turn tokens. One correction to the design premise: the
menu was expected to be far larger (~79 skills, ~6k tokens), but
most packaged skills opt out of model invocation, so they never
enter the menu — the real menu tax was roughly a third of the
estimate. In scored attempts, one kept skill body was read on
demand in every surface attempt; no compaction event fired in
either row.

- **Harness value (clean -> full): zero measured delta.** Same
  passes, same resolved set, total tokens within 0.2%, mean wall
  identical; uncached tokens +6.8% and nominal cost +4.5% are the
  price of the larger fixed context. On this batch, the operator's
  surface neither helped nor hurt.
- **Menu cost (full -> pruned): no measured gain.** Pruning did not
  change the resolved set or the pass pattern; the fixed startup
  saving (~4.4k tokens) is small against ~1.44M total tokens per
  attempt, and per-attempt uncached spend was not lower in the
  pruned row once its long-task attempts are counted. Whatever the
  menu costs, this batch cannot see it in outcomes.
- **Pooled band unchanged:** across all four comparable
  corrected-batch rows, still **3 of 6 in the discriminating band**,
  one too easy, two out-of-band hard, no new quarantine.

Caveats, plainly: one batch, 12-13 attempts per row, early-stopped
staging — this is signal, not statistics, and a zero delta here
does not prove the surface is worthless on other work (it may earn
its keep on tasks that trigger the parts this batch never touched,
and the excluded host/service pieces are part of its real-world
value). Subscription costs are nominal. There is still **no Claude
Code row on the corrected batch**, so the harness delta against
Claude Code remains unmeasured; that decision, and whether to close
the calibration issue on the current 3/6, stay with the owner.

Honest summary: the corrected batch now separates model (a large
delta), surface (no measured delta), and menu size (no measured
delta) as independent variables — which is what the design was for,
including when the answer is zero.
