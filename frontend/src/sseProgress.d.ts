export type ToolProgressStatus = 'started' | 'completed' | 'failed' | 'uncertain'
export type ToolProgress = { sequence: number; action: string; label: string; status: ToolProgressStatus }
export function normalizeProgress(value: unknown): ToolProgress | null
export function mergeProgressEvent(current: ToolProgress[], event: unknown): ToolProgress[]
export function markProgressUncertain(current: ToolProgress[]): ToolProgress[]
export function consumeSseEvents(response: Response, onEvent: (event: { event: string; data: string }) => void): Promise<void>
