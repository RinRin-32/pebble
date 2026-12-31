"""Which language a sentence is in, to pick the voice that reads it.

Only for the languages speech engines commonly speak.  It works from the script
and from everyday words, and says ``""`` when a sentence gives no clue ("Paris.")
so the caller can keep the language of the sentence before.
"""

from __future__ import annotations

import re

_KANA = re.compile(r"[\u3040-\u30ff\uff66-\uff9f]")
_HAN = re.compile(r"[\u3400-\u9fff]")
_SCRIPTS = (("ko", re.compile(r"[\uac00-\ud7af]")), ("th", re.compile(r"[\u0e00-\u0e7f]")))
_LATIN = re.compile(r"[A-Za-z\u00c0-\u024f]")
_LATIN_WORD = re.compile(r"[A-Za-z\u00c0-\u024f]+")
# Japanese or Chinese, with the punctuation and digits inside it.
_CJK_RUN = re.compile(
    r"[\u3040-\u30ff\u3400-\u9fff\uff66-\uff9f]"
    r"(?:[\u3000-\u30ff\u3400-\u9fff\uff01-\uff9f\d\s]*[\u3001-\u30ff\u3400-\u9fff\uff01-\uff9f])?"
)

# Everyday words.  One shared by several languages counts for each of them, so
# only the words that differ decide.
_WORDS = {
    "en": "the and is are was were you your i i'm it's that this of to with for what how there "
    "have has not don't can will would from they we he she my yes hello hi sorry thanks please "
    "good let me an be at by or if about so on do did does here sure of course no problem today weather capital",
    "fr": "le la les un une des du de et est sont être je tu il elle nous vous ils ce cette ces "
    "que qui quoi dans pour avec sur pas ne plus mais ou où au aux mon ma mes votre vos oui non "
    "bonjour bonsoir merci salut très bien c est ça qu a été avez avoir fait comme si en "
    "désolé voici",
    "de": "der die das ein eine einen einem und ist sind war ich du er sie wir ihr es nicht mit "
    "für auf von zu im in den dem des auch aber oder wie was wo ja nein hallo danke bitte gut "
    "guten sehr kann können haben hat wird bei nach aus um so mein dein morgen tag dass wenn noch",
    "es": "el la los las un una unos y es son está están yo tú él ella nosotros que qué en por "
    "para con no sí pero o cómo como muy más del al se su sus mi hola gracias buenos buenas días "
    "de hay ser tiene puedo puede lo le esto eso también claro siento hoy hace buen tiempo ayudo gusta",
    "it": "il lo la gli le un una uno e è sono io tu lui lei noi voi che chi di da in con su per "
    "non più ma o come molto del della dei delle al alla si sì ciao grazie buongiorno bene anche "
    "questo questa ho hai ha abbiamo mi ti ci cosa perché nel nella c'è mia mio tuo certo oggi fa bel tempo capitale aiuto d l stai",
    "pt": "o a os as um uma e é são eu você ele ela nós que em por para com não sim mas ou como "
    "muito mais do da dos das no na nos nas ao se seu sua meu minha olá obrigado obrigada bom boa "
    "dia de há ser tem está isso isto também posso pode claro ajudar hoje faz bom tempo",
    "nl": "de het een en is zijn ik je jij hij zij we wij jullie dat die dit van in op te met voor "
    "niet maar of hoe wat waar ja nee hallo dank bedankt goed goede heel kan kunnen hebben heeft "
    "wordt bij naar uit om zo mijn jouw er ook aan als nog graag dag hallo hoi vandaag weer natuurlijk",
}
_LANGUAGES_OF: dict[str, set[str]] = {}
for _language, _words in _WORDS.items():
    for _word in re.split(r"[\s']+", _words):
        _LANGUAGES_OF.setdefault(_word, set()).add(_language)
# Letters that only some of them use.
_LETTERS = {
    "ß": "de", "ä": "de", "ö": "de", "ü": "de", "ñ": "es", "¿": "es", "¡": "es",
    "ã": "pt", "õ": "pt", "ê": "fr pt", "ç": "fr pt", "œ": "fr", "û": "fr", "î": "fr",
    "ì": "it", "ò": "it", "è": "it fr", "à": "it fr pt", "ù": "it fr", "á": "es pt",
    "í": "es pt", "ó": "es pt", "ú": "es pt", "é": "fr es pt",
}  # fmt: skip


def _latin_language(text: str, previous: str) -> str:
    lowered = text.lower().replace("’", "'")
    scores = dict.fromkeys(_WORDS, 0.0)
    for word in _LATIN_WORD.findall(lowered):
        for language in _LANGUAGES_OF.get(word, ()):
            scores[language] += 1
    for letter, languages in _LETTERS.items():
        if letter in lowered:
            for language in languages.split():
                scores[language] += 1
    best = max(scores.values())
    if not best:
        return previous if previous in _WORDS else ""
    if scores.get(previous) == best:
        return previous
    return next(language for language in _WORDS if scores[language] == best)


def guess_language(text: str, previous: str = "") -> str:
    """The language of *text*, or ``""``; *previous* wins when it could be either."""
    if _KANA.search(text):
        return "ja"
    if _HAN.search(text):
        return "ja" if previous == "ja" else "zh"
    for language, script in _SCRIPTS:
        if script.search(text):
            return language
    return _latin_language(text, previous)


def split_languages(text: str, previous: str = "") -> list[tuple[str, str]]:
    """``[(language, text)]``: one run, unless Japanese or Chinese words sit
    inside a sentence that is mostly in Latin letters."""
    if len(_LATIN.findall(text)) <= 2 * len(_KANA.findall(text) + _HAN.findall(text)):
        return [(guess_language(text, previous), text)]
    outside = _CJK_RUN.sub(" ", text)
    around = _latin_language(outside, previous)
    runs: list[tuple[str, str]] = []
    at = 0
    for match in _CJK_RUN.finditer(text):
        runs += [(around, text[at : match.start()]), (guess_language(match.group()), match.group())]
        at = match.end()
    runs.append((around, text[at:]))
    return [(language, run) for language, run in runs if re.search(r"\w", run)]
