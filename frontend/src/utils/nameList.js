// Mirrors backend/batches/services.py's join_name_list() — Batch.trainer_names is
// stored as a single comma-quoted string so a name containing a literal comma (e.g.
// "Ravi (guest, Saturdays only)") survives the round trip instead of getting split
// into fragments by a plain comma-join. Only quotes an entry when it actually needs
// it (contains a comma or a literal quote), so the common case with no commas in any
// name is sent exactly as before. Reading it back always goes through the backend's
// own trainer_names_list (parsed server-side with the same rule) rather than
// re-implementing a parser here.
export function joinNameList(names) {
  return names
    .map((n) => (n.includes(',') || n.includes('"') ? `"${n.replace(/"/g, '""')}"` : n))
    .join(',')
}
