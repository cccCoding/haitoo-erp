export interface CreativeTaskOption {
  id: number
  name: string
  folder_path: string
}

export interface CreativeTask extends CreativeTaskOption {
  folder_id: number | null
  target_count: number
  adopted_count: number
  status: 'unclaimed' | 'in_progress' | 'completed'
  can_continue: boolean
  created_by_name: string
  claimed_by_name: string | null
  created_at: number
}

export function creativeTaskLabel(task: CreativeTaskOption) {
  return `#${task.id} · ${task.name} · ${task.folder_path}`
}

export function creativeSourceFolder(assets: readonly { source?: { folderId: number } }[]): number | null {
  const folderId = assets[0]?.source?.folderId
  return folderId !== undefined && assets.every(asset => asset.source?.folderId === folderId) ? folderId : null
}
