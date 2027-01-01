import {
  File as FileBase,
  FileArchive,
  FileAudio,
  FileCode,
  FileImage,
  FileJson,
  FileSpreadsheet,
  FileText,
  FileVideo,
  Presentation,
} from 'lucide-react'
import type { LucideIcon } from 'lucide-react'

type IconType = LucideIcon

type IconEntry = { icon: IconType; cls: string }

const TEXT_ENTRY: IconEntry = { icon: FileText, cls: 'text' }

// 扩展名 -> 图标与配色分类（类似资源管理器：不同类型的文件给不同图标）
const EXT_MAP: Record<string, IconEntry> = {
  // 文档 / 文本
  txt: TEXT_ENTRY,
  md: TEXT_ENTRY,
  log: TEXT_ENTRY,
  rst: TEXT_ENTRY,
  // 演示文稿
  ppt: { icon: Presentation, cls: 'ppt' },
  pptx: { icon: Presentation, cls: 'ppt' },
  key: { icon: Presentation, cls: 'ppt' },
  // PDF / 富文本文档
  doc: { icon: FileText, cls: 'doc' },
  docx: { icon: FileText, cls: 'doc' },
  pdf: { icon: FileText, cls: 'pdf' },
  wps: { icon: FileText, cls: 'doc' },
  rtf: { icon: FileText, cls: 'doc' },
  // 表格
  xls: { icon: FileSpreadsheet, cls: 'excel' },
  xlsx: { icon: FileSpreadsheet, cls: 'excel' },
  xlsm: { icon: FileSpreadsheet, cls: 'excel' },
  csv: { icon: FileSpreadsheet, cls: 'excel' },
  tsv: { icon: FileSpreadsheet, cls: 'excel' },
  // 数据
  json: { icon: FileJson, cls: 'json' },
  jsonl: { icon: FileJson, cls: 'json' },
  yaml: { icon: FileJson, cls: 'json' },
  yml: { icon: FileJson, cls: 'json' },
  xml: { icon: FileJson, cls: 'json' },
  toml: { icon: FileJson, cls: 'json' },
  ini: { icon: FileJson, cls: 'json' },
  // 代码
  py: { icon: FileCode, cls: 'code' },
  ts: { icon: FileCode, cls: 'code' },
  tsx: { icon: FileCode, cls: 'code' },
  js: { icon: FileCode, cls: 'code' },
  jsx: { icon: FileCode, cls: 'code' },
  mjs: { icon: FileCode, cls: 'code' },
  cjs: { icon: FileCode, cls: 'code' },
  css: { icon: FileCode, cls: 'code' },
  scss: { icon: FileCode, cls: 'code' },
  less: { icon: FileCode, cls: 'code' },
  html: { icon: FileCode, cls: 'code' },
  htm: { icon: FileCode, cls: 'code' },
  vue: { icon: FileCode, cls: 'code' },
  java: { icon: FileCode, cls: 'code' },
  c: { icon: FileCode, cls: 'code' },
  h: { icon: FileCode, cls: 'code' },
  cpp: { icon: FileCode, cls: 'code' },
  hpp: { icon: FileCode, cls: 'code' },
  cs: { icon: FileCode, cls: 'code' },
  go: { icon: FileCode, cls: 'code' },
  rs: { icon: FileCode, cls: 'code' },
  rb: { icon: FileCode, cls: 'code' },
  php: { icon: FileCode, cls: 'code' },
  sh: { icon: FileCode, cls: 'code' },
  bat: { icon: FileCode, cls: 'code' },
  cmd: { icon: FileCode, cls: 'code' },
  ps1: { icon: FileCode, cls: 'code' },
  sql: { icon: FileCode, cls: 'code' },
  // 图片
  png: { icon: FileImage, cls: 'image' },
  jpg: { icon: FileImage, cls: 'image' },
  jpeg: { icon: FileImage, cls: 'image' },
  gif: { icon: FileImage, cls: 'image' },
  webp: { icon: FileImage, cls: 'image' },
  bmp: { icon: FileImage, cls: 'image' },
  svg: { icon: FileImage, cls: 'image' },
  ico: { icon: FileImage, cls: 'image' },
  // 视频
  mp4: { icon: FileVideo, cls: 'video' },
  mov: { icon: FileVideo, cls: 'video' },
  webm: { icon: FileVideo, cls: 'video' },
  mkv: { icon: FileVideo, cls: 'video' },
  avi: { icon: FileVideo, cls: 'video' },
  flv: { icon: FileVideo, cls: 'video' },
  // 音频
  mp3: { icon: FileAudio, cls: 'audio' },
  wav: { icon: FileAudio, cls: 'audio' },
  m4a: { icon: FileAudio, cls: 'audio' },
  flac: { icon: FileAudio, cls: 'audio' },
  ogg: { icon: FileAudio, cls: 'audio' },
  aac: { icon: FileAudio, cls: 'audio' },
  // 压缩包
  zip: { icon: FileArchive, cls: 'archive' },
  rar: { icon: FileArchive, cls: 'archive' },
  '7z': { icon: FileArchive, cls: 'archive' },
  tar: { icon: FileArchive, cls: 'archive' },
  gz: { icon: FileArchive, cls: 'archive' },
}

const DEFAULT_ENTRY: IconEntry = { icon: FileBase, cls: 'file' }

export function fileIconCategory(name?: string, kind?: string): string {
  const text = String(name || '').replace(/\\/g, '/').toLowerCase()
  const base = text.split('/').pop() || ''
  const dot = base.lastIndexOf('.')
  if (dot > 0) {
    const ext = base.slice(dot + 1)
    const hit = EXT_MAP[ext]
    if (hit) return hit.cls
  }
  // 没有扩展名时退回后端给出的 kind
  switch (String(kind || '').toLowerCase()) {
    case 'image':
      return 'image'
    case 'video':
      return 'video'
    case 'excel':
      return 'excel'
    case 'json':
      return 'json'
    case 'document':
      return 'doc'
    case 'html':
      return 'code'
    case 'md':
    case 'text':
      return 'text'
    default:
      return 'file'
  }
}

export function FileKindIcon({
  name,
  kind,
  size = 14,
}: {
  name?: string
  kind?: string
  size?: number
}) {
  const cls = fileIconCategory(name, kind)
  const entry = Object.values(EXT_MAP).find((it) => it.cls === cls)
  const Icon: IconType =
    entry?.icon ||
    (cls === 'image'
      ? FileImage
      : cls === 'video'
        ? FileVideo
        : cls === 'excel'
          ? FileSpreadsheet
          : cls === 'json'
            ? FileJson
            : cls === 'code'
              ? FileCode
              : cls === 'ppt'
                ? Presentation
                : cls === 'doc' || cls === 'pdf'
                  ? FileText
                  : cls === 'text'
                    ? FileText
                    : cls === 'archive'
                      ? FileArchive
                      : cls === 'audio'
                        ? FileAudio
                        : DEFAULT_ENTRY.icon)
  return <Icon size={size} />
}

export default FileKindIcon
