const BASE = import.meta.env.VITE_API_URL || 'http://localhost:8000'
export async function fetchMetrics() {
  const res = await fetch(`${BASE}/api/metrics`)
  if (!res.ok) throw new Error(`API ${res.status}`)
  return res.json()
}
export async function ingestPayment(payload) {
  const res = await fetch(`${BASE}/api/payments`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  })
  if (!res.ok) throw new Error(`API ${res.status}`)
  return res.json()
}
