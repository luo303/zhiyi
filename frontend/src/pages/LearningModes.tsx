import { BookOpenText, ChartBar, ChevronDown, ClipboardCheck, GitFork, History, Layers,
  ListChecks, ListOrdered, Sparkles, Table2, TriangleAlert } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import type { Mode } from '../types'

export const formats: Record<Mode, { name: string; icon: LucideIcon; hint: string }> = {
  auto: { name: '自动选择', icon: Sparkles, hint: '问一个课程问题，自动匹配合适的学习视图' },
  map: { name: '知识地图', icon: GitFork, hint: '按章节梳理这门课的核心知识点和联系' },
  glossary: { name: '术语速查', icon: BookOpenText, hint: '整理第一章的重要术语，标出辨识要点' },
  compare: { name: '对比表', icon: Table2, hint: '选择两个概念，对比定义、用途和适用条件' },
  steps: { name: '分步讲解', icon: ListOrdered, hint: '输入一个操作或推导过程，逐步讲解' },
  timeline: { name: '时间线', icon: History, hint: '按时间或阶段梳理一个主题的演进过程' },
  chart: { name: '数值对比', icon: ChartBar, hint: '指定课件中的一组同单位数据，比较大小' },
  pitfalls: { name: '易错辨析', icon: TriangleAlert, hint: '找出这门课容易混淆的说法，逐条纠正' },
  checklist: { name: '自查清单', icon: ClipboardCheck, hint: '整理本章复习任务并列出达标标准' },
  cards: { name: '复习卡', icon: Layers, hint: '输入主题，生成可翻面的问答卡片' },
  quiz: { name: '小测', icon: ListChecks, hint: '根据本课重点出 3 道单选题' },
}

export function LearningModes({ mode, disabled, choose }: {
  mode: Mode; disabled: boolean; choose: (key: Mode) => void
}) {
  const { icon: Icon, name } = formats[mode]
  return <>
    <label className="learn-picker">
      <Icon />{name}<ChevronDown />
      <select aria-label="回答形式" disabled={disabled} value={mode} onChange={e => choose(e.target.value as Mode)}>
        {Object.entries(formats).map(([key, item]) => <option key={key} value={key}>{item.name}</option>)}
      </select>
    </label>
    {(['auto', 'map', 'cards', 'quiz'] as const).filter(key => key !== mode).map(key => {
      const { icon: Shortcut, name, hint } = formats[key]
      return <button className="learn-shortcut" type="button" key={key} title={hint} disabled={disabled}
        aria-pressed={mode === key} onClick={() => choose(key)}><Shortcut />{name}</button>
    })}
  </>
}
