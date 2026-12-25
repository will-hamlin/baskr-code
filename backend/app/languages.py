"""Normalize declared language metadata; conservatively detect long unknown text."""
from functools import lru_cache

import pycountry


def normalize_language(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    code = value.strip().lower().replace("_", "-").split("-")[0]
    try:
        entry = pycountry.languages.lookup(code)
        return getattr(entry, "alpha_2", None)
    except LookupError:
        return None


@lru_cache(maxsize=1)
def _factory():
    from langdetect.detector_factory import DetectorFactory, PROFILES_DIRECTORY
    factory = DetectorFactory()
    factory.load_profile(PROFILES_DIRECTORY)
    factory.seed = 0
    return factory


def detect_language(text: str) -> str | None:
    # Titles, acronyms and mixed fragments are poor evidence; keep them unknown.
    if sum(c.isalpha() for c in text) < 80:
        return None
    from langdetect.lang_detect_exception import LangDetectException
    try:
        detector = _factory().create()
        detector.append(text[:8000])
        ranked = detector.get_probabilities()
        if ranked and ranked[0].prob >= 0.90:
            return normalize_language(ranked[0].lang)
    except LangDetectException:
        pass
    return None


def enrich_language(paper) -> None:
    if paper.language is None:
        paper.language = detect_language(paper.abstract or paper.title)
