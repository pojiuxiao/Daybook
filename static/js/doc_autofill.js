/* 事件登记页：拖入文件后按文件名自动填「事件标题 / 事件要求摘要」。
   只填空字段，绝不覆盖用户已经输入的内容。
   依赖 upload.js 在文件真正收下后派发的 filesaccepted 事件（detail.names = 原始文件名数组）。 */
(function (root, factory) {
  var api = factory();
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root) root.DocAutofill = api;
})(typeof window !== "undefined" ? window : this, function () {
  "use strict";

  function extOf(name) {
    var i = String(name || "").lastIndexOf(".");
    return i < 0 ? "" : String(name).slice(i).toLowerCase();
  }

  function cleanName(name) {
    var s = String(name || "");
    var e = extOf(s);
    if (e) s = s.slice(0, s.length - e.length);
    // 去掉开头序号 / 日期前缀：如 "01_"、"1."、"2、"、"20261128-"
    s = s.replace(/^\s*\d{1,8}\s*[._、\-—]\s*/, "");
    // 下划线 / 连字符转空格，压缩连续空白
    s = s.replace(/[_\-—]+/g, " ").replace(/\s+/g, " ").trim();
    return s;
  }

  function titleFromNames(names) {
    if (!names || !names.length) return "";
    return cleanName(names[0]);
  }

  function summaryFromNames(names) {
    if (!names || !names.length) return "";
    var seen = {}, uniq = [];
    (names || []).forEach(function (n) {
      var p = cleanName(n);
      if (p && !seen[p]) { seen[p] = 1; uniq.push(p); }
    });
    if (!uniq.length) return "";
    return "依据文件：" + uniq.join("、");
  }

  function bind() {
    if (typeof document === "undefined" || !document.addEventListener) return;
    var form = document.querySelector('form[action="/docs/new"]');
    if (!form) return; // 只在登记事件页生效，编辑页 / 详情页不碰
    var title = form.querySelector('input[name="title"]');
    var summary = form.querySelector('textarea[name="summary"]');
    if (!title || !summary) return;
    document.addEventListener("filesaccepted", function (ev) {
      var d = ev.detail || {};
      var names = d.names || [];
      if (!names.length) return;
      if (!String(title.value || "").trim()) title.value = titleFromNames(names);
      if (!String(summary.value || "").trim()) summary.value = summaryFromNames(names);
    });
  }

  bind();
  return { cleanName: cleanName, titleFromNames: titleFromNames, summaryFromNames: summaryFromNames, bind: bind };
});
