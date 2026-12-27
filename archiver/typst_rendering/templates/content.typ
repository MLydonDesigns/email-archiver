// SPDX-License-Identifier: AGPL-3.0-only
// A deliberately narrow, data-only vocabulary. Never eval or import email data.
#import "style.typ": paragraph, sans, mono, note, rule, hairline, wrapped

#let lines(value, fixed: false) = {
  let parts = value.split("\n")
  for (i, part) in parts.enumerate() {
    if i > 0 { linebreak() }
    if fixed { mono(part) } else {
      let trim = part.trim(at: start)
      let spaces = part.len() - trim.len()
      if spaces > 0 { h(calc.min(spaces, 30) * 3pt) }
      wrapped(trim)
    }
  }
}

#let render-nodes(nodes) = {
  for n in nodes {
    if n.kind == "text" { if n.at("native_bidi", default: false) { text(n.value) } else { wrapped(n.value) } }
    else if n.kind == "plain" {
      for p in n.value.split("\n\n") { paragraph(lines(p)) }
    }
    else if n.kind == "pre" { block(above: 5pt, below: 5pt, lines(n.value, fixed: true)) }
    else if n.kind == "break" { linebreak() }
    else if n.kind == "rule" { rule() }
    else if n.kind == "paragraph" {
      let dir = n.at("direction", default: none)
      set text(dir: if dir == "rtl" { rtl } else { ltr }) if dir != none
      paragraph(render-nodes(n.children))
    }
    else if n.kind == "bidi_isolate" {
      // Keep an independently ordered LTR expression inside its authored RTL
      // paragraph. No punctuation or direction-control characters are added.
      box(text(dir: if n.at("direction", default: "ltr") == "rtl" { rtl } else { ltr }, render-nodes(n.children)))
    }
    else if n.kind == "heading" { block(sticky: true, above: 8pt, below: 5pt, heading(level: 3, numbering: none, outlined: false, bookmarked: false, strong(render-nodes(n.children)))) }
    else if n.kind == "quote" {
      block(width: 100%, inset: (left: 10pt), above: 5pt, below: 5pt,
        stroke: (left: 0.6pt + hairline), render-nodes(n.children))
    }
    else if n.kind == "link" { link(n.url, underline(render-nodes(n.children))) }
    else if n.kind == "review" { note("[Review: " + n.value + "]") }
    else if n.kind == "inline_group" { box(render-nodes(n.children)) }
    else if n.kind == "image" {
      // Keep the tested native-link pattern; never wrap an image in text
      // underline/highlight. Alt text is semantic, not an automatic caption.
      let p = n.presentation
      let url = n.at("image_url", default: none)
      let s = n.at("image_style", default: (:))
      let fill = if "background" in s { rgb(s.background) } else { none }
      let picture(w, h) = {
        let graphic = image(n.path, alt: n.at("source_alt", default: none), width: w, height: h, fit: "contain")
        if url != none { link(url, graphic) } else { graphic }
      }
      let w = p.width_pt * 1pt
      let h = p.height_pt * 1pt
      if p.mode == "inline" {
        box(baseline: p.baseline_pt * 1pt, fill: fill, picture(w, h))
      } else {
        block(above: 4pt, below: 6pt, layout(size => {
          let scale = calc.min(1, size.width / w)
          box(fill: fill, picture(w * scale, h * scale))
        }))
      }
    }
    else if n.kind == "format" {
      let s = n.style
      set text(weight: if s.bold { "bold" } else { "regular" }) if "bold" in s
      set text(style: if s.italic { "italic" } else { "normal" }) if "italic" in s
      set text(fill: rgb(s.color)) if "color" in s
      set text(dir: if s.direction == "rtl" { rtl } else { ltr }) if "direction" in s
      let c = render-nodes(n.children)
      if "background" in s { c = highlight(fill: rgb(s.background), c) }
      if "underline" in s { c = underline(c) }
      if "strike" in s { c = strike(c) }
      if s.at("script", default: "") == "sup" { c = super(typographic: false, size: 8pt, c) }
      if s.at("script", default: "") == "sub" { c = sub(typographic: false, size: 8pt, c) }
      if "mono" in s { c = mono(c) }
      c
    }
    else if n.kind == "list" {
      if n.items.len() > 0 {
        let bodies = n.items.map(item => render-nodes(item.children))
        if n.at("ordered", default: true) {
          let labels = n.items.map(item => item.label)
          enum(numbering: i => text(labels.at(i - 1)), start: 1, indent: 8pt + n.at("indent_extra", default: 0) * 14pt, body-indent: 8pt, tight: false, spacing: 3pt, ..bodies)
        } else {
          list(marker: text(n.items.first().label), indent: 8pt + n.at("indent_extra", default: 0) * 14pt, body-indent: 8pt, tight: false, spacing: 3pt, ..bodies)
        }
      }
    }
    else if n.kind == "table" {
      let make-cell(c) = table.cell(x: c.x, y: c.y, colspan: c.w, rowspan: c.h,
        fill: if c.header { rgb("F2F2F2") } else { white }, render-nodes(c.children))
      let first = n.cells.filter(c => c.y == 0)
      // A full, unambiguous first header row can be tagged without guessing
      // associations in merged or irregular source tables. The audit verifies
      // repeated headers on continuation pages separately.
      let simple = first.len() > 0 and first.all(c => c.header and c.h == 1) and first.map(c => c.w).sum() == n.columns
      let cells = if simple {
        (table.header(repeat: true, ..first.map(make-cell)),) + n.cells.filter(c => c.y != 0).map(make-cell)
      } else { n.cells.map(make-cell) }
      block(width: 100%, above: 6pt, below: 8pt,
        table(columns: (1fr,) * n.columns, inset: 5pt, stroke: 0.4pt + hairline, ..cells))
    }
    else { panic("Unknown documentary node: " + n.kind) }
  }
}
