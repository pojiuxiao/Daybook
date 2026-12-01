/* 发文标题自动生成：纯函数测试（Node 直接跑，不需要浏览器） */
const assert = require('assert');
const path = require('path');
const api = require(path.join(__dirname, '..', '..', 'static', 'js', 'issued_autofill.js'));

let pass = 0, fail = 0;
function check(name, fn) {
  try { fn(); console.log('PASS ' + name); pass++; }
  catch (e) { console.log('FAIL ' + name + ' :: ' + e.message); fail++; }
}

check('去扩展名与开头序号', () => {
  assert.strictEqual(api.cleanName('01_关于开展医保基金检查的通知.pdf'), '关于开展医保基金检查的通知');
});

check('去日期前缀与顿号序号', () => {
  assert.strictEqual(api.cleanName('20261128-关于报送材料的通知.docx'), '关于报送材料的通知');
  assert.strictEqual(api.cleanName('2、整改方案.xlsx'), '整改方案');
});

check('大小写后缀与无后缀', () => {
  assert.strictEqual(api.cleanName('通知.PDF'), '通知');
  assert.strictEqual(api.cleanName('无扩展名'), '无扩展名');
});

check('文件名中间带点不被误当后缀', () => {
  assert.strictEqual(api.cleanName('v1.2 整改方案.xlsx'), 'v1.2 整改方案');
  assert.strictEqual(api.cleanName('会议纪要.2026.docx'), '会议纪要.2026');
});

check('下划线连字符转空格', () => {
  assert.strictEqual(api.cleanName('关于_开展—医保检查-通知.pdf'), '关于 开展 医保检查 通知');
});

check('标题只取第一个文件名', () => {
  assert.strictEqual(api.titleFromNames(['主文件.pdf', '附件.xlsx']), '主文件');
});

check('空文件名数组返回空串', () => {
  assert.strictEqual(api.titleFromNames([]), '');
  assert.strictEqual(api.titleFromNames(null), '');
});

check('纯函数不改动入参', () => {
  const names = ['01_通知.pdf', '附件.xlsx'];
  const snapshot = names.slice();
  api.titleFromNames(names);
  api.cleanName(names[0]);
  assert.deepStrictEqual(names, snapshot);
});

console.log('RESULT: ' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
