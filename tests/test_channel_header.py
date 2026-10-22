"""Шапка канала: кнопки ведут в бота, а не присылают колбэк."""
from keyboards import kb_channel_card, kb_channel_header


def _buttons(kb):
    return kb["payload"]["buttons"]


# ==================== Клавиатура шапки ====================

def test_header_buttons_are_links_to_bot():
    kb = kb_channel_header("https://max.ru/se13998976_bot")
    buttons = _buttons(kb)
    assert buttons[0][0]["type"] == "link"
    assert buttons[0][0]["url"] == "https://max.ru/se13998976_bot"
    assert buttons[1][0]["url"] == "https://max.ru/se13998976_bot"


def test_header_falls_back_to_callbacks_without_link():
    kb = kb_channel_header("")
    buttons = _buttons(kb)
    assert buttons[0][0]["type"] == "callback"
    assert buttons[0][0]["payload"] == "seller_start"


# ==================== Карточка канала ====================

def test_channel_card_buttons():
    payloads = [b["payload"] for row in _buttons(kb_channel_card(7, False)) for b in row]
    assert payloads == [
        "admin_ch_toggle:7",
        "admin_ch_ren:7",
        "admin_ch_owner:7",
        "admin_ch_del:7",
        "admin_channels",
    ]


def test_channel_card_has_no_diagnostic_buttons():
    """«Обновить шапку» и «Тест кнопок» больше не нужны."""
    labels = [b["text"] for row in _buttons(kb_channel_card(7, False)) for b in row]
    assert not any("Обновить шапку" in t for t in labels)
    assert not any("Тест кнопок" in t for t in labels)
