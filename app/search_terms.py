"""Query words used for lexical evidence, before the index performs stemming."""
import re


# The English subfield also indexes Russian prepositions, and vice versa.
# Remove function words in both languages before querying either subfield.
_STOP = frozenset("""
а без бы был была были было быть в вам вами вас ваш ваша ваши вашем ваших во вот все
всё всех вы где да даже для до его ее её если есть еще ещё же за зачем здесь и из или им
ими их к как какая какие каким какими каких какой каком какому какую когда которого которое
которой который которые которых кто куда ли либо мне может можно мы на над надо нам нас
наш наша наши не него нее неё нет ни них но ну нужен нужна нужно нужны о об от перед
по под пожалуйста после почему при про с сам своего своей свой со так также такой там те
тем тех то того той только том тому тот ту тут ты у уже чем через чего чей что чтобы эта
эти этим этих это этой этом этот эту я
a about above after again against all am an and any are as at be because been before being
below between both but by can could did do does doing down during each for from further
had has have having he her here hers herself him himself his how i if in into is it its
itself may me might more most must my myself no nor not of off on once only or other
our ours ourselves out over own please same shall she should so some such than that the
their theirs them themselves then there these they this those through to too under until
up us very was we were what when where which while who whom whose why will with would
you your yours yourself yourselves
""".split())
_WORDS = re.compile(r"[^\W_]+", re.UNICODE)


def content_terms(text):
    return list(dict.fromkeys(word for word in _WORDS.findall(text.casefold()) if word not in _STOP))


def needs_decomposition(text):
    words = _WORDS.findall(text.casefold())
    return len(words) > 1 and any(word not in _STOP for word in words)
