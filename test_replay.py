import json
import pytest
from replay import (ApprovalNeeded, MockExecutor, Recipe, RecipeError, Step,
                    fill_variables, main, parse_vars, replay)


def make_recipe():
    return Recipe.from_dict({
        "name": "search", "teach_tokens": 4000,
        "steps": [
            {"action": "goto", "url": "https://example.com"},
            {"action": "type", "selector": "#q", "value": "{{query}}"},
            {"action": "click", "text": "Search"},
            {"action": "assert_text", "text": "Results"},
        ]})


def test_replay_zero_model_calls():
    ex = MockExecutor(page_text="Results here")
    report = replay(make_recipe(), ex, {"query": "mesa"})
    assert report.steps_done == 4
    assert report.model_calls == 0 and report.tokens_used == 0
    assert "saved about 4000" in report.summary(make_recipe())


def test_missing_variable_is_error():
    with pytest.raises(RecipeError):
        replay(make_recipe(), MockExecutor(page_text="Results"))


def test_bad_action_rejected():
    with pytest.raises(RecipeError):
        Step.from_dict({"action": "teleport"})


def test_goto_needs_url():
    with pytest.raises(RecipeError):
        Step.from_dict({"action": "goto"})


def test_risky_step_needs_approval():
    recipe = Recipe.from_dict({"name": "pay", "steps": [
        {"action": "click", "text": "Pay now"}]})
    with pytest.raises(ApprovalNeeded):
        replay(recipe, MockExecutor())
    report = replay(recipe, MockExecutor(), approve=lambda step: True)
    assert report.steps_done == 1


def test_delete_and_send_are_risky():
    assert Step(action="click", text="Delete account").needs_approval()
    assert Step(action="click", selector="#send-btn").needs_approval()
    assert not Step(action="click", text="Search").needs_approval()


def test_explicit_approval_flag():
    assert Step(action="click", text="Continue", approval=True).needs_approval()


def test_repair_only_broken_step():
    recipe = make_recipe()
    recipe.steps[2] = Step(action="click", selector="#old")
    ex = MockExecutor(page_text="Results", fail_selectors={"#old"})
    calls = []

    def repair(step, error, snapshot):
        calls.append(step.selector)
        return Step(action="click", selector="#new"), 150

    report = replay(recipe, ex, {"query": "x"}, repair_fn=repair)
    assert calls == ["#old"]
    assert report.model_calls == 1 and report.tokens_used == 150
    assert report.repaired == [2]


def test_no_repair_means_failure_raises():
    recipe = make_recipe()
    recipe.steps[2] = Step(action="click", selector="#old")
    ex = MockExecutor(page_text="Results", fail_selectors={"#old"})
    with pytest.raises(RuntimeError):
        replay(recipe, ex, {"query": "x"})


def test_assert_text_failure():
    recipe = Recipe.from_dict({"name": "a", "steps": [
        {"action": "assert_text", "text": "Missing"}]})
    with pytest.raises(RuntimeError):
        replay(recipe, MockExecutor(page_text="other"))


def test_recipe_round_trip(tmp_path):
    path = tmp_path / "r.json"
    make_recipe().save(str(path))
    loaded = Recipe.load(str(path))
    assert loaded.name == "search" and len(loaded.steps) == 4
    assert json.loads(path.read_text())["teach_tokens"] == 4000


def test_fill_variables():
    step = fill_variables(Step(action="type", selector="#q", value="hi {{name}}"),
                          {"name": "raj"})
    assert step.value == "hi raj"


def test_parse_vars():
    assert parse_vars(["a=1", "b=x=y"]) == {"a": "1", "b": "x=y"}
    with pytest.raises(RecipeError):
        parse_vars(["nope"])


def test_cli_demo_and_validate(tmp_path, capsys):
    assert main(["demo"]) == 0
    out = capsys.readouterr().out
    assert "model calls 1" in out and "model calls 0" in out
    path = tmp_path / "r.json"
    make_recipe().save(str(path))
    assert main(["validate", str(path)]) == 0
