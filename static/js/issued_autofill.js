/* 发文登记页：拖入文件后按文件名自动填「发文标题」。
   只填空字段，绝不覆盖用户已经输入的内容。
   依赖 upload.js 在文件真正收下后派发的 filesaccepted 事件（detail.names = 原始文件名数组）。
   编辑页同样引入本脚本，但标题已填时不会被覆盖。 */
(function (root, factory) {
  var api = factory();
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root) root.IssuedAutofill = api;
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

  function bind() {
    if (typeof document === "undefined" || !document.addEventListener) return;
    var forms = document.querySelectorAll('form[action^="/issued/"]');
    if (!forms || !forms.length) return;
    Array.prototype.forEach.call(forms, function (form) {
      var title = form.querySelector('input[name="title"]');
      if (!title) return;
      document.addEventListener("filesaccepted", function (ev) {
        var d = ev.detail || {};
        var names = d.names || [];
        if (!names.length) return;
        if (!String(title.value || "").trim()) title.value = titleFromNames(names);
      });
    });
  }

  bind();
  return { cleanName: cleanName, titleFromNames: titleFromNames, bind: bind };
});
