/* 拆解行：多交付物清单（名称 + 是否必交）。
 * 每行拆解行内嵌一个 .deliv-box；本脚本负责：
 *   1) 动态增删交付物条目
 *   2) 把清单序列化进隐藏字段 deliv_json（结构化，后端据此建材料项）
 *   3) 同步拼名称到旧字段 deliverable（打印稿/详情展示仍读它）
 * 用事件委托 + MutationObserver，配合 split.js 动态增删任务行，无需改 split.js。
 */
(function () {
  var container = document.getElementById('splitRows');
  if (!container) return;

  function boxOf(node) {
    return node.closest ? node.closest('.deliv-box') : null;
  }

  // 造一个空交付物条目
  function makeItem(name, required) {
    var row = document.createElement('div');
    row.className = 'deliv-row';
    var input = document.createElement('input');
    input.type = 'text';
    input.className = 'd-name';
    input.maxLength = 200;
    input.placeholder = '交付物名称，例如：月度自查表';
    input.value = name || '';
    var label = document.createElement('label');
    label.className = 'd-required';
    var cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.className = 'd-req';
    cb.checked = !!required;
    label.appendChild(cb);
    label.appendChild(document.createTextNode(' 必交'));
    var del = document.createElement('button');
    del.type = 'button';
    del.className = 'd-del';
    del.title = '删除该交付物';
    del.textContent = '×';
    row.appendChild(input);
    row.appendChild(label);
    row.appendChild(del);
    return row;
  }

  // 把某个 .deliv-box 的条目同步到两个隐藏字段
  function sync(box) {
    if (!box) return;
    var items = [];
    Array.prototype.forEach.call(box.querySelectorAll('.deliv-row'), function (r) {
      var nameEl = r.querySelector('.d-name');
      var reqEl = r.querySelector('.d-req');
      var name = nameEl ? (nameEl.value || '').trim() : '';
      if (!name) return;                       // 空名不入库
      items.push({ name: name, required: !!(reqEl && reqEl.checked) });
    });
    var j = box.querySelector('input[name="deliv_json"]');
    var d = box.querySelector('input[name="deliverable"]');
    if (j) j.value = JSON.stringify(items);
    if (d) d.value = items.map(function (x) { return x.name; }).join('、');
  }

  // 新任务行：预置一个空交付物条目（留空即不建材料项）
  function initBox(box) {
    if (!box || box.dataset.ready === '1') return;
    box.dataset.ready = '1';
    var list = box.querySelector('.deliv-items');
    if (list && !list.children.length) list.appendChild(makeItem('', false));
    sync(box);
  }

  Array.prototype.forEach.call(container.querySelectorAll('.deliv-box'), initBox);

  // 事件委托：增删、输入、勾选
  container.addEventListener('click', function (e) {
    var t = e.target;
    if (!t) return;
    if (t.classList.contains('deliv-add')) {
      var box = boxOf(t);
      if (!box) return;
      var list = box.querySelector('.deliv-items');
      if (list) {
        list.appendChild(makeItem('', false));
        var last = list.querySelector('.deliv-row:last-child .d-name');
        if (last) last.focus();
      }
      sync(box);
      e.preventDefault();
    } else if (t.classList.contains('d-del')) {
      var b = boxOf(t);
      var r = t.closest('.deliv-row');
      if (r) r.remove();
      sync(b);
      e.preventDefault();
    }
  });

  container.addEventListener('input', function (e) {
    if (e.target && (e.target.classList.contains('d-name'))) sync(boxOf(e.target));
  });
  container.addEventListener('change', function (e) {
    if (e.target && e.target.classList.contains('d-req')) sync(boxOf(e.target));
  });

  // split.js 动态添加任务行后初始化新行的交付物框
  if (window.MutationObserver) {
    var mo = new MutationObserver(function (muts) {
      muts.forEach(function (m) {
        Array.prototype.forEach.call(m.addedNodes, function (n) {
          if (n.nodeType !== 1) return;
          if (n.classList && n.classList.contains('deliv-box')) initBox(n);
          if (n.querySelectorAll) {
            Array.prototype.forEach.call(n.querySelectorAll('.deliv-box'), initBox);
          }
        });
      });
    });
    mo.observe(container, { childList: true, subtree: true });
  }

  // 提交前统一同步，防止输入法/自动填充漏触发 input 事件
  var form = container.closest('form');
  if (form) {
    form.addEventListener('submit', function () {
      Array.prototype.forEach.call(container.querySelectorAll('.deliv-box'), sync);
    });
  }
})();
