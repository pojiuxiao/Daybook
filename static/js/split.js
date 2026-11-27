/* 事件拆解：动态增删任务行 */
(function () {
  var container = document.getElementById('splitRows');
  var tpl = document.getElementById('rowTpl');
  var addBtn = document.getElementById('addRowBtn');
  if (!container || !tpl) return;

  // 人员 → 科室 映射：选中责任人，责任科室自动带进来（选一次就好）
  var deptDataEl = document.getElementById('staffDeptData');
  var staffDept = {};
  if (deptDataEl) {
    try { staffDept = JSON.parse(deptDataEl.textContent || '{}'); } catch (e) { staffDept = {}; }
  }
  window.__staffDept = staffDept;

  // 按所选科室过滤某行的人员下拉：只保留该科室人员（已选项无论如何保留，脏数据保护）
  function filterOwnerInRow(ownerSel, deptVal) {
    if (!ownerSel) return;
    Array.prototype.forEach.call(ownerSel.options, function (opt) {
      if (!opt.value) return;
      if (opt.selected) return;
      var od = staffDept[opt.value] || "";
      opt.style.display = (!deptVal || od === deptVal) ? '' : 'none';
    });
  }

  function bindOwner(row) {
    var ownerSel = row.querySelector('select[name="owner"]');
    var deptSel = row.querySelector('select[name="dept"]');
    if (!ownerSel || !deptSel) return;
    // 选科室 → 人员栏只列该科室人员（需求3）
    deptSel.addEventListener('change', function () {
      filterOwnerInRow(ownerSel, deptSel.value);
    });
    ownerSel.addEventListener('change', function () {
      var name = ownerSel.value;
      var dept = staffDept[name];
      if (name && dept) {
        deptSel.value = dept;
        filterOwnerInRow(ownerSel, deptSel.value);
      }
    });
    // 初始化：按当前科室过滤
    filterOwnerInRow(ownerSel, deptSel.value);
  }

  function renumber() {
    var rows = container.querySelectorAll('.split-row');
    for (var i = 0; i < rows.length; i++) {
      var idx = rows[i].querySelector('.idx');
      if (idx) idx.textContent = i + 1;
    }
  }

  function addRow() {
    var node = tpl.content.firstElementChild.cloneNode(true);
    var del = node.querySelector('.del');
    if (del) {
      del.addEventListener('click', function () {
        node.remove();
        if (!container.children.length) addRow();
        renumber();
      });
    }
    bindOwner(node);
    container.appendChild(node);
    renumber();
    var input = node.querySelector('input[name="title"]');
    if (input) input.focus();
    return node;
  }

  if (addBtn) addBtn.addEventListener('click', addRow);
  addRow();
})();
