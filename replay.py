#!/usr/bin/env python3
"""Teach a browser task once, replay it with zero model calls.

A recipe is plain JSON steps: goto, click, type, wait, assert.
Replay runs the steps directly. A model is only called when a step
breaks and repair is turned on, and then only for that one step.
Steps that pay, delete, send or similar need approval first.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
from dataclasses import dataclass, field

ACTIONS = {"goto", "click", "type", "wait", "assert_text", "assert_url", "press", "select"}
RISKY_WORDS = ("pay", "checkout", "delete", "remove", "send", "transfer", "buy now",
               "place order", "confirm payment", "submit payment", "erase", "destroy")


class RecipeError(ValueError):
    pass


class ApprovalNeeded(RuntimeError):
    pass


@dataclass
class Step:
    action: str
    selector: str = ""
    text: str = ""
    value: str = ""
    url: str = ""
    label: str = ""
    approval: bool = False
    timeout_ms: int = 5000

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or data.get("action") not in ACTIONS:
            raise RecipeError(f"bad step, action must be one of {sorted(ACTIONS)}: {data!r}")
        step = cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        if step.action == "goto" and not step.url:
            raise RecipeError("goto step needs url")
        if step.action in ("click", "type", "select") and not (step.selector or step.text):
            raise RecipeError(f"{step.action} step needs selector or text")
        if step.action == "type" and step.value == "":
            raise RecipeError("type step needs value, use {{var}} for runtime values")
        if step.action in ("assert_text",) and not step.text:
            raise RecipeError("assert_text step needs text")
        return step

    def to_dict(self):
        return {k: v for k, v in self.__dict__.items() if v not in ("", False, 5000)}

    def needs_approval(self):
        if self.approval:
            return True
        hay = f"{self.selector} {self.text} {self.label}".lower()
        return any(word in hay for word in RISKY_WORDS)

    def describe(self):
        target = self.url or self.selector or self.text or self.value
        return f"{self.action} {target}".strip()


@dataclass
class Recipe:
    name: str
    steps: list
    teach_tokens: int = 0
    variables: list = field(default_factory=list)

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or not data.get("name") or not data.get("steps"):
            raise RecipeError("recipe needs name and steps")
        return cls(name=data["name"],
                   steps=[Step.from_dict(s) for s in data["steps"]],
                   teach_tokens=int(data.get("teach_tokens", 0)),
                   variables=list(data.get("variables", [])))

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as f:
            return cls.from_dict(json.load(f))

    def save(self, path):
        data = {"name": self.name, "teach_tokens": self.teach_tokens,
                "variables": self.variables,
                "steps": [s.to_dict() for s in self.steps]}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")


def fill_variables(step, variables):
    """Replace {{name}} in value, text and url. Missing variable is an error."""
    data = step.to_dict()
    data.setdefault("action", step.action)
    for key in ("value", "text", "url", "selector"):
        if key in data:
            def sub(match):
                name = match.group(1).strip()
                if name not in variables:
                    raise RecipeError(f"missing variable {name}, pass --var {name}=...")
                return str(variables[name])
            data[key] = re.sub(r"\{\{(.+?)\}\}", sub, str(data[key]))
    merged = {**step.__dict__, **data}
    return Step(**merged)


class MockExecutor:
    """Dry run executor. Simulates a page from a text blob, records actions."""

    def __init__(self, page_text="", page_url="about:blank", fail_selectors=()):
        self.page_text = page_text
        self.page_url = page_url
        self.fail_selectors = set(fail_selectors)
        self.actions = []

    def snapshot(self):
        return self.page_text[:2000]

    def run(self, step):
        if step.selector in self.fail_selectors:
            raise RuntimeError(f"selector not found: {step.selector}")
        self.actions.append(step.describe())
        if step.action == "goto":
            self.page_url = step.url
        elif step.action == "assert_text" and step.text not in self.page_text:
            raise RuntimeError(f"text not on page: {step.text}")
        elif step.action == "assert_url" and step.text not in self.page_url:
            raise RuntimeError(f"url {self.page_url} does not contain {step.text}")
        return "ok"


class PlaywrightExecutor:
    """Real browser executor. Playwright is optional and imported lazily."""

    def __init__(self, headless=True):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RecipeError(
                "playwright not installed. pip install playwright, then "
                "playwright install chromium. Or use --dry-run.") from exc
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch(headless=headless)
        self.page = self.browser.new_page()

    def snapshot(self):
        try:
            return self.page.inner_text("body")[:2000]
        except Exception:
            return ""

    def _locator(self, step):
        if step.selector:
            return self.page.locator(step.selector).first
        return self.page.get_by_text(step.text, exact=False).first

    def run(self, step):
        timeout = step.timeout_ms
        if step.action == "goto":
            self.page.goto(step.url, timeout=timeout)
        elif step.action == "click":
            self._locator(step).click(timeout=timeout)
        elif step.action == "type":
            self._locator(step).fill(step.value, timeout=timeout)
        elif step.action == "select":
            self._locator(step).select_option(step.value, timeout=timeout)
        elif step.action == "press":
            self.page.keyboard.press(step.value or "Enter")
        elif step.action == "wait":
            if step.selector or step.text:
                self._locator(step).wait_for(timeout=timeout)
            else:
                self.page.wait_for_timeout(int(step.value or 500))
        elif step.action == "assert_text":
            if step.text not in self.snapshot():
                raise RuntimeError(f"text not on page: {step.text}")
        elif step.action == "assert_url":
            if step.text not in self.page.url:
                raise RuntimeError(f"url {self.page.url} does not contain {step.text}")
        return "ok"

    def close(self):
        self.browser.close()
        self._pw.stop()


def model_repair(step, error, snapshot):
    """Ask an OpenAI compatible model to fix only the broken step.

    Returns (new_step, tokens_used). Only called on failure with --repair.
    """
    api_key = os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        raise RecipeError("repair needs OPENAI_API_KEY in environment")
    base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.environ.get("REPLAY_MODEL", "gpt-4o-mini")
    prompt = (
        "A saved browser step broke. Reply with only one JSON step object, "
        f"action one of {sorted(ACTIONS)}, keys selector/text/value/url/label.\n"
        f"Broken step: {json.dumps(step.to_dict())}\nError: {error}\n"
        f"Page text start:\n{snapshot[:1500]}")
    body = json.dumps({"model": model,
                       "messages": [{"role": "user", "content": prompt}],
                       "temperature": 0}).encode()
    req = urllib.request.Request(base + "/chat/completions", data=body, method="POST")
    req.add_header("Authorization", f"Bearer {api_key}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.load(resp)
    content = data["choices"][0]["message"]["content"]
    match = re.search(r"\{.*\}", content, re.S)
    if not match:
        raise RecipeError("repair model did not return a JSON step")
    tokens = int(data.get("usage", {}).get("total_tokens", 0))
    return Step.from_dict(json.loads(match.group(0))), tokens


@dataclass
class Report:
    steps_done: int = 0
    model_calls: int = 0
    tokens_used: int = 0
    repaired: list = field(default_factory=list)
    log: list = field(default_factory=list)

    def summary(self, recipe):
        saved = max(recipe.teach_tokens - self.tokens_used, 0)
        return (f"{recipe.name}: {self.steps_done}/{len(recipe.steps)} steps, "
                f"model calls {self.model_calls}, tokens used {self.tokens_used}, "
                f"teach cost was {recipe.teach_tokens}, saved about {saved} tokens this replay")


def replay(recipe, executor, variables=None, approve=None, repair_fn=None):
    """Replay steps. approve(step)->bool gates risky steps.

    repair_fn(step, error, snapshot)->(step, tokens) is called at most
    once per broken step, only when provided.
    """
    variables = variables or {}
    report = Report()
    for index, raw in enumerate(recipe.steps):
        step = fill_variables(raw, variables)
        if step.needs_approval():
            if approve is None or not approve(step):
                raise ApprovalNeeded(
                    f"step {index + 1} needs approval before it runs: {step.describe()}")
        try:
            executor.run(step)
        except Exception as error:
            if repair_fn is None:
                raise
            fixed, tokens = repair_fn(step, str(error), executor.snapshot())
            report.model_calls += 1
            report.tokens_used += tokens
            report.repaired.append(index)
            if fixed.needs_approval() and (approve is None or not approve(fixed)):
                raise ApprovalNeeded(f"repaired step {index + 1} needs approval")
            executor.run(fixed)
            report.log.append(f"step {index + 1} repaired: {step.describe()} -> {fixed.describe()}")
        report.steps_done += 1
        report.log.append(f"step {index + 1} ok: {step.describe()}")
    return report


def parse_vars(pairs):
    out = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise RecipeError(f"--var needs name=value, got {pair}")
        key, value = pair.split("=", 1)
        out[key] = value
    return out


def cmd_record(args):
    steps = []
    for raw in args.step or []:
        steps.append(Step.from_dict(json.loads(raw)))
    if not steps:
        print("Add steps as JSON, one per line. Empty line to finish.")
        print('Example: {"action": "goto", "url": "https://example.com"}')
        while True:
            line = input("step> ").strip()
            if not line:
                break
            steps.append(Step.from_dict(json.loads(line)))
    recipe = Recipe(name=args.name, steps=steps, teach_tokens=args.teach_tokens)
    recipe.save(args.out)
    print(f"saved {len(steps)} steps to {args.out}")


def cmd_validate(args):
    recipe = Recipe.load(args.recipe)
    risky = [s.describe() for s in recipe.steps if s.needs_approval()]
    print(f"ok: {recipe.name}, {len(recipe.steps)} steps, teach_tokens {recipe.teach_tokens}")
    if risky:
        print("approval needed at replay for:", "; ".join(risky))


def cmd_replay(args):
    recipe = Recipe.load(args.recipe)
    if args.playwright:
        executor = PlaywrightExecutor(headless=not args.headed)
    else:
        executor = MockExecutor(page_text=args.page_text or "")
    approve = (lambda step: True) if args.yes else (
        lambda step: input(f"Approve risky step '{step.describe()}'? [y/N] ").lower() == "y")
    repair_fn = model_repair if args.repair else None
    try:
        report = replay(recipe, executor, parse_vars(args.var), approve, repair_fn)
    finally:
        if hasattr(executor, "close"):
            executor.close()
    for line in report.log:
        print(line)
    print(report.summary(recipe))


def cmd_demo(args):
    recipe = Recipe.from_dict({
        "name": "demo search", "teach_tokens": 4200,
        "steps": [
            {"action": "goto", "url": "demo/index.html"},
            {"action": "type", "selector": "#q", "value": "{{query}}"},
            {"action": "click", "selector": "#go-old", "label": "Search"},
            {"action": "assert_text", "text": "Results"},
        ]})
    executor = MockExecutor(page_text="Search Results for your query",
                            fail_selectors={"#go-old"})

    def fake_repair(step, error, snapshot):
        print(f"step broke ({error}), model repairs only this step")
        return Step(action="click", selector="#go", label="Search"), 180

    print("First teach cost: 4200 tokens. Replay below uses a repair, next replay uses 0.")
    report = replay(recipe, executor, {"query": "mesa"}, repair_fn=fake_repair)
    for line in report.log:
        print(line)
    print(report.summary(recipe))
    clean = MockExecutor(page_text="Search Results")
    recipe.steps[2] = Step(action="click", selector="#go", label="Search")
    report2 = replay(recipe, clean, {"query": "mesa"})
    print(report2.summary(recipe))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="replay", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("record", help="save a recipe from JSON steps")
    p.add_argument("--name", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--teach-tokens", type=int, default=0)
    p.add_argument("--step", action="append", help="one JSON step, repeatable")
    p.set_defaults(fn=cmd_record)

    p = sub.add_parser("validate", help="check a recipe file")
    p.add_argument("recipe")
    p.set_defaults(fn=cmd_validate)

    p = sub.add_parser("replay", help="replay a recipe, zero model calls unless repair")
    p.add_argument("recipe")
    p.add_argument("--var", action="append", help="name=value for {{name}}")
    p.add_argument("--playwright", action="store_true", help="real browser, needs playwright")
    p.add_argument("--headed", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="mock executor, default")
    p.add_argument("--page-text", default="")
    p.add_argument("--yes", action="store_true", help="approve risky steps without asking")
    p.add_argument("--repair", action="store_true",
                   help="on a broken step, call model to fix only that step")
    p.set_defaults(fn=cmd_replay)

    p = sub.add_parser("demo", help="offline demo with a broken step repair")
    p.set_defaults(fn=cmd_demo)

    args = parser.parse_args(argv)
    try:
        args.fn(args)
    except (RecipeError, ApprovalNeeded) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
