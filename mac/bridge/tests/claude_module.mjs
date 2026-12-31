// The module for Claude Code against a small stand-in for its host: one line of
// JSON for each scenario. No Claude, no relay, no socket, and no real waiting.
// node claude_module.mjs [another register.js]
import {readFileSync} from 'node:fs'
import {isDeepStrictEqual} from 'node:util'

const FILE = process.argv[2] || new URL('../claude-link/hooks/register.js', import.meta.url)
const SOURCE = readFileSync(FILE, 'utf8')
const LIMIT = 2 * 1024 * 1024 // a line that is longer ends the real relay
const ROUTE = 'a'.repeat(64)

class Mismatch extends Error {}
function equal(what, got, expected) {
  if (!isDeepStrictEqual(got, expected))
    throw Object.assign(new Mismatch(what), {got: {[what]: got}, expected: {[what]: expected}})
}

// Everything in here settles in microtasks. Time only passes in advance().
async function settle() {
  for (let i = 0; i < 6; i++) await new Promise(setImmediate)
}

function fits(e, matcher) {
  return Object.entries(matcher).every(([key, want]) => Array.isArray(want) ? want.includes(e?.[key]) :
    want && typeof want === 'object' ? fits(e?.[key], want) : e?.[key] === want)
}

let loaded = 0

class Host {
  // What the host does to the calls of a hook whose dialog was closed: `reads`
  // are the open ones on the relay, `calls` all the others it still makes.
  constructor(cut = {}) {
    Object.assign(this, {cut, id: 'first', state: {status: 'idle'}, hooks: [], relays: [], packets: [],
                         submits: [], timers: [], now: 0, calls: 0, tries: 0})
  }

  async start() {
    const code = SOURCE + '\n// ' + loaded++ // one instance of the module for each session
    const {register} = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'))
    register((event, ...rest) => { this.hooks.push({event, hook: rest.pop(), matcher: rest[0] || {}}) })
    await this.fire('session.start', {isInteractive: true, surface: 'terminal', cwd: '/work'})
    await settle()
    return this
  }

  // One $ for each dispatch. `signal` aborts when the dialog behind it is closed.
  $(signal) {
    const call = fn => async (...args) => {
      if (signal.aborted && this.cut.calls) throw new Error('the dispatch is over')
      return fn(...args)
    }
    const env = {HERDR_PANE_ID: 'pane', HERDR_LINK_CLAUDE_DIR: '/link'}
    const relay = token => {
      const r = this.relays.find(r => r.token === token)
      if (!r?.alive) throw new Error('its token ended')
      return r
    }
    return {
      plugin: {root: '/link/mod-0123456789ab'},
      env: {get: call(name => env[name])},
      session: {id: call(() => this.id), info: call(() => ({state: this.state}))},
      command: {list: call(() => {
        if (this.cut.commands === 'rejected') throw new Error()
        if (this.cut.commands === 'changed') return {items: []}
        if (this.cut.commands === 'pending') return new Promise(() => {})
        if (this.cut.commands === 'oversized') return [{source: 'builtin', name: 'x'.repeat(LIMIT)}]
        return ['model', 'effort'].map(name => ({name, source: 'builtin'}))
      })},

      prompt: {submit: call(({text}) => new Promise((ok, no) => this.submits.push({text, ok, no})))},
      clock: {sleep: call(ms => new Promise((ok, no) => {
        this.timers.push({due: this.now + ms, ok})
        signal.addEventListener('abort', () => this.cut.calls && no(new Error('the dispatch is over')))
      }))},
      process: {
        open: call(() => {
          this.tries++
          if (this.broken) throw new Error('no such program')
          const token = 'relay ' + (this.relays.length + 1)
          this.relays.push({token, alive: true, reads: [], out: []})
          return this.slow ? new Promise(ok => this.timers.push({due: this.now + this.slow, ok: () => ok({token})})) : {token}
        }),
        close: call(({token}) => this.stop(relay(token))),
        send: call(({token, text}) => {
          const r = relay(token)
          if (Buffer.byteLength(text) > LIMIT) return this.exit(r)
          const packet = JSON.parse(text)
          if (packet.type === 'wake') this.give(packet)
          else this.packets.push(packet)
        }),
        read: async ({token}) => {
          const r = relay(token)
          if (signal.aborted && this.cut.reads) throw new Error('the dispatch is over')
          return new Promise((ok, no) => {
            const waiting = {ok, no}
            r.reads.push(waiting)
            signal.addEventListener('abort', () => {
              if (!this.cut.reads || !r.reads.includes(waiting)) return
              r.reads.splice(r.reads.indexOf(waiting), 1)
              no(new Error('the dispatch is over'))
            })
            this.hand(r)
          })
        },
      },
    }
  }

  hand(r) {
    while (r.reads.length && r.out.length) r.reads.shift().ok(r.out.shift())
  }

  give(message) {
    const r = this.relays.at(-1)
    r.out.push({stream: 'stdout', text: JSON.stringify(message) + '\n'})
    this.hand(r)
  }

  stop(r) {
    r.alive = false
    for (const waiting of r.reads.splice(0)) waiting.no(new Error('its token ended'))
  }

  exit(r = this.relays.at(-1)) {
    r.reads.shift()?.ok({exit: {code: 0}})
    this.stop(r)
  }

  async advance(ms) {
    const end = this.now + ms
    for (;;) {
      await settle()
      const next = this.timers.filter(t => t.due <= end).sort((a, b) => a.due - b.due)[0]
      if (!next) break
      this.timers.splice(this.timers.indexOf(next), 1)
      this.now = next.due
      next.ok()
    }
    this.now = end
  }

  async fire(event, e, next = async x => x, signal = new AbortController().signal) {
    const found = this.hooks.find(h => h.event === event && fits(e, h.matcher))
    return found ? found.hook(this.$(signal), e, Object.assign(e => next(e), {signal})) : next(e)
  }

  async is(status, waitingFor) {
    this.state = waitingFor ? {status, waitingFor} : {status}
    await this.fire('session.state', this.state)
    await settle()
  }

  // A tool call that needs a permission. Its dialog comes with draw().
  ask(command, more = {}) {
    const dispatch = new AbortController()
    const asked = {id: 'call-' + ++this.calls, tool: 'Bash', input: {command}, ...more,
                   close: () => dispatch.abort(), verdict: 'none yet'}
    void this.fire('classic.PermissionRequest', {tool_name: asked.tool, tool_input: asked.input,
      agent_id: asked.agent, permission_mode: asked.mode || 'default', cwd: '/work'},
      async () => ({}), dispatch.signal).then(verdict => { asked.verdict = verdict })
    return asked
  }

  async draw(asked) {
    if (this.state.status !== 'waiting') await this.is('waiting', 'permission prompt')
    await this.fire('ui.render', {component: 'Ask',
      props: {tool: asked.tool, input: asked.input, tool_use_id: asked.id}})
    await settle()
  }

  async dialog(command, more) {
    const asked = this.ask(command, more)
    await this.draw(asked)
    return asked
  }

  async turn(id) {
    await this.is('busy')
    await this.fire('turn.start', {turnId: id})
    await settle()
  }

  async done(turnId, more = {}) {
    await this.fire('turn.complete', {turnId, isAborted: false, ...more})
    await settle()
  }

  // The phone's side, as the bridge sees it
  async sync() {
    this.give({type: 'sync', route: ROUTE})
    await settle()
  }

  get view() {
    return this.packets.findLast(p => p.type === 'state')
  }

  get card() {
    return this.view.requests[0]
  }

  results(id) {
    return this.packets.filter(p => p.type === 'result' && p.id === id).map(p => p.code)
  }

  // Claude has said that it took nothing, and the keys are still a way
  untaken(id) {
    return this.packets.filter(p => p.type === 'result' && p.id === id).map(p => p.untaken === true)
  }

  // Somebody submits at the terminal, or the bridge does with its keys
  async typed(kind = 'composer') {
    await this.fire('prompt.submit', {text: 'typed', origin: {kind}}, async e => ({text: e.text}))
    await settle()
  }

  async phone(type, id, more) {
    this.give({type, id, route: ROUTE, session: this.view.session, ...more})
    await settle()
  }

  send(id, more) {
    return this.phone('send', id, {text: 'text of ' + id, nonce: 'nonce-' + id, ...more})
  }

  answer(id, card, ...answers) {
    return this.phone('answer', id, {request: card.id, answers: answers.map(a => ({options: [], text: '', ...a}))})
  }

  yes(id, card = this.card) {
    return this.answer(id, card, {options: ['once']})
  }
}

const YES = {decision: {behavior: 'allow'}}
const DECLINED = {} // what the hook heard from below, and no word of its own

async function session(cut) {
  const h = await new Host(cut).start()
  await h.sync()
  return h
}

// What the module does not do yet, and where. Take it off when it does.
const open = {}

const scenarios = {
  async 'command metadata is optional, even if listing never settles'() {
    for (const commands of ['rejected', 'changed', 'pending', 'oversized']) {
      const h = await session({commands})
      equal('engine', h.view?.engine, false)
      await h.send('1')
      h.submits[0].ok({text: 'text of 1'})
      await settle()
      equal('still delivered', h.results('1'), [''])
    }
  },

  // A
  async 'a request that nobody draws is given up, also without a bridge'() {
    for (const bridge of [false, true]) {
      const h = await new Host().start()
      if (bridge) await h.sync()
      await h.turn('t1')
      const asked = h.ask('make', {agent: 'helper'})
      await h.advance(1400)
      equal('after 1.4 s', asked.verdict, 'none yet')
      await h.advance(200)
      equal('after 1.6 s', asked.verdict, DECLINED)
      // Claude can draw it only now. Then the keys are the way.
      await h.draw(asked)
      equal('drawn later', bridge && h.card.via, bridge && 'keys')
    }
  },
  async 'a request that waits behind another dialog is not given up'() {
    const h = await session()
    const first = await h.dialog('one'), second = h.ask('two', {agent: 'helper'})
    await h.advance(60000)
    equal('both still open', [first.verdict, second.verdict], ['none yet', 'none yet'])
    await h.yes('r1')
    await h.draw(second)
    equal('the second is bound', [h.card.input.command, h.card.via, h.card.agent], ['two', 'hook', 'helper'])
    await h.yes('r2')
    await h.is('busy')
    equal('verdicts', [first.verdict, second.verdict], [YES, YES])
    equal('results', [h.results('r1'), h.results('r2')], [[''], ['']])
  },

  async 'the second of two requests is confirmed too, although its dialog closes at once'() {
    // Its answer is read with the $ of its own hook, which ends with the dialog.
    const h = await session({reads: true, calls: true})
    const calls = [h.ask('one', {agent: 'a'}), h.ask('two', {agent: 'b'})]
    for (const asked of calls) {
      await h.draw(asked)
      await h.yes('r-' + asked.id)
      asked.close()
      await settle()
    }
    await h.is('busy')
    await h.advance(20000)
    equal('verdicts', calls.map(c => c.verdict), [YES, YES])
    equal('results', calls.map(c => h.results('r-' + c.id)), [[''], ['']])
  },

  // C
  async '/clear and /resume carry on with the new id, whenever Claude binds it'() {
    for (const reason of ['clear', 'resume']) for (const early of [true, false]) {
      const h = await session()
      const last = h.packets.length
      await h.fire('session.end', {reason, sessionId: 'first'})
      await settle()
      equal('the old relay', h.relays.map(r => r.alive), [false])
      if (early) h.id = 'second'
      await h.fire('classic.SessionStart', {source: reason, session_id: 'second', cwd: '/other'})
      h.id = 'second'
      await h.sync()
      equal('relays', h.relays.map(r => r.alive), [false, true])
      equal('nothing went out in between', h.packets.length, last + 1)
      equal('its view', [h.view.session, h.view.cwd], ['second', '/other'])
      await h.send('new')
      await h.send('old', {session: 'first'})
      equal('submitted', h.submits.map(s => s.text), ['text of new'])
      equal('for the old id', h.results('old'), ['changed'])
      await h.advance(5000)
      equal('and no further relay', h.relays.length, 2)
    }
  },

  // D
  async 'messages into a running turn are confirmed after 400 ms and wait by name'() {
    const h = await session()
    await h.turn('t1')
    for (const id of ['1', '2', '3']) {
      await h.send(id)
      equal('at once', h.results(id), [])
      await h.advance(400)
      equal('after 400 ms', h.results(id), [''])
    }
    equal('waiting', h.view.queued.map(q => q.nonce), ['nonce-1', 'nonce-2', 'nonce-3'])
    // The rows come in another order than the messages. Each keeps its nonce.
    for (const id of ['3', '1', '2'])
      await h.fire('session.append', {door: 'prompt', uuid: 'row-' + id,
        origin: {kind: 'plugin', name: 'herdr-link', asUser: true},
        message: {content: [{type: 'text', text: 'text of ' + id}]}})
    for (const s of h.submits) s.ok({text: s.text})
    await settle()
    equal('echoes', h.view.echoes, {'nonce-1': 'row-1', 'nonce-2': 'row-2', 'nonce-3': 'row-3'})
    equal('nothing waits', h.view.queued, [])
    equal('one result each', ['1', '2', '3'].map(id => h.results(id)), [[''], [''], ['']])
  },
  async 'a short message inside of a longer one keeps its own row'() {
    const h = await session()
    await h.turn('t1')
    for (const [id, text] of [['1', 'pears'], ['2', 'water the pears  \n today ']]) {
      await h.send(id, {text})
      await h.advance(400)
    }
    for (const [uuid, text] of [['row-2', 'While you were working:\nwater the pears\ntoday'], ['row-1', 'While you were working:\npears']])
      await h.fire('session.append', {door: 'attachment', uuid, origin: {kind: 'plugin', name: 'herdr-link', asUser: true},
        message: {content: [{type: 'text', text}]}})
    await settle()
    equal('echoes', h.view.echoes, {'nonce-1': 'row-1', 'nonce-2': 'row-2'})
  },
  async 'of two waiting messages one is refused'() {
    const h = await session()
    await h.turn('t1')
    await h.send('1')
    await h.advance(400)
    await h.send('2')
    h.submits[1].ok({drop: 'a hook said no'})
    await h.advance(400)
    equal('results', [h.results('1'), h.results('2')], [[''], ['unavailable']])
    equal('the other one waits', h.view.queued.map(q => q.nonce), ['nonce-1'])
    await h.send('3')
    await h.advance(400)
    equal('and more can follow', h.results('3'), [''])
    await h.send('1', {nonce: 'nonce-1'})
    equal('the same nonce is never sent again', [h.submits.length, h.results('1')], [3, ['', 'unknown']])
  },

  // E
  async 'a Yes for a dialog that the Mac has just answered does not reach the next one'() {
    const h = await session()
    const first = h.ask('one', {agent: 'a'}), second = h.ask('two', {agent: 'b'})
    await h.draw(first)
    const old = h.card
    await h.yes('r1') // the Mac was faster, and the next dialog is not drawn yet
    await h.draw(second)
    equal('the next dialog', [h.card.input.command, h.card.via, second.verdict], ['two', 'hook', 'none yet'])
    equal('one result', h.results('r1').length, 1)
    await h.yes('r2', old)
    equal('later it is refused', [h.results('r2'), second.verdict], [['prompt_changed'], 'none yet'])
  },
  async 'an answer after the dialog has gone is refused'() {
    const h = await session()
    const asked = await h.dialog('one'), old = h.card
    h.state = {status: 'busy'} // Claude knows it already, the event is on its way
    await h.yes('r1', old)
    equal('result', [h.results('r1'), asked.verdict], [['prompt_changed'], 'none yet'])
    await h.is('busy')
    equal('the card has gone', [h.view.requests, asked.verdict], [[], DECLINED])
  },

  // F
  async 'two dialogs in a row, the first answered on the Mac'() {
    for (const between of [true, false]) {
      const h = await session()
      const first = await h.dialog('one'), one = h.card.id
      if (between) await h.is('busy')
      const second = await h.dialog('two') // without: both changes came as one, still waiting
      equal('the card', [h.card.input.command, h.card.via, h.card.id === one], ['two', 'hook', false])
      equal('verdicts', [first.verdict, second.verdict], [DECLINED, 'none yet'])
    }
  },

  // G
  async 'two identical calls are left to the keys'() {
    const h = await session()
    const calls = [h.ask('same', {agent: 'a'}), h.ask('same', {agent: 'b'})]
    for (const asked of calls) {
      await h.draw(asked)
      equal('via', h.card.via, 'keys')
      await h.yes('r-' + asked.id)
      equal('no answer through a hook', h.results('r-' + asked.id), ['prompt_changed'])
    }
    await h.is('busy')
    equal('verdicts', calls.map(c => c.verdict), [DECLINED, DECLINED])
  },

  // H
  async 'two hundred dialogs leave nothing behind'() {
    const h = await session()
    const calls = []
    for (let i = 0; i < 200; i++) {
      calls.push(await h.dialog('command ' + i))
      if (i % 2) await h.yes('r' + i)
      await h.is('busy')
    }
    equal('verdicts', calls.map(c => c.verdict), calls.map((_, i) => i % 2 ? YES : DECLINED))
    equal('few reads are left over', h.relays[0].reads.length < 30, true)
    await h.is('idle')
    await h.send('1')
    h.submits[0].ok({text: 'text of 1'})
    await settle()
    equal('and it still listens', h.results('1'), [''])
  },

  // I, J
  async 'a dialog of another kind takes the old card away'() {
    for (const phone of [true, false]) {
      const h = await session()
      const asked = await h.dialog('one')
      if (phone) await h.yes('r1')
      await h.is('waiting', 'sandbox request')
      equal('no card', [h.view.requests, h.view.waitingFor], [[], 'sandbox request'])
      equal('verdict and result', [asked.verdict, h.results('r1')], phone ? [YES, ['']] : [DECLINED, []])
    }
  },

  // K
  async 'a message that a hook of the user holds up is confirmed before the bridge gives up'() {
    const h = await session()
    await h.send('1')
    await h.advance(9900)
    equal('after 9.9 s', h.results('1'), [])
    await h.send('2')
    equal('one at a time', h.results('2'), ['busy'])
    await h.advance(200)
    equal('after 10.1 s', h.results('1'), [''])
    h.submits[0].ok({text: 'text of 1'})
    await settle()
    equal('one result', h.results('1'), [''])
    await h.send('3')
    h.submits[1].no(new Error('no'))
    await h.advance(20000)
    equal('a failed one is uncertain', h.results('3'), ['unknown'])
  },

  // L
  async 'no message goes in while a dialog is open'() {
    const h = await session()
    await h.dialog('one')
    await h.send('1')
    await h.is('waiting', 'dialog open')
    await h.send('2')
    equal('results', [h.results('1'), h.results('2'), h.submits], [['prompt_pending'], ['prompt_pending'], []])
  },

  // M
  async 'questions are answered whole, by the phone or on the Mac'() {
    const questions = [{question: 'Which?', options: [{label: 'Blue', preview: 'Sky'}, {label: 'Red'}]},
                       {question: 'Shapes?', multiSelect: true, options: [{label: 'Square'}, {label: 'Circle'}]},
                       {question: 'Name?', kind: 'text'}]
    for (const phone of [true, false]) {
      const h = await session()
      let mac
      const result = h.fire('tool.call', {tool: 'AskUserQuestion', tool_use_id: 'q', agentId: 'helper'},
                            () => new Promise(ok => { mac = ok }))
      await h.is('waiting', 'input needed')
      await h.fire('ui.render', {component: 'AskUserQuestion', props: {tool_use_id: 'q', questions}})
      await settle()
      const card = h.card
      equal('the card', [card.kind, card.via, card.agent, card.input.questions],
            ['choice', 'hook', 'helper', questions])
      const native = {result: {questions, answers: {}}, ref: {}}
      if (!phone) mac(native)
      await settle()
      await h.answer('r1', card, {options: ['1']}, {options: ['1', '2'], text: 'Star'}, {text: 'Ada'})
      await h.is('busy')
      equal('no card is left', h.view.requests, [])
      if (phone) {
        equal('what Claude hears', await result, {result: {questions, annotations: {'Which?': {preview: 'Sky'}},
          answers: {'Which?': 'Blue', 'Shapes?': 'Square, Circle, Star', 'Name?': 'Ada'}}})
        equal('result', h.results('r1'), [''])
      } else {
        equal('the answer of the Mac stays the same object', await result === native, true)
        equal('the phone is late', h.results('r1'), ['prompt_changed'])
      }
    }
  },

  // An answer that Claude ignores
  async 'an ignored Yes is given back after 2.5 s, for the keys'() {
    const h = await session()
    const asked = await h.dialog('one'), old = h.card.id
    await h.yes('r1')
    equal('answered', [asked.verdict, h.view.requests, h.results('r1')], [YES, [], []])
    await h.draw(asked) // the dialog is still there
    await h.advance(2400)
    equal('after 2.4 s', [h.view.requests, h.results('r1')], [[], []])
    await h.advance(200)
    equal('after 2.6 s', h.results('r1'), ['unavailable'])
    equal('the card', [h.card.via, h.card.input.command, h.card.id === old], ['keys', 'one', false])
    await h.is('busy')
    equal('answered with keys', [h.view.requests, h.results('r1')], [[], ['unavailable']])
  },
  async 'a Yes that Claude takes is confirmed once'() {
    const h = await session()
    await h.dialog('one')
    await h.yes('r1')
    await h.is('busy')
    await h.dialog('two')
    await h.advance(5000)
    equal('result', h.results('r1'), [''])
    equal('the next card is not touched', [h.card.input.command, h.card.via], ['two', 'hook'])
  },
  async 'in auto and plan mode the keys answer from the start'() {
    for (const mode of ['auto', 'plan']) {
      const h = await session()
      const asked = await h.dialog('one', {mode})
      equal(mode, [asked.verdict, h.card.via, h.card.input.command], [DECLINED, 'keys', 'one'])
      await h.is('busy')
      equal('it goes', h.view.requests, [])
      const plan = h.ask('', {mode, tool: 'ExitPlanMode', input: {plan: '# Build'}})
      await h.is('waiting', 'permission prompt')
      equal('a plan', [plan.verdict, h.card.kind, h.card.via, h.card.input.plan],
            [DECLINED, 'plan', 'keys', '# Build'])
    }
  },

  // The relay
  async 'a relay that ends is opened again for as long as the session lives, ever more slowly'() {
    const h = await session()
    for (const [ends, pause] of [1, 2, 4, 8, 16, 30, 30, 30].entries()) {
      const asked = await h.dialog('command ' + ends)
      h.exit()
      await settle()
      equal('an open request is let go', asked.verdict, DECLINED)
      await h.advance(pause * 1000 - 100)
      equal(`${ends}: just before ${pause} s`, h.relays.length, ends + 1)
      await h.advance(200)
      equal(`${ends}: after ${pause} s`, h.relays.length, ends + 2)
      await h.is('idle')
      await h.sync()
      equal('it knows the session', [h.view.session, h.view.cwd, h.view.status], ['first', '/work', 'idle'])
    }
    await h.advance(61000) // a healthy minute, and the next end is a first one
    h.exit()
    await h.advance(1100)
    equal('quick again', h.relays.length, 10)
  },
  async 'what cannot be opened is tried again, from the first time on'() {
    const h = new Host()
    h.broken = true
    await h.start()
    equal('the hooks are there all the same', h.hooks.some(x => x.event === 'turn.start'), true)
    await h.turn('t1')
    await h.advance(200000)
    equal('tried', [h.relays.length, h.tries > 6, h.tries < 14], [0, true, true])
    h.broken = false
    await h.advance(31000)
    equal('there', h.relays.map(r => r.alive), [true])
    await h.sync()
    equal('and it knows the turn', [h.view.session, h.view.turn], ['first', 't1'])
    h.exit()
    h.broken = true
    await h.advance(100000)
    h.broken = false
    await h.advance(31000)
    equal('there again', h.relays.map(r => r.alive), [false, true])
  },
  async 'no relay is opened after the end of the session'() {
    for (const first of ['relay', 'session']) {
      const h = await session()
      if (first === 'relay') { h.exit(); await h.advance(500) }
      await h.fire('session.end', {reason: 'prompt_input_exit', sessionId: 'first'})
      await h.advance(60000)
      equal('relays', h.relays.map(r => r.alive), [false])
    }
  },
  async 'a relay that was still being opened when the conversation changed belongs to the new one'() {
    const h = await session()
    h.exit()
    h.slow = 500 // it is asked for after 1 s and comes half a second later
    await h.advance(1200)
    await h.fire('session.end', {reason: 'clear', sessionId: 'first'})
    h.id = 'second'
    await h.fire('classic.SessionStart', {source: 'clear', session_id: 'second', cwd: '/other'})
    await h.advance(5000)
    equal('one relay is alive', h.relays.filter(r => r.alive).length, 1)
    await h.sync()
    equal('its view', [h.view.session, h.view.cwd], ['second', '/other'])
  },
  async 'a relay that comes after the end of the session is closed'() {
    const h = await session()
    h.exit()
    h.slow = 500
    await h.advance(1200)
    await h.fire('session.end', {reason: 'prompt_input_exit', sessionId: 'first'})
    await h.advance(60000)
    equal('none is alive', h.relays.filter(r => r.alive), [])
  },
  async '/branch carries on with the new id, however Claude tells of it'() {
    for (const told of ['load', 'start', 'both']) {
      const h = await session()
      await h.turn('t1')
      h.id = 'second'
      if (told !== 'start')
        await h.fire('session.load', {id: 'second'}, async () => ({id: 'second'}))
      if (told !== 'load')
        await h.fire('classic.SessionStart', {source: 'fork', session_id: 'second', cwd: '/work'})
      await h.advance(5000)
      equal('one new relay', h.relays.map(r => r.alive), [false, true])
      await h.sync()
      equal('its view', [h.view.session, h.view.turn], ['second', null])
      await h.is('idle')
      await h.send('old', {session: 'first'})
      await h.send('new')
      equal('submitted', [h.submits.map(s => s.text), h.results('old')], [['text of new'], ['changed']])
    }
    const h = await session()
    await h.fire('session.load', {}, async () => ({skip: 'no'}))
    await h.fire('session.load', {messages: []}, async () => ({id: 'first'})) // a rewind
    equal('the same one goes on', h.relays.map(r => r.alive), [true])
  },

  // After Esc at the Mac
  async 'after a stop at the Mac Claude takes nothing from here, until somebody types there'() {
    const h = await session()
    equal('at first', h.view.held, false)
    await h.turn('t1')
    await h.fire('session.stop', {isTurnRunning: true, source: 'user', via: 'terminal'})
    await settle()
    equal('held', h.view.held, true)
    await h.done('t1', {isAborted: true})
    await h.is('idle')
    await h.typed('task-notification')
    equal('no person did that', h.view.held, true)
    h.exit()
    await h.advance(1100)
    await h.sync()
    equal('a new relay does not end it', h.view.held, true)
    await h.typed()
    equal('typed', h.view.held, false)
  },
  async 'what Claude refuses at once can still be typed, and says so'() {
    for (const running of [false, true]) {
      const h = await session()
      if (running) await h.turn('t1')
      await h.send('1')
      h.submits[0].ok({drop: 'not now'})
      await settle()
      equal('result', [h.results('1'), h.untaken('1')], [['unavailable'], [true]])
      equal('learnt', [h.view.held, h.view.queued], [true, []])
      await h.typed()
      await h.send('2')
      h.submits[1].ok({drop: 'blocked by a UserPromptSubmit hook'})
      await settle()
      equal('a hook of the user', [h.results('2'), h.untaken('2'), h.view.held], [['unavailable'], [false], false])
    }
  },
  async 'a receipt in a form nobody knows is uncertain, and never goes to the keys'() {
    for (const result of [{declined: 'not now'}, {}, {status: 'entered'}]) {
      const h = await session()
      await h.send('1')
      h.submits[0].ok(result)
      await settle()
      equal('uncertain', [h.results('1'), h.untaken('1'), h.view.held], [['unknown'], [false], false])
    }
  },
  async 'what a hook puts beside the words does not make them uncertain'() {
    const h = await session()
    await h.send('1')
    h.submits[0].ok({text: 'text of 1', context: ['from a hook'], origin: {kind: 'plugin', name: 'herdr-link', asUser: true}})
    await settle()
    equal('arrived', h.results('1'), [''])
  },
  async 'only words that fit stand for a receipt'() {
    for (const text of ['text of 1', 'other words']) {
      const h = await session()
      await h.send('1')
      await h.fire('session.append', {door: 'prompt', uuid: 'row', origin: {
        kind: 'plugin', name: 'herdr-link', asUser: true}, message: {content: [{type: 'text', text}]}})
      h.submits[0].ok({status: 'different'})
      await settle()
      equal('receipt', h.results('1'), [text === 'text of 1' ? '' : 'unknown'])
    }
  },
  async 'a message that is dropped after it was confirmed is named'() {
    const h = await session()
    await h.turn('t1')
    for (const id of ['1', '2']) {
      await h.send(id)
      await h.advance(400)
    }
    equal('both confirmed', [h.results('1'), h.results('2'), h.view.dropped], [[''], [''], []])
    h.submits[0].ok({drop: 'its batch ended before its turn'})
    h.submits[1].ok({text: 'text of 2'})
    await settle()
    equal('only the first', [h.view.dropped, h.view.queued, h.view.held], [['nonce-1'], [], false])
    equal('and no second result', [h.results('1'), h.results('2')], [[''], ['']])
  },
  async 'a text that another mod has changed has arrived'() {
    const h = await session()
    await h.send('1')
    h.submits[0].ok({text: 'text of 1, masked'})
    await settle()
    equal('result', h.results('1'), [''])
  },

  async 'a refusal is told in the words of Claude itself'() {
    const no = /^The user doesn't want to proceed with this tool use\./
    for (const [answer, agent, stops, ends] of [
      [{options: ['no']}, undefined, true, /wait for the user to tell you how to proceed\.$/],
      [{options: ['no']}, 'helper', undefined, /wait for the user to tell you how to proceed\.$/],
      [{text: 'use a copy'}, undefined, undefined, /To tell you how to proceed, the user said:\nuse a copy$/],
      [{options: ['no'], text: 'use a copy'}, undefined, undefined, /the user said:\nuse a copy$/]]) {
      const h = await session()
      await h.turn('t1')
      const asked = await h.dialog('one', {agent})
      await h.answer('r1', h.card, answer)
      await h.is('busy')
      const {behavior, message, interrupt} = asked.verdict.decision
      equal('refused', [behavior, interrupt, no.test(message), ends.test(message)], ['deny', stops, true, true])
    }
  },

  // A background agent
  async 'a dialog of a background agent outlives the main turn'() {
    for (const mode of ['default', 'auto']) { // bound to its hook, and for the keys
      const h = await session()
      await h.turn('t1')
      const asked = await h.dialog('one', {agent: 'helper', mode}), card = h.card
      equal('via', card.via, mode === 'auto' ? 'keys' : 'hook')
      await h.done('t1')
      equal('the same card', [h.card, h.view.turn], [card, null])
      if (mode === 'auto') continue
      await h.yes('r1')
      await h.is('busy')
      equal('answered', [asked.verdict, h.results('r1')], [YES, ['']])
    }
  },

  // Sizes and words
  async 'a request that is too large stays on the terminal and the relay lives'() {
    const h = await session()
    // Three bytes for each character, and still short enough to be sent
    const large = await h.dialog('', {tool: 'Write', input: {file_path: '/work/a', content: '山'.repeat(499000)}})
    equal('it fits', h.card?.input.content.length, 499000)
    await h.is('busy')
    for (const size of [500000, 1400000, 5000000]) {
      const larger = await h.dialog('', {tool: 'Write', input: {file_path: '/work/a', content: '山'.repeat(size)}})
      equal('no card', [h.view.requests, h.view.status], [[], 'waiting'])
      await h.is('busy')
      equal('verdicts', [large.verdict, larger.verdict], [DECLINED, DECLINED])
    }
    const small = await h.dialog('small')
    equal('the next one', [h.card.input.command, h.relays.length], ['small', 1])
    await h.yes('r1')
    await h.is('busy')
    equal('answered', [small.verdict, h.results('r1')], [YES, ['']])
  },
  async 'an unknown status is passed on and holds nothing up'() {
    const h = await session()
    const asked = await h.dialog('one')
    await h.is('dreaming')
    equal('the view', [h.view.status, h.view.requests, asked.verdict], ['dreaming', [], DECLINED])
    await h.is('waiting', 'a new kind of dialog')
    equal('the view', [h.view.status, h.view.waitingFor], ['waiting', 'a new kind of dialog'])
    await h.is('idle')
    await h.send('1')
    h.submits[0].ok({text: 'text of 1'})
    await settle()
    equal('and then', [h.view.status, h.results('1')], ['idle', ['']])
  },
}

// B
for (const reads of [true, false]) for (const calls of [true, false])
  scenarios[`a dialog closed with Esc, the host ${reads ? 'cuts' : 'keeps'} its reads and ${
    calls ? 'cuts' : 'keeps'} its calls`] = async () => {
    const h = await session({reads, calls})
    await h.turn('t1')
    const asked = await h.dialog('one')
    asked.close()
    await settle()
    await h.done('t1', {isAborted: true})
    await h.is('idle')
    equal('closed', [asked.verdict, h.view.requests, h.view.turn, h.view.status], [DECLINED, [], null, 'idle'])
    for (const id of ['1', '2', '3']) {
      await h.send(id)
      h.submits.at(-1)?.ok({text: 'text of ' + id})
      await h.advance(20000)
      equal('message ' + id, h.results(id), [''])
    }
    equal('one relay all the time', h.relays.map(r => r.alive), [true])
  }

for (const [name, run] of Object.entries(scenarios)) {
  const line = {name, ok: true}
  try {
    await run()
  } catch (e) {
    Object.assign(line, {ok: false, expected: e.expected, got: e.got ?? String(e.stack ?? e)})
  }
  if (open[name]) line.open = open[name]
  console.log(JSON.stringify(line))
}
