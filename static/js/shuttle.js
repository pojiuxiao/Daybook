// 双栏穿梭框：左「待选」右「已选」，把选中的可见用户从待选移到已选。
// 右栏 #selUsers 即最终的 name="allowed_viewers" 提交字段；提交前全选其选项使其全部上报。
(function () {
  var avail = document.getElementById("availUsers");
  var sel = document.getElementById("selUsers");
  if (!avail || !sel) return;

  // 预置：编辑页把已选人员从待选移到已选（data-preset 标记）
  Array.prototype.slice
    .call(avail.querySelectorAll("option[data-preset]"))
    .forEach(function (o) { sel.appendChild(o); });

  // 移动按钮：→ 加入已选 / ← 移回待选
  Array.prototype.slice.call(document.querySelectorAll(".shuttle-mv")).forEach(function (btn) {
    btn.addEventListener("click", function () {
      var from = document.getElementById(btn.getAttribute("data-from"));
      var to = document.getElementById(btn.getAttribute("data-to"));
      if (!from || !to) return;
      Array.prototype.slice.call(from.selectedOptions).forEach(function (o) {
        o.selected = false; // 移过去后清掉选中态，避免下次误把整批移回
        to.appendChild(o);
      });
      updateCount();
    });
  });

  // 双击条目直接穿梭到对面（纯增强，不影响原有按钮行为）
  [avail, sel].forEach(function (box) {
    box.addEventListener("dblclick", function (e) {
      var o = e.target;
      if (o && o.tagName === "OPTION") {
        o.selected = false; // 同上：穿梭后清除选中态
        (box === avail ? sel : avail).appendChild(o);
        updateCount();
      }
    });
  });

  // 待选搜索：按用户名或人员名实时过滤
  var filter = document.getElementById("shuttleFilter");
  if (filter) {
    filter.addEventListener("input", function () {
      var q = filter.value.trim().toLowerCase();
      Array.prototype.slice.call(avail.options).forEach(function (o) {
        var t = (o.text || "").toLowerCase();
        o.style.display = !q || t.indexOf(q) !== -1 ? "" : "none";
      });
    });
  }

  // 提交前把已选栏所有选项置为 selected，确保全部随表单上报
  var form = sel.closest("form");
  if (form) {
    form.addEventListener("submit", function () {
      Array.prototype.slice.call(sel.options).forEach(function (o) { o.selected = true; });
    });
  }

  function updateCount() {
    var c = document.getElementById("selCount");
    if (c) c.textContent = sel.options.length;
  }
  updateCount();
})();
