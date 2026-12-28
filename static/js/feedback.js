(function () {
  var openButton = document.getElementById("feedbackOpen");
  var overlay = document.getElementById("feedbackOverlay");
  var form = document.getElementById("feedbackForm");
  var fileInput = document.getElementById("feedbackScreenshot");
  var preview = document.getElementById("feedbackPreview");
  var status = document.getElementById("feedbackStatus");
  var submitButton = document.getElementById("feedbackSubmit");
  var objectUrl = null;
  if (!openButton || !overlay || !form) return;
  var storageKey = "feedbackLauncherPosition:" + (openButton.getAttribute("data-user-id") || "user");
  var dragState = null;
  var suppressNextClick = false;

  function applyPosition(left, top) {
    var maxLeft = Math.max(0, window.innerWidth - openButton.offsetWidth);
    var maxTop = Math.max(0, window.innerHeight - openButton.offsetHeight);
    var position = {
      left: Math.max(0, Math.min(left, maxLeft)),
      top: Math.max(0, Math.min(top, maxTop))
    };
    openButton.style.left = position.left + "px";
    openButton.style.top = position.top + "px";
    openButton.style.right = "auto";
    openButton.style.bottom = "auto";
    return position;
  }

  function savePosition(position) {
    try {
      window.localStorage.setItem(storageKey, JSON.stringify(position));
    } catch (error) {
      console.warn("Could not save the feedback button position.", error);
    }
  }

  function saveCurrentPosition() {
    var left = parseFloat(openButton.style.left);
    var top = parseFloat(openButton.style.top);
    if (!isFinite(left) || !isFinite(top)) {
      var rect = openButton.getBoundingClientRect();
      left = rect.left;
      top = rect.top;
    }
    savePosition(applyPosition(left, top));
  }

  try {
    var savedPosition = JSON.parse(window.localStorage.getItem(storageKey) || "null");
    if (savedPosition && typeof savedPosition.left === "number" && typeof savedPosition.top === "number") {
      applyPosition(savedPosition.left, savedPosition.top);
    }
  } catch (error) {
    console.warn("Could not restore the feedback button position.", error);
  }

  openButton.addEventListener("pointerdown", function (event) {
    if (event.button !== 0 || !event.isPrimary) return;
    openButton.classList.add("is-dragging");
    var rect = openButton.getBoundingClientRect();
    dragState = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      left: rect.left,
      top: rect.top,
      moved: false
    };
    openButton.setPointerCapture(event.pointerId);
  });

  openButton.addEventListener("pointermove", function (event) {
    if (!dragState || dragState.pointerId !== event.pointerId) return;
    var deltaX = event.clientX - dragState.startX;
    var deltaY = event.clientY - dragState.startY;
    if (!dragState.moved && deltaX * deltaX + deltaY * deltaY < 25) return;
    dragState.moved = true;
    event.preventDefault();
    applyPosition(dragState.left + deltaX, dragState.top + deltaY);
  });

  function endDrag(event) {
    if (!dragState || dragState.pointerId !== event.pointerId) return;
    var moved = dragState.moved;
    dragState = null;
    openButton.classList.remove("is-dragging");
    if (!moved) return;
    saveCurrentPosition();
    suppressNextClick = true;
    window.setTimeout(function () {
      suppressNextClick = false;
    }, 0);
  }

  openButton.addEventListener("pointerup", endDrag);
  openButton.addEventListener("pointercancel", endDrag);
  openButton.addEventListener("click", function (event) {
    if (!suppressNextClick) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    suppressNextClick = false;
  }, true);

  openButton.addEventListener("keydown", function (event) {
    var offsets = {
      ArrowLeft: [-1, 0],
      ArrowRight: [1, 0],
      ArrowUp: [0, -1],
      ArrowDown: [0, 1]
    };
    var offset = offsets[event.key];
    if (!offset) return;
    event.preventDefault();
    var rect = openButton.getBoundingClientRect();
    var step = event.shiftKey ? 30 : 10;
    var position = applyPosition(rect.left + offset[0] * step, rect.top + offset[1] * step);
    savePosition(position);
  });

  window.addEventListener("resize", saveCurrentPosition);

  function setStatus(message, kind) {
    status.textContent = message || "";
    status.className = "feedback-status" + (kind ? " is-" + kind : "");
  }

  function close() {
    overlay.hidden = true;
    openButton.focus();
  }

  function clearPreview() {
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = null;
    preview.removeAttribute("src");
    preview.style.display = "none";
  }

  openButton.addEventListener("click", function () {
    overlay.hidden = false;
    document.getElementById("feedbackPageUrl").value = window.location.href;
    setStatus("", "");
    document.getElementById("feedbackDescription").focus();
  });

  overlay.querySelectorAll("[data-feedback-close]").forEach(function (button) {
    button.addEventListener("click", close);
  });
  overlay.addEventListener("click", function (event) {
    if (event.target === overlay) close();
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && !overlay.hidden) close();
  });

  fileInput.addEventListener("change", function () {
    clearPreview();
    var file = fileInput.files && fileInput.files[0];
    if (!file) return;
    if (!file.type || file.type.indexOf("image/") !== 0) {
      fileInput.value = "";
      setStatus("Choose an image file.", "error");
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      fileInput.value = "";
      setStatus("The image must be 5 MB or smaller.", "error");
      return;
    }
    objectUrl = URL.createObjectURL(file);
    preview.src = objectUrl;
    preview.style.display = "block";
    setStatus("", "");
  });

  overlay.addEventListener("paste", function (event) {
    if (overlay.hidden || !event.clipboardData) return;
    var items = Array.prototype.slice.call(event.clipboardData.items || []);
    var imageItem = items.find(function (item) {
      return item.kind === "file" && item.type && item.type.indexOf("image/") === 0;
    });
    if (!imageItem) return;
    var image = imageItem.getAsFile();
    if (!image) return;
    event.preventDefault();
    if (image.size > 5 * 1024 * 1024) {
      setStatus("The image must be 5 MB or smaller.", "error");
      return;
    }
    var extension = (image.type.split("/")[1] || "png").replace("jpeg", "jpg");
    var pastedFile = new File(
      [image],
      "pasted-screenshot-" + Date.now() + "." + extension,
      { type: image.type }
    );
    var transfer = new DataTransfer();
    transfer.items.add(pastedFile);
    fileInput.files = transfer.files;
    fileInput.dispatchEvent(new Event("change", { bubbles: true }));
  });

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    submitButton.disabled = true;
    setStatus("Sending feedback…", "");
    fetch(form.action, {
      method: "POST",
      credentials: "same-origin",
      headers: { Accept: "application/json" },
      body: new FormData(form)
    }).then(function (response) {
      return response.json().catch(function () {
        return { ok: false, message: "The server returned an unreadable response." };
      }).then(function (payload) {
        if (!response.ok || !payload.ok) {
          var message = payload.message || "Please check the feedback form and try again.";
          if (payload.errors) {
            Object.keys(payload.errors).some(function (field) {
              if (!payload.errors[field].length) return false;
              message = payload.errors[field][0].message;
              return true;
            });
          }
          throw new Error(message);
        }
        form.reset();
        clearPreview();
        setStatus(payload.message, "success");
      });
    }).catch(function (error) {
      setStatus(error.message || "Feedback could not be sent. Please try again.", "error");
    }).then(function () {
      submitButton.disabled = false;
    });
  });
})();
