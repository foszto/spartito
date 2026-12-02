'use strict';

const $ = id => document.getElementById(id);
const ORCH = 'orchestrator';
const ICONS = {
  logo: '<circle cx="12" cy="5" r="2.2"/><circle cx="5" cy="18" r="2.2"/><circle cx="19" cy="18" r="2.2"/><path d="M12 7.2v4.3M12 11.5 6.2 16M12 11.5l5.8 4.5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  chevron: '<path d="m6 9 6 6 6-6"/>',
  right: '<path d="m9 6 6 6-6 6"/>',
  up: '<path d="M12 19V5M5 12l7-7 7 7"/>',
  down: '<path d="M12 5v14M5 12l7 7 7-7"/>',
  board: '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M8 9h8M8 13h8M8 17h4"/>',
  home: '<path d="M4 11 12 4l8 7M6 10v9h12v-9"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  branch: '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="8" r="2"/><path d="M6 7v10M18 10c0 4-6 3-6 7"/>',
  chat: '<path d="M4 5h16v11H9l-5 4z"/>',
  send: '<path d="M12 19V5M5 12l7-7 7 7"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
  trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
  archive: '<rect x="3" y="4" width="18" height="4" rx="1"/><path d="M5 8v11h14V8M10 12h4"/>',
  coin: '<circle cx="12" cy="12" r="9"/><path d="M15 9.2c-.5-.8-1.6-1.3-3-1.3-1.7 0-3 .8-3 2s1.3 1.7 3 2.1 3 .9 3 2.1-1.3 2-3 2c-1.4 0-2.5-.5-3-1.3M12 6v1.9M12 16.1V18"/>',
  restore: '<path d="M4 12a8 8 0 1 0 2.5-5.8M4 4v4h4"/>',
  pencil: '<path d="M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4"/>',
  compress: '<path d="M4 9h16M4 15h16M12 3v4M10 5l2 2 2-2M12 21v-4M10 19l2-2 2 2"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/>',
  code: '<path d="m8 7-5 5 5 5M16 7l5 5-5 5"/>',
  sliders: '<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
  moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
  ask: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.4 2.3c-.6.3-.9.8-.9 1.4v.6M12 16.8v.4"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5 19 19M5 19l1.5-1.5M17.5 6.5 19 5"/>',
};
const TIER_INFO = {
  orchestrator: ['Orchestrator', () => `${state.orchestrator_name}, the top-level agent you talk to here.`],
  lead: ['Project lead', 'Plans the work of one project and runs its agents.'],
  worker: ['Workers', 'Every other role: worker, planner, reviewer, tester.'],
};
const ARCHIVE = 'archive:';  // the selection that shows the archive
const COST = 'cost:';  // the selection that shows the cost report and the budgets
const DECISION = 'decision:';  // #decision:<id> opens the decisions dialog on that decision
const SUGGESTIONS = [
  'Which projects and agents exist, and what is each of them doing?',
  'In project <name>: plan the following feature, split it into tasks and implement them with workers: ',
  'Review the unmerged agent branches in project <name> and tell me which are ready to merge.',
];

// The names come with the page too, so no label waits for the first /api/state reply.
// The command named in the texts that tell someone to run it (config.CLI_NAME).
// A server older than this page leaves the placeholder: the name it had when the page changed.
const CLI = /^[\w-]+$/.test(document.body.dataset.cliName || '') ? document.body.dataset.cliName : 'spartito';
let state = { orchestrator_name: document.body.dataset.orchestratorName, orchestrator: null, projects: [], providers: [], roles: [], tiers: [], archived: [], settings: { global: {}, projects: {} } };
const hashTarget = () => decodeURIComponent(location.hash.slice(1));
// The agent shown; a decision named by the hash is shown once the state is loaded (refresh).
let selected = hashTarget().startsWith(DECISION) ? ORCH : hashTarget() || ORCH;
let wantedDecision = hashTarget().startsWith(DECISION) ? hashTarget().slice(DECISION.length) : null;
// The window of `spartito app` opens the page as `?app=<id>`: it applies each later request of a
// second `spartito app` (state.app_open: {id, target}) once, by going to its target. Other pages: null.
const appParam = new URLSearchParams(location.search).get('app');
// The native window of `spartito app` (pywebview) adds `&native=1`: see PageNotification.
const nativeWindow = appParam !== null && new URLSearchParams(location.search).get('native') === '1';
// The window's query after it applied request `id`: every rewrite keeps the native mark.
const appSearch = id => `?app=${id}${nativeWindow ? '&native=1' : ''}`;
let appRequest = appParam !== null && /^\d+$/.test(appParam) ? Number(appParam) : null;
let shown = null, lastEvent = 0, refreshing = false, again = false, toolGroup = null;
let shownAgent = null, archiveList = [], archiveKey = '';
const findArchived = id => archiveList.find(agent => agent.id === id);

// -- small helpers -----------------------------------------------------------

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}
function icon(name, cls) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  if (cls) svg.setAttribute('class', cls);
  svg.innerHTML = ICONS[name];  // static markup from the table above
  return svg;
}
function button(cls, iconName, label, onclick, title) {
  const node = el('button', `btn ${cls}`);
  node.type = 'button';
  if (iconName) node.append(icon(iconName));
  if (label) node.append(label);
  if (title) { node.title = title; node.setAttribute('aria-label', title); }
  node.onclick = onclick;
  return node;
}
function avatar(provider, status) {
  const node = el('span', `avatar ${provider === ORCH ? 'orch' : provider} ${status || ''}`);
  if (provider === ORCH) node.append(icon('logo'));
  else if (provider === 'archive') node.append(icon('archive'));
  else if (provider === 'cost') node.append(icon('coin'));
  else node.append((provider || '?').slice(0, 2).replace(/^./, c => c.toUpperCase()));
  if (status !== undefined) node.append(el('span', 'dot'));
  return node;
}
const stored = (key, fallback) => { try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch (error) { return fallback; } };
const store = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch (error) { /* optional */ } };
const clock = ts => new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
const basename = path => path.replace(/\/+$/, '').split('/').pop();

async function call(path, body, keepalive) {
  const init = body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), keepalive: Boolean(keepalive) };
  const response = await fetch(path, init);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || response.statusText);
  return data;
}

let toastTimer;
function toast(message, isError, duration) {
  const node = $('toast');
  node.textContent = message; node.className = isError ? 'error' : ''; node.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { node.hidden = true; }, duration || (isError ? 7000 : 2500));
}

const allAgents = () => state.projects.flatMap(p => p.agents).concat(state.orchestrator || []);
const findAgent = id => allAgents().find(agent => agent.id === id);
const isArchived = id => (state.archived || []).includes(id);
const leadOf = project => project.agents.find(a => a.role === 'lead' && (!a.parent_id || a.parent_id === ORCH));
const provider = name => state.providers.find(p => p.name === name) || { name, models: [], efforts: [] };
const providerLabel = name => provider(name).label || name;
// Whether a provider can run here; an entry without `usable` (a server older than this page) can.
const canRun = p => p.usable !== false;
const isUsable = name => state.providers.some(p => p.name === name && canRun(p));
// The provider a choice starts on: the preferred one if it can run here, else the first that
// can (the server marks it `default`); null when none can.
const pickProvider = preferred => (preferred && isUsable(preferred) ? preferred
  : (state.providers.find(p => p.default) || state.providers.find(canRun))?.name ?? null);
// Its tooltip: what it is, or why it cannot run here (the server's whole reason).
const providerTitle = p => (canRun(p) ? p.description || p.label || p.name
  : `${p.label || p.name} is not available: ${p.reason || p.status || 'not supported here'}`);
// The short visible line for one that cannot run: its status, not the whole reason.
const unavailableText = p => `${p.label || p.name} is not available (${String(p.status || 'unavailable').replace(/_/g, ' ')}).`;
// The supported providers again, checked now (waits for the check).
async function checkProviders() {
  state.providers = (await call('/api/providers?refresh=1')).providers;
}
// A provider's models as {value, label}: the value goes to the CLI, the label (with the version
// where the provider names one) is shown. Any other typed name is still accepted.
const modelLabel = (p, value) => p.models.find(m => m.value === value)?.label || value;
const modelOptions = p => p.models.map(m => {
  const o = el('option'); o.value = m.value; if (m.label !== m.value) o.label = m.label; return o;
});
const isActive = agent => agent && (agent.status === 'running' || agent.status === 'waiting');
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
// No own turn, the last one went fine (or there was none), but its agents still work: it takes a
// message now and is notified when they finish. A failed or stopped last turn keeps its status.
const isIdle = agent => Boolean(agent && ['done', 'new'].includes(agent.status) && agent.children_running > 0);
// CSS class and label of an agent's state, with the agents working below it and the turns
// queued behind the current one ("+N queued").
function stateOf(agent) {
  if (!agent) return { cls: '', label: 'not started' };
  const cls = isIdle(agent) ? 'idle' : agent.status;
  const parts = [cls];
  if (agent.children_running) parts.push(`${plural(agent.children_running, 'agent')} working`);
  const more = isActive(agent) ? agent.queued_runs - 1 : 0;
  if (more > 0) parts.push(`+${more} queued`);
  return { cls, label: parts.join(' · ') };
}
// Who queued a run: an agent id, the user, or the system for a notification.
const senderOf = run => run.sender || (run.kind === 'notification' ? 'system' : 'user');

function select(id) {
  flushSetup();  // a choice still settling belongs to the agent that was shown
  selected = id; location.hash = encodeURIComponent(id); shown = null; refresh();
}

// -- markdown (builds DOM nodes; never parses agent text as HTML) -----------

function count(n) {
  return n < 1000 ? String(n) : n < 1e6 ? `${(n / 1000).toFixed(1)}k` : `${(n / 1e6).toFixed(1)}M`;
}

// Prompt tokens (fresh + cache reads + cache writes) and output tokens, or null when unknown.
function tokens(counts) {
  return counts ? [counts.in + counts.cache_read + counts.cache_write, counts.out] : null;
}

function tokenText(counts) {
  const t = tokens(counts);
  return t ? `${count(t[0])} in · ${count(t[1])} out` : '';
}

// How full an agent's conversation is against its model's window (`context` of the view).
const CONTEXT_WARN = 80;  // percent from which it is shown in a warning colour (without a compaction threshold)
function short(n) {
  return n < 1000 ? String(n) : n < 1e6 ? `${Math.round(n / 1000)}k` : `${+(n / 1e6).toFixed(1)}M`;
}
function contextText(context) {
  if (!context) return '';
  if (context.compacted) return 'compacted';
  if (!context.window) return `${short(context.tokens)} ctx`;
  return `${short(context.tokens)}/${short(context.window)} ${context.percent}%`;
}
// Above the automatic compaction threshold (`compact_at`, when on), else from CONTEXT_WARN.
function contextWarn(context) {
  if (!context) return false;
  if (context.compact_at) return context.tokens > context.compact_at || Boolean(context.compact_paused);
  return context.percent >= CONTEXT_WARN;
}
function compactAtTitle(context) {
  if (!context || context.compact_at === undefined) return '';
  if (!context.compact_at) return '\nAutomatic compaction: off';
  if (context.compact_paused) {
    return `\nAutomatic compaction paused: the last compaction left ${short(context.compact_paused)}, above the `
      + `threshold of ${short(context.compact_at)}; compact it by hand or raise the threshold`;
  }
  return `\nAutomatic compaction after a turn that ends above ${short(context.compact_at)} tokens`;
}
function contextTitle(context) {
  if (!context) return 'Context size not known yet: it is measured after a turn';
  if (context.compacted) return 'The conversation was compacted; its size is known after the next turn' + compactAtTitle(context);
  return `Conversation: ${context.tokens.toLocaleString()} tokens`
    + (context.window ? ` of a ${context.window.toLocaleString()}-token window (${context.percent}%)` : '')
    + compactAtTitle(context);
}

function inline(text, parent) {
  const pattern = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\))/g;
  let last = 0, match;
  while ((match = pattern.exec(text))) {
    if (match.index > last) parent.append(text.slice(last, match.index));
    if (match[1]) parent.append(el('code', '', match[1].slice(1, -1)));
    else if (match[2]) parent.append(el('strong', '', match[2].slice(2, -2)));
    else {
      const link = el('a', '', match[4]);
      link.href = match[5]; link.target = '_blank'; link.rel = 'noopener noreferrer';
      parent.append(link);
    }
    last = pattern.lastIndex;
  }
  if (last < text.length) parent.append(text.slice(last));
}

function markdown(text) {
  const root = el('div', 'md'), lines = text.split('\n');
  const isList = line => /^\s*([-*+]|\d+[.)])\s+/.test(line);
  const isRule = line => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line);
  const cells = line => line.trim().replace(/^\||\|$/g, '').split('|').map(cell => cell.trim());
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (line.trim().startsWith('```')) {
      const code = [];
      for (i++; i < lines.length && !lines[i].trim().startsWith('```'); i++) code.push(lines[i]);
      i++;
      const pre = el('pre'); pre.append(el('code', '', code.join('\n'))); root.append(pre);
    } else if (!line.trim()) {
      i++;
    } else if (/^#{1,6}\s+/.test(line)) {
      const level = line.match(/^#+/)[0].length;
      const heading = el(`h${Math.min(level + 2, 6)}`);
      inline(line.replace(/^#+\s+/, ''), heading); root.append(heading); i++;
    } else if (line.includes('|') && i + 1 < lines.length && isRule(lines[i + 1])) {
      const table = el('table'), head = el('tr');
      for (const cell of cells(line)) { const th = el('th'); inline(cell, th); head.append(th); }
      table.append(head);
      for (i += 2; i < lines.length && lines[i].includes('|') && lines[i].trim(); i++) {
        const row = el('tr');
        for (const cell of cells(lines[i])) { const td = el('td'); inline(cell, td); row.append(td); }
        table.append(row);
      }
      const wrap = el('div', 'table-wrap'); wrap.append(table); root.append(wrap);
    } else if (isList(line)) {
      const list = el(/^\s*\d/.test(line) ? 'ol' : 'ul');
      while (i < lines.length && (isList(lines[i]) || /^\s{2,}\S/.test(lines[i]))) {
        if (isList(lines[i])) {
          const item = el('li'); inline(lines[i].replace(/^\s*([-*+]|\d+[.)])\s+/, ''), item); list.append(item);
        } else if (list.lastChild) {
          list.lastChild.append(' '); inline(lines[i].trim(), list.lastChild);
        }
        i++;
      }
      root.append(list);
    } else {
      const paragraph = [];
      while (i < lines.length && lines[i].trim() && !lines[i].trim().startsWith('```')
        && !/^#{1,6}\s+/.test(lines[i]) && !isList(lines[i])
        && !(lines[i].includes('|') && i + 1 < lines.length && isRule(lines[i + 1]))) paragraph.push(lines[i++]);
      const p = el('p'); inline(paragraph.join('\n'), p); root.append(p);
    }
  }
  return root;
}

// -- sidebar -----------------------------------------------------------------

let navKey = '';
function renderNav() {
  // Rebuild only on change: replacing a button between mousedown and mouseup swallows the click.
  const collapsed = stored('orch-collapsed', []);
  const key = JSON.stringify([state.orchestrator, state.projects, state.archived, selected, collapsed]);
  if (key === navKey) return;
  navKey = key;
  const nav = $('nav');
  nav.replaceChildren();

  const orch = state.orchestrator;
  const top = navItem(ORCH, ORCH, orch ? stateOf(orch).cls : '', state.orchestrator_name,
    orch ? `${stateOf(orch).label} · talks to every project` : 'Tell it what you want built', 0, orch?.context, orch?.capabilities);
  top.classList.add('orchestrator');
  nav.append(top);
  if (window.BoardView) nav.append(BoardView.navEntry(selected));

  const section = el('div', 'section');
  section.append(el('span', '', 'Projects'), button('ghost icon', 'plus', '', openProjectDialog, 'Add project'));
  nav.append(section);
  if (!state.projects.length) {
    const empty = el('div', 'empty-note', 'No projects yet. ');
    empty.style.paddingLeft = '8px';
    nav.append(empty, button('primary', 'plus', 'Add project', openProjectDialog));
  }

  let total = 0, busy = 0;
  for (const project of state.projects) {
    const box = el('div', `project${collapsed.includes(project.name) ? ' collapsed' : ''}`);
    const head = el('div', 'project-head'), toggle = el('button', 'toggle');
    toggle.type = 'button';
    toggle.title = `${project.path} · ${project.base_branch}`;
    toggle.setAttribute('aria-expanded', String(!collapsed.includes(project.name)));
    toggle.append(icon('chevron'), el('span', 'name', project.name), el('span', 'count', String(project.agents.length)));
    toggle.onclick = () => {
      const now = stored('orch-collapsed', []);
      store('orch-collapsed', now.includes(project.name) ? now.filter(n => n !== project.name) : [...now, project.name]);
      renderNav();
    };
    const actions = el('div', 'actions');
    actions.append(
      button('ghost icon', 'chat', '', () => select(leadOf(project)?.id || `lead:${project.name}`), 'Talk to the project lead'),
      button('ghost icon', 'plus', '', () => openAgentDialog(project), 'New agent'),
      button('ghost icon', 'board', '', () => openBoard(project.name), 'Task board'),
      button('ghost icon', 'archive', '', () => archiveSafe(project), 'Archive every finished agent whose work is safe'),
      button('ghost icon', 'x', '', () => removeProject(project), 'Remove project'));
    head.append(toggle, actions);
    const agents = el('div', 'agents');
    const ids = new Set(project.agents.map(a => a.id));
    const add = (parent, depth) => {
      for (const agent of project.agents.filter(a => (ids.has(a.parent_id) ? a.parent_id : null) === parent)) {
        total++;
        if (isActive(agent)) busy++;
        const now = stateOf(agent);
        agents.append(navItem(agent.id, agent.provider, now.cls, agent.id, `${agent.role} · ${now.label}`, depth, agent.context,
          agent.capabilities));
        add(agent.id, depth + 1);
      }
    };
    add(null, 0);
    if (!project.agents.length) agents.append(el('div', 'empty-note', 'No agents yet.'));
    box.append(head, agents);
    nav.append(box);
  }
  const archived = (state.archived || []).length;
  if (archived || selected === ARCHIVE) {
    const entry = navItem(ARCHIVE, 'archive', '', 'Archive', `${plural(archived, 'agent')} · restore or delete`, 0);
    entry.classList.add('archive-entry');
    nav.append(entry);
  }
  const costs = navItem(COST, 'cost', '', 'Cost', 'spend and budgets', 0);
  costs.classList.add('cost-entry');
  nav.append(costs);
  // Tokens and cost of every run ever recorded (the server's `spent`), archived agents' too.
  const used = tokens(state.spent.tokens) || [0, 0];
  const cost = `$${state.spent.cost_usd.toFixed(2)}`;
  $('summary').textContent = `${total} agents · ${busy} active · ${count(used[0] + used[1])} tokens · ${cost} spent`;
}

// `capabilities`: the names its next turn has, each a small badge (none from an older server).
function navItem(id, providerName, status, name, sub, depth, context, capabilities) {
  const row = el('button', `nav-item${id === selected ? ' selected' : ''}`);
  row.type = 'button';
  row.style.paddingLeft = `${8 + depth * 16}px`;
  const label = el('span', 'label'), subLine = el('span', 'sub', sub);
  // One small field: the context's fill (or `compacted`), in a warning colour from CONTEXT_WARN.
  const fill = context && (context.compacted ? 'compacted' : context.percent != null ? `ctx ${context.percent}%` : '');
  if (fill) subLine.append(' · ', el('span', `ctx${contextWarn(context) ? ' warn' : ''}`, fill));
  const caps = (Array.isArray(capabilities) ? capabilities : []).map(capabilityLabel);
  for (const cap of caps) subLine.append(' ', el('span', 'cap-badge', cap));
  label.append(el('span', 'name', name), subLine);
  row.append(avatar(providerName, status), label);
  row.title = `${name}\n${sub}${fill ? `\n${contextTitle(context)}` : ''}${caps.length ? `\nwith ${caps.join(', ')}` : ''}`;
  row.onclick = () => select(id);
  return row;
}

// -- conversation ------------------------------------------------------------

function buildView() {
  const view = $('view');
  view.replaceChildren();
  const top = el('div', 'top-bar'), who = el('div', 'who');
  const face = el('span'); face.id = 'face';
  const title = el('h2'); title.id = 'title';
  // The model/effort controls live in their own slot, so rebuilding the chips around them
  // never takes away a control the user is using.
  const chips = el('div', 'chips'), lead = el('span', 'chip-group'), tail = el('span', 'chip-group');
  const setup = el('span', 'setup'), note = el('div', 'setup-note'), caps = el('div', 'setup-caps');
  lead.id = 'chips'; tail.id = 'chipsTail'; setup.id = 'setup'; note.id = 'setupNote'; note.hidden = true;
  caps.id = 'setupCaps'; caps.hidden = true;
  setup.addEventListener('focusout', () => setTimeout(() => renderSetup(setupData)));
  caps.addEventListener('focusout', () => setTimeout(() => renderSetup(setupData)));
  chips.append(lead, setup, buildCacheInfo(), tail);
  who.append(title, chips, note);
  const detailsButton = button('ghost', 'sliders', DETAILS_NAME, () => { detailsOpen = !detailsOpen; showDetails(); });
  detailsButton.setAttribute('aria-controls', 'details');
  detailsButton.setAttribute('aria-expanded', 'false');
  const codeButton = button('ghost', 'code', 'Code', () => toggleCode());
  codeButton.id = 'codeButton'; codeButton.hidden = true;
  codeButton.title = 'The files of its worktree and its changes against the base branch (read-only)';
  const stop = button('danger', 'stop', 'Stop', stopAgent);
  const compact = button('ghost', 'compress', 'Compact', () => compactAgent(selected));
  compact.id = 'compact';
  const archive = button('ghost', 'archive', 'Archive', () => archiveAgent(selected));
  const restore = button('ghost', 'restore', 'Restore', () => restoreAgent(selected));
  const remove = button('ghost icon', 'trash', '', () => removeAgent(selected), 'Delete agent for good');
  detailsButton.id = 'detailsButton'; stop.id = 'stop'; archive.id = 'archive'; restore.id = 'restore'; remove.id = 'remove';
  archive.title = 'Hide it from the lists; everything is kept and it can be restored';
  top.append(face, who, compact, codeButton, detailsButton, stop, archive, restore, remove);

  const details = buildDetails(caps);

  const log = el('div'); log.id = 'log';
  const thread = el('div', 'thread'); thread.id = 'thread';
  const welcome = el('div', 'welcome'); welcome.id = 'welcome';
  log.append(welcome, thread);
  const code = el('div', 'code-view'); code.id = 'code'; code.hidden = true;
  const busy = el('div'); busy.id = 'busy';
  const queue = el('div', 'queue'); queue.id = 'queue'; queue.hidden = true;

  const form = el('form'); form.id = 'composer';
  const box = el('div', 'compose-box'), input = el('textarea');
  input.rows = 1; input.id = 'message'; input.placeholder = 'Write a message…';
  input.setAttribute('aria-label', 'Message');
  const send = el('button', 'btn primary'); send.append(icon('send'));
  send.title = 'Send'; send.setAttribute('aria-label', 'Send');
  box.append(input, send);
  form.append(box, el('div', 'compose-hint', 'Enter to send · Shift+Enter for a new line'));
  const grow = () => { input.style.height = 'auto'; input.style.height = `${input.scrollHeight}px`; };
  input.oninput = grow;
  input.onkeydown = event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); form.requestSubmit(); }
  };
  form.onsubmit = async event => {
    event.preventDefault();
    const message = input.value.trim();
    if (!message) return;
    send.disabled = true;
    try { await sendMessage(message); input.value = ''; grow(); }
    catch (error) { toast(error.message, true); }
    finally { send.disabled = false; input.focus(); }
  };
  view.append(top, details, code, log, queue, busy, form);
  shown = selected; lastEvent = 0; toolGroup = null; setupData = null; codeShown = null; capabilityNote = null;
  input.focus();
}

// -- the agent's settings and usage (the section the header's button opens) --------------
// Built once per view; a poll only fills it, so neither the section nor its tab changes, and
// no control in it loses the focus. What is shown is kept for the page: the section across
// agents until it is closed, the tab also in the browser's storage.

const DETAILS_NAME = 'Settings & usage';
const DETAIL_GROUPS = [['capabilities', 'Capabilities'], ['usage', 'Usage'], ['about', 'About'], ['changes', 'Changes'], ['profile', 'Profile']];
let detailsOpen = false;
// The group the user chose. A group that is not shown (a hidden panel, an empty capabilities
// box) is skipped while it stays hidden, and comes back when it is shown again.
let detailTab = stored('orch-detail-tab', DETAIL_GROUPS[0][0]);

const detailNames = () => DETAIL_GROUPS.map(([name]) => name);

// What a group can show for the agent drawn: usage and about need an agent, changes need
// changes, and the capabilities box hides itself when it has no lines. syncDetailTabs owns the
// panels' visibility, so the tab's own hiding is never mistaken for one of these.
const detailAvailable = {};

// Whether the section can show a group.
function detailShown(name) {
  if (!$(`details-${name}`) || !$(`details-tab-${name}`)) return false;
  if (name === 'capabilities') { const caps = $('setupCaps'); return Boolean(caps) && !caps.hidden; }
  return detailAvailable[name] !== false;
}

// The tab shown: the chosen one while it is shown, else the first shown one.
function activeDetailTab() {
  if (detailShown(detailTab)) return detailTab;
  return detailNames().find(detailShown) || detailTab;
}

function buildDetails(caps) {
  const details = el('section', 'details');
  details.id = 'details'; details.hidden = true;
  details.setAttribute('aria-label', DETAILS_NAME);
  const usage = el('dl'); usage.id = 'usage';
  const runs = el('table'); runs.id = 'runs';
  const runsWrap = el('div', 'table-wrap'); runsWrap.append(runs);
  const facts = el('dl'); facts.id = 'facts';
  const changes = el('pre'); changes.id = 'changes';
  const profile = el('div', 'profile-box'); profile.id = 'profileBox';
  const content = { capabilities: [caps], usage: [usage, runsWrap], about: [facts], changes: [changes], profile: [profile] };
  const tabs = el('div', 'detail-tabs'), panels = [];
  tabs.id = 'details-tabs';
  tabs.setAttribute('role', 'tablist');
  tabs.setAttribute('aria-label', `${DETAILS_NAME} groups`);
  tabs.onkeydown = detailTabKey;
  for (const [name, label] of DETAIL_GROUPS) {
    const tab = el('button', 'detail-tab', label), panel = el('div', 'detail-group');
    tab.type = 'button'; tab.id = `details-tab-${name}`;
    tab.setAttribute('role', 'tab');
    tab.setAttribute('aria-controls', `details-${name}`);
    tab.onclick = () => selectDetailTab(name, true);
    panel.id = `details-${name}`; panel.dataset.group = name;
    panel.setAttribute('role', 'tabpanel');
    panel.setAttribute('aria-labelledby', tab.id);
    panel.append(...content[name]);
    tabs.append(tab); panels.push(panel);
  }
  details.append(tabs, ...panels);
  syncDetailTabs();
  return details;
}

// The keys of a tablist: Left and Right move between the tabs (wrapping), Home and End go to
// the first and the last. A tablist is one tab stop (roving tabindex), so the focus moves
// with the arrows.
function tabKeyMove(event, names, active, select) {
  if (!names.length) return;
  const at = Math.max(names.indexOf(active), 0), last = names.length - 1;
  const to = { ArrowRight: at === last ? 0 : at + 1, ArrowLeft: at === 0 ? last : at - 1, Home: 0, End: last }[event.key];
  if (to === undefined) return;
  event.preventDefault();
  select(names[to]);
}

function detailTabKey(event) {
  tabKeyMove(event, detailNames().filter(detailShown), activeDetailTab(), name => selectDetailTab(name, true));
}

// Shows a group as the tab and remembers it. Hidden groups cannot be chosen.
function selectDetailTab(name, focus) {
  if (!detailNames().includes(name) || !detailShown(name)) return;
  detailTab = name; store('orch-detail-tab', detailTab);
  syncDetailTabs();
  if (focus) $(`details-tab-${name}`).focus();
}

// Keeps the tabs in step with the panels: a group that cannot be shown hides its tab, the tab
// shown is always a shown one, and only that tab's panel is visible. Called when the view is
// built and whenever a panel may have changed. It owns the panels' visibility (the section
// used to fold them up, and a class alone showed nothing): the availability of a group for
// something other than the tab is recorded in detailAvailable beforehand, so what it hides
// itself is never taken for unavailable.
function syncDetailTabs() {
  const names = detailNames();
  if (!names.every(name => $(`details-tab-${name}`))) return;  // the section is not built
  const active = activeDetailTab();
  for (const name of names) {
    const shown = detailShown(name), tab = $(`details-tab-${name}`), on = name === active && shown;
    tab.hidden = !shown;
    tab.setAttribute('aria-selected', String(on));
    tab.tabIndex = on ? 0 : -1;
    tab.classList.toggle('active', on);
    const panel = $(`details-${name}`);
    panel.classList.toggle('active', on);
    panel.hidden = !on;
  }
  if (active === 'profile' && detailShown('profile')) loadProfile(false);
}

// -- the Profile tab of a lead: its project's profile, read only ---------------------------
// Loaded when the tab is shown for another project than the one drawn, and on Refresh; never
// by a poll. Every value goes into the page as text (el).

let profileProject = null;  // the project of the lead shown, when the agent is a lead

async function loadProfile(again) {
  const box = $('profileBox'), name = profileProject;
  if (!box || !name || (!again && box.dataset.for === name)) return;
  box.dataset.for = name;
  box.replaceChildren(el('p', 'empty-note', 'Loading…'));
  try {
    const data = await call(`/api/projects/${encodeURIComponent(name)}/profile`);
    if (profileProject === name) renderProfile(box, name, data);
  } catch (error) {
    if (profileProject === name) box.replaceChildren(el('p', 'empty-note', `Cannot read the profile: ${error.message}`));
  }
}

function renderProfile(box, name, data) {
  const { status, drift } = data, facts = el('dl');
  const fact = (key, value) => { if (value) facts.append(el('dt', '', key), el('dd', '', String(value))); };
  fact('State', status.state);
  fact('File', `${status.file.path}${status.file.exists ? '' : ' (none)'}`);
  if (status.approval) fact('Approved', `${status.approval.sha256.slice(0, 12)} at ${status.approval.approved_at}`);
  fact('Pinned', Object.entries(status.approval?.pins || {}).map(([key, pin]) => `${key} (${(pin.sha256 || '').slice(0, 12)})`).join(', '));
  fact('Not pinned', (status.approval?.unpinned || []).join(', '));
  fact('Errors', status.file.errors.join('; '));
  fact('MCP servers', status.approval?.server_risk);
  const parts = [facts];
  if (drift.approved) {
    const lines = drift.drift.map(d => `${d.kind} ${d.key}: ${d.what}${d.detail ? ` (${d.detail})` : ''}`);
    parts.push(el('h4', '', 'Drift'), el('pre', '', lines.length ? lines.join('\n') : 'No drift.'));
  }
  const proposal = status.proposal;
  if (proposal) {
    parts.push(el('h4', '', `Proposal #${proposal.id}: waiting for decision #${proposal.decision_id}`));
    const grants = Object.entries(proposal.grants || {}).map(([key, grant]) => `${key}  ${grant.path}  ${(grant.sha256 || '').slice(0, 12)}\n`
      + (typeof grant.content === 'string' ? grant.content : JSON.stringify(grant.content, null, 2)));
    if (grants.length) parts.push(el('pre', '', grants.join('\n\n')));
    if (proposal.server_risk) parts.push(el('p', 'empty-note', proposal.server_risk));
    if ((proposal.unpinned || []).length) parts.push(el('p', 'empty-note', `Not found: ${proposal.unpinned.join(', ')}`));
    parts.push(el('pre', '', proposal.text || ''));
  }
  const found = el('div');
  const actions = el('div', 'profile-actions');
  actions.append(button('ghost', 'restore', 'Refresh', () => loadProfile(true)),
    button('ghost', null, 'Discover', () => discoverInto(found, name)));
  box.replaceChildren(actions, ...parts, found);
}

async function discoverInto(box, name) {
  box.replaceChildren(el('p', 'empty-note', 'Reading the main checkout…'));
  try {
    const data = await call(`/api/projects/${encodeURIComponent(name)}/discover`);
    const lines = data.items.map(item => `${item.kind}  ${item.name}${item.provider ? ` (${item.provider})` : ''}  ${item.path}`
      + `${item.entry ? ` [${item.entry}]` : ''}${item.tracked === false ? '  checkout only' : ''}`);
    box.replaceChildren(el('h4', '', `Discovered (base ${data.base_branch})`),
      el('pre', '', lines.length ? lines.join('\n') : 'Nothing found.'), ...data.notes.map(note => el('p', 'empty-note', note)));
  } catch (error) {
    box.replaceChildren(el('p', 'empty-note', `Cannot discover: ${error.message}`));
  }
}

// Shows the section as `detailsOpen` says, while the header offers its button.
function showDetails() {
  const open = $('detailsButton'), details = $('details');
  if (!open || !details) return;
  const on = detailsOpen && !open.hidden;
  details.hidden = !on;
  open.setAttribute('aria-expanded', String(on));
  open.classList.toggle('active', on);
}

// -- the prompt cache hint (an info button next to model and effort) ----------------------
// Shown on hover, on focus and on a click; Escape, leaving it or moving the focus away hides
// it. The button names it for assistive technology (aria-describedby).

function buildCacheInfo() {
  const wrap = el('span', 'info-tip'), tip = el('span', 'tip'), open = el('button', 'btn ghost icon info-button');
  wrap.id = 'cacheInfo'; wrap.hidden = true;
  tip.id = 'cacheTip'; tip.hidden = true; tip.setAttribute('role', 'tooltip');
  open.id = 'cacheInfoButton'; open.type = 'button';
  open.append(icon('info'));
  open.setAttribute('aria-label', 'About switching model or effort');
  open.setAttribute('aria-describedby', tip.id);
  open.setAttribute('aria-controls', tip.id);
  open.setAttribute('aria-expanded', 'false');
  open.onfocus = () => showCacheTip(true);
  open.onblur = () => showCacheTip(false);
  open.onclick = () => showCacheTip(true);
  wrap.onmouseenter = () => showCacheTip(true);
  wrap.onmouseleave = () => { if (document.activeElement !== open) showCacheTip(false); };
  wrap.append(open, tip);
  return wrap;
}

function showCacheTip(on) {
  const tip = $('cacheTip'), open = $('cacheInfoButton');
  if (!tip || !open || tip.hidden === !on) return;
  tip.hidden = !on;
  open.setAttribute('aria-expanded', String(on));
  if (on) document.addEventListener('keydown', cacheTipKey);
  else document.removeEventListener('keydown', cacheTipKey);
}

// The page's keys while a hint is open. A view rebuilt or replaced under an open hint fires no
// blur or mouseleave: the listener then goes at the next key, which it leaves alone. Only an
// Escape that closes a shown hint is taken.
function cacheTipKey(event) {
  const tip = $('cacheTip');
  if (!tip || tip.hidden) { document.removeEventListener('keydown', cacheTipKey); return; }
  if (event.key !== 'Escape') return;
  event.preventDefault();
  showCacheTip(false);
}

// The hint's text, from the server unchanged; without one the button is not offered.
function renderCacheInfo(text) {
  const wrap = $('cacheInfo'), tip = $('cacheTip');
  if (!wrap || !tip) return;
  if (tip.textContent !== text) tip.textContent = text;
  wrap.hidden = !text;
  if (!text) showCacheTip(false);
}

// The provider of the agent shown, also before it exists: a lead-to-be gets the project's
// default, the Maestro-to-be the one it would get now.
function shownProvider(agent) {
  if (agent) return agent.provider;
  if (selected.startsWith('lead:')) return state.projects.find(p => p.name === selected.slice(5))?.default_provider;
  return selected === ORCH ? state.orchestrator_setup?.provider : undefined;
}

function renderWelcome(agent, leadProject) {
  const welcome = $('welcome'), key = `${selected}\u0000${shownProvider(agent)}`;
  welcome.hidden = Boolean(agent && agent.runs > 0);
  if (welcome.hidden || welcome.dataset.for === key) return;
  welcome.dataset.for = key;
  welcome.replaceChildren();
  const isOrch = selected === ORCH;
  welcome.append(avatar(isOrch ? ORCH : shownProvider(agent)),
    el('h3', '', isOrch ? `Talk to ${state.orchestrator_name}` : leadProject ? `Lead of ${leadProject}` : 'No messages yet'),
    el('p', '', isOrch
      ? 'It registers projects, briefs project leads and starts agents in their own worktrees. You stay in one conversation.'
      : leadProject ? 'The lead knows the codebase, plans the work and runs its own worker agents. Send a goal to start it.'
      : 'Send a message to give this agent its first task.'));
  if (isOrch) {
    const list = el('div', 'suggestions');
    for (const text of SUGGESTIONS) {
      const item = el('button', 'suggestion', text); item.type = 'button';
      item.onclick = () => { const input = $('message'); input.value = text; input.focus(); input.oninput(); };
      list.append(item);
    }
    welcome.append(list);
  }
}

function renderHeader(agent, setupFreshness = true) {
  const leadProject = selected.startsWith('lead:') ? selected.slice(5) : null;
  const title = $('title'), chips = $('chips');
  const name = agent ? (agent.id === ORCH ? state.orchestrator_name : agent.id) : leadProject ? `${leadProject} lead` : state.orchestrator_name;
  const face = avatar(selected === ORCH ? ORCH : shownProvider(agent));
  const before = $('face'); face.id = 'face'; before.replaceWith(face);
  const now = stateOf(agent);
  title.replaceChildren(name, el('span', `pill ${now.cls}`, now.label));
  if (agent?.archived) title.append(el('span', 'pill archived', 'archived'));
  $('stop').hidden = !isActive(agent);
  // Compaction is offered once there is a conversation; a refusal other than that is shown.
  const compactButton = $('compact');
  compactButton.hidden = !agent || Boolean(agent.archived) || !agent.session_id;
  compactButton.disabled = Boolean(agent?.compact_refusal);
  compactButton.title = agent?.compact_refusal
    || 'Replace the conversation with a summary (the CLI\'s own compaction), queued like a message';
  $('archive').hidden = !agent || Boolean(agent.archived) || agent.id === ORCH;
  $('restore').hidden = !agent?.archived;
  $('remove').hidden = !agent?.archived;  // only archived agents are deleted
  // The Maestro before its first message has capabilities to choose already, nothing else.
  const draft = !agent && selected === ORCH ? state.orchestrator_setup : null;
  $('detailsButton').hidden = !agent && !draft;
  // What the section can show for this agent: syncDetailTabs hides the rest, panels and tabs.
  profileProject = agent?.role === 'lead' && agent.project ? agent.project : null;
  Object.assign(detailAvailable, { usage: Boolean(agent), about: Boolean(agent), changes: Boolean(agent?.changes), profile: Boolean(profileProject) });
  syncDetailTabs();
  showDetails();
  // The code view: only for an agent with a worktree of its own (a branch).
  $('codeButton').hidden = !agent?.branch;
  if (!agent?.branch && codeShown) toggleCode(false);
  renderWelcome(agent, leadProject);

  const busy = $('busy');
  busy.replaceChildren();
  if (agent?.archived) {
    busy.append(`Archived ${new Date(agent.archived.archived_at).toLocaleString()}`
      + `${agent.archived.how === 'auto' ? ' automatically' : ''} — a message or Restore brings it back`);
  } else if (agent && agent.status === 'running') {
    const dots = el('span', 'typing'); dots.append(el('i'), el('i'), el('i'));
    busy.append(dots, 'working…');
  } else if (agent && agent.status === 'waiting') {
    busy.append('queued — waiting for its turn or for the agents it depends on');
  } else if (agent && agent.children_running) {
    const n = agent.children_running, work = n === 1 ? '1 agent works' : `${n} agents work`;
    if (isIdle(agent)) busy.append(el('span', 'idle-mark'));
    busy.append(`${isIdle(agent) ? 'idle' : `last turn ${agent.status}`} while ${work}`
      + ' — it can take a message now and is notified when they finish');
  }
  renderQueue(agent);

  const tail = $('chipsTail');
  chips.replaceChildren(); tail.replaceChildren();
  // Before its first message the orchestrator does not exist yet; its model can be chosen anyway.
  renderSetup(agent ? {
    id: agent.id, provider: agent.provider, effective: agent.effective || {}, inherited: agent.inherited || {},
    own: { model: agent.model_override, effort: agent.effort_override },
    session: Boolean(agent.session_id), running: agent.status === 'running', cacheHint: agent.cache_hint,
    resolved: agent.last_run?.usage?.model || null, role: agent.role, capabilities: agent.capabilities,
  } : draft && {
    id: ORCH, provider: draft.provider, effective: draft.effective, inherited: draft.inherited,
    own: { model: draft.model_override, effort: draft.effort_override }, session: false, running: false,
    cacheHint: draft.cache_hint, role: ORCH, capabilities: draft.capabilities,
  }, setupFreshness);
  syncDetailTabs();  // the capabilities box may have hidden itself, or shown again
  if (!agent) return;
  const chip = (text, iconName, parent) => {
    if (!text) return;
    const node = el('span', 'chip'); if (iconName) node.append(icon(iconName)); node.append(text);
    (parent || chips).append(node);
    return node;
  };
  chip(agent.role);  // the provider is the setup's first choice
  const context = agent.context;
  if (context || agent.session_id) {
    const node = el('span', `chip context${contextWarn(context) ? ' warn' : ''}`);
    if (context && !context.compacted && context.window) {
      const bar = el('span', 'bar'), fill = el('i');
      fill.style.width = `${Math.min(100, context.percent)}%`;
      bar.append(fill); node.append(bar);
    }
    node.append(contextText(context) || 'context ?');
    if (context?.compact_at) node.append(el('span', 'threshold', context.compact_paused ? 'auto-compact paused' : `auto-compact ${short(context.compact_at)}`));
    node.title = contextTitle(context);
    tail.append(node);
  }
  // A compaction is never the agent's status or last run: a failed one is shown here.
  const compaction = agent.last_compaction;
  if (compaction && compaction.status !== 'done') {
    const node = el('span', 'chip compact-failed', `compact ${compaction.status}`);
    node.title = `Compaction #${compaction.id}: ${compaction.error || compaction.status}`;
    tail.append(node);
  }
  const branch = chip(agent.branch, 'branch', tail);
  if (branch) branch.title = agent.branch;  // the chip may cut it

  // Tokens and cost are in the section's Usage, with the recent runs.
  const usage = $('usage'); usage.replaceChildren();
  const used = (key, value) => { if (value) usage.append(el('dt', '', key), el('dd', '', value)); };
  used('Tokens', tokenText(agent.tokens)); used('Cost', agent.cost_usd ? `$${agent.cost_usd.toFixed(2)}` : '');
  const facts = $('facts'); facts.replaceChildren();
  const fact = (key, value) => { if (value) facts.append(el('dt', '', key), el('dd', '', String(value))); };
  fact('Project', agent.project); fact('Started by', agent.parent_id); fact('Workspace', agent.cwd);
  fact('Session', agent.session_id); fact('Turns', `${agent.runs} (${agent.queued_runs} active)`);
  fact('Agents working', agent.children_running && `${agent.children_running} below this agent`);
  fact('Last run model', agent.last_run && agent.last_run.usage && agent.last_run.usage.model);
  fact('Take over in a terminal', agent.session_id ? `${CLI} attach ${agent.id}` : '');
  const runs = $('runs'); runs.replaceChildren();
  const row = (cells, tag) => { const tr = el('tr'); for (const c of cells) tr.append(el(tag, '', c)); runs.append(tr); };
  if ((agent.recent_runs || []).length) row(['Run', 'Status', 'Ended', 'Tokens', 'Cost', 'Model'], 'th');
  for (const run of agent.recent_runs || []) {
    row([`#${run.id}${run.kind === 'compact' ? ' compact' : ''}`, run.status, (run.ended_at || '').slice(11, 19), tokenText(run.tokens) || '–',
      run.cost_usd != null ? `$${run.cost_usd.toFixed(4)}` : '–', run.model || ''], 'td');
  }
  if (!usage.childElementCount && !runs.childElementCount) usage.append(el('dd', 'empty-note', 'Nothing used yet.'));
  $('changes').textContent = agent.changes || '';
}

// -- the code view of a worktree (read-only) ---------------------------------
//
// Loaded only when opened (and on Refresh): the changed files against the base branch, each
// file's patch when its row is opened; the file tree, a file when it is clicked. Every name and
// every line goes into the page as text (el), never as markup.

let codeShown = null;  // {id, tab} while the code view is open
const codeUrl = (id, what, path) => `/api/agents/${encodeURIComponent(id)}/code/${what}`
  + (path === undefined ? '' : `?path=${encodeURIComponent(path)}`);
const patchClass = line => (line.startsWith('@@') ? 'hunk' : /^(diff |index |new file|deleted file|old mode|new mode|similarity|rename |--- |\+\+\+ )/.test(line)
  ? 'meta' : line.startsWith('+') ? 'add' : line.startsWith('-') ? 'del' : '');
const sizeText = bytes => (bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.ceil(bytes / 1024)} KB`);
const countText = file => (file.submodule ? 'submodule' : file.binary ? 'binary' : file.too_large ? 'too large'
  : file.added == null ? '' : `+${file.added} −${file.removed ?? 0}`);

// The heading of the list of changes: how many files, against which base.
function changesHead(data) {
  if (!data.files.length) return `No changes against ${data.base}`;
  const count = data.total == null ? `${data.files.length}+` : String(data.total);
  return `${count} ${data.total === 1 ? 'file' : 'files'} changed against ${data.base}, committed and uncommitted`;
}

// What was cut or left out of an answer, for the note above it ('' when nothing).
function codeNote(data) {
  if (data.max_files !== undefined) {
    if (!data.truncated) return '';
    return data.total == null ? `Showing ${data.files.length} files: the list was cut.` : `Showing ${data.files.length} of ${data.total} files (the first ${data.max_files}).`;
  }
  if (data.binary) return 'Binary file: not shown.';
  if (data.too_large) return 'Too large to show.';
  if (data.kind === 'symlink') return `Symbolic link to ${data.target} (not followed).`;
  if (data.max_lines !== undefined) {
    if (!data.truncated) return data.submodule ? 'Submodule: only its commit is compared.' : '';
    return data.lines == null ? `Patch cut: showing its first ${sizeText(data.max_bytes)}.` : `Patch cut: showing at most ${data.max_lines} of ${data.lines} lines.`;
  }
  return data.truncated ? `File cut: showing the first ${sizeText(data.max_bytes)} of ${sizeText(data.size)}.` : '';
}

// The paths as nested folders: {dirs: Map(name -> node), files: [{name, path}]}.
function fileTree(paths) {
  const root = { dirs: new Map(), files: [] };
  for (const path of paths) {
    const parts = path.split('/');
    let node = root;
    for (const part of parts.slice(0, -1)) {
      if (!node.dirs.has(part)) node.dirs.set(part, { dirs: new Map(), files: [] });
      node = node.dirs.get(part);
    }
    node.files.push({ name: parts[parts.length - 1], path });
  }
  return root;
}

// A patch as one line per element, coloured by its kind.
function renderPatch(text) {
  const pre = el('pre', 'code-text patch');
  for (const line of text.replace(/\n$/, '').split('\n')) pre.append(el('span', patchClass(line), `${line}\n`));
  return pre;
}

function codeMessage(box, text, isError) {
  box.replaceChildren(el('div', `code-note${isError ? ' error' : ''}`, text));
}

function toggleCode(open = !codeShown) {
  const box = $('code');
  codeShown = open ? { id: selected, tab: 'changes' } : null;
  box.hidden = !open; $('log').hidden = open;
  $('codeButton').classList.toggle('active', open);
  if (open) renderCode(); else box.replaceChildren();
}

function renderCode() {
  const box = $('code'), view = codeShown;
  if (!view) return;
  const tabs = el('div', 'code-tabs');
  for (const [tab, label] of [['changes', 'Changes'], ['tree', 'Files']]) {
    const node = button(`ghost${view.tab === tab ? ' active' : ''}`, null, label, () => { view.tab = tab; renderCode(); });
    tabs.append(node);
  }
  tabs.append(el('span', 'grow'), button('ghost', 'restore', 'Refresh', renderCode), button('ghost', 'x', 'Close', () => toggleCode(false)));
  const body = el('div', 'code-body');
  box.replaceChildren(tabs, body);
  codeMessage(body, 'Loading…');
  (view.tab === 'changes' ? loadChanges : loadTree)(view, body);
}

async function loadChanges(view, body) {
  let data;
  try { data = await call(codeUrl(view.id, 'changes')); } catch (error) { if (codeShown === view) codeMessage(body, error.message, true); return; }
  if (codeShown !== view) return;
  body.replaceChildren(el('div', 'code-head', changesHead(data)));
  if (data.base_fallback) body.append(el('div', 'code-note', `Its own base ${data.requested_base} names no commit any more: compared with ${data.base}, the project's base branch.`));
  if (codeNote(data)) body.append(el('div', 'code-note', codeNote(data)));
  for (const file of data.files) {
    const row = el('details', 'code-file'), head = el('summary');
    head.append(el('span', `code-status s-${file.status}`, file.untracked ? 'new' : file.status),
      el('span', 'code-path', file.path), el('span', 'code-count', countText(file)));
    row.append(head);
    row.addEventListener('toggle', () => { if (row.open && !row.dataset.loaded) { row.dataset.loaded = '1'; loadPatch(view, row, file.path); } });
    body.append(row);
  }
}

async function loadPatch(view, row, path) {
  const box = el('div', 'code-patch'); row.append(box);
  codeMessage(box, 'Loading…');
  let data;
  try { data = await call(codeUrl(view.id, 'patch', path)); } catch (error) { codeMessage(box, error.message, true); return; }
  box.replaceChildren();
  if (codeNote(data)) box.append(el('div', 'code-note', codeNote(data)));
  if (data.patch) box.append(renderPatch(data.patch));
}

async function loadTree(view, body) {
  let data;
  try { data = await call(codeUrl(view.id, 'tree')); } catch (error) { if (codeShown === view) codeMessage(body, error.message, true); return; }
  if (codeShown !== view) return;
  const list = el('div', 'code-tree'), file = el('div', 'code-content');
  codeMessage(file, data.files.length ? 'Choose a file.' : 'No files.');
  body.replaceChildren();
  if (codeNote(data)) body.append(el('div', 'code-note', codeNote(data)));
  const split = el('div', 'code-split'); split.append(list, file); body.append(split);
  renderCodeFolder(list, fileTree(data.files), view, file, new Set(data.submodules || []));
}

// One folder's entries; a sub-folder's own entries are built when it is first opened.
function renderCodeFolder(parent, node, view, target, submodules) {
  for (const [name, child] of [...node.dirs].sort(([a], [b]) => a.localeCompare(b))) {
    const folder = el('details', 'code-dir'), head = el('summary', '', name);
    folder.append(head);
    folder.addEventListener('toggle', () => {
      if (folder.open && !folder.dataset.built) { folder.dataset.built = '1'; renderCodeFolder(folder, child, view, target, submodules); }
    });
    parent.append(folder);
  }
  for (const entry of node.files) {
    const item = el('button', 'code-leaf', entry.name); item.type = 'button'; item.title = entry.path;
    // A submodule is named, never entered: its files belong to another repository.
    if (submodules.has(entry.path)) { item.disabled = true; item.append(el('span', 'code-count', ' submodule')); }
    else item.onclick = () => loadFile(view, target, entry.path);
    parent.append(item);
  }
}

async function loadFile(view, target, path) {
  target.replaceChildren(el('div', 'code-head', path));
  target.dataset.path = path;  // a later click wins over an earlier answer
  let data;
  try { data = await call(codeUrl(view.id, 'file', path)); } catch (error) { data = { error: error.message }; }
  if (target.dataset.path !== path) return;
  if (data.error) { target.append(el('div', 'code-note error', data.error)); return; }
  if (codeNote(data)) target.append(el('div', 'code-note', codeNote(data)));
  if (data.content != null) target.append(el('pre', 'code-text', data.content));
}

// -- model and effort of the selected agent ---------------------------------

let setupData = null;
const OTHER = '\u0000other';
// Arrow keys on a closed select fire `change` for every option passed (Windows, Linux): the
// choice is saved once it rests for a moment, not each one on the way.
const SETUP_SETTLE_MS = 350;
// Choices waiting to settle, by agent and setting; flushed when the selection changes or the
// page goes away, so none is dropped.
const pendingSetup = new Map();
const savingSetup = new Map();  // saves in flight, by agent and setting: count
// A poll asked for while a save of that agent was in flight, or before one ended, may carry its
// old values: such answers leave its controls alone (`setupFresh` false). Kept per agent, so a
// save for one agent never holds up the controls of another.
const setupEpochs = new Map();  // agent id -> saves started and ended
const setupTicket = () => ({
  epochs: new Map(setupEpochs), saving: new Set([...savingSetup.keys()].map(slot => slot.split('\u0000')[0])) });
const setupFresh = (ticket, id) => !ticket.saving.has(id) && (ticket.epochs.get(id) || 0) === (setupEpochs.get(id) || 0);
// The ticket of the poll whose answer `state` is (refresh): a redraw from it can tell whether
// it started before a save ended. null: none yet.
let stateTicket = null;
const bumpSetup = id => setupEpochs.set(id, (setupEpochs.get(id) || 0) + 1);
const setupSlot = (id, key) => `${id}\u0000${key}`;
const setupBusy = (id, key) => pendingSetup.has(setupSlot(id, key)) || savingSetup.has(setupSlot(id, key));
const inherits = value => value || 'CLI default';
const settingLabel = key => (key === 'model' ? 'Model' : 'Effort');

function flushSetup(keepalive) {
  for (const entry of [...pendingSetup.values()]) { clearTimeout(entry.timer); entry.save(keepalive); }
}

// The header's model and effort controls. A control the user is using (focused: an open list,
// a half-typed name) is never rebuilt; it is updated in place and rebuilt once the focus leaves.
function renderSetup(data, fresh = true) {
  const box = $('setup'), note = $('setupNote');
  // A stale answer does not touch controls that are there; a view without any still gets them.
  if (!box || (!fresh && box.childElementCount)) return;
  setupData = data;
  const caps = $('setupCaps');
  if (caps) renderCapabilitySetup(caps, data);
  // What a switch does to the prompt cache: behind the info button, only with a conversation.
  renderCacheInfo((data && data.session && data.cacheHint) || '');
  if (!data) { box.replaceChildren(); note.replaceChildren(); note.dataset.key = ''; note.hidden = true; return; }
  const notes = [];
  if (data.running) notes.push('A change applies from the next turn; the running one is not changed.');
  // Rebuilt only when it changed, so a focused "Check again" stays.
  const noteKey = JSON.stringify([notes, data.provider, providerTitle(provider(data.provider)), state.providers.some(canRun)]);
  if (note.dataset.key !== noteKey) {
    note.dataset.key = noteKey;
    const hint = el('span', 'provider-hint');
    providerHint(hint, data.provider, null, refresh);
    note.replaceChildren(notes.join(' '));
    if (!hint.hidden) note.append(notes.length ? ' ' : '', hint);
    note.hidden = !notes.length && hint.hidden;
  }
  const described = !note.hidden;
  const providers = JSON.stringify([data.id, data.provider, state.providers.map(p => [p.name, providerTitle(p)]), described]);
  const choice = box.querySelector('[data-control=provider]');
  if (!(choice && (choice.contains(document.activeElement) || choice.dataset.built === providers || setupBusy(data.id, 'provider')))) {
    const control = buildProviderControl(data, described);
    control.dataset.built = providers;
    if (choice) choice.replaceWith(control); else box.prepend(control);
  }
  for (const key of ['model', 'effort']) {
    const p = provider(data.provider);
    const items = key === 'model' ? p.models.map(m => [m.value, m.label]) : p.efforts.map(e => [e, e]);
    const extras = key === 'model' ? [data.resolved, p.models_note] : [];
    const built = JSON.stringify([data.id, data.own[key], data.inherited[key], items, extras, described]);
    const current = box.querySelector(`[data-control=${key}]`);
    if (current && current.contains(document.activeElement)) { syncControl(current, data, key); continue; }
    if (current && (current.dataset.built === built || setupBusy(data.id, key))) continue;  // keep a pick on its way
    const control = buildControl(data, key, items, described);
    control.dataset.built = built;
    if (current) current.replaceWith(control); else box.append(control);
  }
}

// The setup's provider: every supported one, those that cannot run here disabled with the
// reason. Another one moves the agent (moveAgent).
function buildProviderControl(data, described) {
  const wrap = el('label', 'setting'), select = el('select', 'input compact');
  wrap.dataset.control = 'provider';
  select.dataset.setup = 'provider';
  if (described) select.setAttribute('aria-describedby', 'setupNote');
  const names = state.providers.map(p => p.name);
  if (!names.includes(data.provider)) names.push(data.provider);
  select.replaceChildren(...names.map(name => {
    const p = provider(name), option = el('option', '', canRun(p) ? providerLabel(name) : `${providerLabel(name)} (not available)`);
    option.value = name;
    option.disabled = !canRun(p) && name !== data.provider;
    option.title = providerTitle(p);
    return option;
  }));
  select.value = data.provider;
  select.setAttribute('aria-label', `Provider of ${data.id}`);
  select.title = `The agent CLI that the turns of ${data.id} run on`;
  // Sent once the choice rests (arrow keys on a closed list change it at every step); a choice
  // still settling when the view changes is dropped (flushSetup), never sent.
  select.onchange = () => {
    const id = data.id, slot = setupSlot(id, 'provider'), value = select.value;
    clearTimeout(pendingSetup.get(slot)?.timer);
    pendingSetup.delete(slot);
    // the provider it is on now: a focused control is not rebuilt after a move
    if (value === (setupData?.id === id ? setupData.provider : data.provider)) return;
    const timer = setTimeout(() => { pendingSetup.delete(slot); moveAgent(id, value); }, SETUP_SETTLE_MS);
    pendingSetup.set(slot, { timer, save: () => pendingSetup.delete(slot) });
  };
  wrap.append(el('span', 'key', 'provider'), select);
  return wrap;
}

// Moves an agent (or the Maestro before its first message) to another provider. A move that
// starts its conversation anew is confirmed first, as archiving is; until then, and when it is
// cancelled, the choice shows the current provider.
async function moveAgent(id, target) {
  const url = `/api/agents/${encodeURIComponent(id)}/model`;
  // No second move while one is on its way: the choice is disabled until moved() redraws it.
  const send = body => {
    const control = setupData?.id === id && $('setup')?.querySelector('[data-setup=provider]');
    if (control) control.disabled = true;
    return setupRequest(id, 'provider', () => call(url, body));
  };
  let reply = null;
  try { reply = await send({ provider: target }); }
  catch (error) { toast(error.message, true); }
  if (reply?.confirm) {
    confirmDialog({
      title: `Move ${id} to ${providerLabel(target)}?`, text: `${reply.confirm}.`, ok: 'Move',
      action: async () => {
        try { moved(id, await send({ provider: target, confirm: true })); }
        catch (error) { moved(id, null); throw error; }
      },
    });
    reply = null;
  }
  moved(id, reply);
}

// After a move (`setup`: the agent's new setup) or none: the panel shows the provider it is on.
function moved(id, setup) {
  if (setup) {
    toast(`${id} runs on ${providerLabel(setup.provider)} from its next turn`);
    if (setupData?.id === id) {
      setupData = { ...setupData, provider: setup.provider, effective: setup.effective, inherited: setup.inherited,
        own: { model: setup.model_override, effort: setup.effort_override }, session: Boolean(setup.session_id),
        cacheHint: setup.cache_hint, resolved: null };
    }
  }
  if (setupData?.id !== id) { refresh(); return; }
  for (const control of $('setup').querySelectorAll('[data-control]')) delete control.dataset.built;
  const select = $('setup').querySelector('[data-setup=provider]');
  if (select) { select.value = setupData.provider; select.disabled = false; }
  renderSetup(setupData);
  refresh();
}

// A request that changes the setup: answers of /api/state that started before it ends leave
// the controls alone (setupFresh), and refreshes keep the pick on its way (setupBusy).
async function setupRequest(id, key, request) {
  const slot = setupSlot(id, key);
  savingSetup.set(slot, (savingSetup.get(slot) || 0) + 1);
  bumpSetup(id);
  try { return await request(); }
  finally {
    const left = savingSetup.get(slot) - 1;
    if (left > 0) savingSetup.set(slot, left); else savingSetup.delete(slot);
    bumpSetup(id);
  }
}

function describe(select, data, key) {
  const own = data.own[key], label = settingLabel(key), inherit = inherits(data.inherited[key]);
  select.setAttribute('aria-label', `${label} of ${data.id}, ${own ? 'set on the agent' : 'inherited'}`);
  select.title = own ? `${label} set on this agent; “inherit” falls back to ${inherit}`
    : `${label} inherited from the settings; pick one to set it on this agent`;
  select.options[0].textContent = `inherit (${inherit})`;
}

function markOwn(wrap, own) {
  wrap.classList.toggle('own', Boolean(own));
  wrap.querySelector('.mark')?.remove();
  if (own) wrap.insertBefore(el('span', 'mark', 'own'), wrap.querySelector('.extra'));
}

// After the model: the model the last run actually used, and why the list may be incomplete.
function markExtras(wrap, data, key) {
  for (const node of wrap.querySelectorAll('.extra')) node.remove();
  if (key !== 'model') return;
  if (data.resolved) {
    const node = el('span', 'extra resolved mono', `→ ${data.resolved}`);
    node.title = 'Model of the last run, as reported by the CLI';
    wrap.append(node);
  }
  const note = provider(data.provider).models_note;
  if (note) wrap.append(el('span', 'extra models-note', note));
}

function buildControl(data, key, items, described) {
  const own = data.own[key], wrap = el('label', 'setting'), select = el('select', 'input compact');
  wrap.dataset.control = key;
  select.dataset.setup = key;
  if (described) select.setAttribute('aria-describedby', 'setupNote');
  const list = [...items];
  if (own && !list.some(([value]) => value === own)) list.push([own, own]);
  options(select, [['', ''], ...list, ...(key === 'model' ? [[OTHER, 'other…']] : [])], own || '');
  describe(select, data, key);
  select.onchange = () => {
    const id = data.id, slot = setupSlot(id, key);
    clearTimeout(pendingSetup.get(slot)?.timer);
    pendingSetup.delete(slot);
    if (select.value === OTHER) { editModel(select, data); return; }
    const value = select.value || null;
    const save = keepalive => { pendingSetup.delete(slot); saveSetup(id, key, value, keepalive); };
    pendingSetup.set(slot, { timer: setTimeout(save, SETUP_SETTLE_MS), save });
  };
  wrap.append(el('span', 'key', key), select);
  markExtras(wrap, data, key);
  markOwn(wrap, own);
  return wrap;
}

// Brings a focused control up to date without replacing it (that would close an open list).
function syncControl(wrap, data, key) {
  const select = wrap.querySelector('select');
  if (!select || !select.isConnected) return;  // a name is being typed: leave it alone
  const own = data.own[key];
  describe(select, data, key);
  markExtras(wrap, data, key);
  markOwn(wrap, own);
  if (setupBusy(data.id, key)) return;  // the user's own pick is on its way
  if (own && ![...select.options].some(o => o.value === own)) {
    const label = key === 'model' ? modelLabel(provider(data.provider), own) : own;
    select.add(new Option(label, own), key === 'model' ? select.options[select.length - 1] : null);
  }
  select.value = own || '';
}

// "other…": an input for any model name (the providers accept names they do not list). Only
// Enter sets it; Escape or leaving the field cancels, so a half-typed name is never stored.
function editModel(select, data) {
  const id = data.id, own = data.own.model, input = el('input', 'input compact mono'), list = el('datalist');
  list.id = 'setupModels';
  list.append(...modelOptions(provider(data.provider)));
  input.setAttribute('list', list.id); input.autocomplete = 'off'; input.spellcheck = false;
  input.dataset.setup = 'model'; input.value = own || ''; input.placeholder = 'model name';
  input.setAttribute('aria-label', `Model of ${id}: type a name, Enter sets it, Escape cancels`);
  let done = false;
  const finish = (save, refocus) => {
    if (done) return;
    done = true;
    const value = input.value.trim();
    if (save && value && value !== own) {
      if (![...select.options].some(o => o.value === value)) {
        select.add(new Option(modelLabel(provider(data.provider), value), value), select.options[select.length - 1]);
      }
      select.value = value;
      saveSetup(id, 'model', value);
    } else {
      select.value = own || '';
    }
    if (input.isConnected) { input.replaceWith(select); list.remove(); }
    if (refocus) select.focus();
    // a refresh that came in meanwhile may have left the control behind
    else if (setupData?.id === id) setTimeout(() => renderSetup(setupData));
  };
  input.onkeydown = event => {
    if (event.key === 'Enter') { event.preventDefault(); finish(true, true); }
    if (event.key === 'Escape') { event.preventDefault(); finish(false, true); }
  };
  input.onblur = () => finish(false, false);
  select.replaceWith(input, list);
  input.focus(); input.select();
}

async function saveSetup(id, key, value, keepalive) {
  const slot = setupSlot(id, key);
  savingSetup.set(slot, (savingSetup.get(slot) || 0) + 1);
  bumpSetup(id);
  let failed = false;
  try {
    const result = await call(`/api/agents/${encodeURIComponent(id)}/model`, { [key]: value }, keepalive);
    const now = result.effective[key] || 'CLI default';
    toast(value ? `${settingLabel(key)} of ${id}: ${now}, from its next turn` : `${settingLabel(key)} of ${id} inherited again: ${now}`);
    if (setupData?.id === id) {
      setupData = { ...setupData, effective: result.effective, inherited: result.inherited,
        own: { model: result.model_override, effort: result.effort_override } };
    }
  } catch (error) {
    failed = true;
    toast(error.message, true);
  } finally {
    const left = savingSetup.get(slot) - 1;
    if (left > 0) savingSetup.set(slot, left); else savingSetup.delete(slot);
    bumpSetup(id);
  }
  if (setupData?.id !== id) return;
  const control = $('setup')?.querySelector(`[data-control=${key}]`);
  if (failed && control) delete control.dataset.built;  // show the stored value again
  renderSetup(setupData);
  refresh();
}

// -- capabilities of the selected agent ---------------------------------------
// Named extra tool sets a turn can have (state.capabilities). Per name the last level that
// says something wins: default, global, project, role, the agent's own; a role's "off" is
// final. A server older than this page sends none of them: then nothing of this is shown.

// A setting as the inherit / on / off choice ('' is inherit), and back.
const triValue = value => (value === true ? 'on' : value === false ? 'off' : '');
const triState = value => (value === 'on' ? true : value === 'off' ? false : null);
const onOff = value => (value ? 'on' : 'off');
const capabilityLabel = name => (state.capabilities || []).find(c => c.name === name)?.label || name;
// The items of an agent's breakdown ({on, items, error}); none from an older server.
const capabilityItems = holder => (Array.isArray(holder?.capabilities?.items) ? holder.capabilities.items : []);
// The answer to the last change, kept across redraws: {id, text, error, items}. Dropped when
// the view is built anew (buildView), for another agent, and on the next answer; a refusal also
// once the agent's breakdown is no longer the one it was refused against (`items`), the hint of
// a running turn once no turn runs.
let capabilityNote = null;

// One line per capability in the Capabilities group of the agent's settings and usage, rebuilt
// when it changed. A poll leaves a line alone
// while the user is on its choice or a choice of it is on its way; `own`: the capability whose
// save has just answered, whose line is redrawn even while focused (the answer shows at once).
function renderCapabilitySetup(box, data, own) {
  const items = capabilityItems(data), error = data?.capabilities?.error || null;
  const current = capabilityNote, seen = JSON.stringify(items);
  if (current && (current.id !== data?.id || (current.error ? current.items !== seen : !data.running))) capabilityNote = null;
  const note = capabilityNote;
  const key = JSON.stringify([data?.id, data?.role, items, error, note]);
  if (box.dataset.key === key) return;
  const before = new Map([...box.querySelectorAll('[data-control]')].map(line => [line.dataset.control, line]));
  let kept = false, refocus = null;
  const lines = items.map(item => {
    const slot = `cap:${item.name}`, old = before.get(slot), focused = Boolean(old?.contains(document.activeElement));
    if (old && (setupBusy(data.id, slot) || (focused && item.name !== own))) { kept = true; return old; }
    const line = capabilityLine(data, item);
    if (focused) refocus = line.querySelector('select');
    return line;
  });
  const notes = [[error, true], [note?.text, note?.error]].filter(([text]) => text)
    .map(([text, failed]) => el('div', `cap-note${failed ? ' error' : ''}`, text));
  placeChildren(box, [...lines, ...notes]);
  box.hidden = !box.childElementCount;
  // a line left alone is redrawn by a later pass (focusout, the next poll)
  if (kept) delete box.dataset.key; else box.dataset.key = key;
  refocus?.focus();
}

function capabilityLine(data, item) {
  const line = el('label', `setting cap-line${item.override != null ? ' own' : ''}`), select = el('select', 'input compact');
  line.dataset.control = `cap:${item.name}`;
  // what "inherit" gives, known when the agent has no setting of its own
  const inherits = item.override == null ? ` (${item.state === 'off' ? 'off' : 'on'})` : '';
  options(select, [['', `inherit${inherits}`], ['on', 'on'], ['off', 'off']], triValue(item.override));
  const blocked = item.final ? `off for role ${data.role || 'of this agent'}: its own setting cannot turn it on` : '';
  select.options[1].disabled = Boolean(item.final);
  select.dataset.setup = `cap:${item.name}`;
  select.setAttribute('aria-label', `${item.label || item.name} for ${data.id}`);
  select.title = blocked || 'Its own setting; “inherit” takes the role’s, project’s or global one';
  select.onchange = () => {
    const id = data.id, slot = setupSlot(id, `cap:${item.name}`), value = triState(select.value);
    clearTimeout(pendingSetup.get(slot)?.timer);
    const save = keepalive => { pendingSetup.delete(slot); saveCapability(id, item, value, keepalive); };
    pendingSetup.set(slot, { timer: setTimeout(save, SETUP_SETTLE_MS), save });
  };
  line.append(el('span', 'key', item.label || item.name), select, el('span', `cap-state ${item.state}`, item.state),
    el('span', 'cap-source', `from ${item.source === 'agent' ? 'its own setting' : item.source}`));
  const note = item.note || blocked;
  if (note) line.append(el('span', 'cap-note', `· ${note}`));
  return line;
}

// Puts `nodes` into `parent` in this order without taking out one that is there already (a kept
// line: a focused select keeps its focus and its open list); the others go, the new ones are
// inserted around it. The kept ones must already be in this order.
function placeChildren(parent, nodes) {
  const keep = new Set(nodes);
  for (const child of [...parent.children]) if (!keep.has(child)) child.remove();
  nodes.forEach((node, i) => { if (parent.children[i] !== node) parent.insertBefore(node, parent.children[i] || null); });
}

async function saveCapability(id, item, value, keepalive) {
  const label = item.label || item.name;
  try {
    const reply = await setupRequest(id, `cap:${item.name}`,
      () => call(`/api/agents/${encodeURIComponent(id)}/capabilities`, { [item.name]: value }, keepalive));
    const now = capabilityItems(reply).find(i => i.name === item.name)?.state || (value === null ? 'inherited' : onOff(value));
    toast(`${label} of ${id}: ${now}, from its next turn`);
    capabilityNote = reply.running ? { id, text: 'A turn is running: the change applies from the next one.' } : null;
    if (setupData?.id === id) {
      setupData = { ...setupData, capabilities: reply.capabilities, running: setupData.running || Boolean(reply.running) };
    }
  } catch (error) {
    capabilityNote = { id, text: error.message, error: true, items: JSON.stringify(capabilityItems(setupData)) };
  }
  if (setupData?.id !== id) return;
  const box = $('setupCaps');
  if (box) delete box.dataset.key;  // after a refusal: the stored value again
  renderSetup(setupData);
  if (box) renderCapabilitySetup(box, setupData, item.name);  // also while its choice has the focus
  refresh();
}

function renderQueue(agent) {
  const queue = $('queue'), items = (agent && agent.queue) || [];
  // `queue` may be capped; `queued_runs` counts every active turn, the running one too.
  const waiting = items.length && Math.max(agent.queued_runs - (agent.status === 'running' ? 1 : 0), items.length);
  // Rebuilt only when it changed, so a focused Edit/Withdraw button keeps its focus.
  const key = JSON.stringify([waiting, items]);
  if (queue.dataset.key === key) return;
  queue.dataset.key = key;
  queue.hidden = !items.length;
  queue.replaceChildren();
  if (!items.length) return;
  queue.append(el('div', 'queue-head', `Queued (${waiting})`));
  for (const run of items) {
    const row = el('div', `queued ${run.kind}`);
    row.append(el('span', 'kind', run.kind), el('span', 'from', senderOf(run)), el('span', 'when', clock(run.created_at)),
      el('span', 'preview', run.prompt.replace(/\s+/g, ' ')));
    row.title = `#${run.id}: ${run.prompt}`;
    // A notification's text is written when it starts: nothing to edit or withdraw yet.
    // A compaction can be withdrawn, not edited.
    if (run.kind === 'message' || run.kind === 'compact') {
      const actions = el('span', 'actions');
      if (run.kind === 'message') actions.append(button('ghost icon', 'pencil', null, () => editQueued(run), `Edit queued message #${run.id}`));
      actions.append(button('ghost icon', 'x', null, () => withdrawQueued(run), `Withdraw queued ${run.kind === 'compact' ? 'compaction' : 'message'} #${run.id}`));
      row.append(actions);
    }
    queue.append(row);
  }
  if (waiting > items.length) queue.append(el('div', 'queued more', `+${waiting - items.length} more`));
}

function appendEvents(events) {
  const log = $('log'), thread = $('thread');
  const pinned = log.scrollHeight - log.scrollTop - log.clientHeight < 140;
  for (const event of events) {
    lastEvent = Math.max(lastEvent, event.id);
    if (['tool', 'tool_result', 'info'].includes(event.kind)) {
      if (!toolGroup) {
        toolGroup = el('details', 'tools');
        const summary = el('summary');
        summary.append(icon('right'), el('span', 'count'), el('span', 'last'));
        toolGroup.append(summary);
        thread.append(toolGroup);
      }
      toolGroup.append(el('div', `step mono ${event.kind}`, event.text));
      const steps = toolGroup.querySelectorAll('.step').length;
      toolGroup.querySelector('.count').textContent = `${steps} step${steps === 1 ? '' : 's'}`;
      toolGroup.querySelector('.last').textContent = event.text.slice(0, 120);
      continue;
    }
    toolGroup = null;
    const kind = { prompt: 'user', error: 'error', notification: 'system' }[event.kind] || 'reply';
    const message = el('div', `msg ${kind}`), body = el('div', 'body');
    if (kind === 'reply') body.append(markdown(event.text)); else body.textContent = event.text;
    const when = kind === 'system' ? `notification · ${clock(event.ts)}` : clock(event.ts);
    message.append(el('div', 'when', when), body);
    if (window.BoardView && kind !== 'error') BoardView.messageAction(message, event, selected);
    thread.append(message);
  }
  if (events.length && pinned) log.scrollTop = log.scrollHeight;
}

async function sendMessage(message) {
  let result;
  if (selected === ORCH) result = await call('/api/orchestrator', { message });
  else if (selected.startsWith('lead:'))
    result = await call(`/api/projects/${encodeURIComponent(selected.slice(5))}/lead`, { message });
  else result = await call(`/api/agents/${encodeURIComponent(selected)}/messages`, { message });
  if (result.note) toast(result.note, false, 12000);
  if (result.agent_id !== selected) {  // a lead that was just created: keep the view, adopt its id
    selected = result.agent_id; shown = selected; location.hash = encodeURIComponent(selected);
  }
  await refresh();
}

async function editQueued(run) {
  const dialog = $('editDialog'), text = dialog.querySelector('[name=message]');
  let full;
  try { full = await call(`/api/runs/${run.id}`); } catch (error) { toast(error.message, true); return; }
  dialog.querySelector('[data-run]').textContent = `#${run.id}`;
  openDialog(dialog, async data => {
    await call(`/api/runs/${run.id}/edit`, { message: data.get('message') });
    toast('Queued message updated'); await refresh();
  });
  text.value = full.prompt; text.focus();
}

function withdrawQueued(run) {
  const what = run.kind === 'compact' ? 'compaction' : 'message';
  confirmDialog({
    title: `Withdraw queued ${what} #${run.id}?`,
    text: `It never runs; turns that wait for it are skipped. “${run.prompt.replace(/\s+/g, ' ').slice(0, 200)}”`,
    ok: 'Withdraw',
    action: async () => {
      await call(`/api/runs/${run.id}/withdraw`, {});
      toast(`Queued ${what} withdrawn`); await refresh();
    },
  });
}

function compactAgent(id) {
  const dialog = $('compactDialog');
  dialog.querySelector('[data-agent]').textContent = id;
  dialog.querySelector('[data-context]').textContent = shownAgent?.id === id ? contextTitle(shownAgent.context) : '';
  openDialog(dialog, async data => {
    await call(`/api/agents/${encodeURIComponent(id)}/compact`, { instructions: data.get('instructions') });
    toast('Compaction queued'); await refresh();
  });
  dialog.querySelector('[name=instructions]').focus();
}

async function stopAgent() {
  try { await call(`/api/agents/${encodeURIComponent(selected)}/stop`, {}); toast('Stopped'); await refresh(); }
  catch (error) { toast(error.message, true); }
}

function removeAgent(id = selected, branch = undefined) {
  if (branch === undefined) branch = shownAgent?.id === id ? shownAgent.branch : findArchived(id)?.branch;
  confirmDialog({
    title: `Delete ${id} for good?`,
    text: branch
      ? 'Its record, conversation and logs are deleted, and its worktree too: uncommitted work in it is lost. This cannot be undone.'
      : 'Its record, conversation and logs are deleted. This cannot be undone.',
    option: branch ? `Also delete branch ${branch}` : null,
    ok: 'Delete',
    action: async option => {
      await call(`/api/agents/${encodeURIComponent(id)}/remove`, { delete_branch: option });
      toast('Agent deleted');
      if (selected === id) select(ARCHIVE); else await refresh();
    },
  });
}

async function archiveAgent(id) {
  try {
    const result = await call(`/api/agents/${encodeURIComponent(id)}/archive`, {});
    if (result.confirm) {
      confirmDialog({
        title: `Archive ${id} with unmerged work?`,
        text: `${result.confirm}. Archiving keeps all of it (branch, worktree, conversation); it only hides the agent.`,
        ok: 'Archive anyway',
        action: async () => { await call(`/api/agents/${encodeURIComponent(id)}/archive`, { confirm: true }); archived(id); },
      });
      return;
    }
    archived(id);
  } catch (error) { toast(error.message, true); }
}

function archived(id) {
  toast(`${id} archived; restore it from the Archive`);
  refresh();
}

async function restoreAgent(id) {
  try { await call(`/api/agents/${encodeURIComponent(id)}/restore`, {}); toast(`${id} restored`); }
  catch (error) { toast(error.message, true); }
  archiveKey = ''; await refresh();
}

function archiveSafe(project) {
  confirmDialog({
    title: `Archive finished agents of ${project.name}?`,
    text: 'Every agent that is not working and whose work is safe: no worktree of its own, or its branch merged into '
      + `${project.base_branch} and no uncommitted changes. The project lead stays. Archived agents can be restored.`,
    ok: 'Archive',
    action: async () => {
      const result = await call(`/api/projects/${encodeURIComponent(project.name)}/archive`, {});
      const kept = Object.keys(result.kept).length;
      toast(`${plural(result.archived.length, 'agent')} archived${kept ? `; ${kept} kept with unmerged work` : ''}`, false, kept ? 6000 : 0);
      await refresh();
    },
  });
}

function removeProject(project) {
  const url = `/api/projects/${encodeURIComponent(project.name)}/remove`;
  const removed = async result => {
    const items = result.board_items.length, agents = result.agents.length;
    const parts = [items && plural(items, 'board item'), agents && plural(agents, 'archived agent')].filter(Boolean);
    toast(`Project removed${parts.length ? ` with ${parts.join(' and ')}` : ''}`); await refresh();
  };
  confirmDialog({
    title: `Remove project ${project.name}?`,
    text: 'The registration, its settings, board items and decisions are removed; the repository and its branches are not touched. '
      + 'Agents that are not archived must be archived first, and archived ones with unmerged or uncommitted work deleted by hand.',
    ok: 'Remove',
    action: async () => {
      const result = await call(url, {});
      if (!result.confirm) { await removed(result); return; }
      // Archived agents: a second confirmation names them; they are deleted with the project.
      setTimeout(() => confirmDialog({
        title: `Delete the archived agents of ${project.name}?`,
        text: `${result.confirm}.`,
        ok: 'Remove with them',
        action: async () => removed(await call(url, { confirm: result.agents })),
      }));
    },
  });
}

// -- archive -----------------------------------------------------------------

async function renderArchive() {
  if (shown !== ARCHIVE) {
    const page = el('div', 'archive-view'), head = el('div', 'top-bar'), who = el('div', 'who');
    const face = avatar('archive'); face.id = 'face';
    who.append(el('h2', '', 'Archive'), el('div', 'setup-note',
      'Archived agents are hidden from the lists; their conversation, branch and worktree are kept. '
      + 'A message to one restores it. Only here can an agent be deleted for good.'));
    head.append(face, who);
    const list = el('div', 'archive-list'); list.id = 'archiveList';
    page.append(head, list);
    $('view').replaceChildren(page);
    shown = ARCHIVE; archiveKey = '';
  }
  const data = await call('/api/archive');
  if (selected !== ARCHIVE) return;
  archiveList = data.agents;
  const key = JSON.stringify(archiveList);
  if (key === archiveKey) return;  // unchanged: keep the buttons (and their focus)
  archiveKey = key;
  const list = $('archiveList');
  list.replaceChildren();
  if (!archiveList.length) { list.append(el('div', 'empty-note', 'Nothing is archived.')); return; }
  for (const name of [...new Set(archiveList.map(agent => agent.project))].sort()) {
    list.append(el('h4', 'archive-project', name));
    for (const agent of archiveList.filter(a => a.project === name)) {
      const row = el('div', 'archived-row'), label = el('button', 'label');
      label.type = 'button'; label.onclick = () => select(agent.id);
      label.title = 'Open its conversation';
      const now = stateOf(agent);
      const when = `${new Date(agent.archived_at).toLocaleString()}${agent.archived_how === 'auto' ? ' · automatically' : ''}`;
      label.append(el('span', 'name', agent.id),
        el('span', 'sub', [agent.role, now.label, agent.branch, `archived ${when}`].filter(Boolean).join(' · ')));
      row.append(avatar(agent.provider, now.cls), label,
        button('ghost', 'restore', 'Restore', () => restoreAgent(agent.id)),
        button('ghost icon', 'trash', '', () => removeAgent(agent.id, agent.branch), `Delete ${agent.id} for good`));
      list.append(row);
    }
  }
}

// -- cost --------------------------------------------------------------------
// The spend of the recorded runs and the budgets (/api/cost): loaded when the view is opened,
// when one of its choices changes and on Refresh; never with /api/state. Read-only: budgets
// are set with the command (`budget set`). Every text goes in as textContent, the chart's too.
// The page groups by project, model, role or agent (the chart stands for "by day") over a
// range of local days, the last 30 by default; the chart stacks each day's spend by group.
const COST_GROUPS = [['project', 'Project'], ['model', 'Model'], ['role', 'Role'], ['agent', 'Agent']];
const COST_RANGES = [['7', 'Last 7 days'], ['30', 'Last 30 days'], ['90', 'Last 90 days'], ['all', 'All time'], ['custom', 'Custom']];
const COST_MEASURES = [['cost', 'Cost'], ['tokens', 'Tokens']];
const COST_SERIES_MAX = 8;  // the chart's groups; the rest are stacked as one 'other'
const COST_PERIODS = { day: 'today', month: 'this month', total: 'in total' };
const BUDGET_STATES = { ok: 'ok', warning: 'warning', reached: 'reached' };
let costChoice = { by: 'project', range: '30', since: '', until: '', project: '', measure: 'cost' };
let costTicket = 0, costData = null;

function costUrl(choice) {
  const query = new URLSearchParams({ by: choice.by });
  if (choice.since) query.set('since', choice.since);
  if (choice.until) query.set('until', choice.until);
  if (choice.project) query.set('project', choice.project);
  return `/api/cost?${query}`;
}
function localDayText(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}
// The from–to of a range preset: the last `preset` local days, today included; 'all': no bounds.
function costRange(preset, today) {
  if (!/^\d+$/.test(preset)) return { since: '', until: '' };
  const from = new Date(today.getFullYear(), today.getMonth(), today.getDate() - Number(preset) + 1);
  return { since: localDayText(from), until: localDayText(today) };
}
// A cost, or n/a when none was reported (Codex reports none): never $0.00 for that.
function moneyText(value) {
  return typeof value === 'number' ? `$${value.toFixed(2)}` : 'n/a';
}
// A row's cost, with * when some of its turns reported none.
function costCell(row) {
  return moneyText(row.cost_usd) + (row.unpriced && typeof row.cost_usd === 'number' ? '*' : '');
}
function costNotes(report) {
  const notes = ['Recorded usage: turns run by very old versions may have no record.'];
  if (report.unpriced) {
    notes.push(`* ${plural(report.unpriced, 'turn')} reported no cost (Codex reports none): their tokens are counted, `
      + 'their cost is not in the figures; n/a: no turn of the row reported one.');
  }
  if (report.rows.some(row => row.removed)) {
    notes.push('Removed agents: what agents deleted for good had spent; their turns are not kept. It has no dates, so the chart leaves it out.');
  }
  if (report.removed_left_out) notes.push('What removed agents had spent has no dates: left out when a start or end day is set.');
  return notes;
}
function allTokens(counts) {
  return counts.in + counts.out + counts.cache_read + counts.cache_write;
}
// The chart's data: every day of the range, each with one part per series (the top
// COST_SERIES_MAX groups by the measure over the range, then 'other'). A part's cost is null
// when none of its turns reported one: it adds no height, and the day is marked as unpriced.
function costChartData(report, measure) {
  const sums = new Map();
  for (const cells of Object.values(report.series || {})) {
    for (const [label, cell] of Object.entries(cells)) {
      const sum = sums.get(label) || { cost: 0, tokens: 0 };
      sum.cost += cell.cost_usd || 0; sum.tokens += allTokens(cell.tokens);
      sums.set(label, sum);
    }
  }
  const key = measure === 'tokens' ? ['tokens', 'cost'] : ['cost', 'tokens'];
  const ranked = [...sums].sort(([a, x], [b, y]) => y[key[0]] - x[key[0]] || y[key[1]] - x[key[1]] || a.localeCompare(b));
  const names = ranked.slice(0, COST_SERIES_MAX).map(([label]) => label);
  if (ranked.length > COST_SERIES_MAX) names.push(`other (${ranked.length - COST_SERIES_MAX} more)`);
  const index = new Map(ranked.map(([label], i) => [label, Math.min(i, COST_SERIES_MAX)]));
  let max = 0;
  const days = (report.days || []).map(day => {
    const parts = new Map();
    for (const [label, cell] of Object.entries((report.series || {})[day] || {})) {
      const series = index.get(label);
      const part = parts.get(series) || { series, name: names[series], cost: null, tokens: 0, turns: 0, unpriced: 0 };
      if (typeof cell.cost_usd === 'number') part.cost = (part.cost || 0) + cell.cost_usd;
      part.tokens += allTokens(cell.tokens); part.turns += cell.turns; part.unpriced += cell.unpriced;
      parts.set(series, part);
    }
    const list = [...parts.values()].sort((a, b) => a.series - b.series);
    for (const part of list) part.value = measure === 'tokens' ? part.tokens : part.cost || 0;
    const value = list.reduce((sum, part) => sum + part.value, 0);
    max = Math.max(max, value);
    return { day, parts: list, value, unpriced: list.reduce((sum, part) => sum + part.unpriced, 0) };
  });
  return { names, days, max };
}
function costPartTitle(day, part) {
  const cost = part.cost === null ? 'cost n/a' : moneyText(part.cost) + (part.unpriced ? '*' : '');
  return `${day} · ${part.name}: ${cost} · ${count(part.tokens)} tokens · ${plural(part.turns, 'turn')}`;
}
function svgNode(tag, attrs, text) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [name, value] of Object.entries(attrs || {})) node.setAttribute(name, String(value));
  if (text !== undefined) node.textContent = text;
  return node;
}
// Stacked bars of the spend per local day, coloured by series (CSS classes on the theme's
// colours), with a legend; a hover title per part. Unpriced turns are marked, never shown as $0.
function costChart(report, measure) {
  const box = el('div', 'cost-chart');
  const data = costChartData(report, measure);
  // nothing to draw: no day of the range has dated usage (priced, or turns without a cost)
  const used = day => day.value > 0 || (measure !== 'tokens' && day.unpriced > 0);
  if (!data.days.some(used)) { box.append(el('div', 'empty-note', 'No dated spend in this range.')); return box; }
  const width = 720, height = 200, left = 52, right = 8, top = 10, bottom = 22;
  const plotW = width - left - right, plotH = height - top - bottom, base = top + plotH;
  const max = data.max || (measure === 'tokens' ? 1000 : 1);
  const axis = value => measure === 'tokens' ? count(Math.round(value)) : moneyText(value);
  const svg = svgNode('svg', { viewBox: `0 0 ${width} ${height}`, role: 'img', class: 'cost-svg' });
  svg.append(svgNode('title', {}, `${measure === 'tokens' ? 'Tokens' : 'Cost'} per day, ${data.days[0].day} to ${data.days.at(-1).day}`));
  for (const share of [0, 0.5, 1]) {
    const y = base - share * plotH;
    svg.append(svgNode('line', { x1: left, x2: width - right, y1: y, y2: y, class: 'cost-grid' }),
      svgNode('text', { x: left - 6, y: y + 3, 'text-anchor': 'end' }, axis(max * share)));
  }
  const slot = plotW / data.days.length, barW = Math.max(1, slot * 0.72), step = Math.ceil(data.days.length / 8);
  data.days.forEach(({ day, parts, value, unpriced }, i) => {
    const x = left + i * slot + (slot - barW) / 2;
    const hit = svgNode('rect', { x: left + i * slot, y: top, width: slot, height: plotH, class: 'cost-hit' });
    const priced = parts.some(part => part.cost !== null);
    const sum = !parts.length ? 'nothing recorded' : measure === 'tokens' ? `${count(value)} tokens`
      : priced ? moneyText(value) + (unpriced ? '*' : '') : 'no reported cost';  // *: as in the table
    hit.append(svgNode('title', {}, `${day}: ${sum}`));
    svg.append(hit);
    let y = base;
    for (const part of parts) {
      const h = part.value / max * plotH;
      if (h <= 0) continue;
      y -= h;
      const rect = svgNode('rect', { x, y, width: barW, height: h, class: `cost-s${part.series}` });
      rect.append(svgNode('title', {}, costPartTitle(day, part)));
      svg.append(rect);
    }
    if (measure !== 'tokens' && unpriced) {
      const mark = svgNode('circle', { cx: x + barW / 2, cy: y - 4, r: 2.5, class: 'cost-unpriced' });
      mark.append(svgNode('title', {}, `${day}: ${plural(unpriced, 'turn')} reported no cost (Codex reports none)`
        + `; ${parts.filter(part => part.unpriced).map(part => costPartTitle(day, part)).join('; ')}`));
      svg.append(mark);
    }
    if (i % step === 0) svg.append(svgNode('text', { x: left + i * slot + slot / 2, y: height - 6, 'text-anchor': 'middle' }, day.slice(5)));
  });
  const legend = el('div', 'cost-legend');
  data.names.forEach((name, i) => {
    const item = el('span', 'cost-key');
    item.append(el('span', `cost-swatch cost-s${i}`), name);
    legend.append(item);
  });
  if (measure !== 'tokens' && data.days.some(day => day.unpriced)) {
    const item = el('span', 'cost-key');
    item.append(el('span', 'cost-swatch cost-unpriced'), 'turns without a reported cost');
    legend.append(item);
  }
  const plot = el('div', 'cost-plot');  // scrolls sideways when the page is narrower than the chart
  plot.append(svg);
  box.append(plot, legend);
  return box;
}
function costTable(report) {
  const table = el('table', 'cost-table'), head = el('tr');
  const first = { project: 'Project', day: 'Day', agent: 'Agent', model: 'Model', role: 'Role' }[report.by] || '';
  for (const name of [first, 'Turns', 'Prompt', 'Output', 'Cost']) head.append(el('th', '', name));
  table.append(head);
  const total = { ...report.total, label: 'Total' };
  for (const row of [...report.rows, total]) {
    const line = el('tr', row === total ? 'total' : row.removed ? 'removed' : '');
    const prompt = row.tokens.in + row.tokens.cache_read + row.tokens.cache_write;
    line.append(el('td', '', row.label), el('td', 'num', row.turns === null ? '–' : String(row.turns)),
      el('td', 'num', count(prompt)), el('td', 'num', count(row.tokens.out)), el('td', 'num', costCell(row)));
    table.append(line);
  }
  return table;
}
function budgetText(budget) {
  const used = typeof budget.percent === 'number' ? ` (${budget.percent} %)` : '';
  return `${budget.project || 'Global'}: ${moneyText(budget.spent_usd)} of ${moneyText(budget.amount_usd)}`
    + ` ${COST_PERIODS[budget.period] || budget.period}${used} · warns at ${budget.warn_at} %`
    + ` · hard stop ${budget.hard_stop ? 'on' : 'off'}`;
}
function budgetList(budgets) {
  const box = el('div', 'budgets');
  if (!budgets.length) {
    box.append(el('div', 'empty-note', `No budgets. \`${CLI} budget set AMOUNT [-p PROJECT]\` sets one.`));
    return box;
  }
  for (const budget of budgets) {
    const known = Object.hasOwn(BUDGET_STATES, budget.state);
    const row = el('div', 'budget');
    row.append(el('span', `pill budget-${known ? budget.state : 'ok'}`, known ? BUDGET_STATES[budget.state] : String(budget.state)),
      el('span', '', budgetText(budget)));
    box.append(row);
  }
  box.append(el('p', 'setup-note', 'Budgets count reported cost only (Codex reports none); day and month in local time; '
    + "'total' also counts removed agents. Cost is known when a turn ends and turns run in parallel, so a budget can be overshot. "
    + `Set or remove them with \`${CLI} budget\`.`));
  return box;
}
function costRangeText(report) {
  if (!report.since && !report.until) return 'All time';
  return `${report.since || 'the start'} to ${report.until || 'today'} (local days)`;
}
function showCost() {
  if (!costData || selected !== COST || !$('costBody')) return;
  const report = costData.report;
  $('costBody').replaceChildren(el('h4', 'cost-head', 'Budgets'), budgetList(costData.budgets),
    el('h4', 'cost-head', `Spend per day · ${costRangeText(report)}`), costChart(report, costChoice.measure),
    el('h4', 'cost-head', 'Totals of the range'), costTable(report),
    ...costNotes(report).map(text => el('p', 'setup-note', text)));
}
async function loadCost() {
  const ticket = ++costTicket;
  if (costChoice.range !== 'custom') Object.assign(costChoice, costRange(costChoice.range, new Date()));
  if ($('costSince')) { $('costSince').value = costChoice.since; $('costUntil').value = costChoice.until; }
  let data;
  try {
    data = await call(costUrl(costChoice));
  } catch (error) {
    if (ticket === costTicket && $('costBody')) $('costBody').replaceChildren(el('div', 'empty-note', error.message));
    return;
  }
  if (ticket !== costTicket) return;
  costData = data;
  showCost();
}
// A labelled control of the toolbar, as the agent's model and effort in its chip row.
function costControl(name, control) {
  const wrap = el('label', 'setting');
  wrap.append(el('span', 'key', name), control);
  return wrap;
}
async function renderCost() {
  if (shown === COST) return;  // built and loaded: Refresh or a choice loads it again
  const page = el('div', 'archive-view cost-view'), head = el('div', 'top-bar'), who = el('div', 'who');
  const face = avatar('cost'); face.id = 'face';
  who.append(el('h2', '', 'Cost'), el('div', 'setup-note', 'What the recorded turns spent, and the budgets. Read-only.'));
  const by = el('select', 'input compact'), range = el('select', 'input compact');
  const since = el('input', 'input compact'), until = el('input', 'input compact');
  const project = el('select', 'input compact'), measure = el('select', 'input compact');
  since.id = 'costSince'; until.id = 'costUntil';
  since.type = 'date'; until.type = 'date';
  if (!COST_GROUPS.some(([value]) => value === costChoice.by)) costChoice.by = COST_GROUPS[0][0];
  options(by, COST_GROUPS, costChoice.by);
  options(range, COST_RANGES, costChoice.range);
  options(project, [['', 'All projects'], ...state.projects.map(p => [p.name, p.name])], costChoice.project);
  options(measure, COST_MEASURES, costChoice.measure);
  const bounds = () => { since.max = until.value; until.min = since.value; };
  const change = () => {
    costChoice = { ...costChoice, by: by.value, project: project.value };
    loadCost().then(bounds);
  };
  by.onchange = change; project.onchange = change;
  range.onchange = () => { costChoice.range = range.value; change(); };
  since.onchange = until.onchange = () => {
    range.value = 'custom';
    costChoice = { ...costChoice, range: 'custom', since: since.value, until: until.value };
    change();
  };
  measure.onchange = () => { costChoice.measure = measure.value; showCost(); };
  const tools = el('div', 'cost-tools');
  tools.append(costControl('group by', by), costControl('range', range), costControl('from', since),
    costControl('to', until), costControl('project', project), costControl('chart', measure),
    button('ghost', 'restore', 'Refresh', () => loadCost().then(bounds)));
  head.append(face, who, tools);
  const body = el('div', 'archive-list cost-body'); body.id = 'costBody';
  body.append(el('div', 'empty-note', 'Loading…'));
  page.append(head, body);
  $('view').replaceChildren(page);
  shown = COST;
  costData = null;
  await loadCost();
  bounds();
}

// -- list dialogs ------------------------------------------------------------
// A header button with a count opens a dialog that lists items from `state`; every refresh
// updates the count and, while the dialog is open, the list. One entry per list:
//   button, dialog: element ids (index.html: a .count-button with a .badge; a .list-dialog with
//   [data-list] and a [data-close] button); items(): the entries; key(item): a stable id;
//   build(item): its node, built once (what is typed in it survives refreshes); empty: text.
const LIST_DIALOGS = {
  decisions: { button: 'decisionsButton', dialog: 'decisionsDialog', items: () => state.decisions || [],
    key: d => String(d.id), build: decisionItem, empty: 'No decision is waiting for you.' },
};
function renderListDialogs() { for (const spec of Object.values(LIST_DIALOGS)) renderListDialog(spec); }
function renderListDialog(spec) {
  const items = spec.items(), button = $(spec.button), badge = button.querySelector('.badge');
  badge.textContent = String(items.length); badge.hidden = !items.length;
  button.classList.toggle('has-items', items.length > 0);
  const dialog = $(spec.dialog);
  if (!dialog.open) return;
  syncList(dialog.querySelector('[data-list]'), items, spec.key, spec.build, spec.empty);
  for (const node of dialog.querySelectorAll('[data-since]')) node.textContent = ago(node.dataset.since);
}
function setupListDialog(spec) {
  const dialog = $(spec.dialog);
  $(spec.button).onclick = () => { dialog.showModal(); renderListDialog(spec); };
  dialog.querySelector('[data-close]').onclick = () => dialog.close();
}
// Keeps the nodes of items still listed in place (focus and typed text survive), inserts new
// ones in order and removes the rest.
function syncList(container, items, keyOf, build, empty) {
  const old = new Map();
  for (const node of [...container.children]) {
    if (node.dataset.key) old.set(node.dataset.key, node); else node.remove();
  }
  let at = container.firstChild;
  for (const item of items) {
    const key = keyOf(item);
    let node = old.get(key);
    old.delete(key);
    if (!node) { node = build(item); node.dataset.key = key; }
    if (node === at) at = at.nextSibling; else container.insertBefore(node, at);
  }
  for (const node of old.values()) node.remove();
  if (!items.length) container.append(el('div', 'empty-note', empty));
}
function ago(ts) {
  const minutes = Math.max(0, Math.floor((Date.now() - new Date(ts)) / 60000));
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  return minutes < 2880 ? `${Math.floor(minutes / 60)} h ago` : `${Math.floor(minutes / 1440)} days ago`;
}

// -- decisions ---------------------------------------------------------------

const AGENT_NOTES = {
  archived: 'The agent is archived; your answer restores it.',
  gone: 'The agent no longer exists; answering closes this decision.',
};
function decisionItem(d) {
  const item = el('div', 'list-item decision'), head = el('div', 'item-head');
  const agent = el('button', 'link', d.agent_name);
  agent.type = 'button'; agent.title = 'Open its conversation';
  agent.onclick = () => { $('decisionsDialog').close(); select(d.agent_id); };
  const since = el('span', 'since', ago(d.created_at)); since.dataset.since = d.created_at;
  since.title = new Date(d.created_at).toLocaleString();
  head.append(el('span', 'chip', d.project || 'no project'), agent, el('span', '', `#${d.id}`), since);
  item.append(head, el('p', 'question', d.question));
  if (AGENT_NOTES[d.agent_state]) item.append(el('p', 'note', AGENT_NOTES[d.agent_state]));
  if (d.recommendation) item.append(el('p', 'recommendation', `Recommends: ${d.recommendation}`));
  const form = el('form', 'answer'), input = el('input', 'input'), send = el('button', 'btn primary', 'Answer');
  const controls = [input, send];
  if (d.options.length) {
    const list = el('div', 'options');
    d.options.forEach((option, index) => {
      const choice = button('', '', `${index + 1}. ${option}`, () => answerDecision(d, option, controls));
      choice.title = 'Answer with this option';
      controls.push(choice); list.append(choice);
    });
    item.append(list);
  }
  input.placeholder = d.options.length ? 'Or answer in your own words…' : 'Your answer…';
  input.setAttribute('aria-label', `Answer to decision ${d.id}`);
  input.autocomplete = 'off';
  form.onsubmit = event => {
    event.preventDefault();
    if (input.value.trim()) answerDecision(d, input.value.trim(), controls);
  };
  form.append(input, send);
  item.append(form);
  return item;
}
// The decision `wantedDecision` (from the hash): the dialog opens on it, marked. One no longer
// open shows the agent that asked instead. The hash goes back to the agent shown, so the same
// decision can be asked for again.
async function showWantedDecision() {
  const id = wantedDecision, dialog = $('decisionsDialog');
  wantedDecision = null;
  if ((state.decisions || []).some(d => String(d.id) === id)) {
    history.replaceState(null, '', `#${encodeURIComponent(selected)}`);
    if (!dialog.open) dialog.showModal();
    renderListDialog(LIST_DIALOGS.decisions);
    for (const node of dialog.querySelectorAll('[data-list] > [data-key]')) {
      node.classList.toggle('marked', node.dataset.key === id);
      if (node.dataset.key !== id) continue;
      node.scrollIntoView({ block: 'center' });
      node.querySelector('input')?.focus({ preventScroll: true });
    }
    return;
  }
  const all = await call('/api/decisions?all=1').catch(() => ({ decisions: [] }));
  const decision = all.decisions.find(d => String(d.id) === id);
  if (!decision) {
    history.replaceState(null, '', `#${encodeURIComponent(selected)}`);
    toast(`There is no decision #${id}`, true); return;
  }
  if (dialog.open) dialog.close();
  toast(`Decision #${id} is no longer open`);
  if (decision.agent_id === selected) history.replaceState(null, '', `#${encodeURIComponent(selected)}`);
  else select(decision.agent_id);
}
async function answerDecision(d, answer, controls) {
  for (const control of controls) control.disabled = true;
  try {
    await call(`/api/decisions/${d.id}/answer`, { answer });
    toast(`Answer sent to ${d.agent_name}`);
  } catch (error) {
    toast(error.message, true);
  } finally {
    for (const control of controls) control.disabled = false;
    await refresh();
  }
}

// -- task board ----------------------------------------------------------------
// One project's board in a list dialog: a list per state (syncList keeps the nodes; an item's
// node is rebuilt when it changed), add/edit in boardItemDialog, dispatch after a confirmation.

const BOARD_STATES = [['idea', 'Idea'], ['ready', 'Ready'], ['in_progress', 'In progress'], ['done', 'Done']];
let boardProject = null, boardTicket = 0;
function openBoard(name) {
  boardProject = name;
  const dialog = $('boardDialog');
  dialog.querySelector('[data-project]').textContent = name;
  for (const list of dialog.querySelectorAll('[data-list]')) list.replaceChildren();
  if (!dialog.open) dialog.showModal();
  renderBoard();
}
async function renderBoard() {
  const dialog = $('boardDialog');
  if (!dialog.open || !boardProject) return;
  const ticket = ++boardTicket, project = boardProject;
  let items;
  try { items = (await call(`/api/board?project=${encodeURIComponent(project)}`)).items; }
  catch (error) { if (ticket === boardTicket) toast(error.message, true); return; }
  if (ticket !== boardTicket || project !== boardProject || !dialog.open) return;  // a newer pass runs
  for (const section of dialog.querySelectorAll('.board-state')) {
    const mine = items.filter(item => item.state === section.dataset.state), list = section.querySelector('[data-list]');
    section.querySelector('.count').textContent = mine.length ? String(mine.length) : '';
    syncList(list, mine, item => `${item.id}:${item.updated_at}`, boardItem, 'Nothing here.');
    const nodes = [...list.querySelectorAll('.board-item')];
    nodes.forEach((node, index) => {
      node.querySelector('[data-up]').disabled = index === 0;
      node.querySelector('[data-down]').disabled = index === nodes.length - 1;
    });
  }
  const ready = items.filter(item => item.state === 'ready').length, dispatch = dialog.querySelector('[data-dispatch]');
  dispatch.textContent = ready ? `Dispatch ${plural(ready, 'ready item')}` : 'Dispatch ready items';
  dispatch.disabled = !ready;
  // The ids shown now: the confirmation names them and only they are dispatched.
  dispatch.dataset.ids = JSON.stringify(items.filter(item => item.state === 'ready').map(item => item.id));
}
function boardItem(item) {
  const node = el('div', 'list-item board-item'), head = el('div', 'item-head'), tools = el('div', 'item-tools');
  const stateSelect = el('select', 'input');
  options(stateSelect, BOARD_STATES, item.state);
  stateSelect.title = 'State'; stateSelect.setAttribute('aria-label', `State of item ${item.id}`);
  stateSelect.onchange = () => boardChange(`/api/board/${item.id}`, { state: stateSelect.value });
  const up = button('ghost icon', 'up', '', () => boardChange(`/api/board/${item.id}/move`, { direction: 'up' }), 'Move up');
  const down = button('ghost icon', 'down', '', () => boardChange(`/api/board/${item.id}/move`, { direction: 'down' }), 'Move down');
  up.dataset.up = ''; down.dataset.down = '';
  tools.append(up, down, stateSelect, button('ghost icon', 'pencil', '', () => editBoardItem(item), 'Edit'));
  head.append(el('span', 'chip', `#${item.id}`), el('span', 'title', item.title), tools);
  node.append(head);
  if (item.description) node.append(el('p', 'description', item.description));
  if (item.agent_id || item.branch) {
    const links = el('div', 'links');
    if (item.agent_id) {
      const agent = el('button', 'link', item.agent_id);
      agent.type = 'button'; agent.title = 'Open its conversation';
      agent.onclick = () => { $('boardDialog').close(); select(item.agent_id); };
      links.append(agent);
    }
    if (item.branch) { const branch = el('span', 'chip mono'); branch.append(icon('branch'), item.branch); links.append(branch); }
    node.append(links);
  }
  return node;
}
async function boardChange(path, body) {
  try { await call(path, body); } catch (error) { toast(error.message, true); }
  await renderBoard();
}
function boardItemForm(title, item) {
  const dialog = $('boardItemDialog'), form = dialog.querySelector('form');
  dialog.querySelector('[data-title]').textContent = title;
  options(form.elements.state, BOARD_STATES);
  const project = state.projects.find(p => p.name === boardProject);
  $('boardAgents').replaceChildren(...(project ? project.agents : []).map(a => { const o = el('option'); o.value = a.id; return o; }));
  form.elements.title.value = item.title || ''; form.elements.description.value = item.description || '';
  form.elements.state.value = item.state || 'idea';
  form.elements.agent.value = item.agent_id || ''; form.elements.branch.value = item.branch || '';
  return dialog;
}
const boardFields = data => ({ title: data.get('title'), description: data.get('description'), state: data.get('state'),
  agent: data.get('agent').trim(), branch: data.get('branch').trim() });
function addBoardItem() {
  const project = boardProject, dialog = boardItemForm(`New item in ${project}`, {});
  openDialog(dialog, async data => {
    const item = await call('/api/board/add', { project, ...boardFields(data) });  // all or nothing
    toast(`#${item.id} added`); await renderBoard();
  });
  dialog.querySelector('[name=title]').focus();
}
function editBoardItem(item) {
  const dialog = boardItemForm(`Edit #${item.id}`, item);
  openDialog(dialog, async data => {
    // Only what the owner changed: a state or link set meanwhile by an agent stays.
    const was = { title: item.title, description: item.description, state: item.state,
      agent: item.agent_id || '', branch: item.branch || '' };
    const changed = Object.fromEntries(Object.entries(boardFields(data)).filter(([key, value]) => value !== was[key]));
    if (!Object.keys(changed).length) return;
    await call(`/api/board/${item.id}`, changed);
    toast(`#${item.id} saved`); await renderBoard();
  });
  dialog.querySelector('[name=title]').focus();
}
function dispatchBoard() {
  const project = boardProject, ids = JSON.parse($('boardDialog').querySelector('[data-dispatch]').dataset.ids || '[]');
  if (!ids.length) return;
  confirmDialog({
    title: `Dispatch ${plural(ids.length, 'ready item')} of ${project}?`,
    text: `${ids.map(id => `#${id}`).join(', ')} go to the project lead as one message from you, and become in progress, `
      + 'linked to the lead. The lead updates their states as the work proceeds.',
    ok: 'Dispatch',
    action: async () => {
      const result = await call('/api/board/dispatch', { project, ids });
      const sent = result.items.length, gone = ids.length - sent;
      toast(sent ? `${plural(sent, 'item')} sent to ${result.agent_id}${gone ? `; ${gone} no longer ready, not sent` : ''}`
        : 'None of them is ready any more; nothing sent', false, gone ? 6000 : 0);
      await refresh(); await renderBoard();
    },
  });
}
function setupBoard() {
  const dialog = $('boardDialog');
  dialog.querySelector('[data-close]').onclick = () => dialog.close();
  dialog.querySelector('[data-add]').onclick = addBoardItem;
  dialog.querySelector('[data-dispatch]').onclick = dispatchBoard;
}

// -- dialogs -----------------------------------------------------------------

function openDialog(dialog, submit) {
  const form = dialog.querySelector('form'), error = dialog.querySelector('.error');
  error.textContent = '';
  form.onsubmit = async event => {
    if (event.submitter?.value !== 'ok') return;  // cancel: let the dialog close
    event.preventDefault();
    event.submitter.disabled = true;
    try { await submit(new FormData(form)); dialog.close(); form.reset(); }
    catch (failure) { error.textContent = failure.message; }
    finally { event.submitter.disabled = false; }
  };
  dialog.showModal();
}

function choices(container, type, name, items, value, onchange) {
  // items: [value, title, description?]; rendered as radios or checkboxes inside labels
  container.replaceChildren(...items.map(([itemValue, title, description]) => {
    const label = el('label'), input = el('input'), face = el('span');
    input.type = type; input.name = name; input.value = itemValue;
    input.checked = type === 'radio' && itemValue === value;
    if (onchange) input.onchange = onchange;
    if (description !== undefined) face.append(el('b', '', title), el('small', '', description)); else face.textContent = title;
    label.append(input, face);
    return label;
  }));
}
// Radios of every supported provider, by label; one that cannot run here is disabled, with the
// reason as its tooltip (each one's tooltip says what it is or why it cannot run).
function providerChoices(container, name, value, onchange) {
  choices(container, 'radio', name, state.providers.map(p => [p.name, p.label || p.name]), value, onchange);
  for (const label of container.children) {
    const input = label.children[0], p = provider(input.value);
    input.disabled = !canRun(p);
    label.title = providerTitle(p);
  }
}

// Open dialogs whose provider parts follow the providers of later polls: dialog -> redraw.
// A redraw keeps what the user typed or picked (unless a picked provider can no longer run).
const providerViews = new Map();
let providersSeen = '';
function providersChanged() {
  // only what the dialogs show: a re-check with the same result (a new checked_at) redraws nothing
  // (the capabilities too: their status follows the providers, and the settings show them)
  const key = JSON.stringify([state.providers.map(p => [p.name, p.label, p.usable, p.status, p.reason, p.models,
    p.models_note, p.efforts]), state.capabilities || []]);
  if (key === providersSeen) return;
  providersSeen = key;
  for (const [dialog, redraw] of providerViews) if (dialog.open) redraw();
}

// Fills `hint`, the line under a provider choice, when `expected` (the provider one would get
// there) cannot run here, or when none can; `instead`: the one chosen in its place. With a
// control that checks the CLIs again and then calls `redraw`. Hidden when there is nothing to say.
function providerHint(hint, expected, instead, redraw) {
  const p = expected ? provider(expected) : null, none = !state.providers.some(canRun);
  const text = none ? 'None of the agent CLIs can run here.'
    : p && !canRun(p) ? `${unavailableText(p)}${instead && instead !== expected ? ` ${providerLabel(instead)} is chosen instead.` : ''}`
    : '';
  hint.replaceChildren();
  hint.hidden = !text;
  // the whole reasons, as the tooltip of the short line
  hint.title = none ? state.providers.map(providerTitle).join('\n') : text ? providerTitle(p) : '';
  if (!text) return;
  const again = button('ghost again', null, 'Check again', async () => {
    again.disabled = true;
    try { await checkProviders(); redraw(); }
    catch (error) { toast(error.message, true); again.disabled = false; }
  });
  again.title = 'Check again which agent CLIs are installed and can run here';
  hint.append(`${text} `, again);
}

function options(select, items, value) {
  select.replaceChildren(...items.map(([itemValue, label]) => {
    const option = el('option', '', label); option.value = itemValue; return option;
  }));
  if (value !== undefined) select.value = value;
}

function confirmDialog({ title, text, option, ok, action }) {
  const dialog = $('confirmDialog'), label = dialog.querySelector('[data-option]');
  dialog.querySelector('[data-title]').textContent = title;
  dialog.querySelector('[data-text]').textContent = text;
  dialog.querySelector('[data-ok]').textContent = ok;
  label.hidden = !option;
  label.querySelector('span').textContent = option || '';
  openDialog(dialog, data => action(data.get('option') === 'on'));
}

// -- add project: folder picker ---------------------------------------------

let folder = null;

async function loadFolder(path) {
  const dialog = $('projectDialog');
  try {
    folder = await call(`/api/browse${path ? `?path=${encodeURIComponent(path)}` : ''}`);
    store('orch-folder', folder.path);
    $('pickerFilter').value = '';
    dialog.querySelector('.error').textContent = '';
    renderFolder();
  } catch (error) {
    if (!folder) { folder = { path: '', parent: null, home: '', entries: [], git: false }; renderFolder(); }
    dialog.querySelector('.error').textContent = error.message;
  }
}

function chooseRepository(path) {
  const dialog = $('projectDialog');
  dialog.querySelector('[name=path]').value = path;
  dialog.querySelector('[name=name]').placeholder = basename(path) || 'defaults to the folder name';
  renderFolder();
}

function renderFolder() {
  const dialog = $('projectDialog'), chosen = dialog.querySelector('[name=path]').value;
  const crumbs = $('pickerCrumbs');
  crumbs.replaceChildren();
  let walked = '';
  for (const part of ['', ...folder.path.split('/').filter(Boolean)]) {
    walked = part ? `${walked}/${part}` : '';
    const target = walked || '/';
    const crumb = el('button', '', part || '/'); crumb.type = 'button';
    crumb.onclick = () => loadFolder(target);
    crumbs.append(crumb, el('i', '', part ? '/' : ''));
  }
  crumbs.lastChild?.remove();
  crumbs.scrollLeft = crumbs.scrollWidth;
  $('pickerUp').disabled = !folder.parent;
  $('pickerHere').hidden = !folder.git || Boolean(folder.project);

  const filter = $('pickerFilter').value.trim().toLowerCase();
  const entries = folder.entries.filter(entry => entry.name.toLowerCase().includes(filter));
  const list = $('pickerList');
  list.replaceChildren();
  if (!entries.length) list.append(el('div', 'picker-note', filter ? 'No folder matches the filter.' : 'No sub-folders here.'));
  for (const entry of entries) {
    const row = el('div', `folder${entry.git ? ' git' : ''}${entry.path === chosen ? ' selected' : ''}`);
    const main = el('button', 'folder'); main.type = 'button';
    main.style.padding = '0'; main.style.flex = '1'; main.style.minWidth = '0';
    main.append(icon(entry.git ? 'branch' : 'folder', 'kind'), el('span', 'fname', entry.name));
    if (entry.project) main.append(el('span', 'tag added', `added as ${entry.project}`));
    else if (entry.git) main.append(el('span', 'tag', 'git repository'));
    main.onclick = () => (entry.git && !entry.project ? chooseRepository(entry.path) : loadFolder(entry.path));
    main.ondblclick = () => loadFolder(entry.path);
    const open = button('ghost icon open', 'right', '', () => loadFolder(entry.path), `Open ${entry.name}`);
    row.append(main, open);
    list.append(row);
  }
}

function openProjectDialog() {
  const dialog = $('projectDialog');
  dialog.querySelector('form').reset();
  // The first provider that can run here, or the one picked while it can (redrawn by "Check
  // again" and when a poll brings other providers).
  const group = dialog.querySelector('[data-segment=provider]');
  let picked = null;
  const drawProviders = () => {
    const chosen = pickProvider(picked);
    // a pick only updates the hint: rebuilding the radios would take the keyboard focus away
    providerChoices(group, 'provider', chosen, event => {
      picked = event.target.value;
      providerHint($('projectProviderHint'), picked, picked, drawProviders);
    });
    providerHint($('projectProviderHint'), picked, chosen, drawProviders);
  };
  group.replaceChildren();
  drawProviders();
  providerViews.set(dialog, drawProviders);
  $('pickerUp').onclick = () => folder?.parent && loadFolder(folder.parent);
  $('pickerHome').onclick = () => loadFolder(folder?.home || '');
  $('pickerUseHere').onclick = () => chooseRepository(folder.path);
  $('pickerFilter').oninput = renderFolder;
  $('pickerFilter').onkeydown = event => { if (event.key === 'Enter') event.preventDefault(); };
  folder = null;
  $('pickerList').replaceChildren(el('div', 'picker-note', 'Loading…'));
  loadFolder(stored('orch-folder', ''));
  setTimeout(() => $('pickerFilter').focus());
  openDialog(dialog, async data => {
    const project = await call('/api/projects', Object.fromEntries(data));
    toast(project.note ? `Project ${project.name} added. ${project.note}` : `Project ${project.name} added`, false, project.note ? 12000 : 0);
    await refresh();
  });
}

// -- new agent ---------------------------------------------------------------

function inherited(tier, providerName, key, projectName) {
  const from = scope => scope?.[tier]?.[providerName]?.[key];
  return from(state.settings.projects[projectName]) || from(state.settings.global);
}

function openAgentDialog(project) {
  const dialog = $('agentDialog'), field = name => dialog.querySelector(`[name=${name}]`);
  dialog.querySelector('form').reset();
  dialog.querySelector('[data-project]').textContent = project.name;
  const current = name => dialog.querySelector(`[name=${name}]:checked`)?.value;
  // Per capability inherit / on / off; only a changed one is sent. A provider that does not
  // support one is named under it: the agent would start with it skipped.
  const capsBox = dialog.querySelector('[data-capabilities]');
  const capChoices = (capsBox ? state.capabilities || [] : []).map(entry => {
    const row = el('label', 'cap-choice'), select = el('select', 'input compact'), hint = el('span', 'help provider-hint');
    options(select, [['', 'inherit'], ['on', 'on'], ['off', 'off']], '');
    select.dataset.capability = entry.name;
    select.setAttribute('aria-label', entry.label || entry.name);
    row.title = entry.description || '';
    row.append(el('span', 'key', entry.label || entry.name), select, hint);
    const update = providerName => {
      const skipped = select.value !== 'off' && !(entry.providers || []).includes(providerName);
      hint.textContent = skipped ? `not supported on ${providerLabel(providerName)}: skipped there if on` : '';
      hint.hidden = !skipped;
    };
    select.onchange = () => update(current('provider'));
    return { entry, select, row, update };
  });
  if (capsBox) {
    capsBox.replaceChildren(...capChoices.map(choice => choice.row));
    dialog.querySelector('[data-capabilities-field]').hidden = !capChoices.length;
  }
  const sync = () => {
    const role = state.roles.find(r => r.name === current('role')), chosen = provider(current('provider'));
    const tier = role?.lead ? 'lead' : 'worker';
    const model = inherited(tier, chosen.name, 'model', project.name);
    const effort = inherited(tier, chosen.name, 'effort', project.name);
    $('agentModels').replaceChildren(...modelOptions(chosen));
    field('model').placeholder = model ? `${model} (from settings)` : 'default';
    const note = dialog.querySelector('[data-models-note]');
    note.textContent = chosen.models_note || ''; note.hidden = !chosen.models_note;
    const kept = field('effort').value;  // an effort picked stays while the provider offers it
    options(field('effort'), [['', effort ? `${effort} (from settings)` : 'default'], ...chosen.efforts.map(e => [e, e])],
      chosen.efforts.includes(kept) ? kept : '');
    providerHint($('agentProviderHint'), wanted(), chosen.name, drawProviders);
    for (const choice of capChoices) choice.update(chosen.name);
  };
  // The provider: the one the user picked, else the role's (a server older than this page names
  // none), else the project's default; the first of these that can run here, else any that can.
  let picked = null;
  const roleProvider = () => state.roles.find(r => r.name === current('role'))?.provider || null;
  const wanted = () => picked || roleProvider() || project.default_provider;
  const group = dialog.querySelector('[data-segment=provider]');
  const drawProviders = () => {
    const chosen = [wanted(), roleProvider(), project.default_provider].find(name => name && isUsable(name)) ?? pickProvider(null);
    providerChoices(group, 'provider', chosen, event => { picked = event.target.value; sync(); });
    sync();
  };
  choices(dialog.querySelector('[data-cards=role]'), 'radio', 'role',
    state.roles.map(r => [r.name, r.name, r.description]), 'worker', drawProviders);
  group.replaceChildren();
  drawProviders();
  providerViews.set(dialog, drawProviders);
  options(field('workspace'), [['', 'Default for the role'], ['own', 'Own worktree and branch'], ['main', 'Main checkout of the project'],
    ...project.agents.filter(a => a.branch).map(a => [`share:${a.id}`, `Share the worktree of ${a.id}`])]);
  dialog.querySelector('[data-after-field]').hidden = !project.agents.length;
  choices(dialog.querySelector('[data-checks=after]'), 'checkbox', 'after', project.agents.map(a => [a.id, a.id]));
  sync();
  openDialog(dialog, async data => {
    const workspace = data.get('workspace');
    const capabilities = Object.fromEntries(capChoices.filter(choice => choice.select.value)
      .map(choice => [choice.entry.name, choice.select.value === 'on']));
    const result = await call('/api/agents', {
      project: project.name, task: data.get('task'), name: data.get('name'), role: data.get('role'),
      provider: data.get('provider'), model: data.get('model'), effort: data.get('effort'),
      worktree: workspace === 'own' ? true : workspace === 'main' ? false : null,
      share_with: workspace.startsWith('share:') ? workspace.slice(6) : null,
      after: data.getAll('after'), ...(Object.keys(capabilities).length ? { capabilities } : {}),
    });
    toast(result.note ? `Agent started. ${result.note}` : 'Agent started', false, result.note ? 12000 : 0);
    select(result.agent_id);
  });
}

// -- settings ----------------------------------------------------------------

function renderSettings() {
  const dialog = $('settingsDialog'), scope = dialog.querySelector('[name=scope]').value;
  const data = scope ? state.settings.projects[scope] || {} : state.settings.global;
  $('settingsHelp').textContent = scope
    ? `Overrides for ${scope}. Empty fields inherit the global default.`
    : 'Defaults for every project. An agent started with an explicit model or effort keeps its own.';
  const rows = $('settingsRows');
  rows.replaceChildren();
  const project = scope && state.projects.find(p => p.name === scope), redraws = [];
  const sections = [];  // [name, box]: one tab each, in this order
  const add = (name, box) => { sections.push([name, box]); rows.append(box); return box; };
  providerViews.set(dialog, () => { for (const redraw of redraws) redraw(); });
  if (project) add('provider', defaultProviderBox(project, redraws));
  for (const tier of state.tiers) {
    if (scope && tier === 'orchestrator') continue;
    const box = el('div', 'tier'), [title, about] = TIER_INFO[tier] || [tier, ''];
    add(tier, box);
    box.append(el('h4', '', title), el('p', 'about', typeof about === 'function' ? about() : about));
    for (const p of state.providers) {
      const row = el('div', 'tier-row'), who = el('span', 'who');
      who.append(avatar(p.name), p.label || p.name);
      const model = el('input', 'input'), effort = el('select', 'input'), list = el('datalist');
      const base = scope ? state.settings.global?.[tier]?.[p.name] || {} : {};
      list.id = `models-${tier}-${p.name}`;
      list.append(...modelOptions(p));
      model.name = `${tier}.${p.name}.model`; model.setAttribute('list', list.id); model.autocomplete = 'off';
      model.value = data?.[tier]?.[p.name]?.model || '';
      model.placeholder = base.model ? `${base.model} (global)` : 'default model';
      model.setAttribute('aria-label', `${title} ${p.label || p.name} model`);
      model.title = p.models_note || '';
      effort.name = `${tier}.${p.name}.effort`;
      effort.setAttribute('aria-label', `${title} ${p.label || p.name} effort`);
      options(effort, [['', base.effort ? `${base.effort} (global)` : 'default effort'], ...p.efforts.map(e => [e, e])],
        data?.[tier]?.[p.name]?.effort || '');
      row.append(who, model, effort, list);
      box.append(row);
      // A later poll's providers: their models, notes and whether they can run.
      const update = () => {
        const now = provider(p.name);
        who.classList.toggle('unusable', !canRun(now));
        who.title = providerTitle(now);
        model.title = now.models_note || '';
        list.replaceChildren(...modelOptions(now));
      };
      update();
      redraws.push(update);
    }
  }
  const key = state.archive_after_key, box = el('div', 'tier');
  const field = el('input', 'input'), global = state.settings.global?.[key];
  add('archive', box);
  box.append(el('h4', '', 'Archive'), el('p', 'about',
    'Finished agents are archived after this many idle hours, if their work is safe (no worktree of their own, '
    + `or merged and clean). Never project leads or ${state.orchestrator_name}. 0 or “off”: never.`));
  field.name = key; field.autocomplete = 'off'; field.inputMode = 'decimal';
  field.value = data?.[key] ?? '';
  field.placeholder = scope ? `${global ?? state.archive_after_default} (global)` : `${state.archive_after_default} (default)`;
  field.setAttribute('aria-label', 'Archive after idle hours');
  const row = el('div', 'tier-row'); row.append(el('span', 'who', 'hours'), field);
  box.append(row);
  add('compact', compactAtBox(scope, data));
  if (state.capabilities?.length) add('capabilities', capabilitiesBox(scope, redraws));
  if (!scope) SWITCHES.forEach((item, i) => add(`switch-${i}`, switchBox(item)));
  if (!scope) add('version', versionBox(state));
  renderSettingsTabs(sections);
}

// The Settings dialog's sections as tabs: one tab per section, only the active section shown.
// renderSettings runs again on every poll and on a scope change (it replaces the rows), so the
// active tab lives in `settingsTab` and is applied again after each render; a section that
// disappeared (Default provider outside a project) hands over to the first one.
let settingsTab = null, settingsSections = [];

function renderSettingsTabs(sections) {
  settingsSections = sections;
  const strip = $('settingsTabs'), names = sections.map(([name]) => name);
  if (!names.includes(settingsTab)) settingsTab = names[0] ?? null;
  for (const [name, box] of sections) {
    box.id = `settings-${name}`;
    box.setAttribute('role', 'tabpanel');
    box.setAttribute('aria-labelledby', `settings-tab-${name}`);
  }
  if (!strip) {  // without a tablist all are shown
    for (const [, box] of sections) box.hidden = false;
    return;
  }
  strip.setAttribute('role', 'tablist');
  strip.setAttribute('aria-label', 'Settings sections');
  strip.replaceChildren();
  for (const [name, box] of sections) {
    const tab = el('button', 'detail-tab', box.children[0]?.textContent || name);
    tab.type = 'button'; tab.id = `settings-tab-${name}`;
    tab.setAttribute('role', 'tab');
    tab.setAttribute('aria-controls', box.id);
    tab.onclick = () => selectSettingsTab(name, true);
    strip.append(tab);
  }
  strip.onkeydown = event => tabKeyMove(event, names, settingsTab, name => selectSettingsTab(name, true));
  applySettingsTab();
}

// Shows the active section and marks its tab, in place: a click does not rebuild the strip, so
// the tab under the pointer (and the focus) stays where it is.
function applySettingsTab() {
  const strip = $('settingsTabs');
  for (const [name, box] of settingsSections) {
    const on = name === settingsTab, tab = $(`settings-tab-${name}`);
    box.hidden = Boolean(strip) && !on;
    if (!tab) continue;
    tab.setAttribute('aria-selected', String(on));
    tab.tabIndex = on ? 0 : -1;
    tab.classList.toggle('active', on);
  }
}

function selectSettingsTab(name, focus) {
  if (!settingsSections.some(([section]) => section === name)) return;
  settingsTab = name;
  applySettingsTab();
  if (focus) $(`settings-tab-${name}`)?.focus();
}

// A project's default provider, the one its new agents run on: set at once, apart from Save.
// A choice is sent once it rests (arrow keys move through the radios), and the choice is
// disabled while it is on its way, so the last choice is the one stored.
function defaultProviderBox(project, redraws) {
  const box = el('div', 'tier'), group = el('div', 'segmented'), hint = el('p', 'about provider-hint');
  const status = el('p', 'about provider-status');
  let current = project.default_provider, chosen = current, timer = null, busy = false;
  hint.id = 'settingsProviderHint';
  status.setAttribute('role', 'status');
  group.setAttribute('role', 'radiogroup');
  group.setAttribute('aria-label', `Default provider of ${project.name}`);
  group.setAttribute('aria-describedby', hint.id);
  const draw = (refocus = group.contains(document.activeElement)) => {
    providerChoices(group, 'default_provider', chosen, change);
    if (busy) for (const input of group.querySelectorAll('input')) input.disabled = true;
    providerHint(hint, chosen, null, draw);
    if (refocus) group.querySelector(':checked')?.focus();
  };
  const save = async () => {
    if (chosen === current) return;
    const focused = group.contains(document.activeElement);
    busy = true;
    for (const input of group.querySelectorAll('input')) input.disabled = true;
    status.textContent = '';
    try {
      const result = await call(`/api/projects/${encodeURIComponent(project.name)}/provider`, { provider: chosen });
      current = result.project.default_provider;
      status.textContent = result.note || `New agents of ${project.name} run on ${providerLabel(current)}.`;
      refresh();
    } catch (error) {
      status.textContent = error.message;
    }
    busy = false; chosen = current;
    draw(focused);  // the focus goes back to the choice it was on
  };
  const change = event => {
    chosen = event.target.value;
    clearTimeout(timer);
    timer = setTimeout(save, SETUP_SETTLE_MS);
  };
  redraws.push(draw);
  box.append(el('h4', '', 'Default provider'), el('p', 'about',
    'The agent CLI that new agents of this project run on, unless their role names another. '
    + 'Agents that exist keep theirs. Applies at once.'), group, hint, status);
  draw();
  return box;
}

// The capabilities, globally or for a project: one row each, with what it is and reaches, its
// status, an inherit / on / off choice set at once (apart from Save), sent once it rests, and
// the role settings, read-only (a role's "off" is final). A project's listing is loaded. A
// choice stays on screen while it settles and is saved; later polls redraw the other rows
// (`redraws`), never one the user is on or has a choice of on its way.
// The saves of the box, as setupRequest counts them (no agent id has a colon).
const CAPABILITY_SETTINGS = 'settings:capabilities';
function capabilitiesBox(scope, redraws) {
  const box = el('div', 'tier'), list = el('div', 'cap-rows'), status = el('p', 'about cap-status');
  status.setAttribute('role', 'status');
  box.append(el('h4', '', 'Capabilities'), el('p', 'about', scope
    ? `Extra tools for the agents of ${scope}; “inherit” takes the global setting. From each agent’s next turn.`
    : 'Extra tools agents can be given; projects, roles and agents may set their own. From each agent’s next turn.'),
  list, status);
  let entries = scope ? null : state.capabilities, busy = false;
  const timers = new Map(), chosen = new Map();  // name -> the choice settling or being saved
  // `poll`: a redraw for a later /api/state, which keeps the row the user is on or has chosen in
  const draw = (focusName, poll) => {
    if (!entries) return;
    const before = new Map([...list.children].map(row => [row.dataset.capability, row]));
    placeChildren(list, entries.map(entry => {
      const row = before.get(entry.name);
      if (poll && row && (row.contains(document.activeElement) || chosen.has(entry.name))) return row;
      return capabilityRow(entry, scope, busy, change, chosen.has(entry.name) ? chosen.get(entry.name) : undefined);
    }));
    // by comparison, not a selector: an MCP server's name (mcp:docs-db) has a colon
    if (focusName) [...list.querySelectorAll('input:checked')].find(input => input.name === `capability-${focusName}`)?.focus();
  };
  const save = async (entry, value) => {
    const focused = list.contains(document.activeElement) ? entry.name : null;
    busy = true; draw(); status.textContent = '';
    try {
      const reply = await setupRequest(CAPABILITY_SETTINGS, 'save',
        () => call('/api/capabilities', { name: entry.name, state: value, ...(scope ? { project: scope } : {}) }));
      entries = reply.capabilities;
      status.textContent = `${entry.label || entry.name}: ${value === null ? 'inherited' : onOff(value)}`
        + `${scope ? ` for ${scope}` : ' globally'}, from each agent’s next turn.`;
      refresh();
    } catch (error) {
      status.textContent = error.message;
    }
    busy = false; chosen.delete(entry.name); draw(focused);  // after an error: the stored value again
  };
  const change = (entry, value) => {
    chosen.set(entry.name, value);
    clearTimeout(timers.get(entry.name));
    timers.set(entry.name, setTimeout(() => { timers.delete(entry.name); save(entry, value); }, SETUP_SETTLE_MS));
  };
  // A later poll's listing: status, reason and the global values (a project keeps its own). A
  // poll that started before a save ended may hold the old values: it is left out, and the next
  // poll redraws again even when it brings the same listing.
  redraws.push(() => {
    if (!entries) return;
    if (stateTicket && !setupFresh(stateTicket, CAPABILITY_SETTINGS)) { providersSeen = ''; return; }
    entries = entries.map(entry => {
      const now = (state.capabilities || []).find(c => c.name === entry.name);
      return now ? { ...now, ...(scope ? { project: entry.project, project_roles: entry.project_roles } : {}) } : entry;
    });
    draw(null, true);
  });
  if (scope) {
    list.append(el('p', 'about', 'Loading…'));
    call(`/api/capabilities?project=${encodeURIComponent(scope)}`).then(reply => { entries = reply.capabilities; draw(); },
      error => { list.replaceChildren(); status.textContent = error.message; });
  } else draw();
  return box;
}

// `shown`: the choice to show instead of the stored one (one settling or being saved).
function capabilityRow(entry, scope, busy, change, shown) {
  const row = el('div', 'cap-row'), head = el('div', 'cap-head'), group = el('div', 'segmented');
  row.dataset.capability = entry.name;
  const label = entry.label || entry.name, name = el('b', '', label);
  name.title = entry.description || '';
  const statusText = String(entry.status || 'unknown').replace(/_/g, ' ');
  head.append(name, el('span', 'cap-providers', (entry.providers || []).map(providerLabel).join(', ') || 'no provider'));
  // what "inherit" gives: the global setting for a project, else the product's default
  const inherited = scope && entry.global != null ? entry.global : Boolean(entry.default);
  const from = scope && entry.global != null ? 'the global setting' : 'the default';
  choices(group, 'radio', `capability-${entry.name}`, [['', `inherit (${onOff(inherited)})`], ['on', 'on'], ['off', 'off']],
    triValue(shown !== undefined ? shown : scope ? entry.project : entry.global), event => change(entry, triState(event.target.value)));
  group.setAttribute('role', 'radiogroup');
  group.setAttribute('aria-label', `${label} ${scope ? `for ${scope}` : 'globally'}`);
  group.children[0].title = `Takes ${from}: ${onOff(inherited)}`;
  if (busy) for (const input of group.querySelectorAll('input')) input.disabled = true;
  const status = el('p', 'about cap-status-line', `Status: ${statusText}${entry.reason ? ` (${entry.reason})` : ''}`);
  status.title = entry.reason || '';
  row.append(head);
  if (entry.reaches) row.append(el('p', 'about cap-reaches', `Reaches ${entry.reaches}`));
  row.append(status, group);
  // the role settings, read-only; a project's own role entry wins over the global one
  const roleLine = (role, on, where) => el('p', 'about cap-role', `role ${role}${where ? ` (${where})` : ''}: ${on ? 'on' : 'off (final)'}`);
  for (const [role, on] of Object.entries(entry.roles || {})) row.append(roleLine(role, on));
  for (const [role, on] of Object.entries(scope ? entry.project_roles || {} : {})) row.append(roleLine(role, on, scope));
  return row;
}

// The installed version (from /api/state); checking for a newer one is a command, never the page.
function versionBox({ project_name: name, version }) {
  const box = el('div', 'tier');
  box.append(el('h4', '', 'Version'), el('p', 'about',
    `${name || 'Spartito'} ${version || 'unknown'}. \`${CLI} version --check\` asks PyPI for a newer release; `
    + `\`${CLI} upgrade\` prepares an upgrade. Nothing checks on its own.`));
  return box;
}

function compactAtBox(scope, data) {
  const key = state.compact_at_key, box = el('div', 'tier');
  const field = el('input', 'input'), global = state.settings.global?.[key];
  box.append(el('h4', '', 'Automatic compaction'), el('p', 'about',
    'When a turn ends with the context above this many tokens, the conversation is compacted before the next turn '
    + '(ahead of a queued message). Leads keep their rules, state and open work. Not again while the last '
    + 'compaction left it above. 0 or “off”: never.'));
  field.name = key; field.autocomplete = 'off';
  field.value = data?.[key] ?? '';
  field.placeholder = scope ? `${global ?? state.compact_at_default} (global)` : `${state.compact_at_default} (default)`;
  field.setAttribute('aria-label', 'Compact above context tokens');
  const row = el('div', 'tier-row'); row.append(el('span', 'who', 'tokens'), field);
  box.append(row);
  return box;
}

// Global-only on/off settings, on unless set to false (settings.SWITCHES).
const SWITCHES = [
  { key: 'keep_awake', title: 'Keep awake', label: 'Keep the machine awake while agents work',
    about: 'While an agent’s turn runs, this machine does not go to sleep on idle (the display may).' },
  { key: 'desktop_notifications', title: 'Notifications', label: 'Show desktop notifications',
    about: 'On this machine: when an agent asks you for a decision, and when an agent you messaged directly has finished. '
      + 'An open dashboard page allowed to show notifications shows them (a click opens the agent or the decision); '
      + 'without one, Spartito shows them itself where it can (macOS with its launcher, Linux with notify-send), else a plain macOS notification.' },
  { key: 'bot_coauthor', title: 'Bot co-author', label: 'Credit Spartito’s bot in agents’ commits',
    about: 'Agents add a Co-Authored-By trailer for spartito-dev[bot] to every commit message, so that GitHub lists Spartito under a repository’s Contributors. '
      + 'From the next turn on. Attribution lines set by an organization’s managed settings take precedence: then agents add no bot trailer.' },
];
function switchBox({ key, title, label: text, about }) {
  const box = el('div', 'tier'), label = el('label', 'switch-row'), check = el('input');
  check.type = 'checkbox'; check.name = key; check.checked = state.settings.global?.[key] !== false;
  label.append(check, text);
  box.append(el('h4', '', title), el('p', 'about', about), label);
  if (key === 'desktop_notifications' && PageNotification) box.append(pagePermission());
  else if (key === 'desktop_notifications' && nativeWindow) box.append(nativeWindowNotify());
  return box;
}

function openSettings() {
  const dialog = $('settingsDialog'), scope = dialog.querySelector('[name=scope]');
  options(scope, [['', 'All projects (global defaults)'], ...state.projects.map(p => [p.name, `Project: ${p.name}`])], '');
  scope.onchange = renderSettings;
  renderSettings();
  openDialog(dialog, async form => {
    const data = {};
    for (const [name, value] of form) {
      const [tier, providerName, key] = name.split('.');
      if (key) ((data[tier] ??= {})[providerName] ??= {})[key] = value;
      else if (name === state.archive_after_key || name === state.compact_at_key) data[name] = value;
    }
    if (!form.get('scope')) for (const { key } of SWITCHES) data[key] = form.get(key) === 'on';
    await call('/api/settings', { project: form.get('scope') || null, data });
    toast('Settings saved'); await refresh();
  });
}

// -- notifications from this page ----------------------------------------------
// With the browser's permission this page shows the desktop notifications (desktop.py: notices)
// itself, so that a click opens the agent or the decision. It polls with a POST (the same-origin
// check keeps other sites from faking it); while the polls come, the server's route counts the
// page present and leaves to it what Spartito's window or the launcher's app does not take. Each
// notice is claimed first, so two pages, or a page and another way, never show the same one;
// the server lists what this page may take, also older notices escalated to a page later, so
// the cursor never moves back. Without the Notification API none of this runs: no header button,
// no permission asked, no polls. The native window of `spartito app` counts as without it: its
// macOS WebKit has none (the window process takes the notices, gui/notifier.py), and Qt
// WebEngine on Linux has no dependable way to show them, so there Spartito shows them itself
// with notify-send (desktop.py), a click opening the agent or decision in this window.
// Hidden pages: browsers throttle the page's own timers (Chrome: once a minute after five
// minutes hidden), which would let the marker go stale, so the poll is ticked by a dedicated
// worker (static/tick.js), whose timers are not throttled with the page.
// The cursor (the last notice id dealt with) lives in sessionStorage, so a reload of the tab
// carries on where it was: a notice recorded meanwhile was left to this page (the marker was
// still fresh) and is shown after the reload; one older than NOTICE_MAX_AGE_MS is no news and
// skipped. The cursor moves past a notice only once its claim got an answer; a claim that failed
// is tried again on the next tick.
const PageNotification = nativeWindow ? undefined : window.Notification;
const NOTICE_POLL_MS = 4000, NOTICE_CHARS = 180, NOTICE_MAX_AGE_MS = 10 * 60 * 1000;
const NOTICE_CURSOR = 'orch-notice-cursor';  // sessionStorage key
let noticeCursor = savedNoticeCursor(), noticePolling = false;  // null: none yet (replay nothing)

function savedNoticeCursor() {
  try {
    const raw = sessionStorage.getItem(NOTICE_CURSOR), value = Number(raw);
    return raw !== null && Number.isSafeInteger(value) && value >= 0 ? value : null;
  } catch (error) {
    return null;
  }
}
function moveNoticeCursor(id) {
  noticeCursor = id;
  try { sessionStorage.setItem(NOTICE_CURSOR, String(id)); } catch (error) { /* in memory only */ }
}
async function pollNotices() {
  if (!PageNotification || PageNotification.permission !== 'granted' || noticePolling) return;
  noticePolling = true;
  try {
    const data = await call('/api/notices/poll', { after: noticeCursor });
    // None yet, or one above the server's (its table was pruned, or another home serves on this
    // port): start from the server's, replaying nothing.
    if (noticeCursor === null || noticeCursor > data.cursor) { moveNoticeCursor(data.cursor); return; }
    for (const notice of data.notices) {
      if (Date.now() - Date.parse(notice.created_at) > NOTICE_MAX_AGE_MS) { moveNoticeCursor(Math.max(noticeCursor, notice.id)); continue; }
      let claimed;
      try {
        claimed = (await call(`/api/notices/${notice.id}/claim`, {})).claimed;
      } catch (error) {
        return;  // no answer: this notice and the ones after it on the next tick
      }
      moveNoticeCursor(Math.max(noticeCursor, notice.id));
      if (!claimed) continue;
      try { showNotice(notice); } catch (error) { /* the browser refused it */ }
    }
    moveNoticeCursor(Math.max(noticeCursor, data.cursor));
  } catch (error) {
    /* the next tick tries again */
  } finally {
    noticePolling = false;
  }
}
function showNotice(notice) {
  const text = notice.text.length > NOTICE_CHARS ? `${notice.text.slice(0, NOTICE_CHARS - 1)}…` : notice.text;
  const bubble = new PageNotification(state.project_name || document.title, { body: text, tag: `notice-${notice.id}` });
  bubble.onclick = () => {
    window.focus();
    bubble.close();
    const decision = notice.kind === 'decision' && notice.decision_id != null;
    const fragment = decision ? `${DECISION}${notice.decision_id}` : encodeURIComponent(notice.agent_id);
    if (location.hash === `#${fragment}`) followHash(); else location.hash = fragment;
  };
}
function startNoticePoll() {
  if (!PageNotification) return;
  try {
    const ticker = new Worker('/static/tick.js');
    ticker.onmessage = pollNotices;
    ticker.postMessage(NOTICE_POLL_MS);
  } catch (error) {
    setInterval(pollNotices, NOTICE_POLL_MS);  // throttled while hidden, but still a poll
  }
  pollNotices();
}
// The header button, while the permission is undecided: asks from its click, gone once decided.
function headerPermission() {
  const ask = $('notifyButton');
  ask.hidden = !PageNotification || PageNotification.permission !== 'default';
  ask.onclick = async () => {
    try { await PageNotification.requestPermission(); } catch (error) { /* stays as it was */ }
    headerPermission();
    pollNotices();
  };
}
// The permission, in the settings: asked for only from this click.
function pagePermission() {
  const line = el('p', 'about page-notify'), permission = PageNotification.permission;
  if (permission === 'granted') {
    line.append('This page shows them; a click opens the agent or the decision.');
  } else if (permission === 'denied') {
    line.append('This browser blocks notifications from this page. To have a click open the agent or decision, '
      + 'allow them in the site settings (Chrome: the icon left of the address; Safari: Settings › Websites › Notifications).');
  } else {
    line.append('Let this page show them, so that a click opens the agent or the decision: ',
      button('ghost', '', 'Allow in this browser', async () => {
        try { await PageNotification.requestPermission(); } catch (error) { /* stays as it was */ }
        line.replaceWith(pagePermission());
        headerPermission();
        pollNotices();
      }));
  }
  return line;
}

// The settings line in the native window: Spartito shows the notifications, not this page.
function nativeWindowNotify() {
  return el('p', 'about page-notify', 'This window does not ask to show notifications: Spartito shows them itself, '
    + 'on Linux with notify-send (from libnotify: install it if notifications are missing), on macOS through this '
    + 'window or its launcher. Where a click on one is possible, it opens the agent or the decision in this window.');
}

// -- notices inside the window of `spartito app` (macOS) ---------------------------
// Its window process (gui/notifier.py) takes the notices while it is open; those macOS does
// not let Spartito post (not asked yet, not allowed, refused, not available) it hands to this
// page, together with a line on how its notifications stand: spartitoApp.sync(view), view =
// {version, state, line, notices: [{id, kind, text, target}]}: those in its few banners, and
// first, when there are others, one of kind 'more' with them in `hidden` (the window's rule,
// notifier.arrange: open decisions keep the banners). Each notice is a banner at the top right:
// a click goes to the decision or agent, × closes it; closed ones stay closed across a reload
// (sessionStorage). The 'more' banner counts the hidden ones not closed yet; a click goes to
// the newest decision among them (the Decisions window lists all open ones), and it or × closes
// them all, so it comes back only for newer ones. sync returns the version it shows, so the
// window process knows the page has it; closed() the ids closed here, which leave the window.
const APP_CLOSED = 'orch-app-closed';  // sessionStorage key: ids of the banners closed here
let appView = { version: -1, notices: [] };

function closedBanners() {
  try {
    const ids = JSON.parse(sessionStorage.getItem(APP_CLOSED) || '[]');
    return new Set(Array.isArray(ids) ? ids : []);
  } catch (error) {
    return new Set();
  }
}
function closeBanner(closing) {  // ids: a banner's, or the 'more' banner's hidden ones
  const ids = closedBanners();
  for (const one of closing) ids.add(one);
  const known = appView.notices.flatMap(notice => [notice, ...(notice.hidden || [])]);
  const kept = [...ids].filter(one => known.some(notice => notice.id === one));
  try { sessionStorage.setItem(APP_CLOSED, JSON.stringify(kept)); } catch (error) { /* in memory only */ }
  renderBanners();
}
function goToTarget(target) {
  if (!target) return;
  const fragment = target.startsWith(DECISION) ? target : encodeURIComponent(target);
  if (location.hash === `#${fragment}`) followHash(); else location.hash = fragment;
}
// The 'more' banner as the page shows it: the hidden notices not closed here, counted.
function moreBanner(more, closed) {
  const hidden = more.hidden.filter(notice => !closed.has(notice.id));
  if (!hidden.length) return null;
  const decisions = hidden.filter(notice => notice.kind === 'decision');
  const among = decisions.length ? `, ${decisions.length} of them decision(s): click for the Decisions window` : '';
  return { ...more, text: `${hidden.length} more notice(s)${among}; \`${CLI} notices\` lists them`,
    target: decisions.length ? decisions[decisions.length - 1].target : '', ids: hidden.map(notice => notice.id) };
}
function renderBanners() {
  const closed = closedBanners();
  const shown = appView.notices.map(notice => Array.isArray(notice.hidden) ? moreBanner(notice, closed) : notice);
  $('appNotices').replaceChildren(...shown.filter(notice => notice && !closed.has(notice.id)).map(notice => {
    const target = notice.target || '', ids = notice.ids || [notice.id];
    const banner = el('div', `app-notice ${target.startsWith(DECISION) ? 'decision' : ''}`);
    const open = el('button', 'app-notice-open');
    open.type = 'button';
    open.title = target.startsWith(DECISION) ? 'Open the decision' : target ? 'Open this agent' : 'Close';
    open.append(el('strong', '', state.project_name || 'Spartito'), el('span', '', notice.text));
    open.onclick = () => { closeBanner(ids); goToTarget(target); };
    const close = button('ghost icon', 'x', '', () => closeBanner(ids), 'Close');
    banner.append(open, close);
    return banner;
  }));
}
window.spartitoApp = {
  sync(view) {
    if (!view || typeof view.version !== 'number') return -1;
    if (view.version !== appView.version) {
      appView = { version: view.version, notices: Array.isArray(view.notices) ? view.notices : [] };
      const line = $('appNotify');
      line.textContent = view.line || '';
      line.dataset.state = view.state || '';
      line.hidden = !view.line;
      renderBanners();
    }
    return appView.version;
  },
  // The ids closed here: the window process takes them out (and refills the banners).
  closed() { return [...closedBanners()].filter(id => typeof id === 'number' && id > 0); },
};

// -- theme -------------------------------------------------------------------

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  $('themeButton').replaceChildren(icon(theme === 'dark' ? 'sun' : 'moon'));
}

// -- refresh loop ------------------------------------------------------------

async function refresh() {
  if (refreshing) { again = true; return; }  // rerun once the current pass is done
  refreshing = true;
  const ticket = setupTicket();  // answers older than a save do not touch the model controls
  try {
    state = await call('/api/state');
    stateTicket = ticket;
    providersChanged();
    applyAppRequest(state.app_open);
    if (selected.startsWith('lead:')) {
      const project = state.projects.find(p => p.name === selected.slice(5));
      const lead = project && leadOf(project);
      if (lead) { selected = lead.id; location.hash = encodeURIComponent(selected); shown = null; }
    }
    renderNav();
    renderListDialogs();
    if (wantedDecision !== null) showWantedDecision();
    renderBoard();
    const target = selected;
    if (target === ARCHIVE) { await renderArchive(); return; }
    if (target === COST) { await renderCost(); return; }
    if (window.BoardView && BoardView.owns(target)) { shown = await BoardView.render($('view'), target, shown); return; }
    const exists = Boolean(findAgent(target)) || isArchived(target);
    const virtual = !exists && (target === ORCH || target.startsWith('lead:'));
    if (!exists && !virtual) {
      const gone = el('div', 'welcome'); gone.append(el('h3', '', 'This agent no longer exists'));
      $('view').replaceChildren(gone); shown = null; return;
    }
    if (shown !== target) buildView();
    if (virtual) { renderHeader(null, setupFresh(ticket, target)); return; }
    const data = await call(`/api/agents/${encodeURIComponent(target)}/events?after=${lastEvent}`);
    if (target !== selected || shown !== target) return;  // the selection changed meanwhile
    shownAgent = data.agent;
    renderHeader(data.agent, setupFresh(ticket, target));
    appendEvents(data.events);
  } catch (error) {
    $('summary').textContent = `Disconnected: ${error.message}`;
  } finally {
    refreshing = false;
    if (again) { again = false; refresh(); }
  }
}

for (const node of document.querySelectorAll('[data-icon]')) node.append(icon(node.dataset.icon));
applyTheme(document.documentElement.dataset.theme);
$('themeButton').onclick = () => {
  const theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  try { localStorage.setItem('orch-theme', theme); } catch (error) { /* optional */ }
  applyTheme(theme);
};
$('settingsButton').onclick = openSettings;
for (const spec of Object.values(LIST_DIALOGS)) setupListDialog(spec);
setupBoard();
window.addEventListener('pagehide', () => flushSetup(true));
function applyAppRequest(request) {
  if (appRequest === null || !request || !(request.id > appRequest)) return;
  appRequest = request.id;
  history.replaceState(null, '', `${appSearch(request.id)}${location.hash}`);  // a reload applies it no more
  goToTarget(request.target);
}
function followHash() {
  const target = hashTarget();
  if (target.startsWith(DECISION)) { wantedDecision = target.slice(DECISION.length); refresh(); return; }
  const id = target || ORCH;
  if (id !== selected) select(id);
}
window.addEventListener('hashchange', followHash);
refresh();
setInterval(refresh, 2000);
startNoticePoll();
headerPermission();
