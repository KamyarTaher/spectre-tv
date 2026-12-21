"""Normalize timeline markers without making playback depend on a network lookup."""
import math
import re

PATTERNS = (
    ('recap', re.compile(r'\b(recap|résumé|previously)\b', re.I)),
    ('intro', re.compile(r"\b(opening|intro(?:duction)?|theme|op|générique (?:de début|d'ouverture))\b", re.I)),
    ('outro', re.compile(r'\b(credits|crédits|générique de fin|outro|ending)\b', re.I)),
    ('generic', re.compile(r'\bgénérique\b', re.I)),
)


def window(start, end, duration, confidence=1):
    try:
        start, end, confidence = map(float, (start, end, confidence))
    except (ValueError, TypeError, OverflowError):
        return None
    if not all(map(math.isfinite, (start, end, confidence))) or not 0 <= confidence <= 1:
        return None
    if 0 <= start < min(end, duration) - 1:
        return dict(start=start, end=min(end, duration), confidence=confidence)


def chapters(rows, duration):
    result = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        tags = row.get('tags') or {}
        if not isinstance(tags, dict):
            continue
        title = str(tags.get('title') or tags.get('TITLE') or '').replace('_', ' ')
        if re.search(r'\bpost[ -]?cr[ée]dits\b', title, re.I):
            continue
        kind = next((kind for kind, pattern in PATTERNS if pattern.search(title)), None)
        if not kind:
            continue
        marker = window(row.get('start_time'), row.get('end_time'), duration)
        if not marker:
            continue
        if kind == 'generic':
            kind = 'outro' if marker['start'] > duration / 2 else 'intro'
        if kind == 'outro' and marker['start'] <= duration / 2:
            continue
        if kind in ('recap', 'intro') and marker['start'] >= duration / 2:
            continue
        result.setdefault(kind, marker)
    return result
