# Доступ к GitHub по токену (без графических окон)

Локальный git уже настроен: стоит MinGit, а диспетчер учётных данных —
**Git Credential Manager** (входит в MinGit). Токен будет храниться в защищённом
хранилище Windows, а не в файлах проекта и не в `.git/config`.

## Что уже сделано

- git установлен: `C:\Users\vkmot\AppData\Local\Programs\MinGit` (в PATH).
- Хелпер учётных данных включён системной настройкой: `credential.helper=manager`.
- Проект связан с `https://github.com/VKmoto/city-marketplace-bot`.

## Что нужно сделать вам (один раз, 2 минуты)

### Шаг 1. Создать токен

1. Откройте <https://github.com/settings/personal-access-tokens/new>
   (это fine-grained token — доступ только к нужному репозиторию).
2. **Token name**: например `city-marketplace-bot`.
3. **Expiration**: на ваш выбор (можно 90 дней, потом повторить).
4. **Repository access** → *Only select repositories* → выберите
   `VKmoto/city-marketplace-bot`.
5. **Permissions** → *Repository permissions* → **Contents: Read and write**
   (больше ничего не нужно).
6. Нажмите **Generate token** и **скопируйте** его (показывается один раз).

### Шаг 2. Сохранить токен в хранилище Windows

Откройте **свой** PowerShell (не через меня) и выполните, вставив токен по запросу:

```powershell
$secure = Read-Host -Prompt 'Вставьте токен GitHub' -AsSecureString
$plain  = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
            [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
"protocol=https`nhost=github.com`nusername=VKmoto`npassword=$plain`n" | git credential approve
Remove-Variable plain, secure
```

Токен не попадёт ни в историю команд, ни в файлы — он уйдёт прямо в хранилище
учётных данных Windows.

### Шаг 3. Проверить

```powershell
cd C:\Users\vkmot\Documents\city-marketplace-bot
git fetch
```

Если ошибок нет — доступ готов, и дальнейшие `git pull` / `git push` будут проходить
без вопросов.

## Проверка без показа секрета

Убедиться, что учётные данные сохранены, можно так (значение токена не печатается):

```powershell
$out = "protocol=https`nhost=github.com`n`n" | git credential fill
($out | Select-String '^username=').Line
"password present: " + [bool]($out | Select-String '^password=')
```

## Важно

- **Правило работы (с 22.10.2026, уточнено 23.10.2026): коммит делает агент, push —
  всегда владелец.** Агент готовит локальный коммит и сообщает хеш и суть изменений;
  отправку в GitHub делает Владимир сам. Это не «разрешение на каждый пуш», а
  постоянное разделение труда: агент не выполняет `git push` вообще.
  Практическая причина тоже есть: в окружении агента нет доступа к хранилищу учётных
  данных Windows, и `git push` из его сессии падает с `SEC_E_NO_CREDENTIALS`.
- Токен даёт право записи в репозиторий: не вставляйте его в переписку, тикеты и
  скриншоты. Если он утёк — отзовите его на странице
  <https://github.com/settings/tokens?type=beta> и создайте новый.
- Если предпочитаете вход через браузер (без токена), можно просто выполнить
  `git push` и авторизоваться в открывшемся окне — тогда токен не нужен вовсе.

## Что делать с готовым коммитом

```powershell
cd C:\Users\vkmot\Documents\city-marketplace-bot
git log -1 --stat          # посмотреть, что изменилось
git show                   # посмотреть сами правки
git push origin main       # отправить, когда всё устраивает
```

Если что-то не нравится — правки можно внести и закоммитить заново
(`git commit --amend`) либо откатить (`git reset --soft HEAD~1`) и оставить
изменения в рабочей копии.

## Если git ругается «cannot spawn less»

В комплекте MinGit нет `less`, поэтому по умолчанию пейджер не запускается:

```
error: cannot spawn less: No such file or directory
fatal: unable to execute pager 'less'
```

Для этого проекта пейджер уже переключён на `cat` (`core.pager` в `.git/config`),
поэтому `git show` и `git log` печатают вывод сразу. Чтобы так было во всех
репозиториях, выполните один раз в своём PowerShell:

```powershell
git config --global core.pager cat
```

Другие варианты: `git --no-pager show` (не использовать пейджер разово) или
`git show | more` (постранично средствами Windows).

## Если push рвётся с «Recv failure: Connection was reset»

Симптом: `git ls-remote origin` работает (печатает хеш), а `git push` падает:

```
fatal: unable to access 'https://github.com/.../': Recv failure: Connection was reset
```

**Причина — HTTP/2.** Git отправляет объекты потоковым POST через HTTP/2, и на
промежуточном оборудовании (DPI провайдера, антивирус с проверкой HTTPS, VPN)
соединение сбрасывается. Запросы на чтение маленькие, поэтому `ls-remote`, `fetch`
и `curl -I` при этом работают — отсюда ощущение «странно, у одних пушит, у других нет».

**Лечение — отключить HTTP/2 для GitHub:**

```powershell
git config --global http.https://github.com/.version HTTP/1.1
```

Проверено 22.10.2026: с `http.version=HTTP/1.1` push проходит, с HTTP/2 —
`Connection was reset`. Для этого проекта настройка уже выставлена в `.git/config`.
Потеря скорости несущественна: репозиторий маленький.
