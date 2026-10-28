"""Юридический контур: документы, согласие перед меню, удаление ПДн."""
import asyncio
import re
import types
from unittest.mock import AsyncMock

import bot
import handlers.admin as admin
import handlers.menu as menu
import handlers.router as router
import models
from config import LEGAL_VERSION
from keyboards import kb_consent, kb_user_card
from utils import fsm

UID = 4242


def _run(coro):
    return asyncio.run(coro)


def _payloads(kb: dict) -> set:
    return {
        btn.get("payload") or btn.get("url") for row in kb["payload"]["buttons"]
        for btn in row
    }


def _consents(pd=True, offer=True, version=None) -> dict:
    return {
        "consent_pd_at": "2026-10-24" if pd else None,
        "consent_offer_at": "2026-10-24" if offer else None,
        "consent_version": version or LEGAL_VERSION,
        "deleted_at": None,
    }


# ==================== Документы ====================

def _legal_request(name: str):
    return types.SimpleNamespace(match_info={"doc": name})


def test_documents_are_served():
    for name, marker in (
        ("privacy", "Политика обработки персональных данных"),
        ("consent", "Согласие на обработку персональных данных"),
        ("offer", "Договор-оферта на оказание услуг"),
        ("index", "Документы бота"),
    ):
        resp = _run(bot.handle_legal_doc(_legal_request(name)))
        assert marker in resp.text
        assert resp.content_type == "text/html"


def test_offer_mentions_receipts_and_refunds():
    """Проверяющий ЮKassa ищет именно эти пункты — они должны быть в оферте."""
    html = _run(bot.handle_legal_doc(_legal_request("offer"))).text
    assert "Мой налог" in html
    assert "9-го числа" in html
    assert "Возврат денежных средств" in html
    assert "ЮKassa" in html


def test_privacy_names_bot_and_data():
    html = _run(bot.handle_legal_doc(_legal_request("privacy"))).text
    assert "чат-бот" in html.lower()
    assert "мессенджере MAX" in html
    assert "Ответном" not in html
    assert "не более 90 дней" in html, "срок хранения логов"


# ==================== Гайд для владельцев каналов ====================

def test_guide_is_served():
    resp = _run(bot.handle_guide(types.SimpleNamespace()))
    html = resp.text
    assert resp.content_type == "text/html"
    assert "Гайд для владельца канала" in html


def test_guide_is_written_simply_and_covers_key_steps():
    """Гайд для владельца: три шага подключения, модерация, платные разделы, проблемы."""
    html = _run(bot.handle_guide(types.SimpleNamespace())).text
    assert "Добавить бота в канал администратором" in html
    assert "Панель владельца" in html
    assert "✅ Одобрить" in html and "❌ Отклонить" in html
    assert "Платные разделы" in html
    assert "Если что-то не работает" in html
    assert "не ведёт диалоги между людьми" in html
    assert "Публичный канал или приватный" in html, "владелец должен знать про охват"


def test_new_owner_notification_has_guide_button(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "WEBHOOK_URL", "https://example.amvera.tech")
    monkeypatch.setattr(admin, "get_channel", lambda cid: {"title": "Барахолка"})
    sent = []
    api = AsyncMock()

    async def fake_service(api_, uid, text, keyboard=None, **_):
        sent.append((uid, text, keyboard))

    monkeypatch.setattr(admin.notify, "send_service", fake_service)

    _run(admin._notify_new_owner(api, 777, -100))

    assert sent, "владельцу уходит уведомление"
    uid, text, keyboard = sent[0]
    assert uid == 777 and "владельцем канала" in text
    urls = {
        btn.get("url") for row in keyboard["payload"]["buttons"] for btn in row
    }
    assert "https://example.amvera.tech/guide" in urls


def test_consent_callbacks_are_routed_to_menu(monkeypatch, fake_redis):
    """Регрессия: без маршрута consent: бот не пускал в себя — кнопки были «мёртвыми»."""
    monkeypatch.setattr(router, "_safe_upsert_user", lambda *a, **k: None)
    handled = []

    async def fake_consent(uid, api, msg_id, payload):
        handled.append(payload)

    monkeypatch.setattr(menu, "on_consent_callback", fake_consent)
    api = AsyncMock()
    fsm.clear(UID)

    for payload in ("consent:pd", "consent:offer", "consent:done"):
        _run(router.handle_callback(
            {"payload": payload, "user": {"user_id": UID}}, api
        ))

    assert handled == ["consent:pd", "consent:offer", "consent:done"]


def test_checkbox_toggles_change_labels(monkeypatch, fake_redis):
    """После нажатия галочка становится «☑️» — видно, что клик сработал."""
    monkeypatch.setattr(menu, "get_user_consents", lambda uid: _consents(pd=False, offer=False))
    monkeypatch.setattr(menu, "set_user_consent", lambda uid, kind, ver: None)
    api = AsyncMock()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-9")

    _run(menu.on_consent_callback(UID, api, "m-9", "consent:pd"))

    kb = api.update_message.await_args.kwargs["attachments"][0]
    labels = [btn["text"] for row in kb["payload"]["buttons"] for btn in row]
    assert any(t.startswith("☑️ Согласие") for t in labels)
    assert any(t.startswith("⬜ Условия") for t in labels), "второй пункт ещё не принят"


def test_checkbox_can_be_unchecked(monkeypatch, fake_redis):
    """Повторное нажатие снимает галочку: отзыв согласия должен быть доступен."""
    monkeypatch.setattr(menu, "get_user_consents", lambda uid: _consents(pd=True, offer=False))
    cleared = []
    monkeypatch.setattr(menu, "clear_user_consent", lambda uid, kind: cleared.append((uid, kind)))
    api = AsyncMock()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-10")

    _run(menu.on_consent_callback(UID, api, "m-10", "consent:pd"))

    assert cleared == [(UID, "pd")]
    kb = api.update_message.await_args.kwargs["attachments"][0]
    labels = [btn["text"] for row in kb["payload"]["buttons"] for btn in row]
    assert any(t.startswith("⬜ Согласие") for t in labels)


def test_webhook_does_not_answer_callbacks(monkeypatch, fake_redis):
    """MAX требует в `/answers` сообщение или уведомление — подтверждать нечем.

    Поэтому вебхук сразу ставит апдейт в очередь, а свой экран бот присылает правкой
    сообщения (раньше здесь был `POST /answers` и 400 на каждое нажатие).
    """
    import types as _types

    assert not hasattr(bot, "_ack_callback")
    monkeypatch.setattr(bot, "verify_webhook_request", lambda request: True)
    workers = AsyncMock()
    request = _types.SimpleNamespace(
        app={"workers": workers},
        json=AsyncMock(return_value={"callback": {"callback_id": "cb-1"}}),
    )

    resp = _run(bot.handle_webhook(request))

    assert resp.status == 200
    workers.submit.assert_called_once()


def test_moderator_memo_allows_posting_for_someone_else():
    """Объявление за другого человека и чужой телефон — норма, а не нарушение."""
    import types as _types

    html = _run(bot.handle_guide(_types.SimpleNamespace(path="/moderator-guide"))).text
    assert "номер чужого телефона" not in html
    assert "за другого человека" in html
    assert "не причина для отказа" in html
    assert "паспорт" in html, "документы по-прежнему проверяем"


def test_moderator_memo_is_served():
    """Короткая памятка для модераторов — отдельная страница."""
    import types as _types

    resp = _run(bot.handle_guide(_types.SimpleNamespace(path="/moderator-guide")))
    html = resp.text
    assert "Памятка модератора" in html
    assert "✅ Одобрить" in html and "❌ Отклонить" in html
    assert "Всегда пишите причину" in html
    assert "Чего не делать" in html


def test_guide_and_memo_are_different_pages():
    import types as _types

    owner = _run(bot.handle_guide(_types.SimpleNamespace(path="/guide"))).text
    memo = _run(bot.handle_guide(_types.SimpleNamespace(path="/moderator-guide"))).text
    assert "Гайд для владельца канала" in owner
    assert "Памятка модератора" in memo
    assert owner != memo


def test_main_menu_does_not_bypass_consent(monkeypatch, fake_redis):
    """Стартовое меню админу приходило в обход первого экрана и стирало его."""
    monkeypatch.setattr(menu, "has_full_consent", lambda uid, ver: False)
    monkeypatch.setattr(menu, "get_user_consents", lambda uid: {})
    api = AsyncMock()
    api.delete_message.return_value = True
    fsm.clear(UID)

    _run(menu.send_main_menu(UID, api, "♻️ Бот перезапущен", reset=True))

    text = api.send_message.await_args.kwargs["text"]
    assert text == menu.CONSENT_TEXT, "вместо меню — первый экран"
    kb = api.send_message.await_args.kwargs["attachments"][0]
    assert "consent:pd" in _payloads(kb)


def test_consent_check_fails_closed(monkeypatch):
    """Если согласие нельзя прочитать, в бот не пускаем (юридический риск)."""
    def boom(uid, ver):
        raise RuntimeError("БД недоступна")

    monkeypatch.setattr(menu, "has_full_consent", boom)
    assert menu.has_consent(UID) is False


def test_admin_can_reset_consent(monkeypatch, fake_redis):
    """Кнопка «Сбросить согласие» нужна, когда документы обновились."""
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    monkeypatch.setattr(admin, "get_user", lambda uid: {
        "user_id": uid, "username": "vasya", "consent_pd_at": "2026-10-24",
        "consent_offer_at": "2026-10-24", "deleted_at": None,
    })
    monkeypatch.setattr(admin, "list_pending_payments", lambda limit=10: [])
    monkeypatch.setattr(admin, "log_action", lambda *a, **k: None)
    cleared = []
    monkeypatch.setattr(admin, "clear_user_consent", lambda uid, kind: cleared.append(kind))
    api = AsyncMock()
    fsm.clear(1)
    fsm.set_msg_id(1, "a-1")

    _run(admin.on_callback(
        {"payload": f"admin_user_reset_consent:{UID}", "user": {"user_id": 1}}, api
    ))

    assert cleared == ["pd", "offer"]


def test_main_menu_after_consent(monkeypatch, fake_redis):
    monkeypatch.setattr(menu, "has_full_consent", lambda uid, ver: True)
    api = AsyncMock()
    api.delete_message.return_value = True
    fsm.clear(UID)

    _run(menu.send_main_menu(UID, api, "Выбери раздел:", reset=True))

    assert api.send_message.await_args.kwargs["text"] == "Выбери раздел:"


def test_document_buttons_do_not_look_like_checkboxes():
    """📄 на телефоне похож на пустой чекбокс — рядом с чекбоксами согласий путал."""
    from keyboards import kb_consent

    kb = kb_consent(False, False, "https://example.amtech")
    labels = [btn["text"] for row in kb["payload"]["buttons"] for btn in row]

    documents = [t for t in labels if t.startswith("📜")]
    assert len(documents) == 1, labels
    for label in documents:
        assert "📄" not in label
        assert not label.startswith(("⬜", "☑️"))


def test_unknown_document_is_404():
    import aiohttp.web as web
    from aiohttp import web as web_mod  # noqa: F401

    try:
        _run(bot.handle_legal_doc(_legal_request("../../etc/passwd")))
    except Exception as exc:  # web.HTTPNotFound
        assert getattr(exc, "status", None) == 404 or "NotFound" in type(exc).__name__
    else:
        raise AssertionError("ожидали 404")


# ==================== Согласие перед меню ====================

def test_consent_keyboard_has_two_separate_actions():
    """С 01.09.2025 согласие и акцепт оферты — разные действия (156-ФЗ)."""
    kb = kb_consent(False, False, "https://example.amvera.tech")
    payloads = _payloads(kb)
    assert "consent:pd" in payloads
    assert "consent:offer" in payloads
    assert "https://example.amvera.tech/legal" in payloads, "одна ссылка на документы"
    assert "https://example.amvera.tech/legal/privacy" not in payloads, (
        "три ссылки подряд путались с чекбоксами"
    )


def test_legal_index_lists_all_documents():
    """Страница /legal — меню выбора: все три документа на месте."""
    html = _run(bot.handle_legal_doc(_legal_request("index"))).text
    for href in ("/legal/privacy", "/legal/consent", "/legal/offer"):
        assert f'href="{href}"' in html


def test_each_document_returns_to_index():
    """В конце каждого документа — возврат к списку."""
    for name in ("privacy", "consent", "offer"):
        html = _run(bot.handle_legal_doc(_legal_request(name))).text
        assert 'href="/legal"' in html, f"{name}: нет ссылки на список документов"
        assert "Ко всем документам" in html


# ==================== Общий стиль документов ====================

def test_documents_use_shared_stylesheet():
    """Стили не дублируются по страницам: один файл на все документы."""
    for name in ("index", "privacy", "consent", "offer"):
        html = _run(bot.handle_legal_doc(_legal_request(name))).text
        assert 'href="/static/docs.css"' in html, f"{name}: нет общей таблицы стилей"
        assert "<style>" not in html, f"{name}: остались встроенные стили"


def test_guides_use_shared_stylesheet():
    for path in ("/guide", "/moderator-guide"):
        html = _run(bot.handle_guide(types.SimpleNamespace(path=path))).text
        assert 'href="/static/docs.css"' in html, f"{path}: нет общей таблицы стилей"
        assert "<style>" not in html, f"{path}: остались встроенные стили"


def test_shared_stylesheet_is_served():
    resp = _run(bot.handle_shared_static(
        types.SimpleNamespace(match_info={"file": "docs.css"})
    ))
    assert resp.status == 200
    assert resp.content_type == "text/css"
    assert "--md-primary: #5b2bd6" in resp.text, "палитра мини-приложения"


def test_shared_static_serves_only_known_files():
    """Маршрут не должен отдавать произвольные файлы из static/."""
    for name in ("../bot.py", "guide.html", ""):
        try:
            _run(bot.handle_shared_static(
                types.SimpleNamespace(match_info={"file": name})
            ))
        except Exception as exc:
            assert getattr(exc, "status", None) == 404 or "NotFound" in type(exc).__name__
        else:
            raise AssertionError(f"ожидали 404 для {name!r}")


def test_tables_are_mobile_friendly():
    """Таблицы на телефоне разъезжались: теперь строка — карточка с подписями."""
    for name in ("privacy", "offer"):
        html = _run(bot.handle_legal_doc(_legal_request(name))).text
        cells = re.findall(r"<td[^>]*>", html)
        assert cells, f"{name}: таблица должна остаться"
        assert all("data-label=" in cell for cell in cells), (
            f"{name}: у каждой ячейки должна быть подпись колонки"
        )
        assert "<thead>" in html, f"{name}: шапка таблицы должна быть в thead"

    guide = _run(bot.handle_guide(types.SimpleNamespace(path="/moderator-guide"))).text
    cells = re.findall(r"<td[^>]*>", guide)
    assert cells
    assert all("data-label=" in cell for cell in cells), "памятка модератора"
    assert "<thead>" in guide, "шапка таблицы должна быть в thead"


def test_stylesheet_turns_tables_into_cards_on_phone():
    css = _run(bot.handle_shared_static(
        types.SimpleNamespace(match_info={"file": "docs.css"})
    )).text
    assert "@media (max-width: 700px)" in css
    assert "attr(data-label)" in css
    assert "thead { display: none; }" in css, "иначе шапка рвётся на буквы"


def test_bot_started_shows_gate_instead_of_menu(monkeypatch, fake_redis):
    monkeypatch.setattr(menu, "has_full_consent", lambda uid, ver: False)
    monkeypatch.setattr(menu, "get_user_consents", lambda uid: {})
    api = AsyncMock()
    api.delete_message.return_value = True
    fsm.clear(UID)

    _run(menu.on_bot_started({"user": {"user_id": UID}}, api))

    text = api.send_message.await_args.kwargs["text"]
    assert "согласие на обработку персональных данных" in text.lower()
    kb = api.send_message.await_args.kwargs["attachments"][0]
    assert "consent:pd" in _payloads(kb) and "consent:offer" in _payloads(kb)


def test_bot_started_after_consent_shows_menu(monkeypatch, fake_redis):
    monkeypatch.setattr(menu, "has_full_consent", lambda uid, ver: True)
    api = AsyncMock()
    api.delete_message.return_value = True
    fsm.clear(UID)

    _run(menu.on_bot_started({"user": {"user_id": UID}}, api))

    text = api.send_message.await_args.kwargs["text"]
    assert "Привет" in text


def test_pressing_pd_records_consent(monkeypatch, fake_redis):
    saved = []
    monkeypatch.setattr(menu, "set_user_consent",
                        lambda uid, kind, ver: saved.append((uid, kind, ver)))
    monkeypatch.setattr(menu, "get_user_consents", lambda uid: {})
    api = AsyncMock()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-1")

    _run(menu.on_consent_callback(UID, api, "m-1", "consent:pd"))

    assert saved == [(UID, "pd", LEGAL_VERSION)]


def test_offer_acceptance_is_separate_from_consent(monkeypatch, fake_redis):
    saved = []
    monkeypatch.setattr(menu, "set_user_consent",
                        lambda uid, kind, ver: saved.append(kind))
    monkeypatch.setattr(menu, "get_user_consents", lambda uid: _consents(pd=True, offer=False))
    api = AsyncMock()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-2")

    _run(menu.on_consent_callback(UID, api, "m-2", "consent:offer"))

    assert saved == ["offer"]


def test_done_without_both_confirmations_does_not_open_menu(monkeypatch, fake_redis):
    monkeypatch.setattr(menu, "get_user_consents", lambda uid: _consents(pd=True, offer=False))
    warnings = []

    async def fake_warning(api, uid, text):
        warnings.append(text)

    monkeypatch.setattr("utils.notify.send_warning", fake_warning)
    api = AsyncMock()
    fsm.clear(UID)
    fsm.set_msg_id(UID, "m-3")

    _run(menu.on_consent_callback(UID, api, "m-3", "consent:done"))

    assert warnings and "оба подтверждения" in warnings[0]


def test_done_with_both_confirmations_opens_menu(monkeypatch, fake_redis):
    monkeypatch.setattr(menu, "get_user_consents", lambda uid: _consents())
    called = []

    async def fake_menu(uid, api, text, reset=False):
        called.append(text)

    monkeypatch.setattr(menu, "send_main_menu", fake_menu)
    api = AsyncMock()
    fsm.clear(UID)

    _run(menu.on_consent_callback(UID, api, "m-4", "consent:done"))

    assert called, "после двух подтверждений показываем меню"


def test_message_before_consent_does_not_run_scenarios(monkeypatch, fake_redis):
    monkeypatch.setattr(menu, "has_full_consent", lambda uid, ver: False)
    monkeypatch.setattr(menu, "get_user_consents", lambda uid: {})
    called = []
    monkeypatch.setattr(router, "_safe_upsert_user", lambda *a, **k: None)
    monkeypatch.setattr(router, "module_by_state", lambda state: "seller")

    api = AsyncMock()
    fsm.clear(UID)

    _run(router.handle_message(
        {"sender": {"user_id": UID}, "body": {"text": "Продам гараж"}}, api
    ))

    sent = api.send_message.await_args.kwargs["text"]
    assert "согласие" in sent.lower()
    assert called == []


# ==================== Удаление ПДн и блокировка ====================

def test_user_card_offers_deletion_and_block():
    payloads = _payloads(kb_user_card(10, is_blocked=False))
    assert "admin_user_forget:10" in payloads
    assert "admin_user_block:10" in payloads

    deleted = _payloads(kb_user_card(10, is_blocked=False, deleted=True))
    assert "admin_user_forget:10" not in deleted, "повторно удалять нечего"


def test_forget_user_removes_data_and_notifies(monkeypatch, fake_redis):
    monkeypatch.setattr(admin, "is_admin", lambda uid: True)
    removed = []
    monkeypatch.setattr(
        admin, "delete_user_data",
        lambda uid: removed.append(uid) or {
            "listings": 2, "photos": 5, "dialogs": 1, "messages": 7,
        },
    )
    logged = []
    monkeypatch.setattr(admin, "log_action", lambda *a, **k: logged.append(a))
    monkeypatch.setattr(admin, "get_user", lambda uid: {"user_id": uid, "username": "vasya"})
    monkeypatch.setattr(admin, "list_pending_payments", lambda limit=10: [])
    api = AsyncMock()
    fsm.clear(1)
    fsm.set_msg_id(1, "a-1")

    _run(admin._forget_user(1, api, "a-1", UID))

    assert removed == [UID]
    assert any(a[1] == "user_forget" for a in logged)
    notified = [c for c in api.send_message.await_args_list
                if c.kwargs.get("user_id") == UID]
    assert notified and "удалены" in notified[0].kwargs["text"]


def test_delete_user_data_clears_personal_fields(monkeypatch):
    """Проверяем SQL-шаги: имя, объявления, фото, переписка — и отметка удаления."""
    calls = []

    class Cur:
        rowcount = 1

        def execute(self, sql, params=None):
            calls.append((" ".join(str(sql).split()), params))

        def fetchone(self):
            return None

    class Ctx:
        def __enter__(self):
            return Cur()

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(models, "db_cursor", lambda: Ctx())

    removed = models.delete_user_data(UID)

    statements = " ".join(c[0] for c in calls)
    assert "DELETE FROM messages" in statements
    assert "DELETE FROM listing_photos" in statements
    assert "UPDATE listings" in statements
    assert "username = NULL" in statements
    assert "deleted_at = NOW()" in statements
    assert removed["listings"] == 1
