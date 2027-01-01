/** 屏幕录制管理器（模块级单例）。

 * 录制状态必须活在组件之外：新建会话、切换会话或回到欢迎页时输入框（Composer）会卸载重建，
 * 组件内 state 随之丢失，用户回到原会话就再也找不到「停止录屏」按钮，而 MediaRecorder
 * 仍在后台录制（浏览器共享提示条还在）。这里把录制会话、秒表、停止与上传交接集中管理，
 * 组件只订阅状态快照。
 */

export interface RecorderSnapshot {
  recording: boolean
  seconds: number
  mode: 'idle' | 'screen' | 'audio'
}

type Listener = () => void
type CompletedHandler = (files: File[]) => void

const listeners = new Set<Listener>()
let snapshot: RecorderSnapshot = { recording: false, seconds: 0, mode: 'idle' }

let recorder: MediaRecorder | null = null
let stream: MediaStream | null = null
let timerId: number | null = null

// 录制结束但当前没有输入框挂载时，文件先暂存，等输入框重新挂载后补传
const pendingFiles: File[] = []
let completedHandler: CompletedHandler | null = null


function emit(next: RecorderSnapshot): void {
  snapshot = next
  for (const listener of listeners) {
    listener()
  }
}


/** 供 useSyncExternalStore 读取的稳定快照。 */
export function getRecorderSnapshot(): RecorderSnapshot {
  return snapshot
}


export function subscribeRecorder(listener: Listener): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}


/** 输入框挂载后登记上传回调，并补传录制完成后遗留在队列里的文件。 */
export function setRecordingCompletedHandler(handler: CompletedHandler | null): void {
  completedHandler = handler
  if (handler && pendingFiles.length > 0) {
    const files = pendingFiles.splice(0, pendingFiles.length)
    handler(files)
  }
}


function stopTimer(): void {
  if (timerId !== null) {
    window.clearInterval(timerId)
    timerId = null
  }
}


function releaseStream(): void {
  try {
    stream?.getTracks().forEach((track) => track.stop())
  } catch {
    /* ignore */
  }
  stream = null
  recorder = null
}


function deliver(files: File[]): void {
  if (completedHandler) {
    completedHandler(files)
  } else {
    pendingFiles.push(...files)
  }
}


/** 开始录屏（getDisplayMedia + MediaRecorder，支持录任意 Windows 窗口/整屏）。 */
export async function startScreenRecording(): Promise<void> {
  // 已经在录制中：再次点击不重复开启
  if (recorder && recorder.state !== 'inactive') {
    window.alert('当前正在录制，请先停止当前录制')
    return
  }
  try {
    const md = navigator.mediaDevices as any
    if (!md?.getDisplayMedia) {
      window.alert('当前浏览器不支持屏幕录制（getDisplayMedia 不可用）。请使用 http://127.0.0.1 或 localhost 访问，并使用 Chrome/Edge。')
      return
    }
    // systemAudio: 'include' 确保 Chrome 在选择器里提供「带系统音频分享」选项
    // （Chrome 默认值目前已是 include，显式声明避免将来默认值变化导致选项消失）。
    // 注意：该复选框是否默认勾选由 Chrome 原生选择器决定，网页无权控制。
    const display: MediaStream = await md.getDisplayMedia({
      video: { cursor: 'always' },
      audio: true,
      systemAudio: 'include',
    } as any)
    let merged: MediaStream = display
    // 人声优先走麦克风（系统音频支持因浏览器而异），合并到同一录制流
    try {
      const mic: MediaStream = await md.getUserMedia({ audio: true })
      const tracks = [...display.getVideoTracks(), ...mic.getAudioTracks()]
      if (display.getAudioTracks().length > 0) {
        // 已有系统音频时不重复混音，避免回声
      }
      merged = new MediaStream(tracks.length > 0 ? tracks : display.getTracks())
    } catch {
      merged = display
    }
    const candidates = [
      'video/webm;codecs=vp9,opus',
      'video/webm;codecs=vp8,opus',
      'video/webm',
      'video/mp4',
    ]
    const mime = candidates.find((m) => (window as any).MediaRecorder?.isTypeSupported?.(m)) || ''
    const rec = mime ? new MediaRecorder(merged, { mimeType: mime }) : new MediaRecorder(merged)
    const chunks: Blob[] = []
    rec.ondataavailable = (e) => {
      if (e.data && e.data.size > 0) chunks.push(e.data)
    }
    rec.onstop = () => {
      stopTimer()
      emit({ recording: false, seconds: 0, mode: 'idle' })
      try {
        const type = rec.mimeType || 'video/webm'
        const blob = new Blob(chunks, { type })
        const ext = type.includes('mp4') ? 'mp4' : 'webm'
        const stamp = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14)
        deliver([new File([blob], `screenrecord_${stamp}.${ext}`, { type })])
      } catch (err: any) {
        window.alert(`录屏保存失败：${err?.message || err}`)
      } finally {
        releaseStream()
      }
    }
    recorder = rec
    stream = merged
    rec.start(1000)
    emit({ recording: true, seconds: 0, mode: 'screen' })
    stopTimer()
    timerId = window.setInterval(() => {
      emit({ recording: true, seconds: snapshot.seconds + 1, mode: 'screen' })
    }, 1000)
    // 用户在浏览器提示条上点"停止共享"时同步结束录制
    display.getVideoTracks().forEach((track) => {
      track.onended = () => {
        stopScreenRecording()
      }
    })
  } catch (err: any) {
    if (err?.name === 'NotAllowedError') return
    window.alert(`无法开始录屏：${err?.message || err}`)
  }
}


/** 开始单独录音（仅采集麦克风，不触发屏幕共享，其余行为与录屏一致）。 */
export async function startAudioRecording(): Promise<void> {
  if (recorder && recorder.state !== 'inactive') {
    window.alert('当前正在录制，请先停止当前录制')
    return
  }
  try {
    const md = navigator.mediaDevices as any
    if (!md?.getUserMedia) {
      window.alert('当前浏览器不支持录音（getUserMedia 不可用）。请使用 http://127.0.0.1 或 localhost 访问，并使用 Chrome/Edge。')
      return
    }
    if (typeof MediaRecorder === 'undefined') {
      window.alert('当前浏览器不支持 MediaRecorder，无法录音。')
      return
    }
    const audioStream: MediaStream = await md.getUserMedia({ audio: true })
    const candidates = [
      'audio/webm;codecs=opus',
      'audio/webm',
      'audio/mp4',
      'audio/ogg;codecs=opus',
    ]
    const mime = candidates.find((m) => (window as any).MediaRecorder?.isTypeSupported?.(m)) || ''
    const rec = mime ? new MediaRecorder(audioStream, { mimeType: mime }) : new MediaRecorder(audioStream)
    const chunks: Blob[] = []
    rec.ondataavailable = (e) => {
      if (e.data && e.data.size > 0) chunks.push(e.data)
    }
    rec.onstop = () => {
      stopTimer()
      emit({ recording: false, seconds: 0, mode: 'idle' })
      try {
        const type = rec.mimeType || 'audio/webm'
        const blob = new Blob(chunks, { type })
        let ext = 'weba'
        if (type.includes('mp4')) ext = 'm4a'
        else if (type.includes('ogg')) ext = 'ogg'
        else if (type.includes('wav')) ext = 'wav'
        const stamp = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14)
        deliver([new File([blob], `audiorecord_${stamp}.${ext}`, { type })])
      } catch (err: any) {
        window.alert(`录音保存失败：${err?.message || err}`)
      } finally {
        releaseStream()
      }
    }
    recorder = rec
    stream = audioStream
    rec.start(1000)
    emit({ recording: true, seconds: 0, mode: 'audio' })
    stopTimer()
    timerId = window.setInterval(() => {
      emit({ recording: true, seconds: snapshot.seconds + 1, mode: 'audio' })
    }, 1000)
    audioStream.getAudioTracks().forEach((track) => {
      track.onended = () => {
        stopRecording()
      }
    })
  } catch (err: any) {
    if (err?.name === 'NotAllowedError') return
    window.alert(`无法开始录音：${err?.message || err}`)
  }
}


/** 按当前模式停止录制：MediaRecorder 停止后在 onstop 里落盘并交给输入框上传。 */
export function stopRecording(): void {
  const rec = recorder
  if (rec && rec.state !== 'inactive') {
    rec.stop()
  }
}


/** 结束录屏兼容入口：按当前录制模式停止。 */
export function stopScreenRecording(): void {
  stopRecording()
}
