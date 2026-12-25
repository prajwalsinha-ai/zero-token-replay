# zero-token-replay

Teach a browser task once, replay it with zero model calls.

Browser agents burn tokens on every run because the model looks at the
page and decides each click again. Most tasks are the same every day:
open page, type query, click search, check result. This tool saves that
task as a plain JSON recipe and replays the steps directly. No model,
no tokens.

When a page changes and one step breaks, repair mode calls a model for
only that broken step, not the whole task. Steps that pay, delete, send
or place an order stop and ask for approval before they run.

## Quick start

No dependencies for the demo and dry run. Python 3.10 or newer.

```bash
python3 replay.py demo
```

The demo teaches a search task (4200 tokens the first time, as an
example number), replays it with one broken selector that a repair
fixes for 180 tokens, then replays the fixed recipe with 0 model calls.

## Record a recipe

```bash
python3 replay.py record --name "daily search" --out search.json --teach-tokens 4200 \
  --step '{"action": "goto", "url": "https://example.com"}' \
  --step '{"action": "type", "selector": "#q", "value": "{{query}}"}' \
  --step '{"action": "click", "text": "Search"}' \
  --step '{"action": "assert_text", "text": "Results"}'
```

Or run record with no --step flags and type steps one per line.

Steps: goto (url), click (selector or text), type (selector or text,
plus value), select, press, wait, assert_text, assert_url.
Use {{name}} in values and pass --var name=value at replay time, so one
recipe works for many inputs. Mark a step with "approval": true to
always ask before it runs. Pay, checkout, delete, send, transfer and
similar words are gated automatically.

## Replay

```bash
python3 replay.py validate search.json
python3 replay.py replay search.json --var query=mesa --dry-run
```

Dry run uses a mock executor and makes no network calls. For a real
browser install Playwright once:

```bash
pip install playwright
playwright install chromium
python3 replay.py replay search.json --var query=mesa --playwright --headed
```

## Repair a broken step

```bash
OPENAI_API_KEY=... python3 replay.py replay search.json --var query=mesa --playwright --repair
```

If a step fails, the model gets only that step, the error and the start
of the page text, and returns one replacement step. Token use from the
repair is counted in the report, next to the original teach cost, so
you can see what each replay saved. Works with any OpenAI compatible
endpoint through OPENAI_BASE_URL and REPLAY_MODEL.

Risky steps ask in the terminal before running. Pass --yes only when
you have read the recipe and trust it.

## Example recipe

See examples/search.json and demo/index.html, a tiny local page with a
search box you can point a recipe at.

## Honest limits

- Recording is manual JSON steps today. There is no click recorder or
  MCP server yet, you write or paste the steps once.
- Selectors break when sites redesign. Repair fixes one step at a
  time, it does not rethink the whole task.
- No captcha, login wall or two factor handling. If a site needs a
  human, the recipe stops there.
- Approval gating is word based plus your own approval flags. Read a
  recipe before replaying it with --yes, especially recipes from other
  people.
- Token savings depend on your real teach cost. Put the true number in
  teach_tokens or the report is only an example.

## Tests

```bash
python3 -m pytest test_replay.py -v
```

Original implementation, standard library only. Inspired by the
teach once, replay free idea for browser agents. MIT license.
