(function () {
  'use strict';

  var selector = 'input[type="file"]';
  var observed = new WeakSet();

  function isHidden(input) {
    var style = window.getComputedStyle(input);
    return input.hidden || style.display === 'none' || style.visibility === 'hidden';
  }

  function dropTarget(input) {
    if (!isHidden(input)) return input.parentElement || input;
    var previous = input.previousElementSibling;
    if (previous && previous.classList.contains('upload-zone')) return previous;
    return input.closest('label') || input.parentElement || input;
  }

  function supportsFile(input, file) {
    var accept = (input.getAttribute('accept') || '').toLowerCase().split(',').map(function (part) {
      return part.trim();
    }).filter(Boolean);
    if (!accept.length) return true;
    var name = (file.name || '').toLowerCase();
    return accept.some(function (rule) {
      if (rule.charAt(0) === '.') return name.endsWith(rule);
      if (rule.slice(-2) === '/*') return (file.type || '').toLowerCase().indexOf(rule.slice(0, -1)) === 0;
      return (file.type || '').toLowerCase() === rule;
    });
  }

  function updateLabel(input) {
    var target = input.__fileDropTarget;
    var status = input.__fileDropStatus;
    if (!status) return;
    var files = Array.prototype.slice.call(input.files || []);
    if (!files.length) {
      status.textContent = 'Drop file' + (input.multiple ? 's' : '') + ' here, or click to browse';
      status.classList.remove('has-files');
      return;
    }
    status.textContent = files.map(function (file) { return file.name; }).join(', ');
    status.classList.add('has-files');
    if (target) target.setAttribute('title', status.textContent);
  }

  function attach(input) {
    if (observed.has(input) || input.disabled) return;
    var target = dropTarget(input);
    if (!target || target.closest('.upload-drop-zone')) return;

    observed.add(input);
    input.__fileDropTarget = target;
    target.classList.add('file-drop-target');
    target.setAttribute('data-file-drop-target', 'true');

    var status = document.createElement('span');
    status.className = 'file-drop-hint';
    status.setAttribute('aria-live', 'polite');
    target.appendChild(status);
    input.__fileDropStatus = status;
    updateLabel(input);

    input.addEventListener('change', function () { updateLabel(input); });
    target.addEventListener('dragenter', function (event) {
      if (!event.dataTransfer || !Array.prototype.some.call(event.dataTransfer.types || [], function (type) { return type === 'Files'; })) return;
      event.preventDefault();
      target.classList.add('file-drop-active');
    });
    target.addEventListener('dragover', function (event) {
      if (!event.dataTransfer || !Array.prototype.some.call(event.dataTransfer.types || [], function (type) { return type === 'Files'; })) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'copy';
      target.classList.add('file-drop-active');
    });
    target.addEventListener('dragleave', function (event) {
      if (event.relatedTarget && target.contains(event.relatedTarget)) return;
      target.classList.remove('file-drop-active');
    });
    target.addEventListener('drop', function (event) {
      var dropped = event.dataTransfer && Array.prototype.slice.call(event.dataTransfer.files || []);
      if (!dropped || !dropped.length) return;
      event.preventDefault();
      event.stopPropagation();
      target.classList.remove('file-drop-active');
      var accepted = dropped.filter(function (file) { return supportsFile(input, file); });
      if (!input.multiple) accepted = accepted.slice(0, 1);
      if (!accepted.length) {
        status.textContent = 'That file type is not accepted.';
        status.classList.remove('has-files');
        return;
      }
      var transfer = new DataTransfer();
      accepted.forEach(function (file) { transfer.items.add(file); });
      input.files = transfer.files;
      input.dispatchEvent(new Event('change', { bubbles: true }));
    });
  }

  function scan(root) {
    if (root.matches && root.matches(selector)) attach(root);
    if (root.querySelectorAll) root.querySelectorAll(selector).forEach(attach);
  }

  function start() {
    scan(document);
    new MutationObserver(function (records) {
      records.forEach(function (record) {
        record.addedNodes.forEach(function (node) {
          if (node.nodeType === 1) scan(node);
        });
      });
    }).observe(document.body, { childList: true, subtree: true });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();
})();
