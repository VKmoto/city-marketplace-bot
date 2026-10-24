"""Парсер поискового запроса с поддержкой исключающих слов.

Пример: 'смартфон -чехол -плёнка' → include=['смартфон'], exclude=['чехол', 'плёнка']

Запрос приходит от человека и уходит в шаблон LIKE, поэтому здесь же стоят
ограничения: длина запроса, число слов и длина слова (см. utils/validation.py).
"""
from utils.validation import QUERY_WORD_MAX, clean_query

MIN_WORD = 2


def parse_search_query(raw: str) -> tuple[list[str], list[str]]:
    """
    Возвращает (include_words, exclude_words).
    - Слова без минуса → include
    - Слова с минусом в начале → exclude
    - Пустые и слишком короткие (<2 символов) игнорируются
    - Дубликаты удаляются
    - Запрос обрезается: не больше 10 слов по 32 символа, всего до 100 символов
    """
    include: list[str] = []
    exclude: list[str] = []

    clean = clean_query(raw)
    if not clean:
        return include, exclude

    for token in clean.split():
        token = token.strip()[:QUERY_WORD_MAX]
        if len(token) < MIN_WORD:
            continue
        if token.startswith("-") and len(token) > MIN_WORD:
            word = token[1:].strip()[:QUERY_WORD_MAX]
            if word and word not in exclude:
                exclude.append(word)
        else:
            if token not in include:
                include.append(token)

    return include, exclude
