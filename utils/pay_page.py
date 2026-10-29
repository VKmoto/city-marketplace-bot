"""Страница возврата после оплаты — в оформлении мини-приложения.

ЮKassa возвращает человека в системный браузер, то есть на «чужой» сайт. Если эта
страница выглядит иначе, чем приложение, после оплаты возникает ощущение, что деньги
увели не туда. Поэтому здесь те же токены, что в `miniapp/app.css`: Material 3,
фиолетовый primary на тёплой бумажной подложке, скруглённые карточки и кнопка-пилюля.

Страница самодостаточна (стили внутри), потому что отдаётся из вебхука на домене бота
и не должна зависеть от статики, которую могут не закешировать.

Кроме «оплата прошла», здесь же живёт **почта для чека**: чек НПД формируется в «Мой
налог» вручную, и без адреса его некуда отправить. Поле необязательное — платёж уже
прошёл, и человек ничего не должен.
"""
from html import escape

# Палитра один в один с miniapp/app.css
_PRIMARY = "#5b2bd6"
_SURFACE = "#fff0f2"
_ON_SURFACE = "#201a1b"
_ON_SURFACE_VARIANT = "#524345"
_ON_SURFACE_FAINT = "#7a6b6d"
_PRIMARY_CONTAINER = "#e7deff"
_ERROR = "#b3261e"
_ERROR_CONTAINER = "#f9dedc"
_CORNER_XL = "28px"
_CORNER_M = "16px"
_CORNER_FULL = "999px"
_ELEV_1 = "0 1px 2px rgba(0,0,0,.16), 0 1px 3px 1px rgba(0,0,0,.08)"

_CSS = f"""
:root {{ color-scheme: light; }}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; padding: 24px 20px 32px; background: {_SURFACE}; color: {_ON_SURFACE};
  font-family: Roboto, system-ui, -apple-system, "Segoe UI", sans-serif;
  font-size: 15px; line-height: 24px;
  min-height: 100vh; display: flex; flex-direction: column; align-items: center;
}}
.wrap {{ width: 100%; max-width: 420px; }}
.brand {{ margin: 8px 0 16px; font-size: 20px; line-height: 28px; font-weight: 700; }}
.card {{
  background: #ffffff; border-radius: {_CORNER_XL}; padding: 24px 20px 20px;
  box-shadow: {_ELEV_1};
}}
.card--mail {{ margin-top: 12px; }}
.icon {{
  width: 56px; height: 56px; border-radius: {_CORNER_FULL}; display: grid;
  place-items: center; font-size: 28px; line-height: 1; margin-bottom: 16px;
  background: {_PRIMARY_CONTAINER};
}}
.icon--fail {{ background: {_ERROR_CONTAINER}; }}
h1 {{ margin: 0 0 8px; font-size: 24px; line-height: 32px; font-weight: 700; }}
h2 {{ margin: 0 0 6px; font-size: 17px; line-height: 24px; font-weight: 600; }}
.text {{ margin: 0 0 20px; color: {_ON_SURFACE_VARIANT}; }}
.btn {{
  display: flex; align-items: center; justify-content: center;
  min-height: 48px; padding: 0 20px; border-radius: {_CORNER_FULL};
  background: {_PRIMARY}; color: #ffffff; text-decoration: none;
  font-size: 15px; font-weight: 500; letter-spacing: .1px;
  border: 0; width: 100%; cursor: pointer;
}}
.btn:active {{ opacity: .9; }}
.btn--quiet {{
  background: {_PRIMARY_CONTAINER}; color: {_ON_SURFACE}; margin-top: 12px;
}}
.label {{
  display: block; margin: 0 0 6px; color: {_ON_SURFACE_VARIANT};
  font-size: 13px; line-height: 18px;
}}
.field {{
  width: 100%; min-height: 48px; padding: 0 14px; border-radius: {_CORNER_M};
  border: 1px solid {_ON_SURFACE_FAINT}; background: #ffffff; color: {_ON_SURFACE};
  font-size: 16px; font-family: inherit;
}}
.field:focus {{ outline: 2px solid {_PRIMARY}; outline-offset: 1px; border-color: {_PRIMARY}; }}
.field-hint {{ margin: 6px 0 14px; color: {_ON_SURFACE_FAINT}; font-size: 13px; line-height: 18px; }}
.field-error {{
  margin: 0 0 12px; padding: 10px 12px; border-radius: {_CORNER_M};
  background: {_ERROR_CONTAINER}; color: {_ERROR}; font-size: 13px; line-height: 18px;
}}
.saved {{ margin: 0 0 12px; font-weight: 500; }}
.link {{
  display: block; text-align: center; margin-top: 14px;
  color: {_PRIMARY}; text-decoration: none; font-size: 14px; font-weight: 500;
}}
.hint {{ margin: 16px 0 0; color: {_ON_SURFACE_FAINT}; font-size: 13px; line-height: 18px; }}
.foot {{ margin: 16px 2px 0; color: {_ON_SURFACE_FAINT}; font-size: 13px; }}
"""


def _page(*, title: str, icon: str, icon_class: str, body: str) -> str:
    return (
        "<!DOCTYPE html><html lang='ru'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{escape(title)}</title>"
        f"<style>{_CSS}</style></head><body><main class='wrap'>"
        "<p class='brand'>Барахолка</p>"
        f"{body}"
        "<p class='foot'>Эту страницу можно закрыть.</p>"
        "</main></body></html>"
    )


def _primary_button(link: str, label: str) -> str:
    if not link:
        return '<p class="text">Вернитесь в приложение MAX вручную.</p>'
    return (
        f'<a class="btn" href="{escape(link, quote=True)}">{escape(label)}</a>'
    )


def _secondary_link(link: str, label: str) -> str:
    if not link:
        return ""
    return f'<a class="link" href="{escape(link, quote=True)}">{escape(label)}</a>'


def _email_form(payment_id: int, token: str, email: str, error: str) -> str:
    """Форма «почта для чека»: поле необязательное, но формат проверяем."""
    error_html = f'<p class="field-error">{escape(error)}</p>' if error else ""
    return (
        "<section class='card card--mail'>"
        "<h2>Чек на почту</h2>"
        "<p class='text'>Оставьте адрес — пришлём чек по этому платежу. "
        "Это необязательно: услуга уже включена.</p>"
        f"{error_html}"
        "<form method='post' action='/pay/email'>"
        f"<input type='hidden' name='p' value='{int(payment_id)}'>"
        f"<input type='hidden' name='t' value='{escape(token, quote=True)}'>"
        "<label class='label' for='email'>Электронная почта</label>"
        "<input class='field' id='email' name='email' type='email' "
        "inputmode='email' autocomplete='email' maxlength='100' required "
        f"placeholder='name@mail.ru' value='{escape(email, quote=True)}'>"
        "<p class='field-hint'>Проверьте адрес: на него придёт чек из «Мой налог».</p>"
        "<button class='btn' type='submit'>Сохранить почту</button>"
        "</form></section>"
    )


def render_pay_page(
    *,
    ok: bool,
    app_link: str = "",
    bot_link: str = "",
    payment_id: int = 0,
    payment_token: str = "",
    email: str = "",
    email_error: str = "",
) -> str:
    """HTML страницы «оплата прошла / не прошла» в стиле мини-приложения."""
    if ok:
        title = "Оплата получена"
        text = (
            "Платёж прошёл. Откройте «Мои объявления» — услуга уже включена: "
            "выделенное объявление стоит первым в каталоге."
        )
        icon, icon_class = "✅", "icon"
        primary_link, primary_label = app_link, "Открыть «Мои объявления»"
        hint = "Услуга включается автоматически — обычно это занимает несколько секунд."
        mail_form = ""
        if payment_id and payment_token:
            mail_form = _email_form(payment_id, payment_token, email, email_error)
    else:
        title = "Оплата не завершена"
        text = (
            "Платёж не прошёл, деньги не списаны. Вернитесь в приложение и попробуйте "
            "ещё раз — или выберите другой способ оплаты."
        )
        icon, icon_class = "⚠️", "icon icon--fail"
        primary_link, primary_label = app_link, "Вернуться в приложение"
        hint = (
            "Если деньги всё же списались, услуга включится автоматически: "
            "обновите «Мои объявления» через минуту."
        )
        mail_form = ""

    body = (
        f"<section class='card'><div class='{icon_class}' aria-hidden='true'>{icon}</div>"
        f"<h1>{escape(title)}</h1><p class='text'>{escape(text)}</p>"
        f"{_primary_button(primary_link, primary_label)}"
        f"{_secondary_link(bot_link, 'Открыть бота MAX')}"
        f"<p class='hint'>{escape(hint)}</p></section>"
        f"{mail_form}"
    )
    return _page(title=title, icon=icon, icon_class=icon_class, body=body)


def render_bad_link(*, app_link: str = "", bot_link: str = "") -> str:
    """Ссылка не подошла: чужая подпись или заявки уже нет.

    Тем же ответом закрываем и попытку подставить чужой платёж: человеку не нужно
    знать, существует ли эта заявка.
    """
    body = (
        "<section class='card'><div class='icon icon--fail' aria-hidden='true'>⚠️</div>"
        "<h1>Ссылка не подходит</h1>"
        "<p class='text'>Похоже, ссылка устарела или скопирована не целиком. "
        "Откройте «Мои объявления» в приложении — там видно все ваши оплаты.</p>"
        f"{_primary_button(app_link, 'Открыть «Мои объявления»')}"
        f"{_secondary_link(bot_link, 'Открыть бота MAX')}</section>"
    )
    return _page(title="Ссылка не подходит", icon="⚠️", icon_class="icon", body=body)


def render_email_saved(*, email: str, app_link: str = "", bot_link: str = "") -> str:
    """Подтверждение: почта для чека сохранена."""
    body = (
        "<section class='card'><div class='icon' aria-hidden='true'>📧</div>"
        "<h1>Почта сохранена</h1>"
        f"<p class='saved'>{escape(email)}</p>"
        "<p class='text'>Пришлём сюда чек, когда сформируем его в приложении "
        "«Мой налог». Услуга уже включена — чек приходит отдельно от неё.</p>"
        f"{_primary_button(app_link, 'Открыть «Мои объявления»')}"
        f"{_secondary_link(bot_link, 'Открыть бота MAX')}"
        "<p class='hint'>Пришлём чек на этот адрес — обычно в течение месяца, "
        "вместе с чеками по другим оплатам.</p></section>"
    )
    return _page(title="Почта сохранена", icon="📧", icon_class="icon", body=body)
