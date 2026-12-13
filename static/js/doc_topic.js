/* 专题下拉 与「＋ 新建专题…」输入框联动（2026-12-09，大杨要求）。
 *
 * 背景：专题原来靠手填，打错一个字就裂成两个桶，打印专题册时凑不齐；改成「先建档、再选择」。
 * 但第一次用某个专题时下拉里没有，不能让人先去后台建，所以留了「＋ 新建专题…」这一项：
 * 选中后冒出输入框，填名字提交，服务端自动建档，下次就在下拉里了。
 *
 * 这个脚本只负责显隐，不做业务校验。配对关系写在下拉上：data-topic-new="输入框id"，
 * 登记表单和详情页的编辑弹窗共用同一份，避免两处逻辑各写一遍跑偏。
 */
(function () {
  function bind(sel) {
    var inputId = sel.getAttribute('data-topic-new');
    var input = inputId ? document.getElementById(inputId) : null;
    if (!input) return;

    function sync() {
      var isNew = sel.value === '__new__';
      input.style.display = isNew ? '' : 'none';
      // 隐藏时必须解除 required：浏览器的必填校验不管元素可不可见，
      // 留着 required 会让整个表单提交被拦下，报错还定位不到（指向看不见的输入框）
      input.required = isNew;
      if (isNew) input.focus();
    }

    sel.addEventListener('change', sync);
    sync();
  }

  var list = document.querySelectorAll('select[data-topic-new]');
  for (var i = 0; i < list.length; i++) bind(list[i]);
})();
