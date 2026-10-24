"""Сверка документации с кодом.

Документация врёт незаметно: добавили переменную окружения — её нет в README,
поменяли срок хранения — в таблице осталось старое число. Этот скрипт сравнивает
факты из кода с тем, что написано, и падает, если они разошлись.

Проверяется:
1. переменные окружения: все из `config.py` описаны в README и наоборот;
2. маршруты aiohttp: все из `bot.py` упомянуты в README;
3. ссылки: все файлы в `docs/` доступны из `docs/README.md`, все цели ссылок существуют;
4. числа: сроки хранения, час бэкапа и сводки в README совпадают с `config.py`;
5. редакция документов: `LEGAL_VERSION` совпадает с датой в `legal/consent.html`;
6. с флагом `--tests`: число тестов в README совпадает с реальным набором.

Запуск:
    python tools/check_docs.py
    python tools/check_docs.py --tests
Возвращает код 1, если найдены расхождения.
"""
import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

MONTHS = {
    "01": "января", "02": "февраля", "03": "марта", "04": "апреля", "05": "мая",
    "06": "июня", "07": "июля", "08": "августа", "09": "сентября", "10": "октября",
    "11": "ноября", "12": "декабря",
}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def env_vars_in_code() -> set[str]:
    config = _read(PROJECT_ROOT / "config.py")
    names = set(re.findall(r'os\.getenv\(\s*"([A-Z0-9_]+)"', config))
    names |= set(re.findall(r'_env_(?:int|bool|float)\(\s*"([A-Z0-9_]+)"', config))
    return names


def env_vars_in_readme() -> set[str]:
    readme = _read(PROJECT_ROOT / "README.md")
    return set(re.findall(r"\|\s*`([A-Z0-9_]+)`\s*\|", readme))


def routes_in_code() -> set[str]:
    bot = _read(PROJECT_ROOT / "bot.py")
    found = set(re.findall(r'add_(?:get|post)\(\s*"([^"]+)"', bot))
    return {path for path in found if path != "/"}


def test_count_from_readme() -> int | None:
    readme = _read(PROJECT_ROOT / "README.md")
    match = re.search(r"python -m pytest\s+#\s*(\d+)\s+тест", readme)
    return int(match.group(1)) if match else None


def test_count_actual() -> int:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "--no-header",
         "-p", "no:cacheprovider"],
        cwd=PROJECT_ROOT, capture_output=True, text=True, encoding="utf-8", timeout=300,
    )
    output = (result.stdout or "") + (result.stderr or "")
    match = re.search(r"(\d+)\s+tests? collected", output)
    if not match:
        raise RuntimeError(f"не удалось посчитать тесты:\n{output[-500:]}")
    return int(match.group(1))


def config_numbers() -> dict[str, int]:
    """Числовые значения по умолчанию, о которых пишет README."""
    config = _read(PROJECT_ROOT / "config.py")
    checks = {
        "LISTINGS_RETENTION_DAYS": r'LISTINGS_RETENTION_DAYS\s*=\s*_env_int\(\s*'
                                   r'"LISTINGS_RETENTION_DAYS",\s*(\d+)',
        "PAYMENTS_RETENTION_DAYS": r'PAYMENTS_RETENTION_DAYS\s*=\s*_env_int\(\s*'
                                   r'"PAYMENTS_RETENTION_DAYS",\s*(\d+)',
        "BACKUP_HOUR": r'BACKUP_HOUR\s*=\s*_env_int\(\s*"BACKUP_HOUR",\s*(\d+)',
        "MONTHLY_REPORT_HOUR": r'MONTHLY_REPORT_HOUR\s*=\s*_env_int\(\s*'
                               r'"MONTHLY_REPORT_HOUR",\s*(\d+)',
        "PROMOTION_BASE_PRICE": r'PROMOTION_BASE_PRICE\s*=\s*_env_(?:int|float)\(\s*'
                                r'"PROMOTION_BASE_PRICE",\s*(\d+)',
    }
    values: dict[str, int] = {}
    for name, pattern in checks.items():
        match = re.search(pattern, config)
        if match:
            values[name] = int(match.group(1))
    return values


def readme_defaults() -> dict[str, str]:
    """Значения из таблицы переменных в README: `NAME` | ... | (значение)."""
    readme = _read(PROJECT_ROOT / "README.md")
    defaults: dict[str, str] = {}
    for line in readme.splitlines():
        match = re.match(r"\|\s*`([A-Z0-9_]+)`\s*\|[^|]*\|([^|]*)\|?", line)
        if match:
            defaults[match.group(1)] = match.group(2).strip()
    return defaults


def legal_version_from_config() -> str:
    config = _read(PROJECT_ROOT / "config.py")
    match = re.search(r'LEGAL_VERSION\s*=\s*os\.getenv\(\s*"LEGAL_VERSION",\s*"([^"]+)"',
                      config)
    return match.group(1) if match else ""


def legal_version_from_pages() -> str:
    consent = _read(PROJECT_ROOT / "legal" / "consent.html")
    match = re.search(r"Редакция от (\d{2})\.(\d{2})\.(\d{4})", consent)
    if not match:
        return ""
    day, month, year = match.groups()
    return f"{year}-{month}-{day}"


def doc_links_from_readme() -> set[str]:
    """Ссылки на файлы в `docs/` из таблицы документов в README."""
    readme = _read(PROJECT_ROOT / "README.md")
    targets: set[str] = set()
    for target in re.findall(r"\]\((docs/[^)#]+)", readme):
        targets.add(target)
    return targets


def docs_files() -> set[str]:
    return {f"docs/{path.name}" for path in (PROJECT_ROOT / "docs").glob("*.md")}


def run(tests: bool = False) -> list[str]:
    """Возвращает список расхождений (пустой — документация совпадает с кодом)."""
    problems: list[str] = []

    missing_env = env_vars_in_code() - env_vars_in_readme()
    if missing_env:
        problems.append(
            "переменные есть в config.py, но не в README: " + ", ".join(sorted(missing_env))
        )
    extra_env = env_vars_in_readme() - env_vars_in_code()
    if extra_env:
        problems.append(
            "переменные в README, но не в config.py: " + ", ".join(sorted(extra_env))
        )

    readme = _read(PROJECT_ROOT / "README.md")
    for route in sorted(routes_in_code()):
        if route not in readme:
            problems.append(f"маршрут {route} не упомянут в README")

    linked = doc_links_from_readme()
    for target in sorted(linked):
        if not (PROJECT_ROOT / target).exists():
            problems.append(f"битая ссылка в README: {target}")
    for name in sorted(docs_files() - linked):
        problems.append(f"{name} не указан в таблице документов README")

    defaults = readme_defaults()
    for name, expected in sorted(config_numbers().items()):
        documented = defaults.get(name, "")
        if str(expected) not in documented:
            problems.append(
                f"{name}: в config.py {expected}, в README «{documented or 'нет'}»"
            )

    version_code = legal_version_from_config()
    version_pages = legal_version_from_pages()
    if version_code and version_pages and version_code != version_pages:
        problems.append(
            f"LEGAL_VERSION={version_code}, а в legal/consent.html редакция "
            f"{version_pages}"
        )

    if tests:
        expected = test_count_from_readme()
        actual = test_count_actual()
        if expected is not None and expected != actual:
            problems.append(f"в README {expected} тестов, реально {actual}")

    return problems


def main(argv: list[str]) -> int:
    problems = run(tests="--tests" in argv)
    for problem in problems:
        print(f"✗ {problem}")
    if problems:
        print(f"\nРасхождений: {len(problems)}")
        return 1
    print("Документация совпадает с кодом")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
