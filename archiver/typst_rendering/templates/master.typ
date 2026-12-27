// Native master: no PDF merge. The input contains only trusted projected JSON.
#import "style.typ": archive-style
#import "record.typ": record-body
#import "index-body.typ": index-body
#let data = json("master.json")
#set document(title: data.at("title", default: "Email Archiver — Chronological Correspondence"))
#archive-style("INDEX", footer-label: "Volume Index", index-body(data.ranges, linked: true))
#for d in data.documents {
  pagebreak(weak: true)
  archive-style(d.id, footer-label: "Reading Copy", record-body(d, master: true))
}
