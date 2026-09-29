"""Тесты парсера поисковых запросов."""
from utils.search_parser import parse_search_query


def test_simple_include():
    words, excl = parse_search_query("смартфон apple")
    assert words == ["смартфон", "apple"]
    assert excl == []


def test_exclude_words():
    words, excl = parse_search_query("смартфон -чехол -плёнка")
    assert words == ["смартфон"]
    assert excl == ["чехол", "плёнка"]


def test_deduplication():
    words, excl = parse_search_query("велосипед велосипед велосипед")
    assert words == ["велосипед"]
    assert excl == []


def test_short_tokens_ignored():
    # Токены короче 2 символов отбрасываются, 2-символьные — остаются
    words, excl = parse_search_query("а велосипед")
    assert words == ["велосипед"]
    assert excl == []


def test_lone_minus_ignored():
    words, excl = parse_search_query("стол -")
    assert words == ["стол"]
    assert excl == []


def test_empty_query():
    words, excl = parse_search_query("")
    assert words == []
    assert excl == []
