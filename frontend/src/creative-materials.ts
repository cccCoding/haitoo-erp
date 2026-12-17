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

export type CreativePromptStage = 'first' | 'second'

export interface CreativePromptPreset {
  id: number
  template_id: number
  user_id: number
  user_name?: string
  stage: CreativePromptStage
  name: string
  content: string
}

export const secondStagePromptLimit = 2000
export const printFitReferenceLibraries = [
  { library: 'models', label: '人模库', referenceLabel: '人模参考图', field: 'model_image_id' },
  { library: 'backgrounds', label: '背景库', referenceLabel: '背景参考图', field: 'background_image_id' },
  { library: 'poses', label: '姿势库', referenceLabel: '姿势参考图', field: 'pose_image_id' },
] as const

type PrintFitReference = typeof printFitReferenceLibraries[number]
export type PrintFitLibrary = PrintFitReference['library']
export type PrintFitSelection = Partial<Record<PrintFitLibrary, CreativeMaterialImage & { folderId: number }>>
export type PrintFitSecondStageInput = { prompt: string } & Partial<Record<PrintFitReference['field'], number>>

export function printFitSecondStage(selection: PrintFitSelection, prompt: string): PrintFitSecondStageInput | null {
  const references: Partial<Record<PrintFitReference['field'], number>> = {}
  for (const { library, field } of printFitReferenceLibraries) {
    const image = selection[library]
    if (image) references[field] = image.id
  }
  return Object.keys(references).length ? { prompt: prompt.trim(), ...references } : null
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
