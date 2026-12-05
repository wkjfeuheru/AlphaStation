(function () {
  const view = document.getElementById('view');
  const crumbs = document.getElementById('breadcrumbs');
  const rail = document.getElementById('rail');
  const backdrop = document.getElementById('rail-backdrop');

  let activeUnmount = null;

  const ROUTES = {
    workspaces: { page: 'workspaces', nav: 'workspaces', title: '工作区', crumb: function () { return ['工作区']; } },
    workspace: { page: 'workspace', nav: 'workspaces', title: '工作区', crumb: function (id) {
      const ws = DB.workspaces.find(function (w) { return w.id === id; });
      return ['工作区', ws ? ws.name : id];
    } },
    plans: { page: 'plans', nav: 'plans', title: '任务中心', crumb: function () { return ['任务中心']; } },
    plan: { page: 'plan', nav: 'plans', title: '任务详情', crumb: function (id) {
      const plan = DB.getPlan(id);
      return ['任务中心', plan ? plan.name + ' · ' + plan.title : id];
    } },
    drafts: { page: 'drafts', nav: 'drafts', title: '草稿中心', crumb: function () { return ['草稿中心']; } },
    draft: { page: 'draft', nav: 'drafts', title: '草稿审阅（只读）', crumb: function (id) {
      return ['草稿中心', id && id !== 'main' ? id : DB.report.name + ' · 2025 年三季报点评'];
    } },
    approvals: { page: 'approvals', nav: 'approvals', title: '审批中心', crumb: function () { return ['任务中心', '审批中心']; } },
    settings: { page: 'settings', nav: 'settings', title: '设置', crumb: function () {
      const raw = location.hash || '';
      const qi = raw.indexOf('?');
      const tab = new URLSearchParams(qi >= 0 ? raw.slice(qi + 1) : '').get('tab');
      return tab === 'gateway' ? ['设置', '数据网关'] : ['设置'];
    } },
    extensions: { page: 'extensions', nav: 'extensions', title: '技能中心', crumb: function () { return ['技能中心']; } },
    factors: { page: 'factors', nav: 'factors', title: '因子实验室', crumb: function () { return ['任务中心', '因子实验室']; } },
    backtests: { page: 'backtests', nav: 'backtests', title: '回测控制台', crumb: function () { return ['任务中心', '回测控制台']; } }
  };

  /* 旧路由兼容映射：runs/report 体系已迁移到 plans/drafts */
  const LEGACY_ROUTES = { runs: 'plans', run: 'plan', report: 'draft' };

  function parseHash() {
    const raw = (location.hash || '').replace(/^#/, '') || '/workspaces';
    const qi = raw.indexOf('?');
    const path = qi >= 0 ? raw.slice(0, qi) : raw;
    const query = new URLSearchParams(qi >= 0 ? raw.slice(qi + 1) : '');
    const segs = path.split('/').filter(Boolean);
    let key = segs[0] || 'workspaces';
    if (key === 'plans' && segs[1]) key = 'plan';
    if (key === 'drafts' && segs[1]) key = 'draft';
    if (LEGACY_ROUTES[key]) key = LEGACY_ROUTES[key];
    try {
      return { key: key, id: segs[1] ? decodeURIComponent(segs[1]) : null, query: query };
    } catch (error) {
      if (!(error instanceof URIError)) throw error;
      return { key: 'not-found', id: null, query: query };
    }
  }

  function notFound(route) {
    return '<div class="page"><div class="empty" style="padding:80px 24px">' + UI.icon('alert') +
      '<strong>页面不存在</strong><span>没有找到 <span class="mono">' + UI.esc(route) + '</span> 对应的原型页面。</span>' +
      '<a class="btn primary" href="#/workspaces" style="margin-top:8px">回到工作区</a></div></div>';
  }

  /* 面包屑首段 → 入口链接（四入口体系） */
  const CRUMB_ROOT_HREF = {
    '工作区': '#/workspaces',
    '任务中心': '#/plans',
    '草稿中心': '#/drafts',
    '技能中心': '#/extensions'
  };

  function setChrome(routeKey, id, routeDef) {
    document.querySelectorAll('.rail-nav a[data-nav]').forEach(function (a) {
      a.classList.toggle('active', a.getAttribute('data-nav') === routeDef.nav);
    });
    const parts = routeDef.crumb(id);
    let html;
    if (parts[1]) {
      const topHref = CRUMB_ROOT_HREF[parts[0]] || '#/' + routeDef.nav;
      html = '<a href="' + topHref + '">' + UI.esc(parts[0]) + '</a><span class="sep">/</span><strong>' + UI.esc(parts[1]) + '</strong>';
    } else {
      html = '<strong>' + UI.esc(parts[0]) + '</strong>';
    }
    crumbs.innerHTML = html;
    document.title = 'AlphaStation · ' + routeDef.title;
  }

  function handleRoute() {
    if ((location.hash || '').indexOf('#/mcp') === 0 || (location.hash || '').indexOf('#/datasets') === 0) {
      const raw = (location.hash || '').replace(/^#/, '');
      const qi = raw.indexOf('?');
      const q = new URLSearchParams(qi >= 0 ? raw.slice(qi + 1) : '');
      const id = q.get('id');
      location.replace('#/settings?tab=gateway' + (id ? '&id=' + encodeURIComponent(id) : ''));
      return;
    }
    if ((location.hash || '').indexOf('#/materials') === 0) {
      const raw = (location.hash || '').replace(/^#/, '');
      const qi = raw.indexOf('?');
      const q = new URLSearchParams(qi >= 0 ? raw.slice(qi + 1) : '');
      const ws = q.get('ws') || 'ws-moutai';
      location.replace('#/workspace/' + encodeURIComponent(ws) + '?tab=files');
      return;
    }
    const route = parseHash();
    const def = ROUTES[route.key];

    if (!def) {
      if (activeUnmount) { try { activeUnmount(); } catch (e) { console.error(e); } activeUnmount = null; }
      setChrome(route.key, route.id, { nav: '', crumb: function () { return ['未找到']; }, title: '页面不存在' });
      view.innerHTML = notFound(route.key);
      return;
    }

    const page = Pages[def.page];
    if (!page) {
      view.innerHTML = '<div class="page"><div class="empty">页面脚本未加载：' + UI.esc(def.page) + '</div></div>';
      return;
    }

    const ctx = { id: route.id, query: route.query };

    if (UI.closeOverlays) UI.closeOverlays();

    if (activeUnmount) {
      try { activeUnmount(); } catch (e) { console.error(e); }
      activeUnmount = null;
    }

    try {
      view.innerHTML = page.render(ctx);
      if (page.mount) page.mount(view, ctx);
      activeUnmount = page.unmount || null;
    } catch (e) {
      console.error(e);
      view.innerHTML = '<div class="page"><div class="empty" style="padding:60px 20px">' + UI.icon('alert') +
        '<strong>页面渲染失败</strong><span>' + UI.esc(e && e.message ? e.message : String(e)) + '</span></div></div>';
    }

    setChrome(route.key, route.id, def);
    view.scrollTop = 0;
    closeRail();
  }

  window.rerender = handleRoute;

  /* ------------------------------ rail ------------------------------ */

  function openRail() {
    if (!rail) return;
    rail.classList.add('open');
    if (backdrop) backdrop.hidden = false;
  }

  function closeRail() {
    if (!rail) return;
    rail.classList.remove('open');
    if (backdrop) backdrop.hidden = true;
  }

  const railToggle = document.getElementById('rail-toggle');
  if (railToggle) railToggle.addEventListener('click', function () {
    if (rail.classList.contains('open')) closeRail(); else openRail();
  });
  if (backdrop) backdrop.addEventListener('click', closeRail);

  /* ---------------------------- overlays ---------------------------- */

  function openSearch() {
    const recent = [
      { href: '#/workspace/ws-moutai', ico: 'grid', kind: '工作区', title: '贵州茅台三季报跟踪', meta: '600519.SH · 3 个线程 · 待审批 1' },
      { href: '#/plans/plan-moutai-20261120', ico: 'play', kind: '任务', title: 'plan-moutai-20261120 · 贵州茅台', meta: 'waiting_approval · review-ready' },
      { href: '#/workspace/ws-moutai?tab=files', ico: 'file', kind: '文件', title: '贵州茅台2025三季报.pdf', meta: '工作区附件 · inputs 只读' },
      { href: '#/drafts/main', ico: 'doc', kind: '草稿', title: '贵州茅台 2025 年三季报点评 · v3', meta: 'submit_report 3/3 · 待审批 · 导出锁定' }
    ];
    UI.modal({
      title: '全局搜索',
      subtitle: '工作区 / 任务 / MCP / 文件 / 审批 / 草稿',
      wide: true,
      body: '<label class="search-input" style="width:100%">' + UI.icon('search') +
        '<input type="search" id="gs-input" placeholder="输入标的、任务 ID、工作区、MCP 或文件名…" autocomplete="off"></label>' +
        '<div class="gs-results" id="gs-results">' + renderResults('') + '</div>' +
        '<div class="tiny muted" style="margin-top:10px">快捷键 / 唤起 · Esc 关闭 · 点击结果跳转</div>',
      actions: [{ label: '关闭', cls: 'ghost' }],
      onMount: function (dialog, close) {
        const input = dialog.querySelector('#gs-input');
        const host = dialog.querySelector('#gs-results');
        input.addEventListener('input', function () {
          host.innerHTML = renderResults(input.value);
        });
        host.addEventListener('click', function (e) {
          const row = e.target.closest('[data-gs-href]');
          if (!row) return;
          const href = row.getAttribute('data-gs-href');
          close();
          if (location.hash === href) handleRoute();
          else location.hash = href;
        });
        input.addEventListener('keydown', function (e) {
          if (e.key !== 'Enter') return;
          const first = host.querySelector('[data-gs-href]');
          if (first) {
            const href = first.getAttribute('data-gs-href');
            close();
            if (location.hash === href) handleRoute();
            else location.hash = href;
          }
        });
      }
    });

    function row(ico, kind, title, meta, href) {
      return '<button type="button" class="gs-row" data-gs-href="' + UI.esc(href) + '">' +
        UI.icon(ico) + '<span class="gs-main"><span class="gs-t">' + UI.esc(title) + '</span>' +
        '<span class="gs-m">' + UI.esc(meta) + '</span></span><span class="gs-kind">' + UI.esc(kind) + '</span></button>';
    }

    function renderResults(q) {
      const term = (q || '').trim().toLowerCase();
      if (!term) {
        return '<div class="gs-group"><div class="gs-group-t">最近访问</div>' +
          recent.map(function (r) { return row(r.ico, r.kind, r.title, r.meta, r.href); }).join('') + '</div>' +
          '<div class="gs-group"><div class="gs-group-t">试试搜索</div><div class="tiny muted" style="padding:4px 10px 8px">茅台 · 宁德时代 · plan-moutai · 财务三表 · apr-001 · snapshot_only</div></div>';
      }
      const groups = [];

      const ws = DB.workspaces.filter(function (w) {
        const tks = (w.tickers || []).map(function (t) { return t.code + ' ' + t.name; }).join(' ');
        return !w.archived && (w.name + ' ' + w.goal + ' ' + tks).toLowerCase().indexOf(term) > -1;
      }).slice(0, 4);
      if (ws.length) groups.push('<div class="gs-group"><div class="gs-group-t">工作区</div>' + ws.map(function (w) {
        return row('grid', '工作区', w.name, (w.tickers || []).map(function (t) { return t.code; }).join(' · ') + ' · ' + w.goal.slice(0, 30), '#/workspace/' + w.id);
      }).join('') + '</div>');

      const plans = DB.plans.filter(function (r) {
        return (r.name + ' ' + r.ticker + ' ' + r.id + ' ' + (r.title || '')).toLowerCase().indexOf(term) > -1;
      }).slice(0, 5);
      if (plans.length) groups.push('<div class="gs-group"><div class="gs-group-t">任务中心</div>' + plans.map(function (r) {
        const st = UI.statusMap[r.status];
        return row('play', '任务', r.name + ' · ' + (r.title || ''), r.id + ' · ' + (st ? st.label : r.status), '#/plans/' + r.id);
      }).join('') + '</div>');

      const mcps = DB.connectors.filter(function (c) {
        return (c.name + ' ' + c.id + ' ' + (c.url || '')).toLowerCase().indexOf(term) > -1;
      }).slice(0, 4);
      if (mcps.length) groups.push('<div class="gs-group"><div class="gs-group-t">MCP</div>' + mcps.map(function (c) {
        return row('globe', 'MCP', c.name, c.id + ' · ' + (c.transportLabel || c.transport), '#/settings?tab=gateway&id=' + encodeURIComponent(c.id));
      }).join('') + '</div>');

      const files = [];
      (DB.files || []).forEach(function (g) {
        (g.files || []).forEach(function (f) {
          if ((f.name + ' ' + (f.note || '')).toLowerCase().indexOf(term) > -1) files.push({ group: g, file: f });
        });
      });
      if (files.length) groups.push('<div class="gs-group"><div class="gs-group-t">工作区文件</div>' + files.slice(0, 4).map(function (x) {
        return row('file', '文件', x.file.name, x.group.label + ' · ' + x.file.size, '#/workspace/ws-moutai?tab=files');
      }).join('') + '</div>');

      const aprs = DB.approvals.filter(function (a) {
        return (a.name + ' ' + a.ticker + ' ' + a.id + ' ' + a.reportTitle).toLowerCase().indexOf(term) > -1;
      }).slice(0, 4);
      if (aprs.length) groups.push('<div class="gs-group"><div class="gs-group-t">审批</div>' + aprs.map(function (a) {
        return row('checkCircle', '审批', a.name + ' · ' + a.reportTitle, a.id + ' · ' + a.status, '#/approvals?focus=' + a.id);
      }).join('') + '</div>');

      if (!groups.length) {
        return '<div class="empty" style="padding:30px 12px">' + UI.icon('search') + '<strong>没有找到结果</strong><span>尝试标的代码、任务 ID 或工作区名称。</span></div>';
      }
      return groups.join('');
    }
  }

  function openStatus(kind) {
    if (kind === 'news') {
      const ep = DB.endpoints.find(function (e) { return e.name === 'news'; });
      UI.drawer({
        title: '数据源降级 · news',
        subtitle: '同花顺 fuyao · POST 返回 405 · 本期不可用（Q-02）',
        body: '<div class="stack-16">' +
          '<div class="notice amber">' + UI.icon('alert') + '<div><strong>不暴露给模型：</strong>news 端点不会被注入任何 Agent 的工具面；所有新闻证据均已从报告中剔除。</div></div>' +
          '<div class="msec"><div class="msec-title">' + UI.icon('globe') + '端点信息</div><div class="kv-grid">' +
          '<div><div class="k">端点</div><div class="v">news</div></div>' +
          '<div><div class="k">工具数</div><div class="v">' + ep.tools + '</div></div>' +
          '<div><div class="k">错误</div><div class="v">HTTP 405 Method Not Allowed</div></div>' +
          '<div><div class="k">限流</div><div class="v">' + UI.esc(ep.limit) + '</div></div></div></div>' +
          '<div class="msec"><div class="msec-title">' + UI.icon('shield') + '影响与处理</div>' +
          '<div class="ac-expand-body" style="margin-top:9px">' +
          '<div><span class="k">envelope：</span>warnings 写入 <span class="mono">news:unavailable</span>。</div>' +
          '<div><span class="k">报告：</span>正文不得包含新闻事实；QC 产生 1 项 warn，但不会阻断审批。</div>' +
          '<div><span class="k">工作流：</span>涉及新闻证据的技能任务会在启动时禁用 news 范围。</div></div></div>' +
          '<div class="row" style="gap:7px"><a class="btn sm" href="#/settings?tab=gateway&id=fuyao">' + UI.icon('globe') + '打开数据网关</a></div></div>'
      });
      return;
    }
    location.hash = '#/settings?tab=gateway&id=fuyao';
  }

  function openNotifications() {
    const dot = document.getElementById('notif-dot');
    if (dot) dot.remove();
    UI.drawer({
      title: '通知',
      subtitle: DB.notifications.length + ' 条 · 审批、任务与数据源',
      body: '<div class="stack-8">' + DB.notifications.map(function (n) {
        return '<a class="msec" href="' + UI.esc(n.href) + '" style="display:flex;gap:10px;align-items:flex-start;text-decoration:none;color:inherit" data-notif>' +
          '<span class="tool-ico ' + (n.tone === 'warn' ? 'doc' : n.tone === 'ok' ? 'data' : 'web') + '">' + UI.icon(n.icon) + '</span>' +
          '<div style="flex:1;min-width:0"><div class="between"><span style="font-size:12px;font-weight:650">' + UI.esc(n.title) + '</span>' +
          '<span class="tiny" style="color:var(--faint)">' + UI.esc(n.time) + '</span></div>' +
          '<div class="tiny muted" style="margin-top:3px;line-height:1.55">' + UI.esc(n.desc) + '</div></div></a>';
      }).join('') + '</div>',
      footer: '<span class="tiny muted">通知保留 7 天 · 可在设置中配置 Webhook</span>',
      onMount: function (el, close) {
        el.querySelectorAll('[data-notif]').forEach(function (a) {
          a.addEventListener('click', function () { setTimeout(close, 30); });
        });
      }
    });
  }

  function openUser() {
    UI.drawer({
      title: DB.user.name,
      subtitle: '本地用户 · 开发模式',
      body: '<div class="stack-16">' +
        '<div class="between"><div class="member-cell"><span class="member-avatar" style="width:44px;height:44px;font-size:14px">ZSJ</span>' +
        '<div><div class="nm" style="font-size:14px">' + UI.esc(DB.user.name) + '</div><div class="em">' + UI.esc(DB.user.email) + '</div></div></div>' +
        '<span class="badge ok">本地会话</span></div>' +
        '<div class="kv-grid">' +
        '<div><div class="k">身份</div><div class="v">本地单用户</div></div>' +
        '<div><div class="k">认证</div><div class="v">开发期关闭（Q-15）</div></div>' +
        '<div><div class="k">审批 SLA</div><div class="v">24h（原型示意）</div></div>' +
        '<div><div class="k">角色治理</div><div class="v">P1 · 未启用</div></div>' +
        '</div>' +
        '<div class="stack-8">' +
        '<a class="btn sm" href="#/approvals" style="justify-content:flex-start">' + UI.icon('checkCircle') + '审批中心</a>' +
        '<a class="btn sm" href="#/settings" style="justify-content:flex-start">' + UI.icon('settings') + '设置</a>' +
        '<button type="button" class="btn sm" style="justify-content:flex-start" data-open-help>' + UI.icon('info') + '原型说明</button>' +
        '</div>' +
        '<div class="notice">' + UI.icon('lock') + '<div>P0 开发期不做认证与角色，原型身份固定为张思杰；成员与角色仅作只读演示。</div></div></div>',
      footer: '<span class="tiny muted">会话仅存于当前浏览器标签页</span>'
    });
  }

  function openHelp() {
    UI.modal({
      title: 'AlphaStation 交互原型说明',
      subtitle: '仅交互设计 · 数据全部为模拟 · 无服务端逻辑',
      wide: true,
      body: '<div class="stack-16">' +
        '<div class="notice">' + UI.icon('info') + '<div>本原型用于验证页面结构与交互路径，所有任务、审批、MCP 与成本数字均为演示数据，不会产生真实交易或调用。</div></div>' +
        '<div class="msec"><div class="msec-title">' + UI.icon('play') + '建议演示主线</div><div class="ac-expand-body" style="margin-top:9px">' +
        '<div><span class="k">1.</span> 工作区：查看茅台对话、任务面板与来源，点「发起研究」创建任务（Plan）。</div>' +
        '<div><span class="k">2.</span> 任务中心：左列表选任务，右侧切换计划视图、任务详情与执行轨迹；观察 Task DAG、submit_report 门禁与导出锁定。</div>' +
        '<div><span class="k">3.</span> 审批中心：通过 apr-001 后自动续跑渲染并解锁导出；驳回则回到对话修订，取消任务会同步终止审批。</div>' +
        '<div><span class="k">4.</span> 草稿中心：草稿列表与版本只读；事实、引用、门禁结果与导出在审批后解锁，修订回到对话由 Agent 重起草。</div>' +
        '<div><span class="k">5.</span> 设置 · 数据网关：查看 MCP 服务、添加 HTTP/SSE、开关与工具勾选。</div>' +
        '<div><span class="k">6.</span> 技能中心：P0 只读展示内置 report_comment；MCP 在设置 · 数据网关；定时自动化为 P1。</div>' +
        '</div></div>' +
        '<div class="msec"><div class="msec-title">' + UI.icon('key') + '交互提示</div><div class="ac-expand-body" style="margin-top:9px">' +
        '<div>· 任意引用编号、来源条目、产物可点击查看详情。</div>' +
        '<div>· 顶部搜索或按 <span class="mono">/</span> 打开全局搜索；<span class="mono">Esc</span> 关闭弹窗/抽屉。</div>' +
        '<div>· 左侧导航 P1 页面（因子实验室 / 回测控制台）为规划预览，操作会明确提示未开放。</div>' +
        '<div>· 小屏幕下左上角菜单可展开导航；布局会切为单列。</div></div></div>' +
        '<div class="notice amber">' + UI.icon('alert') + '<div><strong>口径约束：</strong>news 端点 405，取数 envelope 显式登记缺口；估值分位为 snapshot_only，不得用于回测。原型把这组约束贯穿到每个页面。</div></div>' +
        '</div>',
      actions: [{ label: '开始探索', cls: 'primary' }]
    });
  }

  /* ---------------------------- bindings ---------------------------- */

  document.addEventListener('click', function (e) {
    const search = e.target.closest('[data-open-search]');
    if (search) { e.preventDefault(); openSearch(); return; }
    const status = e.target.closest('[data-open-status]');
    if (status) { openStatus(status.getAttribute('data-open-status')); return; }
    if (e.target.closest('[data-open-notifications]')) { openNotifications(); return; }
    if (e.target.closest('[data-open-user]')) { openUser(); return; }
    if (e.target.closest('[data-open-help]')) { openHelp(); return; }
  });

  document.addEventListener('keydown', function (e) {
    const tag = (e.target.tagName || '').toLowerCase();
    const typing = tag === 'input' || tag === 'textarea' || tag === 'select' || e.target.isContentEditable;
    if (e.key === '/' && !typing) {
      e.preventDefault();
      openSearch();
    }
    if (e.key === 'Escape') closeRail();
  });

  window.addEventListener('hashchange', handleRoute);

  UI.decorateIcons(document);
  DB.refreshApprovalBadge();
  if (!location.hash) {
    history.replaceState(null, '', '#/workspaces');
  }
  handleRoute();
})();
