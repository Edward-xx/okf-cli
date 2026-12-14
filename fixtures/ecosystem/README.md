# Ecosystem boundary fixtures

`kcmd-workspace/` is authored for this project under its license. It is **not**
an output captured from Data Agent Kit, kcmd, or a live Knowledge Catalog service.
Its `_links.yaml`, `catalog.yaml`, `links` and `x-kcmd` shapes exercise documented
producer conventions against the consumer's explicit non-support boundaries.

Shape references, pinned in `../upstream/manifest.json`:

- GoogleCloudPlatform/knowledge-catalog at
  `584bf47192d3e38a312a15d8627f107c86ebf570`,
  `toolbox/mdcode/src/libts/okf/links.ts`,
  `toolbox/mdcode/src/libts/okf/concept.ts` and
  `toolbox/mdcode/docs/concept.md`.
- GoogleCloudPlatform/knowledge-compiler v1.3.0 at
  `434e5a23054319286d79ead45ee32e511c7749ba`, `STABILITY.md`.

The real upstream examples are in `../upstream/kcmd/bundle/` and
`../upstream/compiler/bundle/`. Those files retain their original bytes, Git blob
IDs, SHA-256 digests and upstream licenses. The kcmd demo does not declare an OKF
version; it must not be presented as a tested v0.2 cloud export.
