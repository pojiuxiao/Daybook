/* 文件导入区：拖拽落点 + 待上传清单。 */
(function () {
  "use strict";

  var MAX_MB = window.UPLOAD_MAX_MB || 100;
  var MAX_FILES = 30;
  var zone = document.getElementById("dropZone");
  var input = document.getElementById("fileInput");
  var list = document.getElementById("pickList");
  if (!zone || !input || !list) return;

  var picked = []; // 当前选中的 File 列表（用它重建 input，才能单独删掉某个）

  function human(n) {
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
    if (n < 1073741824) return (n / 1048576).toFixed(1) + " MB";
    return (n / 1073741824).toFixed(2) + " GB";
  }

  function extOf(name) {
    var i = name.lastIndexOf(".");
    return i < 0 ? "" : name.slice(i).toLowerCase();
  }

  var ALLOWED = (window.UPLOAD_EXTS || []).length
    ? window.UPLOAD_EXTS
    : ".pdf,.ofd,.doc,.docx,.wps,.rtf,.txt,.md,.xls,.xlsx,.et,.csv,.tsv,.ppt,.pptx,.dps,.jpg,.jpeg,.png,.gif,.bmp,.webp,.tif,.tiff,.heic,.zip,.rar,.7z,.xml,.json".split(",");

  function syncInput() {
    // 用 DataTransfer 把数组写回 input，保证表单提交的就是清单里的文件
    try {
      var dt = new DataTransfer();
      picked.forEach(function (f) { dt.items.add(f); });
      input.files = dt.files;
    } catch (e) {
      /* 老浏览器不支持，退化成"只能整体重选" */
    }
  }

  function addFiles(files) {
    var notes = [];
    Array.prototype.forEach.call(files, function (f) {
      var ext = extOf(f.name);
      if (ALLOWED.indexOf(ext) < 0) {
        notes.push("「" + f.name + "」格式 " + (ext || "未知") + " 不支持，已忽略");
        return;
      }
      if (f.size > MAX_MB * 1024 * 1024) {
        notes.push("「" + f.name + "」" + human(f.size) + "，超过 " + MAX_MB + "MB 上限，已忽略");
        return;
      }
      if (f.size === 0) {
        notes.push("「" + f.name + "」是空文件，已忽略");
        return;
      }
      var dup = picked.some(function (p) {
        return p.name === f.name && p.size === f.size && p.lastModified === f.lastModified;
      });
      if (dup) {
        notes.push("「" + f.name + "」已在清单里，未重复添加");
        return;
      }
      if (picked.length >= MAX_FILES) {
        notes.push("一次最多 " + MAX_FILES + " 个文件，超出的已忽略");
        return;
      }
      picked.push(f);
    });

    render(notes);
  }

  function render(notes) {
    list.innerHTML = "";

    picked.forEach(function (f, i) {
      var row = document.createElement("div");
      row.className = "pick-item";
      row.innerHTML =
        '<span class="pi-name"></span>' +
        '<span class="pi-size">' + human(f.size) + "</span>" +
        '<button type="button" class="pi-del" title="移除">×</button>';
      row.querySelector(".pi-name").textContent = f.name;
      row.querySelector(".pi-del").addEventListener("click", function () {
        picked.splice(i, 1);
        syncInput();
        render();
      });
      list.appendChild(row);
    });

    if (picked.length) {
      var bar = document.createElement("div");
      bar.className = "pick-foot";
      var total = picked.reduce(function (s, f) { return s + f.size; }, 0);
      bar.innerHTML =
        "已选 <b>" + picked.length + "</b> 个文件，合计 <b>" + human(total) + "</b>" +
        '<a href="javascript:void(0)" id="clearPick" style="margin-left:12px;">清空</a>';
      bar.querySelector("#clearPick").addEventListener("click", function () {
        picked = [];
        syncInput();
        render();
      });
      list.appendChild(bar);
    }

    (notes || []).forEach(function (msg) {
      var n = document.createElement("div");
      n.className = "pick-note";
      n.textContent = msg;
      list.appendChild(n);
    });
  }

  // 点选区
  zone.addEventListener("click", function (e) {
    if (e.target !== input) input.click();
  });

  input.addEventListener("change", function () {
    addFiles(input.files);
  });

  ["dragenter", "dragover"].forEach(function (ev) {
    zone.addEventListener(ev, function (e) {
      e.preventDefault();
      zone.classList.add("over");
    });
  });
  ["dragleave", "drop"].forEach(function (ev) {
    zone.addEventListener(ev, function (e) {
      e.preventDefault();
      zone.classList.remove("over");
    });
  });
  zone.addEventListener("drop", function (e) {
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
      addFiles(e.dataTransfer.files);
    }
  });

  // 直接拖到页面上也不让浏览器打开文件
  window.addEventListener("dragover", function (e) { e.preventDefault(); });
  window.addEventListener("drop", function (e) { e.preventDefault(); });

  // 提交时把文件全部置为已选（drop 进来的也要能用）
  var form = zone.closest("form");
  if (form) {
    form.addEventListener("submit", function () {
      syncInput();
    });
  }
})();
