// SPDX-License-Identifier: AGPL-3.0-only
#import "style.typ": archive-style
#import "record.typ": record-body
#let d = json("document.json")
#set document(title: d.subject)
#show: archive-style.with(d.id, footer-label: if d.type == "reading" { "Reading Copy" } else { "Archival Rendering" })
#record-body(d)
