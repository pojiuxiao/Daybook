/* 事件拆解：动态增删任务行 + 选任务类型后预览将铺开的固定步骤 */
(function () {
  var container = document.getElementById('splitRows');
  var tpl = document.getElementById('rowTpl');
  var addBtn = document.getElementById('addRowBtn');
  if (!container || !tpl) return;

  var dataEl = document.getElementById('typeStepsData');
  var typeData = {};
  if (dataEl) {
    try { typeData = JSON.parse(dataEl.textContent || '{}'); } catch (e) { typeData = {}; }
  }

  function renumber() {
    var rows = container.querySelectorAll('.split-row');
    for (var i = 0; i < rows.length; i++) {
      var idx = rows[i].querySelector('.idx');
      if (idx) idx.textContent = i + 1;
    }
  }

  // 选了类型 → 在行下方列出这一步会铺开的阶段，并把第一个阶段的默认科室/责任人带进来
  function showTypePreview(row, val) {
    var hint = row.querySelector('.c-type-hint');
    if (!hint) return;
    var info = typeData[val];
    if (!info || !info.steps || !info.steps.length) {
      hint.hidden = true;
      hint.textContent = '';
      return;
    }
    var names = info.steps.map(function (s) { return s.name; });
    var days = info.steps.reduce(function (a, s) { return a + (parseInt(s.days, 10) || 0); }, 0);
    hint.innerHTML = '将铺开 <b>' + info.steps.length + ' 步</b>：' + names.join(' → ')
      + (days ? '　预计共 <b>' + days + ' 天</b>，按完成时限倒排各步时限' : '');
    hint.hidden = false;

    var first = info.steps[0];
    var deptSel = row.querySelector('.c-dept');
    var ownerSel = row.querySelector('.c-owner');
    if (deptSel && !deptSel.value && first.dept) deptSel.value = first.dept;
    if (ownerSel && !ownerSel.value && first.owner) ownerSel.value = first.owner;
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
    var typeSel = node.querySelector('.c-type');
    if (typeSel) {
      typeSel.addEventListener('change', function () {
        showTypePreview(node, typeSel.value);
      });
    }
    container.appendChild(node);
    renumber();
    var input = node.querySelector('input[name="title"]');
    if (input) input.focus();
    return node;
  }

  if (addBtn) addBtn.addEventListener('click', addRow);
  addRow();
})();
