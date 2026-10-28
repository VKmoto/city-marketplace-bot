"""Страница возврата после оплаты — в оформлении мини-приложения.

ЮKassa возвращает человека в системный браузер, то есть на «чужой» сайт. Если эта
страница выглядит иначе, чем приложение, после оплаты возникает ощущение, что деньги
увели не туда. Поэтому здесь те же токены, что в `miniapp/app.css`: Material 3,
фиолетовый primary на тёплой бумажной подложке, скруглённые карточки и кнопка-пилюля.

Страница самодостаточна (стили внутри), потому что отдаётся из вебхука на домене бота
и не должна зависеть от статики, которую могут не закешировать.
"""
from html import escape

# Палитра один в один с miniapp/app.css
_PRIMARY = "#5b2bd6"
_SURFACE = "#fff0f2"
_ON_SURFACE = "#201a1b"
_ON_SURFACE_VARIANT = "#524345"
_ON_SURFACE_FAINT = "#7a6b6d"
_PRIMARY_CONTAINER = "#e7deff"
_CORNER_XL = "28px"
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
.icon {{
  width: 56px; height: 56px; border-radius: {_CORNER_FULL}; display: grid;
  place-items: center; font-size: 28px; line-height: 1; margin-bottom: 16px;
  background: {_PRIMARY_CONTAINER};
}}
.icon--fail {{ background: #f9dedc; }}
h1 {{ margin: 0 0 8px; font-size: 24px; line-height: 32px; font-weight: 700; }}
.text {{ margin: 0 0 20px; color: {_ON_SURFACE_VARIANT}; }}
.btn {{
  display: flex; align-items: center; justify-content: center;
  min-height: 48px; padding: 0 20px; border-radius: {_CORNER_FULL};
  background: {_PRIMARY}; color: #ffffff; text-decoration: none;
  font-size: 15px; font-weight: 500; letter-spacing: .1px;
}}
.btn:active {{ opacity: .9; }}
.link {{
  display: block; text-align: center; margin-top: 14px;
  color: {_PRIMARY}; text-decoration: none; font-size: 14px; font-weight: 500;
}}
.hint {{ margin: 16px 0 0; color: {_ON_SURFACE_FAINT}; font-size: 13px; line-height: 18px; }}
.foot {{ margin: 16px 2px 0; color: {_ON_SURFACE_FAINT}; font-size: 13px; }}
"""


def render_pay_page(
    *, ok: bool, app_link: str = "", bot_link: str = ""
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
        secondary_link, secondary_label = bot_link, "Открыть бота MAX"
        hint = "Услуга включается автоматически — обычно это занимает несколько секунд."
    else:
        title = "Оплата не завершена"
        text = (
            "Платёж не прошёл, деньги не списаны. Вернитесь в приложение и попробуйте "
            "ещё раз — или выберите другой способ оплаты."
        )
        icon, icon_class = "⚠️", "icon icon--fail"
        primary_link, primary_label = app_link, "Вернуться в приложение"
        secondary_link, secondary_label = bot_link, "Открыть бота MAX"
        hint = (
            "Если деньги всё же списались, услуга включится автоматически: "
            "обновите «Мои объявления» через минуту."
        )

    if primary_link:
        action = (
            f'<a class="btn" href="{escape(primary_link, quote=True)}">'
            f"{escape(primary_label)}</a>"
        )
    else:
        action = '<p class="text">Вернитесь в приложение MAX вручную.</p>'
    extra = (
        f'<a class="link" href="{escape(secondary_link, quote=True)}">'
        f"{escape(secondary_label)}</a>"
        if secondary_link
        else ""
    )
    return (
        "<!DOCTYPE html><html lang='ru'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{escape(title)}</title>"
        f"<style>{_CSS}</style></head><body><main class='wrap'>"
        "<p class='brand'>Барахолка</p>"
        f"<section class='card'><div class='{icon_class}' aria-hidden='true'>{icon}</div>"
        f"<h1>{escape(title)}</h1><p class='text'>{escape(text)}</p>"
        f"{action}{extra}"
        f"<p class='hint'>{escape(hint)}</p></section>"
        "<p class='foot'>Эту страницу можно закрыть.</p>"
        "</main></body></html>"
    )
