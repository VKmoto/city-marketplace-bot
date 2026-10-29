/* Мини-приложение «Барахолка»: подача и правка объявления, каталог, «Мои».
   Без сборки и зависимостей: только fetch к нашему API и MAX Bridge. */

(function () {
  "use strict";

  var DRAFT_KEY = "baraholka_draft_v1";
  var EDITABLE = ["pending", "active", "paused"];
  var REPEATABLE = ["sold", "rejected"];

  var state = {
    initData: "",
    startParam: "",
    consent: false,
    dicts: { cities: [], categories: [], limits: {} },
    selectedCities: [],
    categoryPath: [],
    photos: [],
    catalogCity: "",
    catalogPath: [],
    catalogCategory: null,
    similarMode: false,
    similarId: null,
    editId: null,
    attemptId: null,
    confirmAction: null,
    view: "create",
  };

  var bridge = window.WebApp || null;

  // Номер последнего запроса каталога: ответы на старые запросы не перерисовывают
  // список поверх свежих (при быстром наборе они приходят не по порядку).
  var catalogSeq = 0;

  var ICON_EDIT = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" style="width:18px;height:18px;margin-right:8px;vertical-align:-4px"><path d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04a1 1 0 0 0 0-1.41l-2.34-2.34a1 1 0 0 0-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.83z"/></svg>';
  var ICON_REFRESH = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" style="width:18px;height:18px;margin-right:8px;vertical-align:-4px"><path d="M17.65 6.35A7.958 7.958 0 0 0 12 4a8 8 0 1 0 7.73 10h-2.08A6 6 0 1 1 12 6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z"/></svg>';


  // === Утилиты ===
  function $(id) { return document.getElementById(id); }

  function toast(message, isError) {
    var node = $("toast");
    node.textContent = message;
    node.className = "toast toast--show" + (isError ? " toast--error" : "");
    node.hidden = false;
    clearTimeout(node._timer);
    node._timer = setTimeout(function () {
      node.className = "toast" + (isError ? " toast--error" : "");
      setTimeout(function () { node.hidden = true; }, 220);
    }, 3000);
  }

  function api(path, options) {
    options = options || {};
    var headers = options.headers || {};
    headers["X-Init-Data"] = state.initData;
    options.headers = headers;
    options.credentials = "same-origin";
    return fetch(path, options).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (!response.ok) {
          var error = new Error(data.message || "Не получилось, попробуйте ещё раз");
          error.code = data.error;
          // Статус нужен, чтобы отличить «сервер отказал» (попытку надо начинать
          // заново) от «сеть моргнула» (повторяем ту же попытку).
          error.status = response.status;
          throw error;
        }
        return data;
      });
    });
  }

  // Ключ попытки отправки: одно нажатие «Отправить» — один ключ. Живёт, пока не
  // придёт определённый ответ: после успеха или отказа по форме создаётся новый,
  // а при обрыве сети повтор идёт с тем же — так не появится второе объявление.
  function newAttemptId() {
    if (window.crypto && window.crypto.randomUUID) return window.crypto.randomUUID();
    return "a-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
  }

  function readInitData() {
    if (bridge && bridge.initData) return bridge.initData;
    var match = /[?&]init_data=([^&]+)/.exec(window.location.search);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function readStartParam() {
    if (bridge && bridge.initDataUnsafe && bridge.initDataUnsafe.start_param) {
      return String(bridge.initDataUnsafe.start_param);
    }
    var match = /[?&]startapp=([A-Za-z0-9_-]+)/.exec(window.location.search);
    return match ? match[1] : "";
  }

  // === Внешние ссылки (документы) ===
  // MAX Bridge умеет открывать ссылки в системном браузере: WebApp.openLink(url).
  // Ему нужен абсолютный адрес — с относительным вызов молча ничего не делает.
  // Если бридж не сработал, через мгновение открываем сами в этом же окне: лучше
  // замена экрана, чем «нажал — ничего не произошло».

  function absoluteUrl(path) {
    if (!path) return "";
    if (path.indexOf("http://") === 0 || path.indexOf("https://") === 0) return path;
    return window.location.origin + path;
  }

  function openExternal(path) {
    var url = absoluteUrl(path);
    var leftApp = false;

    function onHide() { leftApp = true; }

    function fallback() {
      document.removeEventListener("visibilitychange", onHide);
      if (!leftApp) window.location.href = url;
    }

    if (bridge && typeof bridge.openLink === "function") {
      try {
        // Когда открывается системный браузер, вкладка уходит в фон: это и есть
        // признак, что всё получилось. Если остались видимыми — открываем сами.
        document.addEventListener("visibilitychange", onHide);
        bridge.openLink(url);
        setTimeout(fallback, 900);
        return;
      } catch (e) {
        document.removeEventListener("visibilitychange", onHide);
      }
    }
    window.location.href = url;
  }
  function showDialog(text, actions) {
    /* Диалог с произвольным набором кнопок: удаление, выбор услуги, срок оплаты.
       «Отмена» добавляется всегда и стоит последней. */
    $("dialogText").textContent = text;
    var box = $("dialogActions");
    box.innerHTML = "";
    (actions || []).forEach(function (action) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "btn " + (action.className || "btn--ghost");
      button.textContent = action.label;
      button.addEventListener("click", function () {
        closeDialog();
        if (typeof action.onClick === "function") action.onClick();
      });
      box.appendChild(button);
    });
    var cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "btn btn--ghost";
    cancel.textContent = "Отмена";
    cancel.addEventListener("click", closeDialog);
    box.appendChild(cancel);
    $("dialog").hidden = false;
  }

  function showConfirm(text, yesLabel, onYes) {
    showDialog(text, [{
      label: yesLabel || "Да",
      className: "btn--danger",
      onClick: onYes,
    }]);
  }

  function closeDialog() {
    $("dialog").hidden = true;
    state.confirmAction = null;
  }

  // === Черновик (только для новой подачи) ===
  function saveDraft() {
    if (state.editId) return;
    try {
      localStorage.setItem(DRAFT_KEY, JSON.stringify({
        title: $("title").value,
        price: $("price").value,
        description: $("description").value,
        contact: $("contact").value,
        selectedCities: state.selectedCities,
        categoryPath: state.categoryPath,
      }));
    } catch (e) { /* приватный режим — не критично */ }
  }

  function loadDraft() {
    try {
      var raw = localStorage.getItem(DRAFT_KEY);
      if (!raw) return;
      var draft = JSON.parse(raw);
      $("title").value = draft.title || "";
      $("price").value = draft.price || "";
      $("description").value = draft.description || "";
      $("contact").value = draft.contact || "";
      // Город мог перестать принимать объявления, пока черновик лежал: такой
      // чипс не отрисовать и не снять, а сервер откажет. Поэтому отбрасываем
      // его сразу, а не оставляем человека в тупике.
      var accepts = {};
      (state.dicts.cities || []).forEach(function (city) {
        if (city.accepts !== false) accepts[city.id] = true;
      });
      state.selectedCities = (draft.selectedCities || []).filter(function (id) {
        return accepts[id];
      });
      state.categoryPath = draft.categoryPath || [];
    } catch (e) { /* испорченный черновик игнорируем */ }
  }

  function clearDraft() {
    try { localStorage.removeItem(DRAFT_KEY); } catch (e) { /* ок */ }
  }

  // === Вкладки ===
  function heroText() {
    // Шапка говорит про то, что на экране: правка — это вкладка «Подать», и
    // уходя в каталог, человек не должен читать «Изменяем объявление».
    if (state.view === "consent") return "Сначала подтвердите согласие";
    if (state.view === "catalog") return "Каталог объявлений";
    if (state.view === "mine") return "Мои объявления";
    if (state.view === "detail") return "Объявление";
    return state.editId ? "Изменяем объявление" : "Подать объявление — за минуту";
  }

  function updateHero() {
    // Без данных запуска шапка объясняет, что приложение открывают из чата.
    if (!state.initData) return;
    $("heroHint").textContent = heroText();
  }

  function showView(name) {
    state.view = name;
    ["consent", "create", "catalog", "mine", "detail"].forEach(function (view) {
      $("view-" + view).hidden = view !== name;
    });
    // Пока согласие не подтверждено, вкладок нет: сначала один экран, потом всё
    // остальное — как в боте, где окно согласия закрывает меню.
    $("tabbar").hidden = name === "consent";
    Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (tab) {
      tab.classList.toggle("tab--on", tab.dataset.view === name);
    });
    updateHero();
    if (name === "catalog") {
      renderCatalogCategories();
      loadCatalog();
    }
    if (name === "mine") loadMine();
    window.scrollTo(0, 0);
  }

  // === Согласие ===
  function renderConsent() {
    if (!state.consent) {
      showView("consent");
      return;
    }
    if (state.view === "consent") showView("create");
    else $("view-consent").hidden = true;
  }

  function saveConsent() {
    var pd = $("consentPd").checked;
    var offer = $("consentOffer").checked;
    if (!pd || !offer) {
      toast("Нужны обе отметки — это два отдельных согласия", true);
      return;
    }
    // Оба согласия — одним запросом и одной транзакцией на сервере. Пока это были
    // два параллельных запроса, каждый читал состояние до коммита другого, ответ
    // приходил с consent: false, и человек видел «не удалось сохранить».
    api("/api/miniapp/consent", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kinds: ["pd", "offer"], accepted: true }),
    })
      .then(function (data) {
        state.consent = !!(data && data.consent);
        renderConsent();
        if (state.consent) routeStart();
        toast(state.consent ? "Спасибо! Теперь можно подавать" : "Не удалось сохранить согласие", !state.consent);
      })
      .catch(function (error) { toast(error.message, true); });
  }

  // === Города и категории ===
  // Города для формы правки. В карточке объявления два поля: `cities` — названия для
  // показа и `city_ids` — каналы. Выбор идёт строго по каналам: если взять названия,
  // чипы не совпадут с id, город перестанет сниматься, а сохранение упадёт на разборе
  // числа (ровно так и случилось в 3cfd658).
  function citiesForEdit(data) {
    return (data.city_ids || []).map(Number).filter(function (id) {
      return !isNaN(id);
    });
  }

  // Нажатие на город: снять, добавить или отказать. Возвращает решение строкой,
  // чтобы это можно было проверить тестом без DOM: removed | added | last | limit | invalid.
  function toggleCity(cityId, limit) {
    var id = Number(cityId);
    if (isNaN(id)) {
      return "invalid";
    }
    var index = state.selectedCities.indexOf(id);
    if (index >= 0) {
      // Последний город снять нельзя: объявлению нужно хотя бы одно место
      if (state.selectedCities.length === 1) {
        return "last";
      }
      state.selectedCities.splice(index, 1);
      return "removed";
    }
    if (state.selectedCities.length >= (limit || 5)) {
      return "limit";
    }
    state.selectedCities.push(id);
    return "added";
  }

  function renderCities() {
    var wrap = $("cityChips");
    wrap.innerHTML = "";
    // Канал на паузе новые объявления не принимает — в форме его не предлагаем.
    // Исключение: город уже выбран (черновик или правка) — его показываем, иначе
    // человек не увидит, что именно выбрано, и не сможет снять.
    var cities = (state.dicts.cities || []).filter(function (city) {
      return city.accepts !== false || state.selectedCities.indexOf(city.id) >= 0;
    });
    if (!cities.length) {
      wrap.innerHTML = '<p class="hint">Пока нет городов, принимающих объявления.</p>';
      return;
    }
    cities.forEach(function (city) {
      var button = document.createElement("button");
      button.type = "button";
      var chosen = state.selectedCities.indexOf(city.id) >= 0;
      button.className = "chip chip--city" + (chosen ? " chip--on" : "");
      button.textContent = city.city || city.title;
      button.addEventListener("click", function () {
        var result = toggleCity(city.id, state.dicts.limits.cities || 5);
        if (result === "last") {
          toast("Оставьте хотя бы один город", true);
          return;
        }
        if (result === "limit") {
          toast("Больше " + (state.dicts.limits.cities || 5) + " городов нельзя", true);
          return;
        }
        if (result === "invalid") {
          return;
        }
        renderCities();
        saveDraft();
      });
      wrap.appendChild(button);
    });
  }

  function findNode(nodes, path) {
    var current = null;
    var list = nodes;
    for (var i = 0; i < path.length; i += 1) {
      current = (list || []).filter(function (node) { return node.id === path[i]; })[0] || null;
      if (!current) return null;
      list = current.children;
    }
    return current;
  }

  function pathToCategory(categoryId, nodes, prefix) {
    var path = prefix || [];
    var list = nodes || [];
    for (var i = 0; i < list.length; i += 1) {
      var node = list[i];
      var next = path.concat([node.id]);
      if (node.id === categoryId) return next;
      if (node.children && node.children.length) {
        var found = pathToCategory(categoryId, node.children, next);
        if (found) return found;
      }
    }
    return null;
  }

  function renderCategories() {
    var wrap = $("categoryChips");
    var path = state.categoryPath.slice();
    var current = path.length ? findNode(state.dicts.categories, path) : null;
    // Раздел мог исчезнуть из словаря — начинаем с верхнего уровня, а не висим.
    if (path.length && !current) {
      path = [];
      state.categoryPath = [];
    }
    wrap.innerHTML = "";

    // Выбранный раздел подсвечен и остаётся видимым, рядом — его подразделы:
    // объявления подаются в самую глубину, поэтому клик ведёт вниз, а не в сторону.
    var entries = [];
    if (current) entries.push({ node: current, selected: true });
    (current ? current.children || [] : state.dicts.categories || []).forEach(function (child) {
      entries.push({ node: child, selected: false });
    });

    if (!entries.length) {
      wrap.innerHTML = '<p class="hint">Разделы ещё не настроены.</p>';
      $("categoryPath").textContent = categoryLabel();
      return;
    }

    entries.forEach(function (entry) {
      var node = entry.node;
      var button = document.createElement("button");
      button.type = "button";
      button.className = "chip chip--cat" + (entry.selected ? " chip--on" : "");
      button.textContent = node.name;
      if (entry.selected) button.setAttribute("aria-pressed", "true");
      button.addEventListener("click", function () {
        if (entry.selected) {
          // Повторное нажатие снимает выбор и поднимает на уровень выше
          state.categoryPath = path.slice(0, -1);
        } else {
          state.categoryPath = path.concat([node.id]);
        }
        renderCategories();
        saveDraft();
      });
      wrap.appendChild(button);
    });

    if (path.length) {
      var back = document.createElement("button");
      back.type = "button";
      back.className = "chip chip--back";
      back.textContent = "← Назад";
      back.addEventListener("click", function () {
        state.categoryPath = path.slice(0, -1);
        renderCategories();
        saveDraft();
      });
      wrap.appendChild(back);
    }
    $("categoryPath").textContent = categoryLabel();
  }

  function categoryLabel() {
    var path = state.categoryPath;
    if (!path.length) return "Выберите категорию";
    var labels = [];
    var list = state.dicts.categories;
    path.forEach(function (id) {
      var node = (list || []).filter(function (item) { return item.id === id; })[0];
      if (!node) return;
      labels.push(node.name);
      list = node.children;
    });
    return labels.join(" → ");
  }

  function selectedCategoryId() {
    var path = state.categoryPath;
    if (!path.length) return null;
    var node = findNode(state.dicts.categories, path);
    if (node && node.children && node.children.length) return null;
    return path[path.length - 1];
  }

  // === Фото ===
  var PHOTO_MAX_SIDE = 1600;                 // длинная сторона: дальше только лишний вес
  var PHOTO_QUALITY = 0.85;
  var PHOTO_SKIP_BYTES = 1.5 * 1024 * 1024;  // мелкие файлы не трогаем

  function shrinkPhoto(file) {
    /* Ужимает кадр в canvas: фото с телефона на 4–8 МБ уходит заметно быстрее и
       гарантированно влезает в серверный лимит 10 МБ. Если браузер не умеет
       (HEIC, нет createImageBitmap) — отправляем исходник, сервер проверит размер. */
    if (!window.createImageBitmap || file.size <= PHOTO_SKIP_BYTES) {
      return Promise.resolve(file);
    }
    return window.createImageBitmap(file).then(function (bitmap) {
      var scale = Math.min(1, PHOTO_MAX_SIDE / Math.max(bitmap.width, bitmap.height));
      if (scale >= 1) {
        if (bitmap.close) bitmap.close();
        return file;
      }
      var canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      if (bitmap.close) bitmap.close();
      return new Promise(function (resolve) {
        canvas.toBlob(function (blob) {
          resolve(blob && blob.size < file.size ? blob : file);
        }, "image/jpeg", PHOTO_QUALITY);
      });
    }).catch(function () { return file; });
  }

  function uploadPhotoRequest(blob, filename, onProgress) {
    /* XHR вместо fetch: только он отдаёт прогресс отправки, а фото — самое
       долгое место формы. */
    return new Promise(function (resolve, reject) {
      var xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/miniapp/photos");
      xhr.setRequestHeader("X-Init-Data", state.initData);
      xhr.upload.onprogress = function (event) {
        if (event.lengthComputable && onProgress) {
          onProgress(Math.min(99, Math.round((event.loaded / event.total) * 100)));
        }
      };
      xhr.onload = function () {
        var data = {};
        try { data = JSON.parse(xhr.responseText || "{}"); } catch (e) { data = {}; }
        if (xhr.status >= 200 && xhr.status < 300) { resolve(data); return; }
        var error = new Error(data.message || "Не удалось загрузить фото");
        error.code = data.error;
        error.status = xhr.status;
        reject(error);
      };
      xhr.onerror = function () {
        reject(new Error("Сеть недоступна — попробуйте ещё раз"));
      };
      var form = new FormData();
      form.append("file", blob, filename);
      xhr.send(form);
    });
  }

  function updatePhotoProgress(entry) {
    if (entry.label && entry.label.isConnected !== false) {
      entry.label.textContent = (entry.progress || 0) + "%";
    }
  }

  function releasePreview(photo) {
    if (photo && photo.preview && photo.preview.indexOf("blob:") === 0) {
      try { URL.revokeObjectURL(photo.preview); } catch (e) { /* ок */ }
    }
  }

  function renderPhotos() {
    var strip = $("photoStrip");
    strip.innerHTML = "";
    state.photos.forEach(function (photo, index) {
      var box = document.createElement("div");
      box.className = "photo" + (photo.uploading ? " photo--loading" : "");
      if (photo.preview) {
        var img = document.createElement("img");
        img.src = photo.preview;
        img.alt = "Фото " + (index + 1);
        box.appendChild(img);
      }
      if (photo.uploading) {
        var label = document.createElement("span");
        label.className = "photo__progress";
        label.textContent = (photo.progress || 0) + "%";
        photo.label = label;
        box.appendChild(label);
      }
      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "photo__remove";
      remove.textContent = "✕";
      remove.addEventListener("click", function () {
        releasePreview(photo);
        state.photos.splice(index, 1);
        renderPhotos();
      });
      box.appendChild(remove);
      strip.appendChild(box);
    });
    if (state.photos.length < (state.dicts.limits.photos || 5)) {
      var add = document.createElement("button");
      add.type = "button";
      add.className = "photo--add";
      add.textContent = "+";
      add.addEventListener("click", function () { $("photoInput").click(); });
      strip.appendChild(add);
    }
  }

  function uploadPhoto(file) {
    var entry = {
      preview: URL.createObjectURL(file),
      uploading: true,
      progress: 0,
      payload: null,
    };
    state.photos.push(entry);
    renderPhotos();

    shrinkPhoto(file).then(function (prepared) {
      var converted = prepared !== file;
      var name = converted ? "photo.jpg" : (file.name || "photo.jpg");
      return uploadPhotoRequest(prepared, name, function (percent) {
        entry.progress = percent;
        updatePhotoProgress(entry);
      });
    }).then(function (data) {
      entry.payload = data.payload;
      entry.uploading = false;
      entry.progress = 100;
      entry.preview = data.url || entry.preview;
      renderPhotos();
    }).catch(function (error) {
      releasePreview(entry);
      state.photos = state.photos.filter(function (item) { return item !== entry; });
      renderPhotos();
      toast(error.message, true);
    });
  }

  function photoPayloads() {
    return state.photos.map(function (photo) { return photo.payload; }).filter(Boolean);
  }

  // === Правка и «подать заново» ===
  function resetForm() {
    state.editId = null;
    state.photos = [];
    state.selectedCities = [];
    state.categoryPath = [];
    $("title").value = "";
    $("price").value = "";
    $("description").value = "";
    $("contact").value = "";
    $("editBanner").hidden = true;
    $("citiesHint").hidden = true;
    $("submitBtn").textContent = "Отправить объявление";
    updateHero();
    renderCities();
    renderCategories();
    renderPhotos();
    updateCounters();
  }

  function setEditMode() {
    $("editBanner").hidden = false;
    $("citiesHint").hidden = false;
    $("submitBtn").textContent = "Сохранить изменения";
    updateHero();
  }

  function startEdit(listingId) {
    return api("/api/miniapp/listing/" + listingId)
      .then(function (data) {
        resetForm();
        state.editId = listingId;
        // В ответе есть и `cities` (названия — для показа), и `city_ids` (каналы — для
        // выбора). Берём каналы: иначе в состоянии окажутся строки, чипы не совпадут
        // с id, город не снимется, а сохранение упадёт на разборе id.
        state.selectedCities = citiesForEdit(data);
        state.categoryPath = pathToCategory(data.listing.category_id, state.dicts.categories) || [];
        $("title").value = data.listing.title || "";
        $("price").value = data.listing.price == null ? "" : String(data.listing.price);
        $("description").value = data.listing.description || "";
        $("contact").value = data.listing.contact || "";
        state.photos = (data.photos || []).map(function (item) {
          return { preview: item.url, uploading: false, payload: item.payload };
        });
        setEditMode();
        renderCities();
        renderCategories();
        renderPhotos();
        updateCounters();
        showView("create");
      })
      .catch(function (error) { toast(error.message, true); });
  }

  function deleteListing(listingId, title, after) {
    // Удаление необратимо: сначала подтверждение, потом запрос. Пост в канале
    // снимает сервер — так же, как при удалении из бота.
    showConfirm(
      "Удалить объявление" + (title ? " «" + title + "»" : "") +
      "? Пост в канале исчезнет, объявление — из каталога.",
      "Удалить",
      function () {
        api("/api/miniapp/delete", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ listing_id: listingId }),
        }).then(function () {
          toast("Объявление удалено");
          if (typeof after === "function") after();
          else loadMine();
        }).catch(function (error) {
          toast(error.message, true);
        });
      }
    );
  }

  function repeatListing(listingId) {
    return api("/api/miniapp/repeat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ listing_id: listingId }),
    })
      .then(function () {
        toast("Объявление подано заново 🎉");
        loadMine();
      })
      .catch(function (error) {
        if (error.code === "consent_required") {
          state.consent = false;
          renderConsent();
          showView("create");
        }
        toast(error.message, true);
      });
  }

  // === Платные услуги: выделение и закреп ===
  var PROMOTE_TITLES = {
    highlight: "Выделение в каталоге",
    pin: "Закреп в шапке канала",
  };

  function shortDate(iso) {
    var date = new Date(iso);
    if (isNaN(date.getTime())) return "";
    return ("0" + date.getDate()).slice(-2) + "." + ("0" + (date.getMonth() + 1)).slice(-2);
  }

  function promotionNote(item) {
    var parts = [];
    if (item.promoted_until) parts.push("⭐ до " + shortDate(item.promoted_until));
    if (item.pinned_until) parts.push("📌 до " + shortDate(item.pinned_until));
    return parts.join(" · ");
  }

  function minPrice(options) {
    return options.reduce(function (min, item) {
      return item.price < min ? item.price : min;
    }, options[0].price);
  }

  function openPromote(item) {
    var promote = state.dicts.promote || {};
    var highlight = promote.highlight || [];
    var pin = promote.pin || [];
    var actions = [];
    if (highlight.length) {
      actions.push({
        label: "⭐ Выделить\nот " + minPrice(highlight) + " ₽",
        onClick: function () { choosePromoteDuration(item, "highlight", highlight); },
      });
    }
    if (pin.length) {
      actions.push({
        label: "📌 Закрепить в канале\nот " + minPrice(pin) + " ₽",
        onClick: function () { choosePromoteDuration(item, "pin", pin); },
      });
    }
    if (!actions.length) {
      toast("Платные услуги сейчас недоступны", true);
      return;
    }
    showDialog(
      "«" + item.title + "»\n\nВыделение подсвечивает объявление и поднимает его " +
      "в каталоге. Закреп держит пост в шапке канала города.",
      actions
    );
  }

  function choosePromoteDuration(item, option, prices) {
    var actions = prices.map(function (price) {
      return {
        label: price.days + " дн. — " + price.price + " ₽",
        onClick: function () { startPromote(item, option, price.days); },
      };
    });
    showDialog(
      (PROMOTE_TITLES[option] || "Платная услуга") +
      "\n\nОплата откроется в браузере. После оплаты вернитесь в приложение — " +
      "статус обновится сам.",
      actions
    );
  }

  function startPromote(item, option, days) {
    if (option !== "pin") {
      sendPromote(item.id, option, days, null);
      return;
    }
    // Закреп — в конкретном канале; если городов несколько, спрашиваем, в каком
    var channels = item.channels || [];
    if (channels.length === 1) {
      sendPromote(item.id, "pin", days, channels[0].id);
      return;
    }
    if (!channels.length) {
      toast("Не нашёл канал этого объявления", true);
      return;
    }
    var actions = channels.map(function (channel) {
      return {
        label: channel.city || String(channel.id),
        onClick: function () { sendPromote(item.id, "pin", days, channel.id); },
      };
    });
    showDialog("В каком городе закрепить?\n\nМесто в шапке канала одно на город.",
               actions);
  }

  function sendPromote(listingId, option, days, channelId) {
    api("/api/miniapp/promote", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        listing_id: listingId, option: option, days: days, channel_id: channelId,
      }),
    })
      .then(function (data) {
        toast("Открываю оплату на " + data.amount + " ₽");
        openExternal(data.pay_url);
      })
      .catch(function (error) { toast(error.message, true); });
  }

  // === Отправка / сохранение ===
  function submitForm(event) {
    event.preventDefault();
    if (!state.consent) {
      toast("Сначала подтвердите согласие", true);
      renderConsent();
      return;
    }
    var categoryId = selectedCategoryId();
    if (!categoryId) { toast("Выберите раздел до конца — нужен конкретный пункт", true); return; }
    var title = $("title").value.trim();
    if (title.length < 3 || title.length > 100) { toast("Название: от 3 до 100 символов", true); return; }
    var contact = $("contact").value.trim();
    if (contact.length < 3) { toast("Нужен телефон или контакт для связи", true); return; }
    if (!state.selectedCities.length) {
      toast("Выберите хотя бы один город", true);
      return;
    }
    if (state.photos.some(function (photo) { return photo.uploading; })) {
      toast("Фото ещё загружаются — подождите пару секунд", true);
      return;
    }

    var button = $("submitBtn");
    var isEdit = !!state.editId;
    button.disabled = true;
    button.textContent = isEdit ? "Сохраняем…" : "Отправляем…";

    var payload = {
      category_id: categoryId,
      title: title,
      price: $("price").value.trim(),
      description: $("description").value.trim(),
      contact: contact,
      photos: photoPayloads(),
    };
    var request;
    if (isEdit) {
      payload.listing_id = state.editId;
      payload.city_ids = state.selectedCities;
      request = api("/api/miniapp/update", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }).then(function (data) {
        resetForm();
        clearDraft();
        toast(data.remoderated
          ? "Изменения сохранены и отправлены на проверку"
          : "Изменения сохранены");
        showView("mine");
      });
    } else {
      payload.cities = state.selectedCities;
      // Одна попытка — один ключ: двойной тап и повтор после таймаута вернут то же
      // объявление, а не создадут второе.
      if (!state.attemptId) state.attemptId = newAttemptId();
      payload.attempt_id = state.attemptId;
      request = api("/api/miniapp/submit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }).then(function (data) {
        state.attemptId = null;
        resetForm();
        clearDraft();
        toast(data && data.duplicate
          ? "Это объявление уже отправлено — оно в «Моих»"
          : "Объявление отправлено на проверку 🎉");
        showView("mine");
      });
    }

    request
      .catch(function (error) {
        if (error.code === "consent_required") {
          state.consent = false;
          renderConsent();
        }
        // Сервер отказал по форме — следующая попытка должна быть новой.
        // «pending» и «duplicate» — не отказ: повторяем ту же попытку.
        // Без статуса (сеть, таймаут) ключ тоже сохраняем.
        if (error.status >= 400 && error.status < 500 &&
            error.code !== "pending" && error.code !== "duplicate") {
          state.attemptId = null;
        }
        toast(error.message, true);
      })
      .finally(function () {
        button.disabled = false;
        button.textContent = state.editId ? "Сохранить изменения" : "Отправить объявление";
      });
  }

  // === Каталог ===
  function catalogQuery() {
    return $("searchInput").value.trim();
  }

  function setCatalogStatus(text) {
    var el = $("catalogStatus");
    if (!el) return;
    el.textContent = text || "";
    el.hidden = !text;
  }

  // Текст ошибки — через textContent: серверные сообщения сейчас статические,
  // но склейка строки в innerHTML рано или поздно выстрелит.
  function showListMessage(list, text, className) {
    var node = document.createElement("p");
    node.className = className || "empty";
    node.textContent = text;
    list.innerHTML = "";
    list.appendChild(node);
  }

  function loadCatalog() {
    var query = catalogQuery();
    var list = $("catalogList");
    var seq = ++catalogSeq;
    renderCatalogCategories();
    setCatalogStatus(query ? "Ищем…" : "");
    list.innerHTML = '<p class="hint">Ищем…</p>';
    var params = new URLSearchParams();
    if (state.similarMode && state.similarId) {
      params.set("similar_to", state.similarId);
    } else {
      if (query) params.set("q", query);
      if (state.catalogCity) params.set("city", state.catalogCity);
      if (state.catalogCategory) params.set("category", state.catalogCategory);
    }
    api("/api/miniapp/catalog?" + params.toString())
      .then(function (data) {
        // Пока шёл запрос, человек мог набрать другой текст: ответ на старый
        // запрос не должен перерисовать список поверх свежего.
        if (seq !== catalogSeq) return;
        list.innerHTML = "";
        var header = data.header;
        $("catalogHeader").hidden = !header;
        if (header) {
          $("catalogTitle").textContent = header.title || "";
          $("catalogSubtitle").textContent = header.subtitle || "";
        }
        if (query) {
          setCatalogStatus(
            data.items.length
              ? "Найдено: " + data.items.length
              : "Ничего не нашлось — попробуйте другие слова"
          );
        }
        if (!data.items.length) {
          list.innerHTML = '<p class="empty">Пока ничего не нашлось.</p>';
          return;
        }
        data.items.forEach(function (item) { list.appendChild(renderItem(item, false)); });
      })
      .catch(function (error) {
        if (seq !== catalogSeq) return;
        showListMessage(list, "Не удалось загрузить каталог: " + error.message);
      });
  }

  function catalogCityNames() {
    // Города для фильтра каталога: сюда входят и каналы на паузе — они не
    // принимают новые объявления, но показывать уже опубликованное продолжают.
    if (state.dicts.catalog_cities && state.dicts.catalog_cities.length) {
      return state.dicts.catalog_cities;
    }
    var names = [];
    (state.dicts.cities || []).forEach(function (city) {
      if (city.city && names.indexOf(city.city) < 0) names.push(city.city);
    });
    return names;
  }

  function renderCityFilter() {
    var wrap = $("cityFilter");
    wrap.innerHTML = "";
    wrap.hidden = state.similarMode;
    if (state.similarMode) return;
    var all = document.createElement("button");
    all.type = "button";
    all.className = "chip" + (state.catalogCity ? "" : " chip--on");
    all.textContent = "Все города";
    all.addEventListener("click", function () {
      state.catalogCity = "";
      renderCityFilter();
      loadCatalog();
    });
    wrap.appendChild(all);
    catalogCityNames().forEach(function (name) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "chip" + (state.catalogCity === name ? " chip--on" : "");
      button.textContent = name;
      button.addEventListener("click", function () {
        state.catalogCity = name;
        renderCityFilter();
        loadCatalog();
      });
      wrap.appendChild(button);
    });
  }

  // === Разделы каталога ===
  function catalogNode(path) {
    if (!path.length) return null;
    return findNode(state.dicts.categories, path);
  }

  function setCatalogPath(path) {
    state.catalogPath = path.slice();
    state.catalogCategory = path.length ? path[path.length - 1] : null;
    renderCatalogCategories();
    loadCatalog();
  }

  function renderCatalogCategories() {
    var wrap = $("catalogCategories");
    var nav = $("catalogNav");
    var hint = $("catalogHint");
    var searching = !!catalogQuery();
    nav.hidden = state.similarMode || searching;
    if (state.similarMode || searching) return;

    var path = state.catalogPath.slice();
    var current = path.length ? catalogNode(path) : null;
    // Раздел мог исчезнуть из словаря — тогда сбрасываем выбор, а не висим в пустоте.
    if (path.length && !current) {
      path = [];
      state.catalogPath = [];
      state.catalogCategory = null;
    }
    wrap.innerHTML = "";

    // Выбранный раздел остаётся видимым и подсвеченным, рядом — его подразделы.
    // На верхнем уровне выбранного нет: показываем все разделы, ничего не подсвечено.
    var entries = [];
    if (current) entries.push({ node: current, selected: true });
    (current ? current.children || [] : state.dicts.categories || []).forEach(function (child) {
      entries.push({ node: child, selected: false });
    });

    entries.forEach(function (entry) {
      var node = entry.node;
      var button = document.createElement("button");
      button.type = "button";
      button.className = "chip chip--cat" + (entry.selected ? " chip--on" : "");
      button.textContent = node.name;
      if (entry.selected) button.setAttribute("aria-pressed", "true");
      button.addEventListener("click", function () {
        if (entry.selected) {
          // Повторное нажатие на выбранный раздел — снимаем выбор, поднимаемся выше.
          setCatalogPath(path.slice(0, -1));
          return;
        }
        setCatalogPath(path.concat([node.id]));
      });
      wrap.appendChild(button);
    });

    if (path.length) {
      var back = document.createElement("button");
      back.type = "button";
      back.className = "chip chip--back";
      back.textContent = "← Назад";
      back.addEventListener("click", function () {
        setCatalogPath(path.slice(0, -1));
      });
      wrap.appendChild(back);
    }

    if (hint) {
      if (current && (current.children || []).length) {
        hint.textContent = "Выберите подраздел в «" + current.name + "»";
        hint.hidden = false;
      } else if (current) {
        hint.textContent = "Показаны объявления раздела «" + current.name + "»";
        hint.hidden = false;
      } else {
        hint.hidden = true;
        hint.textContent = "";
      }
    }

    var labels = [];
    (function collect(labelPath, list, acc) {
      if (!labelPath.length) return;
      var node = (list || []).filter(function (item) {
        return item.id === labelPath[0];
      })[0];
      if (!node) return;
      acc.push(node.name);
      collect(labelPath.slice(1), node.children, acc);
    })(path, state.dicts.categories, labels);
    $("catalogCrumb").textContent = labels.length ? labels.join(" / ") : "Все разделы";
  }

  function openSimilar(listingId) {
    state.similarMode = true;
    state.similarId = listingId;
    $("searchInput").value = "";
    // Поиск по словам в подборке не участвует: прячем поле, чтобы оно не обманывало
    $("searchInput").style.display = "none";
    renderCityFilter();
    renderCatalogCategories();
    showView("catalog");
  }

  function leaveSimilar() {
    state.similarMode = false;
    state.similarId = null;
    $("catalogHeader").hidden = true;
    $("searchInput").style.display = "";
    renderCityFilter();
    renderCatalogCategories();
  }

  // === Мои объявления ===
  // === Проверка оплаты после возврата ===
  function syncPayments() {
    /* Услуга включается уведомлением банка, но оно может не дойти. Приложение
       сразу после возврата из браузера спрашивает сервер: «деньги пришли?» —
       сервер сверяет заявку с ЮKassa и включает услугу сам. */
    if (!state.initData) return Promise.resolve();
    return api("/api/miniapp/payments/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    })
      .then(function (data) {
        if (data && data.activated) {
          toast("Оплата подтверждена — услуга включена");
          loadMine();
        }
      })
      .catch(function () { /* не мешаем: вебхук всё равно обработает оплату */ });
  }

  function loadMine() {
    var list = $("mineList");
    list.innerHTML = '<p class="hint">Загружаем…</p>';
    api("/api/miniapp/my")
      .then(function (data) {
        list.innerHTML = "";
        $("mineEmpty").hidden = data.items.length > 0;
        data.items.forEach(function (item) { list.appendChild(renderItem(item, true)); });
      })
      .catch(function (error) {
        showListMessage(list, "Не удалось загрузить: " + error.message);
      });
  }

  function renderItem(item, withStatus) {
    // Выделенное объявление подсвечиваем в обоих списках: в каталоге оно ещё и
    // стоит первым — порядок даёт сервер (очередь выделения)
    var promoted = !!item.promoted || !!item.promoted_until;
    var node = document.createElement("article");
    node.className = "item" + (promoted ? " item--promo" : "");

    var thumb = document.createElement("div");
    thumb.className = "item__thumb";
    if (item.photo) {
      var img = document.createElement("img");
      img.src = item.photo;
      img.alt = "";
      img.loading = "lazy";
      thumb.appendChild(img);
    } else {
      thumb.innerHTML = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">' +
        '<path d="M21 19V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2zM8.5 11.5l2.5 3 3.5-4.5 4.5 6H5l3.5-4.5z"/></svg>';
    }
    node.appendChild(thumb);

    var body = document.createElement("div");
    body.className = "item__body";

    var title = document.createElement("p");
    title.className = "item__title";
    title.textContent = item.title;
    body.appendChild(title);

    var price = document.createElement("p");
    price.className = "item__price";
    price.textContent = item.price_text || item.price || "";
    body.appendChild(price);

    if (item.cities && item.cities.length) {
      var meta = document.createElement("p");
      meta.className = "item__meta";
      meta.textContent = item.cities.join(" · ");
      body.appendChild(meta);
    }

    if (withStatus) {
      var badge = document.createElement("span");
      badge.className = "badge badge--" + (item.status || "pending");
      badge.textContent = item.status_text || item.status || "";
      body.appendChild(badge);

      var promoNote = promotionNote(item);
      if (promoNote) {
        var promoBadge = document.createElement("span");
        promoBadge.className = "badge badge--promo";
        promoBadge.textContent = promoNote;
        body.appendChild(promoBadge);

        // Выделение принадлежит объявлению, а не городу: подсветка действует во всех
        // городах, где оно показано. Подпись снимает вопрос «а в новом городе тоже?»
        var promoHint = document.createElement("p");
        promoHint.className = "hint";
        promoHint.textContent = "Выделено во всех городах объявления";
        body.appendChild(promoHint);
      }

      var actions = document.createElement("div");
      actions.className = "item__actions";
      if (EDITABLE.indexOf(item.status) >= 0) {
        var edit = document.createElement("button");
        edit.type = "button";
        edit.className = "btn btn--ghost btn--small";
        edit.innerHTML = ICON_EDIT + "Изменить";
        edit.addEventListener("click", function () { startEdit(item.id); });
        actions.appendChild(edit);
      }
      if (REPEATABLE.indexOf(item.status) >= 0) {
        var again = document.createElement("button");
        again.type = "button";
        again.className = "btn btn--ghost btn--small";
        again.innerHTML = ICON_REFRESH + "Подать заново";
        again.addEventListener("click", function () { repeatListing(item.id); });
        actions.appendChild(again);
      }
      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "btn btn--ghost btn--small btn--danger";
      remove.textContent = "Удалить";
      remove.addEventListener("click", function () { deleteListing(item.id, item.title); });
      actions.appendChild(remove);
      if (actions.children.length) body.appendChild(actions);

      if (item.status === "active") {
        var promote = document.createElement("button");
        promote.type = "button";
        promote.className = "btn btn--ghost btn--small item__promote";
        // Уже выделенное не предлагаем «выделить» ещё раз — только продлить
        promote.textContent = item.promoted_until
          ? "⭐ Продлить выделение"
          : "⭐ Выделить объявление";
        promote.addEventListener("click", function () { openPromote(item); });
        body.appendChild(promote);
      }
    } else if (item.promoted) {
      var promo = document.createElement("span");
      promo.className = "badge badge--promo-hot";
      promo.textContent = "🔥 Выделено";
      body.appendChild(promo);
    }

    node.appendChild(body);

    if (!withStatus) {
      node.classList.add("item--link");
      node.addEventListener("click", function () { openListing(item.id); });
    }
    return node;
  }

  // === Карточка объявления ===
  function openListing(listingId) {
    state.detailId = listingId;
    showView("detail");
    $("detailTitle").textContent = "Загружаем…";
    $("detailPrice").textContent = "";
    $("detailMeta").textContent = "";
    $("detailDescription").textContent = "";
    $("detailContact").hidden = true;
    $("detailActions").innerHTML = "";
    $("detailPhoto").hidden = true;
    $("detailPhoto").innerHTML = "";
    $("detailHint").hidden = true;
    $("detailPromo").hidden = true;

    api("/api/miniapp/listing/" + encodeURIComponent(listingId))
      .then(renderListing)
      .catch(function (error) {
        $("detailTitle").textContent = "Объявление недоступно";
        $("detailPrice").textContent = "";
        $("detailHint").textContent = error.message;
        $("detailHint").hidden = false;
      });
  }

  function renderListing(data) {
    var listing = data.listing || {};
    $("detailPromo").hidden = !listing.promoted;
    $("detailTitle").textContent = listing.title || "";
    $("detailPrice").textContent = listing.price_text || "";
    var meta = [];
    if (data.cities && data.cities.length) meta.push(data.cities.join(", "));
    if (listing.category) meta.push(listing.category);
    $("detailMeta").textContent = meta.join(" · ");

    var text = (listing.description || "").trim();
    $("detailDescription").textContent = text || "Описание не указано";
    $("detailDescription").className = "detail__text" + (text ? "" : " detail__text--muted");

    var photoBox = $("detailPhoto");
    var photos = (data.photos || []).filter(function (item) { return item.url; });
    if (photos.length) {
      photos.forEach(function (item) {
        var img = document.createElement("img");
        img.src = item.url;
        img.alt = listing.title || "Фото объявления";
        img.loading = "lazy";
        photoBox.appendChild(img);
      });
      photoBox.hidden = false;
    }

    if (listing.contact) {
      var value = $("detailContactValue");
      value.innerHTML = "";
      if (listing.phone_tel) {
        // Телефон — ссылка tel:, как в посте канала: нажатие открывает звонок
        var tel = document.createElement("a");
        tel.className = "detail__phone";
        tel.href = listing.phone_tel;
        tel.textContent = listing.contact;
        value.appendChild(tel);
      } else {
        value.textContent = listing.contact;
      }
      $("detailContact").hidden = false;
    }

    var actions = $("detailActions");
    actions.innerHTML = "";

    if (data.is_owner) {
      var edit = document.createElement("button");
      edit.type = "button";
      edit.className = "btn btn--primary btn--wide";
      edit.textContent = "Изменить";
      edit.addEventListener("click", function () { startEdit(listing.id); });
      actions.appendChild(edit);

      if (data.can_repeat) {
        var repeat = document.createElement("button");
        repeat.type = "button";
        repeat.className = "btn btn--ghost btn--wide";
        repeat.textContent = "Подать заново";
        repeat.addEventListener("click", function () { repeatListing(listing.id); });
        actions.appendChild(repeat);
      }

      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "btn btn--ghost btn--wide btn--danger";
      remove.textContent = "Удалить";
      remove.addEventListener("click", function () {
        deleteListing(listing.id, listing.title, function () {
          showView("mine");
        });
      });
      actions.appendChild(remove);

      var statusText = listing.status_text || "";
      if (statusText) {
        $("detailHint").textContent = "Статус: " + statusText;
        $("detailHint").hidden = false;
      }
    } else {
      var similar = document.createElement("button");
      similar.type = "button";
      similar.className = "btn btn--ghost btn--wide";
      similar.textContent = "Похожие объявления";
      similar.addEventListener("click", function () { openSimilar(listing.id); });
      actions.appendChild(similar);
    }
  }

  // === Счётчики полей ===
  function updateCounters() {
    var description = $("description");
    if (description) {
      $("descNote").textContent = description.value.length + " / " +
        (state.dicts.limits.description_max || 1000);
    }
  }

  // === Запуск ===
  function bindEvents() {
    Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (tab) {
      tab.addEventListener("click", function () {
        if (tab.dataset.view === "catalog") leaveSimilar();
        showView(tab.dataset.view);
      });
    });
    Array.prototype.forEach.call(document.querySelectorAll("[data-external]"), function (link) {
      link.addEventListener("click", function (event) {
        // Свой обработчик: preventDefault, чтобы не открыть дважды — сначала
        // пробуем системный браузер, потом (если не вышло) переходим сами.
        event.preventDefault();
        openExternal(link.getAttribute("href"));
      });
    });
    $("detailBack").addEventListener("click", function () { showView("catalog"); });
    $("detailBackBottom").addEventListener("click", function () { showView("catalog"); });
    $("similarExit").addEventListener("click", function () {
      leaveSimilar();
      loadCatalog();
    });
    // Вернулись из браузера после оплаты — сверяем заявку с ЮKassa и обновляем «Мои»
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState !== "visible") return;
      if (state.view === "mine") {
        syncPayments().then(loadMine);
      }
    });
    $("consentSave").addEventListener("click", saveConsent);
    $("createForm").addEventListener("submit", submitForm);
    $("editCancel").addEventListener("click", function () {
      // Черновик новой подачи не трогаем: правка им не пользуется, а человек
      // мог начать заполнять объявление и уйти в «Изменить» не сохранив.
      resetForm();
      showView("mine");
    });
    $("photoInput").addEventListener("change", function (event) {
      var files = Array.prototype.slice.call(event.target.files || []);
      var limit = (state.dicts.limits && state.dicts.limits.photos) || 5;
      var free = limit - state.photos.length;
      if (files.length > free) {
        // Выбрали больше, чем осталось места: грузим первые свободные, остальные
        // отбрасываем с понятным сообщением, иначе сервер откажет всем скопом
        toast("Можно добавить ещё " + Math.max(0, free) + " фото из " + limit, true);
        files = files.slice(0, Math.max(0, free));
      }
      files.forEach(uploadPhoto);
      event.target.value = "";
    });
    $("description").addEventListener("input", function () {
      updateCounters();
      saveDraft();
    });
    ["title", "price", "contact"].forEach(function (id) {
      $(id).addEventListener("input", saveDraft);
    });
    $("askContact").addEventListener("click", function () {
      if (!bridge || !bridge.requestContact) {
        toast("Введите номер вручную — поле открыто");
        return;
      }
      bridge.requestContact().then(function (result) {
        if (result && result.phone) {
          $("contact").value = result.phone;
          saveDraft();
        }
      }).catch(function () {
        toast("Номер не получен — введите вручную", true);
      });
    });
    var searchTimer = null;
    $("searchInput").addEventListener("input", function () {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(loadCatalog, 350);
    });
  }

  function routeStart() {
    var param = state.startParam || "";
    // Пока согласие не подтверждено, дальше первого экрана не идём — даже если
    // приложение открыли кнопкой «Похожие объявления» из канала.
    if (!state.consent) {
      showView("consent");
      return;
    }
    if (param.indexOf("similar_") === 0) {
      var listingId = parseInt(param.split("_")[1], 10);
      if (listingId) {
        openSimilar(listingId);
        return;
      }
    }
    if (param === "catalog") {
      showView("catalog");
      return;
    }
    if (param === "mine") {
      // Сюда ведёт страница успешной оплаты: сразу показываем «Мои объявления»
      // и на всякий случай сверяем заявку с ЮKassa — вебхук мог не дойти
      showView("mine");
      syncPayments();
      return;
    }
    showView("create");
  }

  function boot() {
    state.initData = readInitData();
    state.startParam = readStartParam();
    bindEvents();
    renderCityFilter();

    if (!state.initData) {
      $("heroHint").textContent = "Откройте приложение из чата с ботом — тогда всё заработает";
      $("createForm").hidden = true;
      $("consentCard").hidden = true;
      return;
    }

    api("/api/miniapp/dicts")
      .then(function (data) {
        state.dicts = data;
        $("citiesLimit").textContent = data.limits.cities || 5;
        $("photosLimit").textContent = data.limits.photos || 5;
        return api("/api/miniapp/ping");
      })
      .then(function (ping) {
        state.consent = !!ping.consent;
        loadDraft();
        renderCities();
        renderCategories();
        renderPhotos();
        renderCityFilter();
        renderCatalogCategories();
        renderConsent();
        updateCounters();
        routeStart();
      })
      .catch(function (error) {
        $("heroHint").textContent = "Не удалось запустить: " + error.message;
        $("createForm").hidden = true;
      });

    if (bridge && bridge.enableClosingConfirmation) {
      setInterval(function () {
        var filled = $("title").value || $("description").value || state.photos.length;
        if (filled) bridge.enableClosingConfirmation();
        else bridge.disableClosingConfirmation();
      }, 4000);
    }
  }

  // Тестовый крючок для прогона клиента в CI (tests/js). В приложении флага нет,
  // поэтому наружу ничего не публикуется.
  if (window.__MINIAPP_HARNESS__) {
    window.__miniapp = {
      state: state,
      citiesForEdit: citiesForEdit,
      toggleCity: toggleCity,
    };
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
