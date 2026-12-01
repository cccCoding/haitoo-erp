export type CreativeLibrary = 'materials' | 'models' | 'backgrounds' | 'poses'

export interface CreativeFolder {
  id: number
  parent_id: number | null
  depth: number
  name: string
}

export interface CreativeMaterialImage {
  id: number
  name: string
  image_url: string
}

export function folderPath(folders: Map<number, CreativeFolder>, id: number | null): CreativeFolder[] {
  const path: CreativeFolder[] = []
  while (id !== null && path.length < 3) {
    const folder = folders.get(id)
    if (!folder) break
    path.unshift(folder)
    id = folder.parent_id
  }
  return path
}
