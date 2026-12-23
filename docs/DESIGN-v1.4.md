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
(`build_request_pin`, `eval_runner.py:929`) and hands it to the proxy as one
`EVAL_PIN` environment argument (`eval_runner.py:2000`).

| Field | Pinned value | Source |
| --- | --- | --- |
| `model` | the `EVAL_MODEL` id | `eval_runner.py:803` |
| `reasoning_effort` | `medium` | `eval_runner.py:810` (level map), `eval_runner.py:912` (default level), `eval_runner.py:798` (`supportsReasoningEffort`) |
| `max_tokens` | `65536` | `eval_runner.py:823` (`maxTokens`), `eval_runner.py:797` (field name) |
| `thinking` | absent, or exactly the `--thinking-mode` object | `eval_runner.py:778` |
| `temperature`, `top_p` | absent | not in the model entry; pi sends them only when set |

`--thinking <level>` moves `reasoning_effort` to the mapped value (`off`
removes it). A `--models-template` sets the values through its entry:
`thinking`, `temperature`, and `top_p` in `samplingParams` win over the
absent default, and `compat.maxTokensField` names the output-limit field (`max_tokens`
or `max_completion_tokens`; pi's default is the latter). A template must declare
`api: openai-completions` and an entry for `EVAL_MODEL`; otherwise the runner
exits with `2`.

## How the proxy enforces it

`docker/eval-proxy.mjs` reads the body of every
`POST <base path>/chat/completions` request, rewrites it, and forwards the
re-serialised JSON with the correct `Content-Length` (`readPinnedBody`, line
332; `pinCompletionBody`, line 295).

- **Fail closed**: only a JSON object with a `messages` array is a completion
  request. Anything else gets HTTP `400` and one `REJECTED` line (route and
  reason, never the body).
- **Pinned fields**: set when missing, replaced when different.
- **Allow-list**: after the pinned fields, every top-level key outside
  `STOCK_BODY_KEYS` (line 24) plus the pinned optional fields and the output-limit
  field is removed and logged. A knob that is missing from a deny-list cannot
  slip through.
- **Re-serialised**: the upstream always gets `JSON.stringify` of the checked
  object, never the original bytes, so duplicate JSON keys cannot carry a second
  value.
- **Closed routes**: `/responses` and `/messages` get HTTP `403` and one
  `REFUSED` line while a pin is active, because only chat completions are
  pinned.
- **Refused**: compressed bodies get HTTP `415`; bodies over 64 MiB get
  HTTP `413`. The response stream is not touched.
- **Logged**: one `REWRITE` line per rewritten field (line 245): setup, field,
  old value cut to 40 characters, new value. Never a body or a key.

Without `EVAL_PIN` the proxy forwards as before and keeps every route open. An
invalid `EVAL_PIN`, including an output-limit field other than `max_tokens` or
`max_completion_tokens`, keeps it from starting; the runner refuses the same
value in a template (`eval_runner.py`, `build_request_pin`).

## The stock key set across turns

pi 1.10.0 is pinned in the image (`Dockerfile`, `ARG PI_VERSION=1.10.0`), so
the stock key set is fixed. A local run of that pi through the pinned proxy
sent eight top-level keys in turn 1 (`system`, `user`) and in turn 2, after a
bash tool call (`system`, `user`, `assistant`, `tool`): `model`, `messages`,
`stream`, `stream_options`, `store`, `max_tokens`, `tools`, `reasoning_effort`.
The proxy wrote no `REWRITE` line for either turn. The official run adds the
remaining proof: `proxy.log` of `stock-pi` must hold zero `REWRITE`, `REJECTED`,
and `REFUSED` lines across all turns, the compaction turn included. Lines that
answer requests the agent itself sends (a body without `messages`, a closed or
unknown route) are the proxy failing closed and do not count (D36; the official
run 51386392995 is accepted under this reading).

## The setup label

One proxy serves every run of a batch, so the label travels with the request:
the generated `eval` provider sends an `X-Eval-Setup` header
(`eval_runner.py:904`). The header is client-controlled, so the proxy redacts
the raw value first, then replaces unsafe characters and cuts it to 60
characters. It is stripped before the upstream and printed in log lines as
untrusted information; the runner executes one container at a time, so its own
run times attribute a line to a run.

## Scanner

`scripts/scan_setup.py` reports the three request knobs as `attention`
findings (line 305): they are printed and listed in `--json`, never change the
exit code, and need no waiver.

## Limits

- **Constant `max_tokens`**: pi lowers `max_tokens` when the context is within
  64 k tokens of the context window. The proxy cannot reproduce that, so such
  a request would fail upstream instead.
- **One API**: only the `chat/completions` route is open while a pin is active.

## Error detail

A provider message that reports an over-long prompt gives
`error_detail=context_length` (`classify_error_detail`, `eval_runner.py:1642`),
so a row says why a run failed instead of carrying an empty detail.

## Proof

- `tests/node/proxy-pin.test.mjs` runs the real proxy next to a recording
  upstream: tampered, stock, missing-field, every removed key, the `400`,
  `403`, `413`, and `415` refusals, duplicate keys, chunked bodies, truncation
  and redaction, the label cut, thinking-mode, a pinned temperature, the
  alternate output-limit field, no-pin, and invalid-pin cases.
- The Docker stub test `test_request_pinning_neutralizes_setup_extension`
  sends what a `before_provider_request` hook returns and asserts the upstream
  saw the stock request and `proxy.log` has the seven `REWRITE` lines.
