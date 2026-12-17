import { useEffect, useState } from 'react'
import { fetchMetrics, ingestPayment } from './api'

const money = (n) => '$' + Math.round(n).toLocaleString('en-US')
const LABEL = {
  missing_rent: 'Missing rent', underpaid_rent: 'Underpaid rent', late_rent: 'Late rent', duplicate_payment: 'Duplicate payment',
  unmatched_payment: 'Unmatched payment', zombie_expense: 'Zombie expense', miscategorization: 'Miscategorization',
  recon_gap: 'Payout gap', zombie_subscription: 'Zombie subscription', margin_leak: 'Margin leak',
}
const label = (t) => LABEL[t] || t

function Kpi({ label, value, cls, note }) {
  return (
    <div className="card kpi">
      <div className="label">{label}</div>
      <div className={`value ${cls || ''}`}>{value}</div>
      {note && <div className="note">{note}</div>}
    </div>
  )
}

function AnomalyBars({ rows }) {
  const withImpact = rows.filter((r) => r.impact > 0)
  const max = Math.max(1, ...withImpact.map((r) => r.impact))
  return (
    <div className="card">
      <h2>Amount by anomaly type</h2>
      <div className="chart-note">Unresolved anomalies. Amber is unassigned cash, not money at risk.</div>
      {withImpact.map((r) => (
        <div className="bar-row" key={r.type}>
          <div className="bar-label">{label(r.type)}</div>
          <div className="bar-track"><div className={`bar-fill ${r.type === 'unmatched_payment' ? 'amber' : ''}`} style={{ width: `${(r.impact / max) * 100}%` }} /></div>
          <div className="bar-val">{money(r.impact)}</div>
        </div>
      ))}
    </div>
  )
}

function Receivables({ rows }) {
  return (
    <div className="card">
      <h2>Top overdue receivables</h2>
      <table>
        <thead><tr><th>Tenant</th><th>Period</th><th className="num">Amount</th></tr></thead>
        <tbody>
          {rows.length === 0 && <tr><td colSpan="3" className="muted">Nothing overdue.</td></tr>}
          {rows.map((r, i) => (
            <tr key={i}><td>{r.tenant}</td><td className="muted">{r.period}</td><td className="num">{money(r.amount)}</td></tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Anomalies({ rows }) {
  return (
    <div className="card">
      <h2>Detected anomalies</h2>
      <table>
        <thead><tr><th>Type</th><th>Severity</th><th className="num">Impact</th><th>Status</th><th>Detail</th></tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              <td>{label(r.type)}</td>
              <td><span className={`chip ${r.severity}`}>{r.severity}</span></td>
              <td className="num">{r.impact ? money(r.impact) : '-'}</td>
              <td><span className={`chip ${r.status}`}>{r.status}</span></td>
              <td className="explain">{r.explanation}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Trail({ rows }) {
  return (
    <div className="card">
      <h2>Activity trail (audit log)</h2>
      <div className="trail">
        {rows.map((r, i) => (
          <div className="row" key={i}>
            <span className={`who ${r.actor}`}>{r.actor}</span>
            <span>{r.action.replace(/_/g, ' ')}</span>
            <span className="muted">{r.entity}</span>
          </div>
        ))}
      </div>
    </div>
  )
}

function RentalsView({ d }) {
  const k = d.kpis
  return (
    <>
      <div className="grid kpis five">
        <Kpi label="Collection rate" value={`${k.collection_rate}%`} cls="green" note={`${money(k.total_collected)} of ${money(k.total_due)}`} />
        <Kpi label="Outstanding AR" value={money(k.outstanding_ar)} note="expected minus collected" />
        <Kpi label="Money at risk" value={money(k.money_at_risk)} cls="red" note="unpaid or underpaid rent, duplicates, zombie charges" />
        <Kpi label="Unassigned cash" value={money(k.unassigned_cash)} cls="amber" note="received, no contract yet" />
        <Kpi label="Unresolved anomalies" value={k.unresolved_anomalies} cls="amber" note={`${k.open_anomalies} open, ${k.escalated_anomalies} escalated`} />
      </div>
      <div className="grid two">
        <AnomalyBars rows={d.anomalies_by_type} />
        <Receivables rows={d.overdue_receivables} />
      </div>
      <div className="grid" style={{ marginBottom: 16 }}><Anomalies rows={d.anomalies} /></div>
      <div className="grid"><Trail rows={d.activity} /></div>
    </>
  )
}

function EcomView({ d }) {
  const k = d.kpis
  return (
    <>
      <div className="grid kpis">
        <Kpi label="Gross sales" value={money(k.gross_sales)} note="all channels" />
        <Kpi label="Refund rate" value={`${k.refund_rate}%`} cls={k.refund_rate > 8 ? 'red' : 'green'} note="of gross sales" />
        <Kpi label="Payout gap" value={money(k.payout_gap)} cls="red" note="payouts vs net sales" />
        <Kpi label="Money at risk" value={money(k.money_at_risk)} cls="red" note={`${k.unresolved_anomalies} unresolved anomalies`} />
      </div>
      <div className="grid"><Anomalies rows={d.anomalies} /></div>
      <div className="card" style={{ marginTop: 16 }}>
        <span className="muted" style={{ fontSize: 13 }}>
          Same engine as Rentals, run on Shopify, Stripe and app-fee feeds. One system, two domains.
        </span>
      </div>
    </>
  )
}


function NewPaymentModal({ onClose }) {
  const [form, setForm] = useState({ paid_date: '2026-06-15', amount: 210000, method: 'transfer', reference: 'R9001', raw_description: '' })
  const [result, setResult] = useState(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value })
  const examples = [
    'TRANSF LUNA ALQ JUNIO DTO',
    'TRF 00871 varios conceptos ver detalle',
    'efectivo alq junio vega',
  ]
  const submit = async () => {
    setBusy(true); setErr(null)
    try {
      const r = await ingestPayment({ ...form, amount: Number(form.amount) })
      setResult(r)
    } catch (e) { setErr(e.message) } finally { setBusy(false) }
  }
  return (
    <div className="overlay" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h3>New payment</h3>
        <div className="hint2">A payment enters the system here (the manual ingestion path). The engine extracts it with AI and issues a comprobante. Automated feeds arrive via n8n.</div>
        <div className="two-col">
          <div className="field"><label>Paid date</label><input value={form.paid_date} onChange={set('paid_date')} /></div>
          <div className="field"><label>Amount</label><input type="number" value={form.amount} onChange={set('amount')} /></div>
        </div>
        <div className="two-col">
          <div className="field"><label>Method</label>
            <select value={form.method} onChange={set('method')}><option>transfer</option><option>cash</option><option>card</option></select></div>
          <div className="field"><label>Reference</label><input value={form.reference} onChange={set('reference')} /></div>
        </div>
        <div className="field"><label>Raw description (messy, as it arrives)</label>
          <input value={form.raw_description} onChange={set('raw_description')} placeholder="e.g. TRANSF LUNA ALQ JUNIO DTO" /></div>
        <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', marginTop: 2 }}>
          {examples.map((ex, i) => <span key={i} className="example" onClick={() => setForm({ ...form, raw_description: ex })}>{ex}</span>)}
        </div>
        {err && <div style={{ color: 'var(--red)', fontSize: 13, marginTop: 12 }}>{err}</div>}
        {!result && (
          <div className="modal-actions">
            <button className="btn-ghost" onClick={onClose}>Cancel</button>
            <button className="btn-primary" onClick={submit} disabled={busy || !form.raw_description}>{busy ? 'Ingesting…' : 'Ingest payment'}</button>
          </div>
        )}
        {result && (
          <div className="result">
            <h4>AI extracted ({result.model === 'heuristic' ? 'heuristic' : 'Claude'})</h4>
            <div className="kv"><span className="k">Counterparty</span><span>{result.extraction.counterparty}</span></div>
            <div className="kv"><span className="k">Amount</span><span>{money(result.extraction.amount)}</span></div>
            <div className="kv"><span className="k">Intent</span><span>{result.extraction.intent}</span></div>
            <div className="kv"><span className="k">Confidence</span><span>{result.extraction.confidence}</span></div>
            <div className="receipt">
              <div className="rt">Comprobante issued</div>
              <div className="rn">{result.comprobante.number}</div>
              <div className="kv"><span className="k">Date</span><span>{result.comprobante.date}</span></div>
              <div className="kv"><span className="k">Amount</span><span>{money(result.comprobante.amount)}</span></div>
            </div>
            <div className="modal-actions">
              <button className="btn-primary" onClick={onClose}>Done</button>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

export default function App() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState(null)
  const [tab, setTab] = useState('rentals')
  const [showForm, setShowForm] = useState(false)
  const load = () => { setErr(null); fetchMetrics().then(setData).catch((e) => setErr(e.message)) }
  useEffect(load, [])

  if (err) return <div className="app"><div className="error">Could not reach the API ({err}). Is uvicorn running on port 8000?</div></div>
  if (!data) return <div className="app"><div className="loading">Loading metrics…</div></div>

  return (
    <div className="app">
      <div className="header">
        <div>
          <h1>OpsFin · Operations &amp; Finance</h1>
          <div className="sub">reconciliation and leak detection · one engine, two domains</div>
        </div>
        <div style={{ display: 'flex', gap: 14, alignItems: 'center' }}>
          <span className="live"><span className="dot" /> live from Postgres</span>
          <button className="btn-primary" onClick={() => setShowForm(true)}>New payment</button>
          <button className="refresh" onClick={load}>Refresh</button>
        </div>
      </div>

      <div className="tabs">
        <button className={tab === 'rentals' ? 'tab active' : 'tab'} onClick={() => setTab('rentals')}>Rentals</button>
        <button className={tab === 'ecom' ? 'tab active' : 'tab'} onClick={() => setTab('ecom')}>eCommerce</button>
      </div>

      {tab === 'rentals' ? <RentalsView d={data.rentals} /> : <EcomView d={data.ecom} />}
      {showForm && <NewPaymentModal onClose={() => { setShowForm(false); load() }} />}
    </div>
  )
}
