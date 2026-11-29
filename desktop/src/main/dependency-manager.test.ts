import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { overallFromStates, topoLayers } from './dependency-manager'
import { DependencyState, DependencyTask } from './dependency-types'

describe('dependency topo ordering', () => {
  it('orders dependencies before dependents', () => {
    const tasks: DependencyTask[] = [
      {
        id: 'b',
        name: 'B',
        description: '',
        weight: 1,
        dependsOn: ['a'],
        detect: async () => 'skip',
        install: async () => {},
      },
      {
        id: 'a',
        name: 'A',
        description: '',
        weight: 1,
        dependsOn: [],
        detect: async () => 'skip',
        install: async () => {},
      },
      {
        id: 'c',
        name: 'C',
        description: '',
        weight: 1,
        dependsOn: ['b'],
        detect: async () => 'skip',
        install: async () => {},
      },
    ]
    const layers = topoLayers(tasks)
    assert.equal(layers.length, 3)
    assert.deepEqual(layers[0].map((t) => t.id), ['a'])
    assert.deepEqual(layers[1].map((t) => t.id), ['b'])
    assert.deepEqual(layers[2].map((t) => t.id), ['c'])
  })

  it('runs independent tasks in the same layer', () => {
    const tasks: DependencyTask[] = [
      {
        id: 'x',
        name: 'X',
        description: '',
        weight: 1,
        dependsOn: [],
        detect: async () => 'skip',
        install: async () => {},
      },
      {
        id: 'y',
        name: 'Y',
        description: '',
        weight: 1,
        dependsOn: [],
        detect: async () => 'skip',
        install: async () => {},
      },
    ]
    const layers = topoLayers(tasks)
    assert.equal(layers.length, 1)
    assert.equal(layers[0].length, 2)
  })
})

describe('overall progress', () => {
  const base = (partial: Partial<DependencyState> & { id: string }): DependencyState => ({
    name: partial.id,
    description: '',
    status: 'pending',
    progress: null,
    currentOperation: '',
    canRetry: true,
    logs: [],
    weight: 1,
    dependsOn: [],
    ...partial,
  })

  it('reflects completed weights', () => {
    const states = [
      base({ id: 'a', status: 'completed', progress: 100, weight: 1 }),
      base({ id: 'b', status: 'pending', progress: 0, weight: 1 }),
    ]
    const { percent } = overallFromStates(states)
    assert.equal(percent, 50)
  })

  it('includes partial download progress', () => {
    const states = [
      base({ id: 'a', status: 'completed', progress: 100, weight: 1 }),
      base({ id: 'b', status: 'downloading', progress: 50, weight: 1 }),
    ]
    const { percent } = overallFromStates(states)
    assert.equal(percent, 75)
  })

  it('does not report 100% when a dependency failed', () => {
    const states = [
      base({ id: 'a', status: 'completed', progress: 100, weight: 1 }),
      base({ id: 'b', status: 'failed', progress: 40, weight: 1 }),
    ]
    const { percent } = overallFromStates(states)
    assert.ok(percent < 100)
  })
})