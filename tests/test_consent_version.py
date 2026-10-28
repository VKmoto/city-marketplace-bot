"""Согласие после смены редакции документов.

Живая ситуация: владелец канала прошёл согласие, документы обновились (редакция
2026-10-25), и в панели вдруг открылся первый экран с **уже отмеченными** галочками,
но «Далее» не пускало, а нажатие на галочку её снимало. Причина: отметки показывались
по факту нажатия когда-то, без учёта редакции.
"""
import asyncio
from unittest.mock import AsyncMock

import handlers.menu as menu
from keyboards import kb_consent
from utils import fsm

UID = 909


def _run(coro):
    return asyncio.run(coro)


def _consents(version: str, pd: bool = True, offer: bool = True) -> dict:
    return {
        "consent_pd_at": "2026-10-24T10:00:00" if pd else None,
        "consent_offer_at": "2026-10-24T10:00:00" if offer else None,
        "consent_version": version,
    }


def _labels(kb) -> list[str]:
    return [b["text"] for row in kb["payload"]["buttons"] for b in row]


# ==================== Состояние галочек ====================

def test_actual_consent_is_shown_checked(monkeypatch):
    monkeypatch.setattr(menu, "get_user_consents",
                        lambda uid: _consents(menu.LEGAL_VERSION))

    pd_done, offer_done, outdated = menu.consent_state(UID)

    assert (pd_done, offer_done, outdated) == (True, True, False)


def test_outdated_consent_is_shown_unchecked(monkeypatch):
    """Иначе человек видит «всё отмечено», а бот не пускает — и непонятно почему."""
    monkeypatch.setattr(menu, "get_user_consents", lambda uid: _consents("2026-10-24"))

    pd_done, offer_done, outdated = menu.consent_state(UID)

    assert (pd_done, offer_done, outdated) == (False, False, True)


def test_empty_consents_are_not_outdated(monkeypatch):
    monkeypatch.setattr(menu, "get_user_consents",
                        lambda uid: _consents("", pd=False, offer=False))

    assert menu.consent_state(UID) == (False, False, False)


# ==================== Экран первого входа ====================

def test_gate_explains_document_update(monkeypatch, fake_redis):
    monkeypatch.setattr(menu, "get_user_consents", lambda uid: _consents("2026-10-24"))
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "m-1"}}}
    fsm.clear(UID)

    _run(menu.show_consent_gate(UID, api))

    text = api.send_message.await_args.kwargs["text"]
    assert "Документы обновились" in text
    kb = api.send_message.await_args.kwargs["attachments"][0]
    labels = _labels(kb)
    assert any(label.startswith("⬜ Согласие") for label in labels)
    assert any(label.startswith("⬜ Условия") for label in labels)


def test_gate_without_outdated_has_no_note(monkeypatch, fake_redis):
    monkeypatch.setattr(menu, "get_user_consents",
                        lambda uid: _consents(menu.LEGAL_VERSION, pd=False, offer=False))
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "m-2"}}}
    fsm.clear(UID)

    _run(menu.show_consent_gate(UID, api))

    assert "Документы обновились" not in api.send_message.await_args.kwargs["text"]


def test_checkbox_marks_consent_when_version_outdated(monkeypatch, fake_redis):
    """Нажатие по пустому квадрату подтверждает новую редакцию этого пункта."""
    monkeypatch.setattr(menu, "get_user_consents", lambda uid: _consents("2026-10-24"))
    written = []
    monkeypatch.setattr(menu, "set_user_consent",
                        lambda uid, kind, version: written.append((kind, version)))
    cleared = []
    monkeypatch.setattr(menu, "clear_user_consent",
                        lambda uid, kind: cleared.append(kind))
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)

    _run(menu.on_consent_callback(UID, api, "m-3", "consent:pd"))

    assert written == [("pd", menu.LEGAL_VERSION)]
    # Вторую галочку не трогаем: согласие и оферта независимы
    assert cleared == []
    labels = _labels(api.update_message.await_args.kwargs["attachments"][0])
    assert any(label.startswith("☑️ Согласие") for label in labels)
    assert any(label.startswith("⬜ Условия") for label in labels)


def test_checkbox_unchecks_only_actual_consent(monkeypatch, fake_redis):
    monkeypatch.setattr(menu, "get_user_consents",
                        lambda uid: _consents(menu.LEGAL_VERSION))
    cleared = []
    monkeypatch.setattr(menu, "clear_user_consent",
                        lambda uid, kind: cleared.append(kind))
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "m-4"}}}
    fsm.clear(UID)

    _run(menu.on_consent_callback(UID, api, "m-4", "consent:pd"))

    assert cleared == ["pd"], "снять можно только действующее согласие"


def test_next_after_both_actions_lets_in(monkeypatch, fake_redis):
    """После повторного подтверждения обеих отметок «Далее» пускает в меню."""
    state = {"pd_version": "2026-10-24", "offer_version": "2026-10-24",
             "pd": True, "offer": True}

    def consents(uid):
        return {
            "consent_pd_at": "x" if state["pd"] else None,
            "consent_offer_at": "x" if state["offer"] else None,
            "consent_pd_version": state["pd_version"],
            "consent_offer_version": state["offer_version"],
        }

    def set_consent(uid, kind, version):
        state[f"{kind}_version"] = version
        state[kind] = True

    monkeypatch.setattr(menu, "get_user_consents", consents)
    monkeypatch.setattr(menu, "set_user_consent", set_consent)
    monkeypatch.setattr(menu, "clear_user_consent",
                        lambda uid, kind: state.__setitem__(kind, False))
    monkeypatch.setattr(menu, "has_full_consent",
                        lambda uid, version: state["pd"] and state["offer"]
                        and state["pd_version"] >= version
                        and state["offer_version"] >= version)
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "m-5"}}}
    api.update_message.return_value = True
    fsm.clear(UID)

    _run(menu.on_consent_callback(UID, api, "m-5", "consent:pd"))
    _run(menu.on_consent_callback(UID, api, "m-5", "consent:offer"))

    assert menu.has_consent(UID) is True


def test_checkbox_can_be_toggled_any_number_of_times(monkeypatch, fake_redis):
    """Требование владельца: галочка ставится и снимается сколько угодно раз."""
    state = {"pd": False}
    monkeypatch.setattr(menu, "get_user_consents", lambda uid: {
        "consent_pd_at": "x" if state["pd"] else None,
        "consent_pd_version": menu.LEGAL_VERSION if state["pd"] else None,
        "consent_offer_at": None,
        "consent_offer_version": None,
    })
    monkeypatch.setattr(menu, "set_user_consent",
                        lambda uid, kind, version: state.__setitem__("pd", True))
    monkeypatch.setattr(menu, "clear_user_consent",
                        lambda uid, kind: state.__setitem__("pd", False))
    api = AsyncMock()
    api.update_message.return_value = True
    fsm.clear(UID)

    labels = []
    for _ in range(3):  # поставить, снять, поставить
        _run(menu.on_consent_callback(UID, api, "m-6", "consent:pd"))
        labels.append(_labels(api.update_message.await_args.kwargs["attachments"][0]))

    def box(label_list):
        return next(
            t for t in label_list
            if t.startswith("⬜ Согласие") or t.startswith("☑️ Согласие")
        )

    assert box(labels[0]).startswith("☑️")
    assert box(labels[1]).startswith("⬜")
    assert box(labels[2]).startswith("☑️")
    assert state["pd"] is True


def test_save_failure_is_reported(monkeypatch, fake_redis):
    """Сбой базы не должен выглядеть как «галочка не ставится» молча."""
    monkeypatch.setattr(menu, "get_user_consents",
                        lambda uid: _consents(menu.LEGAL_VERSION, pd=False, offer=False))

    def boom(uid, kind, version):
        raise RuntimeError("база недоступна")

    monkeypatch.setattr(menu, "set_user_consent", boom)
    api = AsyncMock()
    api.send_message.return_value = {"message": {"body": {"mid": "w-1"}}}
    fsm.clear(UID)

    _run(menu.on_consent_callback(UID, api, None, "consent:pd"))

    text = api.send_message.await_args.kwargs["text"]
    assert "не удалось" in text.lower()


def test_keyboard_shows_one_documents_link():
    """Одна кнопка «Ознакомиться с документами» → страница со списком документов."""
    kb = kb_consent(False, False, "https://example.amtech")
    labels = _labels(kb)
    assert sum(1 for label in labels if label.startswith("📜")) == 1
