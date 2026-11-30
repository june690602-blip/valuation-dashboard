/* 검사 전용 — 판정 헤더의 숫자·문장을 **브라우저가 받는 그 파일**로 뽑는다.

   부르는 쪽은 `tests/test_stock_verdict_math.py` 하나다. 브라우저는 이 파일을 읽지 않는다.
   `stock-format.js`(순수 포맷터·판정 산술)는 그대로 불러 함수를 부르고, `stock.js`는
   `scripts/check_js_refactor_parity.js`와 같은 방식으로 격리 VM에 올려 IIFE 끝에 훅을
   주입해 `renderHeader`·`renderAi`를 꺼낸다(DOM은 시늉만 — 문자열만 본다).

   입력(stdin JSON): [{kind: "fmt", fn, args, cur?} | {kind: "header"|"ai", payload, cur?}, …]
   출력(stdout JSON): [{value} | {error}, …]  — 입력과 같은 순서
     fmt     → 함수 반환값
     header  → `hv-B`의 innerHTML
     ai      → `aiContent`의 innerHTML */
'use strict';

const fs = require('fs');
const vm = require('vm');
const path = require('path');

const ASSETS = path.join(path.resolve(__dirname, '..'), 'web', 'assets');
const PRELOAD = ['common.js', 'finmath.js', 'stock-format.js'];   // stock.html의 <script> 순서

function fakeEl(id) {
  return {
    id, innerHTML: '', textContent: '', style: {}, className: '',
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    setAttribute() {}, getAttribute: () => null, removeAttribute() {},
    addEventListener() {}, querySelectorAll: () => [], querySelector: () => null,
    appendChild() {}, focus() {}, closest: () => null,
  };
}

function build() {
  const els = {};
  const mk = (id) => (els[id] = els[id] || fakeEl(id));
  const sandbox = {
    console,
    document: {
      readyState: 'loading',            // init()을 재운다 — 돌면 load()가 네트워크를 탄다
      getElementById: mk, querySelector: () => null, querySelectorAll: () => [],
      createElement: () => mk('_tmp'), addEventListener() {},
      body: mk('_body'), documentElement: mk('_html'),
    },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    location: { search: '', href: 'http://x/', pathname: '/stock' },
    history: { replaceState() {} },
    setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
    fetch: () => new Promise(() => {}),
    matchMedia: () => ({ matches: false, addEventListener() {}, addListener() {} }),
    navigator: { userAgent: 'node' },
    URLSearchParams,
    addEventListener() {},
    makePriceChart: () => {},
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  for (const f of PRELOAD) {
    vm.runInContext(fs.readFileSync(path.join(ASSETS, f), 'utf8'), sandbox, { filename: f });
  }
  let src = fs.readFileSync(path.join(ASSETS, 'stock.js'), 'utf8');
  const at = src.lastIndexOf('})();');
  if (at < 0) throw new Error('stock.js의 IIFE 끝을 못 찾음');
  src = src.slice(0, at) +
    '  window.__probe = { header: renderHeader, ai: renderAi,\n' +
    '    setD: function (d) { Dstock = d; Detf = null; } };\n' + src.slice(at);
  vm.runInContext(src, sandbox, { filename: 'stock.js' });
  return { sandbox, els, probe: sandbox.__probe, fmt: sandbox.DVFmt };
}

let buf = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (d) => { buf += d; });
process.stdin.on('end', () => {
  let cases;
  try { cases = JSON.parse(buf); } catch (e) {
    process.stderr.write('입력 JSON을 읽지 못했습니다: ' + e.message + '\n');
    process.exit(2);
  }
  const env = build();
  const out = cases.map((c) => {
    try {
      env.fmt.setCurrency(c.cur || 'KRW');
      if (c.kind === 'fmt') {
        if (typeof env.fmt[c.fn] !== 'function') return { error: 'stock-format.js에 없는 이름: ' + c.fn };
        return { value: env.fmt[c.fn].apply(null, c.args || []) };
      }
      env.probe.setD(JSON.parse(JSON.stringify(c.payload)));
      if (c.kind === 'header') { env.probe.header(); return { value: env.els['hv-B'].innerHTML }; }
      if (c.kind === 'ai') { env.probe.ai(); return { value: env.els.aiContent.innerHTML }; }
      return { error: '모르는 kind: ' + c.kind };
    } catch (e) { return { error: String((e && e.stack) || e) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
