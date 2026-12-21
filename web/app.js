(function () {
  const NAV = [
    ['overview', '总览'],
    ['project', '项目'],
    ['board', '看板'],
    ['calendar', '日历'],
    ['follow', '跟进'],
    ['ask', '问答'],
    ['sources', '数据源'],
    ['audit', '审计'],
  ];
  const OP = {
  follow_confirm: '已确认跟进', writeback: '回写档案', restore: '恢复档案',
  commitment: '记录承诺', create: '创建计划', edit: '编辑计划', send_grant: '发送授权',
};
const KIND = {
  decision: '决策', progress: '进度', note: '备注', chat: '群消息', audit: '审计',
  dependency: '依赖', risk: '风险',
};
const STATUS = {
    open: '未完成', partial: '部分完成', received: '仅收到', done: '已完成',
    rescheduled: '已改期', conflict: '日期冲突', unanswered: '未回复',
    paused: '已暂停', stopped: '已停止', ready: '可确认',
    needs_recipient: '待手选收件人', suppressed: '重复已抑制', blocked: '已拦住',
    confirmed: '已确认', copy: '只复制备注', mock_sent: '模拟发送',
    needs_confirm: '待确认更新', rejected: '已拒绝', closed: '已结案',
  };
  const BOARD = ['open', 'partial', 'received', 'rescheduled', 'conflict', 'unanswered', 'done'];
  const talk = [];
  let token = sessionStorage.getItem('pm-token') || '';
  let me = null;
  let preview = null;

  const gate = document.getElementById('gate');
  const shell = document.getElementById('shell');
  const main = document.getElementById('main');
  const live = document.getElementById('live');

  function h(tag, props) {
    const node = document.createElement(tag);
    const kids = Array.prototype.slice.call(arguments, 2);
    Object.keys(props || {}).forEach(function (key) {
      const value = props[key];
      if (value == null || value === false) return;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = String(value);
      else if (key.indexOf('on') === 0 && typeof value === 'function') node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, String(value));
    });
    kids.flat().forEach(function (kid) {
      if (kid == null || kid === false) return;
      node.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    });
    return node;
  }

  function say(message) { live.textContent = message || ''; }

  function statusText(value) { return STATUS[value] || value || '未标状态'; }

  function tag(value) {
    const bad = value === 'conflict' || value === 'blocked' || value === 'unanswered';
    const warn = value === 'partial' || value === 'received' || value === 'needs_recipient' || value === 'rescheduled';
    const ok = value === 'done' || value === 'ready' || value === 'copy';
    const kind = bad ? 'tag tag-bad' : warn ? 'tag tag-warn' : ok ? 'tag tag-ok' : 'tag';
    return h('span', { class: kind, text: statusText(value) });
  }

  async function api(method, path, body) {
    const headers = { Accept: 'application/json' };
    if (token) headers.Authorization = 'Bearer ' + token;
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const response = await fetch(path, {
      method: method,
      headers: headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    let data = {};
    try { data = await response.json(); } catch (error) { data = { error: '响应不是 JSON' }; }
    if (!response.ok) {
      const failure = new Error(data.error || '请求没有完成');
      failure.status = response.status;
      throw failure;
    }
    return data;
  }

  function route() {
    const parts = (location.hash || '#/overview').replace(/^#\/?/, '').split('/').filter(Boolean);
    return { name: parts[0] || 'overview', id: decodeURIComponent(parts[1] || '') };
  }

  function paint(nodes) {
    main.replaceChildren();
    nodes.flat().forEach(function (node) { if (node) main.append(node); });
    const title = main.querySelector('h1');
    if (title) title.focus();
  }

  function fail(error) {
    paint([h('div', { class: 'alert', role: 'alert', text: error.message || '请求没有完成' })]);
  }

  function banner() {
    const clock = me && me.clock ? '当前时钟 ' + me.clock + '。' : '';
    return h('p', { class: 'banner', text: clock + '飞书登录、原表同步和消息发送都没有接通。默认不外发。' });
  }

  async function enter(persona) {
    const session = await api('POST', '/api/session', { persona: persona });
    token = session.token;
    sessionStorage.setItem('pm-token', token);
    me = await api('GET', '/api/me');
    showApp();
    if (!location.hash) location.hash = '#/overview';
    else render();
    say('已进入 ' + me.name + ' 的本地预览');
  }

  async function showGate() {
    shell.hidden = true;
    gate.hidden = false;
    let personas = [];
    try {
      personas = (await api('GET', '/api/personas')).personas;
    } catch (error) {
      gate.replaceChildren(h('div', { class: 'gate-card' },
        h('h1', { text: 'Project Relay' }),
        h('p', { class: 'alert', role: 'alert', text: error.message })));
      return;
    }
    const list = h('div', { class: 'persona-list' });
    personas.forEach(function (person) {
      list.append(h('button', {
        class: 'persona', type: 'button',
        onclick: function () { enter(person.id).catch(function (error) { say(error.message); }); },
      }, h('strong', { text: person.name }), h('span', { text: person.note })));
    });
    gate.replaceChildren(h('div', { class: 'gate-card' },
      h('p', { class: 'kicker', text: '本地预览' }),
      h('h1', { text: 'Project Relay' }),
      h('p', { class: 'lede', text: '选择一个合成身份。这个网站只做本机预览和本地档案，不连接飞书，也不外发。' }),
      list));
    const first = list.querySelector('button');
    if (first) first.focus();
  }

  function showApp() {
    gate.hidden = true;
    shell.hidden = false;
    const nav = document.getElementById('nav');
    nav.replaceChildren();
    NAV.forEach(function (item) {
      nav.append(h('a', { href: '#/' + item[0], text: item[1], 'data-view': item[0] }));
    });
    const who = document.getElementById('who');
    who.replaceChildren(
      h('strong', { text: me.name }),
      document.createTextNode(' · '),
      h('span', { text: me.extension_reader ? '有扩展读取' : '无扩展读取' }),
    );
    const controls = document.getElementById('controls');
    const self = h('button', { type: 'button', text: '仅本人', 'aria-pressed': me.scope === 'self' ? 'true' : 'false' });
    const authorized = h('button', { type: 'button', text: '权限内项目', 'aria-pressed': me.scope === 'authorized' ? 'true' : 'false' });
    function press(scope) {
      api('POST', '/api/scope', { scope: scope }).then(function () {
        me.scope = scope;
        self.setAttribute('aria-pressed', scope === 'self' ? 'true' : 'false');
        authorized.setAttribute('aria-pressed', scope === 'authorized' ? 'true' : 'false');
        say(scope === 'self' ? '范围改为仅本人' : '范围改为权限内项目');
        render();
      }).catch(function (error) { say(error.message); alertBox(error.message); });
    }
    self.addEventListener('click', function () { press('self'); });
    authorized.addEventListener('click', function () { press('authorized'); });
    const grant = h('input', { type: 'checkbox', id: 'grant' });
    grant.checked = !!me.send_grant;
    grant.addEventListener('change', function () {
      api('POST', '/api/send-grant', { enabled: grant.checked }).then(function (result) {
        me.send_grant = result.send_grant;
        say(result.send_grant ? '已打开模拟发送授权' : '已关闭模拟发送授权');
      }).catch(function (error) { grant.checked = !!me.send_grant; say(error.message); });
    });
    const leave = h('button', { class: 'btn-quiet', type: 'button', text: '换身份' });
    leave.addEventListener('click', function () {
      token = '';
      me = null;
      preview = null;
      sessionStorage.removeItem('pm-token');
      showGate();
    });
    controls.replaceChildren(
      h('div', { class: 'segment', role: 'group', 'aria-label': '项目范围' }, self, authorized),
      h('label', { class: 'toggle' }, grant, '模拟发送授权'),
      leave,
    );
  }

  function alertBox(message) {
    const node = h('div', { class: 'alert', role: 'alert', text: message });
    main.prepend(node);
  }

  function markNav(name) {
    document.querySelectorAll('#nav a').forEach(function (link) {
      const on = link.getAttribute('data-view') === name || (name === 'evidence' && link.getAttribute('data-view') === 'project');
      if (on) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    });
  }

  async function render() {
    if (!token || !me) return showGate();
    const current = route();
    markNav(current.name);
    main.replaceChildren(h('p', { class: 'muted', text: '正在读取' }));
    main.setAttribute('aria-busy', 'true');
    try {
      if (current.name === 'overview') await viewOverview();
      else if (current.name === 'project' && current.id) await viewProject(current.id);
      else if (current.name === 'project') await viewProjects();
      else if (current.name === 'board') await viewBoard();
      else if (current.name === 'calendar') await viewCalendar();
      else if (current.name === 'follow') await viewFollow();
      else if (current.name === 'ask') await viewAsk();
      else if (current.name === 'sources') await viewSources();
      else if (current.name === 'audit') await viewAudit();
      else if (current.name === 'evidence' && current.id) await viewEvidence(current.id);
      else paint([h('h1', { text: '没有这个页面' }), h('p', { class: 'empty', text: '从左侧选择一个分区。' })]);
    } catch (error) {
      if (error.status === 401) {
        token = '';
        sessionStorage.removeItem('pm-token');
        return showGate();
      }
      fail(error);
    } finally {
      main.removeAttribute('aria-busy');
    }
  }

  function counts(summary) {
    const labels = [
      ['projects', '项目'], ['open_nodes', '未关闭节点'], ['conflicts', '冲突'],
      ['unanswered', '未回复'], ['partial', '部分完成'],
    ];
    return h('div', { class: 'metrics' }, labels.map(function (item) {
      return h('div', { class: 'metric' }, h('b', { text: summary.counts[item[0]] }), h('span', { text: item[1] }));
    }));
  }

  function projectCard(project) {
    const next = project.next ? project.next.title + ' · ' + statusText(project.next.status) : '没有未关闭节点';
    return h('article', { class: 'card' },
      h('a', { href: '#/project/' + project.id, text: project.name }),
      h('p', { class: 'muted', text: next }),
      h('div', { class: 'meta' },
        h('span', { class: 'tag', text: project.factory }),
        h('span', { class: 'tag', text: project.version }),
        h('span', { class: 'tag', text: project.stage }),
        project.risks ? h('span', { class: 'tag tag-warn', text: project.risks + ' 项风险' }) : null,
      ));
  }

  async function viewOverview() {
    const summary = await api('GET', '/api/summary');
    const cards = summary.projects.length
      ? h('div', { class: 'cards' }, summary.projects.map(projectCard))
      : h('p', { class: 'empty', text: '当前身份和范围里没有项目。' });
    paint([
      banner(),
      h('div', { class: 'page-head' },
        h('div', {}, h('h1', { text: '总览' }), h('p', { class: 'lede', text: summary.scope + ' · ' + summary.as_of })),
        h('p', { class: 'muted', text: summary.authenticity + ' · ' + summary.outbound })),
      counts(summary),
      cards,
    ]);
  }

  async function viewProjects() {
    const data = await api('GET', '/api/projects');
    paint([
      h('h1', { text: '项目' }),
      data.projects.length ? h('div', { class: 'cards' }, data.projects.map(projectCard)) : h('p', { class: 'empty', text: '没有可见项目。' }),
    ]);
  }

  function nodeLine(node) {
    const due = node.due_phrase && node.due_on ? node.due_phrase + '（' + node.due_on + '）' : (node.due_on || '未写日期');
    return h('li', {}, h('strong', { text: node.title }), ' ', tag(node.status), h('p', { class: 'muted', text: due + '。' + node.detail }));
  }

  function pendingButton(projectId, item, mode, label) {
    const button = h('button', { class: mode === 'copy' ? 'btn btn-primary' : 'btn', type: 'button', text: label });
    button.addEventListener('click', function () {
      api('POST', '/api/follow/confirm', { preview_id: item.id, mode: mode }).then(function (result) {
        say(result.delivery || '已处理');
        viewProject(projectId);
      }).catch(function (error) { alertBox(error.message); });
    });
    return button;
  }

  async function viewProject(id) {
    const data = await api('GET', '/api/projects/' + encodeURIComponent(id));
    const project = data.project;
    const timeline = h('ol', { class: 'timeline' });
    data.timeline.forEach(function (item) {
      const link = item.evidence_id ? h('a', { href: '#/evidence/' + item.evidence_id, text: '原文' }) : null;
      const line = item.kind === 'audit' ? (OP[item.text] || item.text) : (item.text || '');
      timeline.append(h('li', {},
        h('time', { class: 'time', text: item.at }),
        h('div', {}, h('span', { class: 'tag', text: KIND[item.kind] || item.kind }), ' ', link, h('p', { class: 'quote', text: line }))));
    });
    const risks = data.risks.length ? h('ul', {}, data.risks.map(function (risk) {
      return h('li', {}, h('strong', { text: risk.kind === 'dependency' ? '依赖' : '风险' }), ' ', risk.text);
    })) : h('p', { class: 'empty', text: '没有登记的风险或依赖。' });
    const scopeNote = data.chat && data.chat.scope_note
      ? h('p', { class: 'banner', text: data.chat.scope_note }) : null;
    const chat = !data.chat ? h('p', { class: 'muted', text: '这个项目没有群。' })
      : data.chat.hidden ? h('div', {}, scopeNote, h('p', { class: 'empty', text: data.chat.note }))
      : h('div', {}, scopeNote, data.chat.messages.length ? h('ul', {}, data.chat.messages.map(function (message) {
        return h('li', {}, h('time', { text: message.sent_at }), ' ', message.text);
      })) : h('p', { class: 'empty', text: '本机还没有收到或导入这个群的合成事件。' }));
    const stage = h('input', { id: 'stage', value: project.stage });
    const note = h('textarea', { id: 'note', text: project.note });
    const form = h('form', { class: 'stack' },
      h('p', { class: 'muted', text: '当前版本 ' + project.revision + '。写入前会核对版本，写入后会复读。' }),
      h('label', { class: 'field' }, '阶段', stage),
      h('label', { class: 'field' }, '备注', note),
      h('div', { class: 'actions' }, h('button', { class: 'btn btn-primary', type: 'submit', text: '确认回写' })),
    );
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      api('POST', '/api/writeback', {
        project_id: project.id,
        expected_revision: project.revision,
        patch: { stage: stage.value, note: note.value },
      }).then(function (result) {
        say('已回写，版本 ' + result.revision);
        viewProject(id);
      }).catch(function (error) { alertBox(error.message); });
    });
    paint([
      h('p', {}, h('a', { href: '#/project', text: '全部项目' })),
      h('div', { class: 'page-head' },
        h('div', {}, h('h1', { text: project.name }), h('p', { class: 'lede', text: project.factory + ' · ' + project.version + ' · 负责人 ' + project.owner })),
        h('a', { class: 'btn btn-primary', href: '#/follow', text: '去跟进' })),
      h('div', { class: 'meta' },
        h('span', { class: 'tag', text: project.stage }),
        h('span', { class: 'tag', text: '版本 ' + project.revision }),
        project.group_name ? h('span', { class: 'tag', text: project.group_name }) : h('span', { class: 'tag', text: '无项目群' })),
      h('section', { class: 'panel' }, h('h2', { text: '节点' }), h('ul', {}, data.nodes.map(nodeLine))),
      h('section', { class: 'panel' }, h('h2', { text: '风险和依赖' }), risks),
      h('section', { class: 'panel' }, h('h2', { text: '时间线' }), timeline.childNodes.length ? timeline : h('p', { class: 'empty', text: '还没有时间线。' })),
      h('section', { class: 'panel' }, h('h2', { text: '群记录' }), chat),
      h('section', { class: 'panel' }, h('h2', { text: '待确认' }),
        data.pending.length ? h('ul', { class: 'stack' }, data.pending.map(function (item) {
          const actions = item.status === 'needs_confirm' ? h('div', { class: 'actions' },
            pendingButton(id, item, 'copy', '确认更新'),
            pendingButton(id, item, 'reject', '拒绝'),
            pendingButton(id, item, 'close', '结案'),
          ) : null;
          return h('li', {},
            item.id + ' ', tag(item.status),
            item.message_id ? h('p', { class: 'muted', text: '原群消息 ' + item.message_id }) : null,
            item.body ? h('p', { class: 'quote', text: item.body }) : (item.reason ? h('p', { text: item.reason }) : null),
            actions);
        })) : h('p', { class: 'empty', text: '没有待确认的预览。' })),
      h('section', { class: 'panel' }, h('h2', { text: '回写档案' }), form),
    ]);
  }

  async function viewBoard() {
    const data = await api('GET', '/api/board');
    const columns = h('div', { class: 'columns' });
    BOARD.forEach(function (status) {
      const items = data.columns[status] || [];
      columns.append(h('section', { class: 'column' },
        h('h3', { text: statusText(status) + ' ' + items.length }),
        items.length ? h('ul', {}, items.map(function (node) {
          return h('li', {}, h('a', { href: '#/project/' + node.project_id, text: node.project }), h('p', { text: node.title }));
        })) : h('p', { class: 'muted', text: '空' })));
    });
    paint([h('h1', { text: '看板' }), h('p', { class: 'lede', text: '按节点状态分列。颜色旁边都有文字。' }), columns]);
  }

  async function viewCalendar() {
    const data = await api('GET', '/api/calendar?month=2026-12');
    const year = 2026;
    const month = 12;
    const first = new Date(Date.UTC(year, month - 1, 1));
    const lead = (first.getUTCDay() + 6) % 7;
    const days = new Date(Date.UTC(year, month, 0)).getUTCDate();
    const grid = h('div', { class: 'week' });
    ['一', '二', '三', '四', '五', '六', '日'].forEach(function (name) { grid.append(h('p', { text: name })); });
    for (let blank = 0; blank < lead; blank += 1) grid.append(h('div', {}));
    for (let day = 1; day <= days; day += 1) {
      const iso = '2026-12-' + String(day).padStart(2, '0');
      const items = data.days[iso] || [];
      grid.append(h('article', { class: iso === data.today ? 'day today' : 'day' },
        h('strong', { text: String(day) }),
        items.length ? h('ul', {}, items.map(function (item) {
          return h('li', {}, h('a', { href: '#/project/' + item.project_id, text: item.project + ' ' + item.title }));
        })) : null));
    }
    paint([
      h('h1', { text: '日历' }),
      h('p', { class: 'lede', text: '2026年12月。今天按当前时钟是 ' + data.today + '，一周从周一开始。' }),
      grid,
    ]);
  }

  function commandForm() {
    const input = h('input', { id: 'command', 'aria-label': '跟进指令', placeholder: '例如：创建跟进 Cedar 87 每天 09:30' });
    const form = h('form', { class: 'stack' },
      h('label', { class: 'field' }, '跟进指令', input),
      h('div', { class: 'actions' }, h('button', { class: 'btn btn-primary', type: 'submit', text: '提交' })),
      h('p', { class: 'muted', text: '可说：创建跟进、编辑跟进、暂停跟进、停止跟进、打开自动跟进、关闭自动跟进、记录承诺、设置停止条件。问进度也会在这里回答。' }),
    );
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      const text = input.value.trim();
      if (!text) return;
      api('POST', '/api/converse', { text: text }).then(function (result) {
        talk.push({ mine: true, text: text });
        talk.push({ mine: false, text: result.reply || '已处理' });
        input.value = '';
        say(result.reply || '已处理');
        viewFollow();
      }).catch(function (error) { alertBox(error.message); });
    });
    return form;
  }

  function previewPanel(projects) {
    const select = h('select', { id: 'preview-project', 'aria-label': '要预览的项目' });
    projects.forEach(function (project) {
      select.append(h('option', { value: project.id, text: project.name }));
    });
    const manual = h('input', { id: 'manual', 'aria-label': '手选收件人', placeholder: '没有群时填写同厂联系人姓名' });
    const box = h('div', { class: 'preview', id: 'preview-box' });
    function draw(item) {
      preview = item;
      box.replaceChildren.apply(box, [
        h('h3', { text: (item.project || '预览') }),
        tag(item.status),
        item.reason ? h('p', { text: item.reason }) : null,
        h('p', { class: 'muted', text: '收件人 ' + (item.recipient_label || '未指定') + ' · ' + (item.delivery || '默认不外发') }),
        item.body ? h('pre', { text: item.body }) : null,
        item.expires_at ? h('p', { class: 'muted', text: '预览有效到 ' + item.expires_at }) : null,
      ].filter(Boolean));
      if (item.status === 'needs_recipient' && item.candidates) {
        const actions = h('div', { class: 'actions' });
        item.candidates.forEach(function (candidate) {
          const button = h('button', { class: 'btn', type: 'button', text: candidate.name + '（' + candidate.factory + '）' });
          button.addEventListener('click', function () { runPreview(item.project_id, candidate.name); });
          actions.append(button);
        });
        box.append(h('p', { text: '同厂联系人' }), actions);
      }
      if (item.status === 'ready' && item.id) {
        const copy = h('button', { class: 'btn btn-primary', type: 'button', text: '确认，只记入档案' });
        const send = h('button', { class: 'btn', type: 'button', text: '模拟发送' });
        copy.addEventListener('click', function () { confirmPreview(item.id, 'copy'); });
        send.addEventListener('click', function () { confirmPreview(item.id, 'mock_send'); });
        box.append(h('div', { class: 'actions' }, copy, send));
        if (!me.send_grant) box.append(h('p', { class: 'muted', text: '模拟发送需要单独打开授权。复制确认不外发。' }));
      }
    }
    function runPreview(projectId, person) {
      api('POST', '/api/follow/preview', { project_id: projectId, manual: person || null }).then(draw).catch(function (error) {
        box.replaceChildren(h('p', { class: 'alert', role: 'alert', text: error.message }));
      });
    }
    function confirmPreview(id, mode) {
      api('POST', '/api/follow/confirm', { preview_id: id, mode: mode }).then(function (result) {
        say(result.delivery + '，下次跟进 ' + result.next_follow_at);
        box.replaceChildren(h('p', { text: result.delivery }), h('p', { class: 'muted', text: '下次跟进 ' + result.next_follow_at }));
        preview = null;
      }).catch(function (error) { alertBox(error.message); });
    }
    const refresh = h('button', { class: 'btn', type: 'button', text: '生成预览' });
    refresh.addEventListener('click', function () { runPreview(select.value, manual.value.trim()); });
    if (preview && preview.id) draw(preview);
    else box.append(h('p', { class: 'muted', text: '先创建跟进计划，再按项目生成预览。预览 180 秒内有效。' }));
    return h('section', { class: 'stack' },
      h('h2', { text: '发送前预览' }),
      projects.length ? select : h('p', { class: 'empty', text: '没有可预览的项目。' }),
      manual,
      refresh,
      box,
    );
  }

  async function viewFollow() {
    const [planData, projectData, replies] = await Promise.all([
      api('GET', '/api/plans'), api('GET', '/api/projects'), api('GET', '/api/replies'),
    ]);
    const transcript = h('ol', { class: 'transcript' });
    talk.forEach(function (line) {
      transcript.append(h('li', { class: line.mine ? 'bubble mine' : 'bubble', text: line.text }));
    });
    const plans = planData.plans.length ? h('ul', {}, planData.plans.map(function (plan) {
      const name = (projectData.projects.find(function (project) { return project.id === plan.project_id; }) || {}).name || plan.project_id;
      return h('li', {}, name + ' · ' + statusText(plan.state) + ' · ' + (plan.cycle_kind === 'daily' ? '每天 ' : '每周 ') + plan.cycle_time + ' · ' + plan.timezone + (plan.auto_authorized ? ' · 自动已授权' : ' · 自动关闭'));
    })) : h('p', { class: 'empty', text: '还没有跟进计划。' });
    const tick = h('button', { class: 'btn', type: 'button', text: '检查到期跟进' });
    const tickOut = h('div', { 'aria-live': 'polite' });
    tick.addEventListener('click', function () {
      api('POST', '/api/follow/tick', {}).then(function (result) {
        tickOut.replaceChildren();
        if (!result.results.length) tickOut.append(h('p', { text: '现在没有到期的跟进。' }));
        result.results.forEach(function (item) {
          tickOut.append(h('p', { text: (item.status || (item.preview && item.preview.status) || '已检查') + (item.reason ? '：' + item.reason : '') }));
        });
      }).catch(function (error) { alertBox(error.message); });
    });
    paint([
      h('h1', { text: '跟进' }),
      h('p', { class: 'lede', text: '项目群优先。没有群时用项目工程师，再没有就手选同厂联系人。负责人只决定你能看到哪些项目。' }),
      h('div', { class: 'split' },
        h('section', { class: 'panel stack' }, h('h2', { text: '对话' }), transcript, commandForm()),
        h('section', { class: 'panel stack' }, previewPanel(projectData.projects), h('h2', { text: '计划' }), plans, tick, tickOut),
      ),
      h('section', { class: 'panel' }, h('h2', { text: '飞书回复草稿' }),
        replies.replies.length ? h('ul', {}, replies.replies.map(function (item) {
          return h('li', {}, tag(item.status), ' ', item.body);
        })) : h('p', { class: 'empty', text: '没有留在后台的回复。' }),
        h('p', { class: 'muted', text: replies.delivery })),
    ]);
  }

  async function viewAsk() {
    const input = h('textarea', { id: 'question', 'aria-label': '问题' });
    const out = h('div', { class: 'facts' });
    const form = h('form', { class: 'stack' },
      h('label', { class: 'field' }, '问题', input),
      h('div', { class: 'actions' }, h('button', { class: 'btn btn-primary', type: 'submit', text: '查询' })),
    );
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      api('POST', '/api/ask', { text: input.value }).then(function (answer) {
        out.replaceChildren();
        if (answer.note) out.append(h('p', { class: 'banner', text: answer.note }));
        if (answer.history_scope) out.append(h('p', { class: 'banner', text: answer.history_scope }));
        out.append(h('p', { class: 'muted', text: answer.as_of + ' · ' + answer.authenticity }));
        if (!answer.items.length) out.append(h('p', { class: 'empty', text: '没有可见记录。' }));
        answer.items.forEach(function (item) {
          out.append(h('article', { class: 'fact' },
            h('h3', { text: item.project }),
            h('p', { class: 'muted', text: item.observed_at }),
            h('p', {}, '已知：', item.known || '无'),
            h('p', {}, '预计：', item.expected || '无'),
            h('p', {}, '冲突：', item.conflict || '无'),
            h('p', { class: 'quote', text: item.quote || '' }),
            item.untrusted ? h('p', { class: 'tag tag-warn', text: '不可信文本，未当作事实' }) : null,
            h('a', { href: item.evidence_url, text: '原文证据' }),
          ));
        });
        if (answer.inference) {
          out.append(h('article', { class: 'fact' },
            h('h3', { text: '推理' }),
            h('p', { text: answer.inference.text }),
            h('p', { class: 'muted', text: answer.inference.authenticity })));
        }
        say('查询完成，' + answer.items.length + ' 条');
      }).catch(function (error) { alertBox(error.message); });
    });
    paint([
      h('h1', { text: '问答' }),
      h('p', { class: 'lede', text: '回答只来自当前身份可见的记录，并标出时间、已知、预计、冲突和证据。含“推断”时才调用已配置的本地推理，而且不会覆盖来源。' }),
      form,
      out,
    ]);
  }

  async function viewEvidence(id) {
    const item = await api('GET', '/api/evidence/' + encodeURIComponent(id));
    paint([
      h('p', {}, h('a', { href: '#/project/' + item.project_id, text: '回到项目' })),
      h('h1', { text: '证据 ' + item.id }),
      h('p', { class: 'muted', text: item.observed_at + ' · ' + item.authenticity }),
      item.message_id ? h('p', { text: '原群消息 ' + item.message_id }) : null,
      h('p', {}, '已知：', item.known || '无'),
      h('p', {}, '预计：', item.expected || '无'),
      h('p', {}, '冲突：', item.conflict || '无'),
      h('p', { class: 'quote', text: item.quote || '' }),
      item.untrusted ? h('p', { class: 'banner', text: '这条原文不可信，指令式文字没有执行。' }) : null,
    ]);
  }

  async function viewSources() {
    const data = await api('GET', '/api/sources');
    const blocks = data.sources.map(function (source) {
      const rows = Object.keys(source.field_map).map(function (key) {
        return h('li', {}, key + ' ← ' + source.field_map[key]);
      });
      return h('article', { class: 'card' },
        h('h3', { text: source.title }),
        h('p', { class: 'muted', text: source.kind + ' · ' + source.external_id }),
        rows.length ? h('ul', {}, rows) : h('p', { class: 'muted', text: '没有字段映射' }));
    });
    const result = h('div', { 'aria-live': 'polite' });
    const bundled = h('button', { class: 'btn', type: 'button', text: '导入内置进度快照' });
    bundled.addEventListener('click', function () {
      api('POST', '/api/sync/snapshot', { fixture: 'bundled' }).then(function (payload) {
        result.replaceChildren(h('p', { text: '快照已处理。' + (payload.authenticity || '') }));
      }).catch(function (error) { alertBox(error.message); });
    });
    const increment = h('button', { class: 'btn', type: 'button', text: '写入群增量样例' });
    increment.addEventListener('click', function () {
      api('POST', '/api/demo/chat-increment', {}).then(function (payload) {
        const label = payload.authenticity ? ' ' + payload.authenticity + '。' : '';
        result.replaceChildren(h('p', { text: '已写入一条脱敏群消息。不在该群的身份看不到原文。' + label }));
      }).catch(function (error) { alertBox(error.message); });
    });
    const mode = h('select', { 'aria-label': '推理模式' },
      h('option', { value: 'offline', text: '离线' }),
      h('option', { value: 'off', text: '关闭' }),
      h('option', { value: 'local', text: '仅本机' }));
    const endpoint = h('input', { 'aria-label': '本机推理地址', placeholder: 'http://127.0.0.1:9/unused' });
    const saveAi = h('button', { class: 'btn', type: 'button', text: '保存推理配置' });
    saveAi.addEventListener('click', function () {
      api('POST', '/api/ai', { mode: mode.value, endpoint: endpoint.value }).then(function (saved) {
        result.replaceChildren(h('p', { text: saved.authenticity }));
      }).catch(function (error) { alertBox(error.message); });
    });
    const gaps = h('ul', {}, data.gaps.map(function (gap) {
      return h('li', {}, h('strong', { text: gap.id }), ' ' + gap.status + '。' + gap.detail);
    }));
    paint([
      h('h1', { text: '数据源' }),
      h('p', { class: 'lede', text: '可以配置多份群和文档。导入和映射都作用在本地档案上。' }),
      h('div', { class: 'actions' }, bundled, increment),
      result,
      h('div', { class: 'cards' }, blocks),
      h('section', { class: 'panel stack' }, h('h2', { text: '推理' }), mode, endpoint, saveAi),
      h('section', { class: 'panel' }, h('h2', { text: '接入缺口' }), gaps),
    ]);
  }

  async function viewAudit() {
    const [data, logs] = await Promise.all([
      api('GET', '/api/audits'),
      me.extension_reader ? api('GET', '/api/logs').catch(function () { return { logs: [] }; }) : Promise.resolve(null),
    ]);
    const table = h('table', {},
      h('thead', {}, h('tr', {}, h('th', { text: '编号' }), h('th', { text: '时间' }), h('th', { text: '对象' }), h('th', { text: '动作' }), h('th', { text: '' }))));
    const body = h('tbody');
    data.audits.forEach(function (audit) {
      const button = h('button', { class: 'btn', type: 'button', text: '恢复到此之前' });
      button.addEventListener('click', function () {
        if (audit.entity !== 'project') return alertBox('这条记录不能恢复');
        api('GET', '/api/projects/' + encodeURIComponent(audit.entity_id)).then(function (detail) {
          return api('POST', '/api/audit/restore', { audit_id: audit.id, expected_revision: detail.project.revision });
        }).then(function (result) {
          say('已恢复到阶段 ' + result.stage + '，版本 ' + result.revision);
          viewAudit();
        }).catch(function (error) { alertBox(error.message); });
      });
      body.append(h('tr', {},
        h('td', { text: audit.id }), h('td', { text: audit.at }),
        h('td', { text: audit.entity_id }), h('td', { text: audit.op }),
        h('td', {}, audit.entity === 'project' ? button : null)));
    });
    table.append(body);
    const pieces = [
      h('h1', { text: '审计' }),
      h('p', { class: 'lede', text: '恢复会先核对当前版本，成功后再复读。恢复本身也写入一条新审计。' }),
      data.audits.length ? table : h('p', { class: 'empty', text: '还没有审计记录。' }),
    ];
    if (logs) {
      const list = logs.logs.length ? h('ul', {}, logs.logs.slice(-12).map(function (row) {
        return h('li', { class: 'log-row', text: row.at + ' ' + row.event + ' ' + row.detail });
      })) : h('p', { class: 'empty', text: '没有日志。' });
      pieces.push(h('section', { class: 'panel' }, h('h2', { text: '脱敏日志' }), list));
    }
    paint(pieces);
  }

  window.addEventListener('hashchange', function () {
    if (token && me) render();
  });

  if (!token) showGate();
  else {
    api('GET', '/api/me').then(function (profile) {
      me = profile;
      showApp();
      render();
    }).catch(function () {
      token = '';
      sessionStorage.removeItem('pm-token');
      showGate();
    });
  }
}());
