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

- **Отправлять в GitHub я буду только с вашего разрешения.** Сейчас все изменения
  лежат локальными коммитами.
- Токен даёт право записи в репозиторий: не вставляйте его в переписку, тикеты и
  скриншоты. Если он утёк — отзовите его на странице
  <https://github.com/settings/tokens?type=beta> и создайте новый.
- Если предпочитаете вход через браузер (без токена), можно просто выполнить
  `git push` и авторизоваться в открывшемся окне — тогда токен не нужен вовсе.
