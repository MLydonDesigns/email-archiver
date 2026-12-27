// Typst trial v4. Shared appearance only; message content is supplied separately.
// All body copy and record values are content/string values, never evaluated markup.
#let body-size = 11pt
#let field-width = 104pt
#let ink = rgb("202020")
#let muted = rgb("555555")
#let hairline = rgb("999999")
// Preserve exact code points. Measure long tokens in the inherited font; only
// introduce real line breaks where a token cannot fit the conservative budget.
// Line breaks can still affect viewer copy/paste. Exact values also remain in
// the source model and the dedicated local identifier file.
#let wrap-value(value, limit: 350pt) = {
  let words = value.split(" ")
  for (i, word) in words.enumerate() {
    if i > 0 { text(" ") }
    if word.len() <= 10 or (limit >= 250pt and word.len() <= 24) { text(word) } else {
      context {
        if measure(text(word)).width <= limit { text(word) } else {
          let chunk = ""
          for c in word.clusters() {
            if chunk != "" and measure(text(chunk + c)).width > limit {
              text(chunk)
              linebreak()
              chunk = c
            } else { chunk += c }
          }
          text(chunk)
        }
      }
    }
  }
}
#let wrapped(value, limit: 350pt) = wrap-value(value, limit: limit)
#let sans(body, size: 10pt, weight: "regular", fill: ink, limit: 350pt) = text(font: "Liberation Sans", size: size, weight: weight, fill: fill, if type(body) == str { wrap-value(body, limit: limit) } else { body })
#let mono(body, limit: 350pt) = text(font: "DejaVu Sans Mono", size: 8.5pt, ligatures: false, if type(body) == str { wrap-value(body, limit: limit) } else { body })
#let rule(weight: 0.45pt) = line(length: 100%, stroke: weight + hairline)

#let archive-style(id, footer-label: "Reading Copy", body) = {
  set text(lang: "en", font: "Liberation Serif", size: body-size, fill: ink, ligatures: false, hyphenate: false)
  set par(justify: false, leading: 6.3pt, spacing: 10pt)
  set page(paper: "us-letter", margin: (x: 72pt, top: 76pt, bottom: 70pt),
    header-ascent: 16pt, footer-descent: 20pt,
    header: [
      #grid(columns: (1fr, auto), sans("EMAIL CORRESPONDENCE", size: 9pt, weight: "bold"), sans(id, size: 9pt))
      #v(3pt)
      #rule()
    ],
    footer: [
      #rule(weight: 0.35pt)
      #v(3pt)
      #grid(columns: (1fr, auto), sans(footer-label + " | " + id, size: 9pt, fill: muted),
        context sans([Page #counter(page).display() of #counter(page).final().first()], size: 9pt))
    ])
  body
}

#let title(kicker, subject) = block(above: 0pt, below: 8pt, sticky: true, [
  #sans(kicker, size: 9.5pt, weight: "bold", fill: muted)
  #v(3pt)
  #heading(level: 1, numbering: none, outlined: true, bookmarked: true, text(size: 17.2pt, weight: "bold", wrap-value(subject)))
  #v(4pt)
  #rule()
])

// Technical values remain small and monospaced where needed.
// Typst leading is the gap between text edges, not baseline-to-baseline
// spacing. With the qualified fonts, these gaps target about 1.5 lines.
#let fields(rows, technical: false, compact: false) = block(above: if compact { 0pt } else { 2pt }, below: if compact { 2pt } else { 4pt }, {
  set text(size: if compact { 9.5pt } else { body-size })
  set par(leading: if compact { 8pt } else { 9.3pt }, spacing: if compact { 2pt } else { 10pt })
  grid(columns: (field-width, 1fr), align: top, column-gutter: 5pt, row-gutter: if compact { 8pt } else { 9.3pt },
    ..rows.map(row => (
      sans(row.at(0), size: if compact { 9pt } else { 10pt }, weight: "bold", limit: 95pt),
      if technical and (row.at(0).contains("SHA-256") or row.at(0) == "Record ID" or row.at(0) == "Complete Record") { mono(row.at(1)) } else { wrapped(row.at(1)) }
    )).flatten())
})

#let section(label) = block(sticky: true, above: 9pt, below: 5pt, [
  #heading(level: 2, numbering: none, outlined: false, bookmarked: false, sans(label, size: 12pt, weight: "bold"))
  #v(2pt)
  #rule(weight: 0.4pt)
])
#let part-title(label) = block(sticky: true, above: 6pt, below: 3pt, sans(label, weight: "bold"))
#let note(body) = block(above: 2pt, below: 4pt, {
  set par(leading: 8pt)
  sans(body, size: 9.5pt, fill: muted)
})
#let paragraph(body) = {
  parbreak()
  body
  parbreak()
}

// Use explicit original labels rather than regenerating an enumeration.
#let numbered(rows) = block(above: 4pt, below: 8pt, inset: (left: 10pt), {
  grid(columns: (24pt, 1fr), row-gutter: 5pt, column-gutter: 8pt, align: top,
    ..rows.map(row => (align(right, text(row.at(0))), text(row.at(1)))).flatten())
})
#let header-lines(lines) = block(above: 4pt, below: 8pt, {
  set par(leading: 3pt, spacing: 2pt)
  for header in lines {
    block(above: 0pt, below: 2pt, mono(header))
  }
})
