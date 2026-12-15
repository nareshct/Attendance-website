import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { apiUpload } from '../../api/client'
import { Alert } from '../../components/Alert'
import { ArchiveClientModal } from '../../components/ArchiveClientModal'
import { Button } from '../../components/Button'
import { Card, StatCard } from '../../components/Card'
import { Modal } from '../../components/Modal'
import { useAuth } from '../../hooks/useAuth'
import { useApi } from '../../hooks/useApi'
import { usePaginatedList } from '../../hooks/usePaginatedList'

const EMPTY_FORM = { company_name: '', phone: '', email: '', rate_per_class: '', tagline: '' }

const SORT_FIELDS = [
  { key: 'name', label: 'Company name', options: [{ value: 'name_asc', label: 'A–Z' }, { value: 'name_desc', label: 'Z–A' }] },
  {
    key: 'active_students',
    label: 'Active students',
    options: [{ value: 'active_students_asc', label: 'Low to High' }, { value: 'active_students_desc', label: 'High to Low' }],
  },
  {
    key: 'pending',
    label: 'Pending amount',
    options: [{ value: 'pending_asc', label: 'Low to High' }, { value: 'pending_desc', label: 'High to Low' }],
  },
]
const SORT_OPTIONS = SORT_FIELDS.flatMap((f) => f.options.map((o) => ({ value: o.value, label: `${f.label} (${o.label})` })))

function compareClients(a, b, sortBy) {
  switch (sortBy) {
    case 'name_desc':
      return b.company_name.localeCompare(a.company_name)
    case 'active_students_asc':
      return a.active_student_count - b.active_student_count || a.company_name.localeCompare(b.company_name)
    case 'active_students_desc':
      return b.active_student_count - a.active_student_count || a.company_name.localeCompare(b.company_name)
    case 'pending_asc':
      return Number(a.pending_amount) - Number(b.pending_amount) || a.company_name.localeCompare(b.company_name)
    case 'pending_desc':
      return Number(b.pending_amount) - Number(a.pending_amount) || a.company_name.localeCompare(b.company_name)
    default:
      return a.company_name.localeCompare(b.company_name)
  }
}

export default function ClientsPage() {
  const api = useApi()
  const navigate = useNavigate()
  const { auth } = useAuth()
  const [summary, setSummary] = useState(null)
  const [search, setSearch] = useState('')
  const [statusTab, setStatusTab] = useState('active')
  const [sortBy, setSortBy] = useState('name_asc')
  const [overdueFilter, setOverdueFilter] = useState('')
  const [filterPanelOpen, setFilterPanelOpen] = useState(false)
  const [sortFilterTab, setSortFilterTab] = useState('sort')
  const [showForm, setShowForm] = useState(false)
  const [form, setForm] = useState(EMPTY_FORM)
  const [logoFile, setLogoFile] = useState(null)
  const [error, setError] = useState('')
  // Separate from `error` (page banner: list/summary load failures) so the "Add
  // client" form's own error doesn't also render behind the modal in that banner.
  const [formError, setFormError] = useState('')
  const [submitting, setSubmitting] = useState(false)

  // ClientViewSet has no server-side search, so — same trade-off documented in
  // usePaginatedList — the search box below only searches what's been loaded so far,
  // not the whole list, until "Load more" pulls in more.
  const {
    items: clients, count: clientsCount, hasMore, loading, loadingMore,
    reload: loadClients, loadMore, loadLess, page,
  } = usePaginatedList('/api/clients/')

  const loadSummary = useCallback(() => {
    return api('/api/clients/summary/').then(setSummary)
  }, [api])

  useEffect(() => {
    loadClients().catch((err) => setError(err.message))
    loadSummary().catch((err) => setError(err.message))
  }, [loadClients, loadSummary])

  async function handleSubmit(e) {
    e.preventDefault()
    setSubmitting(true)
    setFormError('')
    try {
      const data = new FormData()
      Object.entries(form).forEach(([key, value]) => data.append(key, value))
      if (logoFile) data.append('logo', logoFile)
      await apiUpload('/api/clients/', data, auth.token)
      setForm(EMPTY_FORM)
      setLogoFile(null)
      setShowForm(false)
      await loadClients()
      await loadSummary()
    } catch (err) {
      setFormError(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  const [archiveTarget, setArchiveTarget] = useState(null)

  function handleArchived() {
    loadClients()
    loadSummary()
  }

  async function handleUnarchive(id) {
    setError('')
    try {
      await api(`/api/clients/${id}/unarchive/`, { method: 'POST' })
      await loadClients()
      await loadSummary()
    } catch (err) {
      setError(err.message)
    }
  }

  const filtered = clients
    .filter((c) => {
      const matchesSearch = c.company_name.toLowerCase().includes(search.toLowerCase())
      const matchesStatus = c.status === statusTab
      const matchesOverdue = !overdueFilter || (overdueFilter === 'yes' ? c.overdue_invoice_count > 0 : c.overdue_invoice_count === 0)
      return matchesSearch && matchesStatus && matchesOverdue
    })
    .sort((a, b) => compareClients(a, b, sortBy))

  const filterChips = []
  if (overdueFilter) {
    filterChips.push({
      key: 'overdue',
      label: `Overdue invoices: ${overdueFilter === 'yes' ? 'Yes' : 'No'}`,
      clear: () => setOverdueFilter(''),
    })
  }
  if (sortBy !== 'name_asc') {
    filterChips.push({ key: 'sort', label: `Sort: ${SORT_OPTIONS.find((o) => o.value === sortBy).label}`, clear: () => setSortBy('name_asc') })
  }

  function clearAllFilters() {
    setOverdueFilter('')
    setSortBy('name_asc')
  }

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-2xl font-semibold text-navy">Clients (B2B)</h1>
        <Button onClick={() => { setShowForm(true); setFormError('') }}>+ Add client</Button>
      </div>

      <Alert className="mb-4">{error}</Alert>

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 mb-6">
        <StatCard label="Total pending" value={summary ? `₹${summary.total_pending_amount}` : '…'} accentClass="text-warning" />
        <StatCard label="Total earning" value={summary ? `₹${summary.total_earning}` : '…'} accentClass="text-success" />
        <StatCard label="Total classes taken" value={summary ? summary.total_classes : '…'} accentClass="text-navy" />
      </div>

      <Modal open={showForm} onClose={() => { setShowForm(false); setFormError('') }} title="Add client" maxWidthClass="max-w-2xl">
        <form onSubmit={handleSubmit} className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <input required placeholder="Company name" value={form.company_name} onChange={(e) => setForm({ ...form, company_name: e.target.value })} className="input" />
          <input required placeholder="Contact phone" value={form.phone} onChange={(e) => setForm({ ...form, phone: e.target.value })} className="input" />
          <input placeholder="Contact email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} className="input" />
          <input required type="number" step="0.01" min="0" placeholder="Rate per class (₹)" value={form.rate_per_class} onChange={(e) => setForm({ ...form, rate_per_class: e.target.value })} className="input" />
          <input placeholder="Tagline (optional)" value={form.tagline} onChange={(e) => setForm({ ...form, tagline: e.target.value })} className="input sm:col-span-2" />
          <div>
            <label className="block text-xs text-text-secondary mb-1">Logo (optional)</label>
            <input type="file" accept="image/png,image/jpeg,image/webp" onChange={(e) => setLogoFile(e.target.files[0] || null)} className="input" />
          </div>
          <Alert className="sm:col-span-3">{formError}</Alert>
          <div className="sm:col-span-3 flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={() => { setShowForm(false); setFormError('') }}>
              Cancel
            </Button>
            <Button type="submit" variant="success" disabled={submitting}>
              {submitting ? 'Saving…' : 'Save client'}
            </Button>
          </div>
        </form>
      </Modal>

      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <input
          placeholder="Search by company name…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="input max-w-sm"
        />
        <div className="flex gap-2 shrink-0">
          <Button
            variant={filterChips.length > 0 ? 'primary' : 'secondary'}
            onClick={() => { setSortFilterTab('sort'); setFilterPanelOpen(true) }}
          >
            <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4">
              <path fillRule="evenodd" d="M2.628 1.601C5.028 1.206 7.49 1 10 1s4.973.206 7.372.601a.75.75 0 01.628.74v2.288a2.25 2.25 0 01-.659 1.59l-4.682 4.683a2.25 2.25 0 00-.659 1.59v3.037c0 .684-.31 1.33-.844 1.757l-1.937 1.55A.75.75 0 018 18.25v-5.757a2.25 2.25 0 00-.659-1.591L2.659 6.22A2.25 2.25 0 012 4.629V2.34a.75.75 0 01.628-.74z" clipRule="evenodd" />
            </svg>
            Filters &amp; Sort
          </Button>
          {['active', 'archived'].map((t) => (
            <Button key={t} variant={statusTab === t ? 'primary' : 'secondary'} className="capitalize" onClick={() => setStatusTab(t)}>
              {t}
            </Button>
          ))}
        </div>
      </div>

      <Modal open={filterPanelOpen} onClose={() => setFilterPanelOpen(false)} title="Sort & Filters" maxWidthClass="max-w-md">
        <div className="flex gap-2 mb-5">
          {[['sort', 'Sort By'], ['filter', 'Filter']].map(([tab, label]) => (
            <button
              key={tab}
              type="button"
              onClick={() => setSortFilterTab(tab)}
              className={`rounded-full px-5 py-2 text-sm font-medium transition-colors duration-150 ease-out focus-ring ${
                sortFilterTab === tab
                  ? 'bg-primary text-white'
                  : 'bg-white border border-gray-300 text-navy hover:bg-surface-sunken'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {sortFilterTab === 'sort' ? (
          <div className="space-y-4">
            {SORT_FIELDS.map((field, i) => (
              <div key={field.key} className={i > 0 ? 'pt-4 border-t border-gray-100' : ''}>
                <label className="block text-xs font-medium text-text-secondary mb-1.5">{field.label}</label>
                <div className="flex gap-2">
                  {field.options.map((o) => (
                    <button
                      key={o.value}
                      type="button"
                      onClick={() => setSortBy(o.value)}
                      className={`rounded-full px-4 py-1.5 text-sm font-medium transition-colors duration-150 ease-out focus-ring ${
                        sortBy === o.value
                          ? 'bg-primary text-white'
                          : 'bg-white border border-gray-300 text-navy hover:bg-surface-sunken'
                      }`}
                    >
                      {o.label}
                    </button>
                  ))}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div>
            <label className="block text-xs font-medium text-text-secondary mb-1.5">Has overdue invoices</label>
            <div className="flex gap-2">
              {[['yes', 'Yes'], ['no', 'No']].map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  onClick={() => setOverdueFilter((f) => (f === value ? '' : value))}
                  className={`rounded-full px-4 py-1.5 text-sm font-medium transition-colors duration-150 ease-out focus-ring ${
                    overdueFilter === value
                      ? 'bg-primary text-white'
                      : 'bg-white border border-gray-300 text-navy hover:bg-surface-sunken'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
        )}

        <div className="flex items-center gap-3 mt-6 pt-4 border-t border-gray-100">
          <Button variant="ghost" onClick={clearAllFilters}>Clear</Button>
          <Button className="flex-1" onClick={() => setFilterPanelOpen(false)}>Apply</Button>
        </div>
      </Modal>

      {filterChips.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 mb-4">
          {filterChips.map((chip) => (
            <button
              key={chip.key}
              onClick={chip.clear}
              className="inline-flex items-center gap-1.5 rounded-full bg-primary-tint text-primary text-xs font-medium pl-3 pr-2 py-1 hover:bg-primary/15 transition-colors duration-150 ease-out focus-ring"
            >
              {chip.label}
              <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5">
                <path d="M6.28 5.22a.75.75 0 00-1.06 1.06L8.94 10l-3.72 3.72a.75.75 0 101.06 1.06L10 11.06l3.72 3.72a.75.75 0 101.06-1.06L11.06 10l3.72-3.72a.75.75 0 00-1.06-1.06L10 8.94 6.28 5.22z" />
              </svg>
            </button>
          ))}
          <button onClick={clearAllFilters} className="text-xs font-medium text-text-secondary hover:text-navy hover:underline focus-ring">
            Clear all
          </button>
        </div>
      )}

      <Card className="p-0 overflow-x-auto">
        <table className="table">
          <thead className="table-head-row">
            <tr>
              <th className="table-head-cell">#</th>
              <th className="table-head-cell">Company</th>
              <th className="table-head-cell">Phone</th>
              <th className="table-head-cell">Active students</th>
              <th className="table-head-cell">Payin pending</th>
              <th className="table-head-cell">Overdue invoices</th>
              <th className="table-head-cell">Actions</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map((c, i) => (
              <tr key={c.id} className="table-row cursor-pointer" onClick={() => navigate(`/admin/clients/${c.id}`)}>
                <td className="table-cell text-text-tertiary">{i + 1}</td>
                <td className="table-cell">
                  <Link
                    to={`/admin/clients/${c.id}`}
                    onClick={(e) => e.stopPropagation()}
                    className="font-medium text-gray-700 focus-ring"
                  >
                    {c.company_name}
                  </Link>
                </td>
                <td className="table-cell">{c.phone}</td>
                <td className="table-cell tabular-nums">{c.active_student_count}</td>
                <td className="table-cell tabular-nums text-warning font-medium">₹{c.pending_amount}</td>
                <td className="table-cell tabular-nums">
                  {c.overdue_invoice_count > 0 ? (
                    <span className="text-error font-medium">{c.overdue_invoice_count}</span>
                  ) : (
                    c.overdue_invoice_count
                  )}
                </td>
                <td className="table-cell" onClick={(e) => e.stopPropagation()}>
                  {c.status === 'active' ? (
                    <button onClick={() => setArchiveTarget(c)} className="text-xs text-text-secondary hover:text-error focus-ring">
                      Archive
                    </button>
                  ) : (
                    <button onClick={() => handleUnarchive(c.id)} className="text-xs text-text-secondary hover:text-success focus-ring">
                      Unarchive
                    </button>
                  )}
                </td>
              </tr>
            ))}
            {!loading && filtered.length === 0 && (
              <tr><td colSpan={7} className="px-4 py-6 text-center text-text-tertiary">No clients found.</td></tr>
            )}
            {loading && (
              <tr><td colSpan={7} className="px-4 py-6 text-center text-text-tertiary">Loading…</td></tr>
            )}
          </tbody>
        </table>
      </Card>

      {!loading && clients.length > 0 && (
        <div className="flex items-center justify-between mt-3">
          <p className="text-xs text-text-tertiary">
            Showing {filtered.length} {statusTab} client{filtered.length === 1 ? '' : 's'}
            {hasMore && ` (${clients.length} of ${clientsCount} loaded overall — search and the status tab only apply to what's loaded)`}
          </p>
          <div className="flex gap-4">
            {page > 1 && (
              <button onClick={loadLess} className="text-xs font-medium text-primary hover:underline focus-ring">
                Load less
              </button>
            )}
            {hasMore && (
              <button
                disabled={loadingMore}
                onClick={loadMore}
                className="text-xs font-medium text-primary hover:underline disabled:opacity-60 focus-ring"
              >
                {loadingMore ? 'Loading…' : 'Load more'}
              </button>
            )}
          </div>
        </div>
      )}

      <ArchiveClientModal
        open={Boolean(archiveTarget)}
        clientId={archiveTarget?.id}
        clientName={archiveTarget?.company_name}
        onClose={() => setArchiveTarget(null)}
        onArchived={handleArchived}
      />
    </div>
  )
}
