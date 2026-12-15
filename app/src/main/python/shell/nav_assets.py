"""内核注入页面的导航与手势脚本（单一栈模型）。

设计要点（改动前先读，别再加第二套结构）：
- 整个导航只有“一个栈”。Shell.nav.push 进一层，Shell.nav.pop 退一层；
  “上一级”就是栈里我下面那条，不需要页面声明 up。
- push 时可选声明 next（下一级）：{id, url, next}。没声明 next = 左滑无动作。
- 右滑 = pop = 返回上一级；左滑 = push 到 next = 进入下一级。方向只有这一套语义。
- 不做下拉刷新。“回到页面要刷新”统一走 window.__onShow / onEnter 钩子：
  进栈、退栈回到某页都会调该页登记的 onEnter；内核 showTop() 也会给栈顶发 __onShow。
- 手势只识别横向，边缘 28dp 起手；__noSwipeNav 可整页关断（游戏 / 横向滚动页）。
"""

import re

NAV_JS = r"""
(function(){
  if (window.Shell && window.Shell.nav) return;
  var S = window.Shell || (window.Shell = {});
  var stack = [];
  function cur(){ return stack.length ? stack[stack.length-1] : null; }
  function fire(e, dir){
    if (e && typeof e.onEnter === 'function') { try{ e.onEnter(dir); }catch(_){} }
    if (dir === 'enter' && typeof window.__onShow === 'function') { try{ window.__onShow(); }catch(_){} }
  }
  function push(entry){
    entry = entry || {};
    if (window.__noSwipeNav && entry.byGesture) return false;
    var c = cur();
    if (c && c.id === entry.id) return false;
    if (entry.id == null) entry.id = 'page-' + (stack.length + 1) + '-' + Date.now();
    stack.push(entry);
    if (entry.url) {
      location.href = entry.url.charAt(0) === '/' ? entry.url : ('/' + entry.url);
      return true;
    }
    if (entry.onOpen) { try { entry.onOpen(); } catch(_){} }
    fire(entry, 'enter');
    return true;
  }
  function pop(){
    var e = stack.pop();
    if (!e) return false;
    fire(e, 'leave');
    var t = cur();
    if (t) fire(t, 'back');
    return true;
  }
  S.nav = {
    push: push,
    pop: pop,
    depth: function(){ return stack.length; },
    current: cur,
    // 桌面（desk WebView）只压一次栈底；扩展 WebView 每次加载自身就是栈底
    initRoot: function(id, next, onEnter){
      if (stack.length) { stack[0].id = id; stack[0].next = next; stack[0].onEnter = onEnter || null; return; }
      stack.push({id: id, next: next || null, onEnter: onEnter || null, root: true});
    },
    isRoot: function(){ var c = cur(); return !!c && !!c.root; },
    hasNext: function(){ var c = cur(); return !!c && !!c.next; },
    IS_DESK: !!window.__hostCaps,
    // 桌面 DOM 层用：按当前打开的面板把栈重建成 chain（id/next/onOpen/onBack 数组）
    resync: function(chain){
      var same = chain.length === stack.length && chain.every(function(c, i){
        return stack[i].id === c.id;
      });
      if (same) { chain.forEach(function(c, i){ stack[i].next = c.next || null; }); return; }
      stack = chain.map(function(c, i){
        var old = stack[i] || {};
        return {id: c.id, next: c.next || null, onEnter: i === 0 ? old.onEnter || null : (c.onEnter || null), onBack: c.onBack || null};
      });
    }
  };
  // 扩展 WebView：页内多页先弹自己的栈，栈底才交回宿主（返回桌面）
  if (!S.IS_DESK && typeof S.back === 'function') {
    var extBack = S.back.bind(S);
    S.back = function(){ if (stack.length > 1) { pop(); } else { extBack(); } };
  }
})();
"""

GESTURES_JS = r"""
(function(){
  if (window.__noSwipeNav) return;
  var EDGE = 28, MIN = 90, RATIO = 1.5;
  var sx, sy, active = false;
  function edgeX(x){ return x <= EDGE * devicePixelRatio || x >= screen.width * devicePixelRatio - EDGE * devicePixelRatio; }
  document.addEventListener('touchstart', function(e){
    if (window.__noSwipeNav || e.touches.length !== 1) { active = false; return; }
    var t = e.touches[0];
    active = edgeX(t.clientX);
    sx = t.clientX; sy = t.clientY;
  }, {passive: true});
  document.addEventListener('touchend', function(e){
    if (!active || window.__noSwipeNav) return;
    active = false;
    var t = e.changedTouches[0];
    var dx = t.clientX - sx, dy = t.clientY - sy;
    if (Math.abs(dx) < MIN || Math.abs(dx) <= Math.abs(dy) * RATIO) return;
    var nav = window.Shell && window.Shell.nav;
    if (!nav) return;
    if (dx < 0) {                       // 左滑：进入下一级
      var c = nav.current();
      if (c && c.next) {
        nav.push({id: c.next.id, url: c.next.url, onOpen: c.next.onOpen, byGesture: true});
      }
    } else {                            // 右滑：返回上一级
      if (nav.depth() > 1) { window.Shell.back(); }
    }
  }, {passive: true});
})();
"""

TAG = '<script data-shell-nav="1">__NAV__</script>\n<script data-shell-nav="1">__GESTURES__</script>'

# 竖屏宽度下 28dp 边缘热区判定要能拿到 dpr；桌面页/扩展页统一注入
def bundle() -> str:
    return TAG.replace("__NAV__", NAV_JS).replace("__GESTURES__", GESTURES_JS)


# 扩展 HTML 注入点：<head> 之后。桌面页在 views._HEAD 的 </head> 前插入。
_HEAD_RE = re.compile(r"(<head[^>]*>)", re.IGNORECASE)


def inject(html: str) -> str:
    """把脚本插进 HTML 的 <head> 后；没有 <head> 就不动。"""
    if not html or "<head" not in html[:4096].lower():
        return html
    return _HEAD_RE.sub(lambda m: m.group(1) + bundle(), html, count=1)
