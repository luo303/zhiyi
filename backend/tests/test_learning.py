from typing import get_args

import pytest
from pydantic import ValidationError

from app.agent.learning import BASIC, VIEWS, LearningMode, learning_prompt, view_example
from app.api.chat import MessageCreate
from app.study import parse_study


def test_mode_catalog_and_prompt_selection():
    assert set(get_args(LearningMode)) == {"auto", *BASIC, *VIEWS}
    assert MessageCreate(content="复习").mode == "auto"
    with pytest.raises(ValidationError):
        MessageCreate(content="复习", mode="html")
    auto = learning_prompt("auto")
    for key in [*BASIC, *VIEWS]:
        request = MessageCreate(content="复习", mode=key)
        prompt = learning_prompt(request.mode)
        assert "用户本轮指定格式" in prompt
        assert "证据不足" in prompt
        if key in BASIC:
            assert "专用表格" not in prompt
        for view in VIEWS:
            assert view_example(view) in auto
            assert (view_example(view) in prompt) == (key == view)


@pytest.mark.parametrize("key", VIEWS)
def test_only_exercise_examples_can_create_items(key):
    table = view_example(key).split("\n\n", 1)[1]
    assert not parse_study(table, [])
    items = parse_study(table, [{"index": 2}, {"index": 5}])
    assert bool(items) == (key in {"cards", "quiz"})
    if key == "quiz":
        assert items[0]["correct"] == 1
