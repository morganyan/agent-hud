import json

import pytest

from agent_hud.probe_parsers import ollama_loaded


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b"\xff",
        b"[]",
        b"null",
        b"true",
        b"{}",
        b'{"models":null}',
        b'{"models":{}}',
        b'{"models":"x"}',
        b"[" * 2000,
    ],
)
def test_invalid_ollama_response(body):
    assert ollama_loaded(body) is None


def test_no_loaded_models():
    assert ollama_loaded(b'{"models":[]}') == (False, None)


@pytest.mark.parametrize(
    "first, expected",
    [
        ({"name": "Qwen3.8", "model": "other"}, "Qwen3.8"),
        ({"model": "llama3.3"}, "llama3.3"),
        ({"name": 42, "model": "fallback"}, "fallback"),
        ({"name": " \n\t\x00\u200bModel\u202e\ud800 Name\n "}, "Model Name"),
        ({"name": " " + "x" * 60 + " "}, "x" * 48),
        ({"name": "\x00 ", "model": "fallback"}, "fallback"),
        ({"name": " "}, None),
        ({"name": False}, None),
        ({}, None),
        (None, None),
        ([], None),
    ],
)
def test_first_loaded_model_name(first, expected):
    body = json.dumps({"models": [first, {"name": "never use second entry"}]}).encode()
    assert ollama_loaded(body) == (True, expected)
