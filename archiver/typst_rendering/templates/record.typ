// SPDX-License-Identifier: AGPL-3.0-only
#import "style.typ": title, fields, section, note
#import "content.typ": render-nodes
#let record-body(d) = [
#title("CONDENSED CORRESPONDENCE RECORD", "Email " + d.sequence + " | " + d.subject)
#fields(d.headers, compact: true)
#section("Message Body")
#for warning in d.at("material_notices", default: ()) { note("Source limitation: " + warning) }
#if d.bodies.len() == 0 { note("No readable body was selected. Consult preserved source and MIME inventory.") }
#for (i, body) in d.bodies.enumerate() {
  if i > 0 { section("Additional Body Representation") }
  if i > 0 { note(body.label) }
  render-nodes(body.nodes)
}
#if d.resources.len() > 0 {
  section("Attachments and Inline Resources")
  // Use compact field rows like the validated reference.
  fields(d.resources, technical: true)
  note("Payloads are preserved separately in the verified source archive.")
}
#section("Record Provenance")
#fields(d.provenance, technical: true, compact: true)
]
