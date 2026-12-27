// SPDX-License-Identifier: AGPL-3.0-only
#import "style.typ": archive-style, title, fields, section, part-title, note, header-lines, mono, wrapped
#import "content.typ": render-nodes, lines
#let record-body(d, master: false) = [
#title(if d.type == "reading" { "CONDENSED CORRESPONDENCE RECORD" } else { "EMAIL RECORD" }, if master { "Email " + d.sequence + " | " + d.subject } else { d.subject })
#fields(d.headers, compact: d.type == "reading")
#section("Message Body")
#for warning in d.at("material_notices", default: ()) { note("Source limitation: " + warning) }
#if d.bodies.len() == 0 { note("No readable body was selected. Consult preserved source and MIME inventory.") }
#for (i, body) in d.bodies.enumerate() {
  if i > 0 { section("Additional Body Representation") }
  if d.type == "complete" or i > 0 { note(body.label) }
  render-nodes(body.nodes)
}
#if d.resources.len() > 0 {
  section("Attachments and Inline Resources")
  // Use compact field rows like the validated reference.
  fields(d.resources, technical: true)
  note("Payloads are preserved separately in the verified source archive.")
}
#section(if d.type == "complete" { "Archival Appendix — Source and Integrity" } else { "Record Provenance" })
#fields(d.provenance, technical: true, compact: d.type == "reading")
#if d.type == "reading" and d.at("show_omission_notices", default: false) and d.omissions.len() > 0 {
  section("Applied Historical Omissions")
  // Full decision IDs and reasons remain in the verified archive and the
  // exact local audit sidecar. Each omission is still disclosed by target.
  for decision in d.omissions {
    block(above: 1pt, below: 1pt, text(size: 9.5pt, decision.category + " | Matched sequence: " + (if decision.matched_sequence == none { "not recorded" } else { decision.matched_sequence })))
  }
}
#if d.at("show_review_notes", default: true) and d.source_warnings.len() > 0 {
  section("Source and Archival Review Notes")
  for warning in d.source_warnings { note(warning) }
}
#if d.at("show_review_notes", default: true) and d.render_warnings.len() > 0 {
  section("Rendering Review Notes")
  for warning in d.render_warnings { note(warning) }
}
#if d.type == "complete" {
  section("Complete Message Headers")
  note("Header order and folding from the saved record representation.")
  lines(d.raw_headers, fixed: true)
  section("MIME and Attachment Inventory")
  for part in d.parts {
    // Start each part on a distinct block; long records may span pages.
    part-title(part.label)
    // Repeat the part identity in the field group; raw headers also have a label.
    fields((("MIME Part", part.label),) + part.fields, technical: true)
    if part.defects.len() > 0 { for defect in part.defects { note(defect) } }
    if part.headers.len() > 0 {
      note("Part headers — " + part.label)
      header-lines(part.headers.map(h => h.at(0) + ": " + h.at(1)))
    }
  }
}

]
