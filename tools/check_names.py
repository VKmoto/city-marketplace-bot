"""Проверка неопределённых имён без импорта модуля.

Зачем: `NameError` в редко выполняемой ветке (миграция в `init_db`, заполнение
истории платежей) не видит ни компилятор, ни обычные тесты — она всплывает только
в проде. Этот скрипт разбирает AST и ищет имена, которых нет ни в области
видимости, ни в модуле, ни в builtins.

Использование:
    python tools/check_names.py            # все файлы проекта
    python tools/check_names.py database.py
Возвращает код 1, если что-то найдено.
"""
import ast
import builtins
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {
    ".git", "venv", "__pycache__", "tests", ".pytest_cache", "legal", "static",
    ".tmp_check_names",  # временные файлы самих тестов проверки
}
NESTED_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)

BUILTINS = set(dir(builtins)) | {
    "__file__", "__name__", "__doc__", "__package__", "__builtins__",
}


def _target_names(target) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        names: set[str] = set()
        for element in target.elts:
            names |= _target_names(element)
        return names
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    return set()


def _expr_bindings(node: ast.AST) -> set[str]:
    """Имена, связываемые внутри выражения: цели comprehension и walrus."""
    names: set[str] = set()
    stack = [node]
    while stack:
        current = stack.pop()
        for child in ast.iter_child_nodes(current):
            if isinstance(child, NESTED_SCOPES):
                continue
            if isinstance(child, ast.comprehension):
                names |= _target_names(child.target)
            elif isinstance(child, ast.NamedExpr):
                names |= _target_names(child.target)
            stack.append(child)
    return names


def _collect_statements(stmts) -> set[str]:
    """Имена, которые блок операторов связывает в текущей области."""
    names: set[str] = set()
    for node in stmts:
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    names.add(alias.asname or alias.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)  # тело — отдельная область
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                names |= _target_names(target)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            names |= _target_names(node.target)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            names |= _target_names(node.target)
            names |= _collect_statements(node.body)
            names |= _collect_statements(node.orelse)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    names |= _target_names(item.optional_vars)
            names |= _collect_statements(node.body)
        elif isinstance(node, ast.Try):
            for handler in node.handlers:
                if handler.name:
                    names.add(handler.name)
                names |= _collect_statements(handler.body)
            names |= _collect_statements(node.body)
            names |= _collect_statements(node.orelse)
            names |= _collect_statements(node.finalbody)
        elif isinstance(node, (ast.If, ast.While)):
            names |= _collect_statements(node.body)
            names |= _collect_statements(node.orelse)
        elif isinstance(node, ast.Global):
            names |= set(node.names)
        # Выражения: comprehension-цели и walrus
        for child in ast.iter_child_nodes(node):
            names |= _expr_bindings(child)
    return names


def _params(args: ast.arguments) -> set[str]:
    names = {a.arg for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs)}
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    return names


def _check_loads(node, known: set[str], problems: list, path: Path, scope: str) -> None:
    """Проверяет загрузки имён, не заходя во вложенные области (функции, классы)."""
    stack = [node]
    while stack:
        current = stack.pop()
        for child in ast.iter_child_nodes(current):
            if isinstance(child, NESTED_SCOPES):
                continue  # тело вложенной функции/класса проверяется отдельно
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
                if child.id not in known:
                    problems.append((path, child.lineno, child.id, scope))
            stack.append(child)


def _walk_function(func, outer: set[str], module_names: set[str], problems: list,
                   path: Path) -> None:
    local = set(outer) | _params(func.args) | _collect_statements(func.body)
    known = local | module_names | BUILTINS
    _check_loads(func, known, problems, path, func.name)
    for nested in ast.walk(func):
        if isinstance(nested, (ast.FunctionDef, ast.AsyncFunctionDef)) and nested is not func:
            _walk_function(nested, local, module_names, problems, path)


def _walk_class(cls, module_names: set[str], problems: list, path: Path) -> None:
    """Класс: методы проверяем как функции, остальные операторы — в области класса."""
    class_names = module_names | _collect_statements(cls.body) | set()
    for item in cls.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _walk_function(item, set(), class_names, problems, path)
        elif isinstance(item, ast.ClassDef):
            _walk_class(item, class_names, problems, path)
        else:
            _check_loads(item, class_names | BUILTINS, problems, path, cls.name)


def check_file(path: Path) -> list[tuple[Path, int, str, str]]:
    """Возвращает список (файл, строка, имя, область) для неопределённых имён."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError as exc:
        return [(path, exc.lineno or 0, f"SyntaxError: {exc.msg}", "<module>")]
    module_names = _collect_statements(tree.body)
    problems: list[tuple[Path, int, str, str]] = []

    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _walk_function(stmt, set(), module_names, problems, path)
        elif isinstance(stmt, ast.ClassDef):
            _walk_class(stmt, module_names, problems, path)
        else:
            _check_loads(stmt, module_names | BUILTINS, problems, path, "<module>")
    return problems


def iter_sources(root: Path):
    for path in sorted(root.rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        yield path


def main(argv: list[str]) -> int:
    targets = [Path(arg) for arg in argv[1:]] or list(iter_sources(PROJECT_ROOT))
    total = 0
    for path in targets:
        for problem_path, line, name, scope in check_file(path):
            total += 1
            try:
                shown = problem_path.relative_to(PROJECT_ROOT)
            except ValueError:
                shown = problem_path
            print(f"{shown}:{line}: '{name}' не определено (область {scope})")
    if total:
        print(f"\nВсего проблем: {total}")
        return 1
    print("Неопределённых имён не найдено")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
