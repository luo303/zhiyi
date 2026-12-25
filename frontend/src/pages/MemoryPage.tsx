import { useEffect, useState } from 'react'
import {
  createMemory,
  decideMemoryCandidate,
  errorMessage,
  getMemoryCandidates,
  getMemoryProfile,
  getMemories,
  getMemorySettings,
  getMemoryVersions,
  setMemorySettings,
  updateMemory,
} from '../api'
import { formatDate } from '../format'
import type {
  MemoryCandidate,
  MemoryCategory,
  MemoryItem,
  MemoryMode,
  MemoryProfile,
  MemoryVersion,
} from '../types'

const CATEGORY_LABELS: Record<MemoryCategory, string> = {
  profile: '画像',
  preference: '偏好',
  habit: '习惯',
  goal: '目标',
  project: '项目/课程',
  rule: '协作规则',
}

const CATEGORY_OPTIONS = Object.entries(CATEGORY_LABELS) as [MemoryCategory, string][]

const ACTION_LABELS: Record<MemoryCandidate['action'], string> = {
  create: '新增记忆',
  update: '修改记忆',
  reinforce: '再次确认',
}

const CERTAINTY_LABELS: Record<MemoryCandidate['certainty'], string> = {
  explicit: '用户明确表达',
  inferred: '模型推断',
}

const MODE_HELP: Record<MemoryMode, string> = {
  auto: '对话完成后会在后台提炼：你明确说出的新信息可自动保存；修改和推断会进入待确认。',
  suggest: '只把提炼结果放进待确认，你确认后才会进入长期记忆。',
  off: '关闭长期记忆：不提炼、不注入，已保存的记忆仍保留，可稍后重新开启。',
}

function categoryClass(category: MemoryCategory): string {
  return `category category-${category}`
}

function sourceLabel(memory: MemoryItem): string {
  if (memory.source === 'manual') return '手动添加'
  if (memory.source === 'chat') return memory.automatic ? '自动提炼' : '来自对话'
  return '未知来源'
}

function VersionList({ versions }: { versions: MemoryVersion[] }) {
  return (
    <div className="version-list">
      {versions.map((version) => (
        <div className="version-item" key={version.version}>
          <div className="version-head">
            <strong>v{version.version}</strong>
            <span>{version.status === 'active' ? '生效' : '归档'}</span>
            <span>{version.source === 'manual' ? '手动' : version.automatic ? '自动提炼' : '来自对话'}</span>
            <span className="muted small">{formatDate(version.created_at)}</span>
          </div>
          <div className="version-value">{version.value}</div>
          {version.evidence && <div className="version-evidence">“{version.evidence}”</div>}
        </div>
      ))}
    </div>
  )
}

export default function MemoryPage() {
  const [memories, setMemories] = useState<MemoryItem[]>([])
  const [profile, setProfile] = useState<MemoryProfile>({ facts: [], behavior: [] })
  const [candidates, setCandidates] = useState<MemoryCandidate[]>([])
  const [mode, setMode] = useState<MemoryMode>('auto')
  const [tab, setTab] = useState<'profile' | 'all' | 'pending'>('profile')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [showCreate, setShowCreate] = useState(false)
  const [newCategory, setNewCategory] = useState<MemoryCategory>('preference')
  const [newScope, setNewScope] = useState('')
  const [newValue, setNewValue] = useState('')
  const [editingId, setEditingId] = useState<number | null>(null)
  const [editCategory, setEditCategory] = useState<MemoryCategory>('preference')
  const [editScope, setEditScope] = useState('')
  const [editValue, setEditValue] = useState('')
  const [openHistoryId, setOpenHistoryId] = useState<number | null>(null)
  const [history, setHistory] = useState<MemoryVersion[] | null>(null)

  async function loadData(showSpinner = true) {
    if (showSpinner) setLoading(true)
    setError('')
    try {
      const [memoryRows, profileData, candidateRows, settingsData] = await Promise.all([
        getMemories(),
        getMemoryProfile(),
        getMemoryCandidates(),
        getMemorySettings(),
      ])
      setMemories(memoryRows)
      setProfile(profileData)
      setCandidates(candidateRows)
      setMode(settingsData.mode)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      if (showSpinner) setLoading(false)
    }
  }

  useEffect(() => {
    void loadData()
  }, [])

  async function handleModeChange(nextMode: MemoryMode) {
    setBusy('mode')
    setError('')
    try {
      const result = await setMemorySettings(nextMode)
      setMode(result.mode)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  async function handleCreate() {
    const value = newValue.trim()
    if (!value) {
      setError('请填写记忆内容')
      return
    }
    setBusy('create')
    setError('')
    try {
      await createMemory({
        category: newCategory,
        value,
        scope: newScope.trim(),
      })
      setNewValue('')
      setNewScope('')
      setNewCategory('preference')
      setShowCreate(false)
      await loadData(false)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  function startEdit(memory: MemoryItem) {
    setEditingId(memory.id)
    setEditCategory(memory.category)
    setEditScope(memory.scope)
    setEditValue(memory.value)
    setError('')
  }

  async function handleSaveEdit(memory: MemoryItem) {
    const value = editValue.trim()
    if (!value) {
      setError('请填写记忆内容')
      return
    }
    setBusy(`edit-${memory.id}`)
    setError('')
    try {
      await updateMemory(memory.id, {
        expected_version: memory.version,
        category: editCategory,
        value,
        scope: editScope.trim(),
      })
      setEditingId(null)
      setOpenHistoryId(null)
      setHistory(null)
      await loadData(false)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  async function handleToggleStatus(memory: MemoryItem) {
    setBusy(`status-${memory.id}`)
    setError('')
    try {
      await updateMemory(memory.id, {
        expected_version: memory.version,
        status: memory.status === 'active' ? 'archived' : 'active',
      })
      setOpenHistoryId(null)
      setHistory(null)
      await loadData(false)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  async function handleShowHistory(memoryId: number) {
    if (openHistoryId === memoryId) {
      setOpenHistoryId(null)
      setHistory(null)
      return
    }
    setOpenHistoryId(memoryId)
    setHistory(null)
    setError('')
    setBusy(`history-${memoryId}`)
    try {
      const versions = await getMemoryVersions(memoryId)
      setHistory(versions)
    } catch (err) {
      setError(errorMessage(err))
      setOpenHistoryId(null)
    } finally {
      setBusy(null)
    }
  }

  async function handleCandidate(candidate: MemoryCandidate, decision: 'accept' | 'reject') {
    setBusy(`candidate-${candidate.id}`)
    setError('')
    try {
      await decideMemoryCandidate(candidate.id, decision)
      setOpenHistoryId(null)
      setHistory(null)
      await loadData(false)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  if (loading) return <div className="page"><div className="loading">加载中…</div></div>

  return (
    <div className="page memory-page">
      <div className="page-head">
        <div>
          <h1 className="page-title">长期记忆</h1>
          <p className="page-subtitle">
            知忆会从你已完成的对话中提炼跨会话记忆，并在后续对话中用于理解你的背景、偏好和习惯。
            提炼会使用你在“模型设置”中配置的对话模型，记忆向量由平台内置 Embedding 生成。
          </p>
        </div>
        <div className="memory-mode">
          <label className="field">
            <span>记忆模式</span>
            <select
              className="select"
              value={mode}
              onChange={(event) => void handleModeChange(event.target.value as MemoryMode)}
              disabled={busy === 'mode'}
            >
              <option value="auto">自动保存明确信息</option>
              <option value="suggest">只生成待确认</option>
              <option value="off">关闭</option>
            </select>
          </label>
          <button
            className="btn btn-secondary"
            type="button"
            onClick={() => void loadData()}
            disabled={busy !== null}
          >
            刷新
          </button>
        </div>
      </div>
      <p className="muted small memory-mode-help">{MODE_HELP[mode]}</p>
      {error && <div className="banner banner-error">{error}</div>}
      <section className="panel memory-tabs-panel">
        <div className="tabs" role="tablist">
          <button
            type="button"
            className={tab === 'profile' ? 'tab active' : 'tab'}
            onClick={() => setTab('profile')}
          >
            个人画像
          </button>
          <button
            type="button"
            className={tab === 'all' ? 'tab active' : 'tab'}
            onClick={() => setTab('all')}
          >
            全部记忆 <span className="tab-count">{memories.length}</span>
          </button>
          <button
            type="button"
            className={tab === 'pending' ? 'tab active' : 'tab'}
            onClick={() => setTab('pending')}
          >
            待确认 <span className="tab-count">{candidates.length}</span>
          </button>
        </div>

        {tab === 'profile' && (
          <div>
            <p className="muted small">
              这里只展示跨课程通用且当前生效的记忆摘要；全部内容和历史在“全部记忆”中。
            </p>
            <div className="memory-profile-grid">
              <div className="memory-facet">
                <h3>关于你</h3>
                {profile.facts.length === 0 ? (
                  <p className="muted small">还没有稳定的个人背景信息。</p>
                ) : (
                  <ul>
                    {profile.facts.map((item) => (
                      <li key={item.id}>{item.text}</li>
                    ))}
                  </ul>
                )}
              </div>
              <div className="memory-facet">
                <h3>沟通与学习偏好</h3>
                {profile.behavior.length === 0 ? (
                  <p className="muted small">还没有观察到的偏好或习惯。</p>
                ) : (
                  <ul>
                    {profile.behavior.map((item) => (
                      <li key={item.id}>{item.text}</li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          </div>
        )}

        {tab === 'all' && (
          <div>
            <div className="memory-tab-head">
              <p className="muted small">
                记忆会随对话自动更新；你可以手动添加、纠正、归档，修改会在下一次对话立即生效。
              </p>
              <button
                className="btn btn-primary"
                type="button"
                onClick={() => {
                  setShowCreate((value) => !value)
                  setError('')
                }}
              >
                {showCreate ? '取消新增' : '新增记忆'}
              </button>
            </div>
            {showCreate && (
              <div className="memory-create">
                <div className="memory-edit-row">
                  <select
                    className="select"
                    value={newCategory}
                    onChange={(event) => setNewCategory(event.target.value as MemoryCategory)}
                  >
                    {CATEGORY_OPTIONS.map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </select>
                  <input
                    value={newScope}
                    onChange={(event) => setNewScope(event.target.value)}
                    placeholder="适用范围（留空为全局，可填课程名）"
                    maxLength={120}
                  />
                </div>
                <textarea
                  value={newValue}
                  onChange={(event) => setNewValue(event.target.value)}
                  placeholder="例如：回答时先给结论，再解释原因"
                  rows={2}
                  maxLength={150}
                />
                <div className="button-row">
                  <button
                    className="btn btn-primary btn-small"
                    type="button"
                    onClick={() => void handleCreate()}
                    disabled={busy !== null}
                  >
                    保存记忆
                  </button>
                </div>
              </div>
            )}
            <div className="memory-list">
              {memories.length === 0 ? (
                <div className="empty-state">
                  还没有记忆。完成几轮对话后会自动提炼，也可以手动添加。
                </div>
              ) : (
                memories.map((memory) => (
                  <article className="memory-card" key={memory.id}>
                    <div className="memory-card-top">
                      <div className="memory-pills">
                        <span className={categoryClass(memory.category)}>
                          {CATEGORY_LABELS[memory.category]}
                        </span>
                        <span className="scope-pill">
                          {memory.scope ? `范围：${memory.scope}` : '全局'}
                        </span>
                        <span
                          className={`status ${memory.status === 'active' ? 'status-ready' : 'status-archived'}`}
                        >
                          {memory.status === 'active' ? '生效中' : '已归档'}
                        </span>
                      </div>
                      <span className="muted small">v{memory.version}</span>
                    </div>
                    {editingId === memory.id ? (
                      <div className="memory-edit">
                        <div className="memory-edit-row">
                          <select
                            className="select"
                            value={editCategory}
                            onChange={(event) =>
                              setEditCategory(event.target.value as MemoryCategory)
                            }
                          >
                            {CATEGORY_OPTIONS.map(([value, label]) => (
                              <option key={value} value={value}>
                                {label}
                              </option>
                            ))}
                          </select>
                          <input
                            value={editScope}
                            onChange={(event) => setEditScope(event.target.value)}
                            placeholder="适用范围（留空为全局）"
                            maxLength={120}
                          />
                        </div>
                        <textarea
                          value={editValue}
                          onChange={(event) => setEditValue(event.target.value)}
                          rows={2}
                          maxLength={150}
                        />
                        <div className="button-row">
                          <button
                            className="btn btn-primary btn-small"
                            type="button"
                            onClick={() => void handleSaveEdit(memory)}
                            disabled={busy !== null}
                          >
                            保存
                          </button>
                          <button
                            className="btn btn-secondary btn-small"
                            type="button"
                            onClick={() => setEditingId(null)}
                          >
                            取消
                          </button>
                        </div>
                      </div>
                    ) : (
                      <div className="memory-value">{memory.value}</div>
                    )}
                    <div className="memory-meta">
                      {sourceLabel(memory)} · 更新于 {formatDate(memory.updated_at)}
                    </div>
                    {memory.evidence && (
                      <blockquote className="memory-evidence">“{memory.evidence}”</blockquote>
                    )}
                    {editingId !== memory.id && (
                      <div className="memory-actions">
                        <button
                          className="btn btn-ghost btn-small"
                          type="button"
                          onClick={() => startEdit(memory)}
                          disabled={busy !== null}
                        >
                          编辑
                        </button>
                        <button
                          className="btn btn-ghost btn-small"
                          type="button"
                          onClick={() => void handleToggleStatus(memory)}
                          disabled={busy !== null}
                        >
                          {memory.status === 'active' ? '归档（不再使用）' : '恢复使用'}
                        </button>
                        <button
                          className="btn btn-ghost btn-small"
                          type="button"
                          onClick={() => void handleShowHistory(memory.id)}
                          disabled={busy !== null}
                        >
                          {openHistoryId === memory.id ? '收起历史' : '历史版本'}
                        </button>
                      </div>
                    )}
                    {openHistoryId === memory.id && (
                      <div className="history-wrap">
                        {history === null ? (
                          <div className="muted small">加载历史中…</div>
                        ) : (
                          <VersionList versions={history} />
                        )}
                      </div>
                    )}
                  </article>
                ))
              )}
            </div>
          </div>
        )}

        {tab === 'pending' && (
          <div>
            <p className="muted small">
              接受后才会生效；拒绝的候选不会进入长期记忆。你可以在“全部记忆”中继续修改。
            </p>
            <div className="memory-list">
              {candidates.length === 0 ? (
                <div className="empty-state">暂无待确认候选。</div>
              ) : (
                candidates.map((candidate) => (
                  <article className="memory-card candidate-card" key={candidate.id}>
                    <div className="memory-card-top">
                      <div className="memory-pills">
                        <span className={categoryClass(candidate.category)}>
                          {CATEGORY_LABELS[candidate.category]}
                        </span>
                        <span className="scope-pill">
                          {candidate.scope ? `范围：${candidate.scope}` : '全局'}
                        </span>
                        <span className="action-pill">{ACTION_LABELS[candidate.action]}</span>
                        <span className="muted small">
                          {CERTAINTY_LABELS[candidate.certainty]}
                        </span>
                      </div>
                    </div>
                    <div className="memory-value">{candidate.value}</div>
                    {candidate.action !== 'create' && candidate.target_value && (
                      <div className="candidate-target">当前值：{candidate.target_value}</div>
                    )}
                    <blockquote className="memory-evidence">“{candidate.evidence}”</blockquote>
                    <div className="memory-actions">
                      <button
                        className="btn btn-primary btn-small"
                        type="button"
                        onClick={() => void handleCandidate(candidate, 'accept')}
                        disabled={busy !== null}
                      >
                        接受
                      </button>
                      <button
                        className="btn btn-secondary btn-small"
                        type="button"
                        onClick={() => void handleCandidate(candidate, 'reject')}
                        disabled={busy !== null}
                      >
                        拒绝
                      </button>
                    </div>
                  </article>
                ))
              )}
            </div>
          </div>
        )}
      </section>
    </div>
  )
}
