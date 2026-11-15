export function localAgentUrl(apiUrl: string): string {
  try {
    const url = new URL(apiUrl)
    if (['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) return 'http://127.0.0.1:45680'
  } catch { /* 未配置本机地址时使用正式连接器。 */ }
  return 'http://127.0.0.1:45679'
}
export const LOCAL_AGENT_URL = localAgentUrl(import.meta.env?.VITE_API_URL || globalThis.location?.origin || '')
export type LocalAgentState = 'checking' | 'ready' | 'legacy' | 'unreachable'

export function healthState(value: unknown): LocalAgentState {
  if (!value || typeof value !== 'object') return 'unreachable'
  const body = value as Record<string, unknown>
  if (body.status !== 'ready') return 'unreachable'
  return body.application === 'haitoo-hub-agent' && body.protocol === 5 && body.mode === 'connector' ? 'ready' : 'legacy'
}

async function localHealth(signal?: AbortSignal, request: typeof fetch = fetch): Promise<unknown> {
  const controller = new AbortController()
  const abort = () => controller.abort()
  if (signal?.aborted) controller.abort()
  signal?.addEventListener('abort', abort, { once: true })
  const timeout = setTimeout(abort, 2000)
  try {
    const response = await request(`${LOCAL_AGENT_URL}/health`, {
      method: 'GET', mode: 'cors', credentials: 'omit', cache: 'no-store',
      redirect: 'error', signal: controller.signal,
    })
    return response.ok ? await response.json() : null
  } catch {
    return null
  } finally {
    clearTimeout(timeout)
    signal?.removeEventListener('abort', abort)
  }
}

export async function probeLocalAgent(signal?: AbortSignal, request: typeof fetch = fetch): Promise<LocalAgentState> {
  return healthState(await localHealth(signal, request))
}

export async function localInstallIdentity(signal?: AbortSignal, request: typeof fetch = fetch): Promise<string | null> {
  const health = await localHealth(signal, request)
  if (healthState(health) !== 'ready') return null
  const identity = (health as Record<string, unknown>).install_uuid
  return typeof identity === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(identity) ? identity.toLowerCase() : null
}
