
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

// 原生能力由宿主声明（window.__hostCaps），页面不猜自己跑在哪个平台；
// 没有声明时退回旧行为，直接看 Shell 桥有没有这个方法。
function cap(name){
  const caps = window.__hostCaps;
  if(caps && (name in caps)) return !!caps[name];
  return !!(window.Shell && typeof window.Shell[name] === 'function');
}

function rgba(hex, a){
  const m = /^#([0-9a-f]{6})$/i.exec(hex || '');
  if(!m) return `rgba(76,141,255,${a})`;
  const n = parseInt(m[1], 16);
  return `rgba(${n>>16&255},${n>>8&255},${n&255},${a})`;
}

const STATE_TXT = {running:'运行中', idle:'未运行', error:'出错', invalid:'配置有误', stopped:'已停止'};
const DOT_CLS = {running:'ok', error:'bad', invalid:'warn', stopped:'warn'};
const BADGE_CLS = {running:'ok', error:'bad', invalid:'warn', stopped:'warn'};

let DATA = window.__BOOT__ || {exts: [], desktop: {order: [], hidden: []}};
let EDITING = false;
let CARDS = [];

/** 桌面外观偏好：只改桌面壳，不动扩展自己的页面。 */
function uiCfg(){ return (DATA.settings || {}).ui || {}; }
function applyUI(ui){
  ui = ui || {};
  const root = document.documentElement;
  root.setAttribute('data-theme', ui.theme === 'black' ? 'black' : 'dark');
  root.setAttribute('data-view', ui.view === 'list' ? 'list' : 'grid');
  root.setAttribute('data-density',
    ['compact','normal','loose'].includes(ui.density) ? ui.density : 'normal');
  root.setAttribute('data-font',
    ['small','normal','large'].includes(ui.font) ? ui.font : 'normal');
  // 外挂主题：按 id 切 <style data-skin> 的 disabled，零请求、零闪屏。
  // 找不到对应 style（主题被禁用/删除）时静默回落到内置样式。
  const skin = String(ui.skin || '');
  let activeSkin = null;
  document.querySelectorAll('style[data-skin]').forEach(el => {
    const on = el.getAttribute('data-skin') === skin;
    el.disabled = !on;
    if (on) activeSkin = el;
  });
  // 强调色：主题激活时交给主题 CSS 的 --accent 决定，JS 不再内联覆盖
  // （否则内联样式优先级会压过主题）；内置样式时才用设置里的预设色。
  // --accent-soft 统一按最终生效的 accent 计算。
  if (activeSkin) {
    root.style.removeProperty('--accent');
  } else {
    root.style.setProperty('--accent', ui.accent || '#4C8DFF');
  }
  const effAccent = getComputedStyle(root).getPropertyValue('--accent').trim() || '#4C8DFF';
  root.style.setProperty('--accent-soft', rgba(effAccent, .14));
}
applyUI(uiCfg());

async function saveUI(patch){
  try{
    const d = await post('/api/settings', {ui: patch});
    DATA = {...DATA, ...d};
    applyUI(uiCfg());
    render();
    return true;
  }catch(e){ toast('保存外观失败：' + e.message, 3000); return false; }
}

function fmt(n){
  n = Number(n) || 0;
  if(n < 1024) return n + ' B';
  const u = ['KB','MB','GB','TB'];
  let i = -1;
  do { n /= 1024; i++; } while(n >= 1024 && i < u.length - 1);
  return (n >= 10 ? n.toFixed(0) : n.toFixed(1)) + ' ' + u[i];
}

function toast(msg, ms = 1900){
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('on');
  clearTimeout(t._h);
  t._h = setTimeout(() => t.classList.remove('on'), ms);
}

async function api(path, opts = {}){
  const r = await fetch(path, {cache:'no-store', ...opts});
  const ct = r.headers.get('content-type') || '';
  if(ct.includes('json')) return await r.json();
  const text = await r.text();
  throw new Error(text.slice(0, 200) || ('HTTP ' + r.status));
}

/** 有序、未隐藏的扩展，按 desktop.order 排。 */
function ordered(){
  const byId = {};
  DATA.exts.forEach(e => { byId[e.id] = e; });
  const order = (DATA.desktop.order || []).filter(id => byId[id]);
  const rest = DATA.exts.map(e => e.id).filter(id => !order.includes(id)).sort();
  const hidden = new Set(DATA.desktop.hidden || []);
  return order.concat(rest).filter(id => !hidden.has(id)).map(id => byId[id]);
}

function groups(list){
  const out = [];
  list.forEach(e => {
    const g = (e.desktop && e.desktop.group) || '';
    let b = out.find(x => x.name === g);
    if(!b){ b = {name: g, items: []}; out.push(b); }
    b.items.push(e);
  });
  return out;
}

function tile(e){
  const color = e.color || '#4C8DFF';
  const initial = (e.name || e.id).trim().slice(0, 1).toUpperCase();
  const dotCls = DOT_CLS[e.state] || '';
  const st = STATE_TXT[e.state] || '';
  const detail = [e.version ? 'v' + e.version : '', st].filter(Boolean).join(' · ');
  const desc = (e.description || '').trim();
  const sub = desc || detail;
  return `<button class="tile ${e.enabled ? '' : 'off'}" data-id="${esc(e.id)}">
    <div class="ti" style="background:${rgba(color,.14)};color:${color}">
      <span>${esc(initial)}</span>
      ${e.hasIcon ? `<i class="pic" style="background-image:url('/api/exts/${esc(e.id)}/icon')"></i>` : ''}
      <i class="dot ${dotCls ? 'on ' + dotCls : ''}"></i>
      <i class="x">×</i>
    </div>
    <div class="tbody">
      <div class="tn">${esc(e.name || e.id)}</div>
      <div class="tsub">${esc(sub)}</div>
    </div>
  </button>`;
}

function render(){
  // 主题包是样式不是应用、内核级扩展是系统组件：桌面都不显示图标，
  // 只在设置页里出现。
  const list = ordered().filter(e => e.type !== 'theme' && e.type !== 'core');
  const s = DATA.stats || {};
  const conf = DATA.settings || {extensionsEnabled: true, disabled: []};
  const offAll = conf.extensionsEnabled === false;

  $('#sub').innerHTML = [
    `内核 ${esc(DATA.kernel || '')}`,
    offAll ? '扩展已全局禁用' : `${s.total || 0} 个扩展`,
    offAll ? null : `${s.running || 0} 运行中`,
    !offAll && s.failed ? `${s.failed} 失败` : null,
    !offAll && s.stopped ? `${s.stopped} 已停止` : null,
  ].filter(Boolean).map(x => `<span>${x}</span>`).join('');

  if(offAll){
    $('#desk').innerHTML = `<div class="empty">
      <b>扩展已全部禁用</b>
      内核仍在运行；扩展不会加载或后台执行<br>
      <button class="primary" style="margin-top:12px"
        onclick="openManage()">去管理页重新启用</button>
    </div>`;
    $('#cards').innerHTML = '';
    return;
  }

  if(!list.length){
    $('#desk').innerHTML = `<div class="empty">
      <b>还没有扩展</b>
      从扩展仓库获取，或导入 zip
    </div>`;
    return;
  }

  const gs = groups(list);
  const single = gs.length === 1 && !gs[0].name;
  const ui = uiCfg();
  const listMode = ui.view === 'list';
  const folded = ui.collapsed || [];

  $('#desk').innerHTML = gs.map(g => {
    const gname = g.name || '其他';
    const isFold = folded.includes(gname);
    return `<section class="grp">${single ? '' : `<div class="gh" data-g="${esc(gname)}"
        onclick="toggleGroup(this.dataset.g)"><span>${esc(gname)}</span></div>`}
    <div class="grid${listMode ? ' listview' : ''}${isFold ? ' folded' : ''}">${
      g.items.map(tile).join('')}</div></section>`;
  }).join('');

  // 卡片区开关
  const cardBox = $('#cards');
  if(cardBox) cardBox.style.display = ui.cards === false ? 'none' : '';

  bindGrid();
}

/** 折叠/展开一个分组，状态写进 ui.collapsed 随备份保存。 */
function toggleGroup(name){
  const cur = [...(uiCfg().collapsed || [])];
  const i = cur.indexOf(name);
  if(i >= 0) cur.splice(i, 1); else cur.push(name);
  saveUI({collapsed: cur});
}

// ---------------------------------------------------------------- 桌面交互

let press = null;
let drag = null;

function bindGrid(){
  document.querySelectorAll('.grid').forEach(g => {
    g.addEventListener('pointerdown', onDown);
  });
}

function onDown(e){
  const t = e.target.closest('.tile');
  if(!t || e.button > 0) return;

  // 编辑态左上角的 ×：从桌面移除
  if(EDITING && e.target.closest('.x')){
    e.preventDefault();
    e.stopPropagation();
    hideExt(t.dataset.id);
    return;
  }

  if(EDITING){ startDrag(e, t); return; }

  press = {
    el: t, id: t.dataset.id,
    x: e.clientX, y: e.clientY,
    fired: false,
    timer: setTimeout(() => {
      if(!press) return;
      press.fired = true;
      openMenu(press.id);
    }, 460),
  };
  window.addEventListener('pointerup', onUp, {once: true});
  window.addEventListener('pointercancel', cancelPress, {once: true});
}

function cancelPress(){
  if(press){ clearTimeout(press.timer); press = null; }
}

function onUp(e){
  window.removeEventListener('pointercancel', cancelPress);
  const p = press;
  press = null;
  if(!p) return;
  clearTimeout(p.timer);
  if(p.fired) return;                 // 长按已经弹了菜单，这次不算点击
  const moved = Math.hypot(e.clientX - p.x, e.clientY - p.y);
  if(moved > 10) return;
  const ext = DATA.exts.find(x => x.id === p.id);
  if(ext && !ext.enabled){ toast('已禁用，长按图标可在菜单里启用', 2600); return; }
  openExt(p.id, '/');
}

function startDrag(e, t){
  e.preventDefault();
  t.setPointerCapture?.(e.pointerId);
  const r = t.getBoundingClientRect();
  drag = {
    el: t, id: t.dataset.id,
    x: e.clientX, y: e.clientY,
    baseX: 0, baseY: 0,
    grid: t.parentNode,
    moved: false,
  };
  t.classList.add('drag');
  t.addEventListener('pointermove', onDrag);
  t.addEventListener('pointerup', endDrag, {once: true});
  t.addEventListener('pointercancel', endDrag, {once: true});
}

function onDrag(e){
  if(!drag) return;
  const dx = e.clientX - drag.x;
  const dy = e.clientY - drag.y;
  if(Math.abs(dx) > 3 || Math.abs(dy) > 3) drag.moved = true;
  drag.el.style.transform =
    `translate(${drag.baseX + dx}px, ${drag.baseY + dy}px) scale(1.08)`;

  // 找手指下面的另一个图标。先把自己设成不挡路，再问 elementFromPoint
  drag.el.style.pointerEvents = 'none';
  const under = document.elementFromPoint(e.clientX, e.clientY);
  drag.el.style.pointerEvents = '';

  const other = under && under.closest ? under.closest('.tile') : null;
  if(!other || other === drag.el || other.parentNode !== drag.grid) return;

  // 记下交换前的画面位置，交换后把差值补进基准偏移，
  // 否则图标会在手指底下瞬移一下
  const before = drag.el.getBoundingClientRect();
  const a = [...drag.grid.children];
  const i = a.indexOf(drag.el);
  const j = a.indexOf(other);
  if(i < 0 || j < 0) return;
  if(i < j) drag.grid.insertBefore(drag.el, other.nextElementSibling);
  else drag.grid.insertBefore(drag.el, other);
  const after = drag.el.getBoundingClientRect();
  drag.baseX += before.left - after.left;
  drag.baseY += before.top - after.top;
  drag.el.style.transform =
    `translate(${drag.baseX + dx}px, ${drag.baseY + dy}px) scale(1.08)`;
}

function endDrag(){
  if(!drag) return;
  const el = drag.el;
  el.removeEventListener('pointermove', onDrag);
  el.style.transform = '';
  el.classList.remove('drag');
  const moved = drag.moved;
  drag = null;
  if(moved) saveOrder();
}

function saveOrder(){
  const visible = [...document.querySelectorAll('.tile')].map(x => x.dataset.id);
  const hidden = [...(DATA.desktop.hidden || [])].filter(id => !visible.includes(id));
  const order = visible.concat(hidden);
  DATA.desktop.order = order;
  DATA.desktop.hidden = hidden;
  post('/api/desktop', {order, hidden}).catch(e => toast('顺序没保存：' + e.message));
}

function toggleEdit(on){
  EDITING = on === undefined ? !EDITING : on;
  document.body.classList.toggle('editing', EDITING);
  if(!EDITING) saveOrder();
  window.__syncNav && window.__syncNav();
}

async function hideExt(id){
  const hidden = (DATA.desktop.hidden || []).concat([id]);
  DATA.desktop.hidden = hidden;
  try{
    await post('/api/desktop', {order: DATA.desktop.order, hidden});
    render();
    toast(`已从桌面移除 ${id}，可在菜单里恢复`);
  }catch(e){ toast('没能保存：' + e.message); }
}

// ---------------------------------------------------------------- 菜单

function menuRow(label, note, code, cls){
  return `<button class="mrow ${cls || ''}" onclick="${code}">
    <span>${esc(label)}</span>${note ? `<small>${esc(note)}</small>` : ''}
  </button>`;
}

function openMenu(id){
  const e = DATA.exts.find(x => x.id === id);
  if(!e) return;
  $('#menuTitle').textContent = e.name || e.id;

  const rows = [];
  if(e.enabled){
    rows.push(menuRow('打开', e.hasWeb ? '' : '无界面', `closeMenu();openExt('${esc(id)}','/')`));
    (e.shortcuts || []).forEach(s => {
      rows.push(menuRow(s.name, '›', `closeMenu();openExt('${esc(id)}','${esc(s.path)}')`));
    });
  }else{
    rows.push(menuRow('启用扩展', '当前已禁用', `closeMenu();enableExt('${esc(id)}')`));
  }

  rows.push('<div class="msep"></div>');
  rows.push(menuRow('置顶', '', `closeMenu();pin('${esc(id)}')`));
  rows.push(menuRow('从桌面移除', '', `closeMenu();hideExt('${esc(id)}')`));
  rows.push(menuRow('编辑代码', 'main.py / 页面 / 清单', `closeMenu();openEditor('${esc(id)}')`));

  rows.push('<div class="msep"></div>');
  if(e.enabled){
    if(e.state === 'running'){
      rows.push(menuRow('停止', '退出内存', `closeMenu();stop_('${esc(id)}')`));
      rows.push(menuRow('重新加载', e.loadMs ? `${e.loadMs}ms` : '', `closeMenu();reload_('${esc(id)}')`));
    }else{
      rows.push(menuRow('加载', STATE_TXT[e.state] || e.state, `closeMenu();load_('${esc(id)}')`));
    }
    rows.push(menuRow('禁用', '不再自动加载', `closeMenu();disableExt('${esc(id)}')`));
  }
  rows.push(menuRow('查看日志', '', `closeMenu();showLogs('${esc(id)}')`));

  if(e.error){
    rows.push('<div class="msep"></div>');
    rows.push(`<div class="snote" style="padding:0 18px 10px">${esc(e.error)}</div>`);
  }

  $('#menuBody').innerHTML = rows.join('');
  $('#menu').classList.add('on');
}

function closeMenu(){ $('#menu').classList.remove('on'); window.__syncNav && window.__syncNav(); }

/** 右上角只做一件事：进设置。其余能力已归位到设置各级页面。 */
function openMain(){
  closeMenu();
  openManage();
}

function closeMain(){ $('#menu').classList.remove('on'); }

async function pin(id){
  const order = [id].concat((DATA.desktop.order || []).filter(x => x !== id));
  DATA.desktop.order = order;
  try{
    await post('/api/desktop', {order, hidden: DATA.desktop.hidden});
    render();
    toast('已置顶');
  }catch(e){ toast('没能保存：' + e.message); }
}

async function restore(id){
  const hidden = (DATA.desktop.hidden || []).filter(x => x !== id);
  DATA.desktop.hidden = hidden;
  try{
    await post('/api/desktop', {order: DATA.desktop.order, hidden});
    render();
    toast('已放回桌面');
  }catch(e){ toast('没能保存：' + e.message); }
}

// ---------------------------------------------------------------- 打开

/**
 * 打开扩展。优先走宿主桥：JS 发起的 location 导航未必会进
 * shouldOverrideUrlLoading，漏过去就会把桌面顶掉。
 * 没有桥时（浏览器里调试）退回普通跳转。
 */
function openExt(id, path){
  const p = path || '/';
  if(window.Shell && window.Shell.open){
    try { window.Shell.open(id, p); return; } catch(_){ /* 落到下面 */ }
  }
  location.href = `/ext/${encodeURIComponent(id)}${p.startsWith('/') ? p : '/' + p}`;
}

// ---------------------------------------------------------------- 卡片

async function refreshCards(){
  if(document.hidden) return;
  if(!DATA.settings || DATA.settings.extensionsEnabled === false){
    CARDS = [];
    $('#cards').innerHTML = '';
    return;
  }
  try{
    const d = await api('/api/cards');
    const cards = (d.cards || []).filter(c => !(DATA.desktop.hidden || []).includes(c.id));
    CARDS = cards;
    renderCards();
  }catch(_){ /* 卡片是锦上添花，拿不到就不显示 */ }
}

function renderCards(){
  const box = $('#cards');
  if(!CARDS.length){ box.innerHTML = ''; return; }

  box.innerHTML = `<section class="grp"><div class="gh"><span>卡片</span></div>
    <div class="cgrid">${CARDS.map(c => {
      const off = c.state !== 'running';
      const val = off ? '—' : (c.error ? '!' : (c.value ?? '—'));
      const foot = off
        ? (STATE_TXT[c.state] || c.state)
        : (c.error || c.hint || '');
      const dot = DOT_CLS[c.state] || '';
      return `<button class="card ${off ? 'off' : ''}" data-id="${esc(c.id)}">
        <div class="ch"><b>${esc(c.title || c.name)}</b>
          <i style="background:${dot ? `var(--${dot === 'ok' ? 'ok' : dot === 'bad' ? 'err' : 'warn'})` : 'transparent'}"></i>
        </div>
        <div class="cv">${esc(String(val))}</div>
        <div class="cf">${esc(foot)}</div>
      </button>`;
    }).join('')}</div></section>`;

  box.querySelectorAll('.card').forEach(el => {
    el.addEventListener('click', () => openExt(el.dataset.id, '/'));
  });
}

// ---------------------------------------------------------------- 数据

async function load(){
  try{
    const [ext, state] = await Promise.all([
      api('/api/exts').catch(() => null),
      api('/api/state').catch(() => ({})),
    ]);
    if(!ext) throw new Error('内核没有响应');
    DATA = {...ext, ...state};
    applyUI(uiCfg());
    render();
    refreshCards();
  }catch(e){ toast('读取失败：' + e.message, 3200); }
}

const post = (path, body) => api(path, {
  method: 'POST',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify(body || {}),
});

async function refresh(btn){
  btn && (btn.disabled = true);
  try{
    const d = await api('/api/exts/refresh', {method:'POST'});
    DATA = {...DATA, ...d};
    render();
    toast(`已重扫，${d.exts.length} 个扩展`);
  }catch(e){ toast('重扫失败：' + e.message); }
  finally{ btn && (btn.disabled = false); }
}

async function load_(id, btn){
  btn && (btn.disabled = true);
  try{
    const d = await api(`/api/exts/${id}/load`, {method:'POST'});
    const e = d.ext;
    toast(e.state === 'running' ? `已加载 ${e.loadMs}ms`
          : `加载失败：${e.error || ''}`, e.state === 'running' ? 1900 : 3600);
    await load();
  }catch(e){ toast('加载失败：' + e.message); }
  finally{ btn && (btn.disabled = false); }
}

async function stop_(id, btn){
  btn && (btn.disabled = true);
  try{
    await api(`/api/exts/${id}/unload`, {method:'POST'});
    toast(`已停止 ${id} · 再次打开会重新加载`, 2600);
    await load();
  }catch(e){ toast('停止失败：' + e.message, 3200); }
  finally{ btn && (btn.disabled = false); }
}

async function reload_(id, btn){
  btn && (btn.disabled = true);
  try{
    const d = await api(`/api/exts/${id}/reload`, {method:'POST'});
    const e = d.ext;
    toast(e.state === 'running' ? `已重载 ${e.loadMs}ms`
          : `重载失败：${e.error || ''}`);
    await load();
  }catch(e){ toast('重载失败：' + e.message); }
  finally{ btn && (btn.disabled = false); }
}

async function showLogs(id){
  $('#logTitle').textContent = `${id} · 日志`;
  $('#logBody').textContent = '加载中…';
  $('#log').classList.add('on');
  try{
    const d = await api(`/api/exts/${id}/logs`);
    $('#logBody').textContent = d.text || '（暂无日志）';
  }catch(e){ $('#logBody').textContent = '读取失败：' + e.message; }
}

function closeLog(){ $('#log').classList.remove('on'); }

async function copyLogs(){
  const txt = $('#logBody').textContent;
  try{
    await navigator.clipboard.writeText(txt);
    toast('已复制');
  }catch(_){
    const r = document.createRange();
    r.selectNodeContents($('#logBody'));
    const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r);
    toast('已选中，长按复制');
  }
}

function doImport(){
  if(cap('pickZip')){
    window.Shell.pickZip();
    toast('选择 zip 文件…');
  }else{
    toast('当前环境不支持文件选择');
  }
}

window.__importResult = async function(d){
  if(!d) return;
  if(d.need_confirm){
    const c = d.core || {};
    const abil = (c.kernel || []).join('、') || '无';
    const ok = confirm(
      '安装内核级扩展「' + (c.name || c.id) + '」' + (c.version ? ' ' + c.version : '') +
      '\n\n它将获得内核能力：' + abil +
      '\n\n确认授权并安装？'
    );
    if(!ok){ toast('已取消安装'); return; }
    try{
      const r = await api('/api/import/confirm', {
        method:'POST',
        headers:{'Content-Type':'application/json'},
        body: JSON.stringify({token: d.token})
      });
      if(r.ok){ toast(r.message || '导入成功'); await load(); }
      else toast('导入失败：' + (r.error || '未知原因'), 3600);
    }catch(e){ toast('导入失败：' + e, 3600); }
    return;
  }
  if(d.ok){
    toast(d.message || '导入成功');
    await load();
  }else{
    toast('导入失败：' + (d.error || '未知原因'), 3600);
  }
};

async function approveCore(id, btn){
  if(btn) btn.disabled = true;
  try{
    const d = await api('/api/exts/' + encodeURIComponent(id) + '/approve-core', {
      method: 'POST'
    });
    if(d.ok){ toast('已授权'); await load(); }
    else toast('授权失败：' + (d.error || '未知原因'), 3200);
  }catch(e){
    toast('授权失败：' + e, 3200);
  }finally{
    if(btn) btn.disabled = false;
  }
}

// ---------------------------------------------------------------- 管理页

let MANAGE = {sort: 'size', usage: {}, webview: {bytes: 0}, storage: null};
let MSUB = null;                    // 设置子页；null 是根目录
let MEDIT = null;                   // 正在重命名的卷名

const MSUB_TITLE = {
  exts: '管理扩展', kernel: '内核参数', store: '存储',
  backup: '备份与恢复', about: '关于', pers: '个性化', topo: '通信拓扑',
  mounts: '挂载卷', pkgs: '运行时包',
};

function openManage(){
  MSUB = null;
  MEDIT = null;
  renderManage();            // 先同步切回设置根，避免残留二级页闪一下
  $('#manage').classList.add('on');
  $('#manageBody').scrollTop = 0;
  manageLoad();
  window.__syncNav && window.__syncNav();
}
function closeManage(){
  $('#manage').classList.remove('on');
  MSUB = null;               // 关闭即复位，下次打开从设置根开始
  MEDIT = null;
  window.__syncNav && window.__syncNav();
}

function mgGo(sub){
  MSUB = sub;
  MEDIT = null;
  renderManage();
  $('#manageBody').scrollTop = 0;
  window.__syncNav && window.__syncNav();
}
function mgBack(){
  MSUB = null;
  MEDIT = null;
  renderManage();
  $('#manageBody').scrollTop = 0;
  window.__syncNav && window.__syncNav();
}

async function manageLoad(btn){
  btn && (btn.disabled = true);
  const el = $('#manageBody');
  if(!el.innerHTML.trim()) el.innerHTML = '<div class="snote">读取中…</div>';
  try{
    const [d, st] = await Promise.all([api('/api/exts'), api('/api/storage')]);
    DATA = {...DATA, ...d};
    const usage = {};
    (st.exts || []).forEach(x => { usage[x.id] = x; });
    MANAGE.usage = usage;
    MANAGE.webview = st.webview || {bytes: 0};
    MANAGE.storage = st;
    render();
    renderManage();
  }catch(e){
    el.innerHTML = `<div class="snote">读取失败：${esc(e.message)}</div>`;
  }finally{ btn && (btn.disabled = false); }
}

function setSort(kind){
  MANAGE.sort = kind;
  renderManage();
}

function mgBadge(e){
  if(!e.enabled) return ['已禁用', 'warn'];
  return [STATE_TXT[e.state] || e.state, BADGE_CLS[e.state] || ''];
}

// ---------------------------------------------------------------- 设置根目录

function setRow(icon, label, note, value, code){
  return `<button class="setrow" onclick="${code}">
    <span class="sic">${icon}</span>
    <span class="sl"><b>${esc(label)}</b>${
      note ? `<small>${esc(note)}</small>` : ''}</span>
    <span class="chev">›</span>
  </button>`;
}

function setGroup(title, rows){
  return `<div class="sethead">${esc(title)}</div>
    <div class="setgrp">${rows.join('')}</div>`;
}

function renderManage(){
  const conf = DATA.settings || {
    extensionsEnabled: true, disabled: [],
    watchdogTimeout: 5, httpTimeout: 15, cardRefresh: 15,
  };
  $('#manageBody').classList.remove('slotwrap');
  if(MSUB && MSUB.indexOf('slot:') === 0) return renderMgSlot(MSUB);
  $('#mgTitle').textContent = MSUB ? (MSUB_TITLE[MSUB] || '设置') : '设置';

  if(MSUB === 'exts') return renderMgExts(conf);
  if(MSUB === 'kernel') return renderMgKernel(conf);
  if(MSUB === 'store') return mgStoreLoad();
  if(MSUB === 'backup') return renderMgBackup();
  if(MSUB === 'pers') return renderMgPers(conf);
  if(MSUB === 'topo') return mgTopoLoad();
  if(MSUB === 'mounts') return renderMgMounts();
  if(MSUB === 'pkgs') return mgPkgsLoad();
  if(MSUB === 'about') return renderMgAbout(conf);
  renderMgRoot(conf);
}

// 内核级扩展在设置页里挂的子页：内核只是壳 iframe，页面内容由扩展 web 文件提供。
// key 形如 slot:<extId>:<slotId>；扩展未装/未授权/未运行时显示不可用说明。
function renderMgSlot(sub){
  const key = sub.slice(5);
  const slot = (DATA.settingsSlots || []).find(s => (s.extId + ':' + s.id) === key);
  if(!slot){
    $('#mgTitle').textContent = '内核模块';
    $('#manageBody').innerHTML =
      '<div class="empty"><b>模块未安装</b>该内核级扩展不在当前列表里</div>';
    return;
  }
  $('#mgTitle').textContent = slot.title || '内核模块';
  const ok = slot.enabled && slot.state === 'running' && slot.coreTrusted !== false;
  if(!ok){
    const why = slot.coreTrusted === false
      ? '待授权：请先到「管理扩展」确认授权'
      : (!slot.enabled ? '该内核级扩展当前被禁用' : '该内核级扩展未运行，点右上角刷新重试');
    $('#manageBody').innerHTML =
      `<div class="empty"><b>${esc(slot.title)} 当前不可用</b>${esc(why)}</div>`;
    return;
  }
  const mb = $('#manageBody');
  mb.classList.add('slotwrap');
  mb.innerHTML = `<iframe class="slotframe" src="${esc(slot.url)}"></iframe>`;
}

function renderMgRoot(conf){
  const list = DATA.exts || [];
  const running = list.filter(e => e.enabled && e.state === 'running').length;
  const total = (MANAGE.storage || {}).total || 0;
  const groups = [
    setGroup('运行时', [
      setRow('⚙', '内核参数', '看门狗 / HTTP 超时 / 重启与缓存',
        `看门狗 ${conf.watchdogTimeout || 5}s`, "mgGo('kernel')"),
      setRow('⇄', '通信拓扑', '服务、订阅与共享存储', '', "mgGo('topo')"),
      cap('pkgs') ? setRow('◈', '运行时包', '不重编译 APK 安装 Python 包（实验性）',
        (DATA.pkgInstalled || []).length ? `${DATA.pkgInstalled.length} 个` : '', "mgGo('pkgs')") : '',
    ].filter(Boolean)),
    setGroup('扩展', [
      setRow('▦', '管理扩展', '启停、权限、体积与删除、创建与导入',
        `${list.length} 个 · ${running} 运行中`, "mgGo('exts')"),
      setRow('⇣', '扩展仓库', '从远端获取与更新扩展', '', 'openRepo()'),
    ]),
    ...(DATA.settingsSlots || []).length ? [setGroup('内核模块',
      (DATA.settingsSlots || []).map(s => {
        const ok = s.enabled && s.state === 'running' && s.coreTrusted !== false;
        const note = (s.note || '') + (ok ? '' : ' · 不可用');
        return setRow(s.icon || '◈', s.title, note, '',
          `mgGo('slot:${s.extId}:${s.id}')`);
      })
    )] : [],
    setGroup('数据', [
      setRow('▤', '存储', '代码、数据、日志与缓存占用',
        total ? fmt(total) : '', "mgGo('store')"),
      cap('mount') ? setRow('◫', '挂载卷', '把授权的文件夹映射成扩展可见的卷',
        (DATA.mounts || []).length ? `${DATA.mounts.length} 个` : '', "mgGo('mounts')") : '',
      setRow('⤓', '备份与恢复', '全量备份、整份恢复、换机迁移', '', "mgGo('backup')"),
    ]),
    setGroup('个性化', [
      setRow('◈', '外观与桌面', '主题 / 视图 / 图标密度 / 字体 / 分组',
        persSummary(), "mgGo('pers')"),
    ]),
    setGroup('关于', [
      setRow('ⓘ', '关于 Potential', '程序信息、版本与运行环境',
        `v${DATA.kernel || ''}`, "mgGo('about')"),
    ]),
  ];
  $('#manageBody').innerHTML = groups.join('') +
    `<div class="snote" style="margin-top:16px">扩展在自己的 Python 环境里执行，
      装之前确认来源可信；总开关与禁用状态跨重启保留。</div>`;
}

// ---------------------------------------------------------------- 二级页：个性化

function persSummary(){
  const ui = uiCfg();
  const theme = ui.theme === 'black' ? '纯黑' : '深色';
  const view = ui.view === 'list' ? '列表' : '宫格';
  return `${theme} · ${view}`;
}

function segRow(label, note, key, choices, labels){
  const cur = uiCfg()[key] || choices[0];
  return `<div class="srow">
    <div class="shd"><b>${esc(label)}</b><span></span></div>
    <div class="smeta">${esc(note)}</div>
    <div class="seg">${choices.map((v, i) =>
      `<button class="${v === cur ? 'on' : ''}"
        onclick="pickUI('${key}','${v}',this)">${esc(labels[i])}</button>`
    ).join('')}</div>
  </div>`;
}

function renderMgPers(conf){
  const ui = uiCfg();
  const hidden = DATA.desktop.hidden || [];
  const accents = [
    ['#4C8DFF','蓝'],['#3DDC84','绿'],['#FFB020','橙'],
    ['#FF5C5C','红'],['#A97BFF','紫'],['#00BCD4','青'],
  ];
  const swatches = accents.map(([c, n]) =>
    `<button style="background:${c}" title="${n}" class="${c === ui.accent ? 'on' : ''}"
      onclick="pickUI('accent','${c}',this)"></button>`).join('');
  const groupsList = [...new Set((DATA.exts || []).map(e =>
    (e.desktop && e.desktop.group) || ''))];
  const folded = ui.collapsed || [];

  $('#manageBody').innerHTML = `
    <div class="sh"><span>外观</span><em>只影响桌面，不改扩展页面</em></div>
    ${segRow('主题', '深色为默认，纯黑更适合 OLED 省电', 'theme',
      ['dark','black'], ['深色','纯黑'])}
    ${(() => {
      const skins = DATA.themes || [];
      const cur = ui.skin || '';
      const chips = [{id:'', name:'内置'}].concat(skins).map(t =>
        `<button class="${t.id === cur ? 'on' : ''}"
          onclick="pickUI('skin','${esc(t.id)}',this)">${esc(t.name)}</button>`
      ).join('');
      return `<div class="srow">
        <div class="shd"><b>主题包</b><span>${esc(
          (skins.find(t => t.id === cur) || {}).name || '内置')}</span></div>
        <div class="smeta">外挂样式包，从扩展仓库获取；不选则用内置主题</div>
        <div class="seg">${chips}</div>
      </div>`;
    })()}
    ${segRow('视图', '宫格看图标，列表看名称与描述', 'view',
      ['grid','list'], ['宫格','列表'])}
    ${segRow('图标密度', '只影响宫格视图', 'density',
      ['compact','normal','loose'], ['紧凑','标准','宽松'])}
    ${segRow('字体大小', '放大主要文字，布局尺寸不变', 'font',
      ['small','normal','large'], ['小','标准','大'])}
    <div class="srow">
      <div class="shd"><b>强调色</b><span>${esc(ui.accent || '')}</span></div>
      <div class="smeta">按钮、链接与选中态的颜色</div>
      <div class="swatches">${swatches}</div>
    </div>

    <div class="sh"><span>桌面</span><em>布局与可见性</em></div>
    <div class="srow">
      <div class="shd"><b>卡片区</b><span>${ui.cards === false ? '已隐藏' : '显示中'}</span></div>
      <div class="smeta">桌面下方的扩展数值卡片</div>
      <div class="seg">
        <button class="${ui.cards !== false ? 'on' : ''}"
          onclick="pickUI('cards',true,this)">显示</button>
        <button class="${ui.cards === false ? 'on' : ''}"
          onclick="pickUI('cards',false,this)">隐藏</button>
      </div>
    </div>
    ${groupsList.length ? `<div class="srow">
      <div class="shd"><b>分组折叠</b><span>${folded.length} 组已收起</span></div>
      <div class="smeta">收起的分组在桌面上只显示标题</div>
      <div class="seg">${groupsList.map(g => {
        const name = g || '其他';
        return `<button class="${folded.includes(name) ? 'on' : ''}"
          onclick="toggleGroupFromSetting('${esc(name)}',this)">${esc(name)}</button>`;
      }).join('')}</div>
    </div>` : ''}
    <div class="srow">
      <div class="shd"><b>编辑桌面</b><span>拖动排序、移除图标</span></div>
      <div class="smeta">进入编辑态后点图标左上角 × 移除，拖动调整顺序</div>
      <div class="sacts">
        <button onclick="closeManage();toggleEdit(true)">开始编辑</button>
      </div>
    </div>
    ${hidden.length ? `<div class="srow">
      <div class="shd"><b>已隐藏的图标</b><span>${hidden.length} 个</span></div>
      <div class="smeta">点一下放回桌面</div>
      <div class="seg">${hidden.map(id => {
        const e = DATA.exts.find(x => x.id === id);
        return `<button onclick="restoreFromSetting('${esc(id)}',this)">${
          esc((e && e.name) || id)}</button>`;
      }).join('')}</div>
    </div>` : ''}

    <div class="sh"><span>卡片刷新</span><em>桌面轮询间隔</em></div>
    <div class="srow">
      <div class="shd"><b>刷新间隔</b><span>秒</span></div>
      <div class="smeta">多久读一次扩展卡片数值；太短会增加耗电</div>
      <div class="sacts">
        <input class="knum" id="psCard" type="number" min="5" max="600"
          value="${conf.cardRefresh || 15}" style="width:88px">
        <button onclick="saveCardRefresh(this)">保存</button>
      </div>
    </div>
    <div class="snote">外观偏好写进设置文件，会随「备份与恢复」一起迁移；
      扩展自己的页面不受影响。</div>
  `;
}

/** 设置里的分段/色板选择：写后端 → 应用 → 重绘设置页保持选中态。 */
async function pickUI(key, value, btn){
  if(btn && key !== 'collapsed') btn.parentElement.querySelectorAll('button')
    .forEach(b => b.classList.remove('on'));
  if(btn) btn.classList.add('on');
  const ok = await saveUI({[key]: value});
  if(!ok) renderManage();
}

function toggleGroupFromSetting(name, btn){
  btn.classList.toggle('on');
  toggleGroup(name);
}

async function restoreFromSetting(id, btn){
  await restore(id);
  renderManage();
}

async function saveCardRefresh(btn){
  const v = Number($('#psCard').value);
  btn && (btn.disabled = true);
  try{
    const d = await post('/api/settings', {cardRefresh: v});
    DATA = {...DATA, ...d};
    if(window.__applyKernelSettings) window.__applyKernelSettings(d.settings);
    toast('卡片刷新间隔已保存');
  }catch(e){ toast('保存失败：' + e.message); }
  finally{ btn && (btn.disabled = false); }
}

// ---------------------------------------------------------------- 二级页：扩展

function renderMgExts(conf){
  const list = [...(DATA.exts || [])];
  const size = e => (MANAGE.usage[e.id] || {}).total || 0;

  if(MANAGE.sort === 'size') list.sort((a, b) => size(b) - size(a));
  else if(MANAGE.sort === 'state') list.sort((a, b) =>
    (a.enabled === b.enabled) ? (a.name || a.id).localeCompare(b.name || b.id)
      : (a.enabled ? -1 : 1));
  else list.sort((a, b) => (a.name || a.id).localeCompare(b.name || b.id));

  const rows = list.length ? list.map(e => {
    const [badge, bcls] = mgBadge(e);
    const perms = e.permissions || [];
    const chips = perms.length
      ? perms.map(p => `<span>${esc(p)}</span>`).join('')
      : '<span class="none">无权限</span>';
    const deps = e.deps || [];
    const dep = e.depsState;
    const depBad = dep && !dep.ok;
    const depLine = deps.length
      ? `<div class="mgdeps${depBad ? ' bad' : ''}">库依赖：${deps.map(d => esc(d)).join('、')}${
          depBad ? ' · 缺 ' + esc((dep.missing || []).concat(dep.unknown || []).join('、'))
                 : (dep && dep.ok ? ' · 已就绪' : '')}</div>`
      : '';
    const canEnable = e.enabled || (dep ? dep.ok : true);
    return `<div class="mgrow ${e.enabled ? '' : 'dis'}">
      <div class="mghd"><b>${esc(e.name || e.id)}</b>
        <span class="badge ${bcls}">${esc(badge)}</span>
        <span>${fmt(size(e))}</span>
      </div>
      <div class="mgmeta"><code>${esc(e.id)}</code> · v${esc(e.version || '?')}
        ${e.error ? ' · ' + esc(e.error) : ''}</div>
      <div class="chips">${chips}</div>
      ${e.type === 'core' ? `<div class="mgmeta">内核级扩展 · 能力：${
        (e.kernel || []).map(k => '<code>' + esc(k) + '</code>').join(' ') || '无'
      }${e.coreTrusted === false ? ' · 待授权' : ''}</div>` : ''}
      ${depLine}
      <div class="mgacts">
        ${e.type === 'core' && e.coreTrusted === false
          ? `<button class="primary" onclick="approveCore('${esc(e.id)}', this)">授权</button>` : ''}
        <button class="ghost" onclick="openExt('${esc(e.id)}','/')"
          ${e.enabled ? '' : 'disabled'}>打开</button>
        <button class="${e.enabled ? 'danger' : 'primary'}"
          onclick="${e.enabled ? 'disableExt' : 'enableExt'}('${esc(e.id)}', this)"
          ${e.enabled ? '' : (canEnable ? '' : 'disabled')}>${
          e.enabled ? '禁用' : (canEnable ? '启用' : '缺依赖')}</button>
        <button class="ghost" onclick="openEditor('${esc(e.id)}')">编辑</button>
        <button class="ghost" onclick="showLogs('${esc(e.id)}')">日志</button>
        <button class="ghost danger"
          onclick="confirmAct(this,'确认删除',() => delExtManage('${esc(e.id)}', this))">删除</button>
      </div>
      ${(cap('pkgs') && depBad) ? `<div class="mgdephelp">到 <a onclick="mgGo('pkgs')">设置 → 运行时包</a> 安装缺失的库后，刷新即可启用</div>` : ''}
    </div>`;
  }).join('') : '<div class="snote">还没有扩展。</div>';

  $('#manageBody').innerHTML = `
    <div class="switch">
      <div class="txt">扩展总开关
        <small>关闭后所有扩展停止运行，桌面只保留内核入口</small></div>
      <button class="${conf.extensionsEnabled ? 'on' : 'danger'}"
        onclick="setGlobal(${conf.extensionsEnabled ? 'false' : 'true'}, this)">
        ${conf.extensionsEnabled ? '已启用' : '已禁用'}</button>
    </div>
    <div class="mgtop">
      <button class="primary" onclick="openWizard()">创建扩展</button>
      <button onclick="doImport()">导入 zip</button>
      <button class="ghost" onclick="refresh(this)">重新扫描</button>
      <details class="sortdd">
        <summary>排序：${{size:'体积',name:'名称',state:'状态'}[MANAGE.sort] || '体积'}</summary>
        <div class="ddmenu">
          <button onclick="setSort('size')">按体积</button>
          <button onclick="setSort('name')">按名称</button>
          <button onclick="setSort('state')">按状态</button>
        </div>
      </details>
    </div>
    <div class="sh"><span>扩展</span><em>${list.length} 个 · 体积累计 ${
      fmt(list.reduce((a, e) => a + size(e), 0))}</em></div>
    ${rows}
    <div class="snote">禁用是持久状态，重启后仍不加载；删除扩展默认保留数据，
      可在「存储 → 残留数据」中彻底清除。</div>
  `;
}

// ---------------------------------------------------------------- 二级页：内核

function renderMgKernel(conf){
  $('#manageBody').innerHTML = `
    <div class="sh"><span>运行时调优</span><em>立即生效</em></div>
    <div class="srow">
      <div class="shd"><b>内核参数</b><span>秒</span></div>
      <div class="smeta">看门狗限制单次扩展调用；HTTP 为出站读取超时。
        卡片刷新间隔在「个性化」里设置。</div>
      <div class="ksgrid">
        <label>看门狗
          <input class="knum" id="ksWatchdog" type="number" min="2" max="120"
            value="${conf.watchdogTimeout || 5}">
        </label>
        <label>HTTP 读取
          <input class="knum" id="ksHttp" type="number" min="5" max="300"
            value="${conf.httpTimeout || 15}">
        </label>
      </div>
      <div class="sacts">
        <button onclick="saveKernelSettings(this)">保存内核参数</button>
      </div>
      <div class="snote">看门狗只影响后续调用，运行中的调用保持原时限。</div>
    </div>
    <div class="sh"><span>稳定性</span><em>重启与缓存</em></div>
    <div class="srow">
      <div class="shd"><b>重启运行时</b><span>约 2–3 秒</span></div>
      <div class="smeta">重建 Python 解释器与 WebView，按上次运行集合加载；
        未保存的页面状态会丢失</div>
      <div class="sacts">
        <button class="danger"
          onclick="confirmAct(this,'确认重启',() => restartRuntime())">重启</button>
      </div>
    </div>
    <div class="srow">
      <div class="shd"><b>WebView 缓存</b></div>
      <div class="smeta">HTTP / Code Cache / DOM Storage / IndexedDB / Cookie，
        清理后页面需重新加载</div>
      <div class="sacts"><button class="danger"
        onclick="confirmAct(this,'确认清理',() => clearWebview(this))">清缓存</button></div>
    </div>
    <div class="snote">重启是进程级：解释器、WebView 与静态状态全部归零，页面会重新加载。</div>
  `;
}

// ---------------------------------------------------------------- 二级页：存储

async function mgStoreLoad(){
  const el = $('#manageBody');
  el.innerHTML = '<div class="snote">统计中…</div>';
  try{
    const d = await api('/api/storage');
    MANAGE.storage = d;
    if(MSUB !== 'store') return;
    renderStore(d, '#manageBody');
  }catch(e){
    if(MSUB === 'store') el.innerHTML = `<div class="snote">读取失败：${esc(e.message)}</div>`;
  }
}

/** 存储页只在设置里，清理操作后重绘当前打开的页面。 */
function refreshStorage(){
  if($('#manage').classList.contains('on') && MSUB === 'store') return mgStoreLoad();
}

// ---------------------------------------------------------------- 二级页：挂载卷

/** 把卷名变成可嵌进 onclick="" 的 JS 单引号字面量。卷名不含反斜杠与斜杠。 */
function jsq(s){ return "'" + String(s).split("'").join("\\'")
  .replace(/"/g,'&quot;').replace(/</g,'&lt;') + "'" }

/** 包名规范化：小写、下划线/点统一成连字符，去掉版本约束（与 pkgmgr._norm_pkg 对齐）。 */
function normPkg(s){ return String(s||'').trim().toLowerCase()
  .split(/[<>=!~\[\s]/)[0].replace(/_/g,'-').replace(/\./g,'-') }

function renderMgMounts(){
  const list = DATA.mounts || [];
  if(MEDIT && !list.some(v => v.name === MEDIT)) MEDIT = null;
  const rows = list.map(v => {
    if(MEDIT === v.name){
      return `<div class="srow">
        <div class="shd"><b>重命名卷</b><span>${v.read_only ? '只读' : '可写'}</span></div>
        <input class="mntin" id="mntName" maxlength="32" value="${esc(v.name)}"
          autocapitalize="off" autocomplete="off" spellcheck="false">
        <div class="snote">只能用英文、数字、下划线、减号，1–32 个字符，且不能是保留名 data。</div>
        <div class="sacts">
          <button class="primary" onclick="mountRenameSave(${jsq(v.name)}, this)">保存</button>
          <button class="ghost" onclick="mountRenameCancel()">取消</button>
        </div>
      </div>`;
    }
    return `<div class="srow">
      <div class="shd">
        <b>${esc(v.name)}</b>
        <span>${v.read_only ? '只读' : '可写'}</span>
      </div>
      <div class="smeta">ctx.mount.get('${esc(v.name)}')</div>
      <div class="smeta" title="实际文件系统路径">实际路径：${esc(v.path || '未知')}</div>
      <div class="sacts">
        <button class="ghost" onclick="mountRenameStart(${jsq(v.name)})">重命名</button>
        <button onclick="mountMode(${jsq(v.name)}, '${v.read_only ? 'rw' : 'ro'}', this)">
          ${v.read_only ? '改为可写' : '改为只读'}</button>
        <button onclick="mountRemove(${jsq(v.name)}, this)">移除</button>
      </div>
    </div>`;
  }).join('');
  $('#manageBody').innerHTML = `
    <div class="sh"><span>挂载卷</span><em>${list.length} 个</em></div>
    <div class="srow">
      <div class="shd"><b>把文件夹挂进来</b><span>系统授权</span></div>
      <div class="smeta">选一个文件夹，扩展通过卷名访问；实际路径在下方列出，仅用于查看。</div>
      <div class="sacts"><button onclick="doPickMount(this)">＋ 添加文件夹</button></div>
      <div class="snote">默认只读；需要写入时改模式。卷名只能使用英文、数字、
        下划线和减号，且不能是保留名 data（与系统路径冲突），添加后可在下方重命名。
        文件夹授权由系统保存，可在系统设置里随时收回。</div>
    </div>
    ${rows || '<div class="snote">还没有挂载卷。</div>'}
    <div class="snote" style="margin-top:14px">扩展要在 manifest 的 permissions 里声明
      <b>storage</b>，才能用 ctx.mount。卷内容只通过「卷名/相对路径」访问，
      绝对路径与 .. 一律拦下。</div>`;
}

function doPickMount(btn){
  if(cap('pickMount')){
    btn && (btn.disabled = true);
    window.Shell.pickMount();
    toast('正在打开文件夹选择…');
  }else{
    toast('当前环境不支持目录授权');
  }
}

window.__mountResult = async function(d){
  if(!d) return;
  if(d.ok){
    toast('已挂载：' + (d.name || '文件夹'));
  }else{
    toast('挂载失败：' + (d.error || '未知原因'), 3600);
  }
  // 重取 payload 让卷列表立刻刷新
  await manageLoad();
  renderMgMounts();
};

function mountRenameStart(name){
  MEDIT = name;
  renderMgMounts();
  const input = $('#mntName');
  if(input){ input.focus(); input.select(); }
}

function mountRenameCancel(){
  MEDIT = null;
  renderMgMounts();
}

async function mountRenameSave(old, btn){
  const to = (($('#mntName') || {}).value || '').trim();
  if(!/^[A-Za-z0-9_-]{1,32}$/.test(to)){
    toast('卷名只能用英文、数字、下划线、减号（1–32 位）', 3200);
    return;
  }
  if(to.toLowerCase() === 'data'){
    toast('data 是系统保留名，不能用作卷名', 3200);
    return;
  }
  if(to === old){ MEDIT = null; renderMgMounts(); return; }
  btn && (btn.disabled = true);
  try{
    const d = await api('/api/mounts/rename', {method:'POST',
      body: JSON.stringify({name: old, to})});
    if(!d || !d.ok) throw new Error((d && d.error) || '重命名失败');
    MEDIT = null;
    await manageLoad();
    renderMgMounts();
    toast(`已重命名为 ${to}`);
  }catch(e){
    toast('重命名失败：' + e.message, 3400);
    if(btn) btn.disabled = false;
  }
}

async function mountMode(name, mode, btn){
  btn && (btn.disabled = true);
  try{
    const d = await api('/api/mounts/mode', {method:'POST',
      body: JSON.stringify({name, mode})});
    if(!d || !d.ok) throw new Error((d && d.error) || '切换失败');
    await manageLoad();
    renderMgMounts();
  }catch(e){ toast('操作失败：' + e.message, 3000); if(btn) btn.disabled = false; }
}

async function mountRemove(name, btn){
  btn && (btn.disabled = true);
  try{
    const d = await api('/api/mounts/remove', {method:'POST',
      body: JSON.stringify({name})});
    if(!d || !d.ok) throw new Error((d && d.error) || '移除失败');
    await manageLoad();
    renderMgMounts();
  }catch(e){ toast('操作失败：' + e.message, 3000); if(btn) btn.disabled = false; }
}

// ---------------------------------------------------------------- 二级页：运行时包

let PKG_STATUS = null;
let PKG_CATALOG = null;
let PKG_CFG = null;
let PKG_SEARCH = '';

// 刷新全量包目录（联网抓两个专有源），完成后重绘。
async function pkgRefreshCatalog(btn){
  if(btn) btn.disabled = true;
  try{
    const d = await api('/api/pkgs/catalog/refresh', {method:'POST'});
    toast(d.ok ? `目录已更新：${d.count} 个包` : ('刷新失败：' + (d.error || '未知原因')), 3200);
    const cat = await api('/api/pkgs/catalog');
    PKG_CATALOG = cat;
    renderMgPkgs(PKG_STATUS || {}, cat, null);
  }catch(e){ toast('刷新失败：' + e.message, 3200); }
  finally{ if(btn) btn.disabled = false; }
}

// 全量包搜索：输入时局部重绘清单区，不动安装状态。
function pkgSearch(v){
  PKG_SEARCH = v || '';
  const box = $('#pkgAllList');
  if(!box) return;
  const all = (PKG_CATALOG && PKG_CATALOG.all) || [];
  const q = PKG_SEARCH.trim().toLowerCase();
  const hits = q ? all.filter(n => n.includes(q)).slice(0, 60) : [];
  box.innerHTML = q
    ? (hits.length
        ? hits.map(n => `<button class="chip" onclick="pkgFill(${jsq(n)})">${esc(n)}</button>`).join('')
        : '<span class="snote">没有匹配的包</span>')
    : '<span class="snote">输入包名搜索全部可安装包</span>';
}

async function mgPkgsLoad(){
  const el = $('#manageBody');
  el.innerHTML = '<div class="snote">读取运行时包状态…</div>';
  try{
    const [st, cat, diag, cfg] = await Promise.all([
      api('/api/pkgs/status'),
      api('/api/pkgs/catalog'),
      api('/api/pkgs/diagnose'),
      api('/api/pkgs/config'),
    ]);
    PKG_STATUS = st; PKG_CATALOG = cat; PKG_CFG = cfg;
    renderMgPkgs(st, cat, diag);
    if(st.state === 'running') mgPkgsPoll();
  }catch(e){
    el.innerHTML = '<div class="snote">读取失败：' + esc(e.message) + '</div>';
  }
}

// 安装中只就地刷新日志面板，不重建整页——否则滚动位置/展开状态/输入全丢，
// 看起来就像「日志只有跑完才出现」。
function pkgLogPanel(st){
  const log = st.log || '（还没有日志输出）';
  return `<div class="shd" style="margin-top:12px"><b>实时日志</b><span id="pkgStageTag">${esc(st.stage || '准备中')}</span></div>
    <pre id="pkgLogBody" class="pklog">${esc(log)}</pre>`;
}

function pkgUpdateLive(st){
  const body = $('#pkgLogBody');
  if(body){
    body.textContent = st.log || '（还没有日志输出）';
    body.scrollTop = body.scrollHeight;   // 自动跟到最新一行
  }
  const tag = $('#pkgStageTag');
  if(tag) tag.textContent = st.stage || '处理中';
  const note = $('#pkgRunNote');
  if(note) note.textContent = st.stage ? st.stage + '…' : '处理中…';
}

function mgPkgsPoll(){
  const tick = async () => {
    let st;
    try{ st = await api('/api/pkgs/status'); }catch(e){ setTimeout(tick, 900); return; }
    if(MSUB !== 'pkgs') return;
    if(st.state === 'running'){
      pkgUpdateLive(st);
      setTimeout(tick, 700);
    }else{
      PKG_STATUS = st;
      renderMgPkgs(st, PKG_CATALOG, null);
      toast(st.state === 'ok' ? '安装完成，重启内核后生效' : (st.error || '安装结束'));
    }
  };
  setTimeout(tick, 500);
}

function renderMgPkgs(st, cat, diag, polling){
  diag = diag || PKG_DIAG || {};
  const busy = st.state === 'running';
  const catAll = cat.all || [];
  const catTs = cat.catalog_ts || 0;
  const catStale = !!cat.catalog_stale;
  const catErr = cat.catalog_error || '';
  const installed = st.installed || [];
  const instRows = installed.map(v =>
    `<div class="srow"><div class="shd"><b>${esc(v.name)}</b><span>${esc(v.version)}</span></div>
     <div class="sacts"><button class="ghost" onclick="pkgRemove(${jsq(v.name)}, this)">移除</button></div></div>`
  ).join('') || '<div class="snote">还没有安装运行时包。</div>';

  const verified = (cat.verified || []).map(v =>
    `<button class="chip" onclick="pkgFill(${jsq(v.name + '==' + v.version)})" title="${esc(v.note)}">
       ${esc(v.name)} <em>${esc(v.version)}</em></button>`
  ).join('');

  const diagOk = diag.ok;
  const diagLine = diag
    ? `Python ${esc(diag.python || '?')} · API ${esc(diag.api || '?')} · pip ${diag.pip ? esc(diag.pip) : '<b style="color:var(--err)">不可用</b>'}`
    : '诊断信息加载中…';

  $('#manageBody').innerHTML = `
    <div class="sh"><span>运行时包</span><em>实验性</em></div>
    <div class="srow">
      <div class="shd"><b>环境自检</b><span>${diagOk ? '就绪' : '待验证'}</span></div>
      <div class="smeta">${diagLine}</div>
      ${diag.pip_error ? '<div class="snote" style="color:var(--err)">' + esc(diag.pip_error) + '</div>' : ''}
      ${diag.native_tag && diag.native_tag.length ? '<div class="smeta">tag: ' + esc(diag.native_tag.join(', ')) + '</div>' : ''}
      <div class="snote">真机首次使用请点「重新自检」，确认 pip 在本机可用。
        这一步是整个功能能否运行的关键。</div>
      <div class="sacts"><button class="ghost" onclick="pkgDiagnose(this)">重新自检</button></div>
    </div>
    ${pkgMirrorHtml()}
    <div class="srow">
      <div class="shd"><b>安装包</b><span>包名[==版本]</span></div>
      <input class="mntin" id="pkgSpec" maxlength="200" placeholder="例如 numpy==1.26.2"
        autocapitalize="off" autocomplete="off" spellcheck="false">
      <div class="snote">只读 wheel，不编译；装完需重启内核。内置基线库
        （requests / pillow）不会被覆盖。</div>
      <div class="sacts"><button class="primary" ${busy ? 'disabled' : ''}
        onclick="pkgAdd(this)">${busy ? '安装中…' : '＋ 添加并安装'}</button></div>
    </div>
    <div class="srow">
      <div class="shd"><b>可安装清单</b><span>cp310 · arm64</span></div>
      <div class="chips" style="padding:6px 0;border:0;background:none">${verified || '加载中…'}</div>
    </div>
    <div class="srow">
      <div class="shd"><b>全部可安装包</b><span>${catAll.length ? catAll.length + ' 个' : '未缓存'}</span></div>
      <input class="mntin" id="pkgSearchIn" maxlength="60" placeholder="输入包名搜索"
        value="${esc(PKG_SEARCH)}" autocapitalize="off" autocomplete="off" spellcheck="false"
        oninput="pkgSearch(this.value)">
      <div class="chips" id="pkgAllList" style="padding:6px 0;border:0;background:none;max-height:180px;overflow:auto"></div>
      <div class="smeta">${catStale ? '目录未缓存或已过期，点下面按钮更新' :
        '目录更新于 ' + new Date(catTs * 1000).toLocaleString()}${catErr ? ' · ' + esc(catErr) : ''}</div>
      <div class="sacts"><button class="ghost" onclick="pkgRefreshCatalog(this)">刷新目录</button></div>
    </div>
    <div class="sh"><span>已安装</span><em>${installed.length} 个</em></div>
    ${instRows}
    ${busy ? '<div class="snote" id="pkgRunNote">' + esc(st.stage || '处理中') + '…</div>' : ''}
    ${st.error ? '<div class="snote" style="color:var(--err)">' + esc(st.error) + '</div>' : ''}
    ${pkgLogPanel(st)}
    <div class="sacts">
      <button class="ghost"
        onclick="confirmAct(this,'确认清空',() => pkgClearLog(this))"
        ${busy ? 'disabled' : ''}>清空日志</button>
      <button class="ghost"
        onclick="confirmAct(this,'确认清理',() => pkgClearCache(this))">清理下载缓存</button>
      <button class="ghost"
        onclick="confirmAct(this,'确认清空',() => pkgReset(this))"
        ${busy ? 'disabled' : ''}>清空运行时包</button>
    </div>
    <div class="snote" style="margin-top:14px">带 C 扩展的包需预加载 .so，兼容性以真机自检为准；
      不同扩展共享同一套版本。Chaquopy / Py Extra 是 Android wheel 专有源，固定保留。</div>`;
  pkgSearch(PKG_SEARCH);
  const logBody = $('#pkgLogBody');
  if(logBody) logBody.scrollTop = logBody.scrollHeight;   // 首屏也停在最末行
}

// 镜像配置：索引源 + GitHub 代理，预设可选 + 自定义，仿仓库线路交互。
function pkgMirrorHtml(){
  const cfg = (PKG_CFG && PKG_CFG.config) || {};
  const indexes = (PKG_CFG && PKG_CFG.indexes) || [];
  const proxies = (PKG_CFG && PKG_CFG.ghProxies) || [];
  const idxOpts = indexes.map(x =>
    `<option value="${esc(x.value)}"${x.value === cfg.index ? ' selected' : ''}>${esc(x.name)}</option>`
  ).join('') + `<option value="custom"${pkgIsCustom(cfg.index, indexes) ? ' selected' : ''}>自定义</option>`;
  const ghOpts = `<option value=""${cfg.ghProxy === '' ? ' selected' : ''}>直连 GitHub</option>` +
    proxies.map(x =>
      `<option value="${esc(x.value)}"${x.value === cfg.ghProxy ? ' selected' : ''}>${esc(x.name)}</option>`
    ).join('') + `<option value="custom"${pkgIsCustom(cfg.ghProxy, proxies) ? ' selected' : ''}>自定义</option>`;
  const idxCustom = pkgIsCustom(cfg.index, indexes) ? cfg.index : '';
  const ghCustom = pkgIsCustom(cfg.ghProxy, proxies) ? cfg.ghProxy : '';
  return `
    <div class="srow">
      <div class="shd"><b>下载源</b><span>可自定义</span></div>
      <div class="flabel">PyPI 索引</div>
      <select class="field" id="pkgIndex" onchange="pkgMirrorToggle()">${idxOpts}</select>
      <input class="field" id="pkgIndexCustom" spellcheck="false" autocapitalize="off"
        value="${esc(idxCustom)}" placeholder="自定义索引，如 https://mirrors.example.com/simple/"
        style="${idxCustom ? '' : 'display:none'}">
      <div class="flabel">GitHub 下载代理</div>
      <select class="field" id="pkgGh" onchange="pkgMirrorToggle()">${ghOpts}</select>
      <input class="field" id="pkgGhCustom" spellcheck="false" autocapitalize="off"
        value="${esc(ghCustom)}" placeholder="自定义代理，可含 {url} 占位符"
        style="${ghCustom ? '' : 'display:none'}">
      <div class="snote">索引决定包从哪下载；代理只加速 GitHub 上的 wheel，可留「直连」。
        内置预设已按国内可用性排序；不确定的先用预设。</div>
      <div class="sacts"><button class="ghost" onclick="pkgMirrorSave(this)">保存下载源</button></div>
    </div>`;
}

function pkgIsCustom(value, presets){
  if(!value) return false;
  return !(presets || []).some(x => x.value === value);
}

function pkgMirrorToggle(){
  const idx = $('#pkgIndex'), gh = $('#pkgGh');
  if(idx) $('#pkgIndexCustom').style.display = idx.value === 'custom' ? '' : 'none';
  if(gh) $('#pkgGhCustom').style.display = gh.value === 'custom' ? '' : 'none';
}

async function pkgMirrorSave(btn){
  const idxSel = ($('#pkgIndex') || {}).value;
  const ghSel = ($('#pkgGh') || {}).value;
  const index = idxSel === 'custom' ? ($('#pkgIndexCustom').value || '').trim() : idxSel;
  const ghProxy = ghSel === 'custom' ? ($('#pkgGhCustom').value || '').trim() : ghSel;
  if(!index){ toast('请填写索引地址', 3000); return; }
  btn && (btn.disabled = true);
  try{
    PKG_CFG = await api('/api/pkgs/config', {method:'POST',
      body: JSON.stringify({index, ghProxy})});
    if(!PKG_CFG || !PKG_CFG.ok) throw new Error((PKG_CFG && PKG_CFG.error) || '保存失败');
    renderMgPkgs(PKG_STATUS || {installed:[], state:'idle'}, PKG_CATALOG, PKG_DIAG);
    toast('下载源已保存，下次安装生效', 2400);
  }catch(e){ toast('保存失败：' + e.message, 3600); if(btn) btn.disabled = false; }
}

let PKG_DIAG = null;

function pkgFill(spec){
  const inp = $('#pkgSpec');
  if(inp){ inp.value = spec; inp.focus(); }
}

async function pkgDiagnose(btn){
  btn && (btn.disabled = true);
  try{
    PKG_DIAG = await api('/api/pkgs/diagnose');
    renderMgPkgs(PKG_STATUS || {installed:[], state:'idle'}, PKG_CATALOG, PKG_DIAG);
    toast(PKG_DIAG.ok ? 'pip 自检通过' : 'pip 不可用，见上方错误', 3600);
  }catch(e){ toast('自检失败：' + e.message, 3200); if(btn) btn.disabled = false; }
}

async function pkgAdd(btn){
  const spec = (($('#pkgSpec') || {}).value || '').trim();
  if(!spec){ toast('先填包名'); return; }
  btn && (btn.disabled = true);
  try{
    const d = await api('/api/pkgs/add', {method:'POST',
      body: JSON.stringify({specs: spec.split(/\s+/).filter(Boolean)})});
    if(!d || !d.ok) throw new Error((d && d.error) || '启动失败');
    mgPkgsPoll();
    toast('已开始安装，请稍候…');
  }catch(e){ toast('安装失败：' + e.message, 3600); if(btn) btn.disabled = false; }
}

async function pkgRemove(name, btn){
  btn && (btn.disabled = true);
  try{
    const d = await api('/api/pkgs/remove', {method:'POST',
      body: JSON.stringify({specs:[name]})});
    if(!d || !d.ok) throw new Error((d && d.error) || '移除失败');
    mgPkgsPoll();
  }catch(e){ toast('移除失败：' + e.message, 3200); if(btn) btn.disabled = false; }
}

async function pkgReset(btn){
  btn && (btn.disabled = true);
  try{
    const d = await api('/api/pkgs/reset', {method:'POST', body:'{}'});
    if(!d || !d.ok) throw new Error((d && d.error) || '重置失败');
    mgPkgsPoll();
  }catch(e){ toast('重置失败：' + e.message, 3200); if(btn) btn.disabled = false; }
}

async function pkgClearLog(btn){
  btn && (btn.disabled = true);
  try{
    const d = await api('/api/pkgs/clear-log', {method:'POST', body:'{}'});
    if(!d || !d.ok) throw new Error((d && d.error) || '清空失败');
    const body = $('#pkgLogBody');
    if(body) body.textContent = '（日志已清空）';
    toast('日志已清空');
  }catch(e){ toast('清空失败：' + e.message, 3200); }
  if(btn) btn.disabled = false;
}

async function pkgClearCache(btn){
  btn && (btn.disabled = true);
  try{
    await api('/api/pkgs/clear-cache', {method:'POST', body:'{}'});
    toast('已清理下载缓存');
  }catch(e){ toast('清理失败：' + e.message, 3200); }
  if(btn) btn.disabled = false;
}

// ---------------------------------------------------------------- 二级页：备份

function renderMgBackup(){
  $('#manageBody').innerHTML = `
    <div class="sh"><span>全量备份</span><em>整份替换</em></div>
    <div class="srow bkbox">
      <div class="shd"><b>备份文件</b><span>迁移 / 换机</span></div>
      <div class="smeta">扩展代码 + 数据 + 桌面布局 + 共享存储</div>
      <div class="sacts">
        <button onclick="makeBackup(this)">生成备份</button>
        <button onclick="pickRestore()">从备份恢复</button>
        <input type="file" id="bkFile" accept=".zip,application/zip"
          style="display:none" onchange="restoreFile(this)">
      </div>
      <div class="snote" id="bkOut"></div>
    </div>
    <div class="snote">恢复会停掉全部扩展并整份替换，当前内容不再保留；
      备份落在 plugins 同级的 backups/ 目录，可在文件管理器里取走。</div>
  `;
}

// ---------------------------------------------------------------- 二级页：关于

function aboutUa(){
  const ua = navigator.userAgent || '';
  const chrome = (ua.match(/Chrome.([0-9.]+)/) || [])[1] || '';
  const android = (ua.match(/Android ([0-9.]+)/) || [])[1] || '';
  return {chrome, android};
}

function fmtDur(sec){
  sec = Math.max(0, Math.round(Number(sec) || 0));
  const d = Math.floor(sec / 86400);
  const h = Math.floor(sec % 86400 / 3600);
  const m = Math.floor(sec % 3600 / 60);
  if(d) return `${d} 天 ${h} 小时`;
  if(h) return `${h} 小时 ${m} 分`;
  if(m) return `${m} 分 ${sec % 60} 秒`;
  return `${sec} 秒`;
}

function abRow(key, value, id){
  return `<div class="abkv"><span>${esc(key)}</span><b${
    id ? ` id="${id}"` : ''}>${esc(value == null ? '—' : String(value))}</b></div>`;
}

function renderMgAbout(conf){
  const s = DATA.stats || {};
  const ua = aboutUa();
  const kver = DATA.kernel || '';
  const ports = DATA.ports || {};
  $('#manageBody').innerHTML = `
    <div class="abhero">
      <div class="ablogo">P</div>
      <div class="abname">Potential</div>
      <div class="abver">v${esc(kver)}${ua.android ? ' · Android ' + esc(ua.android) : ''}</div>
      <div class="abdesc">一个自用的 Android 可编程应用容器：Kotlin 做壳，内嵌 CPython，
        扩展是一个目录（manifest.json + main.py + web/），装进 plugins/ 就出现在桌面，
        不需要重新编译 APK。</div>
    </div>
    <div class="ablist">
      ${abRow('版本', 'v' + kver)}
      ${abRow('内核', kver ? 'Potential ' + kver : '…')}
      ${abRow('运行时', 'CPython ' + (DATA.py || '…'), 'abPy')}
      ${abRow('平台', DATA.platform || '…', 'abPlat')}
      ${abRow('WebView', ua.chrome ? 'Chrome/' + ua.chrome : '…')}
      ${abRow('扩展', `${s.total || 0} 个 · ${s.running || 0} 运行中`)}
      ${abRow('看门狗', `${conf.watchdogTimeout || 5} 秒`)}
      ${abRow('运行时长', DATA.uptime != null ? fmtDur(DATA.uptime) : '…', 'abUp')}
      ${abRow('定时任务 / 端口', `${DATA.tasks || 0} 个 / ${ports.used || 0} 占用`,
        'abTask')}
    </div>
    <div class="abfoot">
      <a href="https://github.com/gptuser1/potential">源码仓库</a>
      <a href="https://github.com/gptuser1/potential-extensions">扩展仓库</a>
    </div>
  `;
  // 首屏数据里没有的运行时字段，补一次 state
  if(DATA.py == null || DATA.uptime == null){
    api('/api/state').then(d => {
      if(MSUB !== 'about') return;
      DATA = {...DATA, ...d};
      const py = $('#abPy'); if(py) py.textContent = 'CPython ' + (d.py || '—');
      const plat = $('#abPlat'); if(plat) plat.textContent = d.platform || '—';
      const up = $('#abUp'); if(up) up.textContent =
        d.uptime != null ? fmtDur(d.uptime) : '—';
      const task = $('#abTask'); if(task) task.textContent =
        `${d.tasks || 0} 个 / ${((d.ports || {}).used) || 0} 占用`;
    }).catch(() => {});
  }
}

async function setGlobal(on, btn){
  btn && (btn.disabled = true);
  try{
    const d = await post('/api/settings', {extensionsEnabled: on});
    DATA = {...DATA, ...d};
    render();
    renderManage();
    toast(on ? '扩展已启用' : '扩展已全部禁用，桌面只保留内核入口', 2600);
  }catch(e){ toast('切换失败：' + e.message, 3200); }
  finally{ btn && (btn.disabled = false); }
}

async function saveKernelSettings(btn){
  const payload = {
    watchdogTimeout: Number($('#ksWatchdog').value),
    httpTimeout: Number($('#ksHttp').value),
  };
  btn && (btn.disabled = true);
  try{
    const d = await post('/api/settings', payload);
    DATA = {...DATA, ...d};
    render();
    renderManage();
    if(window.__applyKernelSettings) window.__applyKernelSettings(d.settings);
    toast('内核参数已保存，后续调用生效');
  }catch(e){ toast('保存失败：' + e.message, 3400); }
  finally{ btn && (btn.disabled = false); }
}

async function enableExt(id, btn){
  btn && (btn.disabled = true);
  try{
    const d = await post(`/api/exts/${id}/enable`);
    DATA = {...DATA, ...d};
    render(); renderManage();
    toast(`已启用 ${id}`);
  }catch(e){ toast('启用失败：' + e.message); }
  finally{ btn && (btn.disabled = false); }
}

async function disableExt(id, btn){
  btn && (btn.disabled = true);
  try{
    const d = await post(`/api/exts/${id}/disable`);
    DATA = {...DATA, ...d};
    render(); renderManage();
    toast(`已禁用 ${id}，不会再自动加载`);
  }catch(e){ toast('禁用失败：' + e.message); }
  finally{ btn && (btn.disabled = false); }
}

async function delExtManage(id, btn){
  try{
    const d = await api(`/api/exts/${id}?keepData=1`, {method: 'DELETE'});
    if(!d.ok){ toast(d.error || '删除失败', 3200); return; }
    toast(`已删除 ${id}，数据保留`, 2600);
    await manageLoad();
  }catch(e){ toast('删除失败：' + e.message, 3200); }
  finally{ btn && (btn.disabled = false); }
}

// ---------------------------------------------------------------- 稳定性

/** 进程级重启：Python.start 一个进程只允许一次，所以只能重启整个进程。 */
function restartRuntime(){
  if(cap('restartKernel')){
    toast('正在重启内核…', 4000);
    try{ window.Shell.restartKernel(); }
    catch(e){ toast('重启失败：' + e.message, 3600); }
  }else{
    toast('浏览器调试环境不支持重启运行时', 3000);
  }
}

function clearWebview(btn){
  if(cap('clearWebCache')){
    btn && (btn.disabled = true);
    toast('正在清理 WebView 缓存…', 3000);
    try{ window.Shell.clearWebCache(); }
    catch(e){
      toast('清理失败：' + e.message, 3600);
      btn && (btn.disabled = false);
    }
  }else{
    toast('当前环境没有 WebView 缓存可清', 2800);
  }
}

/** Kotlin 清完缓存后回调。重新拉一次数据，体积行才会归零。 */
window.__webCacheCleared = function(d){
  if(d) toast(`已清 WebView 缓存，释放 ${fmt(d.freed)}`, 2800);
  if($('#manage').classList.contains('on')) manageLoad();
};

// ---------------------------------------------------------------- 创建扩展

const WZ_PERMS = [
  ['net', '联网', 'ctx.http 访问网络'],
  ['notify', '通知', 'ctx.notify 发送系统通知'],
  ['task', '定时任务', 'ctx.task 定时或周期执行'],
  ['port', '端口', 'ctx.port 申请 31001–31999'],
  ['shared', '共享 KV', 'ctx.shared 跨扩展读写'],
  ['bus', '事件总线', 'ctx.bus 发布 / 订阅事件'],
  ['service', '服务调用', 'ctx.service 提供同步调用'],
  ['storage', '挂载卷', 'ctx.mount 访问用户授权的文件夹'],
];

let WZ = null;

function openWizard(){
  WZ = {
    step: 1, id: '', name: '', desc: '', color: '#4C8DFF',
    perms: [], card: false, web: true, main: '', html: '',
    mainDirty: false, htmlDirty: false,
  };
  $('#wizard').classList.add('on');
  wzRender();
}
function closeWizard(){ $('#wizard').classList.remove('on'); WZ = null; }

function wzSteps(){
  return WZ.web
    ? ['basic', 'main', 'html', 'confirm']
    : ['basic', 'main', 'confirm'];
}

function wzRender(){
  if(!WZ) return;
  const steps = wzSteps();
  if(WZ.step > steps.length) WZ.step = steps.length;
  const key = steps[WZ.step - 1];
  $('#wzStep').textContent = `${WZ.step} / ${steps.length}`;
  $('#wzBar').style.width = (WZ.step / steps.length * 100).toFixed(1) + '%';
  $('#wzBack').style.display = WZ.step === 1 ? 'none' : '';
  $('#wzNext').style.display = key === 'confirm' ? 'none' : '';
  $('#wzCreate').style.display = key === 'confirm' ? '' : 'none';
  if(key === 'basic') wzRenderBasic();
  else if(key === 'main') wzRenderMain();
  else if(key === 'html') wzRenderHtml();
  else wzRenderConfirm();
}

function wzRead(){
  if(!WZ) return;
  if($('#wzId')){
    WZ.id = $('#wzId').value.trim();
    WZ.name = $('#wzName').value.trim();
    WZ.desc = $('#wzDesc').value.trim();
    WZ.color = $('#wzColor').value || '#4C8DFF';
    WZ.perms = [...document.querySelectorAll('#wzBody [data-perm]:checked')]
      .map(x => x.dataset.perm);
    WZ.card = $('#wzCard').checked;
    WZ.web = $('#wzWeb').checked;
  }
  if($('#wzMain')) WZ.main = $('#wzMain').value;
  if($('#wzHtml')) WZ.html = $('#wzHtml').value;
}

function wzErr(msg){
  const el = $('#wzMsg');
  if(el) el.textContent = msg;
  else toast(msg, 3200);
  return false;
}

function wzRenderBasic(){
  $('#wzBody').innerHTML = `
    <label class="flabel" for="wzId">id（目录名 / 深链）</label>
    <input class="field" id="wzId" autocapitalize="off" autocorrect="off"
      spellcheck="false" placeholder="例如 weather" value="${esc(WZ.id)}">
    <label class="flabel" for="wzName">名称</label>
    <input class="field" id="wzName" placeholder="例如 天气" value="${esc(WZ.name)}">
    <label class="flabel" for="wzDesc">说明（可选）</label>
    <input class="field" id="wzDesc" maxlength="200" placeholder="一句话说明"
      value="${esc(WZ.desc)}">
    <label class="flabel" for="wzColor">主题色</label>
    <div class="wzcolor">
      <input type="color" id="wzColor" value="${esc(WZ.color)}">
      <span>${esc(WZ.color)}</span>
    </div>
    <label class="flabel">需要的权限</label>
    <div class="wzperms">
      ${WZ_PERMS.map(([key, label, desc]) => `
        <label class="wzchk">
          <input type="checkbox" data-perm="${key}"
            ${WZ.perms.includes(key) ? 'checked' : ''}>
          <span><b>${label}</b><span>${desc}</span></span>
        </label>`).join('')}
    </div>
    <label class="wzchk">
      <input type="checkbox" id="wzCard" ${WZ.card ? 'checked' : ''}>
      <span><b>桌面卡片</b><span>生成 /card 路由，桌面显示数值</span></span>
    </label>
    <label class="wzchk" style="margin-top:7px">
      <input type="checkbox" id="wzWeb" ${WZ.web ? 'checked' : ''}>
      <span><b>网页界面</b><span>生成 web/index.html；不勾选则仅后台运行</span></span>
    </label>
    <div class="snote" style="margin-top:12px">创建后可在「编辑代码」中修改入口、清单和页面。</div>
  `;
  setTimeout(() => { const el = $('#wzId'); if(el) el.focus(); }, 60);
}

function wzMainTemplate(){
  const nameLit = JSON.stringify(WZ.name || '未命名');
  const lines = [
    '# Generated by Potential.',
    '',
    '',
    'def setup(ctx):',
    '    def info():',
    `        return {"ok": True, "name": ${nameLit}}`,
    '',
    '    ctx.route.get("/info", info)',
  ];
  if(WZ.card){
    lines.push(
      '',
      '    def card():',
      '        return {"value": "—", "hint": "桌面卡片"}',
      '',
      '    ctx.route.get("/card", card)',
    );
  }
  if(WZ.perms.length){
    lines.push('', '    # 已声明权限：' + WZ.perms.join(', '));
  }
  return lines.join('\n') + '\n';
}

function wzHtmlTemplate(){
  const name = esc(WZ.name || '扩展');
  const end = '</' + 'script>';
  return `<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>${name}</title>
<style>
html,body{margin:0;height:100%;background:#0B0D10;color:#E8ECF2}
body{font:15px/1.6 -apple-system,"Noto Sans SC",system-ui,sans-serif;
  display:flex;flex-direction:column;justify-content:center;padding:30px 24px}
h1{font-size:20px;margin:0 0 6px}
p{color:#7F8B99;font-size:13px;margin:0 0 18px}
pre{background:#151A20;border:1px solid #252C35;border-radius:12px;
  padding:13px 15px;font:12px/1.7 ui-monospace,Menlo,monospace;color:#B9C4D0;
  white-space:pre-wrap;word-break:break-word}
</style></head><body>
<h1>${name}</h1>
<p>页面已生成，可以从 api/info 读取数据。</p>
<pre id="out">加载中…</pre>
<script>
fetch('api/info').then(r => r.json()).then(d => {
  document.getElementById('out').textContent = JSON.stringify(d, null, 2);
}).catch(e => {
  document.getElementById('out').textContent = '请求失败：' + e;
});
${end}
</body></html>`;
}

function wzRenderMain(){
  if(!WZ.main || !WZ.mainDirty) WZ.main = wzMainTemplate();
  $('#wzBody').innerHTML = `
    <div class="sh" style="padding:0"><span>main.py</span><em>必须定义 setup(ctx)</em></div>
    <div class="sacts" style="margin:8px 0 0">
      <button class="ghost" onclick="wzRegenMain()">按当前选项重新生成</button>
    </div>
    <textarea class="editor wzcode" id="wzMain" spellcheck="false"
      autocapitalize="off" autocomplete="off"
      oninput="WZ.main=this.value;WZ.mainDirty=true">${esc(WZ.main)}</textarea>
    <div class="snote" id="wzMsg">下一步可以继续写页面，也可以之后再改。</div>
  `;
}

function wzRegenMain(){
  if(!WZ) return;
  WZ.main = wzMainTemplate();
  WZ.mainDirty = false;
  wzRender();
}

function wzRenderHtml(){
  if(!WZ.html || !WZ.htmlDirty) WZ.html = wzHtmlTemplate();
  $('#wzBody').innerHTML = `
    <div class="sh" style="padding:0"><span>web/index.html</span><em>相对路径调用 api/</em></div>
    <div class="sacts" style="margin:8px 0 0">
      <button class="ghost" onclick="wzRegenHtml()">按当前选项重新生成</button>
    </div>
    <textarea class="editor wzcode" id="wzHtml" spellcheck="false"
      autocapitalize="off" autocomplete="off"
      oninput="WZ.html=this.value;WZ.htmlDirty=true">${esc(WZ.html)}</textarea>
    <div class="snote" id="wzMsg">页面保存到 web/index.html，创建后可直接打开。</div>
  `;
}

function wzRegenHtml(){
  if(!WZ) return;
  WZ.html = wzHtmlTemplate();
  WZ.htmlDirty = false;
  wzRender();
}

function wzManifest(){
  const m = {
    id: WZ.id, name: WZ.name, version: '1.0.0',
    entry: 'main', permissions: WZ.perms,
  };
  if(WZ.web) m.web = 'web/index.html';
  if(WZ.desc) m.description = WZ.desc;
  m.color = WZ.color;
  if(WZ.card) m.desktop = {card: '/card'};
  return m;
}

function wzRenderConfirm(){
  const files = ['manifest.json', 'main.py'].concat(WZ.web ? ['web/index.html'] : []);
  $('#wzBody').innerHTML = `
    <div class="wzsum">
      <div><span>id</span><b>${esc(WZ.id)}</b></div>
      <div><span>名称</span><b>${esc(WZ.name)}</b></div>
      <div><span>说明</span><b>${esc(WZ.desc || '（无）')}</b></div>
      <div><span>权限</span><b>${WZ.perms.length ? esc(WZ.perms.join(', ')) : '（无）'}</b></div>
      <div><span>桌面卡片</span><b>${WZ.card ? '有' : '无'}</b></div>
      <div><span>文件</span><b>${esc(files.join(' / '))}</b></div>
    </div>
    <div class="flabel">manifest.json 预览</div>
    <div class="wzpreview">${esc(JSON.stringify(wzManifest(), null, 2))}</div>
    <div class="snote" id="wzMsg">创建后立即加载；运行出错会显示在扩展页和管理页。</div>
  `;
}

function wzNext(btn){
  wzRead();
  const key = wzSteps()[WZ.step - 1];
  if(key === 'basic'){
    if(!/^[a-z0-9][a-z0-9-]{0,62}$/.test(WZ.id))
      return wzErr('id 只能用小写字母、数字、连字符，须以字母或数字开头');
    if(!WZ.name) return wzErr('名称不能为空');
    if(WZ.name.length > 40) return wzErr('名称最长 40 个字符');
    if(WZ.desc.length > 200) return wzErr('说明最长 200 个字符');
    if((DATA.exts || []).some(e => e.id === WZ.id))
      return wzErr(`已经有扩展 ${WZ.id} 了`);
  }
  if(key === 'main'){
    if(!WZ.main.trim()) return wzErr('main.py 不能为空');
    if(!/def\s+setup\s*\(/.test(WZ.main))
      return wzErr('main.py 必须定义顶层函数 setup(ctx)');
  }
  if(key === 'html' && !WZ.html.trim()) return wzErr('index.html 不能为空');
  WZ.step += 1;
  wzRender();
}

function wzPrev(){
  wzRead();
  if(WZ.step > 1) WZ.step -= 1;
  wzRender();
}

async function wzCreate(btn){
  wzRead();
  btn && (btn.disabled = true);
  const msg = $('#wzMsg');
  if(msg) msg.textContent = '创建中…';
  try{
    const d = await post('/api/exts/create', {
      id: WZ.id,
      name: WZ.name,
      description: WZ.desc,
      color: WZ.color,
      permissions: WZ.perms,
      main: WZ.main,
      html: WZ.web ? WZ.html : null,
      web: WZ.web,
      card: WZ.card,
    });
    if(!d.ok){ if(msg) msg.textContent = d.error || '创建失败'; return; }
    DATA = {...DATA, ...d};
    render();
    closeWizard();
    toast(d.message || '已创建');
    if($('#manage').classList.contains('on')) await manageLoad();
  }catch(e){
    if(msg) msg.textContent = '创建失败：' + e.message;
  }finally{
    btn && (btn.disabled = false);
  }
}

// ---------------------------------------------------------------- 扩展仓库

let RP = {state: null, refreshing: false};

async function openRepo(){
  $('#repo').classList.add('on');
  RP.state = null;
  $('#repoBody').innerHTML = '<div class="snote">读取仓库配置…</div>';
  try{
    RP.state = await api('/api/repo');
    if(!RP.state || !RP.state.ok || !RP.state.config){
      throw new Error((RP.state && RP.state.error) || '仓库状态不完整，请重试');
    }
    repoRender();
    const age = Math.floor(Date.now() / 1000) - (RP.state.cache.at || 0);
    if(!RP.state.cache.ready || age > 60) repoRefresh(null, true);
  }catch(e){
    $('#repoBody').innerHTML =
      `<div class="snote">读取失败：${esc(e.message)}</div>`;
  }
}

function closeRepo(){ $('#repo').classList.remove('on'); }

function repoSourceValue(st){
  const cfg = st.config || {};
  if(cfg.source === 'mirror'){
    return (st.mirrors || []).includes(cfg.mirror) ? cfg.mirror : 'custom';
  }
  return cfg.source || 'auto';
}

function repoSourceOptions(st, current){
  return (st.sources || []).map(x =>
    `<option value="${esc(x.value)}"${x.value === current ? ' selected' : ''}>${esc(x.name)}</option>`
  ).join('');
}

function repoRender(){
  if(!RP.state) return;
  if(!RP.state.config){
    $('#repoBody').innerHTML =
      '<div class="snote">仓库状态不完整，请重试。</div>';
    return;
  }
  const st = RP.state;
  const cfg = st.config;
  const idx = st.cache.index;
  const when = st.cache.at
    ? new Date(st.cache.at * 1000).toLocaleString()
    : '';
  const installed = {};
  (DATA.exts || []).forEach(e => { installed[e.id] = e; });
  const sourceValue = repoSourceValue(st);
  const srcHost = st.cache.source
    ? st.cache.source.replace(/^https?:\/\//, '').split('/')[0]
    : '';

  let html = `
    <div class="flabel">仓库地址</div>
    <input class="field" id="rpUrl" spellcheck="false" autocapitalize="off"
      value="${esc(cfg.url)}" placeholder="https://github.com/user/repo">
    <div class="flabel">更新线路</div>
    <select class="field" id="rpSource">${repoSourceOptions(st, sourceValue)}</select>
    <div class="rp2">
      <div>
        <div class="flabel">分支</div>
        <input class="field" id="rpBranch" spellcheck="false" autocapitalize="off"
          value="${esc(cfg.branch)}" placeholder="main">
      </div>
      <div>
        <div class="flabel">自定义镜像</div>
        <input class="field" id="rpMirror" spellcheck="false" autocapitalize="off"
          value="${esc(cfg.mirror)}" placeholder="选择「自定义镜像」时填写">
      </div>
    </div>
    <div class="snote">
      自动：直连 GitHub → jsDelivr → 内置镜像；自定义镜像需在左侧选择「自定义镜像」。镜像可能有缓存延迟。
    </div>
    <div class="sacts" style="margin:12px 0 10px">
      <button onclick="repoSave(this)">保存并刷新</button>
      <button class="ghost" onclick="repoRefresh(this)">刷新清单</button>
    </div>
    <div class="snote" id="rpMsg">
      ${st.cache.ready
        ? `更新于 ${esc(when)} · ${idx.extensions.length} 个扩展${srcHost ? ' · ' + esc(srcHost) : ''}`
        : '暂无清单，正在获取…'}
    </div>
    <div class="rpwarn" style="margin-top:12px">
      扩展会以当前 App 权限在本机执行 Python 代码，请只获取可信仓库。
    </div>
  `;

  if(idx && idx.extensions){
    html += `
      <div class="sh" style="padding:14px 0 0">
        <span>${esc(idx.name || '可用扩展')}</span>
        <em>${idx.extensions.length} 个</em>
      </div>`;
    if(!idx.extensions.length){
      html += '<div class="snote">仓库清单为空。</div>';
    }
    const installedPkgs = {};
    (DATA.pkgInstalled || []).forEach(p => { installedPkgs[normPkg(p.name)] = true; });
    const baselinePkgs = {requests: true, pillow: true};
    html += idx.extensions.map(e => {
      const cur = installed[e.id];
      const same = cur && cur.version === e.version;
      const label = cur ? (same ? '重新获取' : '更新') : '获取';
      const now = cur ? ` · 已装 v${esc(cur.version)}` : '';
      const deps = e.deps || [];
      const need = deps.filter(d => {
        const n = normPkg(d);
        return !baselinePkgs[n] && !installedPkgs[n];
      });
      const depLine = deps.length
        ? `<p class="rpdeps">依赖：${deps.map(d => esc(d)).join('、')}${
            need.length ? ' <em class="miss">缺 ' + need.map(d => esc(d)).join('、') + '</em>' : ' <em class="ok">已就绪</em>'
          }</p>`
        : '';
      const block = need.length
        ? `<button class="ghost" onclick="toast('请先到 设置 → 运行时包 安装：' + ${jsq(need.join('、'))}, 4000)">缺依赖</button>`
        : `<button class="${same ? 'ghost' : 'primary'}"
            onclick="confirmAct(this,'确认获取',() => repoInstall('${esc(e.id)}', this))">${label}</button>`;
      return `
        <div class="rprow">
          <div class="rpmeta">
            <b>${esc(e.name)}</b>
            <span>${esc(e.id)} · v${esc(e.version)}${now}</span>
            <p>${esc(e.description || '（没有说明）')}</p>
            ${depLine}
          </div>
          ${block}
        </div>`;
    }).join('');
  }
  $('#repoBody').innerHTML = html;
}

async function repoSave(btn){
  const url = $('#rpUrl').value.trim();
  const branch = $('#rpBranch').value.trim();
  const selected = $('#rpSource').value;
  let source = selected;
  let mirror = '';
  if(selected === 'custom' || selected === 'mirror'){
    source = 'mirror';
    mirror = $('#rpMirror').value.trim();
    if(!mirror){ toast('请填写自定义镜像地址', 3000); return; }
  }else if(selected.startsWith('https://')){
    source = selected;
  }
  btn.disabled = true;
  const msg = $('#rpMsg');
  if(msg) msg.textContent = '保存中…';
  try{
    RP.state = await post('/api/repo/config', {url, branch, source, mirror});
    if(!RP.state || !RP.state.ok || !RP.state.config){
      throw new Error((RP.state && RP.state.error) || '保存失败');
    }
    repoRender();
    toast('仓库配置已保存', 1800);
    await repoRefresh();
  }catch(e){
    if($('#rpMsg')) $('#rpMsg').textContent = '保存失败：' + e.message;
    toast('保存失败：' + e.message, 3600);
  }finally{
    btn.disabled = false;
  }
}

async function repoRefresh(btn, quiet){
  if(RP.refreshing) return;
  RP.refreshing = true;
  if(btn) btn.disabled = true;
  const msg = $('#rpMsg');
  if(msg) msg.textContent = '正在获取清单…';
  try{
    const d = await post('/api/repo/refresh', {});
    if(!d || !d.ok || !d.config || !d.index){
      throw new Error((d && d.error) || '清单响应不完整，请重试');
    }
    if(RP.state && RP.state.config){
      RP.state = {
        ...RP.state,
        config: d.config,
        cache: {ready: true, at: d.at, source: d.source || '', index: d.index},
      };
    }else{
      RP.state = await api('/api/repo');
    }
    repoRender();
    if(!quiet) toast(`清单已更新 · ${d.index.extensions.length} 个扩展`, 2400);
  }catch(e){
    if($('#rpMsg')) $('#rpMsg').textContent = '刷新失败：' + e.message;
    if(!quiet) toast('刷新失败：' + e.message, 4200);
  }finally{
    RP.refreshing = false;
    if(btn) btn.disabled = false;
  }
}

async function repoInstall(id, btn){
  const idx = RP.state && RP.state.cache.index;
  const e = idx ? idx.extensions.find(x => x.id === id) : null;
  const old = btn.dataset.old || btn.textContent;
  const oldCls = btn.dataset.cls || btn.className;
  btn.disabled = true;
  btn.textContent = '获取中…';
  try{
    const d = await post('/api/repo/install', {id});
    if(!d || !d.ok){
      throw new Error((d && d.error) || '获取失败');
    }
    DATA = {...DATA, ...d};
    render();
    toast(d.message || `已获取 ${id}`, 3000);
    if($('#manage').classList.contains('on')) await manageLoad();
    repoRender();
  }catch(err){
    btn.disabled = false;
    btn.textContent = old;
    btn.className = oldCls;
    toast('获取失败：' + err.message, 4500);
  }
}

// ---------------------------------------------------------------- 编辑器

let ED = {id: null, path: null, files: []};

function openEditor(id){
  closeManage();
  ED = {id, path: null, files: []};
  $('#edTitle').textContent = `${id} · 编辑`;
  $('#edText').value = '';
  $('#edMsg').textContent = '加载中…';
  $('#editor').classList.add('on');
  editorLoad(id);
}
function closeEditor(){ $('#editor').classList.remove('on'); }

function entryFile(e){
  const entry = (e && e.entry) || 'main';
  return entry.endsWith('.py') ? entry : entry.replaceAll('.', '/') + '.py';
}

async function editorLoad(id, path){
  if(path) ED.path = path;
  if(!ED.path){
    const e = (DATA.exts || []).find(x => x.id === id);
    ED.path = entryFile(e);
  }
  try{
    const d = await api(`/api/exts/${id}/file?path=${encodeURIComponent(ED.path)}`);
    ED.files = d.files || [ED.path, 'manifest.json'];
    ED.path = d.path;
    $('#edText').value = d.text;
    $('#edMsg').textContent = `${d.path} · ${fmt(d.bytes)}`;
    renderEdTabs();
    const b = await api(`/api/exts/${id}/backups`);
    renderBackups(b);
  }catch(e){ $('#edMsg').textContent = '读取失败：' + e.message; }
}

function renderEdTabs(){
  $('#edTabs').innerHTML = ED.files.map(p => `
    <button class="${p === ED.path ? 'on' : ''}"
      onclick="editorLoad('${esc(ED.id)}','${esc(p)}')">${esc(p)}</button>`).join('');
}

function renderBackups(d){
  const list = d.backups || [];
  $('#edBackups').innerHTML = list.length
    ? list.slice(0, 6).map(b => `<button class="ghost"
        onclick="rollback('${esc(ED.id)}','${esc(b.id)}',this)">${esc(b.id)}</button>`).join('')
    : '<span>（还没有备份；每次保存会自动留一份）</span>';
}

async function edSave(btn){
  btn && (btn.disabled = true);
  $('#edMsg').textContent = '保存中…';
  try{
    const d = await post(`/api/exts/${ED.id}/file`, {
      path: ED.path, text: $('#edText').value,
    });
    if(!d.ok){ $('#edMsg').textContent = d.error || '保存失败'; return; }
    await load();
    const e = (DATA.exts || []).find(x => x.id === ED.id);
    $('#edMsg').textContent = e && e.state !== 'running'
      ? `已保存 · ${STATE_TXT[e.state] || e.state}：${e.error || ''}`
      : `已保存 · 已重载 ${e && e.loadMs ? e.loadMs + 'ms' : ''}`;
    toast(e && e.state === 'running' ? '已保存并重载' : '已保存，但扩展没有跑起来',
      e && e.state === 'running' ? 1900 : 3600);
    await editorLoad(ED.id, ED.path);
  }catch(e){ $('#edMsg').textContent = '保存失败：' + e.message; }
  finally{ btn && (btn.disabled = false); }
}

async function rollback(id, stamp, btn){
  confirmAct(btn, '确认回滚', async () => {
    try{
      const d = await post(`/api/exts/${id}/restore`, {stamp});
      if(!d.ok){ toast(d.error || '回滚失败', 3200); return; }
      DATA = {...DATA, ...d};
      render();
      toast(d.message || '已回滚');
      await editorLoad(id, ED.path);
    }catch(e){ toast('回滚失败：' + e.message, 3200); }
  });
}

// ---------------------------------------------------------------- 备份

async function makeBackup(btn){
  btn && (btn.disabled = true);
  try{
    const d = await post('/api/backup');
    if(!d.ok){ toast(d.error || '备份失败', 3200); return; }
    $('#bkOut').innerHTML = `已生成 ${esc(d.path)}<br>${fmt(d.bytes)} · ${d.files} 个文件`;
    toast(`备份已生成（${d.exts.length} 个扩展）`, 2600);
  }catch(e){ toast('备份失败：' + e.message, 3200); }
  finally{ btn && (btn.disabled = false); }
}

function pickRestore(){
  if(window.Shell && window.Shell.pickBackup){
    window.Shell.pickBackup();
    toast('选择备份 zip…');
    return;
  }
  const input = $('#bkFile');
  if(input) input.click();
  else toast('当前环境不支持文件选择');
}

async function restoreFile(input){
  const f = input.files && input.files[0];
  if(!f) return;
  const buf = await f.arrayBuffer();
  try{
    const d = await api('/api/restore', {
      method: 'POST',
      headers: {'Content-Type': 'application/zip', 'X-Filename': f.name},
      body: buf,
    });
    await handleRestore(d);
  }catch(e){ toast('恢复失败：' + e.message, 3600); }
  finally{ input.value = ''; }
}

async function handleRestore(d){
  if(!d || !d.ok){
    toast('恢复失败：' + ((d && d.error) || '未知原因'), 3600);
    return;
  }
  toast(d.message || '已恢复备份', 2600);
  await load();
  await manageLoad();
}

window.__restoreResult = handleRestore;

// ---------------------------------------------------------------- 存储

/** 破坏性操作要点两下：第一次只把按钮文字换成确认语，3.5 秒内再点才执行。 */
function confirmAct(btn, label, fn){
  if(btn.dataset.armed === '1'){
    btn.dataset.armed = '';
    btn.disabled = true;
    fn();
    return;
  }
  btn.dataset.armed = '1';
  btn.dataset.old = btn.textContent;
  btn.dataset.cls = btn.className;
  btn.textContent = label;
  btn.className = 'danger';
  clearTimeout(btn._t);
  btn._t = setTimeout(() => {
    if(btn.dataset.armed !== '1') return;
    btn.dataset.armed = '';
    btn.textContent = btn.dataset.old;
    btn.className = btn.dataset.cls;
  }, 3500);
}

function crow(title, bytes, note, code){
  return `<div class="srow">
    <div class="shd"><b>${title}</b><span>${fmt(bytes)}</span></div>
    <div class="smeta">${esc(note)}</div>
    <div class="sacts"><button class="ghost"
      onclick="confirmAct(this,'确认清理',() => ${code})">清理</button></div>
  </div>`;
}

function nrow(title, bytes, note){
  return `<div class="srow">
    <div class="shd"><b>${title}</b><span>${fmt(bytes)}</span></div>
    <div class="smeta">${note}</div>
  </div>`;
}

function renderStore(d, sel){
  const exts = d.exts || [];
  const parts = d.parts || {};
  const max = Math.max(1, ...exts.map(e => e.total));
  const cacheAll = exts.reduce((a, e) => a + e.cache, 0);
  const orphanBytes = (d.orphans || []).reduce((a, o) => a + o.bytes, 0);
  const rt = d.runtime || {};
  const pkgs = rt.packages || [];
  const pkgLines = pkgs.map(p =>
    `${esc(p.name)} ${esc(p.version)} · ${fmt(p.bytes)}`).join('<br>');
  const pkgDetail = pkgs.length
    ? `<details style="margin-top:6px"><summary style="cursor:pointer">${pkgs.length} 个包 · 按占用排序</summary>
       <div style="margin-top:6px">${pkgLines}</div></details>`
    : '';

  const rows = exts.length ? exts.map(e => {
    const line = [`代码 ${fmt(e.code)}`];
    if(e.data) line.push(`数据 ${fmt(e.data)}`);
    if(e.log) line.push(`日志 ${fmt(e.log)}`);

    const inner = [];
    if(e.kv) inner.push(`kv ${fmt(e.kv)}`);
    if(e.db) inner.push(`db ${fmt(e.db)}`);
    if(e.files) inner.push(`files ${fmt(e.files)}`);
    if(e.cache) inner.push(`cache ${fmt(e.cache)}`);

    return `<div class="srow">
      <div class="shd"><b>${esc(e.name)}</b><span>${fmt(e.total)}</span></div>
      <div class="smeta">${line.join(' · ')}</div>
      ${inner.length ? `<div class="smeta">其中 ${inner.join(' · ')}</div>` : ''}
      <div class="sbar"><i style="width:${Math.max(2, Math.round(e.total / max * 100))}%"></i></div>
      <div class="sacts">
        <button onclick="confirmAct(this,'确认清理',() => act('${e.id}','cache',this))"
          ${e.cache ? '' : 'disabled'}>清缓存</button>
        <button class="danger"
          onclick="confirmAct(this,'确认清空',() => act('${e.id}','data',this))"
          ${e.data ? '' : 'disabled'}>清数据</button>
        <button class="ghost"
          onclick="confirmAct(this,'确认删除',() => delExt('${e.id}'))">删除</button>
      </div>
    </div>`;
  }).join('') : '<div class="snote">还没有扩展。</div>';

  const clean = [];
  if(parts.pkgCache) clean.push(crow('运行时下载缓存', parts.pkgCache,
    'pip 下载的 wheel、staging 与安装日志；可重新下载，不影响已安装的包',
    "wipe('pkgCache', this)"));
  if(parts.appCache) clean.push(crow('应用缓存', parts.appCache,
    'App cacheDir 中的系统 / 运行时可再生缓存', "wipe('appCache', this)"));
  if(cacheAll) clean.push(crow('扩展缓存', cacheAll, '各扩展 cache/ 中的可再生文件', "wipe('caches', this)"));
  if(d.webview && d.webview.bytes) clean.push(crow('WebView 缓存', d.webview.bytes,
    (d.webview.over200MB ? '超过 200 MB，建议清理 · ' : '') +
    '位于 app_webview，属于系统缓存 · HTTP / Code Cache / DOM Storage / IndexedDB / Cookie',
    "clearWebview(this)"));
  if(d.tmp && d.tmp.bytes) clean.push(crow('临时文件', d.tmp.bytes, '导入 zip 的解压残留，启动时自动清理', "wipe('tmp', this)"));
  if(d.backup && d.backup.count) clean.push(crow('安装备份', d.backup.bytes,
    `${d.backup.count} 个文件 · 每个扩展保留最近 10 次`, "wipe('backups', this)"));
  if(d.orphans && d.orphans.length) clean.push(crow('残留数据', orphanBytes,
    `${d.orphans.map(o => o.id).join('、')} 没有对应的扩展代码`, "wipe('orphans', this)"));
  if(parts.logs) clean.push(crow('日志', parts.logs, '每个文件上限 256 KB，超出自动砍半', "wipe('logs', this)"));

  const keep = [];
  if(parts.pkgSite){
    keep.push(nrow('运行时包', parts.pkgSite,
      `filesDir/pkg/site（含 site.prev）；删除包才会释放${pkgDetail}`));
  }
  if(parts.chaquopy){
    keep.push(nrow('Python 运行时', parts.chaquopy,
      'filesDir/chaquopy 下的 stdlib / 字节码 / AssetFinder，不在 APK 统计内'));
  }
  const dataKeep = (parts.data || 0) + (parts.store || 0) + (parts.filesOther || 0);
  if(dataKeep){
    keep.push(nrow('扩展数据', dataKeep,
      '各扩展 kv / db / files，以及 filesDir 根下的配置与杂项'));
  }
  const systemKeep = (parts.system || 0) + (parts.externalOther || 0);
  if(systemKeep){
    keep.push(nrow('系统 / 其它', systemKeep,
      'databases、shared_prefs、no_backup、code_cache 与外部 files 等'));
  }

  const p = d.paths || {};
  const paths = [
    ['代码', p.plugins], ['数据', p.extdata], ['日志', p.logs], ['临时', p.tmp], ['备份', p.backups],
    ['运行时包', p.pkg], ['App 缓存', p.cache], ['Python', p.python], ['外部', p.external],
  ].filter(x => x[1]).map(([k, v]) => `${k}  ${esc(v)}`).join('<br>');

  const disk = d.disk && d.disk.free ? `可用 ${fmt(d.disk.free)} / 共 ${fmt(d.disk.total)}` : '';
  const cleanBytes = (d.clean || {}).bytes || 0;
  const keepBytes = (d.keep || {}).bytes || 0;

  $(sel || '#manageBody').innerHTML = `
    <div class="stot"><b>${fmt(d.total)}</b><span>可清理 ${fmt(cleanBytes)} · 不可清理 ${fmt(keepBytes)}<br>${disk}</span></div>
    <div class="sparts">
      <span>代码 ${fmt(parts.code)}</span>
      <span>数据 ${fmt(parts.data)}</span>
      <span>运行时包 ${fmt(parts.pkgSite)}</span>
      <span>运行时缓存 ${fmt(parts.pkgCache)}</span>
      <span>Python ${fmt(parts.chaquopy)}</span>
      <span>应用缓存 ${fmt(parts.appCache)}</span>
      <span>日志 ${fmt(parts.logs)}</span>
      <span>备份 ${fmt(parts.backup)}</span>
      <span>临时 ${fmt(parts.tmp)}</span>
      <span>共享 ${fmt(parts.store)}</span>
      <span>WebView ${fmt(parts.webview)}</span>
      <span>其它 ${fmt((parts.filesOther || 0) + (parts.pkgMeta || 0) + (parts.system || 0) + (parts.externalOther || 0))}</span>
    </div>
    <div class="sh"><span>扩展</span><em>危险操作需二次确认</em></div>
    ${rows}
    <div class="sh"><span>可清理</span><em>${clean.length ? '' : '暂无'}</em></div>
    ${clean.join('')}
    <div class="sh"><span>不可清理</span><em>删除包 / 扩展或清数据才会释放</em></div>
    ${keep.length ? keep.join('') : '<div class="snote">暂无。</div>'}
    <div class="sh"><span>位置</span></div>
    <div class="snote"><code>${paths}</code></div>
    <div class="snote">清数据会删除 kv.json、data.sqlite3、files/ 与 cache/，保留代码；
      清缓存只删 cache/；删除扩展默认保留数据，可在「残留数据」中彻底清除。
      运行时包的 site/ 不在清理范围，卸载对应包后才会释放。</div>
  `;
}

async function act(id, what, btn){
  try{
    const d = await post(`/api/exts/${id}/${what === 'cache' ? 'clear-cache' : 'clear-data'}`);
    if(!d.ok){ toast(d.error || '清理失败', 3200); return; }
    toast(what === 'data'
      ? `已清空数据，释放 ${fmt(d.freed)} · 扩展已停止`
      : `已清缓存，释放 ${fmt(d.freed)}`, 2600);
    await refreshStorage();
    await load();
  }catch(e){ toast('清理失败：' + e.message, 3200); }
  finally{ btn && (btn.disabled = false); }
}

async function wipe(what, btn){
  btn && (btn.disabled = true);
  try{
    const d = await post('/api/storage/clear', {what});
    if(!d.ok){ toast(d.error || '清理失败', 3200); return; }
    toast(`已清理${d.what || ''}，释放 ${fmt(d.freed)}`, 2400);
    await refreshStorage();
    await load();
  }catch(e){ toast('清理失败：' + e.message, 3200); }
  finally{ btn && (btn.disabled = false); }
}

async function delExt(id){
  try{
    const d = await api(`/api/exts/${id}?keepData=1`, {method: 'DELETE'});
    if(!d.ok){ toast(d.error || '删除失败', 3200); return; }
    toast(`已删除 ${id}，数据保留在「残留数据」中`, 3200);
    await refreshStorage();
    await load();
  }catch(e){ toast('删除失败：' + e.message, 3200); }
}

// ---------------------------------------------------------------- 拓扑

/** 通信拓扑在设置里作为二级页加载。 */
async function mgTopoLoad(){
  const el = $('#manageBody');
  el.innerHTML = '<div class="snote">读取中…</div>';
  try{
    const d = await api('/api/topology');
    if(MSUB !== 'topo') return;
    renderTopo(d, '#manageBody');
  }catch(e){
    if(MSUB === 'topo') el.innerHTML = `<div class="snote">读取失败：${esc(e.message)}</div>`;
  }
}

function renderTopo(d, sel){
  const svc = d.services || [];
  const subs = d.subscriptions || [];
  const st = d.store || {};
  const b = d.bus || {};
  const owners = st.owners || [];
  const subCount = subs.reduce((a, x) => a + (x.count || 0), 0);

  const svcRows = svc.length ? svc.map(x => `
    <div class="srow">
      <div class="shd"><b>${esc(x.name)}</b><span>${esc(x.owner)}</span></div>
      <div class="smeta">调用 ${x.calls || 0} 次${x.errors ? ` · ${x.errors} 次失败` : ''}</div>
      <div class="sparts">${(x.methods || []).map(m => `<span>${esc(m)}</span>`).join('') || '<span>可调用</span>'}</div>
    </div>`).join('') : '<div class="snote">暂无服务。</div>';

  const subRows = subs.length ? subs.map(x => `
    <div class="srow">
      <div class="shd"><b>${esc(x.pattern)}</b><span>${x.count} 个订阅者</span></div>
      <div class="smeta">${esc((x.subs || []).join('、'))}</div>
    </div>`).join('') : '<div class="snote">暂无订阅。</div>';

  const storeRows = owners.length ? owners.map(x => `
    <div class="srow">
      <div class="shd"><b>${esc(x.owner)}</b><span>${x.keys} 个 · ${fmt(x.bytes)}</span></div>
    </div>`).join('') : '<div class="snote">暂无共享数据。</div>';

  $(sel || '#manageBody').innerHTML = `
    <div class="stot"><b>${svc.length}</b><span>个服务 · ${subCount} 条订阅</span></div>
    <div class="sparts">
      <span>发布 ${b.published || 0}</span>
      <span>投递 ${b.delivered || 0}</span>
      <span>丢弃 ${b.dropped || 0}</span>
      <span>失败 ${b.failed || 0}</span>
      <span>排队 ${b.queued || 0}</span>
    </div>
    <div class="sh"><span>服务</span><em>谁提供，谁能调</em></div>
    ${svcRows}
    <div class="sh"><span>订阅</span><em>topic → 订阅者</em></div>
    ${subRows}
    <div class="sh"><span>共享存储</span><em>${st.keys || 0} 个键 · ${fmt(st.bytes)}</em></div>
    ${storeRows}
    <div class="snote">服务为同步调用，订阅为异步通知；共享存储持久化。
      删除扩展会撤销其服务与订阅，共享键在清数据时删除。</div>
  `;
}

// ---------------------------------------------------------------- 启动

load();
// 宿主切回桌面时会调这个（多 WebView 时页面不会重新挂载）
window.__onShow = () => { load(); };

// 系统返回键：由宿主先问桌面。按最上层优先逐层回退，返回 true 表示
// 已消费；返回 false 表示桌面没有可退的层，宿主再决定退出 APP。
window.__deskBack = () => {
  const $ = s => document.querySelector(s);
  const on = id => { const el = document.getElementById(id); return !!el && el.classList.contains('on'); };
  // 模态层：从后往前（后开的盖在上面）
  if(on('wizard')){ closeWizard(); return true; }
  if(on('repo')){ closeRepo(); return true; }
  if(on('editor')){ closeEditor(); return true; }
  if(on('menu')){ closeMenu(); return true; }
  if(on('log')){ closeLog(); return true; }
  if(on('manage')){
    if(MSUB){ mgBack(); return true; }   // 二级页 → 设置根
    closeManage(); return true;          // 设置根 → 关设置
  }
  if(EDITING){ toggleEdit(false); return true; }  // 编辑态 → 完成
  return false;
};
addEventListener('pageshow', e => { if(e.persisted) load(); });
document.addEventListener('visibilitychange', () => { if(!document.hidden) load(); });

// ---- 一个栈：桌面 DOM 层镜像进 Shell.nav ----
// 当前打开的是哪一层，就压到哪一层；“下一级”只给确实能左滑进入的层声明，没有就不注册。
(function(){
  const nav = window.Shell && window.Shell.nav; if(!nav || !nav.IS_DESK) return;
  const on = id => $('#' + id).classList.contains('on');
  const SETTLE = 30;                 // 等 DOM 状态真正翻转后再采样
  function chainNow(){
    const c = [
      {id:'desk.home', next: on('menu')||on('log')||on('editor')||on('repo')||on('wizard')||on('manage') ? null : {id:'desk.settings', onOpen:()=>openManage()}}
    ];
    if(on('menu'))    c.push({id:'desk.menu',    next:null, onBack:()=>{closeMenu(); return true;}});
    else if(on('log'))    c.push({id:'desk.log',  next:null, onBack:()=>{closeLog(); return true;}});
    else if(on('editor')) c.push({id:'desk.editor',next:null, onBack:()=>{closeEditor(); return true;}});
    else if(on('repo'))   c.push({id:'desk.repo', next:null, onBack:()=>{closeRepo(); return true;}});
    else if(on('wizard')) c.push({id:'desk.wizard',next:null, onBack:()=>{closeWizard(); return true;}});
    else if(on('manage')){
      c.push({id:'desk.settings', next: MSUB ? null : {id:'desk.topo', onOpen:()=>mgGo('topo')},
              onBack:()=>{closeManage(); return true;}});
      if(MSUB) c.push({id:'desk.'+MSUB, next:null, onBack:()=>{mgBack(); return true;}});
    }
    return c;
  }
  window.__syncNav = () => setTimeout(() => nav.resync(chainNow()), SETTLE);
  nav.resync(chainNow());
  const deskBack = window.__deskBack;
  window.__deskBack = function(){
    const r = deskBack ? deskBack() : false;
    window.__syncNav();
    return r;
  };
})();

// 卡片自己会变（计数器涨了），但桌面不知道，隔一会儿问一次
let CARD_REFRESH_TIMER = null;
function applyCardRefresh(seconds){
  const sec = Math.max(5, Number(seconds) || 15);
  if(CARD_REFRESH_TIMER) clearInterval(CARD_REFRESH_TIMER);
  CARD_REFRESH_TIMER = setInterval(refreshCards, sec * 1000);
}
applyCardRefresh((DATA.settings || {}).cardRefresh || 15);
window.__applyKernelSettings = function(s){
  if(s && s.cardRefresh) applyCardRefresh(s.cardRefresh);
};
