/* 往期案例库前端模块：通过本地服务查询 db/audit_internal.db 的 3NF 案例表。
 * 本文件由 build.py 注入工作台模板，不存在内嵌案例数据。
 * 「往期案例库」是唯一的案例展示入口（历史上的「内部案例库」已合并进来）：
 * 案例主体 → 事实 → 影响 → 定性依据（含法规库条号原文）→ 证据 → 处罚 → 溯源。 */
(function () {
  'use strict';

  var API = 'http://127.0.0.1:8765';
  var catalog = null;          // 分类树 /api/case/topics
  var view = { category: '', topic: '' };
  var lastFindingId = null;
  var $ = function (id) { return document.getElementById(id); };
  var esc = function (x) {
    return String(x == null ? '' : x).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  };

  function request(path, done, fail) {
    fetch(API + path, { headers: { Accept: 'application/json' } })
      .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(done)
      .catch(function (e) {
        var msg = String((e && e.message) || e);
        var hint = msg.indexOf('Failed to fetch') >= 0
          ? '本地服务未运行，或页面是用 file:// 直接打开的。请在 VSCode 里运行任务「启动内审工作台服务」，再从 http://127.0.0.1:8765/ 进入（不要直接双击 HTML）。'
          : '请确认服务仍在运行（python scripts/serve.py）。';
        $('fmResult').innerHTML = '<div class="cs-empty">往期案例库服务不可用：' + esc(msg) + '。' + esc(hint) + '</div>';
        if (fail) fail(e);
      });
  }

  function riskBadge(level) {
    var cls = level === '高' ? 'b-red' : (level === '中' ? 'b-amber' : 'b-green');
    return '<span class="badge ' + cls + '">' + esc(level || '—') + '</span>';
  }

  function hitCard(f) {
    var id = f.case_id || f.id;
    var tags = [riskBadge(f.risk_level)];
    if (f.fraud_risk === 1) tags.push('<span class="badge b-red">舞弊风险</span>');
    if (f.review_status) tags.push('<span class="badge b-gray">' + esc(f.review_status) + '</span>');
    var meta = tags.join('') + '<span>' + esc(f.client_name || '') + '</span>';
    if (f.engagement_type) meta += '<span>' + esc(f.engagement_type) + '</span>';
    if (f.period_from) meta += '<span>' + esc(f.period_from) + ' 至 ' + esc(f.period_to || '') + '</span>';
    var extra = '';
    if (f.evidence_count != null || f.criterion_count != null) {
      extra = '<div class="meta" style="margin-top:8px">' +
        '<span>证据 ' + (f.evidence_count || 0) + ' 项</span>' +
        '<span>定性依据 ' + (f.criterion_count || 0) + ' 条</span>' +
        (f.source_doc_no ? '<span>来源文书 ' + esc(f.source_doc_no) + '</span>' : '') + '</div>';
    }
    return '<div class="cs-hit" data-id="' + esc(id) + '">' +
      '<h3>' + esc(f.decision_no || '') + '　' + esc(f.title || '') + '</h3>' +
      '<div class="meta">' + meta + '</div>' +
      (f.fact_summary ? '<div class="desc">' + esc(f.fact_summary) + '</div>' : '') + extra +
      '</div>';
  }

  function bindHits() {
    $('fmResult').querySelectorAll('.cs-hit').forEach(function (el) {
      el.onclick = function () { openFinding(el.getAttribute('data-id')); };
    });
  }

  function renderFindings(payload, title) {
    var findings = payload.findings || payload.hits || [];
    if (!findings.length) {
      $('fmResult').innerHTML = '<div class="cs-empty">未命中往期案例，换个问题试试</div>';
      return;
    }
    var meta = '';
    if (payload.mode) {
      meta = '<div class="cs-sql">查询方式：' + esc(payload.mode) +
        '　关键词：' + esc((payload.keywords || []).join(' / ') || '—') + '</div>';
    }
    $('fmResult').innerHTML = '<div class="cs-sec">' + esc(title) + '（' + findings.length + ' 项）</div>' +
      findings.map(hitCard).join('') + meta;
    bindHits();
  }

  function renderCatalog() {
    if (!catalog) return;
    var uniqueIds = {};
    catalog.forEach(function (g) {
      g.topics.forEach(function (t) {
        (t.cases || []).forEach(function (f) { uniqueIds[f.id] = 1; });
      });
    });
    var total = Object.keys(uniqueIds).length;
    var html = '<div class="cs-sec" style="margin-top:2px">按业务大类浏览（共 ' + total +
      ' 项往期案例，点大类展开主题）</div><div class="cs-catbar">';
    catalog.forEach(function (g) {
      html += '<div class="cs-catcard' + (view.category === g.name ? ' on' : '') +
        '" data-cat="' + esc(g.name) + '"><h4>' + esc(g.name) +
        '<span class="cnt">' + g.case_count + ' 项</span></h4><p>' +
        g.topics.filter(function (t) { return t.case_count; }).map(function (t) {
          return esc(t.name);
        }).join(' · ') + '</p></div>';
    });
    html += '</div>';

    if (view.category) {
      var group = catalog.filter(function (g) { return g.name === view.category; })[0];
      if (group) {
        html += '<div class="cs-crumb"><a data-act="all">全部案例</a> / ' + esc(group.name) + '</div>';
        html += '<div class="cs-topicbar"><span class="cs-topchip' + (view.topic ? '' : ' on') +
          '" data-topic="">本类全部 ' + group.case_count + ' 项</span>';
        group.topics.forEach(function (t) {
          if (!t.case_count) return;  // 隐藏空主题
          html += '<span class="cs-topchip' + (view.topic === t.id ? ' on' : '') +
            '" data-topic="' + esc(t.id) + '">' + esc(t.name) + ' ' + t.case_count + ' 项</span>';
        });
        html += '</div>';

        var seen = {}, all = [];
        group.topics.forEach(function (t) {
          (t.cases || []).forEach(function (f) { if (!seen[f.id]) { seen[f.id] = 1; all.push(f); } });
        });
        if (view.topic) {
          var topic = group.topics.filter(function (t) { return t.id === view.topic; })[0];
          html += '<div class="cs-sec">' + esc(group.name) + ' / ' + esc(topic.name) +
            '（' + topic.case_count + ' 项）</div>' + topic.cases.map(hitCard).join('');
        } else {
          html += '<div class="cs-sec">' + esc(group.name) + '（' + all.length + ' 项）</div>' +
            (all.length ? all.map(hitCard).join('') : '<div class="cs-emptycat">本类暂无发现</div>');
        }
      }
    }
    $('fmResult').innerHTML = html;
    bindCatalog();
    bindHits();
  }

  function bindCatalog() {
    $('fmResult').querySelectorAll('[data-cat]').forEach(function (el) {
      el.onclick = function () {
        view.category = view.category === el.getAttribute('data-cat') ? '' : el.getAttribute('data-cat');
        view.topic = '';
        renderCatalog();
      };
    });
    $('fmResult').querySelectorAll('[data-topic]').forEach(function (el) {
      el.onclick = function () { view.topic = el.getAttribute('data-topic'); renderCatalog(); };
    });
    $('fmResult').querySelectorAll('[data-act="all"]').forEach(function (el) {
      el.onclick = function () { view.category = ''; view.topic = ''; renderCatalog(); };
    });
  }

  function connect() {
    request('/api/stats', function () {
      return request('/api/case/topics', function (data) {
        catalog = data.categories || [];
        view = { category: '', topic: '' };
        renderCatalog();
      }, null);
    });
  }

  function search() {
    var q = ($('fmQ').value || '').trim();
    if (!q) { if (catalog) renderCatalog(); else connect(); return; }
    request('/api/search?q=' + encodeURIComponent(q), function (data) {
      renderFindings(data, '按问题命中往期案例');
      var back = '<div class="cs-crumb"><a data-act="all">‹ 返回分类浏览</a></div>' + $('fmResult').innerHTML;
      $('fmResult').innerHTML = back;
      bindCatalog();
      bindHits();
    });
  }

  function table(headers, rows) {
    if (!rows.length) return '<div class="cs-muted">（无记录）</div>';
    return '<table class="cs-table"><thead><tr>' +
      headers.map(function (h) { return '<th>' + esc(h) + '</th>'; }).join('') +
      '</tr></thead><tbody>' + rows.map(function (r) {
        return '<tr>' + r.map(function (c) { return '<td>' + c + '</td>'; }).join('') + '</tr>';
      }).join('') + '</tbody></table>';
  }

  function criterionBlock(c) {
    var applied = c.applied_articles || [];
    var current = c.current_articles || [];
    var html = '<div class="cs-law-card">' +
      '<div class="cs-law-title">' + esc(c.law_name) + '　' + esc(c.article_no) + '</div>' +
      '<div class="cs-line"><b>当年适用版本：</b>' + esc(c.applied_version) +
      '　|　<b>现行版本：</b>' + esc(c.current_version || '—') + '</div>' +
      '<div class="cs-line"><b>被认定行为：</b>' + esc(c.conduct) + '</div>' +
      '<div class="cs-line"><b>定性结论：</b>' + esc(c.legal_finding) + '</div>';
    if (c.evolution_note) html += '<div class="cs-line"><b>版本演变：</b>' + esc(c.evolution_note) + '</div>';
    if (c.current_note) html += '<div class="cs-line"><b>现行对照：</b>' + esc(c.current_note) + '</div>';
    if (applied.length) {
      html += '<div class="cs-applied">当年适用条文（' + esc(c.applied_version) + '）</div>' +
        applied.map(function (a) {
          var head = esc(a.article_no) + (a.clause_no ? '　' + esc(a.clause_no) : '');
          if (!a.article_text) {
            return '<div class="cs-art"><b>' + head + '</b><br><span class="cs-muted">' +
              '该版本未收录条文原文</span></div>';
          }
          return '<div class="cs-art"><b>' + head + '</b><br>' + esc(a.article_text) + '</div>';
        }).join('');
    }
    if (current.length) {
      html += '<div class="cs-sec" style="margin:12px 0 6px">现行条文对照（非当年依据）</div>' +
        current.map(function (a) {
          var head = esc(a.article_no) + (a.clause_no ? '　' + esc(a.clause_no) : '');
          if (!a.article_text) {
            return '<div class="cs-art"><b>' + head + '</b><br><span class="cs-muted">' +
              '该版本未收录条文原文</span></div>';
          }
          return '<div class="cs-art"><b>' + head + '</b><br>' + esc(a.article_text) + '</div>';
        }).join('');
    }
    html += '<div class="cs-law-actions">';
    if (c.law_id) {
      html += '<button class="btn sm cs-law-btn" data-evolution="' + esc(c.law_id) +
        '">查看该法规的前世今生 ›</button>';
    }
    if (c.applied_event_date) {
      html += '<button class="btn sm cs-law-btn" data-open-law="' + esc(c.law_id) +
        '" data-open-date="' + esc(c.applied_event_date) + '">在法规库中打开该版本 ›</button>';
    }
    var src = (window.__firmSources || {})[c.source_document_id];
    if (src && src.url) {
      html += '<a class="btn sm cs-law-btn" href="' + esc(src.url) + '" target="_blank" rel="noopener">查看溯源文书 ›</a>';
    }
    html += '</div></div>';
    return html;
  }

  function openFinding(id) {
    lastFindingId = id;
    request('/api/case/' + encodeURIComponent(id) + '/view', function (d) {
      if (!d || !d.id) { alert('未找到该案例'); return; }
      var s = d.source_document || {};
      window.__firmSources = window.__firmSources || {};
      window.__firmSources[s.id] = s;

      var html = '<div class="lw-head"><div style="flex:1"><h2>' + esc(d.decision_no) + '　' + esc(d.title) + '</h2>' +
        '<div class="lw-sub">' + esc(d.party) + '　|　' + esc(d.audit_area) +
        '　|　' + esc(d.period || '') + '　|　' + esc(d.review_status) + '</div></div>' +
        '<button class="lw-close" id="fmClose">✕</button></div><div class="lw-body">';

      html += '<div class="cs-warn">' +
        '本记录为往期公开处罚案例的结构化事实，事实、证据、财务数据、违规定性与处罚分表存储；' +
        '定性以当年有效法规为准，现行版本仅作对照。' +
        '</div>';

      // 案例主体
      html += '<div class="cs-sec">① 案例主体</div>' +
        '<table class="cs-table"><tbody>' +
        '<tr><th>被处罚主体</th><td>' + esc(d.party) + '</td><th>涉及领域</th><td>' + esc(d.audit_area) +
        '</td></tr><tr><th>违法主体</th><td>' + esc(d.violating_company) +
        '</td><th>风险等级</th><td>' + riskBadge(d.risk_level) + '</td></tr>' +
        '<tr><th>处罚机关</th><td>' + esc(d.authority || '') +
        '</td><th>决定日期</th><td>' + esc(d.decision_date || '') + '</td></tr>' +
        '</tbody></table>';

      // 发现事实
      html += '<div class="cs-sec">② 案例事实</div>' +
        '<div class="cs-line">' + esc(d.case_summary) + '</div>' +
        (d.scheme ? '<div class="cs-line"><b>手法：</b>' + esc(d.scheme) + '</div>' : '') +
        table(['序号', '期间', '事实描述'], (d.facts || []).map(function (r) {
          return [esc(r.seq), esc(r.period), esc(r.description)];
        }));

      // 影响
      html += '<div class="cs-sec">③ 财务影响（报表数 / 实际数 / 差异）</div>' +
        table(['序号', '期间', '项目', '列报数', '实际数', '差异', '单位'],
          (d.impacts || []).map(function (r) {
            return [esc(r.seq), esc(r.period), esc(r.item), esc(r.reported),
              esc(r.actual), esc(r.variance), esc(r.unit)];
          }));
      if (d.amount_summary) html += '<div class="cs-line"><b>金额概览：</b>' + esc(d.amount_summary) + '</div>';

      // 定性依据
      html += '<div class="cs-sec">④ 定性依据（当年触犯版本优先，现行版本仅作对照）</div>';
      if (!(d.criteria || []).length) html += '<div class="cs-muted">（无记录）</div>';
      (d.criteria || []).forEach(function (c2) { html += criterionBlock(c2); });

      // 证据
      html += '<div class="cs-sec">⑤ 关联证据清单</div>' +
        table(['序号', '证据名称', '类型', '证明事项', '是否外部证据'],
          (d.evidence || []).map(function (r) {
            return [esc(r.seq), esc(r.name), esc(r.kind), esc(r.proves),
              r.is_external ? '是' : '否'];
          }));

      // 处罚
      html += '<div class="cs-sec">⑥ 处罚结果</div>' +
        table(['序号', '责任主体', '处罚措施', '金额', '法律依据'],
          (d.sanctions || []).map(function (r) {
            return [esc(r.seq), esc(r.subject), esc(r.action),
              esc(r.amount), esc(r.legal_basis)];
          }));

      // 主题
      html += '<div class="cs-sec">⑦ 案例主题</div><div class="cs-examples">' +
        (d.topics || []).map(function (r) {
          return '<span class="chip">' + esc(r.name) + '</span>';
        }).join('') + '</div>';

      // 溯源
      html += '<div class="cs-sec">⑧ 外部溯源文书</div>' +
        '<div class="cs-line">' + esc(s.title || '') + '　|　' + esc(s.doc_no || '') +
        '　|　' + esc(s.issuer || '') + '　|　' + esc(s.issued_on || '') + '</div>';
      if (s.url) html += '<a class="cs-src" href="' + esc(s.url) +
        '" target="_blank" rel="noopener">' + esc(s.url) + '</a>';
      html += '<div class="note" style="margin-top:18px">案例编号 ' + esc(d.id) +
        '　|　处罚决定 ' + esc(d.decision_no || '') + '</div></div>';

      var modal = $('lwModal');
      $('lwBox').innerHTML = html;
      modal.classList.remove('hide');
      modal.scrollTop = 0;
      $('fmClose').onclick = function () { modal.classList.add('hide'); };
      $('lwBox').querySelectorAll('[data-evolution]').forEach(function (el) {
        el.onclick = function () { openEvolution(el.getAttribute('data-evolution')); };
      });
      $('lwBox').querySelectorAll('[data-open-law]').forEach(function (el) {
        el.onclick = function () {
          if (typeof window.__lawLibraryOpen === 'function') {
            window.__lawLibraryOpen(el.getAttribute('data-open-law'), el.getAttribute('data-open-date'));
          } else {
            alert('法规库尚未加载。');
          }
        };
      });
    });
  }

  function openEvolution(lawId) {
    request('/api/law/' + encodeURIComponent(lawId) + '/timeline', function (data) {
      var law = data.law || {};
      var versions = data.timeline || [];
      var html = '<div class="lw-head"><div style="flex:1"><h2>法规前世今生 · ' +
        esc(law.short_name || law.name || lawId) + '</h2>' +
        '<div class="lw-sub">' + esc(law.name || lawId) + '　|　' + versions.length +
        ' 个版本节点　|　按时间倒序</div></div>' +
        '<button class="lw-close" id="fmEvoClose">✕</button></div><div class="lw-body">' +
        '<div class="cs-warn">此处展示的是法规库的版本演变。标注「当时有效」的是案件当年触犯的版本；现行版本仅为对照，不能替代当年的定性依据。</div>' +
        '<div class="cs-law-actions"><button class="btn sm" id="fmBackCase">‹ 返回案例分析</button>' +
        '<button class="btn sm" id="fmEvoLibrary">在法规库中打开 ›</button></div>';
      versions.forEach(function (v) {
        var isApplied = v.status === '当时有效';
        html += '<div class="cs-law-card"' + (isApplied ? ' style="border-color:#dc2626"' : '') + '>' +
          '<div class="cs-law-title">' + esc(v.version_label) + '　' +
          '<span class="badge ' + (isApplied ? 'b-red' : (v.status === '现行有效' ? 'b-green' : 'b-gray')) +
          '">' + esc(v.status) + '</span>' +
          (isApplied ? ' <span class="badge b-red">案件当年适用</span>' : '') + '</div>' +
          '<div class="cs-line">' + esc(v.event_type) + '：' + esc(v.event_date) +
          (v.effective_on ? '　施行：' + esc(v.effective_on) : '') + '</div>' +
          '<div class="cs-line cs-muted">' + esc(v.change_note) + '</div>';
        if (v.articles && v.articles.length) {
          html += v.articles.map(function (a) {
            return '<div class="cs-art"><b>' + esc(a.article_no) + '</b><br>' +
              esc(a.article_text) + '</div>';
          }).join('');
        }
        if (v.id) {
          html += '<button class="btn sm cs-law-btn" data-lib-version="' + esc(v.law_id) +
            '" data-lib-date="' + esc(v.event_date || '') +
            '">在法规库中打开此版本 ›</button>';
        }
        if (v.source_url) {
          html += '<a class="cs-src" href="' + esc(v.source_url) +
            '" target="_blank" rel="noopener">' + esc(v.source_url) + '</a>';
        }
        html += '</div>';
      });
      var modal = $('lwModal');
      $('lwBox').innerHTML = html + '</div>';
      modal.classList.remove('hide');
      modal.scrollTop = 0;
      $('fmEvoClose').onclick = function () { modal.classList.add('hide'); };
      $('lwBox').querySelectorAll('[data-lib-version]').forEach(function (el) {
        el.onclick = function () {
          if (typeof window.__lawLibraryOpen === 'function') {
            window.__lawLibraryOpen(el.getAttribute('data-lib-version'), el.getAttribute('data-lib-date'));
          }
        };
      });
      $('fmBackCase').onclick = function () { if (lastFindingId) openFinding(lastFindingId); };
      $('fmEvoLibrary').onclick = function () {
        if (typeof window.__lawLibraryOpen !== 'function') { alert('法规库尚未加载。'); return; }
        var mapped = versions.filter(function (v) { return v.has_full_text; });
        var target = mapped.filter(function (v) { return v.status === '现行有效'; })[0] || mapped[0];
        if (!target) { alert('该法规暂未建立法规库映射。'); return; }
        window.__lawLibraryOpen(target.law_id, target.event_date || '');
      };
    });
  }

  function bind() {
    $('fmSearch').onclick = search;
    $('fmQ').onkeydown = function (e) { if (e.key === 'Enter') search(); };
    $('lwModal').onclick = function (e) { if (e.target === $('lwModal')) $('lwModal').classList.add('hide'); };
    request('/api/examples', function (data) {
      $('fmExamples').innerHTML = '<span style="font-size:12px;color:var(--sub)">试试：</span>' +
        (data.questions || []).map(function (q) {
          return '<span class="chip" data-q="' + esc(q) + '">' + esc(q) + '</span>';
        }).join('');
      $('fmExamples').querySelectorAll('.chip').forEach(function (el) {
        el.onclick = function () { $('fmQ').value = el.getAttribute('data-q'); search(); };
      });
    });
  }

  bind();
  connect();
})();
