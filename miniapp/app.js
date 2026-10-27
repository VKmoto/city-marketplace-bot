/* Мини-приложение «Барахолка»: подача объявления, каталог, «Мои».
   Без сборки и зависимостей: только fetch к нашему API и MAX Bridge. */

(function () {
  "use strict";

  var DRAFT_KEY = "baraholka_draft_v1";

  var state = {
    initData: "",
    consent: false,
    dicts: { cities: [], categories: [], limits: {} },
    selectedCities: [],
    categoryPath: [],
    photos: [],
    catalogCity: "",
    view: "create",
  };

  var bridge = window.WebApp || null;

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
    }, 2800);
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
          throw error;
        }
        return data;
      });
    });
  }

  function readInitData() {
    if (bridge && bridge.initData) return bridge.initData;
    var match = /[?&]init_data=([^&]+)/.exec(window.location.search);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function openLegal(name) {
    var url = "/legal/" + name;
    if (bridge && bridge.openLink) bridge.openLink(url);
    else window.open(url, "_blank");
  }

  // === Черновик ===
  function saveDraft() {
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
      state.selectedCities = draft.selectedCities || [];
      state.categoryPath = draft.categoryPath || [];
    } catch (e) { /* испорченный черновик игнорируем */ }
  }

  function clearDraft() {
    try { localStorage.removeItem(DRAFT_KEY); } catch (e) { /* ок */ }
  }

  // === Вкладки ===
  function showView(name) {
    state.view = name;
    ["create", "catalog", "mine"].forEach(function (view) {
      $("view-" + view).hidden = view !== name;
    });
    Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (tab) {
      tab.classList.toggle("tab--on", tab.dataset.view === name);
    });
    if (name === "catalog") loadCatalog();
    if (name === "mine") loadMine();
    window.scrollTo({ top: 0, behavior: "instant" in window ? "instant" : "auto" });
  }

  // === Согласие ===
  function renderConsent() {
    $("consentCard").hidden = state.consent;
    $("createForm").hidden = !state.consent;
  }

  function saveConsent() {
    var pd = $("consentPd").checked;
    var offer = $("consentOffer").checked;
    if (!pd || !offer) {
      toast("Нужны обе отметки — это два отдельных согласия", true);
      return;
    }
    var requests = ["pd", "offer"].map(function (kind) {
      return api("/api/miniapp/consent", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: kind, accepted: true }),
      });
    });
    Promise.all(requests)
      .then(function (results) {
        state.consent = !!(results[results.length - 1] && results[results.length - 1].consent);
        renderConsent();
        toast(state.consent ? "Спасибо! Теперь можно подавать" : "Не удалось сохранить согласие", !state.consent);
      })
      .catch(function (error) { toast(error.message, true); });
  }

  // === Города и категории ===
  function renderCities() {
    var wrap = $("cityChips");
    wrap.innerHTML = "";
    if (!state.dicts.cities.length) {
      wrap.innerHTML = '<p class="hint">Пока нет городов, принимающих объявления.</p>';
      return;
    }
    state.dicts.cities.forEach(function (city) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "chip chip--city" + (state.selectedCities.indexOf(city.id) >= 0 ? " chip--on" : "");
      button.textContent = city.title;
      button.addEventListener("click", function () {
        var index = state.selectedCities.indexOf(city.id);
        if (index >= 0) {
          state.selectedCities.splice(index, 1);
        } else {
          if (state.selectedCities.length >= (state.dicts.limits.cities || 5)) {
            toast("Больше " + (state.dicts.limits.cities || 5) + " городов нельзя", true);
            return;
          }
          state.selectedCities.push(city.id);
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

  function renderCategories() {
    var wrap = $("categoryChips");
    var path = state.categoryPath;
    var parent = path.length > 1 ? findNode(state.dicts.categories, path.slice(0, -1)) : null;
    var nodes = parent ? (parent.children || []) : state.dicts.categories;
    wrap.innerHTML = "";
    if (!nodes.length) {
      wrap.innerHTML = '<p class="hint">Разделы ещё не настроены.</p>';
      return;
    }
    nodes.forEach(function (node) {
      var button = document.createElement("button");
      button.type = "button";
      var chosen = path.length && path[path.length - 1] === node.id;
      button.className = "chip chip--cat" + (chosen ? " chip--on" : "");
      button.textContent = node.name;
      button.addEventListener("click", function () {
        state.categoryPath = path.slice(0, -1).concat([node.id]);
        if (node.children && node.children.length) {
          state.categoryPath = state.categoryPath;
        }
        renderCategories();
        saveDraft();
      });
      wrap.appendChild(button);
    });

    var back = null;
    if (path.length) {
      back = document.createElement("button");
      back.type = "button";
      back.className = "chip";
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
    if (node && node.children && node.children.length) {
      return null; // выбран родитель с подкатегориями — нужен лист
    }
    return path[path.length - 1];
  }

  // === Фото ===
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
      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "photo__remove";
      remove.textContent = "✕";
      remove.addEventListener("click", function () {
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
    var entry = { preview: URL.createObjectURL(file), uploading: true, payload: null };
    state.photos.push(entry);
    renderPhotos();
    var form = new FormData();
    form.append("file", file);
    api("/api/miniapp/photos", { method: "POST", body: form })
      .then(function (data) {
        entry.payload = data.payload;
        entry.uploading = false;
        entry.preview = data.url || entry.preview;
        renderPhotos();
      })
      .catch(function (error) {
        state.photos = state.photos.filter(function (item) { return item !== entry; });
        renderPhotos();
        toast(error.message, true);
      });
  }

  // === Отправка ===
  function submitForm(event) {
    event.preventDefault();
    if (!state.consent) {
      toast("Сначала подтвердите согласие", true);
      renderConsent();
      return;
    }
    if (!state.selectedCities.length) { toast("Выберите хотя бы один город", true); return; }
    var categoryId = selectedCategoryId();
    if (!categoryId) { toast("Выберите раздел до конца — нужен конкретный пункт", true); return; }
    var title = $("title").value.trim();
    if (title.length < 3 || title.length > 100) { toast("Название: от 3 до 100 символов", true); return; }
    var contact = $("contact").value.trim();
    if (contact.length < 3) { toast("Нужен телефон или контакт для связи", true); return; }
    if (state.photos.some(function (photo) { return photo.uploading; })) {
      toast("Фото ещё загружаются — подождите пару секунд", true);
      return;
    }

    var button = $("submitBtn");
    button.disabled = true;
    button.textContent = "Отправляем…";
    api("/api/miniapp/submit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        cities: state.selectedCities,
        category_id: categoryId,
        title: title,
        price: $("price").value.trim(),
        description: $("description").value.trim(),
        contact: contact,
        photos: state.photos.map(function (photo) { return photo.payload; }).filter(Boolean),
        query_id: (bridge && bridge.initDataUnsafe && bridge.initDataUnsafe.query_id) || "",
      }),
    })
      .then(function () {
        clearDraft();
        state.photos = [];
        state.selectedCities = [];
        state.categoryPath = [];
        $("title").value = "";
        $("price").value = "";
        $("description").value = "";
        $("contact").value = "";
        renderCities();
        renderCategories();
        renderPhotos();
        updateCounters();
        toast("Объявление отправлено на проверку 🎉");
        showView("mine");
      })
      .catch(function (error) {
        if (error.code === "consent_required") {
          state.consent = false;
          renderConsent();
        }
        toast(error.message, true);
      })
      .finally(function () {
        button.disabled = false;
        button.textContent = "Отправить объявление";
      });
  }

  // === Каталог ===
  function loadCatalog() {
    var query = $("searchInput").value.trim();
    var list = $("catalogList");
    list.innerHTML = '<p class="hint">Ищем…</p>';
    var params = new URLSearchParams();
    if (query) params.set("q", query);
    if (state.catalogCity) params.set("city", state.catalogCity);
    api("/api/miniapp/catalog?" + params.toString())
      .then(function (data) {
        list.innerHTML = "";
        if (!data.items.length) {
          list.innerHTML = '<p class="empty">Пока ничего не нашлось.</p>';
          return;
        }
        data.items.forEach(function (item) { list.appendChild(renderItem(item, false)); });
      })
      .catch(function (error) {
        list.innerHTML = '<p class="empty">Не удалось загрузить каталог: ' + error.message + "</p>";
      });
  }

  function renderCityFilter() {
    var wrap = $("cityFilter");
    wrap.innerHTML = "";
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
    state.dicts.cities.forEach(function (city) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "chip" + (state.catalogCity === city.city ? " chip--on" : "");
      button.textContent = city.city;
      button.addEventListener("click", function () {
        state.catalogCity = city.city;
        renderCityFilter();
        loadCatalog();
      });
      wrap.appendChild(button);
    });
  }

  // === Мои объявления ===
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
        list.innerHTML = '<p class="empty">Не удалось загрузить: ' + error.message + "</p>";
      });
  }

  function renderItem(item, withStatus) {
    var node = document.createElement("article");
    node.className = "item";

    var thumb = document.createElement("div");
    thumb.className = "item__thumb";
    if (item.photo) {
      var img = document.createElement("img");
      img.src = item.photo;
      img.alt = "";
      img.loading = "lazy";
      thumb.appendChild(img);
    } else {
      thumb.textContent = "🧺";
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
    }
    if (item.promoted) {
      var promo = document.createElement("span");
      promo.className = "badge badge--promo";
      promo.textContent = "🔥 Поднято";
      body.appendChild(promo);
    }

    node.appendChild(body);
    return node;
  }

  // === Счётчики полей ===
  function updateCounters() {
    var description = $("description");
    if (description) {
      $("descNote").textContent = description.value.length + " / " + (state.dicts.limits.description_max || 1000);
    }
  }

  // === Запуск ===
  function bindEvents() {
    Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (tab) {
      tab.addEventListener("click", function () { showView(tab.dataset.view); });
    });
    Array.prototype.forEach.call(document.querySelectorAll("[data-legal]"), function (link) {
      link.addEventListener("click", function (event) {
        event.preventDefault();
        openLegal(link.dataset.legal);
      });
    });
    $("consentSave").addEventListener("click", saveConsent);
    $("createForm").addEventListener("submit", submitForm);
    $("photoInput").addEventListener("change", function (event) {
      Array.prototype.forEach.call(event.target.files || [], uploadPhoto);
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
        toast("Возьмите номер можно вручную — поле уже открыто");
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

  function boot() {
    state.initData = readInitData();
    bindEvents();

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
        $("heroHint").textContent = "Подать объявление — за минуту";
        loadDraft();
        renderCities();
        renderCategories();
        renderPhotos();
        renderCityFilter();
        renderConsent();
        updateCounters();
        showView("create");
      })
      .catch(function (error) {
        $("heroHint").textContent = "Не удалось запустить: " + error.message;
        $("createForm").hidden = true;
      });

    if (bridge && bridge.enableClosingConfirmation) {
      // Предупреждение, если закрывают с заполненной формой
      var checkDirty = function () {
        var filled = $("title").value || $("description").value || $("photos").length;
        if (filled) bridge.enableClosingConfirmation();
        else bridge.disableClosingConfirmation();
      };
      setInterval(checkDirty, 4000);
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
