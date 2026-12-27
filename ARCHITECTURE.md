# Architecture and maintenance boundaries

The production application implements one master-only archive contract. The raw EML is the documentary authority. The master PDF is a condensed, navigable representation; the manifest connects each rendered record to its source and explains historical cuts.

## Dependency flow

```text
CLI / Python library
  workflow (orchestration, authorization, transaction)
    storage (input identity, inventory, publication)
    mime + metadata (preservation, decode, naming)
    documentary (retained views and historical decisions)
      relationships + segments + evidence + decisions + html
    typst_rendering/publication
      projection + pipeline + compiler
      semantic / presentation / bidi_layout / image_layout
      native_master + pdf_audit + bidi_audit + image_audit + tag_audit
      cut_audit + omission_certificate

Independent verification:
  storage -> master_archive -> source_reconstruction
    -> projection / source-cut audit -> actual PDF audit -> certificate
```

`models` describes the record shapes; `layout` owns storage paths; `common` contains bounded hashing, naming and progress helpers. `config` defines operational policy and serializable effective settings. Local imports in the storage/verification seam avoid import-time cycles; they do not provide a plugin registry.

## Build lifecycle

1. Validate settings and reviewed fonts. Identify and verify any predecessor, plan stable sequence IDs, and freeze the source inventory.
2. Reject unauthorized semantic changes. Return the verified predecessor for an unchanged invocation.
3. In a same-parent staging directory, preserve original bytes and extract local MIME payloads. Interpret authored and historical segments. Apply only eligible or explicitly permitted recorded cuts; preserve other text.
4. Create the transient source projection. Audit each recorded cut against the selected views. Normalize a copy for layout, compile the indexed master in a bounded child process, and derive physical page ranges from its outline. Repeat only as needed for index convergence.
5. Audit the actual PDF's retained content, source references, image placement, links, list/table representations, page ranges, semantic tags and omission application. Install the master and remove the transient `.work` folder. Record fingerprints and outcomes in the manifest.
6. Independently verify the staged archive using the same public verifier used after publication. Recheck source inventory, then acquire the publication lock. Verify the predecessor again, rotate it and promote the staged archive. Roll back a failed promotion where safe.

The workflow owns the transaction; the compiler cannot publish. Failure diagnostics stay in a private incomplete stage. The final directory contains only the master, original messages, extracted attachments and manifest.

## Verification boundary

Verification never typesets or mutates an archive. It checks the one supported schema/layout/renderer contract, file inventory, source identity and historical decision invariants. It recreates MIME and retained body views in scratch storage from exact archived EML bytes, using recorded settings for HTML interpretation. It reconstructs omitted fragments from recorded half-open locations and compares their fingerprints. It checks the resulting documentary projection against the recorded projection digest, then independently audits the actual master page ranges and recalculates the omission-application certificate. Fonts and templates need not be present to inspect a previously produced PDF; their recorded identities must be internally consistent.

Historical eligibility and omission application are distinct. Verification proves the recorded cuts and the actual rendered content agree under the implemented checks; it does not rerun the historical matching engine or establish the truth of source authorship. The manifest is unsigned. PDF tagging checks cover the implemented structure and semantic gates, rather than full accessibility conformance.

## Deliberate design constraints

- Keep the only rendering strategy explicit; retain the small compiler protocol because mechanical tests substitute a real boundary. Do not introduce a generic renderer registry.
- Keep source interpretation and output rendering separate. A layout transformation may change presentation but must preserve the independent source projection.
- Retain original bytes even when the reading copy excludes repeated material. Never use an email-supplied path directly. Reject links and unsafe archive paths before traversal; preserve explicit resource limits.
- Preserve stable sequence IDs after publication and require authorization for semantic configuration changes. No automatic migration from older contracts.
- Do not retry filesystem renames blindly. Recheck, lock and roll back where the destination remains safe. This is a cooperative same-directory transaction, not a crash-proof filesystem journal or protection from unrelated writers.
- Current collection settings are process-global and must remain fixed during an invocation. A future concurrent application needs explicit immutable collection settings; do not hide this work behind a broad context object.
- The structured manifest and semantic nodes still use dictionaries at several boundaries. Strengthen types when a concrete invariant or repeated shape warrants it. Avoid splitting cohesive parsing algorithms purely on line count.
- Keep comments focused on representation choices, safety conditions and why a rule is conservative. Update them alongside the behavior they describe.
