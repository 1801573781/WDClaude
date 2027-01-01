import { create } from 'zustand'

/** 输入框草稿注入通道：技能中心「试一试」把模板写入 Composer，不与会话状态耦合。 */
interface DraftState {
  seq: number
  text: string
  offer: (text: string) => void
}

export const useDraftStore = create<DraftState>((set, get) => ({
  seq: 0,
  text: '',
  offer: (text: string) => {
    const value = String(text || '').trim()
    if (!value) return
    set({ seq: get().seq + 1, text: value })
  },
}))
