import test from 'node:test'
import assert from 'node:assert/strict'
import './lib/figdoc.js'
import './lib/ops.js'

const { FigDoc, FigOps } = globalThis

// Match the Python bridge. Runtime __snapshots must not mask replay failures.
const reload = doc => JSON.parse(JSON.stringify(doc))
const title = value => ({op: 'set_doc_title', title: String(value)})

function edit(doc, op, checkpoint = false) {
  return FigOps.applyAll(doc, Array.isArray(op) ? op : [op], {checkpoint}).doc
}

function movedGroup() {
  const labels = ['t1', 't2'].map(id => ({
    op: 'add_element',
    element: {id, type: 'text', text: id, transform: {x: 2, y: 5, w: 30, h: 5}}
  }))
  const doc = edit(FigDoc.create(), labels)
  const grouped = edit(doc, {op: 'group', targets: ['t1', 't2']})
  const id = grouped.elements.find(el => el.type === 'group').id
  const moved = edit(grouped, {op: 'move', targets: [id], dx: 8, dy: 3})
  return {id, moved, latest: reload(edit(moved, title('later')))}
}

test('an automatically named group keeps its ID and subsequent moves on JSON replay', () => {
  const {id, moved, latest} = movedGroup()
  assert.equal(latest.history[1].ops[0].id, id)
  const replayed = FigOps.revertTo(latest, 3)
  assert.deepEqual(replayed.elements, moved.elements)
  const {x, y} = replayed.elements.find(el => el.id === id).transform
  assert.deepEqual([x, y], [10, 8])
})

test('a legacy group without a recorded ID fails explicitly instead of dropping its move', () => {
  const {latest} = movedGroup()
  delete latest.history[1].ops[0].id
  const original = reload(latest)
  assert.throws(() => FigOps.revertTo(latest, 3), /group|分组/i)
  assert.deepEqual(latest, original)
})

function numberedTitles(count, checkpoint = false) {
  let doc = FigDoc.create()
  for (let i = 1; i <= count; i++) doc = reload(edit(doc, title(i), checkpoint))
  return doc
}

test('public single-operation replay never takes ownership of the input', () => {
  const doc = FigDoc.create()
  const before = reload(doc)
  const result = FigOps.apply(doc, title('replayed'), {replay: true, privateReplay: true})
  assert.equal(result.doc.title, 'replayed')
  assert.notEqual(result.doc, doc)
  assert.deepEqual(reload(doc), before)
})

test('pruning verifies origin, nested and repeated revert targets on isolated states', () => {
  const doc = numberedTitles(FigOps.MAX_HISTORY)
  const at = rev => doc.history[rev - 1]
  const revert = (rev, target) => Object.assign(at(rev), {kind: 'revert', revert_to: target, ops: []})
  const add = () => ({op: 'add_element', element: {
    id: 'label', type: 'text', text: 'text', transform: {x: 2, y: 5, w: 30, h: 5}
  }})
  at(2).ops = [add()]
  at(3).ops = [{op: 'delete', targets: ['label']}]
  revert(4, 2)
  at(5).ops = [{op: 'delete', targets: ['label']}]
  revert(6, 4)
  revert(7, 2)
  revert(8, 1)
  const next = reload(edit(doc, title('next')))
  assert.equal(next.meta.history_origin.rev, 1)
  assert.equal(next.history.length, FigOps.MAX_HISTORY)
  assert.equal(FigOps.ensureSnapshot(next, 6).elements[0].id, 'label')
  assert.equal(FigOps.ensureSnapshot(next, 8).elements.length, 0)

  // A delete after a revert must not mutate the saved revision. The
  // duplicate ID can be caught only by executing the full replay.
  for (const [rev, target] of [[7, 4], [8, 2]]) {
    const bad = reload(doc)
    bad.history[rev - 1] = {...at(9), rev, base_rev: rev - 1, ops: [add()]}
    assert.equal(bad.history[rev - 2].revert_to, target)
    const before = reload(bad)
    assert.throws(() => edit(bad, title('reject')), /已存在/)
    assert.deepEqual(bad, before)
  }
})

test('pruning refuses missing targets, broken links and invalid ops without publishing changes', () => {
  const doc = numberedTitles(FigOps.MAX_HISTORY + 1)
  assert.equal(doc.meta.history_origin.rev, 1)
  for (const [patch, expected] of [
    [{kind: 'revert', revert_to: 0}, /仍需 rev 0/],
    [{kind: 'revert', revert_to: 102}, /仍需 rev 102/],
    [{base_rev: 96}, /不连续/],
    [{ops: [null]}, /op 必须是对象/],
    [{ops: [{op: 'unsupported'}]}, /未知操作类型/]
  ]) {
    const bad = reload(doc)
    Object.assign(bad.history[99], patch)
    const before = reload(bad)
    assert.throws(() => edit(bad, title('reject')), expected)
    assert.deepEqual(bad, before)
  }
})

test('branching at the oldest retained revision continues from the advanced origin', () => {
  const doc = numberedTitles(205)
  assert.equal(doc.meta.history_origin.rev, 5)
  assert.equal(doc.history[0].rev, 6)
  const reverted = reload(FigOps.revertTo(doc, 6))
  assert.equal(reverted.title, '6')
  assert.equal(reverted.meta.history_origin.rev, 6)
  const branch = reload(edit(reverted, title('branch')))
  assert.deepEqual(branch.history.map(rec => [rec.rev, rec.base_rev]), [[7, 6]])
  const undone = reload(FigOps.undo(branch))
  assert.equal(undone.title, '6')
  assert.equal(FigOps.redo(undone).title, 'branch')
})

for (const [action, perform] of [
  ['edit', doc => edit(doc, title(201))],
  ['revert', doc => FigOps.revertTo(doc, 199)]
]) {
  test('200 pinned checkpoints reject ' + action + ' without discarding the latest record', () => {
    const doc = numberedTitles(200, true)
    assert.equal(doc.history.length, 200)
    assert.ok(doc.history.every(record => record.checkpoint))
    const original = reload(doc)
    assert.throws(() => perform(doc), /checkpoint|检查点|裁剪|历史/i)
    assert.deepEqual(doc, original)
    assert.equal(doc.history.at(-1).rev, 200)
    assert.equal(doc.title, '200')
  })
}

test('branch edits never rewrite the redo path of the original document', () => {
  const one = edit(FigDoc.create(), title('first'))
  const two = edit(one, title('second'))
  const back = FigOps.revertTo(two, 1)
  const branch = edit(back, title('branch'))
  assert.equal(FigOps.redo(back).title, 'second')
  assert.equal(FigOps.revertTo(two, 2).title, 'second')
  assert.equal(FigOps.revertTo(branch, 2).title, 'branch')
})

test('an imported JSON object cannot override a persisted revision with runtime snapshots', () => {
  const one = edit(FigDoc.create(), title('first'))
  const file = reload(edit(one, title('second')))
  file.__snapshots = {1: {...one, title:'foreign'}}
  const preview = reload(file)
  assert.equal(FigOps.revertTo(file, 1).title, 'first')
  assert.equal(FigOps.ensureSnapshot(preview, 1).title, 'first')
  const next = FigDoc.touch(preview)
  FigOps.inheritSnapshots(next, preview)
  assert.equal(FigOps.revertTo(next, 1).title, 'first')
})
