let sessionToken = ''

export async function initializeSession(): Promise<void> {
  const response = await fetch('/api/session')
  if (!response.ok) throw new Error('无法建立本地会话')
  sessionToken = (await response.json()).token
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (options.body && !(options.body instanceof FormData)) {
    headers.set('Content-Type', 'application/json')
  }
  if (options.method && options.method !== 'GET') {
    headers.set('X-Session-Token', sessionToken)
  }
  const response = await fetch(path, { ...options, headers })
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`
    try {
      const payload = await response.json()
      if (typeof payload.detail === 'string') {
        message = payload.detail
      } else if (Array.isArray(payload.detail)) {
        message = payload.detail
          .map((item: { loc?: Array<string | number>; msg?: string }) => {
            const field = item.loc?.filter((part) => part !== 'body').join(' → ')
            return `${field ? `${field}：` : ''}${item.msg ?? '输入内容不正确'}`
          })
          .join('\n')
      } else if (payload.detail && typeof payload.detail === 'object') {
        const detail = payload.detail as { errors?: string[]; warnings?: string[] }
        const lines = [
          ...(detail.errors ?? []),
          ...(detail.warnings ?? []).map((item) => `提示：${item}`),
        ]
        message = lines.length ? lines.join('\n') : '提交内容需要进一步核对'
      } else {
        message = JSON.stringify(payload.detail ?? payload)
      }
    } catch {
      // Keep HTTP status.
    }
    throw new Error(message)
  }
  return response.json() as Promise<T>
}

export function mutation(method: 'POST' | 'PUT' | 'DELETE', body?: unknown): RequestInit {
  return {
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
  }
}
