// The terminal owns every dialog. Never re-run the requested tool or change a
// tool.check verdict. The only permission answer goes through PermissionRequest.
let child, pane, session, directory, cwd, turn = null, engine = false, commands = null
let state = {status: 'idle'}
let line = '', visible
let connecting = false, ended = false, retrying = false, pause = 1000
// A person has pressed Stop. Until one types there, Claude takes nothing from a mod.
let held = false
// What a waiting hook reads for the others is done by listen(). The calls of a
// hook can end with its dialog.
const inbox = []
let kick = () => {}
// Submitted and not yet part of the conversation, by nonce.
const waiting = new Map()
const routes = new Set()
const permissions = new Set()
const questions = new Map()
const echoes = new Map()
// Confirmed while it waited in the queue, and then not taken after all.
const dropped = new Set()
const sentNonces = new Set()

function write($, packet) {
  if (!child) return
  const token = child
  // A hook whose dialog was closed can no longer send. That is no sign of a
  // dead helper: listen() hears of that, and the next change is sent again.
  void $.process.send({token, text: JSON.stringify(packet) + '\n'}).catch(() => {})
}

// A whole file in one request does not fit the pipe. The terminal shows it.
const fits = raw => JSON.stringify(raw).length < 500000 // up to three bytes each

function publish($, route) {
  if (!routes.size) return
  write($, {
    type: 'state', route, pane, session, cwd, turn, engine, commands, ...state,
    requests: visible && !visible.claimed && fits(visible.raw) ? [visible.raw] : [],
    queued: [...waiting.values()].map(({id, text, nonce}) => ({id, text, nonce})),
    echoes: Object.fromEntries(echoes), held, dropped: [...dropped],
  })
}

// `untaken` promises that Claude has none of it, so that it can still be typed.
function reply($, msg, code = '', untaken, into) {
  if (routes.has(msg.route)) write($, {type: 'result', route: msg.route, id: msg.id, code, untaken, into})
}

// The native dialog leaving is a separate event from the hook returning.
// In particular PermissionRequest's signal need not abort on a local Yes.
function dismiss($, code = '') {
  const old = visible
  visible = undefined
  if (old?.permission) old.permission.finish()
  if (old) publish($)
  if (old?.claimed) reply($, old.claimed, code)
}

function disconnect($) {
  const token = child
  child = undefined
  routes.clear()
  dismiss($)
  for (const p of permissions) p.finish()
  permissions.clear()
  questions.clear()
  line = ''
  waiting.clear()
  inbox.length = 0
  turn = null
  engine = false
  commands = null
  echoes.clear()
  dropped.clear()
  sentNonces.clear()
  if (token) void $.process.close({token}).catch(() => {})
}

function show($, id, raw, question) {
  if (visible?.id === id && visible.raw.tool === raw.tool &&
      visible.raw.reason === raw.reason && JSON.stringify(raw.input) === JSON.stringify(visible.raw.input)) return
  dismiss($)
  visible = {id, raw: {...raw, id: crypto.randomUUID()}, question}
  bindPermission()
  publish($)
}

function bindPermission() {
  if (!visible || visible.claimed || visible.raw.kind !== 'approval') return
  const raw = visible.raw
  // PermissionRequest carries no tool_use_id. Only attach to the matching
  // rendered call, and never choose among identical concurrent calls.
  const matches = [...permissions].filter(p => p.tool === raw.tool &&
    JSON.stringify(p.input) === JSON.stringify(raw.input))
  if (matches.length !== 1) {
    visible.permission = undefined
    raw.via = 'keys'
    return
  }
  const p = visible.permission = matches[0]
  Object.assign(raw, {via: 'hook', suggestions: p.suggestions, agent: p.agent, cwd: p.cwd})
}

async function permission($, e, next) {
  const verdict = await next(e)
  if (!child || verdict.decision || verdict.block || verdict.preventContinuation ||
      next.signal.aborted || e.tool_name === 'AskUserQuestion') return verdict
  // There Claude does not take a hook's word for a Yes. Keys still answer.
  if (['auto', 'plan'].includes(e.permission_mode) && e.tool_name !== 'ExitPlanMode') return verdict
  if (e.tool_name === 'ExitPlanMode') {
    // An allow from a mod has no effect on this dialog. The screen driver
    // verifies the plan and the exact modes Claude offers at that moment.
    show($, crypto.randomUUID(), {kind: 'plan', via: 'keys', tool: e.tool_name,
      agent: e.agent_id, cwd: e.cwd, input: e.tool_input})
    return verdict
  }
  const suggestions = e.permission_suggestions
  // The terminal may offer a directory grant where the SDK additionally
  // suggests an entire mode switch. Such a bundle stays on the terminal.
  const single = suggestions?.length === 1 && suggestions[0]
  const safe = (single?.type === 'setMode' && single.mode === 'acceptEdits' &&
    single.destination === 'session' && Object.keys(single).length === 3) ||
    suggestions?.every(s => s.type === 'addDirectories' ||
      (s.type === 'addRules' && s.behavior === 'allow'))
  const p = {tool: e.tool_name, input: e.tool_input, agent: e.agent_id,
             cwd: e.cwd, suggestions: safe ? suggestions : undefined}
  const settled = new Promise(resolve => { p.finish = resolve })
  permissions.add(p)
  bindPermission()
  publish($)
  void undrawn($, p)
  const abort = () => p.finish()
  next.signal.addEventListener('abort', abort, {once: true})
  try {
    // Participate in reading the actual transport while waiting. The hook
    // clock excludes an outstanding process.read, unlike a timer or a bare
    // JS promise (which times out after 10 or 40 seconds). Reads are FIFO.
    while (child) {
      const result = await Promise.race([settled, read($, false)])
      if (result === 'lost') return verdict
      if (result !== 'read') return result ? {decision: result} : verdict
    }
    return verdict
  } finally {
    permissions.delete(p)
    next.signal.removeEventListener('abort', abort)
    if (visible?.permission === p && !visible.claimed) dismiss($)
    // Release the extra pending pipe read even if the user stays idle.
    write($, {type: 'wake'})
  }
}

// A background agent has no dialog. Its call is refused unless a hook answers,
// and nobody would ever see what this one waits for.
async function undrawn($, p) {
  try { await $.clock.sleep(1500) } catch {}
  if (permissions.has(p) && visible?.permission !== p && state.status !== 'waiting') p.finish()
}

// Claude can ignore an answer from a hook. Its dialog is then still open.
async function ignored($, v, m) {
  try { await $.clock.sleep(2500) } catch {}
  if (visible !== v || v.claimed !== m || state.status !== 'waiting') return
  v.claimed = v.permission = undefined
  Object.assign(v.raw, {id: crypto.randomUUID(), via: 'keys'})
  reply($, m, 'unavailable')
  publish($)
}

async function ask($, e, next) {
  if (!child) return next(e)
  const id = e.tool_use_id
  const pending = {agent: e.agentId}
  const phone = new Promise(resolve => { pending.answer = resolve })
  questions.set(id, pending)
  try {
    // Returning with next still pending aborts the native question. A Mac
    // answer returns the engine object intact, including its result metadata.
    return await Promise.race([next(e), phone])
  } finally {
    questions.delete(id)
    if (visible?.id === id && !visible.claimed) dismiss($)
  }
}

// Claude reads the words of a hook as a rule of the machine and looks for
// another way. These are its own, for a No at the dialog.
function refusal(text, agent) {
  const no = "The user doesn't want to proceed with this tool use. The tool use was rejected " +
    '(eg. if it was a file edit, the new_string was NOT written to the file).'
  if (text) return {behavior: 'deny', message: `${no} To tell you how to proceed, the user said:\n${text}`}
  const stop = `${no} STOP what you are doing and wait for the user to tell you how to proceed.`
  return agent ? {behavior: 'deny', message: stop} : {behavior: 'deny', message: stop, interrupt: true}
}

function resolveAnswer($, m) {
  const v = visible
  if (!v || v.raw.id !== m.request || v.claimed || v.raw.via !== 'hook')
    return reply($, m, 'prompt_changed')
  const raw = v.raw
  if (raw.kind === 'approval' && permissions.has(v.permission)) {
    const a = m.answers[0]
    const option = a.options[0]
    let decision
    if (option === 'once' && !a.text) decision = {behavior: 'allow'}
    else if (option === 'always' && !a.text && v.permission.suggestions?.length)
      decision = {behavior: 'allow', updatedPermissions: v.permission.suggestions}
    else if (option === 'no' || (!option && a.text))
      decision = refusal(a.text, v.raw.agent)
    else return reply($, m, 'invalid')
    v.claimed = m
    v.permission.finish(decision)
    void ignored($, v, m)
  } else if (raw.kind === 'choice' && questions.get(v.id) === v.question) {
    const qs = raw.input.questions
    const answers = [], annotations = []
    for (const [i, q] of qs.entries()) {
      const a = m.answers[i]
      const selected = a.options.map(id => q.options[Number(id) - 1])
      const words = selected.map(o => o.label)
      if (a.text) words.push(a.text)
      answers.push([q.question, words.join(', ')])
      if (selected.length === 1 && selected[0].preview)
        annotations.push([q.question, {preview: selected[0].preview}])
    }
    v.claimed = m
    v.question.answer({result: {questions: qs, answers: Object.fromEntries(answers),
      ...(annotations.length ? {annotations: Object.fromEntries(annotations)} : {})}})
  } else return reply($, m, 'prompt_changed')
  publish($)
}

async function changeEngine($, m) {
  if (!engine || turn || state.status !== 'idle') return reply($, m, 'busy')
  if (m.model) {
    if (!/^(opus|haiku|sonnet|fable)$/.test(m.model)) return reply($, m, 'engine')
    await $.command.run({command: 'model', args: m.model})
    const current = await $.session.model()
    if (current !== m.model && !current.startsWith('claude-' + m.model + '-'))
      return reply($, m, 'unknown')
  }
  if (m.effort) {
    if (await $.session.id() !== m.session || !routes.has(m.route))
      return reply($, m, m.model ? 'unknown' : 'changed')
    if (!/^(low|medium|high|xhigh|max)$/.test(m.effort)) return reply($, m, 'engine')
    const result = await $.command.run({command: 'effort', args: m.effort})
    const match = /^Set effort level to (\w+)/i.exec(result.text || '')
    if (match?.[1].toLowerCase() !== m.effort) return reply($, m, 'unknown')
  }
  reply($, m)
}

async function command($, m) {
  if (m.session !== session || await $.session.id() !== session) return reply($, m, 'changed')
  if (!routes.has(m.route)) return
  if (m.type === 'answer') {
    const info = await $.session.info()
    if (info.state?.status !== 'waiting') return reply($, m, 'prompt_changed')
    return resolveAnswer($, m)
  }
  if (m.type === 'stop') {
    if (!turn || turn !== m.turn) return reply($, m, 'not_running')
    await $.turn.abort({turnId: m.turn})
    return reply($, m)
  }
  if (m.type !== 'send' && m.type !== 'engine') return reply($, m, 'invalid')
  // A submitted prompt leaves the box alone. A command would not.
  if (m.type === 'engine' && (await $.prompt.read()).text) return reply($, m, 'draft')
  if (session !== m.session || !routes.has(m.route)) return reply($, m, 'changed')
  if (visible || state.status === 'waiting') return reply($, m, 'prompt_pending')
  if (m.type === 'engine') return changeEngine($, m)
  if (sentNonces.has(m.nonce)) return reply($, m, 'unknown')
  const running = turn || state.status === 'busy'
  if ((running || waiting.size > 0) && m.when === 'next') return reply($, m, 'wait_turn')
  if (waiting.size > 31 || [...waiting.values()].some(s => !s.told)) return reply($, m, 'busy')
  sentNonces.add(m.nonce)
  if (sentNonces.size > 128) sentNonces.delete(sentNonces.values().next().value)
  const sent = {id: m.id, text: m.text, nonce: m.nonce, into: running ? 'turn' : 'new'}
  waiting.set(m.nonce, sent)
  publish($)
  void enter($, m, sent)
  // It joins a running turn at its next step, which can be minutes away. A
  // refusal comes at once, so by now Claude has it in its queue. At rest only
  // a slow hook of the user holds it up, and the bridge waits 15 seconds.
  await $.clock.sleep(running ? 400 : 10000)
  confirm($, m, sent)
}

function confirm($, m, sent, code = '', untaken) {
  if (sent.told) return
  sent.told = true
  reply($, m, code, untaken, code ? undefined : sent.into)
}

function refused($, m, sent, why) {
  if (sent.told) {
    dropped.add(m.nonce)
    if (dropped.size > 64) dropped.delete(dropped.values().next().value)
    return
  }
  // A hook of the user would stop the keys as well. Anything else is a Stop from
  // before this module was loaded.
  const untaken = !/UserPromptSubmit/.test(why)
  if (untaken) held = true
  confirm($, m, sent, 'unavailable', untaken)
}

async function enter($, m, sent) {
  try {
    const result = await $.prompt.submit({text: m.text, asUser: true, wait: false})
    // A drop never entered, whatever its reason says. Other mods and hooks can have changed
    // the words or put something beside them. They have arrived all the same.
    if (typeof result?.drop === 'string') refused($, m, sent, result.drop)
    else if (typeof result?.text === 'string' || echoes.has(m.nonce)) confirm($, m, sent)
    else confirm($, m, sent, 'unknown')  // neither: a newer Claude says it in another way
  } catch { confirm($, m, sent, 'unknown') }
  if (waiting.get(m.nonce) === sent) waiting.delete(m.nonce)
  publish($)
}

// Several can wait at once, and the row carries no nonce.
function entering(message) {
  const plain = value => value.replace(/\s+/g, ' ').trim()
  const text = plain(message.content.map(b => b.type === 'text' ? b.text : '').join('\n'))
  const open = [...waiting.values()].filter(s => !echoes.has(s.nonce))
  // Claude wraps one that joins a turn in words of its own. A short one can
  // stand inside of a longer one, so the longest that fits is meant.
  // Words that fit nowhere are somebody else's.
  return open.find(s => plain(s.text) === text) ||
    open.filter(s => text.includes(plain(s.text))).sort((a, b) => b.text.length - a.text.length)[0]
}

// Only the loop that owns the helper takes a failed read for its end. One made
// for a waiting hook is cut short when that dialog closes.
async function read($, own) {
  const token = child
  let part
  try { part = await $.process.read({token}) } catch {
    if (own && child === token) disconnect($)
    return 'lost'
  }
  try {
    if (child !== token) return 'read'
    if ('exit' in part) disconnect($)
    else if (part.stream === 'stdout') {
      line += part.text
      if (line.length > 4194304) throw new Error()
      let end
      while ((end = line.indexOf('\n')) >= 0) {
        const m = JSON.parse(line.slice(0, end))
        line = line.slice(end + 1)
        if (m.type === 'sync') routes.add(m.route)
        else if (m.type === 'lost') routes.delete(m.route)
        if (m.type !== 'wake' && routes.has(m.route)) {
          inbox.push(m)
          kick()
        }
      }
    }
  } catch { if (child === token) disconnect($) }
  return 'read'
}

async function listen($) {
  const token = child
  let mine = read($, true)
  while (child === token) {
    const others = new Promise(resolve => { kick = resolve })
    const own = await Promise.race([mine, others])
    for (const m of inbox.splice(0)) {
      if (m.type === 'sync') publish($, m.route)
      else void command($, m).catch(() => reply($, m, 'unknown'))
    }
    if (own && child === token) mine = read($, true)
  }
  if (!connecting) void again($) // lost, not closed
}

// For as long as the session lives. The first pause is short, and is so again
// after a helper that lived for a minute.
async function again($) {
  if (retrying) return
  retrying = true
  try {
    while (!child && !ended) {
      await $.clock.sleep(pause)
      pause = Math.min(pause * 2, 30000)
      if (!ended) await connect($)
    }
  } catch {} finally { retrying = false }
}

async function healthy($, token) {
  try { await $.clock.sleep(60000) } catch { return }
  if (child === token) pause = 1000
}

// Every start and every change of the conversation comes here. What is still
// being opened for the last one then belongs to this one.
async function follow($, folder, id) {
  if (child && id === session) return
  if (child) disconnect($)
  session = id
  cwd = folder
  ended = false
  await connect($)
}

async function connect($) {
  if (child || connecting) return
  connecting = true
  try { await open($) } catch {} finally { connecting = false }
  if (!child) void again($)
}

async function loadCommands($, token) {
  try {
    const list = await $.command.list()
    if (child !== token || !Array.isArray(list) ||
        list.some(x => !x || typeof x !== 'object' || typeof x.name !== 'string')) return
    const names = [...new Set(list.filter(x => x.source === 'builtin').map(x => x.name))]
    if (!names.length) return
    // Optional metadata must fit alongside a full permission request.
    if (names.length <= 256 && names.every(name => name && name.length <= 128)) commands = names
    engine = ['model', 'effort'].every(name => names.includes(name))
    publish($)
  } catch {}
}

async function open($) {
  engine = false
  commands = null
  state = (await $.session.info()).state || {status: 'idle'}
  // The helper canonicalizes the socket path before accepting a bridge.
  const server = await $.env.get('HERDR_SOCKET_PATH') || ''
  const {token} = await $.process.open({argv: ['/opt/homebrew/bin/python3', '-IBu',
    $.plugin.root + '/relay.py', directory], env: {HERDR_SOCKET_PATH: server}})
  if (ended) return void $.process.close({token}).catch(() => {})
  child = token
  void healthy($, token)
  void listen($)
  void loadCommands($, token)
}

export const register = on => {
  on('session.start', async ($, e, next) => {
    const result = await next(e)
    if (!e.isInteractive || e.surface !== 'terminal') return result
    try {
      pane = await $.env.get('HERDR_PANE_ID')
      if (!pane) return result
      // The copy of a session started by Herdr Link lies beside its sockets.
      directory = await $.env.get('HERDR_LINK_CLAUDE_DIR') ||
        /^(.*)\/mod-[a-f0-9]{12}$/.exec($.plugin.root)?.[1] ||
        (await $.env.get('HOME')) + '/.config/herdr/claude-link'
    } catch { return result }

    // No hooks on ordinary tool calls. The helper waits for a bridge, also one
    // that starts later. A reload tears down both pipes automatically.
    on('classic.PermissionRequest', permission)
    on('tool.call', {tool: 'AskUserQuestion'}, ask)
    on('ui.render', {component: 'Ask'}, ($, e, next) => {
      const p = e.props
      if (child && p.tool !== 'ExitPlanMode' && p.tool !== 'AskUserQuestion')
        show($, p.tool_use_id, {kind: 'approval', via: 'keys', tool: p.tool, input: p.input, reason: p.reason})
      return next(e)
    })
    on('ui.render', {component: 'AskUserQuestion'}, ($, e, next) => {
      const p = e.props, q = questions.get(p.tool_use_id)
      if (child && q && p.questions.every(x => !x.kind || x.kind === 'choice' || x.kind === 'text'))
        show($, p.tool_use_id, {kind: 'choice', via: 'hook', tool: 'AskUserQuestion',
          agent: q.agent, input: {questions: p.questions}}, q)
      return next(e)
    })
    on('session.state', ($, e, next) => {
      // From one kind of dialog straight to another
      if (visible && state.status === 'waiting' && e.status === 'waiting' && state.waitingFor &&
          state.waitingFor !== e.waitingFor) dismiss($)
      state = e
      if (e.status !== 'waiting') {
        dismiss($)
        for (const p of permissions) p.finish()
      }
      publish($)
      return next(e)
    })
    on('turn.start', ($, e, next) => {
      if (!e.agentId) {
        turn = e.turnId
        publish($)
      }
      return next(e)
    })
    on('turn.complete', ($, e, next) => {
      if (!e.agentId && turn === e.turnId) turn = null
      // A dialog that only the terminal draws does not say whose it is, and one
      // of a background agent outlives this turn. session.state ends it.
      if (visible && (visible.permission || visible.question || visible.claimed) &&
          visible.raw.agent === e.agentId) dismiss($, e.isAborted ? 'unknown' : '')
      for (const p of permissions) if (p.agent === e.agentId) p.finish()
      publish($)
      return next(e)
    })
    on('classic.CwdChanged', ($, e, next) => {
      if (!e.agent_id) { cwd = e.new_cwd; publish($) }
      return next(e)
    })
    on('session.append', {door: ['prompt', 'attachment'], origin: {kind: 'plugin', name: 'herdr-link'}},
      async ($, e, next) => {
        const sent = entering(e.message)
        const kept = await next(e)
        if (sent && !e.agentId && e.origin.asUser && !kept.deny && !echoes.has(sent.nonce)) {
          echoes.set(sent.nonce, e.uuid)
          if (echoes.size > 64) echoes.delete(echoes.keys().next().value)
          publish($)
        }
        return kept
      })
    // Not for $.turn.abort, which is the phone's own stop.
    on('session.stop', ($, e, next) => {
      held = true
      publish($)
      return next(e)
    })
    on('prompt.submit', {origin: {kind: 'composer'}}, ($, e, next) => {
      if (held) {
        held = false
        publish($)
      }
      return next(e)
    })
    on('session.end', ($, e, next) => {
      ended = true
      pause = 1000
      disconnect($)
      return next(e)
    })
    // /clear, /resume and /branch replace the conversation without a session.start,
    // the last one also without a session.end. End the old connection first. A
    // target with the old id cannot match.
    on('session.load', async ($, e, next) => {
      const loaded = await next(e)
      if (loaded.id) await follow($, cwd, loaded.id)
      return loaded
    })
    on('classic.SessionStart', async ($, e, next) => {
      if (!e.agent_id) await follow($, e.cwd, e.session_id)
      return next(e)
    })
    try { await follow($, e.cwd, await $.session.id()) } catch {}
    return result
  })
}
