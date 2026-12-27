#import "style.typ": archive-style
#import "index-body.typ": index-body
#let records = json("data.json")
#set document(title: "Chronological Correspondence Index")
#show: archive-style.with("INDEX", footer-label: "Volume Index")
#index-body(records)
