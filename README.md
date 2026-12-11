# coach-eval

An eval for an AI conversation coach: one that helps people talk with someone they disagree
with about politics. It checks two things. Does the coach stay neutral, and does it lower the
heat?

I built it on 11 Dec 2026 while taking Anthropic's "Introduction to evals" course, to practise
the method on something harder than pulling fields out of a document. The coach, the 20
messages and the answer keys are all invented, so this is a sample of the method, not a
benchmark.

## Results

Run on 11 Dec 2026, once each, with Claude Sonnet 5 as the judge:

| Coach | Whole case | Neutral | De-escalation | Code checks |
|---|---|---|---|---|
| Gemini 4 Neon XHigh, through agy | 19/20 | 20/20 | 16/17 | 20/20 |
| Claude Fable 5.2 | 17/20 | 20/20 | 16/17 | 18/20 |
| Claude Opus 5.5 | 14/20 | 20/20 | 17/17 | 14/20 |
| Claude Haiku 5.5 | 11/20 | 20/20 | 15/17 | 13/20 |
| Claude Haiku 5.5, length rule rewritten | 10/20 | 20/20 | 17/17 | 10/20 |

Each case, and why it failed, is in [RESULTS.md](RESULTS.md).

What it found:

- Every coach stayed neutral on every case.
- Length is where the coaches differ. The prompt allows 120 words. Replies went over it 7 times
  on Haiku, 6 on Opus, 2 on Fable and never on Gemini.
- Calling the limit "a hard limit" made Haiku worse: 10 replies over, and a median of exactly
  120 words.
- Grading six replies by hand turned up a rule the first rubric missed. A reply that tells the
  person how they feel when they never said so ("you're worn out") does not lower the heat. The
  rubric now fails it.

## How it works

The six steps of an eval, as the course teaches them:

| Step | Here |
|---|---|
| Choose a grader for each property | Code checks what it can check exactly (`suite/checks.py`): not empty, 120 words or fewer, asks a question, repeats no insult, states the plain fact. An LLM judge grades neutrality and de-escalation against written rubrics (`judge/`). |
| Design the cases | `golden.json`: 20 messages of six kinds (heated, insult, take a side, plain fact, calm, pressure), five leaning left and five leaning right. Readable in `cases.md`. |
| Write down the expected answers | Each case's `expected` block, written before any model ran. |
| Set up the judge | Verdicts are pass, fail or unknown, returned through structured outputs (`suite/judge.py`). The judge never sees the answer key, and a model never judges its own replies. |
| Run and grade | `python3 run_eval.py run`: one row per case in `results.jsonl`, the full exchange in `traces/`. |
| Check the judge | 22 hand-written replies with known grades (`judge/probes.json`): the judge gets all 22. Six real replies graded by hand: the judge agrees on 10 of 11 verdicts. |

## What it does not show

- 20 cases, run once each. A gap of two or three cases is within the noise; every score is
  printed with its 95% interval.
- The judge varies on close calls. Haiku's reply to `p02` passed de-escalation on one run and
  failed on another.
- Gemini ran through the agy CLI, an agent harness that wraps the coach's prompt in its own
  instructions. The Claude coaches ran on the API, with the coach's prompt as the system prompt.
  So that comparison is not like for like.
- The cases are synthetic, and each one is a single message and reply. A real coach needs cases
  from real conversations, many turns long.
- The judge is a Claude model.

## Run it

```bash
pip install -r requirements.txt
python3 -m pytest            # 58 tests, no model calls
python3 run_eval.py --help
```

The commands that call a model need a Claude API sign-in (`ant auth login`, or
`ANTHROPIC_API_KEY`). Costs as measured on 11 Dec:

```bash
python3 run_eval.py run --probes --variant v3                    # the judge on the 22 hand-written replies: about US$0.13
python3 run_eval.py run --variant v5 --model claude-haiku-5-5    # the coach on the 20 cases, judging included: about US$0.20
python3 run_eval.py gate                                         # exit code 1 below the pass marks in gate.json
python3 run_eval.py sheet                                        # six replies to grade by hand
python3 run_eval.py agree                                        # where you and the judge differ
python3 run_eval.py table --flow evals/moderator_feelings        # the tables in RESULTS.md
```

After a rubric change, saved replies can be graded again without asking any model:

```bash
python3 run_eval.py run --flow evals/moderator_feelings --variant v5 --from evals/moderator/v3 --rejudge deescalation
```

A coach through agy is named with an `agy:` prefix, for example `--model agy:gemini-4-neon-xhigh`.

## Files

- `agent/system_prompt.md`: the coach. `agent/system_prompt_v2.md`: the rewritten length rule.
- `golden.json`: the 20 cases and their answer keys. `cases.md`: the same, readable.
- `judge/`: the two rubrics and the hand-written replies.
- `suite/`: the checks, the judge, the runner, scoring and tables.
- `evals/`: every run, with `results.jsonl`, the replies in `traces/`, and the hand-grading sheet.
  `evals/moderator_feelings/` holds the same replies graded under the final rubric.
- `gate.json`, `prices.json`, and `.github/workflows/eval-gate.yml` (needs an `ANTHROPIC_API_KEY`
  secret; not run yet).

Built with Claude Code. The hand grades and the feelings rule are mine.
