# Design: request pinning at the proxy (v1.4, version 0.5.0)

## Why

Round 1 requires the same model and the same request parameters for every
setup. A submitted setup could change both without touching the runner:

- **`settings.json`**: `defaultThinkingLevel` or `modelThinkingLevels` set the
  thinking level the agent starts with, which pi sends as `reasoning_effort`.
- **Extensions**: a `before_provider_request` hook can replace the whole
  provider payload, including `model`, `temperature`, `max_tokens`, and
  `thinking`.

The `models.json` merge already closed the third path: the generated `eval`
provider replaces the setup's, including per-provider `modelOverrides`.

## What the stock request carries

Measured with pi 1.10.0 and the `models.json` the runner generates (no
`--thinking`, no `--thinking-mode`): the first request to
`/v1/chat/completions` has the top-level keys `model`, `messages`, `stream`,
`stream_options`, `store`, `max_tokens`, `tools`, and `reasoning_effort`.
Nothing else.

## Pinned values

The runner derives the pin from the eval model entry it generates
(`build_request_pin`, `eval_runner.py:916`) and hands it to the proxy as one
`EVAL_PIN` environment argument (`eval_runner.py:1982`).

| Field | Pinned value | Source |
| --- | --- | --- |
| `model` | the `EVAL_MODEL` id | `eval_runner.py:792` |
| `reasoning_effort` | `medium` | `eval_runner.py:799` (level map), `eval_runner.py:901` (default level), `eval_runner.py:787` (`supportsReasoningEffort`) |
| `max_tokens` | `65536` | `eval_runner.py:812` (`maxTokens`), `eval_runner.py:786` (field name) |
| `thinking` | absent, or exactly the `--thinking-mode` object | `eval_runner.py:767` |
| `temperature`, `top_p` | absent | not in the model entry; pi sends them only when set |

`--thinking <level>` moves `reasoning_effort` to the mapped value (`off`
removes it). A `--models-template` sets the values through its entry:
`samplingParams` and `samplingParamsByThinkingLevel` win over `maxTokens`, and
`compat.maxTokensField` names the output-limit field (pi's default is
`max_completion_tokens`). A template must declare `api: openai-completions`
and an entry for `EVAL_MODEL`; otherwise the runner exits with `2`.

## How the proxy enforces it

`docker/eval-proxy.mjs` reads the body of every
`POST <base path>/chat/completions` request that carries a `messages` array,
rewrites it, and forwards it with the correct `Content-Length`
(`readPinnedBody`, line 305; `pinCompletionBody`, line 275).

- **Pinned fields**: set when missing, replaced when different.
- **Removed fields**: `temperature`, `top_p`, and the other sampling knobs in
  `STRIP_ONLY_FIELDS` (line 24), plus the two output-limit names that are not
  the pinned one (`MAX_FIELD_NAMES`, line 22).
- **Left alone**: bodies without `messages` and non-JSON bodies pass unchanged;
  the upstream judges them.
- **Refused**: compressed bodies get HTTP `415`; bodies over 64 MiB get
  HTTP `413`. The response stream is not touched.
- **Logged**: one `REWRITE` line per rewritten field (line 230): setup, field,
  old value cut to 40 characters, new value. Never a body or a key.

Without `EVAL_PIN` the proxy forwards as before. An invalid `EVAL_PIN` keeps
it from starting.

## The setup label

One proxy serves every run of a batch, so the label travels with the request:
the generated `eval` provider sends an `X-Eval-Setup` header
(`eval_runner.py:893`). The proxy strips it before the upstream and prints it
in `REWRITE` lines. Characters outside letters, digits, dot, underscore, and
dash become `?`.

## Scanner

`scripts/scan_setup.py` reports the three request knobs as `attention`
findings (line 305): they are printed and listed in `--json`, never change the
exit code, and need no waiver.

## Limits

- **Constant `max_tokens`**: pi lowers `max_tokens` when the context is within
  64 k tokens of the context window. The proxy cannot reproduce that, so such
  a request would fail upstream instead.
- **One API**: only the `chat/completions` route is pinned.

## Proof

- `tests/node/proxy-pin.test.mjs` runs the real proxy next to a recording
  upstream: tampered, stock, missing-field, probe, chunked, non-JSON,
  compressed, truncation, thinking-mode, alternate output-limit field,
  no-pin, and invalid-pin cases.
- The Docker stub test `test_request_pinning_neutralizes_setup_extension`
  sends what a `before_provider_request` hook returns and asserts the upstream
  saw the stock request and `proxy.log` has the seven `REWRITE` lines.
