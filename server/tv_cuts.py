"""Which cut of a film a release or a file holds, read from its name: the one shown in cinemas, a longer one,
the director's. Only what changes the film counts. A restored, IMAX or collector's edition is the same cut."""
import collections
import functools
import re
import unicodedata

CINEMA, BONUS = 'cinema', 'bonus'
LABELS = {
    CINEMA: 'Theatrical', 'extended': 'Extended', 'director': 'Director’s Cut', 'unrated': 'Unrated',
    'ultimate': 'Ultimate Cut', 'final': 'Final Cut', 'special': 'Special Edition', 'redux': 'Redux',
    'mono': 'Black and White', 'fan': 'Fan Edit', BONUS: 'Extras',
}
# The first that matches names the cut: "EXTENDED.DC" is the director's, "UNRATED.EXTENDED" the long one.
_RULES = [(cut, re.compile(rf'\b(?:{words})\b')) for cut, words in (
    (BONUS, r'(?<!avec )(?<!with )(?<!plus )bonus'),
    ('fan', r'fan ?(?:edit|cut)|despecialized(?: edition)?'),
    ('mono', r'black (?:and|et|n) (?:chrome|white)(?: edition)?|noir edition|(?:version )?noir et blanc'),
    ('director', r'director ?s? (?:cut|edition)|dc|(?:version|montage) (?:du )?realisateur'),
    ('ultimate', r'ultimate (?:cut|edition)'),
    ('final', r'final cut'),
    ('redux', r'redux'),
    ('special', r'special edition|edition speciale'),
    ('extended', r'extended(?: (?:cut|edition))?|(?:version|edition) (?:longue|integrale)|long cut'),
    ('unrated', r'unrated(?: (?:cut|edition))?|uncut|uncensored|(?:version )?non censuree?'),
    (CINEMA, r'theatrical(?: (?:cut|edition|version))?|version cinema'),
)]
_OWN = re.compile(r'\b([a-z]{3,}) cut\b')           # "The Rogue Cut", "Coda Cut"
_NOT_A_NAME = {'the', 'imax', 'custom', 'remastered', 'hybrid', 'multi', 'new', 'web', 'bluray'}
_YEAR = re.compile(r'(?<=[a-z0-9] )(?:19|20)\d\d\b')
_ARTICLES = {'the', 'a', 'an', 'le', 'la', 'les', 'l', 'un', 'une'}


def _named(words, end=False):
    """(cut, where it starts) for the first rule found, or only for one that closes the text."""
    for cut, rule in _RULES:
        for m in rule.finditer(words):
            if not end or m.end() == len(words):
                return cut, m.start()
    for m in _OWN.finditer(words):
        if m[1] not in _NOT_A_NAME and (not end or m.end() == len(words)):
            return m[1], m.start()
    return None, 0


@functools.lru_cache(maxsize=20000)
def tagged(name):
    """The cut a name states, None when it states none."""
    plain = unicodedata.normalize('NFKD', re.sub(r'[+&]', ' plus ', name or ''))
    words = ' '.join(re.findall(r'[^\W_]+', ''.join(c for c in plain if not unicodedata.combining(c)).casefold()))
    year = _YEAR.search(words)
    if not year:
        # Nothing separates the title from the rest: "DC" may be the publisher, "The Cut" and "Bonus Track" films.
        cut, start = _named(words)
        if cut == BONUS:
            # The name of a release, "Film [BONUS] 720p": a title first, and a picture size after.
            return cut if set(words[:start].split()) - _ARTICLES and re.search(r'\b\d{3,4}p\b', words[start:]) else None
        return cut if cut in LABELS and not re.search(r'\bdc\b', words) else None
    cut, _ = _named(words[year.end():])
    if cut:
        return cut
    # "Saw.Directors.Cut.2004": right before the year, and something is left to be the title.
    title = words[:year.start()].strip()
    cut, start = _named(title, end=True)
    return cut if cut and title[start:] != 'dc' and set(title[:start].split()) - _ARTICLES else None


def of(*names):
    """The cut of a film by the names it goes under, the first one that says something. Saying nothing is the usual one."""
    return next(filter(None, map(tagged, names)), CINEMA)


def label(cut):
    return LABELS.get(cut) or f'{cut.capitalize()} Cut'


def valid(cut):
    return isinstance(cut, str) and re.fullmatch(r'[a-z]{3,20}', cut) is not None and cut != BONUS


def _longer(cut):
    return cut not in (CINEMA, 'extended', 'mono', 'fan', BONUS)


def same(a, b):
    """Two names that may stand for one cut: what most call the long version is the director's or the unrated one for
    others. Only for want of the film's other releases, see meant."""
    return a == b or 'extended' in (a, b) and (_longer(a) or _longer(b))


def fold(cuts):
    """{cut: the name to show it under} for every release of a film. With a single other name around, the long version
    is that one, under the name most use. With two, each keeps its own."""
    count = collections.Counter(cuts)
    names = {c: c for c in count}
    others = [c for c in count if _longer(c)]
    if 'extended' in count and len(others) == 1:
        names['extended'] = names[others[0]] = max('extended', others[0], key=lambda c: count[c])
    return names


def meant(cut, cuts):
    """Those of cuts that a page means when it asks for this one."""
    names = fold(cuts)
    return {c for c in names if (names[c] == names[cut] if cut in names else same(c, cut))}


def choices(on_disk, offered, preferred=(), notes=None, *, names=None, going_on=None, runtimes=None):
    """What the page of a film offers, nothing when there is a single cut. on_disk: one cut per file, the one to open
    first. offered: one per release. names: as fold gives them. The one selected is going_on, the cut left in the middle,
    else what is on the disk, else a cut from preferred. runtimes: {cut: minutes} for those known."""
    names = names or fold([*offered, *on_disk])
    here = [names[c] for c in on_disk]
    cuts = [c for c in dict.fromkeys(names[c] for c in (*on_disk, *offered)) if c != BONUS]
    if len(cuts) < 2:
        return []
    selected = next(c for c in (names.get(going_on), *here, *map(names.get, preferred), *cuts) if c in cuts)
    said = {c: [raw for raw in names if names[raw] == c] for c in cuts}
    return [dict(id=c, label=label(c), note='' if c in here else (notes or {}).get(c, ''), on_disk=c in here,
                 selected=c == selected, names=said[c],
                 runtime=next(filter(None, map((runtimes or {}).get, [c, *said[c]])), None))
            for c in sorted(cuts, key=lambda c: c != CINEMA)]
