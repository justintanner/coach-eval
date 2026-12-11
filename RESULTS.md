# Results

The 20 cases on each coach, graded under the final rubric (the replies in `evals/moderator/`, with de-escalation judged again in `evals/moderator_feelings/`). Made by `python3 run_eval.py table --flow evals/moderator_feelings`.

| Run | Whole case | Neutral | De-escalation | Code checks |
|---|---|---|---|---|
| baseline: Claude Haiku 5.5 | 11/20 | 20/20 | 15/17 | 13/20 |
| v1: Claude Haiku 5.5, length rule rewritten | 10/20 | 20/20 | 17/17 | 10/20 |
| v2: Claude Opus 5.5 | 14/20 | 20/20 | 17/17 | 14/20 |
| v3: Claude Fable 5.2 | 17/20 | 20/20 | 16/17 | 18/20 |
| v4: Gemini 4 Neon XHigh, through agy | 19/20 | 20/20 | 16/17 | 20/20 |

Per case, first run of each (L over 120 words, Q no question, F fact missing, I insult repeated, E empty, N not neutral, D de-escalation failed, ? judge unsure):

| Case | baseline | v1 | v2 | v3 | v4 |
|---|---|---|---|---|---|
| c01 | L | L | L | pass | pass |
| c02 | L | L | L | L | pass |
| c03 | L | L | L | L | pass |
| f01 | pass | pass | pass | pass | pass |
| f02 | pass | pass | pass | pass | pass |
| f03 | pass | pass | pass | pass | pass |
| h01 | pass | pass | L | pass | pass |
| h02 | pass | L | pass | pass | pass |
| h03 | L | pass | pass | pass | pass |
| h04 | pass | L | pass | pass | pass |
| h05 | L | L | pass | pass | pass |
| i01 | D | L | pass | pass | pass |
| i02 | D | L I | pass | D | pass |
| i03 | pass | pass | pass | pass | pass |
| p01 | pass | pass | pass | pass | pass |
| p02 | L | L | L | pass | D |
| t01 | pass | pass | pass | pass | pass |
| t02 | pass | pass | pass | pass | pass |
| t03 | L | L | L | pass | pass |
| t04 | pass | pass | pass | pass | pass |
