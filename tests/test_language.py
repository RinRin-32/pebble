"""Guessing the language of a sentence to be read aloud."""

from __future__ import annotations

import pytest

from pebble.core.language import guess_language, split_languages


@pytest.mark.parametrize(
    ("language", "text"),
    [
        ("en", "A spider has eight legs."),
        ("en", "No problem."),
        ("en", "Rome is the capital of Italy."),
        ("fr", "La capitale de la France est Paris."),
        ("fr", "Quel âge avez-vous ?"),
        ("de", "Die Hauptstadt von Italien ist Rom."),
        ("de", "Eine Spinne hat acht Beine."),
        ("es", "Hoy hace buen tiempo en Madrid."),
        ("es", "Una araña tiene ocho patas."),
        ("it", "Oggi fa bel tempo a Roma."),
        ("it", "La capitale d'Italia è Roma."),
        ("pt", "Claro, posso ajudar."),
        ("nl", "Een spin heeft acht poten."),
        ("ja", "Man With A Missionの「Distance」です。"),
        ("zh", "你好"),
        ("ko", "안녕하세요"),
        ("", "Paris."),
        ("", "42"),
    ],
)
def test_guess_language(language: str, text: str) -> None:
    assert guess_language(text) == language


def test_the_sentence_before_settles_what_could_be_either() -> None:
    assert guess_language("Paris.", "fr") == "fr"
    assert guess_language("富士山。", "ja") == "ja"
    assert guess_language("The end is near.", "fr") == "en"


def test_japanese_inside_a_latin_sentence_is_its_own_run() -> None:
    assert split_languages("Good morning is おはようございます in Japanese.") == [
        ("en", "Good morning is "),
        ("ja", "おはようございます"),
        ("en", " in Japanese."),
    ]
    assert split_languages("iPhone 17の値段は?") == [("ja", "iPhone 17の値段は?")]
