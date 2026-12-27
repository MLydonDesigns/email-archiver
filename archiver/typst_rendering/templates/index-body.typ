#import "style.typ": archive-style, title, note, wrapped
#let index-body(records, linked: false) = [
#title("CORRESPONDENCE ARCHIVE", "Chronological Correspondence")
#note("Index follows UTC timestamp and assigned sequence as tie-breaker; undated records follow dated records. Page ranges refer to physical pages of the combined PDF, including this index. The master uses continuous volume page numbering. Condensed copies may omit verified redundant historical passages; full decision evidence is retained in the archive.")
#v(10pt)
#text(size: 9.96pt)[
  #set par(leading: 8.4pt)
  #table(columns: (32pt, 112pt, 1fr, 49pt), inset: (x: 5pt, y: 5pt), stroke: none,
    table.header(strong[No.], strong[Date (Source)], strong[Sender / Subject], strong[Pages]),
    table.hline(stroke: 0.4pt),
    ..records.map(record => (
      if linked { link((page: record.start, x: 72pt, y: 76pt), text(record.sequence)) } else { text(record.sequence) }, wrapped(record.date, limit: 102pt), [#wrapped(record.sender, limit: 210pt) \
        #wrapped(record.subject, limit: 210pt)],
      text(if record.start == record.end { str(record.start) } else { str(record.start) + "–" + str(record.end) }),
      table.hline(stroke: 0.4pt),
    )).flatten()
  )
]

]
