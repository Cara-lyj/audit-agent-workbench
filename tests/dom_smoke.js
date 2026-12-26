/* 法规库交互冒烟测试：卡片 → 生命周期 → 完整原文。
 * 使用轻量 DOM 桩，不依赖浏览器；运行：node tests/dom_smoke.js
 */
'use strict';

const fs = require('fs');
const path = require('path');

const root = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'web', 'static', 'workbench.html'), 'utf8');

class FakeClassList {
  constructor(value) {
    this.items = new Set(String(value || '').split(/\s+/).filter(Boolean));
  }
  add(name) { this.items.add(name); }
  remove(name) { this.items.delete(name); }
  contains(name) { return this.items.has(name); }
}

function parseAttributes(raw) {
  const attrs = {};
  const pattern = /([\w-]+)="([^"]*)"/g;
  let match;
  while ((match = pattern.exec(raw)) !== null) attrs[match[1]] = match[2];
  return attrs;
}

class FakeElement {
  constructor(id, attrs = {}) {
    this.id = id || '';
    this.attrs = attrs;
    this.classList = new FakeClassList(attrs.class || '');
    this.onclick = null;
    this.oninput = null;
    this.onchange = null;
    this._innerHTML = '';
    this._cache = {};
    this.textContent = '';
    this.value = '';
    this.scrollTop = 0;
  }
  getAttribute(name) {
    return this.attrs[name] === undefined ? null : this.attrs[name];
  }
  set innerHTML(value) {
    this._innerHTML = String(value);
    this._cache = {};
    const pattern = /id="([^"]+)"/g;
    let match;
    while ((match = pattern.exec(this._innerHTML)) !== null) {
      if (!document.elements[match[1]]) {
        document.elements[match[1]] = new FakeElement(match[1]);
      }
    }
  }
  get innerHTML() { return this._innerHTML; }
  querySelectorAll(selector) {
    const key = selector + '|' + this._innerHTML;
    if (this._cache[key]) return this._cache[key];
    const className = selector.replace(/^\./, '');
    const result = [];
    const pattern = /<div([^>]*)>/g;
    let match;
    while ((match = pattern.exec(this._innerHTML)) !== null) {
      const attrs = parseAttributes(match[1]);
      if ((attrs.class || '').split(/\s+/).includes(className)) {
        result.push(new FakeElement(attrs.id || '', attrs));
      }
    }
    this._cache[key] = result;
    return result;
  }
}

const document = {
  elements: {},
  getElementById(id) {
    return this.elements[id] || (this.elements[id] = new FakeElement(id));
  },
  addEventListener() {},
};
const window = { scrollTo() {} };

document.elements.lwModal = new FakeElement('lwModal', { class: 'lw-modal hide' });
document.elements.lwBox = new FakeElement('lwBox');
document.elements.lawGrid = new FakeElement('lawGrid');

const dataMatch = html.match(/<script id="lawsData" type="application\/json">([\s\S]*?)<\/script>/);
if (!dataMatch) throw new Error('未找到 lawsData 数据节点');
document.getElementById('lawsData').textContent = dataMatch[1];

const start = html.indexOf("try{DATA=JSON.parse(document.getElementById('lawsData')");
if (start < 0) throw new Error('未找到法规模块脚本');
const scriptStart = html.lastIndexOf('<script>', start);
const scriptEnd = html.indexOf('</script>', start);
const script = html.slice(scriptStart + '<script>'.length, scriptEnd);

new Function('document', 'window', script)(document, window);

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

const modal = document.getElementById('lwModal');
const box = document.getElementById('lwBox');
const grid = document.getElementById('lawGrid');

assert(modal.classList.contains('hide'), '初始弹框应隐藏');
const cards = grid.querySelectorAll('.lw-card');
assert(cards.length === 10, `应渲染 10 张法规卡片，实际 ${cards.length}`);

const companyCard = cards.find(el => el.getAttribute('data-id') === 'L05');
assert(companyCard && companyCard.onclick, '未找到公司法卡片的点击回调');
companyCard.onclick();
assert(!modal.classList.contains('hide'), '点击卡片后弹框应显示');

const timeline = box.innerHTML;
assert(timeline.includes('2024-07-01') && timeline.includes('1993-12-29'), '生命周期应含首尾节点');
assert(timeline.indexOf('2024-07-01') < timeline.indexOf('1993-12-29'), '生命周期应按时间倒序');

const events = box.querySelectorAll('.lw-ev');
assert(events.length === 9, `公司法应有 9 个生命周期节点，实际 ${events.length}`);
assert(events[0].onclick, '首个生命周期节点应可点击');
events[0].onclick();

const fullText = box.innerHTML;
assert(fullText.includes('第二百六十六条'), '完整原文应含第二百六十六条');
assert(fullText.includes('第十五章'), '完整原文应含第十五章');
assert(!fullText.includes('学习整理版文稿'), '不应再出现摘要版提示');
const articleNodes = box.querySelectorAll('.lw-art').length;
assert(articleNodes === 266, `公司法完整原文应有 266 条，实际 ${articleNodes}`);

document.getElementById('lwBack').onclick();
assert(box.innerHTML.includes('生命周期'), '返回按钮应回到生命周期');
const latestEvents = box.querySelectorAll('.lw-ev');
latestEvents[latestEvents.length - 1].onclick();
assert(box.innerHTML.includes('未单独收录'), '无全文节点应显示说明');
assert(document.getElementById('lwJumpFull').onclick, '应提供跳转完整版本的按钮');
document.getElementById('lwJumpFull').onclick();
assert(box.innerHTML.includes('第二百六十六条'), '跳转后应打开完整版本');

document.getElementById('lwClose').onclick();
assert(modal.classList.contains('hide'), '关闭按钮应隐藏弹框');

// 法规关联查询链路：页面须含反查区块与 API 路径（异步加载，不在同步 DOM 桩内执行）。
assert(html.includes('loadRelatedCases'), '法规详情应含关联案例加载函数');
assert(html.includes('/api/law/') && html.includes('/cases'),
  '关联案例应走法规反查 API');

// 往期案例库：24 个案例统一由案例库驱动，单一入口，不展示属性标签。
assert(html.includes('fmResult') && html.includes('fmQ') && html.includes('fmSearch'),
  '案例库页应含案例查询与结果容器');
assert(html.includes('/api/case/topics') && html.includes('/api/search') &&
  html.includes('/api/case/'), '案例应走统一的案例库 API');
assert(!html.includes('/api/firm/'), '旧的 firm 库 API 不应再出现');
assert(html.includes('往期案例库') && html.includes('24 项往期处罚案例'),
  '案例库页应说明 24 项往期处罚案例');
assert(!html.includes('案件性质') && !html.includes('当事人所在地区'),
  '属性标签（案件性质/地区）不应在前端展示');
assert(!html.includes('pcResult') && !html.includes('公开真实案例'),
  '不应再保留独立的公开案例分区');

// Agent 问答页（web/static/qa.html）：须同时提供 SQL 流与 LangGraph 状态机两条链路，
// 且状态机链路的节点定义、两个接口与人在回路确认入口都要在页面里。
const qaHtml = fs.readFileSync(path.join(root, 'web', 'static', 'qa.html'), 'utf8');
assert(qaHtml.includes('data-mode="graph"') && qaHtml.includes('data-mode="sql"'),
  'Agent 页应提供 SQL 流 / LangGraph 状态机两种运行模式');
assert(qaHtml.includes('/api/graph/draft') && qaHtml.includes('/api/graph/confirm'),
  'Agent 页应调用 LangGraph 状态机的草稿与确认接口');
assert(qaHtml.includes('/api/agent/draft') && qaHtml.includes('/api/agent/execute'),
  'Agent 页应保留原有 SQL 流链路');
['observe', 'plan_draft', 'preview', 'human_confirm', 'execute', 'finalize'].forEach((node) => {
  assert(qaHtml.includes("'" + node + "'"), '状态机节点 ' + node + ' 应出现在页面节点定义中');
});
assert(qaHtml.includes('确认并执行') && qaHtml.includes('resume'),
  '状态机链路应提供人在回路的确认入口');

console.log('[OK] DOM 冒烟测试通过：卡片 → 生命周期 → 266 条完整原文 → 返回/跳转/关闭 → 统一往期案例库 → Agent 页双模式（SQL 流 + LangGraph 状态机）');
