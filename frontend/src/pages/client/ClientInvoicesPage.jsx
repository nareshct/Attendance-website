import { useEffect, useState } from 'react'
import { downloadFile } from '../../api/client'
import { Alert } from '../../components/Alert'
import { Badge } from '../../components/Badge'
import { Card } from '../../components/Card'
import { useAuth } from '../../hooks/useAuth'
import { useApi } from '../../hooks/useApi'
import { formatDateRange } from '../../utils/date'

export default function ClientInvoicesPage() {
  const api = useApi()
  const { auth } = useAuth()
  const [invoices, setInvoices] = useState([])
  const [openCycles, setOpenCycles] = useState([])
  const [downloadingId, setDownloadingId] = useState(null)
  const [downloadingCsvKey, setDownloadingCsvKey] = useState(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let cancelled = false
    Promise.all([api('/api/my-client-invoices/'), api('/api/my-client-billing/current/')])
      .then(([inv, cycle]) => {
        if (cancelled) return
        setInvoices(inv)
        setOpenCycles(cycle.open_cycles || [])
      })
      .catch((err) => {
        if (!cancelled) setError(err.message)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [api])

  async function handleDownload(invoiceId) {
    setDownloadingId(invoiceId)
    setError('')
    try {
      await downloadFile(`/api/my-client-invoices/${invoiceId}/pdf/`, auth.token)
    } catch (err) {
      setError(err.message)
    } finally {
      setDownloadingId(null)
    }
  }

  async function handleDownloadCsv(key, start, end) {
    setDownloadingCsvKey(key)
    setError('')
    try {
      await downloadFile(`/api/reports/my-client-attendance/?start=${start}&end=${end}`, auth.token)
    } catch (err) {
      setError(err.message)
    } finally {
      setDownloadingCsvKey(null)
    }
  }

  return (
    <div>
      <h1 className="text-2xl font-semibold text-navy mb-6">Invoices</h1>

      <Alert className="mb-4">{error}</Alert>

      <Card className="p-0">
        <div className="overflow-auto max-h-[28rem]">
        <table className="table">
          <thead className="table-head-row sticky top-0 z-10">
            <tr>
              <th className="table-head-cell">#</th>
              <th className="table-head-cell">Cycle</th>
              <th className="table-head-cell">Classes</th>
              <th className="table-head-cell">Amount</th>
              <th className="table-head-cell">Status</th>
              <th className="table-head-cell text-center">Download</th>
            </tr>
          </thead>
          <tbody>
            {openCycles.map((oc, i) => (
              <tr key={oc.cycle_start} className="table-row bg-warning-tint/50">
                <td className="table-cell text-text-tertiary">{i + 1}</td>
                <td className="table-cell">{formatDateRange(oc.cycle_start, oc.cycle_end)}</td>
                <td className="table-cell tabular-nums">{oc.current_classes}</td>
                <td className="table-cell tabular-nums">
                  ₹{oc.current_cycle_billed}
                  {oc.carried_forward_count > 0 && (
                    <div className="text-xs text-warning">
                      incl. ₹{oc.carried_forward_amount} from {oc.carried_forward_count} late-approved class{oc.carried_forward_count === 1 ? '' : 'es'}
                    </div>
                  )}
                </td>
                <td className="table-cell"><Badge status="open" /></td>
                <td className="table-cell text-center">
                  <button
                    disabled={downloadingCsvKey === oc.cycle_start}
                    onClick={() => handleDownloadCsv(oc.cycle_start, oc.cycle_start, oc.cycle_end)}
                    className="text-xs font-medium text-text-secondary hover:text-primary disabled:opacity-60 focus-ring"
                  >
                    {downloadingCsvKey === oc.cycle_start ? 'Downloading…' : 'Attendance (CSV)'}
                  </button>
                </td>
              </tr>
            ))}
            {invoices.map((inv, i) => (
              <tr key={inv.id} className="table-row bg-white">
                <td className="table-cell text-text-tertiary">{openCycles.length + i + 1}</td>
                <td className="table-cell">{formatDateRange(inv.cycle_start, inv.cycle_end)}</td>
                <td className="table-cell tabular-nums">{inv.total_classes}</td>
                <td className="table-cell tabular-nums">
                  ₹{inv.total_amount}
                  {Number(inv.carried_forward_amount) > 0 && (
                    <div className="text-xs text-text-tertiary">(incl. ₹{inv.carried_forward_amount} carried forward)</div>
                  )}
                </td>
                <td className="table-cell">
                  <Badge status={inv.is_overdue ? 'overdue' : inv.status} />
                </td>
                <td className="table-cell text-center whitespace-nowrap">
                  <button
                    disabled={downloadingId === inv.id}
                    onClick={() => handleDownload(inv.id)}
                    className="text-xs font-medium text-text-secondary hover:text-primary disabled:opacity-60 focus-ring"
                  >
                    {downloadingId === inv.id ? 'Downloading…' : 'Invoice (PDF)'}
                  </button>
                  {' · '}
                  <button
                    disabled={downloadingCsvKey === inv.id}
                    onClick={() => handleDownloadCsv(inv.id, inv.cycle_start, inv.cycle_end)}
                    className="text-xs font-medium text-text-secondary hover:text-primary disabled:opacity-60 focus-ring"
                  >
                    {downloadingCsvKey === inv.id ? 'Downloading…' : 'Attendance (CSV)'}
                  </button>
                </td>
              </tr>
            ))}
            {!loading && invoices.length === 0 && openCycles.length === 0 && (
              <tr><td colSpan={6} className="px-4 py-6 text-center text-text-tertiary">No invoices yet.</td></tr>
            )}
            {loading && (
              <tr><td colSpan={6} className="px-4 py-6 text-center text-text-tertiary">Loading…</td></tr>
            )}
          </tbody>
        </table>
        </div>
      </Card>
    </div>
  )
}
