(function () {
  "use strict";

  const PRODUCTS_URL = "/api/products";
  const LEADS_URL = "/api/leads";
  const REQUEST_TIMEOUT_MS = 12000;
  const LEAD_SESSION_KEY = "tokovaya.lead.v1";
  const SAFE_ID_PATTERN = /^[a-z0-9-]+$/i;

  const productGrid = document.getElementById("product-grid");
  const catalogStatus = document.getElementById("catalog-status");
  const catalogMeta = document.getElementById("catalog-meta");
  const heroImage = document.getElementById("hero-image");

  const leadDialog = document.getElementById("lead-dialog");
  const dialogCloseBtn = document.getElementById("dialog-close");
  const selectedModelName = document.getElementById("selected-model-name");
  const selectedModelPower = document.getElementById("selected-model-power");
  const leadForm = document.getElementById("lead-form");
  const leadNameInput = document.getElementById("lead-name");
  const leadContactInput = document.getElementById("lead-contact");
  const leadNameError = document.getElementById("lead-name-error");
  const leadContactError = document.getElementById("lead-contact-error");
  const formStatus = document.getElementById("form-status");
  const leadSubmitBtn = document.getElementById("lead-submit");
  const leadCancelBtn = document.getElementById("lead-cancel");
  const leadSuccessBox = document.getElementById("lead-success");
  const leadSuccessTitle = document.getElementById("lead-success-title");
  const leadSuccessDetail = document.getElementById("lead-success-detail");
  const leadSuccessCloseBtn = document.getElementById("lead-success-close");

  let isLoadingProducts = false;
  let selectedProduct = null;
  let lastTriggerButton = null;
  let pendingAttempt = null;
  let activeLeadController = null;
  let isCompletedSubmission = false;

  function generateUuidV4() {
    if (
      typeof window.crypto !== "undefined" &&
      typeof window.crypto.randomUUID === "function"
    ) {
      return window.crypto.randomUUID();
    }

    if (
      typeof window.crypto !== "undefined" &&
      typeof window.crypto.getRandomValues === "function"
    ) {
      const bytes = new Uint8Array(16);
      window.crypto.getRandomValues(bytes);
      bytes[6] = (bytes[6] & 0x0f) | 0x40;
      bytes[8] = (bytes[8] & 0x3f) | 0x80;
      const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0"));
      return (
        hex.slice(0, 4).join("") +
        "-" +
        hex.slice(4, 6).join("") +
        "-" +
        hex.slice(6, 8).join("") +
        "-" +
        hex.slice(8, 10).join("") +
        "-" +
        hex.slice(10, 16).join("")
      );
    }

    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (ch) => {
      const rand = Math.floor(Math.random() * 16);
      const value = ch === "x" ? rand : (rand & 0x3) | 0x8;
      return value.toString(16);
    });
  }

  function formatPower(powerKw) {
    if (typeof powerKw === "number" && Number.isFinite(powerKw)) {
      return String(powerKw) + " кВт";
    }
    if (typeof powerKw === "string" && powerKw.trim() !== "") {
      return powerKw.trim() + " кВт";
    }
    return "—";
  }

  function formatModelCount(count) {
    const mod100 = count % 100;
    const mod10 = count % 10;
    if (mod100 >= 11 && mod100 <= 14) {
      return count + " моделей";
    }
    if (mod10 === 1) {
      return count + " модель";
    }
    if (mod10 >= 2 && mod10 <= 4) {
      return count + " модели";
    }
    return count + " моделей";
  }

  function getProductImagePath(productId) {
    if (typeof productId === "string" && SAFE_ID_PATTERN.test(productId)) {
      return "/assets/" + productId + ".webp";
    }
    return null;
  }

  function attachImageFallback(imgEl, fallbackText) {
    imgEl.addEventListener("error", () => {
      const parent = imgEl.parentElement;
      if (!parent) {
        return;
      }
      const fallback = document.createElement("span");
      fallback.className = "media-fallback";
      fallback.textContent = fallbackText;
      parent.replaceChildren(fallback);
    });
  }

  async function fetchJson(url, options, controller = new AbortController()) {
    let timedOut = false;
    const timerId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, REQUEST_TIMEOUT_MS);

    try {
      const response = await window.fetch(url, {
        ...options,
        signal: controller.signal,
      });
      let data;
      try {
        data = await response.json();
      } catch (error) {
        if (!(error instanceof SyntaxError)) throw error;
        data = null;
      }
      return { response, data };
    } catch (error) {
      if (timedOut) {
        const timeoutError = new Error("TIMEOUT");
        timeoutError.name = "TimeoutError";
        throw timeoutError;
      }
      throw error;
    } finally {
      window.clearTimeout(timerId);
    }
  }

  /* Catalog rendering */

  function showCatalogStatus(message, options) {
    const { isError = false, actionLabel = null, onAction = null } = options || {};
    catalogStatus.className = isError ? "catalog-status is-error" : "catalog-status";
    catalogStatus.setAttribute("role", isError ? "alert" : "status");
    catalogStatus.hidden = false;

    const text = document.createElement("p");
    text.className = "catalog-status-text";
    text.textContent = message;

    const nodes = [text];

    if (actionLabel && typeof onAction === "function") {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-secondary";
      btn.textContent = actionLabel;
      btn.addEventListener("click", onAction);
      nodes.push(btn);
    }

    catalogStatus.replaceChildren(...nodes);
  }

  function hideCatalogStatus() {
    catalogStatus.hidden = true;
    catalogStatus.replaceChildren();
  }

  function renderCatalogSkeleton() {
    const fragment = document.createDocumentFragment();
    for (let i = 0; i < 3; i += 1) {
      const item = document.createElement("li");
      item.className = "skeleton-card";
      item.setAttribute("aria-hidden", "true");

      const media = document.createElement("div");
      media.className = "skeleton-box skeleton-media";

      const line1 = document.createElement("div");
      line1.className = "skeleton-box skeleton-line";

      const line2 = document.createElement("div");
      line2.className = "skeleton-box skeleton-line-short";

      const btn = document.createElement("div");
      btn.className = "skeleton-box skeleton-btn";

      item.append(media, line1, line2, btn);
      fragment.append(item);
    }
    productGrid.replaceChildren(fragment);
  }

  function createProductCard(product) {
    const li = document.createElement("li");
    li.className = "product-card";

    const mediaFrame = document.createElement("div");
    mediaFrame.className = "media-frame card-media";

    const imagePath = getProductImagePath(product.id);
    if (imagePath) {
      const img = document.createElement("img");
      img.src = imagePath;
      img.alt = product.name;
      img.width = 800;
      img.height = 600;
      img.loading = "lazy";
      img.decoding = "async";
      attachImageFallback(img, product.name);
      mediaFrame.append(img);
    } else {
      const fallback = document.createElement("span");
      fallback.className = "media-fallback";
      fallback.textContent = product.name;
      mediaFrame.append(fallback);
    }

    const body = document.createElement("div");
    body.className = "card-body";

    const title = document.createElement("h3");
    title.className = "card-title";
    title.textContent = product.name;

    const spec = document.createElement("p");
    spec.className = "card-spec";
    spec.append("Мощность");
    const specValue = document.createElement("strong");
    specValue.textContent = formatPower(product.power_kw);
    spec.append(specValue);

    const cta = document.createElement("button");
    cta.type = "button";
    cta.className = "btn btn-primary card-cta";
    cta.textContent = "Узнать цену";
    cta.addEventListener("click", () => {
      openLeadDialog(product, cta);
    });

    body.append(title, spec, cta);
    li.append(mediaFrame, body);
    return li;
  }

  function renderProducts(items) {
    const fragment = document.createDocumentFragment();
    items.forEach((item) => {
      fragment.append(createProductCard(item));
    });
    productGrid.replaceChildren(fragment);
  }

  async function loadProducts() {
    if (isLoadingProducts) {
      return;
    }

    isLoadingProducts = true;
    productGrid.setAttribute("aria-busy", "true");
    catalogMeta.textContent = "Загрузка…";
    showCatalogStatus("Загрузка каталога оборудования…", { isError: false });
    renderCatalogSkeleton();

    try {
      const { response, data } = await fetchJson(
        PRODUCTS_URL,
        {
          method: "GET",
          headers: { Accept: "application/json" },
        }
      );

      if (!response.ok) {
        throw new Error("HTTP_" + response.status);
      }

      if (!data || !Array.isArray(data.items)) {
        throw new Error("INVALID_PAYLOAD");
      }

      const validItems = data.items.filter(
        (item) =>
          item &&
          typeof item.id === "string" &&
          item.id.trim() !== "" &&
          typeof item.name === "string" &&
          item.name.trim() !== ""
      );

      if (validItems.length === 0) {
        productGrid.replaceChildren();
        catalogMeta.textContent = "0 моделей";
        showCatalogStatus("Каталог сейчас пуст. Попробуйте обновить позже.", {
          isError: false,
          actionLabel: "Обновить",
          onAction: loadProducts,
        });
        return;
      }

      hideCatalogStatus();
      catalogMeta.textContent = formatModelCount(validItems.length);
      renderProducts(validItems);
      restoreLeadSession(validItems);
    } catch (error) {
      productGrid.replaceChildren();
      catalogMeta.textContent = "Ошибка загрузки";
      const message =
        error && error.name === "TimeoutError"
          ? "Превышено время ожидания при загрузке каталога. Попробуйте повторить."
          : "Не удалось загрузить каталог. Проверьте соединение и попробуйте снова.";
      showCatalogStatus(message, {
        isError: true,
        actionLabel: "Повторить",
        onAction: loadProducts,
      });
    } finally {
      isLoadingProducts = false;
      productGrid.setAttribute("aria-busy", "false");
    }
  }

  /* Lead dialog & form */

  function storeLeadSession(state) {
    try {
      if (state) {
        window.sessionStorage.setItem(LEAD_SESSION_KEY, JSON.stringify(state));
      } else {
        window.sessionStorage.removeItem(LEAD_SESSION_KEY);
      }
    } catch {
      // The form still works when the browser disables session storage.
    }
  }

  function saveLeadDraft(open = leadDialog.open) {
    if (!selectedProduct || isCompletedSubmission) return;
    const name = leadNameInput.value;
    const contact = leadContactInput.value;
    const attemptKey = pendingAttempt && pendingAttempt.signature === JSON.stringify(currentLeadPayload())
      ? pendingAttempt.key : null;
    storeLeadSession(name || contact || attemptKey ? {
      productId: selectedProduct.id, name, contact, open, attemptKey,
    } : null);
  }

  function restoreLeadSession(products) {
    let state;
    try {
      state = JSON.parse(window.sessionStorage.getItem(LEAD_SESSION_KEY));
    } catch {
      return;
    }
    if (!state) return;
    const index = products.findIndex((product) => product.id === state.productId);
    if (index < 0) return;
    const product = products[index];
    const trigger = productGrid.children[index].querySelector("button");
    if (Number.isSafeInteger(state.leadId) && state.leadId > 0) {
      openLeadDialog(product, trigger);
      showLeadSuccess(state.leadId);
      return;
    }
    if (typeof state.name !== "string" || typeof state.contact !== "string") return;
    selectedProduct = product;
    leadNameInput.value = state.name;
    leadContactInput.value = state.contact;
    if (typeof state.attemptKey === "string") {
      pendingAttempt = { key: state.attemptKey, signature: JSON.stringify(currentLeadPayload()) };
      setSubmitButtonMode("retry");
      showFormStatus("Подтверждение ещё не получено. Повторите отправку, чтобы узнать номер заявки.");
    }
    if (state.open) openLeadDialog(product, trigger);
  }

  function setFieldError(inputEl, errorEl, message) {
    errorEl.textContent = message;
    if (message) {
      inputEl.setAttribute("aria-invalid", "true");
    } else {
      inputEl.removeAttribute("aria-invalid");
    }
  }

  function clearAllFieldErrors() {
    setFieldError(leadNameInput, leadNameError, "");
    setFieldError(leadContactInput, leadContactError, "");
  }

  function showFormStatus(message) {
    formStatus.textContent = message;
    formStatus.hidden = false;
  }

  function clearFormStatus() {
    formStatus.textContent = "";
    formStatus.hidden = true;
  }

  function setSubmitButtonMode(mode) {
    if (mode === "submitting") {
      leadSubmitBtn.disabled = true;
      leadSubmitBtn.setAttribute("aria-busy", "true");
      leadSubmitBtn.textContent = "Отправка…";
      leadNameInput.readOnly = true;
      leadContactInput.readOnly = true;
      return;
    }

    leadSubmitBtn.disabled = false;
    leadSubmitBtn.removeAttribute("aria-busy");
    leadNameInput.readOnly = false;
    leadContactInput.readOnly = false;
    leadSubmitBtn.textContent = mode === "retry" ? "Повторить" : "Отправить заявку";
  }

  function resetDialogToForm(clearInputs) {
    isCompletedSubmission = false;
    leadSuccessBox.hidden = true;
    leadForm.hidden = false;
    clearAllFieldErrors();
    clearFormStatus();
    setSubmitButtonMode("default");
    if (clearInputs) {
      leadForm.reset();
    }
  }

  function openLeadDialog(product, triggerButton) {
    const isDifferentProduct = !selectedProduct || selectedProduct.id !== product.id;
    selectedProduct = product;
    lastTriggerButton = triggerButton || document.activeElement;

    selectedModelName.textContent = product.name;
    selectedModelPower.textContent = formatPower(product.power_kw);

    if (isCompletedSubmission) {
      pendingAttempt = null;
      resetDialogToForm(true);
    } else if (isDifferentProduct) {
      pendingAttempt = null;
      resetDialogToForm(false);
    } else {
      clearAllFieldErrors();
      if (!pendingAttempt) {
        clearFormStatus();
        setSubmitButtonMode("default");
      }
    }

    if (typeof leadDialog.showModal === "function") {
      if (!leadDialog.open) {
        leadDialog.showModal();
      }
    } else {
      leadDialog.setAttribute("open", "");
    }

    leadNameInput.focus();
    saveLeadDraft();
  }

  function restoreTriggerFocus() {
    if (
      lastTriggerButton &&
      typeof lastTriggerButton.focus === "function" &&
      document.contains(lastTriggerButton)
    ) {
      lastTriggerButton.focus();
    }
  }

  function stopWaitingForLead() {
    if (activeLeadController) {
      activeLeadController.abort();
      activeLeadController = null;
      setSubmitButtonMode("retry");
      showFormStatus("Подтверждение ещё не получено. Повторите отправку, чтобы узнать номер заявки.");
    }
  }

  function closeLeadDialog() {
    stopWaitingForLead();
    if (isCompletedSubmission) {
      storeLeadSession(null);
    } else {
      saveLeadDraft(false);
    }

    if (typeof leadDialog.close === "function") {
      if (leadDialog.open) {
        leadDialog.close();
      }
    } else {
      leadDialog.removeAttribute("open");
      restoreTriggerFocus();
    }
  }

  function currentLeadPayload() {
    return {
      product_id: selectedProduct.id,
      name: leadNameInput.value.trim(),
      contact: leadContactInput.value.trim(),
    };
  }

  function validateLeadFields(payload) {
    const trimmedName = payload.name;
    const trimmedContact = payload.contact;

    let firstInvalid = null;

    if (trimmedName.length < 1) {
      setFieldError(leadNameInput, leadNameError, "Укажите имя (от 1 до 80 символов).");
      firstInvalid = firstInvalid || leadNameInput;
    } else if (trimmedName.length > 80) {
      setFieldError(leadNameInput, leadNameError, "Имя должно быть не длиннее 80 символов.");
      firstInvalid = firstInvalid || leadNameInput;
    } else {
      setFieldError(leadNameInput, leadNameError, "");
    }

    if (trimmedContact.length < 3) {
      setFieldError(
        leadContactInput,
        leadContactError,
        "Укажите контакт — от 3 до 120 символов (телефон, email или Telegram)."
      );
      firstInvalid = firstInvalid || leadContactInput;
    } else if (trimmedContact.length > 120) {
      setFieldError(
        leadContactInput,
        leadContactError,
        "Контакт должен быть не длиннее 120 символов."
      );
      firstInvalid = firstInvalid || leadContactInput;
    } else {
      setFieldError(leadContactInput, leadContactError, "");
    }

    if (firstInvalid) {
      firstInvalid.focus();
      return false;
    }

    return true;
  }

  function showLeadSuccess(leadId) {
    isCompletedSubmission = true;
    pendingAttempt = null;
    leadForm.reset();
    storeLeadSession({ productId: selectedProduct.id, leadId });
    leadForm.hidden = true;
    clearFormStatus();

    leadSuccessTitle.textContent = "Заявка №" + String(leadId) + " принята";
    leadSuccessDetail.textContent = "Менеджер свяжется с вами по указанному контакту.";

    leadSuccessBox.hidden = false;
    leadSuccessBox.focus();
  }

  async function handleLeadSubmit(event) {
    event.preventDefault();

    if (activeLeadController || !selectedProduct || isCompletedSubmission) {
      return;
    }

    clearFormStatus();
    const payload = currentLeadPayload();
    if (!validateLeadFields(payload)) {
      return;
    }
    const signature = JSON.stringify(payload);

    if (!pendingAttempt || pendingAttempt.signature !== signature) {
      pendingAttempt = {
        key: generateUuidV4(),
        signature,
      };
    }

    const idempotencyKey = pendingAttempt.key;
    saveLeadDraft();

    const controller = new AbortController();
    activeLeadController = controller;
    setSubmitButtonMode("submitting");

    let nextButtonMode = "default";

    try {
      const { response, data } = await fetchJson(
        LEADS_URL,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Accept: "application/json",
            "Idempotency-Key": idempotencyKey,
          },
          body: JSON.stringify(payload),
        },
        controller
      );

      if (activeLeadController !== controller) return;

      if (response.status === 201 || response.status === 200) {
        if (
          data && Number.isSafeInteger(data.id) && data.id > 0
        ) {
          showLeadSuccess(data.id);
          return;
        }
        nextButtonMode = "retry";
        showFormStatus("Сервер вернул некорректный ответ. Попробуйте повторить отправку.");
        return;
      }

      if (response.status === 409) {
        pendingAttempt = null;
        nextButtonMode = "default";
        showFormStatus(
          "С этими данными не удалось подтвердить заявку. Проверьте поля и отправьте новую заявку."
        );
        return;
      }

      if (response.status === 422) {
        pendingAttempt = null;
        nextButtonMode = "default";
        const serverMessage =
          data && typeof data.message === "string" && data.message.trim() !== ""
            ? data.message.trim()
            : "Проверьте правильность заполнения полей и попробуйте снова.";
        showFormStatus(serverMessage);
        return;
      }

      if (response.status >= 500) {
        nextButtonMode = "retry";
        showFormStatus(
          "Сервер временно недоступен. Повторите отправку, чтобы получить подтверждение."
        );
        return;
      }

      pendingAttempt = null;
      nextButtonMode = "default";
      const fallbackMessage =
        data && typeof data.message === "string" && data.message.trim() !== ""
          ? data.message.trim()
          : "Не удалось оформить заявку. Проверьте данные и попробуйте снова.";
      showFormStatus(fallbackMessage);
    } catch (error) {
      if (activeLeadController !== controller) return;

      nextButtonMode = "retry";
      if (error && error.name === "TimeoutError") {
        showFormStatus(
          "Ответ не пришёл вовремя. Повторите отправку, чтобы узнать номер заявки."
        );
      } else {
        showFormStatus(
          "Не удалось получить подтверждение. Проверьте соединение и повторите отправку."
        );
      }
    } finally {
      if (activeLeadController === controller) {
        activeLeadController = null;
        if (!isCompletedSubmission) {
          setSubmitButtonMode(nextButtonMode);
          saveLeadDraft();
        }
      }
    }
  }

  function handleFieldChange(inputEl, errorEl) {
    pendingAttempt = null;
    saveLeadDraft();
    setFieldError(inputEl, errorEl, "");
    clearFormStatus();
    if (!activeLeadController) {
      setSubmitButtonMode("default");
    }
  }

  /* Event bindings */

  if (heroImage) {
    attachImageFallback(heroImage, "Дизельный генератор ДГ-100");
  }

  leadForm.addEventListener("submit", handleLeadSubmit);
  window.addEventListener("pagehide", () => saveLeadDraft());

  leadNameInput.addEventListener("input", () => {
    handleFieldChange(leadNameInput, leadNameError);
  });

  leadContactInput.addEventListener("input", () => {
    handleFieldChange(leadContactInput, leadContactError);
  });

  dialogCloseBtn.addEventListener("click", closeLeadDialog);
  leadCancelBtn.addEventListener("click", () => {
    if (!pendingAttempt) leadForm.reset();
    closeLeadDialog();
  });
  leadSuccessCloseBtn.addEventListener("click", closeLeadDialog);

  leadDialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    closeLeadDialog();
  });

  leadDialog.addEventListener("close", () => {
    if (leadDialog.open) return;
    restoreTriggerFocus();
  });

  leadDialog.addEventListener("click", (event) => {
    if (event.target === leadDialog) {
      closeLeadDialog();
    }
  });

  loadProducts();
})();
