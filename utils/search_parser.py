"""Парсер поискового запроса с поддержкой исключающих слов.

Пример: 'смартфон -чехол -плёнка' → include=['смартфон'], exclude=['чехол', 'плёнка']
"""


def parse_search_query(raw: str) -> tuple[list[str], list[str]]:
    """
    Возвращает (include_words, exclude_words).
    - Слова без минуса → include
    - Слова с минусом в начале → exclude
    - Пустые и слишком короткие (<2 символов) игнорируются
    - Дубликаты удаляются
    """
    include: list[str] = []
    exclude: list[str] = []

    if not raw:
        return include, exclude

    for token in raw.strip().split():
        token = token.strip()
        if len(token) < 2:
            continue
        if token.startswith("-") and len(token) > 2:
            word = token[1:].strip()
            if word and word not in exclude:
                exclude.append(word)
        else:
            if token not in include:
                include.append(token)

    return include, exclude