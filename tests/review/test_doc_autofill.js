/* 事件登记页「按文件名自动填标题/摘要」纯函数回归（Node 直接跑，不碰数据库）。 */
const assert = require("assert");
const path = require("path");
const api = require(path.join(__dirname, "..", "..", "static", "js", "doc_autofill.js"));

let n = 0, fail = 0;
function check(name, fn) {
  n++;
  try { fn(); console.log("PASS " + name); }
  catch (e) { fail++; console.log("FAIL " + name + "  [" + e.message + "]"); }
}

check("去扩展名 .pdf", () => {
  assert.strictEqual(api.cleanName("关于开展医保自查的通知.pdf"), "关于开展医保自查的通知");
});
check("去扩展名不区分大小写", () => {
  assert.strictEqual(api.cleanName("通知.PDF"), "通知");
  assert.strictEqual(api.cleanName("无扩展名"), "无扩展名");
});
check("文件名中间带点只去最后一个后缀", () => {
  assert.strictEqual(api.cleanName("关于v1.2自查的通知.xlsx"), "关于v1.2自查的通知");
});
check("去序号与日期前缀", () => {
  assert.strictEqual(api.cleanName("01_医保自查通知.docx"), "医保自查通知");
  assert.strictEqual(api.cleanName("2、会议纪要.pdf"), "会议纪要");
  assert.strictEqual(api.cleanName("20261128-关于基金检查的通知.pdf"), "关于基金检查的通知");
});
check("下划线/连字符转空格", () => {
  assert.strictEqual(api.cleanName("关于_医保基金_使用的通知.pdf"), "关于 医保基金 使用的通知");
});
check("标题取第一个文件", () => {
  assert.strictEqual(api.titleFromNames(["甲文件.pdf", "乙文件.pdf"]), "甲文件");
  assert.strictEqual(api.titleFromNames([]), "");
});
check("摘要汇总全部并去重", () => {
  assert.strictEqual(api.summaryFromNames(["甲.pdf", "乙.pdf", "甲.docx"]), "依据文件：甲、乙");
  assert.strictEqual(api.summaryFromNames(["甲.pdf"]), "依据文件：甲");
  assert.strictEqual(api.summaryFromNames([]), "");
});

console.log("RESULT: " + (n - fail) + "/" + n + " passed");
if (fail) process.exit(1);
