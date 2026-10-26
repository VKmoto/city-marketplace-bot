"""Статическая проверка: уведомления не должны уходить «вечными» сообщениями.

Причина проверки — живые баги: несколько уведомлений отправлялись прямым
`api.send_message`, не регистрировались как сервисные и оставались в чате навсегда.
Теперь любой прямой вызов в обработчиках — ошибка, кроме явно разрешённых мест.

Разрешённые места (`ALLOWED`) — там, где сообщение должно остаться в чате:
подтверждение удаления персональных данных, счёт с кнопкой «Оплатить», уведомление
владельцу о тихом режиме модератора. У месячного отчёта админу то же самое.

Запускается и в тестах, и в CI: `python tools/check_ephemeral.py`.
"""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Файлы, где прямой `api.send_message` допустим, с причиной.
ALLOWED: dict[str, str] = {
    "utils/notify.py": "сам модуль уведомлений: здесь и создаются плашки",
    "utils/common.py": "низкоуровневые помощники экранов (render/send_new)",
    "handlers/publishing.py": "счёт на оплату с кнопкой — это действие, а не плашка",
    "bot.py": "вебхуки и служебные отправки вне обработчиков экранов",
}

# Функции, где отправка осознанно постоянная (проверяется по имени функции).
ALLOWED_FUNCTIONS: dict[str, str] = {
    "handlers/admin.py::_forget_user": "подтверждение удаления данных — доказательство",
    "handlers/admin.py::handle_payment_notification": "ответ платёжному провайдеру",
}

TARGET_DIRS = ("handlers", "utils")


class _SendVisitor(ast.NodeVisitor):
    def __init__(self):
        self.found: list[tuple[int, str]] = []
        self.funcs: list[str] = []

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.funcs.append(node.name)
        self.generic_visit(node)
        self.funcs.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "send_message":
            owner = func.value
            # Интересует только api.send_message(...), а не client.send_message(...)
            if isinstance(owner, ast.Name) and owner.id in {"api", "max_api", "client"}:
                self.found.append((node.lineno, self.funcs[-1] if self.funcs else "<module>"))
        self.generic_visit(node)


def check(root: Path = ROOT) -> list[str]:
    problems: list[str] = []
    for folder in TARGET_DIRS:
        for path in sorted((root / folder).glob("*.py")):
            rel = path.relative_to(root).as_posix()
            if rel in ALLOWED:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            visitor = _SendVisitor()
            visitor.visit(tree)
            for lineno, func_name in visitor.found:
                key = f"{rel}::{func_name}"
                if key in ALLOWED_FUNCTIONS:
                    continue
                problems.append(
                    f"{rel}:{lineno} — прямой api.send_message в {func_name}(): "
                    "используйте notify.send_warning/send_service, чтобы сообщение "
                    "удалялось при следующем действии"
                )
    return problems


def main() -> int:
    problems = check()
    if problems:
        print("Найдены «вечные» уведомления:")
        for line in problems:
            print(f"  {line}")
        return 1
    print("Прямых уведомлений мимо notify не найдено")
    return 0


if __name__ == "__main__":
    sys.exit(main())
